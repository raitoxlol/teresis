// Answers queries with the real C++ Store, reading the same stdin as search.blood
// and printing the same lines. The journal is written to the path given, which
// must be a temporary file: opening a Store can write beside it.
// With --maintain it runs Store::checkpoint ("c") and Store::compact (the
// number of revisions to keep) on that file instead.
#include "../../native/agent/store.h"
#include <bit>
#include <chrono>
#include <cstring>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <stdexcept>
using namespace teresis::agent;

static void maintain(const char* path, char** ops, int count) {
    auto store = std::make_unique<Store>(path);
    for (int i = 0; i < count; ++i) {
        if (std::string(ops[i]) == "c") store->checkpoint();
        else {
            store->compact(std::stoull(ops[i]));
            store.reset();
            store = std::make_unique<Store>(path);
        }
    }
}

int main(int argc, char** argv) {
    if (argc > 3 && std::string(argv[1]) == "--maintain") return maintain(argv[2], argv + 3, argc - 3), 0;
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
    std::ofstream(argv[1], std::ios::binary) << field();
    const auto now = std::chrono::steady_clock::now;
    const auto started = now();
    std::optional<Store> store;
    try {
        store.emplace(argv[1]);
    } catch (const std::exception&) {
        std::cout << "invalid\n";
        return 0;
    }
    const auto built = now() - started;
    std::chrono::steady_clock::duration searching{};
    while (at < input.size()) {
        const auto mode = number();
        const auto branch = field();
        const auto as_of = number();
        const auto k = number();
        const auto text = field();
        const auto floats = field();
        const auto model = field();
        std::vector<float> vector(floats.size() / 4);
        if (!vector.empty()) std::memcpy(vector.data(), floats.data(), vector.size() * 4);
        std::vector<Record> records;
        try {
            const auto asked = now();
            if (mode == 3) {
                const auto found = store->suggest(branch, text, k, as_of);
                searching += now() - asked;
                for (const auto& s : found) {
                    std::cout << s.id << ' ' << s.latest << ' ' << s.support << ' ' << s.depth << ' ' << s.exact << ' '
                              << std::bit_cast<std::uint64_t>(s.weight) << ' ';
                    for (unsigned char byte : s.key) std::cout << "0123456789abcdef"[byte >> 4] << "0123456789abcdef"[byte & 15];
                    std::cout << ' ';
                }
                std::cout << "\n";
                continue;
            }
            records = mode == 2 ? store->recall(branch, text, vector, k, as_of, model)
                                : store->search(branch, text, vector, k, as_of, mode == 1, model);
            searching += now() - asked;
        } catch (const std::out_of_range&) {
            std::cout << "refused unknown branch\n";
            continue;
        } catch (const std::invalid_argument& why) {
            std::cout << "refused " << why.what() << "\n";
            continue;
        }
        for (const auto& r : records) std::cout << r.id << ' ' << std::bit_cast<std::uint64_t>(r.score) << ' ';
        std::cout << "\n";
    }
    std::cerr << "build " << std::chrono::nanoseconds(built).count()
              << " query " << std::chrono::nanoseconds(searching).count() << "\n";
}
