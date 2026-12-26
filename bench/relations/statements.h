#pragma once
#include "question.h"
#include "read.h"

namespace teresis::agent::relations {
inline bool capital(Text s) {
    return !s.empty() && 'A' <= s.front() && s.front() <= 'Z';
}

inline Text trim(Text s) {
    while (!s.empty() && conversation::space(s.front())) s.remove_prefix(1);
    while (!s.empty() && conversation::space(s.back())) s.remove_suffix(1);
    return s;
}

struct Statement {
    const Passage& source;
    Text text, speaker;
    conversation::Header header;
    std::vector<Word> words;
    std::vector<Mask> matches;
    Mask topic = 0, author = 0;
    bool denies = false, total = false, ask = false, first = false, active = false, correction = false, uncertain = false;
    std::size_t previous = 0; // One-based index in the same message, zero if absent.

    Text w(std::size_t i) const { return at(words, i); }
    Text span(std::size_t begin, std::size_t end) const {
        return text.substr(words[begin].begin, words[end-1].end - words[begin].begin);
    }
    Text gap(std::size_t i) const {
        const auto begin = i ? words[i-1].end : 0;
        return text.substr(begin, (i < words.size() ? words[i].begin : text.size()) - begin);
    }
    Citation cite(Text s) const {
        return {source.id, source.offset + std::size_t(s.data() - source.text.data()), s.size()};
    }
};

inline Text sender(Text text, conversation::Header& header) {
    if (header.size) return {};
    auto date = calendar::parse(text.substr(0, 10));
    if (date && text.substr(10, 1) == " ") text.remove_prefix(11);
    auto end = text.find(':');
    if (end == Text::npos || end > 64 || end == 0 || end+1 == text.size() || !conversation::space(text[end+1]))
        return {};
    const auto name = text.substr(0, end);
    // A single account label, not an arbitrary clause before a colon.
    if (name.find_first_of(" \t\r\n.,;?!") != Text::npos) return {};
    header.size = end+1 + (date ? 11 : 0);
    header.day = date;
    return name;
}

inline bool boundary(Text body, std::size_t i) {
    if (body[i] == '\n' || body[i] == ';') return true;
    if (body[i] != '.' && body[i] != '?' && body[i] != '!') return false;
    if (i+1 < body.size() && !conversation::space(body[i+1])) return false;
    if (body[i] == '.' && i+1 < body.size()) {
        auto start = i;
        while (start && !conversation::space(body[start-1])) --start;
        auto word = body.substr(start, i-start);
        if ((word.size() == 1 && capital(word)) || one_of(word, {"Mr", "Mrs", "Ms", "Dr", "Prof", "St", "vs",
                                                               "e.g", "i.e", "Jan", "Feb", "Apr", "Aug",
                                                               "Sept", "Oct", "Nov", "Dec"})) return false;
    }
    return true;
}

inline void annotate(Statement& s, const Question& q) {
    for (std::size_t i = 0; i < s.words.size(); ++i) {
        const auto v = s.w(i);
        const auto bits = q.mask(s.words[i].stem);
        s.matches.push_back(bits);
        s.topic |= bits;
        s.first |= personal(v);
        s.active |= v == "i" || v == "we";
        s.total |= one_of(v, {"total", "altogether", "overall", "combined", "sum"});
        s.denies |= one_of(v, {"never", "not", "no", "cannot"});
        s.correction |= one_of(v, {"correction", "corrected", "changed", "updated", "switched", "moved",
                                   "replaced", "instead", "now"});
        s.uncertain |= one_of(v, {"never", "not", "no", "cannot", "might", "may", "maybe", "possibly", "could",
                                  "should", "would", "if", "probably", "unlikely", "or", "unless", "almost", "think", "believe",
                                  "roughly", "nearly", "approximately", "about", "imagine", "suppose", "example",
                                  "plan", "planning", "intend", "hope", "perhaps", "will", "allegedly"}) &&
                       !(v == "may" && reader::ordinal(s.w(i+1)) > 0) &&
                       !(v == "about" && reader::number(s.w(i+1)) < 0);
        if (v == "t" && (s.gap(i) == "'" || s.gap(i) == "’")) s.uncertain = s.denies = true;
        if ((v == "least" || v == "most") && s.w(i-1) == "at") s.uncertain = true;
        if (v == "than" && one_of(s.w(i-1), {"more", "fewer", "less"})) s.uncertain = true;
    }
    if (s.first && !s.speaker.empty())
        for (const auto& token : tokens(s.speaker)) s.author |= q.mask(token.stem);
}

inline std::vector<Statement> statements(const Question& q, std::span<const Passage> passages, std::optional<Day> day) {
    std::vector<Statement> result;
    for (const auto& p : passages) {
        auto header = p.offset ? conversation::Header{} : conversation::header(p.text);
        const Text name = p.offset ? Text{} : sender(p.text, header);
        if (header.role == Role::other || (day && header.day && *day < *header.day)) continue;
        Text body = Text(p.text).substr(header.size);
        bool clipped = p.offset != 0;
        std::size_t previous = 0;
        while (!body.empty()) {
            std::size_t n = 0;
            while (n < body.size() && !boundary(body, n)) ++n;
            if (n == body.size() && p.source_bytes - p.offset > p.text.size()) break;
            const auto text = trim(body.substr(0, n));
            bool ask = n < body.size() && body[n] == '?';
            body.remove_prefix(n + (n != body.size()));
            if (clipped) { clipped = false; continue; }
            if (text.empty()) continue;
            auto words = tokens(text);
            if (words.empty()) continue;
            auto& s = result.emplace_back(Statement{p, text, name, header, std::move(words), {}});
            s.ask = ask;
            s.previous = previous;
            annotate(s, q);
            previous = result.size();
        }
    }
    return result;
}

struct Context {
    Mask topic = 0;
    const Statement* statement = nullptr;
    Text name{};
};

struct Alias {
    const Statement* definition;
    Text name;
    Mask topic;
    bool disputed = false;
};

// Bind an explicit naming assertion to an exact mention. Never equate
// people merely because their descriptions have similar words.
inline std::vector<Alias> aliases(const std::vector<Statement>& all) {
    std::vector<Alias> out;
    for (const auto& s : all) {
        if (s.ask || s.uncertain || !s.topic) continue;
        for (std::size_t i = 1; i+1 < s.words.size(); ++i) {
            if (!one_of(s.w(i), {"is", "was", "named", "called"})) continue;
            auto a = i+1;
            if (one_of(s.w(a), {"named", "called"})) ++a;
            if (a >= s.words.size()) continue;
            auto b = a;
            while (b < s.words.size() && capital(s.span(b, b+1)) && !function(s.w(b))) ++b;
            if (b == a || b != s.words.size()) continue;
            Mask topic = 0;
            for (std::size_t j = 0; j < i; ++j) topic |= s.matches[j];
            if (!topic) continue;
            auto name = s.span(a, b);
            bool disputed = false;
            for (auto& other : out) {
                if (other.topic == topic && other.definition->header.role == s.header.role &&
                    other.definition->speaker == s.speaker && name != other.name)
                    disputed = other.disputed = true;
            }
            out.push_back(Alias{&s, name, topic, disputed});
            break;
        }
    }
    return out;
}

inline Context named_context(const Statement& s, const std::vector<Alias>& names) {
    Context found;
    for (auto& a : names) {
        if (a.disputed || !(a.topic & ~s.topic) || a.definition == &s ||
            a.definition->header.role != s.header.role || a.definition->speaker != s.speaker) continue;
        for (std::size_t i = 0; i < s.words.size(); ++i) {
            const auto name = s.text.substr(s.words[i].begin, a.name.size());
            if (name != a.name) continue;
            auto j = i;
            while (j+1 < s.words.size() && s.words[j].end < s.words[i].begin + name.size()) ++j;
            if (s.span(i, j+1) != name) continue;
            if (found.statement && (found.name != name || found.topic != a.topic)) return {};
            found = {a.topic, a.definition, name};
        }
    }
    return found;
}

// One edge only. Context may identify the topic, never supply the value.
// A question in a nearby session is not evidence for this reply.
inline Context context(const std::vector<Statement>& all, const Statement& s) {
    if (s.previous && (s.correction || one_of(s.w(0), {"it", "its", "he", "she", "they", "this", "that", "these",
                                                       "those", "his", "her", "their"}))) {
        const auto& prev = all[s.previous-1];
        if (!prev.ask && !prev.uncertain && prev.topic) return {prev.topic | prev.author, &prev};
    }
    if (s.header.role != Role::assistant && s.speaker.empty()) return {};
    const auto key = conversation::neighbor_key(s.source.key, Role::assistant);
    if (key.empty()) return {};
    Context best;
    for (auto& other : all) {
        if (key != other.source.key || !other.topic) continue;
        if (s.speaker.empty()) {
            if (other.header.role != Role::user) continue;
        } else if (other.speaker.empty() || !other.ask || other.speaker == s.speaker) continue;
        if (std::popcount(other.topic & ~s.topic) > std::popcount(best.topic & ~s.topic))
            best = {other.topic, &other};
    }
    return best;
}
} // namespace teresis::agent::relations
