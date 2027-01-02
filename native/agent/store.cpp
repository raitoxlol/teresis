#include "relations.h"
#include "timeline.h"
#include "checkpoint.h"
#include "model.h"
#include "passages.h"
#include "conversation.h"
#include "work.h"
#include <bit>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <exception>
#include <future>
#include <shared_mutex>
#ifdef __GLIBC__
#include <malloc.h>
#endif

#include <map>
#include <mutex>
#include <set>
#include <unordered_set>

namespace teresis::agent {
namespace {
using Keys = std::map<std::string, Id>;
using History = std::vector<std::pair<Revision, Id>>;
constexpr Id removal = Id{1} << 31;
constexpr Id max_docs = removal - 1;

// Keep one live view per branch and a log of what each revision changed.
// History costs a few bytes per edit instead of a bitmap directory per revision.
struct Branch {
    // Branches live in a stable, append-only map. Forks pin a revision of
    // their parent instead of copying every key into a new dictionary.
    const Branch* parent = nullptr;
    Revision base = 0;
    bool merged = false;
    Id number = 0;
    View live;
    Layered<LogRow> log;
    Layered<Id> changes;
    // Versions added since the image. Older ones are looked up on disk.
    std::unordered_map<std::string, History> keys;

    Revision head() const { return log.back().revision; }
    bool replay_from_empty(std::uint64_t end) const {
        // Forks inherit membership and compaction can discard the initial edits.
        return end < changes.size() - end && !parent && log[0].revision == 0;
    }
    std::uint64_t end(Revision rev) const {
        std::size_t low = 0, high = log.size();
        if (rev >= head()) return changes.size();
        while (low < high) {
            const auto mid = (low + high) / 2;
            if (log[mid].revision <= rev) low = mid + 1;
            else high = mid;
        }
        if (!low) throw std::invalid_argument("revision predates branch");
        return log[low - 1].end;
    }
    bool recorded(Revision rev) const {
        std::size_t low = 0, high = log.size();
        while (low < high) {
            const auto mid = (low + high) / 2;
            if (log[mid].revision < rev) low = mid + 1;
            else high = mid;
        }
        return low < log.size() && log[low].revision == rev;
    }
};
struct Pinned {
    std::optional<View> old;
    const View* now;
    Pinned(const Branch& b, Revision rev, const Index& index) : now(&b.live) {
        const auto end = b.end(rev);
        if (end == b.changes.size()) return;
        if (b.replay_from_empty(end)) {
            old.emplace();
            for (std::uint64_t i = 0; i < end; ++i) {
                const auto change = b.changes[i], id = change & ~removal;
                old->set(id, !(change & removal), index.lengths[id]);
            }
        } else {
            old = b.live;
            for (auto i = b.changes.size(); i-- > end;) {
                const auto change = b.changes[i], id = change & ~removal;
                old->set(id, change & removal, index.lengths[id]);
            }
        }
        now = &*old;
    }
    Pinned(const Pinned&) = delete;
    operator const View&() const { return *now; }
};

struct Session {
    Revision receipt = 0;
    Keys seen;

    // Only observe and ack can advance the receipt past the branch head.
    // Both leave every observation current. Equality is unsafe: publish
    // can invalidate a watched dependent at the very same revision.
    bool known_current(const Branch& branch) const { return receipt > branch.head(); }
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
// At most `limit` bytes, ending on a whole UTF-8 character.
Bytes clip(Bytes text, std::size_t limit) {
    if (text.size() <= limit) return text;
    while (limit && (static_cast<unsigned char>(text[limit]) & 0xC0) == 0x80) --limit;
    return text.substr(0, limit);
}
struct Document {
    Record record;
    Id identity; // Stable across edits, fresh after deletion or invalidation.
    std::uint64_t text; // Offset in the journal.
};
struct Saved {
    std::uint64_t offset;
    std::size_t length;
    Result result;
    Id sum;
};
// Platform reader-writer locks may let a steady stream of readers starve a
// writer. New readers step aside once a writer is waiting.
class Gate {
    std::mutex turn_;
    std::shared_mutex state_;
    std::atomic<bool> waiting_ = false;
public:
    void lock() {
        std::lock_guard turn(turn_);
        waiting_ = true;
        state_.lock();
        waiting_ = false;
    }
    void unlock() { state_.unlock(); }
    void lock_shared() {
        if (waiting_) std::lock_guard turn(turn_);
        state_.lock_shared();
    }
    void unlock_shared() { state_.unlock_shared(); }
};
// One caller waiting for its command to become durable.
struct Ticket {
    const Command& command;
    std::optional<Id> expected_id;
    std::optional<Revision> expected_head;
    const std::optional<ExactMatch>& match;
    std::string body;
    Places places;
    Result result{};
    std::exception_ptr error;
    bool done = false;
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
// A generated vector is derived data. Compare the user's original write
// before contacting the encoder, including when the service is unavailable.
static bool same_generated(Command a, Command b) {
    if (a.target.empty() || (a.op != "write" && a.op != "publish")) return false;
    for (auto& e : a.entries) e.vector.clear();
    for (auto& e : b.entries) e.vector.clear();
    return encode(a) == encode(b);
}
} // namespace

struct Store::Impl {
    // Never reuse a batch after close, compaction or opening a different
    // journal with coincidentally identical revision and record numbers.
    std::shared_ptr<const RelationBatch::Origin> origin = std::make_shared<RelationBatch::Origin>();
    Journal journal;
    // Bodies of records in the image. Pinned, so a replaced file stays readable.
    std::unique_ptr<Journal::Mapping> mapping;
    std::shared_ptr<const Image> image;
    // Taken in this order. The first covers the file and all writers. The
    // second covers memory and is never held across a flush by a commit.
    std::mutex writing;
    Gate mutex;
    std::mutex queueing;
    std::condition_variable settled;
    std::deque<Ticket*> queue;
    bool leading = false;
    std::atomic<bool> failed = false, committing = false;
    std::atomic<Revision> durable = 0;
    std::uint64_t replayed = 0;

    Index index;
    // Dense scans never touch text, keys or adjacency lists.
    Layered<std::int8_t> vectors;
    Layered<Id> ordinals;
    Layered<float> inverses;
    std::vector<VectorView> recovering;
    const std::int8_t* vector_row(std::size_t row) const {
        const auto known = ordinals.base.size();
        return row < known ? vectors.base.data() + row * dimension
                           : vectors.tail.data() + (row - known) * dimension;
    }
    VectorView vector_at(Id ordinal) const {
        std::size_t low = 0, high = ordinals.size();
        while (low < high) {
            const auto mid = (low + high) / 2;
            if (ordinals[mid] < ordinal) low = mid + 1;
            else high = mid;
        }
        if (low == ordinals.size() || ordinals[low] != ordinal) return {};
        if (image) image->check({Part::vectors});
        return {{reinterpret_cast<const char*>(vector_row(low)), dimension}, inverses[low]};
    }
    void attach(Id ordinal, VectorView v) {
        if (v.data.empty()) return;
        if (dimension && dimension != v.data.size()) corrupt();
        dimension = v.data.size();
        ordinals.push_back(ordinal);
        inverses.push_back(v.inverse);
        const auto* data = reinterpret_cast<const std::int8_t*>(v.data.data());
        vectors.tail.insert(vectors.tail.end(), data, data + v.data.size());
    }

    // Public IDs never change. The compact index has dense local ordinals.
    Id high = 0;
    Revision floor = 0;
    std::span<const DocRow> rows;
    std::vector<Document> tail;
    std::unordered_map<Id, std::vector<Id>> adopted; // Children added since the image.
    std::size_t size() const { return rows.size() + tail.size(); }
    Id id_at(Id local) const {
        return local <= rows.size() ? rows[local - 1].id : tail.at(local - 1 - rows.size()).record.id;
    }
    Id ordinal(Id id) const {
        if (!id) return 0;
        if (id <= size() && id_at(id) == id) return id;
        Id low = 1, high = static_cast<Id>(size() + 1);
        while (low < high) {
            const auto mid = low + (high - low) / 2;
            if (id_at(mid) < id) low = mid + 1;
            else high = mid;
        }
        return low <= size() && id_at(low) == id ? low : 0;
    }
    const Document* recent(Id local) const {
        return local > rows.size() ? &tail.at(local - 1 - rows.size()) : nullptr;
    }
    const DocRow& row(Id local) const {
        if (!local) throw std::out_of_range("unknown record");
        return rows[local - 1];
    }
    Bytes text(Id local) const {
        if (const auto* d = recent(local)) return d->record.text;
        const auto& r = row(local);
        const auto all = mapping->bytes();
        if (r.text > all.size() || r.length > all.size() - r.text) corrupt();
        const auto body = all.substr(r.text, r.length);
        // Opening skips the covered prefix. Check each body when it is used.
        if (crc(body) != r.sum) corrupt();
        return body;
    }
    Bytes key(Id local) const {
        if (const auto* d = recent(local)) return d->record.key;
        const auto& r = row(local);
        return image->text({r.key, r.key_length, 0});
    }
    // A local ordinal always names the same key for this Impl's lifetime.
    // Keep only sparse prefix candidates, never a branch view or a text match.
    struct PrefixCandidates {
        std::string prefix;
        std::size_t scanned = 0;
        std::vector<Id> locals;
    };
    std::mutex prefix_mutex;
    PrefixCandidates prefixes[2];
    unsigned victim = 0;

