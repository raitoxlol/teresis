#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace teresis {

using Id = std::uint64_t;
using Vectors = std::vector<std::vector<float>>;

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

class Engine {
public:
    explicit Engine(const std::string& path);
    ~Engine();
    void checkpoint();
    std::size_t size() const;
    std::size_t quarantined_bytes() const;
    Id add(const std::string& content, const Vectors& vectors, const std::string& key = {},
           Id replaces = 0, const std::vector<Evidence>& evidence = {}, const std::string& session = {},
           bool infer = false);
    Node get(Id id) const;
    std::vector<Hit> search(const Vectors& query, std::size_t k, bool include_stale = false) const;
    std::vector<Hit> hybrid(const std::string& text, const Vectors& query, std::size_t k,
                            bool include_stale = false) const;
    std::string context(const std::string& content, const std::string& session, const std::string& key,
                        Id replaces) const;
    std::vector<Edge> walk(Id start, std::uint32_t depth, bool incoming = false) const;

private:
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
