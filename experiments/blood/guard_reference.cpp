// The C++ side of verify_guard.py, reading the same stdin as guard_check.blood.
#include "../../native/agent/guard.h"
#include "../../native/agent/json.h"
#include <chrono>
#include <cstring>
#include <deque>
#include <iostream>
#include <iterator>
using namespace teresis::agent;

int main() {
    const std::string input{std::istreambuf_iterator<char>(std::cin), {}};
    const Guard guard;
    std::deque<Pattern> patterns;
    for (const auto& rule : shared::secret_rules) patterns.emplace_back(rule);
    for (const auto& rule : shared::threat_rules) patterns.emplace_back(rule);
    // As Server::checked in main.cpp.
    const auto refusal = [&](std::string_view value) -> std::string {
        std::u32string text;
        if (!decode(value, text)) return "text must be valid Unicode";
        if (text.size() > 4000 || std::all_of(text.begin(), text.end(), is_space)) return "expected 1 to 4000 characters";
        if (guard.secret(text)) return "remove secrets before using memory";
        if (const auto hit = guard.threat(text); !hit.empty()) {
            std::string why(shared::threat_reply);
            return why.replace(why.find('%'), 1, hit);
        }
        return "";
    };
    for (std::size_t at = 0; at < input.size();) {
        std::uint64_t n;
        std::memcpy(&n, input.data() + at, 8);
        at += 8;
        const auto value = std::string_view(input).substr(at, n);
        at += n;
        const auto started = std::chrono::steady_clock::now();
        const auto why = refusal(value);
        std::cerr << std::chrono::nanoseconds(std::chrono::steady_clock::now() - started).count() << '\n';
        std::cout << why;
        std::u32string text;
        if (decode(value, text))
            for (const auto& pattern : patterns) {
                std::cout << '|';
                if (const auto found = pattern.search(text))
                    for (const auto& span : found->groups)
                        for (const auto bound : {span.first, span.last})
                            if (bound == Pattern::none) std::cout << "- ";
                            else std::cout << bound << ' ';
            }
        std::cout << '\n';
    }
}