    std::optional<Id> sparse_exact(const Branch& b, Bytes prefix, Bytes body) {
        // Readers share the store gate. Fall back to the live scan if busy.
        std::unique_lock lock(prefix_mutex, std::try_to_lock);
        if (!lock) return {};
        if (prefixes[1 - victim].prefix == prefix) victim = 1 - victim;
        auto& slot = prefixes[victim];
        victim = 1 - victim;
        if (slot.prefix != prefix) slot = PrefixCandidates{std::string(prefix), 0, {}};
        constexpr std::size_t limit = 4096;
        if (slot.locals.size() > limit) return {};
        while (slot.scanned < size()) {
            const Id local = slot.scanned + 1;
            if (key(local).starts_with(prefix)) {
                slot.locals.push_back(local);
                if (slot.locals.size() > limit) return {};
            }
            ++slot.scanned;
        }
        for (auto it = slot.locals.rbegin(); it != slot.locals.rend(); ++it) {
            if (b.live.contains(*it) && text(*it) == body) return id_at(*it);
        }
        return Id{0};
    }
    Id exact_id(const Branch& b, Bytes prefix, Bytes body) {
        // Newest first like browse. Only read bodies under this prefix.
        for (auto i = b.live.words; i;) {
            auto bits = b.live.word(--i);
            while (bits) {
                const auto bit = std::bit_width(bits) - 1;
                bits ^= std::uint64_t{1} << bit;
                const auto local = i * 64 + bit;
                if (!local || local > size()) corrupt();
                if (key(local).starts_with(prefix) && text(local) == body) return id_at(local);
            }
            // Let recent hits finish without building anything. Avoid indexing
            // a large history or unrelated branches for a small live view.
            if (i + 2 == b.live.words && b.live.count >= 4096 && b.live.count >= size() / 4 &&
                !prefix.empty() && prefix.size() <= 128) {
                if (auto hit = sparse_exact(b, prefix, body)) return *hit;
            }
        }
        return 0;
    }
    std::span<const Id> inputs(Id local) const {
        if (const auto* d = recent(local)) return d->record.inputs;
        const auto& r = row(local);
        return image->rows<Id>(Part::inputs, r.inputs, r.input_count);
    }
    Id identity(Id local) const {
        const auto* d = recent(local);
        return d ? d->identity : row(local).identity;
    }
    template<class F> void children(Id id, F f) const {
        const auto local = ordinal(id);
        if (local && local <= rows.size()) {
            const auto all = image->rows<Id>(Part::children);
            const auto first = rows[local - 1].children;
            const auto last = local < rows.size() ? rows[local].children : all.size();
            if (first > last || last > all.size()) corrupt();
            for (auto i = std::size_t{first}; i < last; ++i) f(all[i]);
        }
        if (auto it = adopted.find(id); it != adopted.end()) for (Id child : it->second) f(child);
    }
    claims::Evidence evidence(Id id) const {
        const auto local = ordinal(id);
        return {id, key(local), text(local), inputs(local)};
    }
    Record record(Id id) const {
        const auto local = ordinal(id);
        if (const auto* d = local ? recent(local) : nullptr) return d->record;
        const auto in = inputs(local);
        return {id, std::string(key(local)), std::string(text(local)), {in.begin(), in.end()}, 0};
    }
    bool contains(const View& view, Id id) const {
        const auto local = ordinal(id);
        return local && view.contains(local);
    }
    void insert_doc(Record record, std::uint64_t text, Id identity = 0) {
        const auto id = record.id;
        for (Id input : record.inputs) {
            if (!ordinal(input)) corrupt();
            adopted[input].push_back(id);
        }
        tail.push_back({std::move(record), identity ? identity : id, text});
    }
    struct Nearest {
        std::vector<Index::Hit> hits;
        double mean = 0; // Over every visible vector.
    };
    static bool better(const Index::Hit& a, const Index::Hit& b) {
        return a.second != b.second ? a.second > b.second : a.first < b.first;
    }
    Nearest nearest(const View& view, const Packed& query, std::size_t k) const {
        Nearest out;
        auto& best = out.hits;
        if (image) image->check({Part::vectors});
        static const auto batch = kernels::select_dot_batch_q127();
        constexpr std::size_t chunk = 64;
        const std::int8_t* pointers[chunk];
        float norms[chunk], scores[chunk];
        Id ids[chunk];
        std::size_t used = 0, seen = 0;
        auto flush = [&] {
            batch(query.data.data(), pointers, norms, used, dimension, 1 / query.norm, scores);
            seen += used;
            for (std::size_t i = 0; i < used; ++i) {
                out.mean += scores[i];
                Index::Hit hit{ids[i], scores[i]};
                if (best.size() == k) {
                    if (!better(hit, best.front())) continue;
                    std::pop_heap(best.begin(), best.end(), better);
                    best.pop_back();
                }
                best.push_back(hit);
                std::push_heap(best.begin(), best.end(), better);
            }
            used = 0;
        };
        for (std::size_t row = 0; row < ordinals.size(); ++row) {
            const auto id = ordinals[row];
            if (!view.contains(id)) continue;
            pointers[used] = vector_row(row);
            norms[used] = inverses[row];
            ids[used++] = id;
            if (used == chunk) flush();
        }
        if (used) flush();
        std::sort_heap(best.begin(), best.end(), better);
        if (seen) out.mean /= static_cast<double>(seen);
        return out;
    }
    double similarity(const Packed& query, Id local) const {
        const auto v = vector_at(local);
        if (v.data.empty()) return -1;
        static const auto batch = kernels::select_dot_batch_q127();
        const auto* row = reinterpret_cast<const std::int8_t*>(v.data.data());
        float out = 0;
        batch(query.data.data(), &row, &v.inverse, 1, dimension, 1 / query.norm, &out);
        return out;
    }
    // Keys that differ only in a final number form a thread, such as chat/7:12
    // and chat/7:13. The home is the shared part. Other keys have none.
    struct Line { std::string_view home; std::int64_t number = 0; };
    static Line line(std::string_view key) {
        const auto cut = key.find_last_of(":/#");
        if (cut == key.npos) return {};
        const auto digits = key.substr(cut + 1);
        std::int64_t number = 0;
        if (digits.empty() || digits.size() > 15) return {};
        for (char c : digits) {
            if (c < '0' || c > '9') return {};
            number = number * 10 + (c - '0');
        }
        return {key.substr(0, cut + 1), number};
    }
    // Neighbors are looked up by number, so the cost does not grow with the
    // store, and edits or other writers never separate them.
    template<class F> void beside(const Branch& branch, Revision rev, const View& view, Id local, int each, F visit) const {
        const auto own = key(local);
        const auto [home, number] = line(own);
        if (home.empty()) return;
        const auto digits = own.substr(home.size());
        const bool padded = digits.size() > 1 && digits.front() == '0';
        std::string other;
        for (int side : {-1, 1})
            for (int step = 1, found = 0; step <= 8 && found < each; ++step) {
                const auto next = number + side * step;
                if (next < 0) break;
                const auto spelled = std::to_string(next);
                other.assign(home);
                if (padded && spelled.size() < digits.size()) other.append(digits.size() - spelled.size(), '0');
                other += spelled;
                const auto id = ordinal(raw(branch, other, rev));
                if (id && view.contains(id)) visit(id, ++found, side);
            }
    }
    Id checkpointed = 0;
    std::size_t dimension = 0;
    std::string model;
    std::map<std::string, Branch> branches;
    std::map<std::pair<std::string, std::string>, Session> sessions;
    std::unordered_map<std::string, Saved> requests;

    EventIndex events;
    // Versions recorded in the image for one branch and key.
    std::span<const Version> versions(const Branch& b, const std::string& key) const {
        if (!image) return {};
        const auto* r = image->find<KeyRow>(Part::keys, Part::key_slots, hash(key, b.number),
            [&](const KeyRow& k) { return k.branch == b.number && image->text(k.key) == key; });
        if (!r) return {};
        return image->rows<Version>(Part::history, r->history, r->count);
    }
    Id raw(const Branch& start, const std::string& key, Revision rev) const {
        for (auto branch = &start; branch; branch = branch->parent) {
            if (auto it = branch->keys.find(key); it != branch->keys.end()) {
                const auto& h = it->second;
                auto after = std::upper_bound(h.begin(), h.end(), std::pair{rev, UINT32_MAX});
                if (after != h.begin()) return std::prev(after)->second;
            }
            const auto old = versions(*branch, key);
            auto after = std::upper_bound(old.begin(), old.end(), rev,
                                          [](Revision r, const Version& v) { return r < v.revision; });
            if (after != old.begin()) return std::prev(after)->id;
            rev = branch->base;
        }
        return 0;
    }
    // Every key edited in one branch with its versions, oldest first.
    template<class F> void each_key(const Branch& b, F f) const {
        if (image) for (const auto& r : branch_keys(b)) {
            const std::string key(image->text(r.key));
            History all;
            for (const auto& v : image->rows<Version>(Part::history, r.history, r.count)) all.emplace_back(v.revision, v.id);
            if (auto it = b.keys.find(key); it != b.keys.end()) all.insert(all.end(), it->second.begin(), it->second.end());
            f(key, all);
        }
        for (const auto& [key, history] : b.keys)
            if (versions(b, key).empty()) f(key, history);
    }
    std::span<const KeyRow> branch_keys(const Branch& b) const {
        const auto all = image->rows<BranchRow>(Part::branches);
        if (b.number >= all.size()) return {};
        return image->rows<KeyRow>(Part::keys, all[b.number].keys, all[b.number].key_count);
    }
    Branch& add_branch(const std::string& name) {
        auto [it, added] = branches.try_emplace(name);
        if (added) it->second.number = static_cast<Id>(branches.size() - 1);
        return it->second;
    }
    const Saved* request(const std::string& name, Saved& scratch) const {
        if (auto it = requests.find(name); it != requests.end()) return &it->second;
        if (!image) return nullptr;
        const auto* r = image->find<RequestRow>(Part::requests, Part::request_slots, hash(name),
            [&](const RequestRow& q) { return image->text(q.name) == name; });
        if (!r) return nullptr;
        const auto ids = image->rows<Id>(Part::request_ids, r->ids, r->count);
        scratch = {r->offset, r->length, {r->revision, {ids.begin(), ids.end()}}, r->sum};
        return &scratch;
    }
    std::string original(const Saved& saved) const {
        auto body = journal.read(saved.offset, saved.length);
        if (crc(body) != saved.sum) corrupt();
        return body;
    }

    mutable std::once_flag recalled;
    mutable WorkHistory work;
    mutable std::unordered_map<Id, std::string> work_keys;
    void recall_work() const {
        std::call_once(recalled, [&] {
            if (!image) return;
            for (const auto& s : image->rows<Str>(Part::work_keys)) work_keys.emplace(s.extra, image->text(s));
            for (const auto& e : image->rows<EventRow>(Part::events)) {
                const auto ids = image->rows<Id>(Part::members, e.first, e.count);
                work.learn(e.revision, {ids.begin(), ids.end()}, [&](Id id) -> const auto& { return work_keys.at(id); });
            }
        });
    }
    void learn(Revision rev, const std::vector<Id>& ids) {
        recall_work();
        std::vector<Id> members;
        members.reserve(ids.size());
        for (auto id : ids) {
            const auto local = ordinal(id);
            if (!local) corrupt();
            work_keys.try_emplace(identity(local), key(local));
            members.push_back(identity(local));
        }
        work.learn(rev, std::move(members), [&](Id id) -> const auto& { return work_keys.at(id); });
    }

    static std::string image_path(const std::string& journal) { return journal + "-index"; }

