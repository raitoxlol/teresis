#include "engine.h"
#include "kernels.h"

#include <array>
#include <atomic>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <limits>
#include <random>
#include <stdexcept>
#include <string_view>
#include <thread>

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
    const auto dot4 = select_dot4();
    const auto widening_dot4 = select_dot4(false);
    for (std::size_t offset = 0; offset < 16; ++offset) {
        const auto* lhs = a.data() + offset;
        const auto* rhs = b.data() + 15 - offset;
        const auto test_length = [&](std::size_t n) {
            const auto reference = dot_scalar(lhs, rhs, n);
            check(dot(lhs, rhs, n) == reference);
            check(widening_dot(lhs, rhs, n) == reference);
            int got[4]{}, got_wide[4]{}, want[4]{};
            const auto* r1 = b.data() + offset;
            const auto* r2 = a.data() + 15 - offset;
            const auto* r3 = b.data() + ((offset * 3) & 15);
            dot4_scalar(lhs, rhs, r1, r2, r3, n, want);
            dot4(lhs, rhs, r1, r2, r3, n, got);
            widening_dot4(lhs, rhs, r1, r2, r3, n, got_wide);
            for (int lane = 0; lane < 4; ++lane)
                check(got[lane] == want[lane] && got_wide[lane] == want[lane]);
            const std::string_view bytes(reinterpret_cast<const char*>(lhs), n);
            check(crc(bytes) == crc32c_table(bytes));
        };
        for (std::size_t n = 0; n <= 129; ++n) test_length(n);
        for (const auto n : {383, 384, 385, 3071, 3072, 3073, 4095, 4096, 6144, 16384}) test_length(n);
    }
    std::string large(70000, '\0');
    for (auto& ch : large) ch = static_cast<char>(byte());
    check(crc(large) == crc32c_table(large));
    const auto dot_q127 = select_dot_q127();
    const auto dot4_q127 = select_dot4_q127();
    const auto dot_batch = select_dot_batch_q127();
    const auto widening_batch = select_dot_batch_q127(false);
    std::array<std::int8_t, 16400> aq{};
    for (std::size_t i = 0; i < aq.size(); ++i) aq[i] = a[i] == -128 ? static_cast<std::int8_t>(-127) : a[i];
    for (std::size_t offset = 0; offset < 16; ++offset) {
        const auto* lhs = aq.data() + offset;
        const auto* rhs = b.data() + 15 - offset;
        const auto* r1 = b.data() + offset;
        const auto* r2 = a.data() + 15 - offset;
        const auto* r3 = b.data() + ((offset * 3) & 15);
        for (const auto n : {std::size_t{0}, std::size_t{1}, std::size_t{15}, std::size_t{16},
                             std::size_t{31}, std::size_t{32}, std::size_t{33}, std::size_t{63},
                             std::size_t{64}, std::size_t{65}, std::size_t{383}, std::size_t{384},
                             std::size_t{385}, std::size_t{16384}}) {
            check(dot_q127(lhs, rhs, n) == dot_scalar(lhs, rhs, n));
            int got[4]{}, want[4]{};
            dot4_scalar(lhs, rhs, r1, r2, r3, n, want);
            dot4_q127(lhs, rhs, r1, r2, r3, n, got);
            for (int lane = 0; lane < 4; ++lane) check(got[lane] == want[lane]);
            const std::int8_t* ptrs[8] = {rhs, r1, r2, r3, rhs, r1, r2, r3};
            const float norms[8] = {0.01f, 0.02f, 0.03f, 0.04f, 0.05f, 0.001f, 0.002f, 0.003f};
            float got_b[8]{}, got_bw[8]{}, want_b[8]{};
            dot_batch_scalar(lhs, ptrs, norms, 8, n, 0.015f, want_b);
            dot_batch(lhs, ptrs, norms, 8, n, 0.015f, got_b);
            widening_batch(lhs, ptrs, norms, 8, n, 0.015f, got_bw);
            for (int lane = 0; lane < 8; ++lane)
                check(got_b[lane] == want_b[lane] && got_bw[lane] == want_b[lane]);
        }
    }
    aq.fill(-127);
    b.fill(-128);
    check(dot_q127(aq.data(), b.data(), 16384) == 16384 * (-127) * (-128));
    aq.fill(127);
    check(dot_q127(aq.data(), b.data(), 16384) == 16384 * 127 * (-128));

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
    // Exercise 32-wide AVX2 / 16-wide NEON unrolled positive_hits paths across all lengths & edge values.
    std::array<float, 100> wide_scores{};
    for (std::size_t i = 0; i < wide_scores.size(); ++i) {
        if (i % 13 == 0) wide_scores[i] = nan;
        else if (i % 7 == 0) wide_scores[i] = static_cast<float>(i) * 0.25f;
        else if (i % 5 == 0) wide_scores[i] = -1.0f;
        else wide_scores[i] = 0.0f;
    }
    for (std::size_t n = 0; n <= wide_scores.size(); ++n) {
        std::vector<Hit> actual, expected;
        positives(std::span(wide_scores).first(n), actual);
        positive_hits_scalar(std::span(wide_scores).first(n), expected);
        check(actual.size() == expected.size());
        for (std::size_t i = 0; i < actual.size(); ++i)
            check(actual[i].id == expected[i].id && actual[i].score == expected[i].score);
    }
}

