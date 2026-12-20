#pragma once
#include "../cases/layout.h"
#include <array>
#include <set>

namespace teresis::agent::transfer {
using namespace cases::layout;

// No term or hash of a term is carried into a tree. Token equality
// is computed within one question and one statement.
struct Query : Request {
    Mask focus = 0, proper = 0;
    Kind aux = edge, clue = edge;
    std::vector<Word> raw;
    std::size_t hole = 0;
    explicit Query(Text question) : Request(question), raw(tokens(question)) {
        bool opened = false;
        for (const auto& word : raw) {
            auto literal = question.substr(word.begin, word.end-word.begin);
            if (capital(literal)) proper |= match(word);
            if (one_of(word.word, {"what", "which", "who", "whose", "how", "why", "when", "where"}))
                if (!opened) { hole = &word-raw.data(); opened = true; }
            if (!opened || aux != edge) continue;
            if (auxiliary(word.word)) aux = category(literal, word.word);
            else if (auto bit = match(word)) {
                focus |= bit;
                if (clue == edge) clue = category(literal, word.word);
            }
        }
    }
};

template<class... U>
auto pack(U... values) {
    return std::array<std::uint8_t, sizeof...(U)>{
        std::uint8_t(std::min(31u, unsigned(values)))...
    };
}

// Count matching runs on either side of a proposed replacement. A
// connector such as "from" can matter even though it is not a topic.
struct Alignment {
    struct Link {
        unsigned left = 0, right = 0;
        bool follows = false, precedes = false;
    };
    std::vector<Link> links;
    unsigned longest = 0;
    Alignment(const Sentence& s, const Query& q) : links(s.info.size()) {
        std::vector<unsigned> lengths(q.raw.size()+1);
        for (std::size_t i = 0; i < s.words.size(); ++i) {
            for (auto j = q.raw.size(); j--;) {
                auto& n = lengths[j+1];
                if (s.words[i].stem != q.raw[j].stem) { n = 0; continue; }
                n = lengths[j]+1;
                const auto first = i+1-n;
                links[first].right = std::max(links[first].right, n);
                links[i].left = std::max(links[i].left, n);
                links[i].precedes |= j+1 == q.hole;
                links[i].follows |= j == q.hole+1;
                longest = std::max(n, longest);
            }
        }
        for (std::size_t i = 1; i < links.size(); ++i)
            if (links[i-1].right) links[i].right = std::max(links[i].right, links[i-1].right-1);
    }
};

struct Inside {
    Mask overlap = 0;
    unsigned numbers = 0, names = 0, other = 0, dates = 0;
    unsigned pauses = 0, questions = 0, functions = 0, hyphens = 0;
    void add(const Position& p, bool first) {
        overlap |= p.matched;
        numbers += p.kind == digit || p.kind == four_digits || p.kind == numeral;
        names += p.kind == initial || p.kind == upper;
        dates += p.kind == date_word || p.kind == four_digits;
        other += p.kind == common;
        functions += p.kind >= pronoun;
        questions += p.matched != 0;
        pauses += !first && (p.left == comma || p.left == mark);
        hyphens += !first && p.left == compound;
    }
};

inline unsigned size_band(std::size_t n) {
    return n < 8 ? unsigned(n) : unsigned(std::bit_width(n)+4);
}

inline unsigned share(Mask bits, std::size_t total) {
    return total ? 16*std::popcount(bits)/total : 0;
}

// A boundary has two sides. Distinguish the missing part of the
// question from words already supplied, and measure support *outside*
// the span. Directions and neighboring word classes are independent.
inline auto describe(const Query& q, const Sentence& s, std::size_t a, std::size_t b,
              const Inside& span, Mask prefix, Mask suffix, const Alignment& matches) {
    const auto n = s.info.size();
    auto kind = [&](std::size_t i) { return i < n ? s.info[i].kind : edge; };
    auto matched = [&](std::size_t i) { return i < n ? s.info[i].matched : 0; };
    const auto& first = s.info[a];
    const auto& last = s.info[b];
    auto left = first.before, right = last.after;
    auto prev = left ? matched(a-left) : 0;
    auto next = right ? matched(b+right) : 0;
    const auto len = b-a+1;
    const auto terms = q.words.size();
    const auto seen = (prefix | suffix) & ~span.overlap;
    const auto near = (first.local | last.local) & seen;
    auto bits = [](Mask m) { return std::popcount(m); };
    auto order = [&](Mask m) {
        if (!m) return 0u;
        return unsigned(m == 1) + 2*unsigned(std::size_t(std::bit_width(m)) == terms)
             + 4*unsigned(bool(m&q.focus)) + 8*unsigned(bool(m&q.proper)) + 1;
    };
    Alignment::Link empty;
    const auto& head = a ? matches.links[a-1] : empty;
    const auto& tail = b+1 < n ? matches.links[b+1] : empty;
    return pack(q.form, q.clue, q.aux, size_band(terms), bits(q.proper), bits(q.focus),
                first.kind, last.kind, kind(a-1), kind(b+1), kind(a-2), kind(b+2),
                kind(a+1), kind(b-1), first.left, last.right, first.right, last.left,
                size_band(len), size_band(n), a == 0, b+1 == n, len == n,
                span.numbers, span.names, span.dates, span.other, span.functions, span.pauses, span.hyphens,
                span.names == len, span.numbers == len, span.other == len, span.functions == len,
                span.questions, bits(span.overlap), bits(seen), bits(near), bits(prefix), bits(suffix),
                first.matched != 0, last.matched != 0, matched(a-1) != 0, matched(b+1) != 0,
                bits(first.local & seen), bits(last.local & seen), bits(q.proper & seen), bits(q.focus & seen),
                share(seen, terms), share(near, terms), share(s.topic, terms), share(span.overlap, terms),
                terms-bits(seen), size_band(left), size_band(right), order(prev), order(next),
                prev && next && prev < next, bool(prev & next), bits(prefix & suffix),
                left ? kind(a-left) : edge, right ? kind(b+right) : edge,
                size_band(a), size_band(n-1-b), bits(q.focus & span.overlap),
                bits(q.proper & span.overlap), bits((q.proper | q.focus) & ~s.topic),
                head.left, tail.right, head.precedes, tail.follows, head.left+tail.right,
                matches.links[a].right, matches.links[b].left, matches.longest,
                first.before && !last.after, !first.before && last.after,
                kind(a-1) == initial && first.kind == initial, kind(b+1) == initial && last.kind == initial,
                len > 1 && kind(a+1) == initial, len > 1 && kind(b-1) == initial,
                len > 1 && first.kind == definite, len > 1 && last.kind == common);
}

using Row = decltype(describe(std::declval<Query>(), std::declval<Sentence>(), 0, 0, {}, 0, 0, std::declval<Alignment>()));

struct Location {
    Id id;
    std::size_t offset;
    Text text;
};

template<class Visit>
void positions(Text question, std::span<const Passage> passages, Visit visit) {
    if (question.size() > 4096) return;
    if (passages.size() > 10) throw std::invalid_argument("too many excerpts");
    const Query q(question);
    std::size_t remaining = 4096;
    std::set<Id> ids;
    for (const auto& p : passages) {
        if (!p.id || !ids.insert(p.id).second || p.text.size() > remaining ||
            p.offset > p.source_bytes || p.text.size() > p.source_bytes-p.offset)
            throw std::invalid_argument("invalid evidence window");
        remaining -= p.text.size();
        const auto h = p.offset ? conversation::Header{} : conversation::header(p.text);
        if (h.role == Role::other || (h.role != Role::unspecified && q.role != Role::unspecified && h.role != q.role))
            continue;
        sentences(Text(p.text).substr(h.size), p.offset, p.text.size() < p.source_bytes-p.offset, [&](Text line, bool ask) {
            if (ask) return;
            const Sentence s(line, q);
            if (!s.topic) return;
            const auto n = s.info.size();
            const Alignment matches(s, q);
            std::vector<Mask> suffix(n+1, 0);
            for (auto i = n; i--;) suffix[i] = suffix[i+1] | s.info[i].matched;
            Mask prefix = 0;
            for (std::size_t a = 0; a < n; ++a) {
                Inside span;
                for (auto b = a; b < std::min(n, a+32); ++b) {
                    span.add(s.info[b], a == b);
                    if (!(s.topic & ~span.overlap)) continue;
                    auto text = s.literal(a, b);
                    auto start = p.offset + std::size_t(text.data() - p.text.data());
                    visit(Location{p.id, start, text}, describe(q, s, a, b, span, prefix, suffix[b+1], matches));
                }
                prefix |= s.info[a].matched;
            }
        });
    }
}
} // namespace teresis::agent::transfer
