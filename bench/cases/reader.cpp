#include "reader.h"
#include "../relations/statements.h"
#include <cmath>
#include <limits>
#include <tuple>
#include <set>

namespace teresis::agent::cases {
namespace {
using namespace relations;
using reader::one_of;

// A case describes positions, not words. The same bins serve completely
// different subjects, document collections and speakers.
enum Form : unsigned { other, person, place, time, year, count, amount, duration, reason, manner,
                       title, subject, object, which, property, percent, forms };
enum Kind : unsigned { edge, digit, four_digits, numeral, date_word, upper, initial, common, gerund, past,
                       pronoun, indefinite, definite, copula, auxiliary_verb, of, in, to, by, prep, conjunction,
                       relative, possessive, qualifier, kinds };
enum Gap : unsigned { boundary_gap, blank, quote, comma, mark, compound, symbol, bracket, gaps };

struct Request {
    Form form = other;
    Role role = Role::unspecified;
    std::vector<std::string> words;
    explicit Request(Text question) {
        const auto t = tokens(question);
        role = conversation::speaker(question);
        for (std::size_t i = 0; i < t.size(); ++i) {
            auto x = at(t, i), y = at(t, i+1);
            if (one_of(x, {"who", "whom", "whose"})) form = person;
            else if (x == "where") form = place;
            else if (x == "when") form = time;
            else if (x == "why") form = reason;
            else if (x == "how") {
                form = y == "many" ? count : y == "much" ? amount : y == "long" ? duration : manner;
            } else if (x == "what" || x == "which") {
                if (y == "year") form = year;
                else if (one_of(y, {"date", "day", "time", "month"})) form = time;
                else if (one_of(y, {"percent", "percentage"})) form = percent;
                else if (one_of(y, {"city", "country", "place", "state", "location"})) form = place;
                else if (linking(y)) form = property;
                else if (auxiliary(y)) form = object;
                else form = x == "which" ? which : subject;
            } else continue;
            break;
        }
        for (const auto& w : t) {
            if (one_of(w.word, {"name", "named", "called", "title"}) &&
                (form == subject || form == object || form == property || form == which)) {
                form = title;
                continue;
            }
            if (function(w.word) || one_of(w.word, {"kind", "type", "long"})) continue;
            if (words.size() < 64 && std::find(words.begin(), words.end(), w.stem) == words.end())
                words.push_back(w.stem);
        }
    }

    Mask match(const Word& token) const {
        const auto p = std::find(words.begin(), words.end(), token.stem);
        return p == words.end() ? 0 : Mask{1} << (p-words.begin());
    }
};

Kind category(Text literal, Text word) {
    if (calendar::digits(word) >= 0) return word.size() == 4 ? four_digits : digit;
    if (reader::number(word) >= 0) return numeral;
    if (reader::month_number(word) || one_of(word, {"yesterday", "today", "tomorrow", "sunday", "monday",
                        "tuesday", "wednesday", "thursday", "friday", "saturday"})) return date_word;
    if (personal(word) || one_of(word, {"he", "she", "it", "him", "they", "you", "them"})) return pronoun;
    if (word == "s" || one_of(word, {"their", "his", "her", "its", "your"})) return possessive;
    if (word == "the") return definite;
    if (word == "a" || word == "an") return indefinite;
    if (linking(word)) return copula;
    if (auxiliary(word)) return auxiliary_verb;
    if (word == "of") return of;
    if (word == "in" || word == "on" || word == "at") return in;
    if (word == "to") return to;
    if (word == "by") return by;
    if (preposition(word)) return prep;
    if (one_of(word, {"and", "or", "but", "if", "though", "because", "while"})) return conjunction;
    if (one_of(word, {"who", "which", "where", "that", "whose", "when", "what"})) return relative;
    if (capital(literal)) return std::all_of(literal.begin(), literal.end(), capitalized) ? upper : initial;
    if (word.ends_with("ly")) return qualifier;
    if (word.ends_with("ing")) return gerund;
    if (word.ends_with("ed")) return past;
    return common;
}

Gap separator(Text gap) {
    if (gap.find_first_of("\"'`") != Text::npos || gap.find("“") != Text::npos || gap.find("”") != Text::npos)
        return quote;
    if (gap.find_first_of("()[]") != Text::npos) return bracket;
    if (gap.find_first_of("$#%") != Text::npos || gap.find("€") != Text::npos) return symbol;
    if (gap.find(',') != Text::npos) return comma;
    if (gap.find_first_of(":;!?=") != Text::npos) return mark;
    if (gap.find_first_of("-./_") != Text::npos) return compound;
    return blank;
}

struct Position {
    Mask matched = 0, local = 0;
    Kind kind = edge;
    Gap left = boundary_gap, right = boundary_gap;
    unsigned before = 0, after = 0;
};

struct Sentence {
    Text text;
    std::vector<Word> words;
    std::vector<Position> info;
    Mask topic = 0;

