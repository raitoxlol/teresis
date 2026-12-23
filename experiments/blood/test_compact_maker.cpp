// Writes journals with the real Store::compact. Only pass temporary files.
#include "../../native/agent/store.h"
#include <memory>
#include <string>
using namespace teresis::agent;

static Entry entry(std::string key, std::string text, bool erase = false, std::vector<float> vector = {}) {
    Entry e;
    e.key = key; e.text = text; e.erase = erase; e.vector = vector;
    return e;
}
int main(int argc, char** argv) {
    if (argc != 4) return 2;
    const Revision keep = std::stoull(argv[2]);
    const std::string kind = argv[3], model = kind == "vectors" ? "m" : "";
    auto v = [&](float a, float b) { return model.empty() ? std::vector<float>{} : std::vector<float>{a, b}; };
    auto store = std::make_unique<Store>(argv[1]);
    const auto reopen = [&] { store.reset(); store = std::make_unique<Store>(argv[1]); };
    store->commit({"write", "r1", "main", "", model, 0, {entry("a", "one", false, v(1, 0)), entry("b", "two", false, v(0, 1))}});
    auto seen = store->commit({"observe", "r2", "main", "agent", "", 1, {entry("a", "")}});
    store->commit({"publish", "r3", "main", "agent", model, seen.revision, {entry("a", "three", false, v(1, 1))}});
    store->commit({"fork", "r4", "main", "", "side", 0, {}});
    store->commit({"write", "r5", "side", "", "", 0, {entry("d", "four"), entry("b", "", true)}});
    store->commit({"write", "r6", "main", "", "", 0, {entry("c", "five")}});
    store->checkpoint();
    store->compact(keep);
    reopen();
    if (kind == "twice") {
        store->commit({"write", "r7", "main", "", "", 0, {entry("a", "six")}});
        store->compact(1);
        reopen();
    }
    store->commit({"write", "r8", "main", "", model, 0, {entry("e", "seven", false, v(-1, 1))}});
    store->commit({"merge", "r9", "main", "", "side", 0, {}});
    store->checkpoint();
    store->commit({"write", "r10", "main", "", "", 0, {entry("f", "eight")}});
}
