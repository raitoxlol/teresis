// Compare the dispatch-selected kernels with their portable counterparts.
#include "kernels.h"

#include <array>
#include <chrono>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>

int main() {
    using namespace teresis::kernels;
    using Clock = std::chrono::steady_clock;
    std::string bytes(32 * 1024 * 1024 + 1, '\0');
    std::uint32_t seed = 42;
    for (auto& value : bytes) {
        seed = seed * 1664525u + 1013904223u;
        value = static_cast<char>(seed >> 24);
    }
    const auto input = std::string_view(bytes).substr(1); // Deliberately unaligned.
    const auto expected = crc32c_table(input);
    const auto run = [&](std::string_view label, Crc32c fn) {
        if (fn(input) != expected) throw std::runtime_error("CRC32C mismatch");
        constexpr int passes = 17;
        const auto start = Clock::now();
        std::uint32_t result = 0;
        for (int i = 0; i < passes; ++i) result ^= fn(input);
        const auto seconds = std::chrono::duration<double>(Clock::now() - start).count();
        if (result != expected) throw std::runtime_error("CRC32C mismatch");
        std::cout << label << " crc=" << result << ' ' << std::fixed << std::setprecision(2)
                  << passes * (input.size() / (1024.0 * 1024)) / seconds << " MiB/s\n";
    };
    run("table", crc32c_table);
    run("selected", select_crc32c());

    using Vector = std::array<std::int8_t, 384>;
    std::vector<Vector> vectors(1025);
    for (auto& vector : vectors) {
        for (auto& value : vector) {
            seed = seed * 1664525u + 1013904223u;
            value = static_cast<int>(seed >> 24) - 128;
        }
    }
    const auto dot_trial = [&](std::string_view label, Dot dot) {
        constexpr std::int64_t passes = 2048;
        std::int64_t sum = 0;
        const auto start = Clock::now();
        for (int i = 0; i < passes; ++i) {
            for (std::size_t j = 1; j < vectors.size(); ++j)
                sum += dot(vectors.front().data(), vectors[j].data(), vectors[j].size());
        }
        const auto seconds = std::chrono::duration<double>(Clock::now() - start).count();
        const auto dots = passes * (vectors.size() - 1);
        std::cout << label << " dot_sum=" << sum << ' ' << seconds * 1e9 / dots << " ns/dot\n";
        return sum;
    };
    const auto reference = dot_trial("scalar", dot_scalar);
    if (dot_trial("selected", select_dot()) != reference) throw std::runtime_error("dot mismatch");
}
