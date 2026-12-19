#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

namespace teresis {

using Id = std::uint64_t;
using Vectors = std::vector<std::vector<float>>;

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
    explicit Engine(const std::string& path, bool read_only = false);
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
    Node get_locked(Id id) const;
    void check_inputs(const std::vector<Id>& inputs, const std::string& key, Id repair) const;
    Id execute(const Tool& tool, const std::string& key, const std::vector<Id>& inputs, Id repair);
    struct Impl;
    std::unique_ptr<Impl> impl_;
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
