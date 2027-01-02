#pragma once
#include <deque>
#include <set>
#include "pattern.h"

// The same checks as teresis/secrets.py and teresis/threats.py. The rules come
// from there through shared.h. Only the extra test after each match is here.
namespace teresis::agent {
class Guard {
public:
    Guard() {
        for (const auto& rule : shared::secret_rules) secrets_.emplace_back(rule);
        for (const auto& rule : shared::threat_rules) threats_.emplace_back(rule);
    }
    bool secret(std::u32string_view text) const {
        std::size_t i = 0;
        for (const auto& rule : shared::secret_rules) {
            const auto& pattern = secrets_[i++];
            for (std::size_t at = 0; at <= text.size();) {
                const auto match = pattern.search(text, at);
                if (!match) break;
                if (live(rule.kind, pattern, *match)) return true;
                const auto [first, last] = match->groups[0];
                at = last > first ? last : last + 1;
            }
        }
        return false;
    }
    std::string_view threat(std::u32string_view text) const {
        std::size_t i = 0;
        for (const auto& rule : shared::threat_rules) if (threats_[i++].search(text)) return rule.kind;
        for (const char32_t c : text)
            if (c == 0x202d || c == 0x202e || (c >= 0xe0000 && c <= 0xe007f)) return "invisible_text";
        return {};
    }

    // JournalMemory screens both fields, and applies structural_injected
    // only to the body of a fact. MCP input rules remain separate.
    bool journal_field(std::u32string_view text, bool body) const {
        if (text.size() > 4000 || text.find(U'\0') != text.npos ||
            std::all_of(text.begin(), text.end(), is_space) || secret(text) || !threat(text).empty()) return false;
        if (!body) return true;
        static const Pattern block(shared::journal_rules[0]);
        const auto folded = lower(text);
        if (folded.find(U"<memory-context") != folded.npos || block.search(text)) return false;
        for (const auto marker : shared::journal_markers)
            if (std::search(folded.begin(), folded.end(), marker.begin(), marker.end()) != folded.end()) return false;
        return true;
    }

private:
    using View = std::u32string_view;
    static bool any_of(View chars, char32_t c) { return chars.find(c) != View::npos; }
    static View trim(View v) {
        while (!v.empty() && any_of(U".,;:!?)]}\"'", v.back())) v.remove_suffix(1);
        return v;
    }
    // Python's lower(), as far as it can produce an ASCII letter.
    static std::u32string lower(View v) {
        std::u32string out;
        for (const char32_t c : v) {
            if (c == 0x130) out += U"i\u0307";
            else out += c >= 'A' && c <= 'Z' ? c + 32 : c == 0x212a ? U'k' : c;
        }
        return out;
    }
    template <std::size_t N>
    static bool listed(const std::string_view (&words)[N], View word) {
        return std::any_of(std::begin(words), std::end(words), [&](std::string_view w) {
            return std::equal(w.begin(), w.end(), word.begin(), word.end(),
                              [](char a, char32_t b) { return static_cast<char32_t>(a) == b; });
        });
    }
    static bool placeholder_word(View v) {
        const auto text = lower(v);
        std::u32string part;
        for (std::size_t i = 0; i <= text.size(); ++i) {
            const char32_t c = i < text.size() ? text[i] : 0;
            if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) { part += c; continue; }
            if (!part.empty() && listed(shared::placeholder_words, part)) return true;
            part.clear();
        }
        return false;
    }
    static bool filler(View v) {
        return std::all_of(v.begin(), v.end(), [](char32_t c) { return any_of(U"x*._-", c); });
    }
    static bool placeholder(View v) {
        v = trim(v);
        while (!v.empty() && any_of(U"'\"", v.front())) v.remove_prefix(1);
        while (!v.empty() && any_of(U"'\"", v.back())) v.remove_suffix(1);
        return v.size() < 16 || any_of(U"$<`{[(", v[0]) || v.find_first_of(U"([{<$") != View::npos || filler(v)
               || placeholder_word(v);
    }
    static bool card(View raw) {
        std::vector<int> digits;
        bool gap = true;
        for (const char32_t c : raw) {
            const bool between = c == ' ' || c == '-';
            if (between && gap) return false;
            gap = between;
            if (between) continue;
            // Every Unicode run of decimal digits starts at a zero.
            const auto run = std::prev(std::upper_bound(std::begin(shared::decimal), std::end(shared::decimal), c,
                [](char32_t x, const shared::Range& r) { return x < r.first; }));
            if (digits.empty() && (c < '2' || c > '6')) return false;
            digits.push_back(static_cast<int>((c - run->first) % 10));
        }
        if (gap || digits.size() < 13 || digits.size() > 19) return false;
        // Compare characters, not values: the same digit in two scripts counts as two.
        std::set<char32_t> kinds;
        for (const char32_t c : raw) if (c != ' ' && c != '-') kinds.insert(c);
        if (kinds.size() < 2) return false;
        int total = 0;
        for (std::size_t i = 0; i < digits.size(); ++i) {
            const int d = digits[digits.size() - 1 - i] * (i % 2 ? 2 : 1);
            total += d > 9 ? d - 9 : d;
        }
        return total % 10 == 0;
    }
    static bool live(std::string_view kind, const Pattern& pattern, const Pattern::Match& match) {
        if (kind == "payment_card") return card(match[0]);
        if (kind == "uri_credential") {
            const auto v = match[1];
            return v.size() >= 4 && !any_of(U"$<`{[(", v[0]) && !filler(v) && !placeholder_word(v);
        }
        if (kind == "env_secret") return !placeholder(match[pattern.group("v")]);
        if (kind == "password_phrase") {
            const auto v = trim(match[pattern.group("v")]);
            if (v.size() < 6 || any_of(U"$<`{[(*", v[0]) || listed(shared::not_passwords, lower(v)) || placeholder_word(v))
                return false;
            return std::any_of(v.begin(), v.end(), [](char32_t c) { return within(shared::digit, c) || !is_alnum(c); });
        }
        return true;
    }
    std::deque<Pattern> secrets_, threats_;
};
} // namespace teresis::agent
