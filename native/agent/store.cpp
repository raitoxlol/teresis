#include "relations.h"
#include "timeline.h"
#include "checkpoint.h"
#include "passages.h"
#include "conversation.h"
#include "work.h"
#include <shared_mutex>

#include <map>
#include <mutex>
#include <set>
#include <unordered_set>

namespace teresis::agent {
namespace {
using Index = experimental::Index;
using View = Index::Snapshot;
using Keys = std::map<std::string, Id>;
using History = std::vector<std::pair<Revision, Id>>;

struct Branch {
    // Branches live in a stable, append-only map. Forks pin a revision of
    // their parent instead of copying every key into a new dictionary.
    const Branch* parent = nullptr;
    Revision base = 0;
    bool merged = false;
    std::map<Revision, View> views{{0, 0}};
    std::unordered_map<std::string, History> keys;
    std::set<std::string> edited;

    Revision head() const { return views.rbegin()->first; }
    View at(Revision rev) const {
        auto it = views.upper_bound(rev);
        if (it == views.begin()) throw std::invalid_argument("revision predates branch");
        return std::prev(it)->second;
    }
    Id raw(const std::string& key, Revision rev) const {
        for (auto branch = this; branch; branch = branch->parent) {
            auto it = branch->keys.find(key);
            if (it != branch->keys.end()) {
                const auto& h = it->second;
                auto after = std::upper_bound(h.begin(), h.end(), std::pair{rev, UINT32_MAX});
                if (after != h.begin()) return std::prev(after)->second;
            }
            rev = branch->base;
        }
        return 0;
    }
};

struct Session {
    Revision receipt = 0;
    Keys seen;
};
struct Packed {
    std::vector<std::int8_t> data;
    double norm = 0;
    explicit Packed(const std::vector<float>& input) {
        if (input.empty()) return;
        if (input.size() > max_dimension) throw std::invalid_argument("vector too large");
        double peak = 0;
        for (double n : input) {
            if (!std::isfinite(n)) throw std::invalid_argument("non-finite vector");
            peak = std::max(peak, std::abs(n));
        }
        if (!peak) throw std::invalid_argument("zero vector");
        for (double n : input) {
            int q = std::lround(n / peak * 127);
            data.push_back(static_cast<std::int8_t>(q));
            norm += q * q;
        }
        norm = std::sqrt(norm);
    }
};
struct Document {
    Record record;
    std::vector<Id> children;
    Id identity; // Stable across edits, fresh after deletion or invalidation.
};
struct Saved {
    off_t offset;
    std::size_t length;
    Result result;
};
struct Plan {
    Keys changes;
    std::set<Id> removed;
    std::vector<Id> ids;
};

void require(bool ok, const char* why) {
    if (!ok) throw std::invalid_argument(why);
}
void name(const std::string& value) {
    require(!value.empty() && value.size() <= 4096 && value.find('\0') == std::string::npos, "invalid name");
}
} // namespace

struct Store::Impl {
    // Never reuse a batch after close, compaction or opening a different
    // journal with coincidentally identical revision and record numbers.
    std::shared_ptr<const RelationBatch::Origin> origin = std::make_shared<RelationBatch::Origin>();
    Journal journal;
    std::unique_ptr<Journal::Mapping> mapping;
    std::shared_mutex mutex;
    bool failed = false;
    Forms forms;
    Index index{tokenize, [this](const auto& word) { register_form(forms, word); }};
    // Dense scans never touch text, keys or adjacency lists.
    std::vector<std::int8_t> vectors;
    struct DenseRow {
        Id ordinal;
        const char* mapped;
        std::size_t offset;
        float inverse;
    };
    std::vector<DenseRow> dense_rows;
    std::vector<VectorView> recovering;
    VectorView vector_at(Id ordinal) const {
        auto it = std::lower_bound(dense_rows.begin(), dense_rows.end(), ordinal,
                                   [](const DenseRow& row, Id n) { return row.ordinal < n; });
        if (it == dense_rows.end() || it->ordinal != ordinal) return {};
        auto ptr = it->mapped ? it->mapped : reinterpret_cast<const char*>(vectors.data() + it->offset);
        return {{ptr, dimension}, it->inverse};
    }
    void attach(Id ordinal, VectorView v) {
        if (v.data.empty()) return;
        if (dimension && dimension != v.data.size()) corrupt();
        dimension = v.data.size();
        dense_rows.push_back({ordinal, v.data.data(), 0, v.inverse});
    }
    // Public IDs never change. The compact index has dense local ordinals.
    Id high = 0;
    Revision floor = 0;
    std::unordered_map<Id, Id> remap;
    Id ordinal(Id id) const {
        if (id && id <= docs.size() && docs[id - 1].record.id == id) return id;
        auto it = remap.find(id);
        return it == remap.end() ? 0 : it->second;
    }
    bool contains(View view, Id id) const {
        auto local = ordinal(id);
        return local && index.contains(view, local);
    }
    void insert_doc(Record record, Id identity = 0) {
        auto id = record.id;
        if (id != docs.size() + 1) remap.emplace(id, docs.size() + 1);
        docs.push_back({std::move(record), {}, identity ? identity : id});
        for (Id input : docs.back().record.inputs)
            docs.at(ordinal(input) - 1).children.push_back(id);
    }
    Id checkpointed = 0;
    std::vector<Document> docs;
    std::size_t dimension = 0;
    std::string model;
    std::map<std::string, Branch> branches{{"main", Branch{}}};
    std::map<std::pair<std::string, std::string>, Session> sessions;
    std::unordered_map<std::string, Saved> requests;