    enum class Open { cached, replay, verify };
    explicit Impl(const std::string& path, Open mode = Open::cached, bool owner_read = false)
        : journal(path, owner_read || mode == Open::verify, owner_read) {
        auto lock = journal.lease(false);
        if (mode == Open::cached && attach_image(owner_read)) {
            sync(false);
            return;
        }
        auto& root = add_branch("main");
        root.log.push_back({0, 0});
        const auto map = journal.map();
        struct Frame { Revision seq; off_t offset; Bytes body; };
        std::vector<Frame> frames;
        journal.follow(false, [&](Revision seq, off_t offset, Bytes body) -> Revision {
            if (is_checkpoint(body)) {
                checkpointed = restore_segment(body, checkpointed, &index, &recovering);
                return 1;
            }
            frames.push_back({seq, offset, body});
            Revision used = 1;
            if (!body.starts_with(base_magic)) {
                used = ungroup(body).size();
                map->release(body);
            }
            return used;
        }, map->bytes());
        for (const auto& frame : frames) {
            if (frame.body.starts_with(base_magic)) {
                restore(frame.body, frame.offset);
                continue;
            }
            auto seq = frame.seq;
            for (const auto& g : ungroup(frame.body)) {
                auto next = size();
                Places places;
                auto c = decode(g.body, [&](const Entry& e, std::size_t dim) {
                    if (e.erase || e.text.empty()) return false;
                    const auto pos = next++;
                    if (pos >= recovering.size() || recovering[pos].data.empty()) return false;
                    if (recovering[pos].data.size() != dim) corrupt();
                    return true;
                }, &places);
                apply(c, plan(c), seq++, frame.offset + g.offset, g.body, places);
            }
            map->release(frame.body);
        }
        if (size() < checkpointed) corrupt();
        if (mode == Open::verify) {
            // Recovery can ignore an interrupted write. A copy must be complete.
            if (!journal.current()) throw std::runtime_error("incomplete final journal frame");
            if (!journal.installed()) throw Replaced();
        }
        std::vector<VectorView>().swap(recovering);
        durable = journal.next() - 1;
        replayed = durable;
    }

    // Membership of one key's version, without building the older view.
    bool alive(const Branch& b, Id id, Revision rev) const {
        const auto local = ordinal(id);
        if (!local) return false;
        const auto end = b.end(rev);
        // raw() already selected this exact ID at rev. A branch can lose
        // it through an edit or dependency invalidation, but cannot revive it:
        // writes allocate fresh IDs and merges import only child edits.
        if (b.live.contains(local)) return true;
        // Only the nearest change to this version on either side matters.
        if (b.replay_from_empty(end)) {
            for (auto i = end; i-- > 0;) {
                const auto change = b.changes[i];
                if ((change & ~removal) == local) return !(change & removal);
            }
            return false;
        }
        for (auto i = end; i < b.changes.size(); ++i) {
            const auto change = b.changes[i];
            if ((change & ~removal) == local) return change & removal;
        }
        return false;
    }
    Id visible(const Branch& b, const std::string& key, Revision rev) const {
        Id id = raw(b, key, rev);
        return id && alive(b, id, rev) ? id : 0;
    }
    Record read(const std::string& key, Id id) const {
        if (id) return record(id);
        return {0, key, {}, {}, 0};
    }
    const Session& session(const std::string& branch, const std::string& agent, Session& scratch,
                           const Branch* status_branch = nullptr) const {
        auto it = sessions.find({branch, agent});
        if (it != sessions.end()) return it->second;
        if (!image) return scratch;
        const auto all = image->rows<SessionRow>(Part::sessions);
        const auto wanted = std::pair<Bytes, Bytes>{branch, agent};
        auto name = [&](const SessionRow& r) { return std::pair<Bytes, Bytes>{image->text(r.branch), image->text(r.name)}; };
        auto row = std::lower_bound(all.begin(), all.end(), wanted, [&](const auto& r, const auto& w) { return name(r) < w; });
        if (row == all.end() || name(*row) != wanted) return scratch;
        scratch.receipt = row->receipt;
        // Only status can use a receipt alone. Mutations need the full key set.
        if (status_branch && scratch.known_current(*status_branch)) return scratch;
        for (const auto& s : image->rows<Str>(Part::seen, row->seen, row->count))
            scratch.seen.emplace_hint(scratch.seen.end(), image->text(s), s.extra);
        return scratch;
    }
    Session& own_session(const std::string& branch, const std::string& agent) {
        Session scratch;
        const auto& old = session(branch, agent, scratch);
        if (&old == &scratch) return sessions[{branch, agent}] = std::move(scratch);
        return sessions.at({branch, agent});
    }
    // Before a successful session command every observation is current
    // (ack instead refreshes them all). Include the receipt itself because
    // publish may retire watched dependents. The branch log includes those
    // removals, even when their keys weren't named by the writer.
    std::optional<std::size_t> recent_changes(const Branch& b, const Session& s) const {
        if (s.seen.size() < 32 || s.receipt <= b.log[0].revision) return {};
        const auto first = b.end(s.receipt - 1);
        if (b.changes.size() - first >= s.seen.size() / 8) return {};
        return first;
    }
    // A live ID belongs to exactly one key. An overwrite or dependency
    // invalidation removes it from this branch's live view. Check the key
    // too, including when replaying observations loaded from an index.
    Id observed_now(const Branch& b, const std::string& name, Id before) const {
        if (before) {
            const auto local = ordinal(before);
            if (local && b.live.contains(local) && key(local) == name) return before;
        }
        return visible(b, name, b.head());
    }
    bool has_pending(const Branch& b, const Session& s, bool appending) const {
        if (s.known_current(b)) return false;
        if (appending) {
            if (auto first = recent_changes(b, s)) {
                for (auto i = *first; i < b.changes.size(); ++i) {
                    const auto it = s.seen.find(std::string(key(b.changes[i] & ~removal)));
                    if (it != s.seen.end() && visible(b, it->first, b.head()) != it->second) return true;
                }
                return false;
            }
        } else if (replay_unchanged(b, s)) return false;
        return std::any_of(s.seen.begin(), s.seen.end(), [&](const auto& item) {
            return observed_now(b, item.first, item.second) != item.second;
        });
    }
    Status status(const Branch& b, const Session& s) const {
        Status result{b.head(), s.receipt, {}};
        if (s.known_current(b)) return result;
        // An edit can log both removal and insertion, or touch the same
        // key repeatedly. Preserve the full scan's unique, sorted output.
        Keys touched;
        const auto first = recent_changes(b, s);
        if (first) {
            for (auto i = *first; i < b.changes.size(); ++i) {
                const auto it = s.seen.find(std::string(key(b.changes[i] & ~removal)));
                if (it != s.seen.end()) touched.insert(*it);
            }
        }
        for (const auto& [key, before] : first ? touched : s.seen) {
            Id now = observed_now(b, key, before);
            if (now == before) continue;
            Change change{key, before, read(key, now), {}};
            if (before && raw(b, key, b.head()) == before) {
                // Follow invalid dependencies until reaching a key that
                // actually changed. Collapse diamonds without recursion.
                std::set<Id> visited;
                std::vector<Id> stack{before};
                while (!stack.empty()) {
                    Id old = stack.back();
                    stack.pop_back();
                    if (!visited.insert(old).second || contains(b.live, old)) continue;
                    const auto local = ordinal(old);
                    const std::string source(this->key(local));
                    if (raw(b, source, b.head()) != old) {
                        auto current = visible(b, source, b.head());
                        change.causes.push_back({old, read(source, current)});
                    } else {
                        const auto in = inputs(local);
                        stack.insert(stack.end(), in.begin(), in.end());
                    }
                }
            }
            result.pending.push_back(std::move(change));
        }
        return result;
    }

    // An observe or ack leaves all watched keys current. A publish can
    // invalidate a dependent at its own receipt, so exclude logged receipts
    // and receipts whose history was discarded by compaction. Changes include
    // removals from transitive invalidation as well as newly visible records.
    bool replay_unchanged(const Branch& b, const Session& s) const {
        if (s.receipt <= b.log[0].revision || b.recorded(s.receipt)) return false;
        const auto first = b.end(s.receipt);
        if (b.changes.size() - first >= s.seen.size() / 4) return false;
        for (auto i = first; i < b.changes.size(); ++i) {
            if (s.seen.contains(std::string(key(b.changes[i] & ~removal)))) return false;
        }
        return true;
    }

    // All logical checks precede the first write. Replaying the same command
    // reconstructs the same IDs, branch roots and outstanding corrections.
    Plan plan(const Command& c, bool appending = false) const {
        name(c.request); name(c.branch);
        const auto& b = branches.at(c.branch);
        Session unseen;
        const auto& s = session(c.branch, c.session, unseen);
        const auto head = b.head();
        const auto& view = b.live;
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
            // Compaction can drop a stale record and its dependency edges
            // while retaining the key. Preserve ordered errors in that case,
            // and whenever the journal still contains dependencies.
            // Only sample large branches to bound duplicate checks on success.
            unsigned probes = 0;
            if (!floor && head != child.base && adopted.empty() &&
                (child.keys.size() > 128 || (image && branch_keys(child).size() > 128)) &&
                (!image || image->rows<Id>(Part::children).empty()))
                probes = 64;
            each_key(child, [&](const std::string& key, const History& history) {
                if (probes) {
                    --probes;
                    require(raw(b, key, head) == raw(b, key, child.base), "merge conflict");
                }
                p.changes.emplace(key, history.back().second);
            });
            for (const auto& [key, id] : p.changes) {
                require(raw(b, key, head) == raw(b, key, child.base), "merge conflict");
                require(!id || contains(child.live, id), "stale branch result");
            }
        } else {
            // The target of a generated write names its embedding space.
            if (!c.target.empty()) {
                require(guarded || c.op == "write", "unexpected target");
                name(c.target);
            }
            if (watching || guarded || c.op == "ack") {
                name(c.session);
                const bool changed = has_pending(b, s, appending);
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
                require(next <= max_docs, "too many records");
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
            children(old, [&](Id child) {
                if (contains(view, child)) work.push_back(child);
            });
        }
        for (const auto& [key, id] : p.changes) {
            if (!id || id > high) continue;
            for (Id input : inputs(ordinal(id))) {
                const std::string source(this->key(ordinal(input)));
                auto it = p.changes.find(source);
                require(it == p.changes.end() ? contains(view, input) && !p.removed.contains(input)
                                              : it->second == input, "merge lost a dependency");
            }
        }
        for (const auto& e : c.entries) {
            for (Id input : e.inputs) {
                require(input && contains(view, input) && !p.removed.contains(input), "stale or foreign input");
                if (guarded) require(s.seen.contains(std::string(this->key(ordinal(input)))), "input was not observed");
            }
            // Validate submitted quotes after receipt and liveness checks.
            // Replaying older journals must not impose new constraints.
            if (appending && e.key.starts_with(claims::prefix) && e.text.starts_with(claims::quoted)) {
                claims::sources(e.text, e.inputs, [&](const claims::Source& source, std::size_t i) {
                    source.read(evidence(e.inputs[i]), e.inputs, i);
                });
            }
        }
        return p;
    }