static void pause_writer(int) { kill(getpid(), SIGSTOP); }

// Inject a same-size byte fault while the writer has a live mapping. A
// checkpoint must never give this damage a fresh, valid checksum.
static void checkpoint_damage_test(const std::filesystem::path& dir) {
    for (const auto& part : {"first", "base", "delta", "index"}) {
        const std::string_view area(part);
        const auto path = dir / (std::string(part) + ".teresis");
        const auto image = [&] {
            std::ifstream in(path, std::ios::binary);
            in.exceptions(std::ios::badbit | std::ios::failbit);
            return std::string(std::istreambuf_iterator<char>(in), {});
        };
        const auto poke = [&](std::size_t offset, char value) {
            std::fstream out(path, std::ios::in | std::ios::out | std::ios::binary);
            out.exceptions(std::ios::badbit | std::ios::failbit);
            out.seekp(offset);
            out.put(value);
            out.close();
        };
        Engine writer(path.string());
        writer.add("base", {});
        const auto first_end = std::filesystem::file_size(path);
        if (area != "first") writer.checkpoint();
        writer.add("delta", {});
        const auto original = image();
        // The final eight bytes of each frame are its commit marker.
        const auto offset = area == "index" ? first_end + 32 :
                            area == "delta" ? original.size() - 9 : first_end - 9;
        auto damaged = original;
        damaged.at(offset) ^= 1;
        poke(offset, damaged[offset]);
        bool refused = false;
        try { writer.checkpoint(); } catch (const std::runtime_error&) { refused = true; }
        check(refused && image() == damaged && !std::filesystem::exists(path.string() + ".pending"));
        refused = false;
        try { writer.add("must reopen", {}); } catch (const std::runtime_error&) { refused = true; }
        check(refused && image() == damaged);
        // With a damaged index the original log alone still serves every
        // committed record. For payload damage restore only the injected byte.
        if (area != "index") poke(offset, original[offset]);
        Engine reopened(path.string());
        check(reopened.size() == 2 && reopened.get(1).content == "base" && reopened.get(2).content == "delta");
        reopened.checkpoint();
        check(reopened.add("continued", {}) == 3);
    }
}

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

static void check_hits_equal(const std::vector<Hit>& a, const std::vector<Hit>& b) {
    check(a.size() == b.size());
    for (std::size_t i = 0; i < a.size(); ++i) {
        check(a[i].id == b[i].id);
        check(std::abs(a[i].score - b[i].score) < 1e-4f);
    }
}

