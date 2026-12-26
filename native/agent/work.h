#pragma once

#include "store.h"
#include <algorithm>
#include <array>
#include <mutex>
#include <string_view>
#include <unordered_map>
#include <unordered_set>

namespace teresis::agent {

// Store a working set once. Each address component indexes whole events,
// so recording a broad edit never materializes a clique of file pairs.
class WorkHistory {
public:
    struct Event {
        Revision revision;
        std::vector<Id> members;
    };
    const std::vector<Event>& events() const { return events_; }
private:
    using Stream = std::vector<std::size_t>;
    struct Scope {
        Stream events;
        std::unordered_map<std::string, std::size_t> children;
    };
    std::vector<Scope> scopes_{1};
    std::unordered_map<Id, Stream> exact_;
    std::vector<Event> events_;

    template<class F>
    static void walk(std::string_view key, F step) {
        for (;;) {
            auto pos = key.find('/');
            if (pos == key.npos || !step(std::string(key.substr(0, pos)))) break;
            key.remove_prefix(pos + 1);
        }
    }

public:
    struct Hint {
        Id identity;
        double weight = 0;
        Revision latest = 0;
        std::size_t support = 0;
        std::size_t depth = 0;
        bool exact = false;
    };
private:
    struct Ranking {
        std::size_t node = 0;
        Id branch = 0;
        Revision at = 0;
        std::size_t limit = 0;
        std::vector<Hint> hints;
    };
    mutable std::mutex rankings_mutex_;
    mutable std::array<Ranking, 64> rankings_;

public:
    template<class Key>
    void learn(Revision revision, std::vector<Id> members, Key key) {
        auto index = events_.size();
        scopes_[0].events.push_back(index);
        for (Id id : members) {
            exact_[id].push_back(index);
            std::size_t node = 0;
            walk(key(id), [&](const std::string& part) {
                auto [it, added] = scopes_[node].children.try_emplace(part, scopes_.size());
                node = it->second;
                if (added) scopes_.emplace_back();
                auto& stream = scopes_[node].events;
                if (stream.empty() || stream.back() != index) stream.push_back(index);
                return true;
            });
        }
        events_.push_back({revision, std::move(members)});
    }

    template<class Visible, class Live>
    std::vector<Hint> predict(const std::string& key, Id cue, std::size_t k,
                              Id branch, Revision at, Visible visible, Live live) const {
        std::vector<Hint> result;
        if (!k) return result;
        std::unordered_set<Id> emitted;
        auto rank = [&](const Stream& stream, std::size_t depth, bool exact, std::size_t limit) {
            // Accumulate directly in the heap's storage. Only positions go
            // in the hash table, avoiding a second copy of every candidate.
            std::vector<Hint> ranked;
            std::unordered_map<Id, std::size_t> positions;
            if (!exact) {
                const auto count = depth ? std::min(stream.size(), exact_.size()) : exact_.size();
                positions.reserve(count);
                ranked.reserve(count);
            }
            double age = 0;
            for (auto i = stream.rbegin(); i != stream.rend(); ++i) {
                const auto& e = events_[*i];
                if (!visible(e.revision)) continue;
                ++age;
                const auto& group = e.members;
                const auto others = group.size() - exact;
                if (!others) continue;
                const double share = 1 / (age * others);
                for (auto id : group) {
                    if (exact && id == cue) continue;
                    auto [pos, added] = positions.try_emplace(id, ranked.size());
                    if (added) ranked.push_back({id, 0, e.revision, 0, depth, exact});
                    auto& h = ranked[pos->second];
                    h.weight += share;
                    ++h.support;
                }
            }
            // Checking a live identity crosses the branch history and the
            // visibility bitmap. Only resolve candidates as the heap emits
            // them. A tombstone consumes no slot and never changes a vote.
            auto lower = [](const Hint& a, const Hint& b) {
                if (a.weight != b.weight) return a.weight < b.weight;
                if (a.latest != b.latest) return a.latest < b.latest;
                return a.identity > b.identity;
            };
            std::make_heap(ranked.begin(), ranked.end(), lower);
            std::vector<Hint> best;
            while (!ranked.empty() && best.size() < limit) {
                auto top = ranked.front();
                std::pop_heap(ranked.begin(), ranked.end(), lower);
                ranked.pop_back();
                if (!live(top.identity)) continue;
                best.push_back(top);
            }
            return best;
        };
        // We reach a scope only after exhausting every live exact companion.
        // Any vote whose divisor depends on the cue therefore goes to a key
        // we'll skip. Rank the scope once for all cues in this branch snapshot.
        // The first k+1 live candidates cover k slots even after skipping the
        // cue and every result already emitted by a narrower scope.
        auto scoped = [&](std::size_t node, std::size_t depth) {
            const auto limit = k < exact_.size() ? k + 1 : k;
            const auto& stream = scopes_[node].events;
            if (k > 32) return rank(stream, depth, false, limit);
            auto& slot = rankings_[node % rankings_.size()];
            {
                std::lock_guard lock(rankings_mutex_);
                if (slot.node == node && slot.branch == branch && slot.at == at && slot.limit >= limit)
                    return slot.hints;
            }
            auto hints = rank(stream, depth, false, limit);
            {
                std::lock_guard lock(rankings_mutex_);
                slot = {node, branch, at, limit, hints};
            }
            return hints;
        };
        std::vector<std::size_t> path{0};
        walk(key, [&](const std::string& part) {
            const auto& children = scopes_[path.back()].children;
            auto it = children.find(part);
            if (it == children.end()) return false;
            path.push_back(it->second);
            return true;
        });
        if (auto it = exact_.find(cue); it != exact_.end()) {
            result = rank(it->second, path.size()-1, true, k);
            if (result.size() == k) return result;
            for (const auto& h : result) emitted.insert(h.identity);
        }
        while (!path.empty() && result.size() < k) {
            for (const auto& h : scoped(path.back(), path.size()-1)) {
                if (h.identity == cue || !emitted.insert(h.identity).second) continue;
                result.push_back(h);
                if (result.size() == k) break;
            }
            path.pop_back();
        }
        return result;
    }
};

} // namespace teresis::agent
