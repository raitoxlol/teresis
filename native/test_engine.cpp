#include "engine.h"

#include <cmath>
#include <filesystem>
#include <stdexcept>

#include <unistd.h>

using namespace teresis;

static void check(bool condition) {
    if (!condition) throw std::runtime_error("native test assertion failed");
}

int main() {
    char directory[] = "/tmp/teresis-native-XXXXXX";
    if (!mkdtemp(directory)) return 1;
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
        std::filesystem::remove_all(directory);
    } catch (...) {
        std::filesystem::remove_all(directory);
        throw;
    }
}
