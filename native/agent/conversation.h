#pragma once
#include "calendar.h"
#include "ranking.h"
#include "store.h"
#include <algorithm>
#include <unordered_map>

namespace teresis::agent::conversation {
using Text = std::string_view;
enum class Role { unspecified, user, assistant, other };

struct Header {
    Role role = Role::unspecified;
    std::optional<calendar::Day> day;
    std::size_t size = 0;
};

inline bool space(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r'; }

inline Header header(Text body) {
    // A source date is only an anchor for expressions such as "yesterday".
    // Never assume that the event itself happened when the turn was sent.
    Text s = body;
    auto day = calendar::parse(s.substr(0, 10));
    if (!day) day = calendar::parse(s.substr(0, 10), '/');
    if (day && s.size() > 10 && s[10] == ' ') {
        s.remove_prefix(11);
        if (s.size() >= 6 && s.front() == '(' && s.substr(4, 2) == ") ") s.remove_prefix(6);
        if (s.size() >= 6 && s[2] == ':' && s[5] == ' ') {
            const int hour = calendar::digits(s.substr(0, 2)), minute = calendar::digits(s.substr(3, 2));
            if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return {};
            s.remove_prefix(6);
        }
    }
    for (auto [prefix, role] : {std::pair<Text, Role>{"user:", Role::user}, {"assistant:", Role::assistant},
                                {"tool:", Role::other}, {"system:", Role::other}}) {
        if (s.starts_with(prefix) && (s.size() == prefix.size() || space(s[prefix.size()])))
            return {role, day, body.size() - s.size() + prefix.size()};
    }
    return {};
}

inline Role speaker(Text question) {
    auto word = [](char c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_';
    };
    // A question can reference both sides of the conversation. Keep the
    // ordinary reply order when the pronouns disagree about whose turn to find.
    Role target = Role::unspecified;
    std::string token;
    for (std::size_t i = 0; i < question.size();) {
        if (!word(question[i])) { ++i; continue; }
        token.clear();
        while (i < question.size() && word(question[i])) {
            auto c = question[i++];
            token += (c >= 'A' && c <= 'Z') ? char(c - 'A' + 'a') : c;
        }
        Role role;
        if (token == "you" || token == "your" || token == "yours") role = Role::assistant;
        else if (token == "i" || token == "me" || token == "my" || token == "mine" || token == "we" ||
                 token == "our" || token == "ours" || token == "us") role = Role::user;
        else continue;
        if (target != Role::unspecified && target != role) return Role::unspecified;
        target = role;
    }
    return target;
}

inline std::string neighbor_key(Text key, Role role) {
    if (role != Role::user && role != Role::assistant) return {};
    const auto slash = key.rfind('/');
    if (slash == Text::npos || !slash) return {};
    const auto part = key.substr(slash+1);
    if (part.empty() || (part.size() > 1 && part.front() == '0')) return {};
    std::uint64_t n;
    const auto end = part.data() + part.size();
    const auto r = std::from_chars(part.data(), end, n);
    if (r.ec != std::errc{} || r.ptr != end) return {};
    if (role == Role::user) {
        if (n == UINT64_MAX) return {};
        ++n;
    } else {
        if (!n) return {};
        --n;
    }
    return std::string(key.substr(0, slash + 1)) + std::to_string(n);
}

// A user and their immediate reply may describe the same thing with
// different words. Share direct relevance once, without feedback loops.
template<class Read, class Lookup>
std::vector<Hit> exchanges(const std::vector<Hit>& pool, Role target, Read read, Lookup lookup) {
    struct Candidate { Id id; Role role; double score; };
    std::vector<Candidate> candidates;
    std::unordered_map<Id, std::size_t> positions;
    auto add = [&](Id id, Role role, double score) {
        auto [it, fresh] = positions.try_emplace(id, candidates.size());
        if (fresh) candidates.push_back({id, role, score});
        else candidates[it->second].score += score;
    };
    for (auto h : pool) add(h.id, header(read(h.id).text).role, h.score);
    for (std::size_t i = 0; i < pool.size(); ++i) {
        const auto role = candidates[i].role;
        const auto key = neighbor_key(read(pool[i].id).key, role);
        if (key.empty()) continue;
        auto id = lookup(key);
        if (!id) continue;
        const auto other = header(read(id).text).role;
        if (other == (role == Role::user ? Role::assistant : Role::user))
            add(id, other, pool[i].score / 2.0);
    }
    std::stable_sort(candidates.begin(), candidates.end(), [&](const Candidate& a, const Candidate& b) {
        if (target != Role::unspecified && (a.role == target) != (b.role == target)) return a.role == target;
        return a.score > b.score;
    });
    std::vector<Hit> out;
    out.reserve(candidates.size());
    for (const auto& c : candidates) out.push_back({c.id, static_cast<float>(c.score)});
    return out;
}
} // namespace teresis::agent::conversation
