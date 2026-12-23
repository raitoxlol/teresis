// The C++ side of verify_json.py, reading the same stdin as json_check.blood.
#include "../../native/agent/json.h"
#include <cstring>
#include <iostream>
#include <iterator>
using namespace teresis::agent;

int main() {
    const std::string input{std::istreambuf_iterator<char>(std::cin), {}};
    for (std::size_t at = 0; at < input.size();) {
        std::uint64_t n;
        std::memcpy(&n, input.data() + at, 8);
        at += 8;
        try {
            const auto v = JsonReader::read(std::string_view(input).substr(at, n));
            std::cout << dump(v, true) << '\t' << dump(v, false) << '\n';
        } catch (const std::invalid_argument&) {
            std::cout << "parse error\n";
        }
        at += n;
    }
}