    EventIndex events;
    WorkHistory work;
    std::unordered_map<Id, std::string> work_keys;
    void learn(Revision rev, const std::vector<Id>& ids) {
        std::vector<Id> members;
        members.reserve(ids.size());
        for (auto id : ids) {
            const auto& d = doc(id);
            work_keys.try_emplace(d.identity, d.record.key);
            members.push_back(d.identity);
        }
        work.learn(rev, std::move(members), [&](Id id) -> const auto& { return work_keys.at(id); });
    }

    explicit Impl(const std::string& path) : journal(path) {
        auto lock = journal.lease(false);
        mapping = journal.map();
        struct Frame { Revision seq; off_t offset; Bytes body; };
        std::vector<Frame> frames;
        journal.follow(false, [&](Revision seq, off_t offset, Bytes body) {
            if (is_checkpoint(body))
                checkpointed = restore_segment(body, checkpointed, &index, &recovering);
            else {
                frames.push_back({seq, offset, body});
                if (!body.starts_with(base_magic)) mapping->release(body);
            }
        }, mapping->bytes());
        for (const auto& frame : frames) {
            if (frame.body.starts_with(base_magic)) {
                restore(frame.body, frame.offset);
                continue;
            }
            auto ordinal = docs.size();
            auto c = decode(frame.body, [&](const Entry& e, std::size_t dim) {
                if (e.erase || e.text.empty()) return false;
                const auto pos = ordinal++;
                if (pos >= recovering.size() || recovering[pos].data.empty()) return false;
                if (recovering[pos].data.size() != dim) corrupt();
                return true;
            });
            apply(c, plan(c), frame.seq, frame.offset, frame.body.size());
            mapping->release(frame.body);
        }
        if (docs.size() < checkpointed) corrupt();
        std::vector<VectorView>().swap(recovering);
        if (dense_rows.empty()) mapping.reset();
    }

    const Document& doc(Id id) const { return docs.at(ordinal(id) - 1); }
    Id visible(const Branch& b, const std::string& key, Revision rev) const {
        Id id = b.raw(key, rev);
        return id && contains(b.at(rev), id) ? id : 0;
    }
    Record read(const std::string& key, Id id) const {
        if (id) return doc(id).record;
        return {0, key, {}, {}, 0};
    }
    const Session& session(const std::string& branch, const std::string& agent) const {
        static const Session empty;
        auto it = sessions.find({branch, agent});
        return it == sessions.end() ? empty : it->second;
    }
    Status status(const Branch& b, const Session& s) const {
        Status result{b.head(), s.receipt, {}};
        for (const auto& [key, before] : s.seen) {
            Id now = visible(b, key, b.head());
            if (now == before) continue;
            Change change{key, before, read(key, now), {}};
            if (before && b.raw(key, b.head()) == before) {
                // Follow invalid dependencies until reaching a key that
                // actually changed. Collapse diamonds without recursion.
                std::set<Id> visited;
                std::vector<Id> stack{before};
                while (!stack.empty()) {
                    Id old = stack.back();
                    stack.pop_back();
                    if (!visited.insert(old).second || contains(b.at(b.head()), old)) continue;
                    const auto& source = doc(old).record;
                    if (b.raw(source.key, b.head()) != old) {
                        auto current = visible(b, source.key, b.head());
                        change.causes.push_back({old, read(source.key, current)});
                    } else stack.insert(stack.end(), source.inputs.begin(), source.inputs.end());
                }
            }
            result.pending.push_back(std::move(change));
        }
        return result;
    }

