#include "store.h"

#include <atomic>
#include <cassert>
#include <filesystem>
#include <thread>
#include <unistd.h>

using namespace teresis::agent;

int main() {
    char directory[] = "/tmp/teresis-agent-XXXXXX";
    if (!mkdtemp(directory)) return 1;
    const auto path = std::string(directory) + "/test.agent";
    std::vector<Record> initial;
    {
        Store store(path);
        Store writer(path);
        std::vector<Entry> entries;
        for (int i = 0; i < 3000; ++i) {
            entries.push_back({std::to_string(i), "indexing data number " + std::to_string(i), {},
                               {static_cast<float>(i), 1}, false});
        }
        auto first = store.commit({"write", "create", "main", "", "", 0, entries});
        assert(first.ids.size() == entries.size());
        initial = store.search("main", "index data", {1, 0}, 17, first.revision, true);
        assert(initial.size() == 17);
        store.commit({"fork", "fork", "main", "", "other", 0, {}});
        auto read = store.commit({"observe", "watch", "main", "agent", "", first.revision,
                                  {Entry{"1", "", {}, {}, false}}});
        auto publish = Command{"publish", "save", "main", "agent", "", read.revision,
                               {Entry{"1", "change", {}, {}, false}}};
        std::atomic<bool> start{false};
        std::vector<std::thread> readers;
        for (int i = 0; i < 4; ++i) {
            readers.emplace_back([&] {
                while (!start.load()) std::this_thread::yield();
                for (unsigned j = 0; j < 100; ++j) {
                    auto old = store.search("main", "index data", {1, 0}, 17, first.revision, true);
                    assert(old.size() == initial.size());
                    for (std::size_t k = 0; k < old.size(); ++k) {
                        assert(old[k].id == initial[k].id && old[k].score == initial[k].score);
                    }
                    assert(store.get("other", "1").id == 2);
                    assert(store.search("main", "", {1, 1}, 10).size() == 10);
                }
            });
        }
        start = true;
        for (unsigned i = 0; i < 50; ++i) {
            (i % 2 ? store : writer).commit({"write", "change-" + std::to_string(i), "main", "", "", 0,
                                              {Entry{"1", "edit", {}, {}, false}}});
            if (i == 20) writer.checkpoint();
        }
        for (auto& reader : readers) reader.join();
        assert(store.checkpoint() == 29);
        try {
            store.commit(publish);
            assert(false);
        } catch (const std::invalid_argument&) {}
    }
    {
        Store recovered(path);
        assert(recovered.status("main", "agent").pending.size() == 1);
        auto old = recovered.search("main", "index data", {1, 0}, 17, 1, true);
        assert(old.size() == initial.size());
        for (std::size_t k = 0; k < old.size(); ++k) {
            assert(old[k].id == initial[k].id && old[k].score == initial[k].score);
        }
    }
    std::filesystem::remove_all(directory);
}
