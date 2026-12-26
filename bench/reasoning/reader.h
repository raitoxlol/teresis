#pragma once
#include "dates.h"

namespace teresis::agent::reader {
struct Answer {
    std::optional<std::string> value;
    std::string operation, reason;
    std::vector<std::string> operands;
    std::vector<Id> citations;
    std::vector<Passage> passages;
};

using Terms = std::vector<std::string>;
using conversation::Role;

enum class Operation { value, quantity, date, since, between };
struct Question {
    Operation operation;
    Role actor;
    Text unit;
    Terms topic, other;
    bool personal_action = false;
};

// Parse the operation first. Only substantive words from the remaining
// subject are allowed to bind an operand. Never infer a whole population
// from the size of the retrieval result.
inline std::optional<Question> parse_question(Text text) {
    const auto words = split(text);
    if (words.empty()) return {};
    auto w = [&](std::size_t i) -> Text { return i < words.size() ? Text(words[i].word) : Text{}; };
    auto topic = [&](std::size_t lo, std::size_t hi) -> Terms {
        if (lo >= hi) return {};
        return query_stems(text.substr(words[lo].begin, words[hi-1].end - words[lo].begin));
    };
    const auto n = words.size();
    Question q{Operation::value, conversation::speaker(text), {}, {}, {}};
    for (const auto& token : words) {
        if (one_of(token.word, {"i", "we"})) q.personal_action = true;
        if (one_of(token.word, {"not", "never", "if", "except", "instead", "excluding"})) return {};
    }
    if (w(0) == "how" && one_of(w(1), {"many", "long"})) {
        const bool duration = w(1) == "long";
        std::size_t i = 2;
        if (duration) q.unit = "day";
        else for (auto unit : {Text("day"), Text("week"), Text("month"), Text("year")}) {
            if (w(i) == unit || (w(i).size() == unit.size()+1 && w(i).starts_with(unit) && w(i).back() == 's')) {
                q.unit = unit;
                ++i;
                break;
            }
        }
        if (!q.unit.empty() && one_of(w(i), {"between", "from"})) {
            q.operation = Operation::between;
            const auto separator = w(i) == "between" ? "and" : "to";
            std::size_t mid = i+1;
            while (mid < n && w(mid) != separator) ++mid;
            q.topic = topic(i+1, mid);
            q.other = topic(mid+1, n);
            if (q.other.empty() || q.topic == q.other) return {};
        } else if (!q.unit.empty() && (w(i) == "ago" || w(n-1) == "ago" || w(i) == "since" ||
                                       (w(i) == "has" && w(i+1) == "it" && w(i+2) == "been" && w(i+3) == "since"))) {
            q.operation = Operation::since;
            if (w(i) == "has") i += 4;
            else if (w(i) == "since" || w(i) == "ago") ++i;
            q.topic = topic(i, n - (w(n-1) == "ago"));
        } else {
            if (duration) return {};
            q.operation = Operation::quantity;
            q.topic = topic(2, n);
        }
    } else if (w(0) == "when" || (one_of(w(0), {"what", "which"}) &&
                                 one_of(w(1), {"date", "weekday", "day", "month", "year"}))) {
        q.operation = Operation::date;
        auto begin = w(0) == "when" ? 1u : 2u;
        if (w(1) == "day" && w(2) == "of" && w(3) == "the" && w(4) == "week") {
            q.unit = "weekday";
            begin = 5;
        } else if (w(0) != "when") {
            if (w(1) == "year") q.unit = "year";
            if (w(1) == "month") q.unit = "month";
            if (w(1) == "weekday") q.unit = "weekday";
        }
        q.topic = topic(begin, n);
    } else if (one_of(w(0), {"what", "which", "where", "who"})) {
        if (w(0) == "where") q.unit = "place";
        q.topic = topic(1, n);
    } else return {};
    if (q.topic.empty()) return {};
    return q;
}

inline bool matches(Words words, const Terms& topic) {
    return std::all_of(topic.begin(), topic.end(), [&](const auto& stem) {
        return std::any_of(words.begin(), words.end(), [&](const Word& w) { return w.stem == stem; });
    });
}

inline bool mentions(Words words, std::initializer_list<Text> terms) {
    return std::any_of(words.begin(), words.end(), [&](const Word& w) { return one_of(w.word, terms); });
}

struct Claim {
    Id id;
    std::optional<Day> reported;
    bool correction;
    std::string value, phrase;
    std::optional<Day> date;
    bool relative = false;
    std::size_t offset = 0;
};

// Require a single explicit quantity next to a subject word. A number
// elsewhere in the statement (price, date, version, etc.) is not a count.
inline bool quantity(Claim& c, Text s, Words words, const Terms& topic) {
    if (mentions(words, {"least", "most", "than", "under", "over", "nearly", "roughly", "plus", "minus"}))
        return false;
    for (std::size_t i = 0; i < words.size(); ++i) {
        const auto& w = words[i];
        const int n = number(w.word);
        if (n < 0) continue;
        if (!c.value.empty() || i+1 == words.size() || (w.begin && !conversation::space(s[w.begin-1])) ||
            !conversation::space(s[w.end]) ||
            std::find(topic.begin(), topic.end(), words[i+1].stem) == topic.end()) return false;
        c.phrase = s.substr(w.begin, w.end-w.begin);
        c.value = std::to_string(n);
    }
    return !c.value.empty();
}

inline bool field(Claim& c, Text s, Words words, const Terms& topic, bool place) {
    for (std::size_t i = 1; i < words.size(); ++i) {
        const auto& w = words[i];
        auto gap = s.substr(words[i-1].end, w.begin-words[i-1].end);
        const bool delim = gap.find_first_of(":=") != Text::npos;
        const bool changed = c.correction && w.word == "to";
        if (!delim && !changed && !one_of(w.word, {"is", "was", "are", "were", "became"}) &&
            !(place && one_of(w.word, {"in", "at", "to"}))) continue;
        if (!matches(words.first(i), topic)) continue;
        auto first = i + !delim;
        if (first < words.size() && words[first].word == "now") ++first;
        if (first == words.size()) return false;
        auto value = words.subspan(first);
        if (mentions(value, {"or", "but", "because", "if", "until", "unless", "instead", "except", "and",
                             "while", "before", "after", "from", "then", "when", "which", "that"})) return false;
        auto start = delim ? words[i-1].end + gap.find_first_of(":=") + 1 : w.end;
        if (first > i + !delim) start = words[first-1].end;
        while (start < s.size() && conversation::space(s[start])) ++start;
        auto end = s.size();
        while (end > start && conversation::space(s[end-1])) --end;
        c.value = s.substr(start, end-start);
        c.phrase = c.value;
        return true;
    }
    return false;
}

// Examine only intact records. A clipped passage might have lost the
// speaker, a negation or a correction after the visible sentence.
inline std::optional<Claim> resolve(const Answer& answer, const Question& q, const Terms& topic,
                                    std::optional<Day> today, std::string& reason) {
    std::vector<Claim> claims;
    for (const auto& hit : answer.passages) {
        if (hit.offset || hit.text.size() != hit.source_bytes) continue;
        auto h = conversation::header(hit.text);
        if (h.role == Role::other || (h.day && today && *h.day > *today)) continue;
        if (h.role != Role::unspecified && q.actor != Role::unspecified && h.role != q.actor) continue;
        Text body = Text(hit.text).substr(h.size);
        while (!body.empty()) {
            std::size_t end = 0;
            while (end < body.size() && body[end] != '\n') {
                if ((body[end] == '.' || body[end] == '?' || body[end] == '!') &&
                    (end+1 == body.size() || conversation::space(body[end+1]))) break;
                ++end;
            }
            const auto s = body.substr(0, end);
            const bool ask = end < body.size() && body[end] == '?';
            body.remove_prefix(end + (end < body.size()));
            if (ask || s.empty()) continue;
            const auto words = split(s);
            if (!matches(words, topic)) continue;
            if (q.actor == Role::user && (q.personal_action ? !mentions(words, {"i", "we"})
                : !mentions(words, {"i", "we", "my", "our", "me", "us", "mine", "ours"}))) continue;
            if (mentions(words, {"not", "never", "no", "cannot", "might", "maybe", "if", "would", "could",
                                 "will", "should", "probably", "around", "approximately", "about", "expect",
                                 "almost", "plan", "planned", "planning", "hope", "tomorrow", "or", "unless",
                                 "intended", "going", "according", "example", "suppose", "hypothetical"}) ||
                s.find("n't") != Text::npos || s.find("n’t") != Text::npos || s.find('"') != Text::npos ||
                s.find(" '") != Text::npos || s.find("“") != Text::npos || s.find("‘") != Text::npos) {
                reason = "qualified or uncertain statement";
                return {};
            }
            const bool update = mentions(words, {"now", "changed", "switched", "updated", "corrected",
                                                 "correction", "actually", "became", "moved"});
            Claim c{hit.id, h.day, update, {}, {}, {}};
            c.offset = s.data() - hit.text.data();
            if (q.operation == Operation::quantity) {
                if (!quantity(c, s, words, topic)) continue;
            } else if (q.operation == Operation::value) {
                if (!field(c, s, words, topic, q.unit == "place")) continue;
            } else {
                const auto mention = date_in(s, words, h.day);
                if (!mention || (today && mention->day > *today)) continue;
                if (mention->precision != Precision::day && (q.operation != Operation::date ||
                    q.unit == "weekday" || (q.unit == "month" && mention->precision == Precision::year))) continue;
                c.date = mention->day;
                c.value = calendar::iso(*c.date);
                if (mention->precision == Precision::month) c.value.resize(7);
                if (mention->precision == Precision::year) c.value.resize(4);
                c.phrase = mention->phrase;
                c.relative = mention->relative;
            }
            claims.push_back(std::move(c));
        }
    }
    if (claims.empty()) {
        reason = "no complete supporting statement";
        return {};
    }
    // A dated explicit correction can supersede an older statement. A tie,
    // an undated conflict or simple recency cannot settle the dispute.
    auto latest = std::max_element(claims.begin(), claims.end(), [](const Claim& a, const Claim& b) {
        return std::pair{a.reported, a.correction} < std::pair{b.reported, b.correction};
    });
    for (const auto& other : claims) {
        if (other.value == latest->value) continue;
        if (!latest->correction || !other.reported || latest->reported <= other.reported) {
            reason = "conflicting evidence";
            return {};
        }
    }
    return *latest;
}

inline void solve(Text query, std::optional<Day> today, Answer& out) {
    auto q = parse_question(query);
    if (!q) { out.reason = "unsupported question"; return; }
    if (q->operation == Operation::since && !today) { out.reason = "reference day required"; return; }
    auto a = resolve(out, *q, q->topic, today, out.reason);
    if (!a) return;
    if (q->operation == Operation::between || q->operation == Operation::since) {
        auto b = q->operation == Operation::between ? resolve(out, *q, q->other, today, out.reason) : std::nullopt;
        if (q->operation == Operation::between && !b) return;
        if (b && a->id == b->id && a->offset == b->offset) { out.reason = "need two events"; return; }
        auto left = *a->date, right = b ? *b->date : *today;
        if (b && right < left) std::swap(left, right);
        auto n = elapsed(left, right, q->unit);
        if (!n) { out.reason = "not a whole interval"; return; }
        out.operation = b ? "between" : "since";
        out.value = std::to_string(*n) + " " + std::string(q->unit) + (*n == 1 ? "" : "s");
        out.operands = {calendar::iso(left), calendar::iso(right)};
        out.citations = {a->id};
        if (b && b->id != a->id) out.citations.push_back(b->id);
        return;
    }
    out.operands = {a->phrase};
    out.citations = {a->id};
    out.value = a->value;
    if (a->date) {
        if (a->relative) out.operands.push_back(calendar::iso(*a->reported));
        const std::chrono::year_month_day day{*a->date};
        if (q->unit == "year") out.value = a->value.substr(0, 4);
        if (q->unit == "month") out.value = months[unsigned(day.month()) - 1];
        if (q->unit == "weekday") out.value = weekdays[std::chrono::weekday{*a->date}.c_encoding()];
        out.operation = q->unit.empty() ? "date" : q->unit;
    } else out.operation = q->operation == Operation::quantity ? "quantity" : "value";
}
} // namespace teresis::agent::reader