    // All logical checks precede the first write. Replaying the same command
    // reconstructs the same IDs, branch roots and outstanding corrections.
    Plan plan(const Command& c, bool appending = false) const {
        name(c.request); name(c.branch);
        const auto& b = branches.at(c.branch);
        const auto& s = session(c.branch, c.session);
        const auto head = b.head();
        const auto view = b.at(head);
        Plan p;
        const bool watching = c.op == "observe" || c.op == "work", guarded = c.op == "publish";
        require(!b.merged, "branch already merged");
        if (c.op == "fork" || c.op == "merge") {
            name(c.target);
            require(c.entries.empty() && c.session.empty() && !c.expected, "invalid branch operation");
            if (c.op == "fork") {
                require(!branches.contains(c.target), "branch exists");
                return p;
            }
            const auto& child = branches.at(c.target);
            require(child.parent == &b && !child.merged, "expected an open child branch");
            for (const auto& key : child.edited) {
                require(b.raw(key, head) == b.raw(key, child.base), "merge conflict");
                Id id = child.raw(key, child.head());
                require(!id || contains(child.at(child.head()), id), "stale branch result");
                p.changes.emplace(key, id);
            }
        } else {
            // The target of a generated write names its embedding space.
            if (!c.target.empty()) {
                require(guarded || c.op == "write", "unexpected target");
                name(c.target);
            }
            if (watching || guarded || c.op == "ack") {
                name(c.session);
                const bool changed = std::any_of(s.seen.begin(), s.seen.end(), [&](const auto& item) {
                    return visible(b, item.first, head) != item.second;
                });
                if (c.op == "ack") {
                    require(c.entries.empty() && c.expected == std::max(head, s.receipt) &&
                            changed, "correction changed or already acknowledged");
                    return p;
                }
                require(!changed, "pending corrections");
                if (watching) require(c.expected == std::max(head, s.receipt), "read snapshot changed");
                else require(s.receipt && c.expected == s.receipt, "expired read receipt");
            } else require(c.op == "write" && c.session.empty() && !c.expected, "unknown operation");
            require(!c.entries.empty(), "empty batch");
            auto dim = dimension;
            std::size_t next = high;
            for (const auto& e : c.entries) {
                name(e.key);
                if (watching) {
                    require(!e.erase && e.text.empty() && e.inputs.empty() && e.vector.empty(), "expected key only");
                    p.ids.push_back(visible(b, e.key, head));
                    continue;
                }
                require(!guarded || s.seen.contains(e.key), "read destination before publication");
                require(e.erase ? e.text.empty() && e.inputs.empty() && e.vector.empty() : !e.text.empty(),
                        "invalid entry");
                if (!e.vector.empty()) {
                    require(!dimension || model == c.target, "embedding model mismatch");
                    if (!dim) dim = e.vector.size();
                    require(dim == e.vector.size(), "vector dimension mismatch");
                    (void)Packed(e.vector);
                }
                if (!e.erase) ++next;
                require(next <= UINT32_MAX, "too many records");
                const Id id = e.erase ? 0 : static_cast<Id>(next);
                require(p.changes.emplace(e.key, id).second, "duplicate key in batch");
                p.ids.push_back(id);
            }
            if (watching) {
                if (c.op == "work") {
                    const std::set<Id> distinct(p.ids.begin(), p.ids.end());
                    require(!distinct.contains(0) && distinct.size() == p.ids.size(), "expected distinct live keys");
                }
                return p;
            }
        }

        // Retire the full transitive closure, but only inside the target view.
        std::vector<Id> work;
        for (const auto& [key, id] : p.changes)
            if (Id old = visible(b, key, head)) work.push_back(old);
        while (!work.empty()) {
            Id old = work.back();
            work.pop_back();
            if (!p.removed.insert(old).second) continue;
            for (Id child : doc(old).children)
                if (contains(view, child)) work.push_back(child);
        }
        for (const auto& [key, id] : p.changes) {
            if (!id || id > high) continue;
            for (Id input : doc(id).record.inputs) {
                const auto& source = doc(input).record.key;
                auto it = p.changes.find(source);
                require(it == p.changes.end() ? contains(view, input) && !p.removed.contains(input)
                                              : it->second == input, "merge lost a dependency");
            }
        }
        for (const auto& e : c.entries) {
            for (Id input : e.inputs) {
                require(input && contains(view, input) && !p.removed.contains(input), "stale or foreign input");
                if (guarded) require(s.seen.contains(doc(input).record.key), "input was not observed");
            }
            // Validate submitted quotes after receipt and liveness checks.
            // Replaying older journals must not impose new constraints.
            if (appending && e.key.starts_with(claims::prefix) && e.text.starts_with(claims::quoted)) {
                claims::sources(e.text, e.inputs, [&](const claims::Source& source, std::size_t i) {
                    source.read(doc(e.inputs[i]).record, e.inputs, i);
                });
            }
        }
        return p;
    }

    Result apply(const Command& c, const Plan& p, Revision seq, off_t offset, std::size_t len) {
        auto& b = branches.at(c.branch);
        if (c.op == "fork") {
            Branch child;
            child.parent = &b;
            child.base = b.head();
            child.views = {{seq, b.at(b.head())}};
            branches.emplace(c.target, std::move(child));
        } else if (c.op == "observe" || c.op == "work" || c.op == "ack") {
            if (c.op == "work") {
                learn(seq, p.ids);
                // A fork pins the parent's head, including the action stream.
                b.views.emplace(seq, b.at(b.head()));
            }
            auto& s = sessions[{c.branch, c.session}];
            for (const auto& e : c.entries) s.seen[e.key] = visible(b, e.key, b.head());
            if (c.op == "ack")
                for (auto& [key, id] : s.seen) id = visible(b, key, b.head());
            s.receipt = seq;
        } else {
            for (const auto& e : c.entries) {
                if (e.erase) continue;
                const Id id = docs.size() < checkpointed ? static_cast<Id>(docs.size() + 1) : index.append(e.text);
                if (!dimension && (!e.vector.empty() || (id <= recovering.size() && !recovering[id-1].data.empty())))
                    model = c.target;
                if (!e.vector.empty()) {
                    dimension = e.vector.size();
                    Packed packed(e.vector);
                    dense_rows.push_back({id, nullptr, vectors.size(), static_cast<float>(1 / packed.norm)});
                    vectors.insert(vectors.end(), packed.data.begin(), packed.data.end());
                } else if (id <= recovering.size()) attach(id, recovering[id - 1]);
                Id old = visible(b, e.key, b.head());
                insert_doc({++high, e.key, e.text, e.inputs, 0}, old ? doc(old).identity : 0);
            }
            std::vector<Id> add, remove;
            for (auto id : p.removed) remove.push_back(ordinal(id));
            for (const auto& [key, id] : p.changes) {
                if (id) add.push_back(ordinal(id));
                b.keys[key].emplace_back(seq, id);
                if (b.parent) b.edited.insert(key);
            }
            const auto next = index.fork(b.at(b.head()), remove, add);
            b.views.emplace(seq, next);
            if (c.op == "merge") branches.at(c.target).merged = true;
            if (c.op == "publish") {
                auto& s = sessions.at({c.branch, c.session});
                for (const auto& [key, id] : p.changes) s.seen[key] = id;
                s.receipt = seq;
            }
        }
        Result result{seq, p.ids};
        if (!requests.emplace(c.request, Saved{offset, len, result}).second) corrupt();
        return result;
    }

