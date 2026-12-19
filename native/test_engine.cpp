#include "engine.h"
#include "kernels.h"

#include <array>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <filesystem>
#include <limits>
#include <stdexcept>
#include <string_view>

#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

using namespace teresis;

static void check(bool condition) {
    if (!condition) throw std::runtime_error("native test assertion failed");
}

static void check_kernels() {
    using namespace teresis::kernels;
    const auto crc = select_crc32c();
    check(crc({}) == 0 && crc32c_table({}) == 0);
    check(crc("123456789") == 0xe3069283u && crc32c_table("123456789") == 0xe3069283u);
    std::array<std::int8_t, 16400> a{}, b{};
    std::uint32_t seed = 42;
    const auto byte = [&] {
        seed = seed * 1664525u + 1013904223u;
        return static_cast<std::int8_t>(static_cast<int>(seed >> 24) - 128);
    };
    for (auto& x : a) x = byte();
    for (auto& x : b) x = byte();
    const auto dot = select_dot();
    const auto widening_dot = select_dot(false);  // Also exercise baseline NEON on dotprod CPUs.
    for (std::size_t offset = 0; offset < 16; ++offset) {
        const auto* lhs = a.data() + offset;
        const auto* rhs = b.data() + 15 - offset;
        const auto test_length = [&](std::size_t n) {
            const auto reference = dot_scalar(lhs, rhs, n);
            check(dot(lhs, rhs, n) == reference);
            check(widening_dot(lhs, rhs, n) == reference);
            const std::string_view bytes(reinterpret_cast<const char*>(lhs), n);
            check(crc(bytes) == crc32c_table(bytes));
        };
        for (std::size_t n = 0; n <= 129; ++n) test_length(n);
        for (const auto n : {383, 384, 385, 4095, 4096, 16384}) test_length(n);
    }
    a.fill(-128);
    b.fill(-128);
    check(dot(a.data(), b.data(), 16384) == 268435456);
    check(widening_dot(a.data(), b.data(), 16384) == 268435456);
    b.fill(127);
    check(dot(a.data(), b.data(), 33) == -536448);
    check(widening_dot(a.data(), b.data(), 33) == -536448);

    const auto positives = select_positive_hits();
    const auto nan = std::numeric_limits<float>::quiet_NaN();
    const std::array scores{100.0f, 1.0f, -1.0f, 0.0f, -0.0f, nan, 8.0f, 9.0f,
                            0.0f, 7.0f, 5.0f, 0.1f, -2.0f, 0.0f, 0.0f, 0.0f, 0.0f, 5.0f};
    for (std::size_t n = 0; n <= scores.size(); ++n) {
        std::vector<Hit> actual{{99, 99}};
        std::vector<Hit> expected{{99, 99}};
        positives(std::span(scores).first(n), actual);
        positive_hits_scalar(std::span(scores).first(n), expected);
        check(actual.size() == expected.size());
        for (std::size_t i = 0; i < actual.size(); ++i)
            check(actual[i].id == expected[i].id && actual[i].score == expected[i].score);
    }
}

static void pause_writer(int) { kill(getpid(), SIGSTOP); }

