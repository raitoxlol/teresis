#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <span>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

namespace teresis {

using Id = std::uint64_t;
using Vectors = std::vector<std::vector<float>>;

// Create a new, private snapshot. The caller must checkpoint and verify before publication.
void stage_migration_log(const std::string& directory,
                         const std::function<bool(std::string&, std::string&)>& next);

struct VectorView {
    const float* data = nullptr;
    std::size_t count = 0;
    std::size_t dim = 0;
    bool empty() const noexcept { return count == 0; }
};

enum class Relation : std::uint32_t { supports = 1, contradicts, derives, supersedes };

struct Evidence {
    Id source;
    Relation relation;
};

struct Edge {
    Id source;
    Id target;
    Relation relation;
};

struct Node {
    Id id;
    std::string content;
    std::string key;
    Id superseded_by;
    std::uint32_t stale_hops;
};

struct Hit {
    Id id;
    float score;
};

enum class StepState { current, ready, waiting, blocked, unresolved };

struct PlanStep {
    Id id;
    StepState state;
    std::vector<std::pair<Id, Id>> inputs;  // recorded basis -> latest revision
    std::vector<Id> conflicts;
};

struct Plan {
    std::vector<std::pair<Id, Id>> goals;
    std::vector<PlanStep> steps;
};

using Tool = std::function<std::string(std::vector<Node>)>;

class Engine {
public:
    // A nonzero horizon opens a frozen, read-only view of exactly the first
    // `horizon` records, ranked as they were when that commit was the newest.
    explicit Engine(const std::string& path, bool read_only = false, Id horizon = 0);
    ~Engine();
    void checkpoint();
    std::size_t size() const;
    std::size_t quarantined_bytes() const;
    Id add(const std::string& content, const Vectors& vectors, const std::string& key = {},
           Id replaces = 0, const std::vector<Evidence>& evidence = {}, const std::string& session = {},
           bool infer = false);
    Id add_view(std::string_view content, VectorView vectors, std::string_view key = {},
                Id replaces = 0, std::span<const Evidence> evidence = {}, std::string_view session = {},
                bool infer = false);
    Node get(Id id) const;
    std::vector<Node> get_many(std::span<const Id> ids) const;
    std::vector<Hit> trigram_search(const std::vector<std::string>& grams, std::size_t k) const;
    std::vector<Hit> literal_search(std::string_view text, std::size_t k) const;
    std::vector<Hit> search(const Vectors& query, std::size_t k, bool include_stale = false) const;
    std::vector<Hit> search_view(VectorView query, std::size_t k, bool include_stale = false) const;
    std::vector<Hit> hybrid(const std::string& text, const Vectors& query, std::size_t k,
                            bool include_stale = false) const;
    std::vector<Hit> hybrid_view(std::string_view text, VectorView query, std::size_t k,
                                 bool include_stale = false) const;
    std::string context(const std::string& content, const std::string& session, const std::string& key,
                        Id replaces) const;
    std::string context_view(std::string_view content, std::string_view session, std::string_view key,
                             Id replaces) const;
    std::vector<Edge> walk(Id start, std::uint32_t depth, bool incoming = false) const;
    Plan resume(const std::vector<Id>& goals, std::size_t limit = 10000) const;
    Plan focus(const std::string& text, std::size_t k = 1, std::size_t limit = 10000) const;
    Plan pending(std::size_t limit = 10000) const;
    Id derive(const std::string& content, const std::vector<Id>& inputs, const std::string& key = {},
              Id repair = 0, const Vectors& vectors = {}, const std::string& session = {});
    Id derive_view(std::string_view content, const std::vector<Id>& inputs, std::string_view key = {},
                   Id repair = 0, VectorView vectors = {}, std::string_view session = {});
    Id lookup(const std::string& key) const;
    Id lookup_view(std::string_view key) const;
    Id compute(const std::string& key, const std::vector<Id>& inputs, const Tool& tool);
    Plan refresh(const std::vector<Id>& goals, const std::unordered_map<std::string, Tool>& tools,
                 std::size_t budget, std::size_t limit = 10000);

private:
    friend class Briefing;
    Node get_locked(Id id) const;
    void check_inputs(const std::vector<Id>& inputs, const std::string& key, Id repair) const;
    Id execute(const Tool& tool, const std::string& key, const std::vector<Id>& inputs, Id repair);
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

enum class Change : std::uint8_t { replaced = 1, undercut, disputed };

// Something an agent was told that no longer stands as told.
struct Correction {
    Change change;
    Node told;
    Node cause;  // the direct successor, the retired basis, or the disputing record
    Node now;    // the current revision of `told` (replaced) or of `cause`
};

struct Update {
    Id horizon = 0;  // every commit up to here is accounted for
    Id written = 0;  // zero when a guarded write was withheld
    std::vector<Correction> corrections;
    std::vector<Node> fresh;  // delivered for the first time
    std::vector<Id> known;    // also matched, but already in the agent's context
};

// One agent's account of what this store has told it. Engine outlives Briefing.
// Deliveries and corrections are each reported once; callers must pass them on.
class Briefing {
public:
    struct Told {
        bool undercut = false;  // already reported as resting on a retired basis
        Id seen = 0;            // disputes up to this commit were reported
    };
    struct Watch {
        std::string text;
        std::vector<float> vectors;
        std::size_t count = 0;
        std::size_t dim = 0;
        std::size_t k = 0;
    };
    struct State {
        Id synced = 0;
        Id watched = 0;
        std::uint32_t fingerprint = 0;
        std::map<Id, Told> told;
        std::set<std::string, std::less<>> absent;
        std::vector<Watch> watches;
    };

    explicit Briefing(Engine& engine) : engine_(engine) {}
    Briefing(Engine& engine, State state);
    Update ask(std::string_view text, VectorView query, std::size_t k, bool watch);
    Update look(std::string_view key);
    Update sync();
    // Commit only if everything this agent was told, and every key it found
    // absent, still stands, and it has seen any record it is about to replace.
    // The check and the write share one writer lease.
    Update add(std::string_view content, VectorView vectors, std::string_view key, Id replaces,
               std::span<const Evidence> evidence, std::string_view session);
    Update derive(std::string_view content, const std::vector<Id>& inputs, std::string_view key, Id repair,
                  VectorView vectors, std::string_view session);
    void forget(std::span<const Id> ids);
    void reset();
    State state() const;

private:
    class Pass;
    Update guarded(std::string_view key, Id replaces, const std::function<Id()>& write);
    Engine& engine_;
    mutable std::mutex mutex_;
    State state_;
};

enum class AnchorKind : std::uint8_t { entity = 1, temporal, session, evidence };

class EpisodicEngine {
public:
    explicit EpisodicEngine(const std::string& path);
    ~EpisodicEngine();
    std::size_t size() const;
    Id add(const std::string& content, const std::string& key, Id replaces, const std::vector<Evidence>& evidence,
           const std::string& session, const std::vector<std::string>& entities,
           const std::vector<std::string>& temporal);
    Node get(Id id) const;
    std::vector<std::pair<AnchorKind, std::string>> anchors(Id id) const;
    std::vector<Hit> search(const std::string& query, std::size_t k, bool include_stale, bool graph) const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace teresis