    void sync(bool writer) {
        if (failed) throw std::runtime_error("reopen failed agent store");
        try {
            journal.follow(writer, [&](Revision seq, off_t offset, Bytes body) {
                if (is_checkpoint(body)) {
                    checkpointed = restore_segment(body, checkpointed, nullptr);
                    if (checkpointed > docs.size()) corrupt();
                    return;
                }
                auto c = decode(body);
                apply(c, plan(c), seq, offset, body.size());
            });
        } catch (...) {
            failed = true;
            throw;
        }
    }
    template<class F> auto transaction(bool writer, F run) {
        journal.check_owner();
        if (!writer) {
            // If a foreign writer starts after the size check this read is
            // linearized before it. Local memory remains pinned by the lock.
            std::shared_lock read_lock(mutex);
            if (!failed && journal.current()) return run();
        }
        std::lock_guard lock(mutex);
        auto lease = journal.lease(writer);
        sync(writer);
        return run();
    }
    enum class Selection { standard, complete, replies, speaker };
    std::vector<Passage> excerpts(const Branch& b, Revision at, const std::string& query, std::size_t k,
                                  std::size_t budget, Selection mode) const;
    std::string snapshot(Revision cutoff) const;
    void restore(Bytes body, off_t offset);
    Revision horizon(Revision rev) const {
        require(!rev || rev >= floor, "revision expired");
        require(rev < journal.next(), "future revision");
        return rev ? rev : journal.next() - 1;
    }
};

// Compaction is explicit, under the same writer lease as publication.
// Keep an anchor view at the cutoff and all later changes. A fork may
// still need a much older key version to detect a three-way merge conflict.
std::string Store::Impl::snapshot(Revision cutoff) const {
    Encoder out;
    out.bytes = base_magic;
    out.number(cutoff);
    out.small(high);
    out.small(dimension);
    out.text(model);
    std::map<const Branch*, std::string> names;
    std::map<const Branch*, std::set<Revision>> pins;
    for (const auto& [key, b] : branches) {
        names[&b] = key;
        pins[&b].insert(cutoff);
        if (b.parent) pins[b.parent].insert(b.base);
    }
    std::vector<bool> keep(docs.size() + 1);
    Encoder state;
    state.number(branches.size());
    for (const auto& [key, b] : branches) {
        state.text(key);
        state.text(b.parent ? names.at(b.parent) : "");
        state.number(b.base);
        state.small(b.merged);
        state.number(b.edited.size());
        for (const auto& item : b.edited) state.text(item);
        state.number(b.keys.size());
        for (const auto& [item, versions] : b.keys) {
            state.text(item);
            for (auto it = versions.begin(); it != versions.end(); ++it) {
                const auto next = std::next(it);
                auto pin = pins.at(&b).lower_bound(it->first);
                if (next != versions.end() && it->first < cutoff &&
                    (pin == pins.at(&b).end() || *pin >= next->first)) continue;
                state.number(it->first);
                state.small(it->second);
            }
            state.number(0);
        }
        auto it = b.views.upper_bound(cutoff);
        if (it != b.views.begin()) --it;
        state.number(std::distance(it, b.views.end()));
        View previous = 0;
        for (; it != b.views.end(); ++it) {
            state.number(it->first);
            index.difference(previous, it->second, [&](Id local, bool add) {
                if (add) keep[local] = true;
                state.small(docs[local - 1].record.id);
                state.small(add);
            });
            state.small(0);
            previous = it->second;
        }
    }
    state.number(sessions.size());
    for (const auto& [key, session] : sessions) {
        state.text(key.first);
        state.text(key.second);
        state.number(session.receipt);
        state.number(session.seen.size());
        for (const auto& [item, id] : session.seen) {
            state.text(item);
            state.small(id);
            if (id) keep[ordinal(id)] = true;
        }
    }
    // Input IDs always precede their conclusions. Backward closure retains
    // provenance even for an invalidated observation awaiting acknowledgment.
    for (auto i = docs.size(); i; --i)
        if (keep[i])
            for (auto parent : docs[i - 1].record.inputs) keep[ordinal(parent)] = true;
    out.number(std::count(keep.begin(), keep.end(), true));
    for (std::size_t i = 1; i <= docs.size(); ++i) {
        if (!keep[i]) continue;
        const auto& r = docs[i - 1].record;
        out.small(r.id);
        out.text(r.key);
        out.text(r.text);
        out.number(r.inputs.size());
        for (Id input : r.inputs) out.small(input);
        pack_view(out, vector_at(i));
    }
    out.bytes.append(state.bytes);
    out.number(requests.size());
    for (const auto& [key, saved] : requests) {
        out.text(key);
        if (saved.result.revision < cutoff) {
            // A retired ID can never turn a delayed retry into a new write.
            out.number(0);
            continue;
        }
        out.number(saved.result.revision);
        out.number(saved.result.ids.size());
        for (auto id : saved.result.ids) out.small(id);
        out.text(journal.read(saved.offset, saved.length));
    }
    // Retained work receipts already contain the complete event stream.
    // Only stable identities need extra storage. Old snapshots omit this tail.
    if (!work_keys.empty())
        for (std::size_t i = 1; i <= docs.size(); ++i)
            if (keep[i]) out.small(docs[i-1].identity);
    return std::move(out.bytes);
}

void Store::Impl::restore(Bytes body, off_t offset) {
    Decoder in{body.substr(base_magic.size())};
    floor = in.number();
    high = in.small();
    dimension = in.small();
    model = in.text();
    if (dimension > max_dimension || !floor) corrupt();
    const auto count = in.number(high);
    docs.reserve(count);
    for (std::size_t i = 1; i <= count; ++i) {
        auto id = in.small();
        if (id > high || id <= (docs.empty() ? 0 : docs.back().record.id)) corrupt();
        Record r{id, in.text(), in.text(), {}, 0};
        r.inputs.resize(in.number(max_items));
        for (auto& input : r.inputs) input = in.small();
        attach(i, unpack_view(in));
        if (i > checkpointed) index.append(r.text);
        insert_doc(std::move(r));
    }
    for (auto n = in.number(); n; --n) {
        auto& b = branches[in.text()];
        auto parent = in.text();
        if (!parent.empty()) b.parent = &branches[parent];
        b.base = in.number();
        b.merged = in.small();
        for (auto m = in.number(); m; --m) b.edited.insert(in.text());
        for (auto m = in.number(); m; --m) {
            auto& versions = b.keys[in.text()];
            while (auto rev = in.number()) versions.emplace_back(rev, in.small());
        }
        b.views.clear();
        View view = 0;
        for (auto m = in.number(); m; --m) {
            const auto rev = in.number();
            std::vector<Id> remove, add;
            while (auto id = in.small()) (in.small() ? add : remove).push_back(ordinal(id));
            view = index.fork(view, remove, add);
            b.views.emplace(rev, view);
        }
        if (b.views.empty()) corrupt();
    }
    for (auto n = in.number(); n; --n) {
        auto& s = sessions[{in.text(), in.text()}];
        s.receipt = in.number();
        for (auto m = in.number(); m; --m) {
            auto key = in.text();
            s.seen.emplace(std::move(key), in.small());
        }
    }
    std::map<Revision, const Result*> actions;
    for (auto n = in.number(); n; --n) {
        auto& saved = requests[in.text()];
        saved.result.revision = in.number();
        if (!saved.result.revision) continue;
        saved.result.ids.resize(in.number(max_items));
        for (auto& id : saved.result.ids) id = in.small();
        saved.length = in.number(max_frame);
        saved.offset = offset + (body.size() - in.bytes.size());
        Decoder command{in.take(saved.length)};
        if (command.text() == "work") actions.emplace(saved.result.revision, &saved.result);
    }
    if (!in.bytes.empty()) {
        for (auto& d : docs) {
            d.identity = in.small();
            if (!d.identity || d.identity > d.record.id) corrupt();
        }
    }
    if (!in.bytes.empty()) corrupt();
    for (auto [seq, result] : actions) learn(seq, result->ids);
}

Revision Store::compact(Revision keep) {
    auto& s = *impl_;
    require(keep > 0, "retain at least one revision");
    return s.transaction(true, [&] {
        auto last = s.journal.next() - 1;
        if (!last) return Revision{0};
        auto cutoff = std::max(s.floor, last > keep ? last - keep + 1 : Revision{1});
        s.journal.replace(s.snapshot(cutoff));
        return cutoff;
    });
}

Store::Store(const std::string& path) : impl_(std::make_unique<Impl>(path)) {}
Store::~Store() = default;
// A generated vector is derived data. Compare the user's original write
// before contacting the encoder, including when the service is unavailable.
static bool same_generated(Command a, Command b) {
    if (a.target.empty() || (a.op != "write" && a.op != "publish")) return false;
    for (auto& e : a.entries) e.vector.clear();
    for (auto& e : b.entries) e.vector.clear();
    return encode(a) == encode(b);
}

std::optional<Result> Store::prior(const Command& c) {
    auto& s = *impl_;
    return s.transaction(false, [&]() -> std::optional<Result> {
        auto it = s.requests.find(c.request);
        if (it == s.requests.end()) {
            require(!s.dimension || c.target == s.model, "embedding model mismatch");
            return {};
        }
        auto& old = it->second;
        require(old.length, "request expired");
        require(same_generated(c, decode(s.journal.read(old.offset, old.length))),
                "request ID reused with different arguments");
        s.journal.flush();
        return old.result;
    });
}

Result Store::commit(const Command& c) {
    auto& s = *impl_;
    const auto body = encode(c);
    return s.transaction(true, [&] {
        if (auto it = s.requests.find(c.request); it != s.requests.end()) {
            auto& old = it->second;
            require(old.length, "request expired");
            auto original = s.journal.read(old.offset, old.length);
            require(original == body || same_generated(c, decode(original)),
                    "request ID reused with different arguments");
            s.journal.flush();
            return old.result;
        }
        const auto p = s.plan(c, true);
        const auto seq = s.journal.next();
        try {
            auto offset = s.journal.append(body);
            return s.apply(c, p, seq, offset, body.size());
        } catch (...) {
            s.failed = true;
            throw;
        }
    });
}
std::size_t Store::checkpoint() {
    auto& s = *impl_;
    return s.transaction(true, [&] {
        auto start = s.checkpointed;
        while (s.checkpointed < s.docs.size()) {
            Id count = static_cast<Id>(std::min<std::size_t>(max_segment_docs, s.docs.size() - s.checkpointed));
            std::string bytes;
            for (;;) {
                try {
                    bytes = segment(s.index, s.checkpointed, s.checkpointed + count,
                                    [&](Id id) { return s.vector_at(id); });
                    break;
                } catch (const std::length_error&) {
                    if (count == 1) throw;
                    count /= 2;
                }
            }
            try {
                s.journal.append(bytes);
            } catch (...) {
                s.failed = true;
                throw;
            }
            s.checkpointed += count;
        }
        return s.checkpointed - start;
    });
}
Status Store::status(const std::string& branch, const std::string& agent) {
    auto& s = *impl_;
    return s.transaction(false, [&] { return s.status(s.branches.at(branch), s.session(branch, agent)); });
}
Record Store::get(const std::string& branch, const std::string& key, Revision rev) {
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto& b = s.branches.at(branch);
        auto at = s.horizon(rev);
        b.at(at);
        return s.read(key, s.visible(b, key, at));
    });
}
Entry Entry::relation(const std::string& scope, const std::string& subject, const std::string& relation,
                      const std::vector<std::string>& sources) {
    return claims::declare(scope, subject, relation, sources);
}
Entry Entry::quoted_relation(const std::string& scope, const std::string& subject, const std::string& relation,
                             const std::vector<Report>& quotes) {
    return claims::cite(scope, subject, relation, quotes);
}
Report Record::quote(const std::string& value, std::optional<std::size_t> offset) const {
    return claims::quote(id, key, text, 0, value, offset);
}
Report Passage::quote(const std::string& value, std::optional<std::size_t> position) const {
    require(offset <= source_bytes && text.size() <= source_bytes-offset, "invalid passage");
    return claims::quote(id, key, text, offset, value, position);
}