static void crash_test(const std::filesystem::path& path, bool during_checkpoint) {
    Engine writer(path.string());
    writer.add("kept", {}, "latest");
    writer.checkpoint();
    writer.add("also kept", {}, "latest");
    const auto prefix = std::filesystem::file_size(path);
    Engine reader(path.string(), true);
    const auto child = fork();
    check(child >= 0);
    if (child == 0) {
        try {
            Engine worker(path.string());
            // With a native signal handler, SIGSTOP happens inside pwrite,
            // before unwinding the C++ stack or releasing the writer lease.
            rlimit limit{};
            if (getrlimit(RLIMIT_FSIZE, &limit)) _exit(2);
            limit.rlim_cur = prefix + (during_checkpoint ? 0 : 48);
            if (setrlimit(RLIMIT_FSIZE, &limit) || signal(SIGXFSZ, pause_writer) == SIG_ERR) _exit(2);
            if (during_checkpoint) worker.checkpoint();
            else worker.add(std::string(1024, 'x'), {}, "latest");
        } catch (...) { _exit(3); }
        _exit(4);
    }
    int status = 0;
    const auto reap = [&] {
        kill(child, SIGKILL);
        return waitpid(child, &status, 0);
    };
    try {
        check(waitpid(child, &status, WUNTRACED) == child && WIFSTOPPED(status));
        check(reader.size() == 2 && reader.lookup("latest") == 2 && reader.get(2).content == "also kept");
        if (during_checkpoint) {
            check(std::filesystem::file_size(path) == prefix);
            check(std::filesystem::exists(path.string() + ".pending"));
        } else {
            check(std::filesystem::file_size(path) > prefix);
        }
        bool busy = false;
        try { writer.add("cannot enter", {}); }
        catch (const std::runtime_error& e) { busy = std::string_view(e.what()).find("writer busy") != std::string_view::npos; }
        check(busy);
    } catch (...) {
        if (WIFSTOPPED(status)) reap();
        throw;
    }
    check(reap() == child && WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL);
    Engine recovered(path.string());
    check(std::filesystem::file_size(path) == prefix);
    check(recovered.add("after recovery", {}) == 3);
    check(!std::filesystem::exists(path.string() + ".pending"));
    recovered.checkpoint();
    check(reader.get(3).content == "after recovery");
}

int main(int argc, char** argv) {
    check_kernels();
    // CI's native targets advertise these features; do not silently test only the fallback.
    if (argc == 2 && std::string_view(argv[1]) == "--require-accelerated") {
        using namespace teresis::kernels;
        check(select_dot() != dot_scalar);
        check(select_crc32c() != crc32c_table);
        check(select_positive_hits() != positive_hits_scalar);
    }
    auto directory = (std::filesystem::temp_directory_path() / "teresis-native-XXXXXX").string();
    if (!mkdtemp(directory.data())) return 1;
    const auto path = std::filesystem::path(directory) / "test.teresis";
    try {
        {
            Engine store(path.string());
            const auto fact = store.add("old", {{1, 0}}, "fact");
            const auto derive = store.add("derivation", {{1, 0}}, {}, 0, {{fact, Relation::derives}});
            const auto deep = store.add("second hop", {{0, 1}}, {}, 0, {{derive, Relation::derives}});
            const auto support = store.add("independent", {{1, 1}}, {}, 0, {{fact, Relation::supports}});
            const auto next = store.add("new", {{1, 0}, {0, 1}}, "fact");
            check(store.get(fact).superseded_by == next);
            check(store.get(deep).stale_hops == 2);
            check(store.get(support).stale_hops == 0);
            const auto hits = store.search({{1, 0}, {0, 1}}, 2);
            check(hits.size() == 2 && hits[0].id == next && hits[1].id == support);
            check(std::abs(hits[0].score - 2) < 0.001);
            check(store.walk(deep, 2, true).size() == 2);
        }
        {
            Engine store(path.string());
            check(store.size() == 5 && store.get(3).stale_hops == 2);
            check(store.walk(1, 1).size() == 3);
            check(store.search({{1, 0}}, 10, true).size() == 4);
            const auto plan = store.resume({3});
            check(plan.steps.size() == 3 && plan.steps[0].id == 5);
            check(plan.steps[1].state == StepState::ready && plan.steps[2].state == StepState::waiting);
            const auto tool = [](std::vector<Node> inputs) { return inputs.at(0).content + "!"; };
            const auto goal = store.compute("task", {5}, tool);
            check(store.compute("task", {5}, tool) == goal);
            store.add("changed", {}, "fact");
            const auto repaired = store.refresh({goal}, {{"task", tool}}, 1);
            check(repaired.steps.back().state == StepState::current);
            check(store.get(repaired.goals.front().second).content == "changed!");
        }
        crash_test(std::filesystem::path(directory) / "append.teresis", false);
        crash_test(std::filesystem::path(directory) / "checkpoint.teresis", true);
        std::filesystem::remove_all(directory);
    } catch (...) {
        std::filesystem::remove_all(directory);
        throw;
    }
}
