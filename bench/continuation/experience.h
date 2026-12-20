#pragma once

#include <algorithm>
#include <cstdint>
#include <span>
#include <vector>
#include <unordered_map>
#include <unordered_set>

namespace teresis::agent {

// An episode is one observed set, never a clique of inferred dependencies.
// Tokens are opaque to the predictor. A caller resolves them in its own view.
using Token = std::uint32_t;
struct Prediction {
    Token token;
    double mass = 0;
    std::size_t support = 0;
    std::uint64_t last = 0;
};

class Experience {
    struct Episode {
        std::uint64_t revision;
        std::vector<Token> members;
    };
    std::vector<Episode> events_;
    std::unordered_map<Token, std::vector<std::size_t>> by_token_;

public:
    void learn(std::uint64_t revision, std::vector<Token> members) {
        std::sort(members.begin(), members.end());
        members.erase(std::unique(members.begin(), members.end()), members.end());
        for (auto member : members) by_token_[member].push_back(events_.size());
        events_.push_back({revision, std::move(members)});
    }

    // Time advances only when the same cue is used. Unrelated work cannot
    // decay a task. Repeated cues within one episode count only once.
    template<class Visible, class Live>
    std::vector<Prediction> predict(std::span<const Token> cues, std::size_t k,
                                    Visible visible, Live live) const {
        if (cues.empty() || !k) return {};
        const std::unordered_set<Token> known(cues.begin(), cues.end());
        std::unordered_map<Token, Prediction> scores;
        for (auto cue : known) {
            auto row = by_token_.find(cue);
            if (row == by_token_.end()) continue;
            double age = 0;
            for (auto i = row->second.rbegin(); i != row->second.rend(); ++i) {
                const auto& e = events_[*i];
                if (!visible(e.revision)) continue;
                ++age;
                const auto matches = std::count_if(e.members.begin(), e.members.end(),
                                                   [&](Token t) { return known.contains(t); });
                const auto missing = e.members.size() - matches;
                if (!missing) continue;
                // Divide a reminder across its unknown members. A broad
                // import is weaker evidence than a focused working set.
                const double share = matches / (age * missing);
                for (auto token : e.members) {
                    if (known.contains(token) || !live(token)) continue;
                    auto& p = scores.try_emplace(token, Prediction{token}).first->second;
                    p.mass += share;
                    ++p.support;
                    p.last = std::max(p.last, e.revision);
                }
            }
        }
        std::vector<Prediction> result;
        result.reserve(scores.size());
        for (auto& [token, p] : scores) result.push_back(p);
        k = std::min(k, result.size());
        std::partial_sort(result.begin(), result.begin()+k, result.end(), [](auto a, auto b) {
            if (a.mass != b.mass) return a.mass > b.mass;
            if (a.last != b.last) return a.last > b.last;
            return a.token < b.token;
        });
        result.resize(k);
        return result;
    }
};
} // namespace teresis::agent