Resolution Store::resolve(const std::string& branch, const std::string& scope, const std::string& subject,
                          const std::vector<std::string>& path, Revision rev) {
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        const auto view = b.at(at);
        claims::Scratch scratch;
        return claims::follow(at, scope, subject, path, scratch, [&](const std::string& key) -> const Record* {
            auto id = b.raw(key, at);
            return id && s.contains(view, id) ? &s.doc(id).record : nullptr;
        });
    });
}

RelationBatch Store::resolve_many(const std::string& branch, const std::string& scope,
                                  std::vector<std::string> subjects, const std::vector<std::string>& path,
                                  Revision rev) {
    require(!subjects.empty(), "expected at least one subject");
    require(!path.empty() && path.size() <= claims::limit/2, "expected 1 to 50 relations");
    claims::field(scope);
    for (const auto& part : path) claims::field(part);
    name(branch);
    constexpr auto row_bytes = sizeof(std::string)+sizeof(RelationBatch::Row);
    require(subjects.size() <= max_frame/row_bytes, "batch too large");
    std::unordered_set<std::string_view> seen;
    seen.reserve(subjects.size());
    std::size_t bytes = subjects.size()*row_bytes;
    for (const auto& subject : subjects) {
        claims::field(subject);
        bytes += subject.size();
        require(bytes <= max_frame, "batch too large");
        require(seen.insert(subject).second, "expected distinct subjects");
    }
    auto query = std::make_shared<RelationBatch::Query>(impl_->origin, branch, scope, std::move(subjects), path, bytes);
    return evaluate(std::move(query), nullptr, rev);
}