    Sentence(Text line, const Request& request) : text(line), words(tokens(line)), info(words.size()) {
        for (std::size_t i = 0; i < words.size(); ++i) {
            auto& p = info[i];
            const auto& w = words[i];
            p.kind = category(line.substr(w.begin, w.end-w.begin), w.word);
            p.matched = request.match(w);
            topic |= p.matched;
            if (i) {
                p.left = info[i-1].right = separator(line.substr(words[i-1].end, w.begin-words[i-1].end));
            }
        }
        // Distances are measured to known question words OUTSIDE a
        // proposed answer. A candidate cannot corroborate itself.
        unsigned d = 0;
        for (auto& p : info) {
            p.before = d;
            if (p.matched) d = 1;
            else if (d) ++d;
        }
        d = 0;
        for (std::size_t i = info.size(); i--;) {
            auto& p = info[i];
            p.after = d;
            if (p.matched) d = 1;
            else if (d) ++d;
            for (auto j = i > 4 ? i-4 : 0; j < std::min(info.size(), i+5); ++j) p.local |= info[j].matched;
        }
    }

    Text literal(std::size_t a, std::size_t b) const {
        auto first = words[a].begin, end = words[b].end;
        if (info[a].kind == digit || info[a].kind == four_digits) {
            auto prefix = text.substr(0, first);
            for (Text unit : {Text("$"), Text("€"), Text("£"), Text("¥"), Text("−"), Text("#"), Text("-")})
                if (prefix.ends_with(unit)) first -= unit.size();
        }
        if (text.substr(end).starts_with('%')) ++end;
        return text.substr(first, end-first);
    }
};

template<class Add>
void sentences(Text body, bool skip_left, bool skip_right, Add add) {
    while (!body.empty()) {
        std::size_t end = 0;
        while (end < body.size() && !boundary(body, end)) ++end;
        if (end == body.size() && skip_right) return;
        if (!skip_left && end) add(body.substr(0, end), end < body.size() && body[end] == '?');
        skip_left = false;
        body.remove_prefix(end + (end != body.size()));
    }
}

// Each pair of tables supplies one view of a quote. Withhold one view
// at a time at read time to measure whether a result depends on it.
constexpr unsigned length_limit = 32;
constexpr std::array<unsigned, 10> sizes{
    unsigned(forms)*kinds*kinds*gaps, kinds*kinds*kinds,
    unsigned(forms)*kinds*kinds*gaps, kinds*kinds*kinds,
    forms*length_limit*64, unsigned(forms)*kinds*kinds*4,
    forms*8*8*4, 8*8*8*4,
    forms*6*6*4, 6*6*6*6};
using Shape = std::array<unsigned, sizes.size()>;

unsigned distance(unsigned d) {
    return d <= 3 ? d : std::min(7u, 2u + std::bit_width(d-1));
}

unsigned fraction(Mask m, std::size_t n) {
    if (!m || !n) return 0;
    return 1 + 4*std::popcount(m)/n;
}

template<class Offer>
void patterns(const Request& q, const Sentence& s, Offer offer) {
    const auto n = s.info.size();
    const unsigned form = q.form;
    auto kind = [&](std::size_t i) { return i < n ? s.info[i].kind : edge; };
    const auto coverage = fraction(s.topic, q.words.size());
    for (std::size_t a = 0; a < n; ++a) {
        auto& first = s.info[a];
        const unsigned left = distance(first.before);
        const auto opening = ((form*kinds + kind(a-1))*kinds + first.kind)*gaps + first.left;
        const auto lead = (kind(a-1)*unsigned(kinds)+first.kind)*kinds + kind(a+1);
        Mask shared = 0;
        unsigned shape = 0;
        bool pause = false;
        for (auto b = a; b < std::min(n, a+length_limit); ++b) {
            const auto& last = s.info[b];
            const unsigned right = distance(last.after);
            const auto closing = ((form*kinds + kind(b+1))*kinds + last.kind)*gaps + last.right;
            const auto tail = (kind(b+1)*unsigned(kinds)+last.kind)*kinds + kind(b-1);
            shared |= last.matched;
            const unsigned bit = last.kind == digit || last.kind == four_digits ? 0 :
                last.kind == numeral ? 1 : last.kind == date_word ? 2 :
                last.kind == upper || last.kind == initial ? 3 : last.kind == common ? 4 : 5;
            shape |= 1u << bit;
            pause |= a != b && (last.left == comma || last.left == mark);
            auto echo = std::min(3u, unsigned(std::popcount(shared)));
            const auto local = (first.local | last.local) & ~shared;
            const auto outside = s.topic & ~shared;
            const auto flags = unsigned(pause)*2 + (a == b);
            const auto length = static_cast<unsigned>(b-a);
            const auto near = fraction(local, q.words.size());
            const auto known = fraction(outside, q.words.size());
            const auto diversity = std::min(5u, unsigned(std::popcount(outside)));
            Shape descriptor{
                opening, lead, closing, tail,
                (form*length_limit+length)*64+shape, ((form*kinds+first.kind)*kinds+last.kind)*4+flags,
                ((form*8+left)*8+right)*4+echo, ((left*8+right)*8+std::min(7u, length))*4+echo,
                ((form*6+known)*6+near)*4+echo, ((coverage*6+known)*6+near)*6+diversity
            };
            offer(a, b, descriptor, int(std::popcount(outside)));
        }
    }
}
} // namespace

Book::Book() {
    for (std::size_t i = 0; i < tables_.size(); ++i) tables_[i].resize(sizes[i]);
}
std::size_t Book::bytes() const {
    std::size_t n = 0;
    for (const auto& t : tables_) n += t.capacity()*sizeof(Bin);
    return n;
}

bool Book::note(Text question, Text passage, std::size_t start, std::size_t end) {
    if (closed_) throw std::logic_error("case memory sealed");
    if (start >= end || end > passage.size() || passage.size() > 4096 || question.size() > 4096)
        throw std::invalid_argument("invalid worked example");
    Request q(question);
    std::vector<Sentence> chunks;
    std::size_t chosen = 0, first = 0, last = 0;
    bool found = false;
    sentences(passage, false, false, [&](Text text, bool) {
        Sentence& chunk = chunks.emplace_back(text, q);
        auto offset = std::size_t(text.data() - passage.data());
        auto& words = chunk.words;
        if (start >= offset+text.size() || end <= offset || words.empty()) return;
        std::size_t i = 0;
        while (i < words.size() && offset + words[i].end <= start) ++i;
        auto j = i;
        while (j < words.size() && offset + words[j].begin < end) ++j;
        if (i == j || start > offset+words[i].begin || end < offset+words[j-1].end ||
            j-i > length_limit || start < offset || end > offset+text.size()) return;
        chosen = chunks.size()-1;
        first = i;
        last = j-1;
        found = true;
    });
    if (!found || q.words.empty()) return false;
    for (std::size_t line = 0; line < chunks.size(); ++line) {
        patterns(q, chunks[line], [&](auto a, auto b, const Shape& pattern, int) {
            const bool hit = line == chosen && a == first && b == last;
            for (std::size_t k = 0; k < pattern.size(); ++k) {
                auto& bin = tables_[k][pattern[k]];
                if (bin.seen == UINT32_MAX) throw std::overflow_error("too many cases");
                ++bin.seen;
                bin.chosen += hit;
            }
        });
    }
    ++examples_;
    return true;
}

std::size_t Book::seal() {
    if (closed_) return examples_;
    if (!examples_) throw std::invalid_argument("no evidence");
    for (auto& table : tables_) {
        std::size_t occurrences = 0, answers = 0;
        for (const auto& bin : table) {
            occurrences += bin.seen;
            answers += bin.chosen;
        }
        if (answers != examples_) throw std::logic_error("inconsistent case index");
        // Log ratio of observed to expected selections. Add one
        // to both counts, so an unseen clue is neutral.
        const auto chance = double(answers)/double(occurrences);
        for (auto& bin : table) {
            const double ratio = (bin.chosen+1.0)/(bin.seen*chance+1.0);
            bin.gain = int(std::round(1024*std::log2(ratio)));
        }
    }
    closed_ = true;
    return examples_;
}

Vote Book::quote(Text question, std::span<const Passage> passages) const {
    if (!closed_) throw std::logic_error("seal examples before reading");
    if (question.size() > 4096) return {};
    if (passages.size() > 10) throw std::invalid_argument("input too large");
    Request q(question);
    struct Best {
        int score = std::numeric_limits<int>::min();
        Text text;
        bool tied = false;
        Id id = 0;
        std::size_t start = 0;
        int anchors = 0;
    };
    constexpr auto trials = 1+sizes.size()/2;
    std::array<Best, trials> best;
    std::set<Id> seen;
    std::size_t remaining = 4096;
    for (const auto& p : passages) {
        if (!p.id || !seen.insert(p.id).second || p.offset > p.source_bytes ||
            p.text.size() > p.source_bytes-p.offset || p.text.size() > remaining)
            throw std::invalid_argument("invalid case window");
        remaining -= p.text.size();
        const auto h = p.offset ? conversation::Header{} : conversation::header(p.text);
        if (h.role == Role::other || (h.role != Role::unspecified && q.role != Role::unspecified && h.role != q.role))
            continue;
        sentences(Text(p.text).substr(h.size), p.offset, p.text.size() < p.source_bytes-p.offset, [&](Text text, bool ask) {
            if (ask) return;
            Sentence sentence(text, q);
            if (!sentence.topic) return;
            patterns(q, sentence, [&](auto a, auto b, const Shape& pattern, int anchors) {
                if (!anchors) return;
                int score = 0;
                std::array<int, trials> omit{};
                for (std::size_t k = 0; k < pattern.size(); ++k) {
                    auto gain = tables_[k][pattern[k]].gain;
                    score += gain;
                    omit[1+k/2] += gain;
                }
                for (std::size_t j = 0; j < best.size(); ++j) {
                    auto& current = best[j];
                    int total = score-omit[j];
                    if (total < current.score) continue;
                    auto quote = sentence.literal(a, b);
                    auto start = p.offset + std::size_t(quote.data() - p.text.data());
                    auto tied = total == current.score && (current.tied || quote != current.text);
                    if (total != current.score || std::tie(p.id, start) < std::tie(current.id, current.start))
                        current = {total, quote, tied, p.id, start, anchors};
                    else current.tied = tied;
                }
            });
        });
    }
    Vote result;
    const auto& top = best.front();
    result.terms = int(q.words.size());
    if (top.text.empty()) return result;
    result.id = top.id;
    result.offset = top.start;
    result.length = top.text.size();
    result.text = top.text;
    result.anchors = top.anchors;
    result.tie = top.tied;
    for (std::size_t k = 1; k < best.size(); ++k)
        if (!best[k].tied && best[k].text == top.text) ++result.stable;
    result.accepted = !result.tie && result.stable == int(trials)-1;
    return result;
}
} // namespace teresis::agent::cases
