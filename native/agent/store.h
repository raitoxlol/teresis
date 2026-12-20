#pragma once
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace teresis::agent {
using Revision = std::uint64_t;
using Id = std::uint32_t;

struct Entry {
    std::string key, text;
    std::vector<Id> inputs;
    std::vector<float> vector;
    bool erase = false;

    static Entry relation(const std::string& scope, const std::string& subject, const std::string& relation,
                          const std::vector<std::string>& sources);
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
};
struct Passage {
    Id id;
    std::string key, text;
    std::size_t offset, source_bytes;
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
struct Report {
    Id id;
    std::string key, text;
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
class Store {
public:
    explicit Store(const std::string& path);
    ~Store();
    std::size_t checkpoint();
    Revision compact(Revision keep);
    std::optional<Result> prior(const Command& command);
    Result commit(const Command& command);
    Status status(const std::string& branch, const std::string& session);
    Record get(const std::string& branch, const std::string& key, Revision as_of = 0);
    Resolution resolve(const std::string& branch, const std::string& scope, const std::string& subject,
                       const std::vector<std::string>& relations, Revision as_of = 0);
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
                               bool expanded = false, const std::string& model = {});
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
} // namespace teresis::agent
