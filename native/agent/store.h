#pragma once
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>
#include <vector>

namespace teresis::agent {
using Revision = std::uint64_t;
using Id = std::uint32_t;
// Prefix, whole text and the visible ID from find_exact (zero for absence).
using ExactMatch = std::tuple<std::string, std::string, Id>;

struct Report {
    Id id;
    std::string key, text;
    // Absolute UTF-8 byte offset for a pinned quote. Empty for a whole record.
    std::optional<std::size_t> offset;
};
struct Entry {
    std::string key, text;
    std::vector<Id> inputs;
    std::vector<float> vector;
    bool erase = false;

    static Entry relation(const std::string& scope, const std::string& subject, const std::string& relation,
                          const std::vector<std::string>& sources);
    static Entry quoted_relation(const std::string& scope, const std::string& subject, const std::string& relation,
                                 const std::vector<Report>& quotes);
};
struct Command {
    std::string op, request, branch = "main", session, target;
    Revision expected = 0;
    std::vector<Entry> entries;
};
struct Record {
    Id id = 0;
    std::string key, text;
    std::vector<Id> inputs;
    double score = 0;
    Report quote(const std::string& value, std::optional<std::size_t> offset = {}) const;
};
struct Passage {
    Id id;
    std::string key, text;
    std::size_t offset, source_bytes;
    Report quote(const std::string& value, std::optional<std::size_t> position = {}) const;
};
struct Event {
    Id id;
    std::string key, date;
};
struct Interval {
    Revision revision;
    Event start, end;
    int days;
};
struct EventChange {
    std::optional<Event> before, now;
};
struct EventDelta {
    Revision since = 0;
    std::size_t added = 0, removed = 0, corrected = 0;
    std::optional<std::vector<EventChange>> changes{std::in_place};
};
struct Timeline {
    Revision revision = 0;
    std::size_t count = 0;
    std::optional<Event> first, last;
    std::optional<int> days;
    // An incomplete list must never look like the evidence for the whole count.
    std::optional<std::vector<Event>> events{std::in_place};
    std::optional<EventDelta> delta;
};
struct Step {
    Id id;
    std::string key, subject, relation;
    std::vector<Report> reports;
};
struct Resolution {
    Revision revision;
    std::string status;
    std::optional<std::string> value;
    std::vector<Step> steps;
    std::vector<std::string> keys;
    // Include the declarations themselves. A change in membership must
    // invalidate a saved conclusion even if every old report stays live.
    std::optional<std::vector<Id>> inputs;
};
// A disposable set of questions bound to one open store and branch.
// Only the visible IDs and absent keys are needed to certify reuse.
class RelationBatch {
    friend class Store;
    struct Origin {};
    struct Query {
        std::shared_ptr<const Origin> owner;
        std::string branch, scope;
        std::vector<std::string> subjects, relations;
        std::size_t fixed_bytes;
    };
    struct Row {
        std::size_t live_end, absent_end, value_end;
        bool conflict, changed;
    };
    std::shared_ptr<const Query> query_;
    Revision revision_ = 0;
    std::optional<Revision> since_;
    struct Results {
        std::vector<Id> live;
        // Rows delimit slices in owned buffers. No pointer into the journal
        // survives. Names cannot contain NUL, so it separates missing keys.
        // A value is never empty, so equal endpoints mean no answer.
        std::string absent, values;
        std::vector<Row> rows;
    };
    std::shared_ptr<const Results> results_;
    bool unchanged_ = false;
    RelationBatch() = default;
public:
    Revision revision() const { return revision_; }
    std::optional<Revision> since() const { return since_; }
    std::size_t size() const { return results_->rows.size(); }
    const std::string& subject(std::size_t i) const & { return query_->subjects.at(i); }
    const std::string& subject(std::size_t) const && = delete;
    std::optional<std::string_view> value(std::size_t i) const & {
        const auto end = results_->rows.at(i).value_end;
        const auto begin = i ? results_->rows[i-1].value_end : 0;
        if (begin == end) return {};
        return std::string_view(results_->values).substr(begin, end-begin);
    }
    std::optional<std::string_view> value(std::size_t) const && = delete;
    bool unchanged() const { return unchanged_; }
    bool changed(std::size_t i) const { return results_->rows.at(i).changed && !unchanged_; }
    const char* status(std::size_t i) const {
        const auto& row = results_->rows.at(i);
        return value(i) ? "resolved" : row.conflict ? "conflict" : "missing";
    }
};
struct Suggestion {
    std::string key;
    Id id;
    Revision latest;
    std::size_t support, depth;
    bool exact;
    double weight;
};
struct Cause {
    Id before;
    Record now;
};
struct Change {
    std::string key;
    Id before;
    Record now;
    std::vector<Cause> causes;
};
struct Status {
    Revision head, receipt;
    std::vector<Change> pending;
};
struct Result {
    Revision revision;
    std::vector<Id> ids;
};
class Model;
class Store {
public:
    explicit Store(const std::string& path);
    ~Store();
    std::size_t checkpoint();
    Revision compact(Revision keep);
    // Write the derived image now, so the next open maps it. False if the
    // folder refuses the file. Opening does this when enough has changed.
    bool index();
    // Replay and check the whole journal, ignoring any image. Throws on damage.
    void verify();
    // Strict, read-only replay of an existing file. Reject even an incomplete final frame.
    static Revision verify_file(const std::string& path);
    // Owner-only lookup in an existing journal. Never creates or repairs files.
    static std::vector<Record> lookup_file(const std::string& path, const std::string& query, std::size_t limit);
    std::optional<Result> prior(const Command& command);
    Result commit(const Command& command, std::optional<Id> expected_id = {},
                  std::optional<Revision> expected_head = {}, std::optional<ExactMatch> match = {});
    Status status(const std::string& branch, const std::string& session);
    Record get(const std::string& branch, const std::string& key, Revision as_of = 0);
    std::optional<Record> by_id(const std::string& branch, Id id);
    std::pair<Revision, std::optional<Record>> find_exact(const std::string& branch,
                                                         const std::string& prefix, const std::string& text);
    std::pair<std::vector<Record>, std::size_t> browse(const std::string& branch, std::size_t limit,
                                                       std::size_t offset);
    std::vector<Record> history(const std::string& branch, const std::string& key, std::size_t limit);
    Resolution resolve(const std::string& branch, const std::string& scope, const std::string& subject,
                       const std::vector<std::string>& relations, Revision as_of = 0);
    RelationBatch resolve_many(const std::string& branch, const std::string& scope, std::vector<std::string> subjects,
                               const std::vector<std::string>& relations, Revision as_of = 0);
    RelationBatch refresh(const std::string& branch, const RelationBatch& previous, Revision as_of = 0);
    Timeline timeline(const std::string& branch, const std::string& scope, const std::string& start,
                      const std::string& end, Revision as_of = 0, Revision since = 0);
    Interval interval(const std::string& branch, const std::string& start_key, const std::string& end_key,
                      Revision as_of = 0);
    std::vector<Suggestion> suggest(const std::string& branch, const std::string& key,
                                    std::size_t k = 5, Revision as_of = 0);
    std::vector<Passage> passages(const std::string& branch, const std::string& query,
                                  std::size_t k, std::size_t budget, Revision as_of = 0,
                                  bool prefer_complete = false);
    std::vector<Passage> conversation(const std::string& branch, const std::string& query,
                                      std::size_t k, std::size_t budget, Revision as_of = 0,
                                      bool speaker_first = false);
    std::vector<Record> search(const std::string& branch, const std::string& text,
                               const std::vector<float>& vector, std::size_t k, Revision as_of = 0,
                               bool expanded = false, const std::string& model = {}, bool prefer_key = false);
    // Finds candidates by words, meaning and position in a thread, then lets a
    // local cross-encoder read the best of them. Vector and reader are optional.
    std::vector<Record> recall(const std::string& branch, const std::string& text,
                               const std::vector<float>& vector, std::size_t k, Revision as_of = 0,
                               const std::string& model = {}, const Model* reader = nullptr, std::size_t threads = 0);
private:
    Store(const std::string& path, bool owner_read);
    RelationBatch evaluate(std::shared_ptr<const RelationBatch::Query>, const RelationBatch*, Revision);
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
} // namespace teresis::agent