    void change(Branch& b, Revision seq, std::span<const Id> remove, std::span<const Id> add) {
        for (Id id : remove) {
            b.live.set(id, false, index.lengths[id]);
            b.changes.push_back(id | removal);
        }
        for (Id id : add) {
            b.live.set(id, true, index.lengths[id]);
            b.changes.push_back(id);
        }
        b.log.push_back({seq, b.changes.size()});
    }
    Result apply(const Command& c, const Plan& p, Revision seq, std::uint64_t offset, Bytes body, const Places& places) {
        auto& b = branches.at(c.branch);
        if (c.op == "fork") {
            auto& child = add_branch(c.target);
            child.parent = &b;
            child.base = b.head();
            child.live = b.live;
            child.log.push_back({seq, 0});
        } else if (c.op == "observe" || c.op == "work" || c.op == "ack") {
            if (c.op == "work") {
                learn(seq, p.ids);
                // A fork pins the parent's head, including the action stream.
                b.log.push_back({seq, b.changes.size()});
            }
            auto& s = own_session(c.branch, c.session);
            for (const auto& e : c.entries) s.seen[e.key] = visible(b, e.key, b.head());
            if (c.op == "ack") {
                if (auto first = recent_changes(b, s)) {
                    for (auto i = *first; i < b.changes.size(); ++i) {
                        auto it = s.seen.find(std::string(key(b.changes[i] & ~removal)));
                        if (it != s.seen.end()) it->second = visible(b, it->first, b.head());
                    }
                } else {
                    for (auto& [key, id] : s.seen) id = observed_now(b, key, id);
                }
            }
            s.receipt = seq;
        } else {
            for (std::size_t i = 0; i < c.entries.size(); ++i) {
                const auto& e = c.entries[i];
                if (e.erase) continue;
                const Id id = size() < checkpointed ? static_cast<Id>(size() + 1) : index.append(e.text);
                if (!dimension && (!e.vector.empty() || (id <= recovering.size() && !recovering[id-1].data.empty())))
                    model = c.target;
                if (!e.vector.empty()) {
                    const Packed packed(e.vector);
                    attach(id, {{reinterpret_cast<const char*>(packed.data.data()), packed.data.size()},
                                static_cast<float>(1 / packed.norm)});
                } else if (id <= recovering.size()) attach(id, recovering[id - 1]);
                Id old = visible(b, e.key, b.head());
                insert_doc({++high, e.key, e.text, e.inputs, 0}, offset + places.at(i), old ? identity(ordinal(old)) : 0);
            }
            std::vector<Id> add, remove;
            for (auto id : p.removed) remove.push_back(ordinal(id));
            for (const auto& [key, id] : p.changes) {
                if (id) add.push_back(ordinal(id));
                b.keys[key].emplace_back(seq, id);
            }
            change(b, seq, remove, add);
            if (c.op == "merge") branches.at(c.target).merged = true;
            if (c.op == "publish") {
                auto& s = own_session(c.branch, c.session);
                for (const auto& [key, id] : p.changes) s.seen[key] = id;
                s.receipt = seq;
            }
        }
        Result result{seq, p.ids};
        Saved scratch;
        if (request(c.request, scratch)) corrupt();
        requests.emplace(c.request, Saved{offset, body.size(), result, crc(body)});
        return result;
    }

    void sync(bool writer) {
        if (failed) throw std::runtime_error("reopen failed agent store");
        try {
            journal.follow(writer, [&](Revision seq, off_t offset, Bytes body) -> Revision {
                if (is_checkpoint(body)) {
                    checkpointed = restore_segment(body, checkpointed, nullptr);
                    if (checkpointed > size()) corrupt();
                    return 1;
                }
                const auto group = ungroup(body);
                for (std::size_t i = 0; i < group.size(); ++i) {
                    Places places;
                    auto c = decode(group[i].body, &places);
                    apply(c, plan(c), seq + i, offset + group[i].offset, group[i].body, places);
                }
                replayed += group.size();
                return group.size();
            });
            durable = journal.next() - 1;
        } catch (...) {
            failed = true;
            throw;
        }
    }
    template<class F> auto reading(F run, bool exact = false) {
        journal.check_owner();
        {
            // If a foreign writer starts after the size check this read is
            // linearized before it. Our own commits reach memory first and
            // flush after, while reads stay on the last durable revision.
            std::shared_lock<Gate> lock(mutex);
            if (failed) throw std::runtime_error("reopen failed agent store");
            if (committing ? !exact : journal.current()) return run();
        }
        std::lock_guard writer(writing);
        std::lock_guard lock(mutex);
        auto lease = journal.lease(false);
        sync(false);
        return run();
    }
    template<class F> auto exclusive(F run) {
        journal.check_owner();
        std::lock_guard writer(writing);
        std::lock_guard lock(mutex);
        auto lease = journal.lease(true);
        sync(true);
        return run();
    }

    // Whoever gets the writer lock commits everything queued behind it with
    // the same two flushes. Each command keeps its own revision and checks.
    void commit_queued() {
        // Nothing before the try block may allocate. Callers wait on it.
        std::array<Ticket*, 256> room;
        std::span<Ticket*> group;
        {
            std::lock_guard lock(queueing);
            std::size_t bytes = 0;
            while (!queue.empty() && group.size() < room.size()) {
                bytes += queue.front()->body.size() + 8;
                if (!group.empty() && bytes > max_frame / 2) break;
                room[group.size()] = queue.front();
                group = std::span(room).first(group.size() + 1);
                queue.pop_front();
            }
        }
        auto finish = [&](std::exception_ptr error) {
            std::lock_guard lock(queueing);
            for (auto* t : group) {
                if (error && !t->error) t->error = error;
                t->done = true;
            }
        };
        try {
            auto lease = journal.lease(true);
            const bool grouped = group.size() > 1;
            std::vector<Ticket*> accepted;
            std::map<std::uint64_t, const Ticket*> pending;
            bool replies = false;
            {
                std::lock_guard lock(mutex);
                sync(true);
                const auto start = journal.start();
                auto at = start + (grouped ? static_cast<off_t>(group_magic.size()) + 16 : 0);
                for (auto* t : group) {
                    try {
                        Saved scratch;
                        if (const auto* old = request(t->command.request, scratch)) {
                            require(old->length, "request expired");
                            const auto it = pending.find(old->offset);
                            const auto body = it == pending.end() ? original(*old) : it->second->body;
                            require(body == t->body || same_generated(t->command, decode(body)),
                                    "request ID reused with different arguments");
                            t->result = old->result;
                            replies = true;
                            continue;
                        }
                        // Under the writer lease, after earlier tickets in this group.
                        // Only the accepted write belongs in the replayable journal.
                        if (t->expected_id) {
                            const auto& b = branches.at(t->command.branch);
                            require(visible(b, t->command.entries.front().key, b.head()) == *t->expected_id,
                                    "record changed, reload before saving");
                            if (t->expected_head && b.head() != *t->expected_head) {
                                // Unrelated commits do not invalidate a duplicate check.
                                // Recheck it here, after earlier tickets and before applying.
                                require(t->match.has_value(), "record changed, reload before saving");
                                const auto& [prefix, body, id] = *t->match;
                                require(exact_id(b, prefix, body) == id, "record changed, reload before saving");
                            }
                        }
                        const auto p = plan(t->command, true);
                        try {
                            t->result = apply(t->command, p, journal.next() + accepted.size(), at, t->body, t->places);
                        } catch (...) {
                            failed = true;
                            throw;
                        }
                        pending.emplace(at, t);
                        accepted.push_back(t);
                        at += t->body.size() + 8;
                    } catch (...) {
                        t->error = std::current_exception();
                        if (failed) throw;
                    }
                }
                committing = !accepted.empty();
            }
            if (!accepted.empty()) {
                try {
                    if (grouped) {
                        Encoder out;
                        out.bytes = group_magic;
                        out.number(accepted.size());
                        for (const auto* t : accepted) out.text(t->body);
                        journal.append(out.bytes, accepted.size());
                    } else journal.append(accepted.front()->body);
                } catch (...) {
                    failed = true;
                    committing = false;
                    throw;
                }
                durable = journal.next() - 1;
                committing = false;
            } else if (replies) journal.flush();
        } catch (...) {
            finish(std::current_exception());
            return;
        }
        finish(nullptr);
    }

    template<class F> void each_request(F f) const {
        if (image) for (const auto& r : image->rows<RequestRow>(Part::requests)) {
            const auto ids = image->rows<Id>(Part::request_ids, r.ids, r.count);
            f(std::string(image->text(r.name)), Saved{r.offset, r.length, {r.revision, {ids.begin(), ids.end()}}, r.sum});
        }
        for (const auto& [name, saved] : requests) f(name, saved);
    }
    std::map<std::pair<std::string, std::string>, Session> all_sessions() const {
        auto out = sessions;
        if (image) for (const auto& r : image->rows<SessionRow>(Part::sessions)) {
            std::pair<std::string, std::string> name{image->text(r.branch), image->text(r.name)};
            if (out.contains(name)) continue;
            Session scratch;
            session(name.first, name.second, scratch);
            out.emplace(std::move(name), std::move(scratch));
        }
        return out;
    }
    bool attach_image(bool owner_read);
    bool save_image();
    enum class Selection { standard, complete, replies, speaker };
    std::vector<Passage> excerpts(const Branch& b, Revision at, const std::string& query, std::size_t k,
                                  std::size_t budget, Selection mode) const;
    std::string checkpoint_segment(Id count) const {
        const Id after = checkpointed;
        const auto vector = [&](Id id) { return vector_at(id); };
        const auto full = [&] { return segment(index, after, after + count, vector); };

        // For a small edit, reindexing the new text costs less than walking
        // every historical posting. Only use rows indexed by this process.
        // Allow at most one new document per 64 old ones and one byte per
        // old document, capped at 64 KiB to bound temporary indexing work.
        if (after < rows.size() || count > after / 64) return full();
        std::size_t budget = std::min<Id>(after, 65536);
        for (Id i = 0; i < count; ++i) {
            const auto n = text(after + i + 1).size();
            if (n > budget) return full();
            budget -= n;
        }
        Index delta;
        for (Id i = 0; i < count; ++i) delta.append(text(after + i + 1));
        return segment(delta, after, after + count, vector, after);
    }

