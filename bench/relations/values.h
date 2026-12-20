#pragma once
#include "statements.h"

namespace teresis::agent::relations {
// The two endpoints of a proposed substitution are token boundaries.
// Keep the original bytes, even for a value computed from a calendar date.
enum class Binding { loose, typed, linked, explicit_slot, constrained };
struct Value {
    std::size_t begin, end;
    Binding binding;
    Text quote;
    std::string answer;
    Text operation = "quote";
    bool anchored = false;
    bool typed = false;
};

inline bool unit(Text s) {
    if (s.ends_with('s')) s.remove_suffix(1);
    return one_of(s, {"second", "minute", "hour", "day", "week", "month", "year", "decade", "century", "millisecond"});
}

// A calendar day without a year is still quotable. Keep its precision.
// It cannot license a weekday, an elapsed interval or an inferred year.
inline std::optional<Value> partial(const Statement& s, const Question& q) {
    if (q.since || q.calendar_unit == "weekday") return {};
    std::optional<Value> only;
    for (std::size_t i = 0; i < s.words.size(); ++i) {
        const int month = reader::month_number(s.w(i));
        if (!month) continue;
        std::size_t lo = i, hi = i+1;
        if (reader::ordinal(s.w(i+1)) > 0) ++hi;
        else if (i && reader::ordinal(s.w(i-1)) > 0) --lo;
        else if (q.calendar_unit != "month" || !preposition(s.w(i-1))) continue;
        if (only || q.calendar_unit == "year") return {};
        const int date = lo < i ? reader::ordinal(s.w(lo)) : reader::ordinal(s.w(i+1));
        if (hi-lo > 1 && !calendar::make_day(2000, month, date)) return {};
        if (q.calendar_unit == "month") { lo = i; hi = i+1; }
        auto literal = s.span(lo, hi);
        auto value = q.calendar_unit == "month" ? std::string(reader::months[month-1]) : std::string(literal);
        only = Value{lo, hi, Binding::linked, literal, value, q.calendar_unit == "month" ? "month" : "quote"};
    }
    return only;
}

inline std::optional<Value> date_value(const Statement& s, const Question& q, std::optional<Day> today) {
    auto d = reader::date_in(s.text, s.words, s.header.day);
    if (!d) return partial(s, q);
    if (today && *today < d->day) return {};
    const auto ymd = std::chrono::year_month_day{d->day};
    auto answer = calendar::iso(d->day);
    Text operation = "date";
    if (q.since) {
        if (!today || d->precision != reader::Precision::day) return {};
        auto n = reader::elapsed(d->day, *today, q.calendar_unit);
        if (!n) return {};
        answer = std::to_string(*n);
        operation = "elapsed";
    } else if (q.calendar_unit == "weekday") {
        if (d->precision != reader::Precision::day) return {};
        answer = reader::weekdays[std::chrono::weekday{d->day}.c_encoding()];
        operation = "weekday";
    } else if (q.calendar_unit == "month") {
        if (d->precision == reader::Precision::year) return {};
        answer = reader::months[unsigned(ymd.month())-1];
        operation = "month";
    } else if (q.calendar_unit == "year" || d->precision == reader::Precision::year) {
        answer.resize(4);
        operation = "year";
    } else if (d->precision == reader::Precision::month) answer.resize(7);
    std::size_t lo = 0, hi = 0;
    const auto start = std::size_t(d->phrase.data() - s.text.data());
    while (lo < s.words.size() && s.words[lo].begin < start) ++lo;
    hi = lo;
    while (hi < s.words.size() && s.words[hi].begin < start + d->phrase.size()) ++hi;
    if (hi == lo || s.span(lo, hi) != d->phrase) return {};
    return Value{lo, hi, Binding::linked, d->phrase, answer, operation, d->relative};
}

inline bool number_boundary(Text gap) {
    return gap.empty() || conversation::space(gap.back()) || gap.back() == '(' || gap.back() == ':';
}

inline bool place(Text w) {
    return one_of(w, {"in", "at", "from", "to", "into", "near", "outside", "inside", "around", "through"});
}

inline bool punctuated(Text gap) {
    return gap.find_first_of(",:;!?()") != Text::npos;
}

inline bool proper(const Statement& s, std::size_t i) {
    return i < s.words.size() && capital(s.span(i, i+1)) && !function(s.w(i)) &&
           !one_of(s.w(i), {"yes", "no", "hi", "hey", "thanks", "thank", "hello", "well", "since",
                            "once", "first", "finally", "yesterday", "tomorrow", "today", "correction"});
}

inline bool quoted(Text a, Text b) {
    for (auto [left, right] : {std::pair<Text, Text>{"\"", "\""}, {"“", "”"}, {"'", "'"}, {"`", "`"}}) {
        if (a.ends_with(left) && b.starts_with(right)) return true;
    }
    return false;
}

inline bool copula(const Statement& s, std::size_t i) {
    if (s.gap(i).find_first_of(":=") != Text::npos) return true;
    while (i && one_of(s.w(i-1), {"now", "currently", "a", "an", "the", "my", "our", "his", "her"})) --i;
    return i && (linking(s.w(i-1)) || one_of(s.w(i-1), {"called", "named", "nicknamed", "means", "as"}) ||
                 (s.w(i-1) == "to" && s.correction));
}

inline Mask range_mask(const Statement& s, std::size_t begin, std::size_t end) {
    Mask found = 0;
    for (; begin < end; ++begin) found |= s.matches[begin];
    return found;
}

template<class Emit>
void amounts(const Statement& s, const Question& q, Emit emit) {
    const auto n = s.words.size();
    if (q.total && !s.total) return;
    for (std::size_t i = 0; i < n; ++i) {
        auto j = i+1;
        if (reader::number(s.w(i)) < 0 || s.matches[i]) continue;
        auto gap = s.gap(i);
        auto start = s.words[i].begin;
        bool money = false;
        for (Text currency : {Text("$"), Text("€"), Text("£"), Text("¥")}) {
            if (q.slot != Slot::amount || !gap.ends_with(currency)) continue;
            start -= currency.size();
            gap.remove_suffix(currency.size());
            money = true;
        }
        if (!number_boundary(gap) || one_of(s.w(i-1), {"minus", "negative", "plus", "between", "over", "under", "around"})) continue;
        while (q.slot == Slot::amount && j < n && reader::number(s.w(j)) >= 0 &&
               one_of(s.gap(j), {".", ","})) ++j;
        if (j < n && one_of(s.gap(j), {".", ",", "/", "-", "–", "—", ":"}) &&
            reader::number(s.w(j)) >= 0) continue;
        if (j < n && s.w(j) == "to" && reader::number(s.w(j+1)) >= 0) continue;
        if (i && one_of(s.w(i-1), {"to", "and"}) && reader::number(s.w(i-2)) >= 0) continue;
        if (j < n && reader::number(s.w(j)) >= 0) continue;
        if (one_of(s.w(j), {"hundred", "thousand", "million", "billion", "trillion"})) {
            if (one_of(s.w(j+1), {"and"}) || reader::number(s.w(j+1)) >= 0) continue;
            ++j;
        }
        auto binding = Binding::typed;
        if (q.slot == Slot::duration) {
            if (!unit(s.w(j))) continue;
            ++j;
            binding = Binding::linked;
        }
        if (q.slot == Slot::count) {
            if (j == n || !conversation::space(s.text[s.words[j-1].end])) continue;
            // The number must quantify the requested noun before another
            // number, conjunction or phrase boundary. A nearby date won't do.
            auto last = j;
            while (last < n && !punctuated(s.gap(last)) && !function(s.w(last)) &&
                   reader::number(s.w(last)) < 0) ++last;
            if (!q.head || (range_mask(s, j, last) & q.head) != q.head) continue;
            binding = i+1 == j && (s.matches[j] & q.head) ? Binding::explicit_slot : Binding::linked;
        }
        std::size_t end = s.words[j-1].end;
        if (q.slot == Slot::amount) {
            if (s.gap(j).starts_with('%')) { ++end; binding = Binding::linked; }
            if (money) binding = Binding::linked;
        }
        const auto literal = s.text.substr(start, end-start);
        emit(Value{i, j, binding, literal, std::string(literal)});
        i = j-1;
    }
}

inline bool article(Text t) {
    return one_of(t, {"a", "an", "the", "his", "her", "my", "our", "their", "its", "your"});
}

inline bool joins_name(Text gap) {
    return one_of(gap, {"-", "–", "/", "_", ".", "+"});
}

inline bool verb(const Word& token, const Grammar& grammar) {
    if (grammar.has(token.word, 'v') && !grammar.has(token.word, 'n')) return true;
    return token.word.ends_with("ed") || token.word.ends_with("ing");
}

inline std::size_t noun_end(const Statement& s, std::size_t begin, const Grammar& grammar) {
    const bool named = proper(s, begin);
    auto j = begin+1;
    while (j < s.words.size() && !s.matches[j]) {
        if (joins_name(s.gap(j))) { ++j; continue; }
        if (punctuated(s.gap(j))) break;
        if (named && s.w(j) == "of" && proper(s, j+1) && !s.matches[j+1]) { j += 2; continue; }
        if (function(s.w(j)) || (named && !proper(s, j)) || reader::number(s.w(j)) >= 0) break;
        if (!named && (verb(s.words[j], grammar) || grammar.has(s.words[j].word, 'r'))) break;
        ++j;
    }
    return j;
}

inline bool after_action(const Statement& s, std::size_t i, const Question& q) {
    while (i && (article(s.w(i-1)) || one_of(s.w(i-1), {"to", "me", "us"}))) --i;
    return i && (s.matches[i-1] & q.predicate);
}

// Entailment is intentionally narrow. Require the complete assertion
// in order, with at most one explicit negation, no modal or extra actor.
inline std::optional<Value> polarity(const Statement& s, const Question& q) {
    if (s.uncertain && !s.denies) return {};
    Mask matched = 0;
    bool negated = false;
    std::size_t prep = 0;
    if (q.personal_verb && (!s.active || !one_of(s.w(0), {"i", "we"}))) return {};
    for (std::size_t i = 0; i < s.words.size(); ++i) {
        if (preposition(s.w(i))) {
            if (prep == q.links.size() || s.w(i) != q.links[prep++]) return {};
        }
        if (s.matches[i]) {
            if (s.matches[i] <= matched) return {};
            matched |= s.matches[i];
        } else if (one_of(s.w(i), {"not", "never"})) {
            if (negated) return {};
            negated = true;
        } else if (!linking(s.w(i)) && !article(s.w(i)) && !preposition(s.w(i)) &&
                   !one_of(s.w(i), {"do", "does", "did", "have", "had", "has"}) &&
                   !(q.actor == Role::user && personal(s.w(i)))) return {};
    }
    if (prep != q.links.size() || s.denies != negated || std::popcount(matched) != int(q.terms.size())) return {};
    return Value{0, s.words.size(), Binding::constrained, s.text, negated ? "no" : "yes", "polarity"};
}

inline bool measure_unit(Text label, Text name) {
    if (name.ends_with('s') && name.size() > 2) name.remove_suffix(1);
    if (label == "old") return one_of(name, {"year", "month", "week", "day"});
    if (label == "heavy") return one_of(name, {"kg", "g", "kilogram", "gram", "lb", "ton", "pound", "oz"});
    return one_of(name, {"m", "km", "cm", "mm", "ft", "mi", "meter", "metre", "kilometer", "kilometre",
                         "centimeter", "centimetre", "millimeter", "millimetre", "foot", "feet", "inch",
                         "inche", "yard", "mile"});
}

template<class Emit>
void measures(const Statement& s, const Question& q, Emit emit) {
    for (std::size_t i = 0; i < s.words.size(); ++i) {
        if ((reader::number(s.w(i)) < 0 && !one_of(s.w(i), {"once", "twice"})) ||
            !number_boundary(s.gap(i)) || s.matches[i]) continue;
        auto j = i+1;
        if (s.gap(j) == "." && reader::number(s.w(j)) >= 0) ++j;
        bool suffix = false;
        if (q.expected == "time") {
            if (s.gap(j) == ":" && s.w(j).size() == 2 && calendar::digits(s.w(j)) >= 0 &&
                calendar::digits(s.w(j)) < 60) ++j;
            else if (!one_of(s.w(j), {"am", "pm"})) continue;
            if (one_of(s.w(j), {"am", "pm"})) ++j;
        } else if (q.expected == "percent" || q.expected == "percentage") {
            suffix = s.gap(j).starts_with('%');
            if (s.w(j) == "percent") ++j;
            else if (!suffix) continue;
        } else if (q.expected == "often" || q.expected == "frequently") {
            if (s.w(j) == "times") ++j;
            if (!one_of(s.w(j), {"a", "per", "every"}) || !unit(s.w(j+1))) continue;
            j += 2;
        } else {
            if (!measure_unit(q.expected, s.w(j))) continue;
            ++j;
        }
        auto quote = s.text.substr(s.words[i].begin, s.words[j-1].end - s.words[i].begin + suffix);
        emit(Value{i, j, Binding::linked, quote, std::string(quote)});
    }
}

template<class Emit>
void values(const Statement& s, const Question& q, std::optional<Day> today, const Grammar& grammar,
            Context link, Emit emit) {
    if (q.slot == Slot::measure) return measures(s, q, emit);
    if (q.slot == Slot::polarity) {
        if (auto value = polarity(s, q)) emit(*value);
        return;
    }
    if (q.speech && !s.speaker.empty()) {
        emit(Value{0, 0, Binding::constrained, s.speaker, std::string(s.speaker)});
        return;
    }
    if (q.slot == Slot::date) {
        if (auto d = date_value(s, q, today)) emit(*d);
        return;
    }
    if (q.slot == Slot::count || q.slot == Slot::amount || q.slot == Slot::duration)
        return amounts(s, q, emit);
    auto offer = [&](std::size_t begin, std::size_t end, Binding binding, bool typed = false) {
        const auto literal = s.span(begin, end);
        emit(Value{begin, end, binding, literal, std::string(literal), "quote", false, typed});
    };
    const auto n = s.words.size();
    if (link.statement && link.statement->ask && q.slot == Slot::thing && !s.topic && !s.previous) {
        // A bare reply can occupy the missing argument of the actual preceding question.
        if (noun_end(s, 0, grammar) == n) offer(0, n, Binding::constrained);
    }
    for (std::size_t i = 0; i < n; ++i) {
        if (q.slot == Slot::reason) {
            if (s.w(i) == "because" && i+1 < n) offer(i+1, n, Binding::linked);
            continue;
        }
        if (q.subject && s.w(i) == "i" && !s.speaker.empty()) {
            auto j = i+1;
            while (j < n && auxiliary(s.w(j))) ++j;
            if (j < n && (q.predicate & s.matches[j]))
                emit(Value{i, i+1, Binding::constrained, s.speaker, std::string(s.speaker)});
        }
        if (s.matches[i] || function(s.w(i))) continue;
        const auto prev = s.w(i-1);
        if (q.slot == Slot::thing && s.gap(i).find_first_of("\"'`“") != Text::npos) {
            for (auto j = i+1; j <= n; ++j) {
                if (quoted(s.gap(i), s.gap(j))) {
                    offer(i, j, Binding::constrained);
                    break;
                }
            }
        }
        if (reader::number(s.w(i)) >= 0) {
            if (q.slot == Slot::thing && copula(s, i) && range_mask(s, 0, i)) {
                auto j = i+1;
                while (j < n && (joins_name(s.gap(j)) || s.gap(j) == ":" ||
                        (s.gap(j) == "," && s.w(j).size() == 3)) && reader::number(s.w(j)) >= 0) ++j;
                auto start = s.words[i].begin, end = s.words[j-1].end;
                for (Text prefix : {Text("$"), Text("£"), Text("€"), Text("−"), Text("-"), Text("+")})
                    if (s.gap(i).ends_with(prefix)) start -= prefix.size();
                if (s.gap(j).starts_with('%')) ++end;
                auto quoted_value = s.text.substr(start, end-start);
                emit(Value{i, j, Binding::explicit_slot, quoted_value, std::string(quoted_value)});
                i = j-1;
            }
            continue;
        }
        const bool named = proper(s, i);
        const bool object = after_action(s, i, q);
        const bool field = copula(s, i);
        const bool local = q.slot == Slot::place && place(prev);
        const bool specific = !q.expected.empty() && grammar.is_a(s.words[i].word, q.expected);
        const bool modifier = q.slot == Slot::thing && q.head && i+1 < n && s.matches[i+1] &&
                              !punctuated(s.gap(i+1)) && article(prev);
        if (!(named || field || object || local || specific || modifier)) continue;
        if (q.slot == Slot::person && !named && !field) continue;
        auto j = noun_end(s, i, grammar);
        const bool apposition = named && s.gap(i).find(',') != Text::npos && i && s.matches[i-1] &&
                                (j == n || punctuated(s.gap(j)));
        const bool before = j < n && s.matches[j] && !punctuated(s.gap(j));
        const bool subject = q.subject && before && (s.matches[j] & q.predicate);
        const bool mentioned = one_of(prev, {"called", "named", "nicknamed"}) || apposition;
        if (q.slot == Slot::person && q.subject && !subject && !named) continue;
        // A linking verb has to connect the requested subject to the
        // complement, not just occur somewhere before a proper name.
        const bool declared = field && (range_mask(s, 0, i) || s.author || s.previous);
        const bool noun = named || (!verb(s.words[i], grammar) && !grammar.has(s.words[i].word, 'r'));
        Binding b = named ? Binding::typed : Binding::loose;
        if ((noun && (declared || object || modifier)) || local || subject) b = Binding::linked;
        if (named && (local || declared || object || subject || before)) b = Binding::explicit_slot;
        if (mentioned || specific || (named && linking(s.w(j)) && range_mask(s, j, n))) b = Binding::constrained;
        if (q.passive && prev == "by" && named) b = Binding::constrained;
        if (named && prev == "the" && s.span(i-1, i) == "The" && i > 1 &&
            !punctuated(s.gap(i-1)) && !linking(s.w(i-2))) {
            offer(i-1, j, b, specific);
            i = j-1;
            continue;
        }
        if (q.slot == Slot::place && !(named || local)) continue;
        offer(i, j, b, specific);
        if (named) i = j-1;
    }
}
} // namespace teresis::agent::relations
