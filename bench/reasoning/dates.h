#pragma once
#include "../../native/agent/conversation.h"
#include <array>

namespace teresis::agent::reader {
using Text = std::string_view;
using calendar::Day;

struct Word {
    std::string word, stem;
    std::size_t begin, end;
};
using Words = std::span<const Word>;

inline std::vector<Word> split(Text text) {
    std::vector<Word> out;
    scan_terms(text, [&](auto stem, auto begin, auto end) {
        std::string word(text.substr(begin, end-begin));
        for (auto& ch : word)
            if (ch >= 'A' && ch <= 'Z') ch = char(ch - 'A' + 'a');
        out.push_back({std::move(word), std::move(stem), begin, end});
    });
    return out;
}

inline bool one_of(Text s, std::initializer_list<Text> values) {
    return std::find(values.begin(), values.end(), s) != values.end();
}

inline int number(Text word) {
    constexpr std::array<Text, 21> names{"zero", "one", "two", "three", "four", "five", "six", "seven",
        "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
        "seventeen", "eighteen", "nineteen", "twenty"};
    auto it = std::find(names.begin(), names.end(), word);
    return it != names.end() ? int(it - names.begin()) : calendar::digits(word);
}

constexpr std::array<Text, 7> weekdays{"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
constexpr std::array<Text, 12> months{"january", "february", "march", "april", "may", "june", "july",
                                      "august", "september", "october", "november", "december"};

inline int month_number(Text name) {
    for (std::size_t m = 0; m < months.size(); ++m)
        if (name == months[m] || name == months[m].substr(0, 3)) return int(m+1);
    return 0;
}

inline int ordinal(Text word) {
    if (word.size() > 2 && one_of(word.substr(word.size()-2), {"st", "nd", "rd", "th"}))
        word.remove_suffix(2);
    return calendar::digits(word);
}

enum class Precision { year, month, day };
struct DateMention {
    Text phrase;
    Day day;
    bool relative;
    Precision precision;
};

// Store the beginning of a period along with its precision. A month or
// year alone must never produce an exact weekday or elapsed-day count.
inline std::optional<DateMention> date_in(Text s, Words words, std::optional<Day> anchor) {
    std::optional<DateMention> found;
    auto w = [&](std::size_t i) -> Text { return i < words.size() ? Text(words[i].word) : Text{}; };
    auto shifted = [&](int n) -> std::optional<Day> {
        if (!anchor || n < 0 || n > (*anchor - *calendar::make_day(1, 1, 1)).count()) return {};
        return *anchor - std::chrono::days{n};
    };
    for (std::size_t i = 0; i < words.size(); ++i) {
        auto begin = words[i].begin;
        std::size_t last = i;
        std::optional<Day> day;
        bool relative = false;
        auto precision = Precision::day;
        if (w(i).size() == 4 && (s.substr(words[i].end, 1) == "-" || s.substr(words[i].end, 1) == "/") &&
            calendar::digits(w(i)) >= 0) {
            if (i+2 >= words.size() || words[i+2].end != begin+10) return {};
            day = calendar::parse(s.substr(begin, 10), s[begin+4]);
            last = i+2;
        } else if (month_number(w(i)) && w(i+1).size() == 4 && calendar::digits(w(i+1)) > 0) {
            day = calendar::make_day(calendar::digits(w(i+1)), month_number(w(i)), 1);
            last = i+1;
            precision = Precision::month;
        } else if (month_number(w(i)) && ordinal(w(i+1)) > 0 && w(i+2).size() == 4) {
            day = calendar::make_day(calendar::digits(w(i+2)), month_number(w(i)), ordinal(w(i+1)));
            last = i+2;
        } else if (ordinal(w(i)) > 0 && month_number(w(i+1)) && w(i+2).size() == 4) {
            day = calendar::make_day(calendar::digits(w(i+2)), month_number(w(i+1)), ordinal(w(i)));
            last = i+2;
        } else if (i && w(i).size() == 4 && calendar::digits(w(i)) > 0 &&
                   one_of(w(i-1), {"in", "since", "during", "until", "year"})) {
            day = calendar::make_day(calendar::digits(w(i)), 1, 1);
            precision = Precision::year;
        } else if (w(i) == "today" || w(i) == "yesterday") {
            day = shifted(w(i) == "today" ? 0 : 1);
            relative = true;
        } else if (w(i) == "day" && w(i+1) == "before" && w(i+2) == "yesterday") {
            day = shifted(2);
            last = i+2;
            relative = true;
        } else if (one_of(w(i+1), {"day", "days", "week", "weeks"}) && w(i+2) == "ago") {
            const int n = one_of(w(i), {"a", "an"}) ? 1 : number(w(i));
            if (n < 0 || n > std::numeric_limits<int>::max()/7 || (begin && one_of(s.substr(begin-1, 1), {".", "-", ","}))) return {};
            day = shifted(n * (w(i+1).starts_with("week") ? 7 : 1));
            last = i+2;
            relative = true;
        } else if (one_of(w(i+1), {"month", "months", "year", "years"}) &&
                   (w(i) == "last" || w(i+2) == "ago")) {
            if (!anchor) return {};
            const auto n = one_of(w(i), {"last", "a"}) ? 1 : number(w(i));
            if (n < 0 || n > 9999*12 || (begin && one_of(s.substr(begin-1, 1), {".", "-", ","}))) return {};
            const std::chrono::year_month_day base{*anchor};
            const int initial = int(base.year()) * 12 + int(unsigned(base.month())) - 1;
            const bool years = w(i+1).starts_with("year");
            const int at = initial - n * (years ? 12 : 1);
            day = calendar::make_day(at/12, years ? 1 : at%12+1, 1);
            precision = years ? Precision::year : Precision::month;
            last = i + (w(i) == "last" ? 1 : 2);
            relative = true;
        } else if (w(i) == "last" && anchor) {
            constexpr std::array<Text, 7> names{"sunday", "monday", "tuesday", "wednesday",
                                                  "thursday", "friday", "saturday"};
            auto it = std::find(names.begin(), names.end(), w(i+1));
            if (it == names.end()) continue;
            const int diff = int(std::chrono::weekday{*anchor}.c_encoding()) - int(it - names.begin());
            day = shifted(diff > 0 ? diff : diff+7);
            last = i+1;
            relative = true;
        } else continue;
        if (found || !day) return {};
        found = DateMention{s.substr(begin, words[last].end - begin), *day, relative, precision};
        i = last;
    }
    return found;
}

inline std::optional<int> elapsed(Day start, Day end, Text unit) {
    if (end < start) return {};
    const int days = static_cast<int>((end-start).count());
    if (unit == "day") return days;
    if (unit == "week" && days % 7 == 0) return days / 7;
    const std::chrono::year_month_day a{start}, b{end};
    if (a.day() != b.day()) return {};
    const int n = (b.year()/b.month() - a.year()/a.month()).count();
    if (unit == "month") return n;
    if (unit == "year" && n % 12 == 0) return n/12;
    return {};
}
} // namespace teresis::agent::reader
