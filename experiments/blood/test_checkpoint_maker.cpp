// Writes journals with the real Store::checkpoint. Only pass temporary files.
#include "../../native/agent/store.h"
#include <string>
using namespace teresis::agent;

static Entry entry(std::string key, std::string text, bool erase = false, std::vector<float> vector = {}) {
    Entry e;
    e.key = key; e.text = text; e.erase = erase; e.vector = vector;
    return e;
}
int main(int argc, char** argv) {
    if (argc != 3) return 2;
    const bool vectors = std::string(argv[2]) == "vectors";
    const std::string model = vectors ? "m" : "";
    auto v = [&](float a, float b) { return vectors ? std::vector<float>{a, b} : std::vector<float>{}; };
    Store store(argv[1]);
    store.commit({"write", "r1", "main", "", model, 0,
                  {entry("a", "one two two", false, v(1, 0)), entry("b", "\xe6\x9d\xb1\xe4\xba\xac\xe9\x83\xbd", false, v(0, 1))}});
    store.commit({"write", "r2", "main", "", "", 0, {entry("c", "three")}});
    store.checkpoint();
    auto seen = store.commit({"observe", "r3", "main", "agent", "", 2, {entry("a", "")}});
    store.commit({"publish", "r4", "main", "agent", model, seen.revision, {entry("a", "four", false, v(1, 1))}});
    store.commit({"fork", "r5", "main", "", "side", 0, {}});
    store.commit({"write", "r6", "side", "", model, 0, {entry("d", "five six", false, v(-1, 1)), entry("b", "", true)}});
    store.checkpoint();
    store.commit({"write", "r7", "main", "", "", 0, {entry("e", "seven")}});
}
