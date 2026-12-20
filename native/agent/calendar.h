#pragma once
#include <charconv>
#include <chrono>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

namespace teresis::agent::calendar {
// Civil dates only. Neither the process timezone nor daylight saving time
// changes the number of days between two dates.
using Day = std::chrono::sys_days;

inline int digits(std::string_view s) {
    int n = 0;
    if (s.empty() || s.front() < '0' || s.front() > '9') return -1;
    const auto end = s.data() + s.size();
    const auto r = std::from_chars(s.data(), end, n);
    return r.ec == std::errc{} && r.ptr == end ? n : -1;
}

inline std::optional<Day> make_day(int year, int month, int day) {
    if (year < 1 || year > 9999 || month < 1 || month > 12 || day < 1 || day > 31) return {};
    auto date = std::chrono::year{year} / month / day;
    if (!date.ok()) return {};
    return Day{date};
}

inline std::optional<Day> parse(std::string_view s, char separator = '-') {
    if (s.size() != 10 || s[4] != separator || s[7] != separator) return {};
    return make_day(digits(s.substr(0, 4)), digits(s.substr(5, 2)), digits(s.substr(8, 2)));
}

inline Day require_day(std::string_view s) {
    const auto day = parse(s);
    if (!day) throw std::invalid_argument("expected a valid YYYY-MM-DD date");
    return *day;
}

inline std::string iso(Day day) {
    const std::chrono::year_month_day date{day};
    const int year = int(date.year());
    if (year < 1 || year > 9999) throw std::invalid_argument("date out of range");
    auto padded = [](unsigned n, unsigned base) { return std::to_string(base + n).substr(1); };
    return padded(year, 10000) + "-" + padded(unsigned(date.month()), 100) + "-" + padded(unsigned(date.day()), 100);
}
} // namespace teresis::agent::calendar
