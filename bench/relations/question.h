#pragma once
#include "../reasoning/dates.h"
#include "grammar.h"
#include <bit>
#include <cstdint>

namespace teresis::agent::relations {
using reader::Day;
using reader::Text;
using reader::Word;
using reader::Words;
using reader::one_of;
using conversation::Role;
using Mask = std::uint64_t;

inline Text at(Words words, std::size_t i) {
    return i < words.size() ? Text(words[i].word) : Text{};
}

inline bool personal(Text s) {
    return one_of(s, {"we", "i", "my", "our", "me", "us", "mine", "ours"});
}

inline bool linking(Text s) {
    return one_of(s, {"am", "is", "are", "was", "were", "be", "been", "being", "became", "become"});
}

inline bool auxiliary(Text s) {
    return linking(s) || one_of(s, {"do", "did", "does", "has", "had", "have", "can", "could", "would",
                                   "will", "may", "must", "might", "should", "shall"});
}

inline bool preposition(Text s) {
    return one_of(s, {"in", "at", "into", "on", "by", "for", "during", "through", "since", "from", "with",
                      "to", "as", "about", "near", "around", "over", "under", "after", "before", "of", "until",
                      "between", "out", "up", "off", "next", "ago", "later", "without", "per", "down"});
}

inline bool function(Text s) {
    return personal(s) || auxiliary(s) || preposition(s) ||
           one_of(s, {"how", "what", "where", "when", "which", "who", "whom", "whose", "why", "many", "much",
                      "a", "an", "the", "there", "it", "its", "itself", "this", "that", "those", "these",
                      "he", "she", "you", "your", "yours", "their", "they", "them", "his", "her", "him",
                      "and", "but", "if", "so", "or", "then", "also", "just", "very", "now", "actually",
                      "currently", "please", "s", "re", "ve", "ll", "m", "d", "not", "more", "than"});
}

// The index already normalizes regular inflections. Resolve irregular forms
// to the same stem as the base verb, on both sides of an alignment.
inline std::vector<Word> tokens(Text s) {
    static const auto irregular = [] {
        std::unordered_map<std::string, std::string> map;
        for (Text group : {"go went gone", "buy bought", "sell sold", "see saw seen", "get got gotten",
                           "find found", "bring brought", "spend spent", "take took taken", "teach taught",
                           "say said", "meet met", "tell told", "eat ate eaten", "think thought", "lead led",
                           "drive drove driven", "keep kept", "leave left", "make made", "run ran",
                           "win won", "choose chose chosen", "write wrote written", "build built", "give gave given",
                           "send sent", "ride rode ridden", "pay paid", "fly flew flown", "wear wore worn",
                           "speak spoke spoken", "learn learnt", "begin began begun", "catch caught", "lose lost",
                           "know knew known", "grow grew grown", "child children", "person people", "foot feet"}) {
            auto forms = reader::split(group);
            for (auto& word : forms) map.emplace(word.word, forms.front().stem);
        }
        return map;
    }();
    auto words = reader::split(s);
    for (auto& word : words) {
        auto it = irregular.find(word.word);
        if (it != irregular.end()) word.stem = it->second;
    }
    return words;
}

enum class Slot { person, place, thing, count, amount, duration, date, reason, measure, polarity, unsupported };
inline constexpr Text types[]{"person", "place", "thing", "count", "amount", "duration", "date", "reason", "measure", "polarity", "unsupported"};

struct Question {
    Slot slot = Slot::unsupported;
    Role actor = Role::unspecified;
    std::string expected;
    std::vector<std::string> links;
    bool total = false, inverted = false, passive = false;
    bool speech = false, asking = false;
    bool subject = false, personal_verb = false, named = false, since = false;
    Text calendar_unit;
    std::vector<std::string> terms;
    Mask head = 0, predicate = 0, agent = 0, required = 0;