RelationBatch Store::refresh(const std::string& branch, const RelationBatch& prior, Revision rev) {
    require(prior.query_ && prior.query_->owner == impl_->origin && prior.query_->branch == branch,
            "batch belongs to another store or branch");
    return evaluate(prior.query_, &prior, rev);
}

RelationBatch Store::evaluate(std::shared_ptr<const RelationBatch::Query> query, const RelationBatch* prior,
                              Revision rev) {
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(query->branch);
        const auto view = b.at(at);
        auto lookup = [&](const std::string& key) -> const Record* {
            auto id = b.raw(key, at);
            return id && s.contains(view, id) ? &s.doc(id).record : nullptr;
        };
        RelationBatch out;
        out.query_ = query;
        out.revision_ = at;
        if (prior) {
            require(prior->revision_ <= at, "batch is newer than the requested revision");
            out.since_ = prior->revision_;
        }
        const auto n = query->subjects.size();
        out.rows_.reserve(n);
        if (prior) {
            out.live_.reserve(prior->live_.size());
            out.absent_.reserve(prior->absent_.size());
            out.values_.reserve(prior->values_.size());
        }
        // Charge retained payload, not traversals. Never truncate a proof
        // to fit a batch. Split large collections into separate questions.
        claims::Scratch scratch;
        std::size_t live = 0, absent = 0;
        for (std::size_t i = 0; i < n; ++i) {
            const auto& subject = query->subjects[i];
            bool reuse = false;
            if (prior) {
                const auto& old = prior->rows_[i];
                auto a = prior->live_.begin()+live, z = prior->live_.begin()+old.live_end;
                // IDs are immutable and a view has at most one live ID per
                // key. A missing input has no ID, so check its key instead.
                reuse = std::all_of(a, z, [&](Id id) { return s.contains(view, id); });
                for (auto pos = absent; reuse && pos < old.absent_end; ) {
                    scratch.address.assign(prior->absent_.c_str()+pos);
                    reuse = !lookup(scratch.address);
                    pos += scratch.address.size()+1;
                }
                if (reuse) {
                    out.live_.insert(out.live_.end(), a, z);
                    out.absent_.append(prior->absent_, absent, old.absent_end-absent);
                    if (auto value = prior->value(i)) out.values_.append(*value);
                    out.rows_.push_back({out.live_.size(), out.absent_.size(), out.values_.size(), old.conflict, false});
                }
                live = old.live_end;
                absent = old.absent_end;
            }
            if (!reuse) {
                // Record *all* lookups including a failed step. A conflict
                // can clear and a missing report can arrive on a later edit.
                auto record = [&](const auto& key) {
                    const auto* hit = lookup(key);
                    if (hit) out.live_.push_back(hit->id);
                    else out.absent_.append(key).push_back('\0');
                    return hit;
                };
                auto answer = claims::follow<claims::Detail::summary>(at, query->scope, subject, query->relations,
                                                                     scratch, record);
                if (!answer.value.empty()) out.values_.append(answer.value);
                out.rows_.push_back({out.live_.size(), out.absent_.size(), out.values_.size(),
                                     answer.conflict, true});
            }
            require(query->fixed_bytes+out.values_.size()+out.absent_.size()+out.live_.size()*sizeof(Id) <= max_frame,
                    "batch too large");
        }
        return out;
    });
}

