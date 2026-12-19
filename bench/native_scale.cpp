// See native_scale.md for build and run instructions.
#include "engine.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string_view>

#include <sys/resource.h>

namespace {
using Clock = std::chrono::steady_clock;
using teresis::Engine;
using teresis::Vectors;
constexpr unsigned dimension = 384;
constexpr unsigned queries = 21;
constexpr unsigned top_k = 10;

Vectors vectors(std::uint32_t seed, unsigned n) {
    Vectors result(n, std::vector<float>(dimension));
    for (auto& vector : result) {
        for (auto& value : vector) {
            seed = seed * 1664525u + 1013904223u;
            value = static_cast<int>(seed >> 24) - 128;
        }
    }
    return result;
}

std::string term(std::size_t id) { return "asset" + std::to_string(id); }

struct Trial {
    std::filesystem::path root;
    explicit Trial(const std::filesystem::path& scratch) {
        auto name = (scratch / "teresis-scale-XXXXXX").string();
        if (!mkdtemp(name.data())) throw std::runtime_error("cannot create benchmark directory");
        root = name;
    }
    ~Trial() { std::error_code ignored; std::filesystem::remove_all(root, ignored); }
};

double ms(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

void report(std::string_view prefix, std::vector<double> values) {
    std::sort(values.begin(), values.end());
    const auto percentile = [&](double p) { return values[static_cast<std::size_t>(std::ceil(p * values.size())) - 1]; };
    std::cout << ' ' << prefix << "_p50_ms=" << percentile(0.50)
              << ' ' << prefix << "_p95_ms=" << percentile(0.95);
}
}

int main(int argc, char** argv) {
    if (argc < 2 || argc > 3) {
        std::cerr << "usage: native_scale RECORD_COUNT [SCRATCH_DIRECTORY]\n";
        return 2;
    }
    const auto n = std::stoul(argv[1]);
    if (n < top_k || n > 1'000'000) throw std::invalid_argument("expected 10 to 1,000,000 records");
    const Trial trial(argc == 3 ? std::filesystem::path(argv[2]) : std::filesystem::temp_directory_path());
    const auto path = (trial.root / "store.teresis").string();
    {
        Engine store(path);
        for (std::size_t i = 1; i <= n; ++i)
            store.add(term(i) + " inventory note", vectors(i, 2));
    }
    auto start = Clock::now();
    double replay_ms, checkpoint_ms;
    {
        Engine store(path);
        replay_ms = ms(start);
        if (store.size() != n) throw std::runtime_error("unexpected replayed count");
        start = Clock::now();
        store.checkpoint();
        checkpoint_ms = ms(start);
    }
    start = Clock::now();
    Engine store(path);
    const auto open_ms = ms(start);
    if (store.size() != n) throw std::runtime_error("unexpected checkpointed count");
    std::vector<double> dense, hybrid, lexical;
    for (unsigned q = 0; q <= queries; ++q) {  // First query warms the store; don't time it.
        const auto id = 1 + (n - 1) * q / queries;
        const auto query = vectors(id, 2);
        const auto text = term(id);
        const auto recall = [&](auto search, auto& samples) {
            start = Clock::now();
            const auto hits = search();
            const auto elapsed = ms(start);
            if (hits.empty() || hits.front().id != id) throw std::runtime_error("fixture recall failed");
            if (q) samples.push_back(elapsed);
        };
        recall([&] { return store.search(query, top_k); }, dense);
        recall([&] { return store.hybrid(text, query, top_k); }, hybrid);
        recall([&] { return store.hybrid(text, {}, top_k); }, lexical);
    }
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage failed");
#if defined(__APPLE__)
    const double rss_mib = usage.ru_maxrss / (1024.0 * 1024);
#else
    const double rss_mib = usage.ru_maxrss / 1024.0;
#endif
    std::cout << std::fixed << std::setprecision(2) << "records=" << n << " replay_open_ms=" << replay_ms
              << " checkpoint_ms=" << checkpoint_ms << " checkpoint_open_ms=" << open_ms;
    report("dense", dense);
    report("hybrid", hybrid);
    report("lexical", lexical);
    std::cout << " peak_rss_mib=" << rss_mib << '\n';
}
