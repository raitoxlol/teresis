#pragma once
#include "ranking.h"
#include <deque>

namespace teresis::agent {

// One vote per distinct stem. Integer information weights keep ties stable
// when the same set enters and leaves a sliding window in a different order.
class Focus {
    struct Term { std::size_t weight, count; };
    std::unordered_map<std::string, Term> terms_;

    static bool space(char c) { return c == ' ' || c == '\n' || c == '\r' || c == '\t'; }
    static bool boundary(std::string_view s, std::size_t i) {
        return i == s.size() || (static_cast<unsigned char>(s[i]) & 0xc0) != 0x80;
    }

public:
    Focus(const experimental::Index& index, std::size_t view, const Forms& forms, std::string_view query) {
        const auto total = index.statistics(view).first;
        std::vector<std::uint64_t> masks;
        for (const auto& stem : query_stems(query)) {
            auto it = forms.find(stem);
            if (it == forms.end() || terms_.contains(stem)) continue;
            auto df = index.document_count(view, it->second, masks);
            if (df) terms_.emplace(stem, Term{static_cast<std::size_t>(std::bit_width(std::size_t(total) / df)), 0});
        }
    }

    std::pair<std::size_t, std::size_t> select(std::string_view s, std::size_t limit) {
        if (s.size() <= limit) return {0, s.size()};
        struct Match { std::size_t begin; Term* term; };
        std::deque<Match> window;
        std::size_t score = 0, best = 0, left = 0, right = 0;
        scan_terms(s, [&](const auto& stem, auto begin, auto end) {
            auto it = terms_.find(stem);
            if (it == terms_.end() || end - begin > limit) return;
            auto& t = it->second;
            if (!t.count++) score += t.weight;
            window.push_back({begin, &t});
            // A repeated leftmost term adds no information. Retire it even
            // if it fits, so ties favor the smallest interval of evidence.
            while (end - window.front().begin > limit || window.front().term->count > 1) {
                auto& old = *window.front().term;
                if (!--old.count) score -= old.weight;
                window.pop_front();
            }
            const auto start = window.front().begin;
            if (score > best || (score == best && end-start < right-left)) {
                best = score;
                left = start;
                right = end;
            }
        });
        for (auto m : window) m.term->count = 0;

        // Center on the evidence, then include its enclosing sentences
        // if they fit. Never cross a UTF-8 boundary to meet a byte limit.
        auto padding = (limit - (right-left)) / 2;
        auto lo = std::min(s.size()-limit, left > padding ? left-padding : 0);
        auto hi = lo + limit;
        if (best) {
            auto cut = [&](std::size_t i) {
                return !i || i == s.size() || s[i-1] == '\n' ||
                    (space(s[i]) && (s[i-1] == '.' || s[i-1] == '?' || s[i-1] == '!'));
            };
            auto a = left, b = right;
            while (a && !cut(a)) --a;
            while (b < s.size() && !cut(b)) ++b;
            while (a < left && space(s[a])) ++a;
            if (b-a <= limit) {
                lo = std::clamp(lo, b > limit ? b-limit : 0, a);
                hi = lo + limit;
                while (lo < a && !cut(lo)) ++lo;
                while (hi > b && !cut(hi)) --hi;
                while (lo < a && space(s[lo])) ++lo;
                while (hi > b && space(s[hi-1])) --hi;
            }
        }
        while (lo < hi && !boundary(s, lo)) ++lo;
        while (hi > lo && !boundary(s, hi)) --hi;
        return {lo, hi-lo};
    }
};

} // namespace teresis::agent