    Mask mask(Text stem) const {
        const auto i = std::find(terms.begin(), terms.end(), stem);
        return i == terms.end() ? 0 : Mask{1} << (i - terms.begin());
    }
};

inline bool capitalized(char c) { return c >= 'A' && c <= 'Z'; }

inline Question parse(Text text, const Grammar& grammar) {
    auto words = tokens(text);
    const auto n = words.size();
    auto w = [&](std::size_t i) { return at(words, i); };
    std::size_t wh = 0;
    while (wh < n && !one_of(w(wh), {"what", "which", "who", "whom", "when", "where", "how", "why"})) ++wh;
    if (n < 2 || n > 128) return {};
    bool polar = wh == n;
    if (polar && !one_of(w(0), {"is", "are", "was", "were", "did", "does", "do", "have", "has", "had"})) return {};
    if (polar) wh = 0;
    Question q;
    const auto ask = w(wh);
    std::size_t start = wh+1;
    const auto type = w(start);
    if (polar) {
        q.slot = Slot::polarity;
        start = 0;
    } else if (ask == "how") {
        if (type == "many") q.slot = Slot::count;
        else if (type == "much") q.slot = Slot::amount;
        else if (type == "long") q.slot = Slot::duration;
        else if (one_of(type, {"old", "often", "frequently", "tall", "wide", "far", "deep", "high", "heavy"})) {
            q.slot = Slot::measure;
            q.expected = type;
        }
        else return {};
        ++start;
        for (auto unit : {Text("day"), Text("week"), Text("month"), Text("year")}) {
            auto name = w(start);
            if (name.ends_with('s')) name.remove_suffix(1);
            if (name == unit) q.calendar_unit = unit;
        }
        if (type == "long") q.calendar_unit = "day";
        if (!q.calendar_unit.empty() && (w(start+1) == "ago" || w(n-1) == "ago" ||
            std::any_of(words.begin()+start, words.end(), [](const Word& v) { return v.word == "since"; }))) {
            q.slot = Slot::date;
            q.since = true;
            if (type != "long") ++start;
        }
    } else if (ask == "who" || ask == "whom") {
        q.slot = Slot::person;
        q.subject = !auxiliary(type) || one_of(type, {"has", "had", "have"}) || w(start+1).ends_with("ing");
        q.asking = one_of(type, {"ask", "asked", "asks", "asking"});
        q.speech = q.asking || one_of(type, {"say", "says", "said", "mention", "mentions", "mentioned",
                                            "report", "reports", "reported", "wrote", "writes"});
    } else if (ask == "where") q.slot = Slot::place;
    else if (ask == "why") q.slot = Slot::reason;
    else if (ask == "when" || one_of(type, {"date", "year", "month", "weekday", "day"})) {
        q.slot = Slot::date;
        if (ask != "when") {
            if (type == "year") q.calendar_unit = "year";
            if (type == "month") q.calendar_unit = "month";
            if (type == "weekday") q.calendar_unit = "weekday";
            if (type == "day" && w(start+1) == "of" && w(start+2) == "the" && w(start+3) == "week") {
                q.calendar_unit = "weekday";
                start += 3;
            }
            ++start;
        }
    } else if (one_of(type, {"percent", "percentage", "time"})) {
        q.slot = Slot::measure;
        q.expected = type;
        ++start;
    } else {
        q.slot = one_of(type, {"city", "town", "place", "location", "country", "state"}) ? Slot::place : Slot::thing;
    }
    std::size_t aux = start;
    while (aux < n && !auxiliary(w(aux))) ++aux;
    q.inverted = one_of(w(aux), {"do", "does", "did"});
    q.passive = linking(w(aux)) && (w(aux+1).ends_with("ed") || w(aux+1).ends_with("en"));
    if (aux > start && aux < n && q.slot != Slot::date && q.expected.empty()) {
        auto head = start;
        while (head+1 < aux && !preposition(w(head+1))) ++head;
        q.expected = w(head);
    }
    if (q.slot == Slot::person && q.subject && q.speech) ++start;
    // A fronted qualifier ("In 2022, ...") or a trailing question
    // word constrains the same event. Ignore conversational lead-ins.
    const bool prefix = wh && (wh+2 >= n || preposition(w(0)) || wh > n/2) &&
                        !one_of(w(0), {"can", "could", "would", "please", "tell", "do"});
    q.actor = conversation::speaker(text.substr(words[prefix ? 0 : wh].begin));
    for (std::size_t i = prefix ? 0 : start; i < n; ++i) {
        if (i >= wh && i < start) continue;
        const auto item = w(i);
        if (polar && preposition(item)) q.links.emplace_back(item);
        if (one_of(item, {"total", "altogether", "combined", "overall"})) { q.total = true; continue; }
        if (one_of(item, {"not", "never", "except", "excluding", "either", "or", "if", "instead", "versus",
                          "fewest", "least", "minus", "difference", "fewer", "more", "less"})) return {};
        if (one_of(item, {"i", "we"}) && i > aux) q.personal_verb = true;
        if (one_of(item, {"current", "currently", "now", "latest"})) continue;
        if (one_of(item, {"name", "title", "called", "named", "names", "titles"})) {
            q.named = true;
            if (!q.inverted || i != aux+2) continue;
        }
        if (function(item) || (i < aux && one_of(item, {"kind", "type", "sort", "number"}))) continue;
        const auto& stem = words[i].stem;
        if (!q.mask(stem)) {
            if (q.terms.size() == 64) return {};
            q.terms.push_back(stem);
        }
        const Mask bit = q.mask(stem);
        if (capitalized(text[words[i].begin]) || reader::number(item) >= 0) q.required |= bit;
        if (one_of(item, {"yesterday", "today", "tomorrow", "last", "early", "late", "first", "next",
                          "year", "month", "day", "week", "summer", "spring", "autumn", "winter"})) q.required |= bit;
        if (i >= start && i < aux && aux < n && !q.subject) q.head |= bit;
        if (q.subject && !q.speech && !q.predicate) q.predicate |= bit;
        if (q.slot == Slot::count && aux == n && i == start) q.head |= bit;
        if (aux < n && !linking(w(aux))) {
            if (i == aux+1 && i+1 < n && !q.subject) q.agent |= bit;
            if (!q.subject && !q.predicate && i >= aux+2 && !grammar.has(words[i].word, 'r'))
                q.predicate |= bit;
        }
    }
    if (q.slot == Slot::count) q.required |= q.head;
    if (q.terms.empty() || (polar && q.terms.size() < 2)) return {};
    return q;
}
} // namespace teresis::agent::relations
