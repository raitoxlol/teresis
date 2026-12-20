#include "checkpoint.h"
#include "ranking.h"
#include <shared_mutex>

#include <map>
#include <mutex>
#include <set>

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
    Journal journal;
    std::shared_mutex mutex;
    bool failed = false;
    Forms forms;
    Index index{tokenize, [this](const auto& word) { register_form(forms, word); }};
    // Dense scans never touch text, keys or adjacency lists.
    std::vector<std::int8_t> vectors;
    std::vector<Id> vector_ids;
    std::vector<float> inverse_norms;
    Id checkpointed = 0;
    std::vector<Document> docs;
    std::size_t dimension = 0;
    std::map<std::string, Branch> branches{{"main", Branch{}}};
    std::map<std::pair<std::string, std::string>, Session> sessions;
    std::unordered_map<std::string, Saved> requests;

    explicit Impl(const std::string& path) : journal(path) {
        auto lock = journal.lease(false);
        auto mapping = journal.map();
        struct Frame { Revision seq; off_t offset; Bytes body; };
        std::vector<Frame> frames;
        journal.follow(false, [&](Revision seq, off_t offset, Bytes body) {
            if (body.starts_with(checkpoint_magic))
                checkpointed = restore_segment(body, checkpointed, &index);
            else frames.push_back({seq, offset, body});
        }, mapping.bytes());
        for (const auto& frame : frames) {
            auto c = decode(frame.body);
            apply(c, plan(c), frame.seq, frame.offset, frame.body.size());
        }
        if (docs.size() < checkpointed) corrupt();
    }

    const Document& doc(Id id) const { return docs.at(id - 1); }
    Id visible(const Branch& b, const std::string& key, Revision rev) const {
        Id id = b.raw(key, rev);
        return id && index.contains(b.at(rev), id) ? id : 0;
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
                    if (!visited.insert(old).second || index.contains(b.at(b.head()), old)) continue;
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
    Plan plan(const Command& c) const {
        name(c.request); name(c.branch);
        const auto& b = branches.at(c.branch);
        const auto& s = session(c.branch, c.session);
        const auto head = b.head();
        const auto view = b.at(head);
        Plan p;
        const bool watching = c.op == "observe", guarded = c.op == "publish";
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
                require(!id || index.contains(child.at(child.head()), id), "stale branch result");
                p.changes.emplace(key, id);
            }
        } else {
            require(c.target.empty(), "unexpected target");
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
            std::size_t next = docs.size();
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
            if (watching) return p;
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
                if (index.contains(view, child)) work.push_back(child);
        }
        for (const auto& [key, id] : p.changes) {
            if (!id || id > docs.size()) continue;
            for (Id input : doc(id).record.inputs) {
                const auto& source = doc(input).record.key;
                auto it = p.changes.find(source);
                require(it == p.changes.end() ? index.contains(view, input) && !p.removed.contains(input)
                                              : it->second == input, "merge lost a dependency");
            }
        }
        for (const auto& e : c.entries) {
            for (Id input : e.inputs) {
                require(input && index.contains(view, input) && !p.removed.contains(input), "stale or foreign input");
                if (guarded) require(s.seen.contains(doc(input).record.key), "input was not observed");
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
        } else if (c.op == "observe" || c.op == "ack") {
            auto& s = sessions[{c.branch, c.session}];
            for (const auto& e : c.entries) s.seen[e.key] = visible(b, e.key, b.head());
            if (c.op == "ack")
                for (auto& [key, id] : s.seen) id = visible(b, key, b.head());
            s.receipt = seq;
        } else {
            for (const auto& e : c.entries) {
                if (e.erase) continue;
                const Id id = docs.size() < checkpointed ? static_cast<Id>(docs.size() + 1) : index.append(e.text);
                if (!e.vector.empty()) {
                    dimension = e.vector.size();
                    Packed packed(e.vector);
                    vectors.insert(vectors.end(), packed.data.begin(), packed.data.end());
                    vector_ids.push_back(id);
                    inverse_norms.push_back(static_cast<float>(1 / packed.norm));
                }
                docs.push_back({{id, e.key, e.text, e.inputs, 0}, {}});
                for (Id input : e.inputs) docs[input - 1].children.push_back(id);
            }
            std::vector<Id> add, remove(p.removed.begin(), p.removed.end());
            for (const auto& [key, id] : p.changes) {
                if (id) add.push_back(id);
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
                if (body.starts_with(checkpoint_magic)) {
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
    Revision horizon(Revision rev) const {
        require(rev < journal.next(), "future revision");
        return rev ? rev : journal.next() - 1;
    }
};

Store::Store(const std::string& path) : impl_(std::make_unique<Impl>(path)) {}
Store::~Store() = default;
Result Store::commit(const Command& c) {
    auto& s = *impl_;
    const auto body = encode(c);
    return s.transaction(true, [&] {
        if (auto it = s.requests.find(c.request); it != s.requests.end()) {
            auto& old = it->second;
            require(old.length == body.size() && s.journal.read(old.offset, old.length) == body,
                    "request ID reused with different arguments");
            s.journal.flush();
            return old.result;
        }
        const auto p = s.plan(c);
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
                    bytes = segment(s.index, s.checkpointed, s.checkpointed + count);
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
std::vector<Record> Store::search(const std::string& branch, const std::string& text,
                                  const std::vector<float>& vector, std::size_t k, Revision rev,
                                  bool expanded) {
    auto& s = *impl_;
    Packed query(vector);
    return s.transaction(false, [&] {
        const auto view = s.branches.at(branch).at(s.horizon(rev));
        require(query.data.empty() || !s.dimension || query.data.size() == s.dimension,
                "vector dimension mismatch");
        std::vector<Index::Hit> hits;
        if (expanded && !text.empty()) {
            auto content = [&](teresis::Id id) -> Bytes { return s.doc(id).record.text; };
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
            for (std::size_t i = 0; i < s.vector_ids.size(); ++i) {
                if (!s.index.contains(view, s.vector_ids[i])) continue;
                pointers[used] = s.vectors.data() + i * s.dimension;
                norms[used] = s.inverse_norms[i];
                ids[used++] = s.vector_ids[i];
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
            records.push_back(s.doc(id).record);
            records.back().score = score;
        }
        return records;
    });
}
} // namespace teresis::agent