static void randomized_equivalence_test(const std::filesystem::path& dir) {
    const auto owned_path = (dir / "eq_owned.teresis").string();
    const auto mapped_path = (dir / "eq_mapped.teresis").string();
    Engine owned(owned_path);
    Engine mapped(mapped_path);
    std::mt19937_64 rng(2026);
    const std::array<const char*, 24> vocab = {
        "memory", "kernel", "simd", "checkpoint", "snapshot", "delta", "mmap", "reader",
        "writer", "revision", "stale", "derivation", "session", "agent", "context", "query",
        "posting", "bm25", "maxsim", "vector", "cache", "alpha", "beta", "raretoken"
    };
    const auto make_text = [&](std::size_t words) {
        std::string out;
        for (std::size_t i = 0; i < words; ++i) {
            if (i) out += ' ';
            out += vocab[(rng() % 5 == 0) ? (rng() % vocab.size()) : (rng() % 12)];
        }
        return out;
    };
    const auto make_vecs = [&](std::size_t count, std::size_t dim) {
        std::normal_distribution<float> dist(0.0f, 1.0f);
        Vectors out(count, std::vector<float>(dim));
        for (auto& v : out) {
            float norm = 0.0f;
            for (auto& x : v) { x = dist(rng); norm += x * x; }
            norm = std::sqrt(std::max(norm, 1e-6f));
            for (auto& x : v) x /= norm;
        }
        return out;
    };
    constexpr std::size_t dim = 48;
    std::vector<Id> ids;
    for (int i = 0; i < 320; ++i) {
        std::size_t words = (i == 40 || i == 190) ? 560 : (10 + (rng() % 30));
        auto text = make_text(words);
        if (i == 60 || i == 210) text += " alpha alpha alpha alpha alpha";
        const std::string key = (i % 16 == 0) ? ("fact." + std::to_string((i / 16) % 12)) : "";
        const std::string sess = (i % 4 == 0) ? ("sess." + std::to_string(i % 4)) : "";
        std::vector<Evidence> ev;
        if (i > 5 && i % 10 == 0) ev.push_back({ids[rng() % ids.size()], Relation::derives});
        const std::size_t nv = (i % 13 == 0) ? 2 : ((i % 19 == 0) ? 0 : 1);
        const auto vecs = nv ? make_vecs(nv, dim) : Vectors{};
        const auto a = owned.add(text, vecs, key, 0, ev, sess);
        const auto b = mapped.add(text, vecs, key, 0, ev, sess);
        check(a == b);
        ids.push_back(a);
        if (i == 220) mapped.checkpoint();
    }
    Engine observer(mapped_path, true);
    const auto verify = [&] {
        std::mt19937_64 qrng(777);
        for (int q = 0; q < 20; ++q) {
            std::string qtext = std::string(vocab[qrng() % vocab.size()]) + " " + vocab[qrng() % vocab.size()];
            const auto qv1 = make_vecs(1, dim);
            const auto qv2 = make_vecs(2, dim);
            for (bool stale : {false, true}) {
                check_hits_equal(owned.hybrid(qtext, {}, 10, stale), mapped.hybrid(qtext, {}, 10, stale));
                check_hits_equal(owned.hybrid(qtext, {}, 10, stale), observer.hybrid(qtext, {}, 10, stale));
                check_hits_equal(owned.search(qv1, 10, stale), mapped.search(qv1, 10, stale));
                check_hits_equal(owned.search(qv2, 10, stale), mapped.search(qv2, 10, stale));
                check_hits_equal(owned.hybrid(qtext, qv1, 10, stale), mapped.hybrid(qtext, qv1, 10, stale));
                check_hits_equal(owned.hybrid(qtext, qv2, 10, stale), observer.hybrid(qtext, qv2, 10, stale));
            }
        }
        for (int k = 0; k < 12; ++k) {
            const auto key = "fact." + std::to_string(k);
            check(owned.lookup(key) == mapped.lookup(key));
            check(owned.lookup(key) == observer.lookup(key));
        }
    };
    verify();
    mapped.checkpoint();
    verify();
}

static void concurrent_shared_handle_test(const std::filesystem::path& path) {
    Engine store(path.string());
    constexpr std::size_t dim = 32;
    std::mt19937_64 rng(99);
    const auto make_v = [&](std::mt19937_64& g) {
        std::normal_distribution<float> d(0.0f, 1.0f);
        std::vector<float> v(dim);
        for (auto& x : v) x = d(g);
        return Vectors{std::move(v)};
    };
    for (int i = 0; i < 128; ++i) {
        store.add("seed memory " + std::to_string(i) + " alpha beta", make_v(rng),
                  (i % 8 == 0) ? ("k." + std::to_string(i % 8)) : "", 0, {}, "s." + std::to_string(i % 4));
    }
    store.checkpoint();
    std::atomic<bool> stop{false};
    std::thread writer([&] {
        std::mt19937_64 g(123);
        for (int i = 0; i < 64; ++i) {
            store.add("delta memory " + std::to_string(i) + " alpha", make_v(g),
                      "k." + std::to_string(i % 8), 0, {}, "s." + std::to_string(i % 4));
            if (i == 31) store.checkpoint();
        }
        stop.store(true, std::memory_order_release);
    });
    std::vector<std::thread> readers;
    for (int t = 0; t < 4; ++t) {
        readers.emplace_back([&, t] {
            std::mt19937_64 g(500 + t);
            while (!stop.load(std::memory_order_acquire)) {
                const auto n = store.size();
                check(n >= 128);
                check(!store.get(1 + (g() % n)).content.empty());
                (void)store.lookup("k." + std::to_string(g() % 8));
                (void)store.hybrid("alpha delta memory", make_v(g), 5, false);
            }
        });
    }
    writer.join();
    for (auto& th : readers) th.join();
    check(store.size() == 192);
}

