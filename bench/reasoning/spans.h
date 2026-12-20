#pragma once
#include "reader.h"

namespace teresis::agent::reader {

// A value must be in the same statement as most of the subject. Measure
// the token gap to each distinct term once, ignoring repetitions.
struct Support {
    std::size_t count = 0;
    std::ptrdiff_t proximity = 0;
    auto operator<=>(const Support&) const = default;
};

inline Support support(Words words, const Terms& subject, std::size_t first, std::size_t last) {
    Support score;
    for (const auto& term : subject) {
        std::size_t nearest = words.size();
        for (std::size_t i = 0; i < words.size(); ++i) {
            if (words[i].stem != term) continue;
            if (i < first) nearest = std::min(nearest, first - i);
            if (i > last) nearest = std::min(nearest, i - last);
        }
        if (nearest < words.size()) {
            ++score.count;
            score.proximity -= static_cast<std::ptrdiff_t>(nearest);
        }
    }
    return score;
}

template<class Offer>
void values(const Question& q, Text s, Words words, std::optional<Day> day,
            std::optional<Day> today, Offer offer) {
    if (q.operation == Operation::date) {
        auto d = date_in(s, words, day);
        if (!d || (today && d->day > *today)) return;
        std::string value = calendar::iso(d->day);
        if (d->precision == Precision::year || q.unit == "year") value.resize(4);
        else if (d->precision == Precision::month) value.resize(7);
        const std::chrono::year_month_day when{d->day};
        if (q.unit == "weekday") {
            if (d->precision != Precision::day) return;
            value = weekdays[std::chrono::weekday{d->day}.c_encoding()];
        }
        if (q.unit == "month") {
            if (d->precision == Precision::year) return;
            value = months[unsigned(when.month()) - 1];
        }
        std::size_t first = 0;
        while (first < words.size() && s.data() + words[first].begin != d->phrase.data()) ++first;
        std::size_t last = first;
        while (last < words.size() && words[last].end - words[first].begin < d->phrase.size()) ++last;
        if (last < words.size()) offer(first, last, value, d->relative);
        return;
    }
    if (q.operation == Operation::quantity) {
        if (mentions(words, {"least", "most", "than", "under", "over", "nearly", "roughly", "minus", "plus"}))
            return;
        for (std::size_t i = 0; i < words.size(); ++i) {
            const auto& word = words[i];
            const int n = number(word.word);
            if (n < 0 || (word.begin && !conversation::space(s[word.begin-1])) ||
                (word.end < s.size() && !conversation::space(s[word.end]))) continue;
            offer(i, i, std::to_string(n), false);
        }
        return;
    }
    auto upper = [&](const Word& word) {
        const char ch = s[word.begin];
        return ch >= 'A' && ch <= 'Z' && !one_of(word.word, {
            "i", "we", "you", "he", "she", "it", "they", "my", "our", "his", "her", "a", "an",
            "the", "at", "in", "on", "from", "and", "but", "after", "before", "then", "this", "that"});
    };
    for (std::size_t i = 0; i < words.size(); ++i) {
        if (!upper(words[i])) continue;
        std::size_t j = i;
        while (j+1 < words.size() && upper(words[j+1]) &&
               s.substr(words[j].end, words[j+1].begin - words[j].end) == " ") ++j;
        bool echo = false;
        for (std::size_t p = i; p <= j; ++p)
            echo |= std::binary_search(q.topic.begin(), q.topic.end(), words[p].stem);
        if (!echo) offer(i, j, std::string(s.substr(words[i].begin, words[j].end - words[i].begin)), false);
        i = j;
    }
}

inline void spans(Text query, std::optional<Day> today, Answer& out) {
    auto q = parse_question(query);
    if (!q || q->operation == Operation::between || q->operation == Operation::since)
        return solve(query, today, out);
    std::sort(q->topic.begin(), q->topic.end());
    q->topic.erase(std::unique(q->topic.begin(), q->topic.end()), q->topic.end());
    Support best;
    bool conflict = false;
    for (const auto& hit : out.passages) {
        const auto h = hit.offset ? conversation::Header{} : conversation::header(hit.text);
        if (h.role == Role::other || (h.day && today && *h.day > *today)) continue;
        if (q->actor != Role::unspecified && h.role != Role::unspecified && h.role != q->actor) continue;
        Text body = Text(hit.text).substr(h.size);
        bool skip = hit.offset != 0;
        while (!body.empty()) {
            std::size_t end = 0;
            while (end < body.size() && body[end] != '\n' &&
                   !((body[end] == '.' || body[end] == '?' || body[end] == '!') &&
                     (end+1 == body.size() || conversation::space(body[end+1])))) ++end;
            if (end == body.size() && hit.offset + hit.text.size() != hit.source_bytes) break;
            const auto s = body.substr(0, end);
            const bool question = end < body.size() && body[end] == '?';
            body.remove_prefix(end + (end < body.size()));
            if (skip) { skip = false; continue; }
            if (question || s.empty()) continue;
            const auto words = split(s);
            if (q->actor == Role::user && !mentions(words, {"i", "we", "my", "our", "me", "us", "mine", "ours"}))
                continue;
            if (mentions(words, {"not", "never", "no", "cannot", "might", "maybe", "if", "would", "could", "or",
                                 "probably", "approximately", "should", "will"}) || s.find("n't") != Text::npos) continue;
            values(*q, s, words, h.day, today, [&](auto i, auto j, const std::string& value, bool relative) {
                const auto score = support(words, q->topic, i, j);
                if (2 * score.count <= q->topic.size() || score < best) return;
                if (score == best) {
                    if (out.value != value) conflict = true;
                    return;
                }
                best = score;
                conflict = false;
                out.value = value;
                out.citations = {hit.id};
                out.operands = {std::string(s.substr(words[i].begin, words[j].end - words[i].begin))};
                if (relative) out.operands.push_back(calendar::iso(*h.day));
            });
        }
    }
    if (conflict || !out.value) {
        out.value.reset();
        out.citations.clear();
        out.operands.clear();
        out.reason = conflict ? "conflicting values" : "no supported value";
        return;
    }
    if (q->operation == Operation::date) out.operation = q->unit.empty() ? "date" : q->unit;
    else out.operation = q->operation == Operation::quantity ? "quantity" : "value";
}
} // namespace teresis::agent::reader