Interval Store::interval(const std::string& branch, const std::string& start_key, const std::string& end_key,
                         Revision rev) {
    name(start_key);
    name(end_key);
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        b.at(at);
        const auto start = s.visible(b, start_key, at), end = s.visible(b, end_key, at);
        require(start && end, "expected two live event keys");
        return EventIndex::interval(at, s.doc(start).record, s.doc(end).record);
    });
}
Timeline Store::timeline(const std::string& branch, const std::string& scope, const std::string& start,
                         const std::string& end, Revision rev, Revision since) {
    name(scope);
    require(scope.front() != '/' && scope.back() != '/' && scope.find("//") == std::string::npos &&
            scope.find_first_not_of(" \r\n\t") != std::string::npos, "expected a nonempty collection path");
    if (!start.empty()) calendar::require_day(start);
    if (!end.empty()) calendar::require_day(end);
    require(end.empty() || start < end, "expected start before end");
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        const auto view = b.at(at);
        require(!since || s.horizon(since) <= at, "comparison revision is later than the result");
        auto read = [&](Id id) -> const Record& { return s.docs.at(id - 1).record; };
        auto out = s.events.query(s.index, view, at, scope, start, end, read);
        if (since) {
            auto counterpart = [&](const auto& key, bool added) {
                return s.ordinal(s.visible(b, key, added ? since : at));
            };
            out.delta = EventIndex::changes(s.index, b.at(since), view, since, scope, start, end, read, counterpart);
        }
        return out;
    });
}
std::vector<Suggestion> Store::suggest(const std::string& branch, const std::string& key,
                                       std::size_t k, Revision rev) {
    name(key);
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto& b = s.branches.at(branch);
        const auto at = s.horizon(rev);
        b.at(at);
        const auto id = s.visible(b, key, at);
        auto inherited = [&](Revision event) {
            if (s.branches.size() == 1) return event <= at;
            auto until = at;
            for (auto p = &b; p && event <= until; p = p->parent) {
                if (p->views.contains(event)) return true;
                until = p->base;
            }
            return false;
        };
        auto live = [&](Id identity) {
            auto now = s.visible(b, s.work_keys.at(identity), at);
            return now && s.doc(now).identity == identity;
        };
        std::vector<Suggestion> out;
        for (auto h : s.work.predict(key, id ? s.doc(id).identity : 0, k, inherited, live)) {
            const auto& item = s.work_keys.at(h.identity);
            out.push_back({item, s.visible(b, item, at), h.latest, h.support, h.depth, h.exact, h.weight});
        }
        return out;
    });
}
std::vector<Passage> Store::Impl::excerpts(const Branch& b, Revision at, const std::string& query, std::size_t k,
                                           std::size_t budget, Selection mode) const {
    const auto view = b.at(at);
    std::vector<Passage> out;
    if (!budget || !k || query.empty()) return out;
    auto content = [&](teresis::Id id) -> Bytes { return docs.at(id - 1).record.text; };
    const auto limit = std::min(k, budget);
    const bool exchange = mode == Selection::replies || mode == Selection::speaker;
    const auto pool = exchange || (mode == Selection::complete && limit > 1) ? std::max(ranking_pool, limit) : limit;
    auto hits = rank(index, view, forms, content, query, pool);
    if (hits.empty()) return out;
    if (exchange) {
        const auto read = [&](Id id) -> const Record& { return docs.at(id-1).record; };
        const auto lookup = [&](const std::string& key) { return ordinal(visible(b, key, at)); };
        const auto role = mode == Selection::speaker ? conversation::speaker(query) : conversation::Role::unspecified;
        hits = conversation::exchanges(hits, role, read, lookup);
    }
    Focus focus(index, view, forms, query);
    std::vector<std::size_t> limits(std::min(limit, hits.size()));
    // After substitution share only the freed bytes. Reallocating from
    // scratch could take a rounding byte away from a complete record.
    auto distribute = [&](std::size_t available) {
        if (!available) return;
        std::vector<std::pair<std::size_t, std::size_t>> sizes;
        for (std::size_t i = 0; i < limits.size(); ++i) {
            const auto size = content(hits[i].id).size();
            if (size > limits[i]) sizes.emplace_back(size - limits[i], i);
        }
        std::sort(sizes.begin(), sizes.end());
        auto remaining = sizes.size();
        for (auto [size, pos] : sizes) {
            auto bytes = std::min(size, available / remaining);
            limits[pos] += bytes;
            available -= bytes;
            --remaining;
        }
    };
    distribute(budget);
    if (mode == Selection::complete) {
        distribute(focus.prefer_complete(index, view, forms, hits, limits, content));
    }
    for (std::size_t i = 0; i < limits.size(); ++i) {
        const auto& r = docs.at(hits[i].id - 1).record;
        auto [offset, length] = focus.select(r.text, limits[i]);
        if (length) out.push_back({r.id, r.key, r.text.substr(offset, length), offset, r.text.size()});
    }
    return out;
}