static void briefing_test(const std::filesystem::path& path) {
    Engine store(path.string());
    const auto region = store.add("Region is Oslo", {{1, 0}}, "region");
    const auto plan = store.derive("Use the Oslo bundle", {region}, "plan");
    Briefing agent(store);
    const std::array<float, 2> query{1, 0};
    auto update = agent.ask("Oslo bundle", {query.data(), 1, 2}, 5, true);
    check(update.fresh.size() == 2 && update.corrections.empty() && update.horizon == 2);
    check(agent.ask("Oslo bundle", {}, 5, false).known.size() == 2);
    check(agent.look("owner").fresh.empty());
    Briefing resumed(store, agent.state());

    const auto moved = store.add("Region is Bergen", {{0, 1}}, "region");
    store.checkpoint();
    update = agent.add("Ship it", {}, {}, 0, {}, {});
    check(!update.written && store.size() == moved && update.corrections.size() == 2);
    check(update.corrections[0].change == Change::replaced && update.corrections[0].now.id == moved);
    check(update.corrections[1].change == Change::undercut && update.corrections[1].told.id == plan &&
          update.corrections[1].cause.id == region && update.corrections[1].now.content == "Region is Bergen");
    check(resumed.sync().corrections.size() == 2 && agent.sync().corrections.empty());

    update = agent.derive("Use the Bergen bundle", {moved}, {}, plan, {}, {});
    check(update.written && store.get(plan).superseded_by == update.written);
    const std::array evidence{Evidence{moved, Relation::contradicts}};
    const auto rival = resumed.add("Region is Tromso", {}, {}, 0, evidence, {});
    check(!rival.written && rival.corrections.size() == 1);  // the repaired plan
    check(resumed.add("Region is Tromso", {}, {}, 0, evidence, {}).written);
    update = agent.sync();
    check(update.corrections.size() == 1 && update.corrections[0].change == Change::disputed);

    const Engine past(path.string(), false, 2);
    check(past.size() == 2 && !past.get(region).superseded_by && past.lookup("region") == region);
    check(past.hybrid("Region", {}, 1)[0].id == region);
    bool refused = false;
    try { Engine(path.string(), false, 99); } catch (const std::invalid_argument&) { refused = true; }
    check(refused);

    // One shared briefing and private briefings, while another handle writes.
    std::atomic<bool> stop{false};
    std::thread writer([&] {
        Engine other(path.string());
        for (int i = 0; i < 60; ++i) {
            for (;;) try {
                other.add("Region is stop " + std::to_string(i), {}, "region");
                break;
            } catch (const std::runtime_error&) { std::this_thread::yield(); }
            if (i == 30) for (;;) try { other.checkpoint(); break; } catch (const std::runtime_error&) {}
        }
        stop.store(true);
    });
    std::atomic<std::size_t> shared_replacements{0};
    std::vector<std::thread> agents;
    for (int t = 0; t < 3; ++t) agents.emplace_back([&] {
        Briefing own(store);
        own.look("region");
        while (!stop.load()) {
            for (const auto& c : agent.sync().corrections) shared_replacements += c.change == Change::replaced;
            for (const auto& c : own.ask("region stop", {}, 3, false).corrections) check(c.now.id > c.told.id);
        }
        own.sync();
        const auto state = own.state();
        const auto head = store.lookup("region");
        check(state.told.contains(head));
    });
    writer.join();
    for (auto& thread : agents) thread.join();
    check(shared_replacements > 0);
}

int main(int argc, char** argv) {
    check_kernels();
    // CI's native targets advertise these features; do not silently test only the fallback.
    if (argc == 2 && std::string_view(argv[1]) == "--require-accelerated") {
        using namespace teresis::kernels;
        check(select_dot() != dot_scalar);
        check(select_dot4() != dot4_scalar);
        check(select_dot_batch_q127() != dot_batch_scalar);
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
        checkpoint_damage_test(std::filesystem::path(directory));
        randomized_equivalence_test(std::filesystem::path(directory));
        briefing_test(std::filesystem::path(directory) / "briefing.teresis");
        concurrent_shared_handle_test(std::filesystem::path(directory) / "concurrent.teresis");
        std::filesystem::remove_all(directory);
    } catch (...) {
        std::filesystem::remove_all(directory);
        throw;
    }
}