    std::string snapshot(Revision cutoff) const;
    void restore(Bytes body, off_t offset);
    Revision horizon(Revision rev) const {
        require(!rev || rev >= floor, "revision expired");
        const Revision last = durable;
        require(rev <= last, "future revision");
        return rev ? rev : last;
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
    std::vector<bool> keep(size() + 1);
    Encoder state;
    state.number(branches.size());
    for (const auto& [key, b] : branches) {
        state.text(key);
        state.text(b.parent ? names.at(b.parent) : "");
        state.number(b.base);
        state.small(b.merged);
        std::vector<std::pair<std::string, History>> keys;
        each_key(b, [&](const std::string& item, const History& versions) { keys.emplace_back(item, versions); });
        // Every edit in a child is a merge candidate.
        state.number(b.parent ? keys.size() : 0);
        if (b.parent) for (const auto& [item, versions] : keys) state.text(item);
        state.number(keys.size());
        for (const auto& [item, versions] : keys) {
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
        std::size_t anchor = 0;
        while (anchor + 1 < b.log.size() && b.log[anchor + 1].revision <= cutoff) ++anchor;
        state.number(b.log.size() - anchor);
        state.number(b.log[anchor].revision);
        {
            const Pinned view(b, b.log[anchor].revision, index);
            for (Id local = 1; local <= size(); ++local) {
                if (!view.now->contains(local)) continue;
                keep[local] = true;
                state.small(id_at(local));
                state.small(1);
            }
            state.small(0);
        }
        for (auto i = anchor + 1; i < b.log.size(); ++i) {
            state.number(b.log[i].revision);
            for (auto at = b.log[i - 1].end; at < b.log[i].end; ++at) {
                const auto change = b.changes[at], local = change & ~removal;
                if (!(change & removal)) keep[local] = true;
                state.small(id_at(local));
                state.small(!(change & removal));
            }
            state.small(0);
        }
    }
    const auto everyone = all_sessions();
    state.number(everyone.size());
    for (const auto& [key, session] : everyone) {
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
    for (auto i = size(); i; --i)
        if (keep[i])
            for (auto parent : inputs(i)) keep[ordinal(parent)] = true;
    out.number(std::count(keep.begin(), keep.end(), true));
    for (std::size_t i = 1; i <= size(); ++i) {
        if (!keep[i]) continue;
        const auto in = inputs(i);
        out.small(id_at(i));
        out.text(key(i));
        out.text(text(i));
        out.number(in.size());
        for (Id input : in) out.small(input);
        pack_view(out, vector_at(i));
    }
    out.bytes.append(state.bytes);
    std::size_t total = 0;
    each_request([&](const std::string&, const Saved&) { ++total; });
    out.number(total);
    each_request([&](const std::string& key, const Saved& saved) {
        out.text(key);
        if (saved.result.revision < cutoff) {
            // A retired ID can never turn a delayed retry into a new write.
            out.number(0);
            return;
        }
        out.number(saved.result.revision);
        out.number(saved.result.ids.size());
        for (auto id : saved.result.ids) out.small(id);
        out.text(original(saved));
    });
    // Retained work receipts already contain the complete event stream.
    // Preserve the existing optional identity tail for forks too. A merge can
    // replace a key with a new lifetime without recording the child's erase
    // in the parent. No receipts are needed to query that history.
    recall_work();
    if (branches.size() > 1 || !work_keys.empty())
        for (std::size_t i = 1; i <= size(); ++i)
            if (keep[i]) out.small(identity(i));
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
    tail.reserve(count);
    for (std::size_t i = 1; i <= count; ++i) {
        auto id = in.small();
        if (id > high || id <= (tail.empty() ? 0 : tail.back().record.id)) corrupt();
        Record r{id, in.text(), {}, {}, 0};
        const auto at = offset + (body.size() - in.bytes.size()) + 8;
        r.text = in.text();
        r.inputs.resize(in.number(max_items));
        for (auto& input : r.inputs) input = in.small();
        attach(i, unpack_view(in));
        if (i > checkpointed) index.append(r.text);
        insert_doc(std::move(r), at);
    }
    for (auto n = in.number(); n; --n) {
        auto& b = add_branch(in.text());
        auto parent = in.text();
        if (!parent.empty()) b.parent = &add_branch(parent);
        b.base = in.number();
        b.merged = in.small();
        for (auto m = in.number(); m; --m) in.text();
        for (auto m = in.number(); m; --m) {
            const auto item = in.text();
            auto& versions = b.keys[item];
            while (auto rev = in.number()) {
                const auto id = in.small();
                // Compaction may drop an old record, but never lists another key's.
                const auto local = ordinal(id);
                if (id > high || (local && key(local) != item)) corrupt();
                versions.emplace_back(rev, id);
            }
            if (versions.empty()) corrupt();
        }
        b.log = {};
        for (auto m = in.number(); m; --m) {
            const auto rev = in.number();
            std::vector<Id> remove, add;
            while (auto id = in.small()) {
                const auto local = ordinal(id);
                if (!local) corrupt();
                (in.small() ? add : remove).push_back(local);
            }
            change(b, rev, remove, add);
            // The oldest retained view has no earlier state to return to.
            if (b.log.size() == 1) {
                b.changes = {};
                b.log.tail[0].end = 0;
            }
        }
        if (b.log.empty()) corrupt();
    }
    for (auto n = in.number(); n; --n) {
        auto branch = in.text(), agent = in.text();
        auto& s = sessions[{std::move(branch), std::move(agent)}];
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
        const auto original = in.take(saved.length);
        saved.sum = crc(original);
        Decoder command{original};
        if (command.text() == "work") actions.emplace(saved.result.revision, &saved.result);
    }
    if (!in.bytes.empty()) {
        for (auto& d : tail) {
            d.identity = in.small();
            if (!d.identity || d.identity > d.record.id) corrupt();
        }
    }
    if (!in.bytes.empty()) corrupt();
    for (auto [seq, result] : actions) learn(seq, result->ids);
}

// Map the state of a covered prefix. Only the heads of branches are copied.
bool Store::Impl::attach_image(bool owner_read) {
    auto found = Image::open(image_path(journal.path()), owner_read);
    if (!found) return false;
    const auto& h = found->header();
    try {
        if (!journal.resume(h.marks, h.mark_count, h.end, h.sequence)) return false;
        mapping = journal.map();
        image = std::move(found);
        index.attach(image);
        rows = image->rows<DocRow>(Part::docs);
        floor = h.floor;
        high = h.high;
        dimension = h.dimension;
        checkpointed = h.checkpointed;
        model = image->text(h.model);
        ordinals.base = image->rows<Id>(Part::ordinals);
        inverses.base = image->rows<float>(Part::inverses);
        vectors.base = image->rows<std::int8_t>(Part::vectors);
        if (index.size() != rows.size() || inverses.size() != ordinals.size() || high < rows.size() ||
            vectors.size() != ordinals.size() * dimension) corrupt();
        const auto all = image->rows<BranchRow>(Part::branches);
        std::vector<Branch*> known;
        std::vector<std::shared_ptr<Page>> pages;
        for (const auto& page : image->rows<Page>(Part::pages)) pages.push_back(std::make_shared<Page>(page));
        for (const auto& r : all) {
            auto& b = branches[std::string(image->text(r.name))];
            b.number = static_cast<Id>(known.size());
            known.push_back(&b);
            b.base = r.base;
            b.merged = r.merged;
            b.log.base = image->rows<LogRow>(Part::log, r.log, r.log_count);
            b.changes.base = image->rows<Id>(Part::changes, r.changes, r.change_count);
            b.live.words = r.words;
            b.live.length = r.length;
            b.live.count = r.count;
            for (Id p : image->rows<Id>(Part::directory, r.pages, r.page_count))
                b.live.pages.push_back(p ? pages.at(p - 1) : nullptr);
            if (b.log.empty() || (r.words + 31) / 32 > b.live.pages.size() || r.words > rows.size() / 64 + 1) corrupt();
        }
        if (branches.size() != all.size()) corrupt();
        for (std::size_t i = 0; i < all.size(); ++i)
            if (all[i].parent) known[i]->parent = known.at(all[i].parent - 1);
        return true;
    } catch (...) {
        // Nothing here is authoritative. Let the caller replay a fresh handle.
        if (!owner_read) unlink(image_path(journal.path()).c_str());
        throw;
    }
}

bool Store::Impl::save_image() {
    try {
        if (image) image->check({Part::vectors});
        ImageWriter out(image_path(journal.path()));
        auto& h = out.header;
        h.end = journal.end();
        h.sequence = durable;
        h.floor = floor;
        h.high = high;
        h.dimension = dimension;
        h.checkpointed = checkpointed;
        h.model = out.text(model);
        const auto& marks = journal.marks();
        for (const auto& m : marks.kept) h.marks[h.mark_count++] = m;
        h.marks[h.mark_count++] = marks.last;

        std::vector<Id> pool;
        out.stream(Part::docs, [&](auto emit) {
            std::uint64_t children = 0;
            for (Id i = 1; i <= size(); ++i) {
                DocRow r{};
                const auto* d = recent(i);
                if (d) {
                    r.text = d->text;
                    r.length = d->record.text.size();
                    r.sum = crc(d->record.text);
                } else r = row(i);
                r.id = id_at(i);
                r.identity = identity(i);
                const auto name = out.text(key(i));
                r.key = name.offset;
                r.key_length = name.length;
                const auto in = inputs(i);
                r.inputs = static_cast<Id>(pool.size());
                r.input_count = in.size();
                pool.insert(pool.end(), in.begin(), in.end());
                r.children = static_cast<Id>(children);
                this->children(r.id, [&](Id) { ++children; });
                if (std::max<std::uint64_t>(pool.size(), children) > UINT32_MAX) throw std::length_error("too many inputs");
                emit(&r, sizeof r);
            }
        });
        out.put(Part::inputs, pool);
        out.stream(Part::children, [&](auto emit) {
            for (Id i = 1; i <= size(); ++i) children(id_at(i), [&](Id child) { emit(&child, sizeof child); });
        });
        index.save(out);
        out.stream(Part::vectors, [&](auto emit) { vectors.write(emit); });
        out.stream(Part::ordinals, [&](auto emit) { ordinals.write(emit); });
        out.stream(Part::inverses, [&](auto emit) { inverses.write(emit); });

        std::vector<const std::pair<const std::string, Branch>*> order(branches.size());
        for (const auto& item : branches) order.at(item.second.number) = &item;
        std::vector<BranchRow> table;
        std::vector<LogRow> log;
        std::vector<Id> changes, directory;
        std::vector<Page> pages;
        std::unordered_map<const Page*, Id> shared;
        std::vector<KeyRow> keys;
        std::vector<Version> history;
        std::vector<std::uint64_t> hashes;
        for (const auto* item : order) {
            const auto& [name, b] = *item;
            BranchRow r{};
            r.name = out.text(name);
            r.base = b.base;
            r.parent = b.parent ? b.parent->number + 1 : 0;
            r.merged = b.merged;
            r.log = log.size();
            r.log_count = b.log.size();
            for (std::size_t i = 0; i < b.log.size(); ++i) log.push_back(b.log[i]);
            r.changes = changes.size();
            r.change_count = b.changes.size();
            for (std::size_t i = 0; i < b.changes.size(); ++i) changes.push_back(b.changes[i]);
            r.words = b.live.words;
            r.length = b.live.length;
            r.count = b.live.count;
            r.pages = directory.size();
            r.page_count = b.live.pages.size();
            for (const auto& page : b.live.pages) {
                Id at = 0;
                if (page) {
                    auto [it, added] = shared.try_emplace(page.get(), static_cast<Id>(pages.size() + 1));
                    if (added) pages.push_back(*page);
                    at = it->second;
                }
                directory.push_back(at);
            }
            r.keys = keys.size();
            each_key(b, [&](const std::string& key, const History& versions) {
                keys.push_back({out.text(key), history.size(), static_cast<Id>(versions.size()), b.number});
                hashes.push_back(hash(key, b.number));
                for (auto [rev, id] : versions) history.push_back({rev, id, 0});
            });
            r.key_count = keys.size() - r.keys;
            table.push_back(r);
        }
        out.put(Part::branches, table);
        out.put(Part::log, log);
        out.put(Part::changes, changes);
        out.put(Part::directory, directory);
        out.put(Part::pages, pages);
        out.put(Part::key_slots, slots(keys.size(), [&](auto i) { return hashes[i]; }));
        out.put(Part::keys, keys);
        out.put(Part::history, history);

        std::vector<SessionRow> people;
        std::vector<Str> seen;
        for (const auto& [name, s] : all_sessions()) {
            people.push_back({out.text(name.first), out.text(name.second), s.receipt, seen.size(), s.seen.size()});
            for (const auto& [key, id] : s.seen) {
                seen.push_back(out.text(key));
                seen.back().extra = id;
            }
        }
        out.put(Part::sessions, people);
        out.put(Part::seen, seen);

        std::vector<RequestRow> replies;
        std::vector<Id> ids;
        hashes.clear();
        each_request([&](const std::string& name, const Saved& s) {
            replies.push_back({out.text(name), s.result.revision, s.offset, s.length, ids.size(),
                               static_cast<Id>(s.result.ids.size()), s.sum});
            ids.insert(ids.end(), s.result.ids.begin(), s.result.ids.end());
            hashes.push_back(hash(name));
        });
        out.put(Part::request_slots, slots(replies.size(), [&](auto i) { return hashes[i]; }));
        out.put(Part::requests, replies);
        out.put(Part::request_ids, ids);

        recall_work();
        std::vector<EventRow> events;
        std::vector<Id> members;
        std::vector<Str> names;
        for (const auto& e : work.events()) {
            events.push_back({e.revision, members.size(), e.members.size()});
            members.insert(members.end(), e.members.begin(), e.members.end());
        }
        for (const auto& [id, key] : work_keys) {
            names.push_back(out.text(key));
            names.back().extra = id;
        }
        out.put(Part::events, events);
        out.put(Part::members, members);
        out.put(Part::work_keys, names);
        out.finish();
        // Compaction removes the old image under an exclusive lease. Never
        // bring back an image of a journal it has already replaced.
        auto lease = journal.lease(false);
        if (!journal.installed()) return false;
        out.install();
        return true;
    } catch (const std::exception&) {
        return false; // A read-only folder or full disk only costs speed.
    }
}

Revision Store::compact(Revision keep) {
    auto& s = *impl_;
    require(keep > 0, "retain at least one revision");
    return s.exclusive([&] {
        auto last = s.journal.next() - 1;
        if (!last) return Revision{0};
        auto cutoff = std::max(s.floor, last > keep ? last - keep + 1 : Revision{1});
        const auto body = s.snapshot(cutoff);
        // The image holds keys and words that this pass is retiring.
        const auto old = Impl::image_path(s.journal.path());
        if (unlink(old.c_str()) && errno != ENOENT) syscheck(-1);
        s.journal.replace(body);
        return cutoff;
    });
}

Store::Store(const std::string& path) : Store(path, false) {}

Store::Store(const std::string& path, bool owner_read) {
    const auto open = [&] {
        try {
            return std::make_unique<Impl>(path, Impl::Open::cached, owner_read);
        } catch (const Replaced&) {
            throw;
        } catch (const std::exception&) {
            // An owner lookup must never bypass a refused index or change files.
            if (owner_read) throw;
            // Replay everything. This also reports real damage in the journal.
            return std::make_unique<Impl>(path, Impl::Open::replay);
        }
    };
    // Another process may compact between finding the file and locking it.
    // Each retry needs one more finished compaction, so this does not spin.
    const auto settle = [&] {
        for (int left = 100;; --left) {
            try {
                return open();
            } catch (const Replaced&) {
                if (!left) throw;
            }
        }
    };
    impl_ = settle();
    if (owner_read) return;
    // Pay for a new image only when the next session would replay enough to
    // notice. Then drop the replayed copy and share the mapped one.
    const auto covered = impl_->durable - impl_->replayed;
    const auto revision_limit = std::clamp<Revision>(covered / 16, 256, 2048);
    // A bulk import can put thousands of records in each revision. Count
    // only the unmapped tail and amortize rewriting a large existing image.
    const auto record_limit = std::max<std::size_t>(16 * 1024, impl_->rows.size() / 16);
    if (impl_->replayed < revision_limit && impl_->tail.size() < record_limit) return;
    if (!impl_->save_image()) return;
    impl_ = settle();
#ifdef __GLIBC__
    malloc_trim(0);
#endif
}
Store::~Store() = default;

bool Store::index() {
    auto& s = *impl_;
    s.journal.check_owner();
    std::lock_guard writer(s.writing);
    std::lock_guard lock(s.mutex);
    {
        auto lease = s.journal.lease(false);
        s.sync(false);
    }
    // Other processes keep writing. Anything newer is replayed on open.
    return s.save_image();
}

void Store::verify() {
    auto& s = *impl_;
    s.journal.check_owner();
    const Impl fresh(s.journal.path(), Impl::Open::replay);
}

Revision Store::verify_file(const std::string& path) {
    const Impl fresh(path, Impl::Open::verify);
    return fresh.durable;
}

std::vector<Record> Store::lookup_file(const std::string& path, const std::string& query, std::size_t limit) {
    Store store(path, true);
    if (query.empty()) return store.browse("main", limit, 0).first;
    return store.search("main", query, {}, limit, 0, false, {}, true);
}

std::optional<Result> Store::prior(const Command& c) {
    auto& s = *impl_;
    return s.reading([&]() -> std::optional<Result> {
        Saved scratch;
        const auto* old = s.request(c.request, scratch);
        if (!old) {
            require(!s.dimension || c.target == s.model, "embedding model mismatch");
            return {};
        }
        require(old->length, "request expired");
        require(same_generated(c, decode(s.original(*old))), "request ID reused with different arguments");
        s.journal.flush();
        return old->result;
    }, true);
}

Result Store::commit(const Command& c, std::optional<Id> expected_id, std::optional<Revision> expected_head,
                     std::optional<ExactMatch> match) {
    auto& s = *impl_;
    s.journal.check_owner();
    if (expected_head) require(expected_id.has_value(), "expected a replacement guard");
    if (expected_id) require(c.op == "write" && c.entries.size() == 1, "expected one replacement");
    if (match) require(expected_head.has_value(), "expected a lookup revision");
    Ticket ticket{c, expected_id, expected_head, match, {}, {}, {}, nullptr, false};
    ticket.body = encode(c, &ticket.places);
    // One caller leads. The rest sleep until their own result is ready, so
    // everyone who arrives during a flush shares the next one.
    std::unique_lock lock(s.queueing);
    s.queue.push_back(&ticket);
    while (!ticket.done) {
        if (s.leading) {
            s.settled.wait(lock);
            continue;
        }
        s.leading = true;
        lock.unlock();
        {
            std::lock_guard writer(s.writing);
            s.commit_queued();
        }
        lock.lock();
        s.leading = false;
        s.settled.notify_all();
    }
    lock.unlock();
    if (ticket.error) std::rethrow_exception(ticket.error);
    return std::move(ticket.result);
}
std::size_t Store::checkpoint() {
    auto& s = *impl_;
    return s.exclusive([&] {
        s.index.ready();
        auto start = s.checkpointed;
        while (s.checkpointed < s.size()) {
            Id count = static_cast<Id>(std::min<std::size_t>(max_segment_docs, s.size() - s.checkpointed));
            std::string bytes;
            for (;;) {
                try {
                    bytes = s.checkpoint_segment(count);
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
            s.durable = s.journal.next() - 1;
            s.checkpointed += count;
        }
        return s.checkpointed - start;
    });
}
Status Store::status(const std::string& branch, const std::string& agent) {
    auto& s = *impl_;
    return s.reading([&] {
        Session scratch;
        const auto& b = s.branches.at(branch);
        return s.status(b, s.session(branch, agent, scratch, &b));
    }, true);
}
Record Store::get(const std::string& branch, const std::string& key, Revision rev) {
    auto& s = *impl_;
    return s.reading([&] {
        const auto& b = s.branches.at(branch);
        const auto at = s.horizon(rev);
        b.end(at);
        return s.read(key, s.visible(b, key, at));
    });
}
std::optional<Record> Store::by_id(const std::string& branch, Id id) {
    auto& s = *impl_;
    return s.reading([&]() -> std::optional<Record> {
        if (!s.contains(s.branches.at(branch).live, id)) return {};
        return s.record(id);
    }, true);
}
std::pair<Revision, std::optional<Record>> Store::find_exact(const std::string& branch,
                                                              const std::string& prefix, const std::string& text) {
    auto& s = *impl_;
    return s.reading([&]() -> std::pair<Revision, std::optional<Record>> {
        const auto& b = s.branches.at(branch);
        const auto id = s.exact_id(b, prefix, text);
        return {b.head(), id ? std::optional(s.record(id)) : std::nullopt};
    }, true);
}

std::pair<std::vector<Record>, std::size_t> Store::browse(const std::string& branch, std::size_t limit,
                                                         std::size_t offset) {
    auto& s = *impl_;
    return s.reading([&] {
        const auto& view = s.branches.at(branch).live;
        std::vector<Record> records;
        // The bitmap uses dense local ordinals, always ordered by public ID.
        for (auto i = view.words; i && records.size() < limit && offset < view.count;) {
            auto bits = view.word(--i);
            const auto count = static_cast<std::size_t>(std::popcount(bits));
            if (offset >= count) {
                offset -= count;
                continue;
            }
            while (bits && records.size() < limit) {
                const auto bit = std::bit_width(bits) - 1;
                bits ^= std::uint64_t{1} << bit;
                if (offset) --offset;
                else {
                    const auto local = i * 64 + bit;
                    if (!local || local > s.size()) corrupt();
                    records.push_back(s.record(s.id_at(static_cast<Id>(local))));
                }
            }
        }
        return std::pair{std::move(records), std::size_t{view.count}};
    }, true);
}

std::vector<Record> Store::history(const std::string& branch, const std::string& key, std::size_t limit) {
    auto& s = *impl_;
    return s.reading([&] {
        const auto& b = s.branches.at(branch);
        const auto first = b.log[0].revision;
        std::vector<Record> records;
        if (!limit) return records;
        Id lifetime = 0;
        Revision newer = 0;
        auto append = [&](Revision revision, Id id) {
            // A still-erased key can be inspected, but don't cross an erase
            // into an earlier use of the same name.
            if (!id) return records.empty();
            const auto local = s.ordinal(id);
            const auto identity = s.identity(local);
            if (lifetime && lifetime != identity) {
                // Single-branch and older compacted journals can omit
                // identities. Only join a demonstrable, uninterrupted edit:
                // the very same command must have retired this version, and
                // the replacement must not have come from another branch.
                if (!s.floor || lifetime != records.back().id) return false;
                const auto end = b.end(newer);
                auto i = b.end(newer - 1);
                while (i < end && b.changes[i] != (local | removal)) ++i;
                if (i == end) return false;
                for (const auto& [_, child] : s.branches)
                    if (child.parent == &b && child.merged &&
                        (child.keys.contains(key) || !s.versions(child, key).empty()) &&
                        s.raw(child, key, child.head()) == records.back().id) return false;
            }
            lifetime = identity;
            newer = revision;
            records.push_back(s.record(id));
            return records.size() < limit;
        };
        // Only include edits made here since the first retained branch view.
        // Older rows can remain pinned solely for another branch's merge.
        if (auto it = b.keys.find(key); it != b.keys.end()) {
            for (auto v = it->second.rbegin(); v != it->second.rend() && v->first > first; ++v)
                if (!append(v->first, v->second)) return records;
        }
        const auto old = s.versions(b, key);
        for (auto v = old.rbegin(); v != old.rend() && v->revision > first; ++v)
            if (!append(v->revision, v->id)) return records;
        // A fork starts with its parent's exact snapshot, never later edits.
        if (first) append(first, s.visible(b, key, first));
        return records;
    }, true);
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
    return s.reading([&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        const Pinned view(b, at, s.index);
        claims::Scratch scratch;
        return claims::follow(at, scope, subject, path, scratch, [&](const std::string& key) -> std::optional<claims::Evidence> {
            auto id = s.raw(b, key, at);
            if (!id || !s.contains(view, id)) return {};
            return s.evidence(id);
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
    return s.reading([&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(query->branch);
        // Equal offsets in this branch's append-only change log mean
        // identical visible IDs, including continued absence of missing keys.
        if (prior && prior->revision_ <= at && b.end(prior->revision_) == b.end(at)) {
            auto same = *prior;
            same.since_ = prior->revision_;
            same.revision_ = at;
            same.unchanged_ = true;
            return same;
        }
        const Pinned view(b, at, s.index);
        auto lookup = [&](const std::string& key) -> std::optional<claims::Evidence> {
            auto id = s.raw(b, key, at);
            if (!id || !s.contains(view, id)) return {};
            return s.evidence(id);
        };
        RelationBatch out;
        out.query_ = query;
        out.revision_ = at;
        if (prior) {
            require(prior->revision_ <= at, "batch is newer than the requested revision");
            out.since_ = prior->revision_;
        }
        const auto n = query->subjects.size();
        RelationBatch::Results results;
        const auto* previous = prior ? prior->results_.get() : nullptr;
        results.rows.reserve(n);
        if (prior) {
            results.live.reserve(previous->live.size());
            results.absent.reserve(previous->absent.size());
            results.values.reserve(previous->values.size());
        }
        // Charge retained payload, not traversals. Never truncate a proof
        // to fit a batch. Split large collections into separate questions.
        claims::Scratch scratch;
        std::size_t live = 0, absent = 0;
        for (std::size_t i = 0; i < n; ++i) {
            const auto& subject = query->subjects[i];
            bool reuse = false;
            if (prior) {
                const auto& old = previous->rows[i];
                auto a = previous->live.begin()+live, z = previous->live.begin()+old.live_end;
                // IDs are immutable and a view has at most one live ID per
                // key. A missing input has no ID, so check its key instead.
                reuse = std::all_of(a, z, [&](Id id) { return s.contains(view, id); });
                for (auto pos = absent; reuse && pos < old.absent_end; ) {
                    scratch.address.assign(previous->absent.c_str()+pos);
                    reuse = !lookup(scratch.address);
                    pos += scratch.address.size()+1;
                }
                if (reuse) {
                    results.live.insert(results.live.end(), a, z);
                    results.absent.append(previous->absent, absent, old.absent_end-absent);
                    if (auto value = prior->value(i)) results.values.append(*value);
                    results.rows.push_back({results.live.size(), results.absent.size(), results.values.size(),
                                             old.conflict, false});
                }
                live = old.live_end;
                absent = old.absent_end;
            }
            if (!reuse) {
                // Record *all* lookups including a failed step. A conflict
                // can clear and a missing report can arrive on a later edit.
                auto record = [&](const auto& key) {
                    const auto hit = lookup(key);
                    if (hit) results.live.push_back(hit->id);
                    else results.absent.append(key).push_back('\0');
                    return hit;
                };
                auto answer = claims::follow<claims::Detail::summary>(at, query->scope, subject, query->relations,
                                                                     scratch, record);
                if (!answer.value.empty()) results.values.append(answer.value);
                results.rows.push_back({results.live.size(), results.absent.size(), results.values.size(),
                                         answer.conflict, true});
            }
            require(query->fixed_bytes + results.values.size() + results.absent.size() +
                    results.live.size()*sizeof(Id) <= max_frame,
                    "batch too large");
        }
        out.results_ = std::make_shared<const RelationBatch::Results>(std::move(results));
        return out;
    });
}

Interval Store::interval(const std::string& branch, const std::string& start_key, const std::string& end_key,
                         Revision rev) {
    name(start_key);
    name(end_key);
    auto& s = *impl_;
    return s.reading([&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        b.end(at);
        const auto start = s.visible(b, start_key, at), end = s.visible(b, end_key, at);
        require(start && end, "expected two live event keys");
        return EventIndex::interval(at, s.record(start), s.record(end));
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
    return s.reading([&] {
        const auto at = s.horizon(rev);
        const auto& b = s.branches.at(branch);
        const Pinned view(b, at, s.index);
        require(!since || s.horizon(since) <= at, "comparison revision is later than the result");
        auto read = [&](Id id) { return EventIndex::Row{s.id_at(id), s.key(id), s.text(id)}; };
        auto out = s.events.query(view, b.number, at, scope, start, end, read);
        if (since) {
            auto counterpart = [&](Bytes key, bool added) {
                return s.ordinal(s.visible(b, std::string(key), added ? since : at));
            };
            out.delta = EventIndex::changes(Pinned(b, since, s.index), view, since, scope, start, end, read, counterpart);
        }
        return out;
    });
}
std::vector<Suggestion> Store::suggest(const std::string& branch, const std::string& key,
                                       std::size_t k, Revision rev) {
    name(key);
    auto& s = *impl_;
    return s.reading([&] {
        s.recall_work();
        const auto& b = s.branches.at(branch);
        const auto at = s.horizon(rev);
        const Pinned view(b, at, s.index);
        auto visible = [&](const std::string& item) {
            const auto id = s.raw(b, item, at);
            return id && s.contains(view, id) ? id : 0;
        };
        const auto id = visible(key);
        auto inherited = [&](Revision event) {
            if (s.branches.size() == 1) return event <= at;
            auto until = at;
            for (auto p = &b; p && event <= until; p = p->parent) {
                if (p->recorded(event)) return true;
                until = p->base;
            }
            return false;
        };
        auto live = [&](Id identity) {
            auto now = visible(s.work_keys.at(identity));
            return now && s.identity(s.ordinal(now)) == identity;
        };
        std::vector<Suggestion> out;
        // Both work events and visibility changes advance this branch's head.
        // Later journal entries on other branches cannot change its rankings.
        const auto ranking_revision = std::min(at, b.head());
        for (auto h : s.work.predict(key, id ? s.identity(s.ordinal(id)) : 0, k, b.number,
                                     ranking_revision, inherited, live)) {
            const auto& item = s.work_keys.at(h.identity);
            out.push_back({item, visible(item), h.latest, h.support, h.depth, h.exact, h.weight});
        }
        return out;
    });
}
std::vector<Passage> Store::Impl::excerpts(const Branch& b, Revision at, const std::string& query, std::size_t k,
                                           std::size_t budget, Selection mode) const {
    const Pinned view(b, at, index);
    std::vector<Passage> out;
    if (!budget || !k || query.empty()) return out;
    index.ready();
    auto content = [&](teresis::Id id) { return text(static_cast<Id>(id)); };
    const auto limit = std::min(k, budget);
    const bool exchange = mode == Selection::replies || mode == Selection::speaker;
    const auto pool = exchange || (mode == Selection::complete && limit > 1) ? std::max(ranking_pool, limit) : limit;
    auto hits = rank(index, view, content, query, pool);
    if (hits.empty()) return out;
    if (exchange) {
        const auto read = [&](Id id) { return EventIndex::Row{id_at(id), key(id), text(id)}; };
        const auto lookup = [&](const std::string& key) { return ordinal(visible(b, key, at)); };
        const auto role = mode == Selection::speaker ? conversation::speaker(query) : conversation::Role::unspecified;
        hits = conversation::exchanges(hits, role, read, lookup);
    }
    Focus focus(index, view, query);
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
        distribute(focus.prefer_complete(index, view, hits, limits, content));
    }
    for (std::size_t i = 0; i < limits.size(); ++i) {
        const auto local = static_cast<Id>(hits[i].id);
        const auto body = text(local);
        auto [offset, length] = focus.select(body, limits[i]);
        if (length) out.push_back({id_at(local), std::string(key(local)),
                                   std::string(body.substr(offset, length)), offset, body.size()});
    }
    return out;
}

std::vector<Passage> Store::passages(const std::string& branch, const std::string& query,
                                      std::size_t k, std::size_t budget, Revision rev, bool prefer_complete) {
    auto& s = *impl_;
    return s.reading([&] {
        const auto mode = prefer_complete ? Impl::Selection::complete : Impl::Selection::standard;
        return s.excerpts(s.branches.at(branch), s.horizon(rev), query, k, budget, mode);
    });
}

std::vector<Passage> Store::conversation(const std::string& branch, const std::string& query,
                                         std::size_t k, std::size_t budget, Revision rev, bool speaker_first) {
    require(!query.empty() && query.size() <= 16000 && k && k <= 20 && budget && budget <= 4096,
            "expected a bounded question, 1 to 20 results and 1 to 4096 bytes");
    auto& s = *impl_;
    return s.reading([&] {
        const auto mode = speaker_first ? Impl::Selection::speaker : Impl::Selection::replies;
        return s.excerpts(s.branches.at(branch), s.horizon(rev), query, k, budget, mode);
    });
}

std::vector<Record> Store::search(const std::string& branch, const std::string& text,
                                  const std::vector<float>& vector, std::size_t k, Revision rev,
                                  bool expanded, const std::string& model, bool prefer_key) {
    auto& s = *impl_;
    Packed query(vector);
    return s.reading([&] {
        const auto& b = s.branches.at(branch);
        const auto at = s.horizon(rev);
        const Pinned pinned(b, at, s.index);
        const View& view = pinned;
        require(query.data.empty() || !s.dimension || model == s.model, "embedding model mismatch");
        require(query.data.empty() || !s.dimension || query.data.size() == s.dimension,
                "vector dimension mismatch");
        std::vector<Index::Hit> hits;
        if (!text.empty()) s.index.ready();
        // Studio and Hermes can search for a key and its text in one snapshot.
        // Keep ordinary ranked searches and their scores unchanged.
        std::vector<Record> records;
        const Id exact = prefer_key && k && !text.empty() ? s.visible(b, text, at) : 0;
        // A preferred key fills the only slot even when its body ranks last.
        // Leave vector and expanded queries on their full validation paths.
        if (exact && k == 1 && query.data.empty() && !expanded)
            return std::vector<Record>{s.record(exact)};
        if (expanded && !text.empty()) {
            auto content = [&](teresis::Id id) { return s.text(static_cast<Id>(id)); };
            for (auto h : rank(s.index, view, content, text, k)) hits.emplace_back(h.id, h.score);
        } else hits = s.index.search(view, text, k);
        if (!query.data.empty() && k) {
            auto dense = s.nearest(view, query, k).hits;
            if (text.empty()) hits = std::move(dense);
            else {
                std::unordered_map<Id, double> fusion;
                for (const auto* list : {&hits, &dense})
                    for (std::size_t i = 0; i < list->size(); ++i)
                        fusion[(*list)[i].first] += 1.0 / (61.0 + i);
                hits.assign(fusion.begin(), fusion.end());
                std::sort(hits.begin(), hits.end(), Impl::better);
                if (hits.size() > k) hits.resize(k);
            }
        }
        if (exact) records.push_back(s.record(exact));
        for (auto [local, score] : hits) {
            if (records.size() == k) break;
            const auto id = s.id_at(local);
            if (id == exact) continue;
            records.push_back(s.record(id));
            records.back().score = score;
        }
        return records;
    });
}

std::vector<Record> Store::recall(const std::string& branch, const std::string& text,
                                  const std::vector<float>& vector, std::size_t k, Revision rev,
                                  const std::string& model, const Model* reader, std::size_t threads) {
    require(!text.empty(), "empty recall query");
    auto& s = *impl_;
    const Packed query(vector);
    constexpr std::size_t head = 20, anchors = 3, place = 4;
    constexpr double meaning = 0.4, support = 0.3, reading = 0.4, crowding = 0.2;
    constexpr std::size_t standalone = 1600, brief = 600; // Bytes of text.
    constexpr std::int64_t nearby = 16;
    const auto pool = std::max<std::size_t>(k, 50);
    std::vector<Record> records;
    std::vector<std::string> passages;
    std::unordered_map<Id, Id> follows;  // record id -> id of the next line in its thread
    s.reading([&] {
        records.clear();
        passages.clear();
        follows.clear();
        const auto& source = s.branches.at(branch);
        const auto at = s.horizon(rev);
        const Pinned pinned(source, at, s.index);
        const View& view = pinned;
        const bool semantic = !query.data.empty() && s.dimension;
        require(!semantic || model == s.model, "embedding model mismatch");
        require(!semantic || query.data.size() == s.dimension, "vector dimension mismatch");
        if (!k) return; // Only after the branch, revision and model checks.
        s.index.ready();

        // Words and meaning search the same snapshot. A second thread pays
        // for itself once the vectors outgrow the cache.
        std::future<Impl::Nearest> scan;
        const auto scanning = [&] { return s.nearest(view, query, pool); };
        if (semantic && s.ordinals.size() >= 16384) {
            try { scan = std::async(std::launch::async, scanning); } catch (const std::system_error&) {}
        }
        const auto content = [&](teresis::Id id) { return s.text(static_cast<Id>(id)); };
        const auto words = rank(s.index, view, content, text, pool);
        const auto near = scan.valid() ? scan.get() : semantic ? scanning() : Impl::Nearest{};

        // Subtract the background: every record is a little like any question.
        // With one record, or all equally close, there is no background to
        // subtract, so similarity counts as it is.
        std::unordered_map<Id, double> scores;
        const double top = near.hits.empty() ? 0 : near.hits.front().second;
        const double peak = near.hits.empty() ? 0 : top - near.mean;
        const bool flat = peak <= 1e-6;
        const auto relative = [&](double similarity) {
            return std::clamp(flat ? similarity : (similarity - near.mean) / peak, 0.0, 1.0);
        };
        const double share = !flat || top > 0 ? meaning : 0;
        for (const auto& h : words) scores[static_cast<Id>(h.id)] += (1 - share) * h.score / words.front().score;
        for (const auto& [id, similarity] : near.hits) if (relative(similarity) > 0) scores[id] += share * relative(similarity);

        // A strong match vouches for the lines around it, in proportion to
        // how well each of them matches the question by itself.
        if (share > 0) {
            std::unordered_map<Id, double> vouched;
            for (const auto& [id, score] : scores)
                s.beside(source, at, view, id, 2, [&, from = score](Id other, int distance, int) {
                    auto& best = vouched[other];
                    best = std::max(best, from / distance);
                });
            for (const auto& [id, score] : vouched)
                if (const auto own = relative(s.similarity(query, id)); own > 0) scores[id] += support * own * score;
        }
        std::vector<Index::Hit> hits(scores.begin(), scores.end());
        std::sort(hits.begin(), hits.end(), Impl::better);
        if (hits.size() > std::max(k, head)) hits.resize(std::max(k, head));
        for (const auto& [local, score] : hits) {
            records.push_back(s.record(s.id_at(local)));
            records.back().score = score;
            if (records.size() > head) continue;
            // A reply often makes sense only after the line it answers. Read
            // that line as it stands now, so edits and erasures always apply.
            auto passage = records.back().text;
            s.beside(source, at, view, local, 1, [&](Id other, int, int side) {
                if (side > 0) follows.emplace(records.back().id, s.id_at(other));
                else if (reader) passage.append("\n").append(clip(s.text(other), 240));
            });
            if (reader) passages.push_back(std::move(passage));
        }
    });
    // The lock is gone. Reading never delays a writer.
    if (passages.size() > 1) {
        const auto read = reader->score(text, passages, threads);
        // NaN would break the ordering below.
        require(std::all_of(read.begin(), read.end(), [](auto n) { return std::isfinite(n); }),
                "unsupported model: non-finite score");
        const auto [low, high] = std::minmax_element(read.begin(), read.end());
        const double floor = records[passages.size() - 1].score, range = records.front().score - floor;
        const double lowest = *low, spread = static_cast<double>(*high) - lowest;
        for (std::size_t i = 0; i < passages.size(); ++i) {
            const double found = range > 0 ? (records[i].score - floor) / range : 0;
            const double judged = spread > 0 ? (read[i] - lowest) / spread : 0;
            // Read records stay above unread ones.
            records[i].score = floor + (1 - reading) * found + reading * judged;
        }
        std::stable_sort(records.begin(), records.begin() + static_cast<std::ptrdiff_t>(passages.size()),
                         [](const auto& a, const auto& b) { return a.score > b.score; });
    }
    // One conversation should not fill every place. Each result costs the lines
    // near it in its thread some score. Long texts pay in full, since they stand
    // on their own. Short lines pay little, since they need their neighbors. However
    // many results are near a line, it pays no more than the support neighbors can
    // give it. Otherwise finding a question would push out the answer after it.
    const auto window = std::min(records.size(), head);
    if (window > 1) {
        const double floor = records[window - 1].score, range = records.front().score - floor;
        std::vector<double> worth, cost, owed;
        std::vector<Record> left, spread;
        for (std::size_t i = 0; i < window; ++i) {
            const auto length = static_cast<double>(std::min(records[i].text.size(), standalone));
            worth.push_back(range > 0 ? (records[i].score - floor) / range : 0);
            cost.push_back(crowding * length / static_cast<double>(standalone));
            owed.push_back(support);
            left.push_back(std::move(records[i]));
        }
        while (!left.empty()) {
            const auto best = std::max_element(worth.begin(), worth.end()) - worth.begin();
            auto taken = std::move(left[static_cast<std::size_t>(best)]);
            left.erase(left.begin() + best);
            worth.erase(worth.begin() + best);
            cost.erase(cost.begin() + best);
            owed.erase(owed.begin() + best);
            const auto from = Impl::line(taken.key);
            for (std::size_t i = 0; i < left.size() && !from.home.empty(); ++i) {
                const auto other = Impl::line(left[i].key);
                if (other.home != from.home || std::abs(other.number - from.number) > nearby) continue;
                const auto charge = std::min(cost[i], owed[i]);
                worth[i] -= charge;
                owed[i] -= charge;
            }
            if (!spread.empty()) taken.score = std::min(taken.score, spread.back().score);
            spread.push_back(std::move(taken));
        }
        std::move(spread.begin(), spread.end(), records.begin());
    }
    // The answer to a question is often the next line. If a short line after a
    // top result already ranks in the best 20, give it fifth place. One line moves.
    for (std::size_t a = 0; a < anchors && window > place; ++a) {
        const auto next = follows.find(records[a].id);
        if (next == follows.end()) continue;
        const auto first = records.begin() + static_cast<std::ptrdiff_t>(place);
        const auto last = records.begin() + static_cast<std::ptrdiff_t>(window);
        const auto found = std::find_if(first, last, [&](const auto& r) { return r.id == next->second; });
        if (found == last || found->text.size() > brief) continue;
        found->score = first->score;
        std::rotate(first, found, found + 1);
        break;
    }
    if (records.size() > k) records.resize(k);
    return records;
}
} // namespace teresis::agent
