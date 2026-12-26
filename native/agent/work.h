#pragma once

#include "store.h"
#include <algorithm>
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
                              Visible visible, Live live) const {
        std::vector<Hint> result;
        if (!k) return result;
        std::unordered_set<Id> emitted;
        auto fill = [&](const Stream& stream, std::size_t depth, bool exact) {
            std::unordered_map<Id, Hint> scores;
            double age = 0;
            for (auto i = stream.rbegin(); i != stream.rend(); ++i) {
                const auto& e = events_[*i];
                if (!visible(e.revision)) continue;
                ++age;
                const auto& group = e.members;
                const auto others = group.size() - (std::find(group.begin(), group.end(), cue) != group.end());
                if (!others) continue;
                const double share = 1 / (age * others);
                for (auto id : group) {
                    if (id == cue || emitted.contains(id)) continue;
                    auto& h = scores.try_emplace(id, Hint{id, 0, e.revision, 0, depth, exact}).first->second;
                    h.weight += share;
                    ++h.support;
                }
            }
            // Checking a live identity crosses the branch history and the
            // visibility bitmap. Only resolve candidates as the heap emits
            // them. A tombstone consumes no slot and never changes a vote.
            std::vector<Hint> ranked;
            ranked.reserve(scores.size());
            for (auto& [id, h] : scores) ranked.push_back(h);
            auto lower = [](const Hint& a, const Hint& b) {
                if (a.weight != b.weight) return a.weight < b.weight;
                if (a.latest != b.latest) return a.latest < b.latest;
                return a.identity > b.identity;
            };
            std::make_heap(ranked.begin(), ranked.end(), lower);
            while (!ranked.empty() && result.size() < k) {
                auto top = ranked.front();
                std::pop_heap(ranked.begin(), ranked.end(), lower);
                ranked.pop_back();
                if (!live(top.identity)) continue;
                result.push_back(top);
                emitted.insert(top.identity);
            }
        };
        std::vector<std::size_t> path{0};
        walk(key, [&](const std::string& part) {
            const auto& children = scopes_[path.back()].children;
            auto it = children.find(part);
            if (it == children.end()) return false;
            path.push_back(it->second);
            return true;
        });
        if (auto it = exact_.find(cue); it != exact_.end()) fill(it->second, path.size()-1, true);
        while (!path.empty() && result.size() < k) {
            fill(scopes_[path.back()].events, path.size()-1, false);
            path.pop_back();
        }
        return result;
    }
};

} // namespace teresis::agent
