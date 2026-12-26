#pragma once
#include "../relations/statements.h"

namespace teresis::agent::cases::layout {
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

inline Kind category(Text literal, Text word) {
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

inline Gap separator(Text gap) {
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

} // namespace teresis::agent::cases::layout
