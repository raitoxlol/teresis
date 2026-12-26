// The C++ side of verify_model.py. model_check.blood says what the lines mean.
#include "../../native/agent/model.h"
#include <bit>
#include <cstdint>
#include <iostream>
#include <sstream>

using namespace teresis::agent;

static std::string unhex(const std::string& s) {
    std::string out;
    if (s == "-") return out;
    for (std::size_t i = 0; i < s.size(); i += 2) out += static_cast<char>(std::stoi(s.substr(i, 2), nullptr, 16));
    return out;
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    try {
        const Model m(argv[1]);
        std::cout << m.name() << ' ' << m.dimension() << ' ' << (m.reads() ? "true" : "false") << '\n';
        for (std::string line; std::getline(std::cin, line);) {
            std::istringstream in(line);
            std::string kind, word;
            std::vector<std::string> parts;
            in >> kind;
            while (in >> word) parts.push_back(unhex(word));
            if (kind == "t") for (int id : m.tokens(parts[0])) std::cout << ' ' << id;
            else if (kind == "u") std::cout << ' ' << m.understands(parts[0]);
            else {
                const auto found = kind == "e" ? m.encode({parts[0]}).at(0) : m.score(parts[0], {parts.begin() + 1, parts.end()});
                for (float x : found) std::cout << ' ' << std::bit_cast<std::uint32_t>(x);
            }
            std::cout << '\n';
        }
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