std::vector<Passage> Store::passages(const std::string& branch, const std::string& query,
                                      std::size_t k, std::size_t budget, Revision rev, bool prefer_complete) {
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto mode = prefer_complete ? Impl::Selection::complete : Impl::Selection::standard;
        return s.excerpts(s.branches.at(branch), s.horizon(rev), query, k, budget, mode);
    });
}

std::vector<Passage> Store::conversation(const std::string& branch, const std::string& query,
                                         std::size_t k, std::size_t budget, Revision rev, bool speaker_first) {
    require(!query.empty() && query.size() <= 16000 && k && k <= 20 && budget && budget <= 4096,
            "expected a bounded question, 1 to 20 results and 1 to 4096 bytes");
    auto& s = *impl_;
    return s.transaction(false, [&] {
        const auto mode = speaker_first ? Impl::Selection::speaker : Impl::Selection::replies;
        return s.excerpts(s.branches.at(branch), s.horizon(rev), query, k, budget, mode);
    });
}

std::vector<Record> Store::search(const std::string& branch, const std::string& text,
                                  const std::vector<float>& vector, std::size_t k, Revision rev,
                                  bool expanded, const std::string& model) {
    auto& s = *impl_;
    Packed query(vector);
    return s.transaction(false, [&] {
        const auto view = s.branches.at(branch).at(s.horizon(rev));
        require(query.data.empty() || !s.dimension || model == s.model, "embedding model mismatch");
        require(query.data.empty() || !s.dimension || query.data.size() == s.dimension,
                "vector dimension mismatch");
        std::vector<Index::Hit> hits;
        if (expanded && !text.empty()) {
            auto content = [&](teresis::Id id) -> Bytes { return s.docs.at(id - 1).record.text; };
            for (auto h : rank(s.index, view, s.forms, content, text, k)) hits.emplace_back(h.id, h.score);
        } else hits = s.index.search(view, text, k);
        if (!query.data.empty() && k) {
            static auto batch = kernels::select_dot_batch_q127();
            const auto better = [](auto a, auto b) {
                return a.second != b.second ? a.second > b.second : a.first < b.first;
            };
            std::vector<Index::Hit> dense;
            constexpr std::size_t chunk = 64;
            const std::int8_t* pointers[chunk];
            float norms[chunk], scores[chunk];
            Id ids[chunk];
            std::size_t used = 0;
            auto flush = [&] {
                batch(query.data.data(), pointers, norms, used, s.dimension, 1 / query.norm, scores);
                for (std::size_t i = 0; i < used; ++i) {
                    Index::Hit hit{ids[i], scores[i]};
                    if (dense.size() == k) {
                        if (!better(hit, dense.front())) continue;
                        std::pop_heap(dense.begin(), dense.end(), better);
                        dense.pop_back();
                    }
                    dense.push_back(hit);
                    std::push_heap(dense.begin(), dense.end(), better);
                }
                used = 0;
            };
            for (const auto& row : s.dense_rows) {
                if (!s.index.contains(view, row.ordinal)) continue;
                pointers[used] = row.mapped ? reinterpret_cast<const std::int8_t*>(row.mapped)
                                            : s.vectors.data() + row.offset;
                norms[used] = row.inverse;
                ids[used++] = row.ordinal;
                if (used == chunk) flush();
            }
            if (used) flush();
            std::sort_heap(dense.begin(), dense.end(), better);
            if (text.empty()) hits = std::move(dense);
            else {
                std::unordered_map<Id, double> fusion;
                for (const auto* list : {&hits, &dense})
                    for (std::size_t i = 0; i < list->size(); ++i)
                        fusion[(*list)[i].first] += 1.0 / (61.0 + i);
                hits.assign(fusion.begin(), fusion.end());
                std::sort(hits.begin(), hits.end(), better);
                if (hits.size() > k) hits.resize(k);
            }
        }
        std::vector<Record> records;
        for (auto [id, score] : hits) {
            records.push_back(s.docs.at(id - 1).record);
            records.back().score = score;
        }
        return records;
    });
}
} // namespace teresis::agent
