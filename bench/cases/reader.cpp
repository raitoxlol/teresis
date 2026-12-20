#include "reader.h"
#include "layout.h"
#include <cmath>
#include <limits>
#include <tuple>
#include <set>

namespace teresis::agent::cases {
namespace {
using namespace layout;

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
