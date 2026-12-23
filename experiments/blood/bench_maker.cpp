// Writes benchmark journals with the real C++ Store. Only pass temporary files.
// stdin is a list of operations, all numbers 64-bit little endian and every
// field a length then its bytes:
//   W model count (key text vector)...   one write command (vector: 32-bit floats, may be empty)
//   K session count key...               one work command at the latest revision
#include "../../native/agent/store.h"
#include <cstring>
#include <iostream>
#include <iterator>
#include <string>
using namespace teresis::agent;

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    const std::string input{std::istreambuf_iterator<char>(std::cin), {}};
    std::size_t at = 0;
    auto number = [&] {
        std::uint64_t n;
        std::memcpy(&n, input.data() + at, 8);
        at += 8;
        return n;
    };
    auto field = [&] {
        const auto size = number();
        at += size;
        return input.substr(at - size, size);
    };
    Store store(argv[1]);
    Revision head = 0;
    std::size_t request = 0;
    while (at < input.size()) {
        const char op = input[at++];
        Command c{op == 'W' ? "write" : "work", "r" + std::to_string(++request), "main", "", "", 0, {}};
        if (op == 'W') c.target = field();
        else c.session = field(), c.expected = head;
        for (auto n = number(); n; --n) {
            Entry e;
            e.key = field();
            if (op == 'W') {
                e.text = field();
                const auto floats = field();
                e.vector.resize(floats.size() / 4);
                if (!floats.empty()) std::memcpy(e.vector.data(), floats.data(), floats.size());
            }
            c.entries.push_back(std::move(e));
        }
        head = store.commit(c).revision;
    }
}
