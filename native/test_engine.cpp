#include "engine.h"

#include <cmath>
#include <csignal>
#include <cstdlib>
#include <filesystem>
#include <stdexcept>
#include <string_view>

#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

using namespace teresis;

static void check(bool condition) {
    if (!condition) throw std::runtime_error("native test assertion failed");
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

int main() {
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
