#include "conversation.h"
#include "index.h"
#include "pattern.h"
#include "store.h"
#include "timeline.h"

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
    {
        Index index;
        index.restore_range(63);
        index.restore_term("echo", 63, 12);
        assert(index.append("echo 東京東京 Echo echo") == 64);
        assert(index.append("") == 65);
        assert(index.append("echo") == 66);
        assert(index.lengths[64] == 6 && !index.lengths[65] && index.lengths[66] == 1);
        assert(index.find("echo").tail->frequency == std::vector<Id>({12, 3, 1}));
        assert(index.find("東京").tail->frequency == std::vector<Id>({2}));
        assert(index.find("京東").tail->frequency == std::vector<Id>({1}));
    }
    {
        // Preselecting ASCII starts must preserve alternatives, optional
        // prefixes, zero-width matches, Unicode folds and capture positions.
        const Pattern mixed({"test", R"(\b(?:abc|d+)?(key|id)\b)", true, false});
        const auto found = mixed.search(U"xx dddkey id");
        assert(found && (*found)[0] == U"dddkey" && (*found)[1] == U"key");
        assert(mixed.search(U"xx dddkey id", 9)->groups[0].first == 10);
        assert(mixed.search(U"\u212aey") && mixed.search(U"\u0130d"));
        assert(!mixed.search(U"xxkey"));
        const Pattern empty({"test", "x*", false, false});
        assert(empty.search(U"abc", 3)->groups[0].last == 3);
    }
    {
        const auto journal = std::string(directory) + "/lookup.agent";
        Store memory(journal);
        memory.commit({"write", "seed", "main", "", "", 0, {Entry{"desk", "Osaka", {}, {}, false}}});
        assert(memory.index());
        memory.commit({"write", "change", "main", "", "", 0, {Entry{"desk", "Tokyo", {}, {}, false}}});
        assert(Store::lookup_file(journal, "desk", 1).at(0).text == "Tokyo");
        assert(Store::lookup_file(journal, "Osaka", 5).empty());
        assert(Store::lookup_file(journal, "", 1).at(0).text == "Tokyo");
    }
    {
        EventIndex index;
        View view;
        int reads = 0;
        const std::string keys[] = {"run/z", "run/b", "run/a", "run/y"};
        auto read = [&](Id id) {
            ++reads;
            return EventIndex::Row{id, keys[id - 1], id == 1 ? "2024-02-28" : "2024-02-29"};
        };
        for (Id id = 1; id <= 4; ++id) view.set(id, true, 1);
        auto result = index.query(view, 1, 1, "run", "", "", read);
        assert(reads == 4 + 2 + 4); // Validate once, then read endpoints and evidence.
        assert(result.first->id == 1 && result.last->id == 4);
        assert(result.events->at(1).id == 3 && result.events->at(2).id == 2);
    }
    {
        EventIndex index;
        View view;
        for (Id id = 1; id <= 3; ++id) view.set(id, true, 1);
        int unrelated = 0;
        auto read = [&](Id id) {
            if (id == 3) ++unrelated;
            return EventIndex::Row{id, id == 1 ? "a/1" : id == 2 ? "b/1" : "c/1", "2025-01-01"};
        };
        auto query = [&](const char* scope, Revision revision = 1) {
            return index.query(view, 1, revision, scope, "", "", read);
        };
        query("a");
        query("b");
        unrelated = 0;
        assert(query("a").first->id == 1);
        assert(unrelated == 0); // A warm scope never scans c/1.
        query("c"); // Evict b, as a was just used.
        unrelated = 0;
        assert(query("a").count == 1 && unrelated == 0);
        view.set(1, false, 1);
        assert(query("c", 2).count == 1);
        assert(query("a", 2).count == 0);
        assert(query("b", 2).first->id == 2);
    }
    {
        using namespace std::chrono;
        // Exercise every leap day and century boundary in a Gregorian cycle.
        const sys_days start = year{1800}/January/1;
        for (int i = 0; i < 146097; ++i) {
            auto day = start + days{i};
            assert(calendar::parse(calendar::iso(day)) == day);
        }
        assert(!calendar::parse("1900-02-29") && calendar::parse("2000-02-29"));
        assert(!calendar::parse("2024-00-01") && !calendar::parse("2024-02-31"));
        assert(conversation::neighbor_key("x/18446744073709551615", conversation::Role::user).empty());
        assert(conversation::neighbor_key("x/0", conversation::Role::assistant).empty());
        assert(conversation::neighbor_key("x/003", conversation::Role::user).empty());
        Store memory(std::string(directory) + "/reader.agent");
        const auto receipt = memory.commit({"write", "put", "main", "", "", 0,
            {Entry{"x/0", "2024-03-01 user: I deployed the database yesterday.", {}, {}, false},
             Entry{"x/1", "assistant: The deployment was successful.", {}, {}, false}}});
        auto result = memory.conversation("main", "When did I deploy the database?", 5, 4096);
        assert(result.size() == 2 && result[0].id == receipt.ids[0] && result[1].id == receipt.ids[1]);
        assert(memory.conversation("main", "When did I deploy the database?", 1, 10).at(0).text.size() <= 10);
    }
    {
        Store events(std::string(directory) + "/events.agent");
        const auto first = events.commit({"write", "import", "main", "", "", 0,
            {Entry{"deploy/a", "2000-02-28", {}, {}, false}, Entry{"deploy/b", "2000-03-01", {}, {}, false},
             Entry{"other/a", "2020-01-01", {}, {}, false}}});
        events.commit({"fork", "fork", "main", "", "fork", 0, {}});
        std::vector<std::thread> readers;
        for (int i = 0; i < 3; ++i) readers.emplace_back([&] {
            for (int round = 0; round < 120; ++round) {
                auto result = events.timeline("main", "deploy", "", "", first.revision);
                assert(result.count == 2 && result.days == 2 && result.last->id == first.ids[1]);
                assert(events.timeline("main", "other", "", "").count == 1);
                assert(events.timeline("fork", "deploy", "2000-02-29", "").first->id == first.ids[1]);
                auto live = events.timeline("main", "deploy", "", "");
                assert(live.count == 2 && live.days == (live.last->id == first.ids[1] ? 2 : 1));
                auto span = events.interval("main", "deploy/b", "deploy/a");
                assert(span.days == (span.start.id == first.ids[1] ? -2 : -1));
            }
        });
        for (int i = 0; i < 30; ++i)
            events.commit({"write", std::to_string(i), "main", "", "", 0,
                           {Entry{"deploy/b", "2000-02-29", {}, {}, false}}});
        for (auto& reader : readers) reader.join();
        assert(events.timeline("main", "deploy", "", "").days == 1);
    }
    {
        // No valid snapshot contains mixed routes. The two reports and
        // the next hop change together while separate handles are open.
        const auto routes = std::string(directory) + "/routes.agent";
        Store db(routes), writer(routes);
        auto seed = db.commit({"write", "seed", "main", "", "", 0,
            {Entry::relation("ops", "api", "team", {"one", "two"}),
             Entry::relation("ops", "a", "owner", {"a/owner"}),
             Entry::relation("ops", "b", "owner", {"b/owner"}),
             Entry{"one", "a", {}, {}, false}, Entry{"two", "a", {}, {}, false},
             Entry{"a/owner", "Alice", {}, {}, false}, Entry{"b/owner", "invalid", {}, {}, false}}});
        const auto baseline = db.resolve_many("main", "ops", {"api", "unknown"}, {"team", "owner"});
        std::atomic<bool> start{false};
        std::vector<std::thread> readers;
        for (int i = 0; i < 4; ++i) readers.emplace_back([&] {
            while (!start) std::this_thread::yield();
            for (int j = 0; j < 300; ++j) {
                auto r = db.resolve("main", "ops", "api", {"team", "owner"});
                assert(r.status == "resolved" && r.steps.size() == 2);
                const auto updated = db.refresh("main", baseline, r.revision);
                assert(updated.value(0) == r.value && updated.since() == seed.revision);
                assert(updated.changed(0) == (r.revision != seed.revision) && !updated.changed(1));
                assert(!updated.value(1) && baseline.value(0) == "Alice");
                assert(r.inputs && r.inputs->size() == 5 && r.keys.size() == 5);
                assert(r.steps[0].reports[0].text == r.steps[0].reports[1].text);
                assert(r.value == (r.steps[1].subject == "a" ? "Alice" : "Bob"));
                assert(db.resolve("main", "ops", "api", {"team", "owner"}, seed.revision).value == "Alice");
            }
        });
        start = true;
        for (unsigned i = 0; i < 48; ++i) {
            std::string team = i%2 ? "a" : "b";
            (i%3 ? writer : db).commit({"write", "swap-" + std::to_string(i), "main", "", "", 0,
                {Entry{"one", team, {}, {}, false}, Entry{"two", team, {}, {}, false},
                 Entry{"a/owner", i%2 ? "Alice" : "invalid", {}, {}, false},
                 Entry{"b/owner", i%2 ? "invalid" : "Bob", {}, {}, false}}});
        }
        for (auto& t : readers) t.join();
        writer.commit({"write", "conflict", "main", "", "", 0, {Entry{"one", "b", {}, {}, false}}});
        auto disagreement = db.resolve("main", "ops", "api", {"team", "owner"});
        assert(disagreement.status == "conflict" && !disagreement.value && !disagreement.inputs);
        assert(disagreement.steps.size() == 1 && disagreement.steps.front().reports.size() == 2);
    }
    {
        // Byte anchors are local to the visible slice but their positions
        // in the proof are absolute. They cannot split a UTF-8 character.
        const std::string prefix = "前日\n";
        const std::string body = "Meet in Zürich.";
        Store db(std::string(directory) + "/quotes.agent");
        const auto notes = db.commit({"write", "notes", "main", "", "", 0,
            {Entry{"day:1", prefix+body, {}, {}, false}, Entry{"day:2", "Visit Zürich.", {}, {}, false}}});
        const Passage hit{notes.ids[0], "day:1", body, prefix.size(), prefix.size()+body.size()};
        for (const auto& bad : {"前日", "\xc3", "\xbc"}) {
            try { hit.quote(bad); assert(false); } catch (const std::invalid_argument&) {}
        }
        for (const auto& bad : {"\u3000", "a\u2028b", "\xc0\x80", "\xf0\x80\x80\x80",
                                "\xed\xa0\x80", "\xf4\x90\x80\x80", "\xe0\x80", "\xc3x"}) {
            try { Entry::relation("ops", bad, "place", {"note"}); assert(false); }
            catch (const std::invalid_argument&) {}
        }
        const auto rule = Entry::quoted_relation("trip", "meeting", "place",
            {hit.quote("Zürich"), db.get("main", "day:2").quote("Zürich", 6)});
        const Command cite{"write", "rule", "main", "", "", 0, {rule}};
        auto wrong = cite;
        wrong.entries[0].text.back() = 'x';
        try { db.commit(wrong); assert(false); } catch (const std::invalid_argument&) {}
        assert(db.resolve("main", "trip", "meeting", {"place"}).status == "missing");
        const auto saved = db.commit(cite);
        const auto proof = db.resolve("main", "trip", "meeting", {"place"});
        assert(proof.value == "Zürich" && proof.inputs && proof.inputs->size() == 3);
        assert(proof.steps[0].reports[0].offset == prefix.size()+8);
        const auto before = db.resolve_many("main", "trip", {"meeting"}, {"place"});
        db.commit({"write", "again", "main", "", "", 0, {Entry{"day:1", prefix+body, {}, {}, false}}});
        const auto after = db.refresh("main", before);
        assert(after.changed(0) && !after.value(0));
        assert(db.commit(cite).revision == saved.revision);
        assert(db.resolve("main", "trip", "meeting", {"place"}, saved.revision).value == proof.value);
    }
    {
        Store db(std::string(directory) + "/missing.agent");
        const std::string wide(4096, 'x');
        std::vector<std::string> keys;
        for (int i = 98; i >= 0; --i) keys.push_back("key/" + std::to_string(i));
        db.commit({"write", "start", "main", "", "", 0,
            {Entry::relation("ops", "partial", "on", keys), Entry::relation("ops", "ready", "on", {"all"}),
             Entry{"all", wide, {}, {}, false}}});
        auto initial = db.resolve_many("main", "ops", {"a", "partial", "ready", "b"}, {"on"});
        auto same = db.refresh("main", initial);
        assert(!same.changed(1) && !same.value(1) && same.value(2) == wide);
        assert(initial.changed(2) && !same.changed(2));
        assert(same.value(2)->data() == initial.value(2)->data());
        db.commit({"write", "add", "main", "", "", 0, {Entry{keys.back(), "done", {}, {}, false}}});
        auto added = db.refresh("main", same);
        assert(added.changed(1) && !added.value(1) && !added.changed(2) && !added.changed(3));
        std::vector<Entry> rest;
        keys.pop_back();
        for (const auto& key : keys) rest.push_back({key, "done", {}, {}, false});
        db.commit({"write", "finish", "main", "", "", 0, rest});
        auto done = db.refresh("main", added);
        assert(done.value(1) == "done" && done.value(2) == wide && !done.value(3));
        assert(!initial.value(1) && initial.value(2) == wide);
    }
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
        const auto lead = store.search("main", "index data", {}, 3, first.revision, true).front().id;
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
                    auto excerpts = store.passages("main", "index data", 3, 48, first.revision, true);
                    assert(excerpts.size() == 3 && excerpts.front().id == lead);
                    for (const auto& p : excerpts) {
                        assert(entries.at(p.id-1).text.substr(p.offset, p.text.size()) == p.text);
                    }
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
    {
        Store stale(path);
        Store maintenance(path);
        auto expected = maintenance.search("main", "index data", {1, 0}, 40, 0, true);
        const auto cutoff = maintenance.compact(4);
        assert(cutoff > 1);
        try {
            stale.commit({"write", "late", "main", "", "", 0, {Entry{"x", "late", {}, {}, false}}});
            assert(false);
        } catch (const std::runtime_error&) {}
        Store fresh(path);
        assert(fresh.get("other", "1").id == 2);
        assert(fresh.status("main", "agent").pending.size() == 1);
        auto actual = fresh.search("main", "index data", {1, 0}, 40, 0, true);
        assert(actual.size() == expected.size());
        for (std::size_t i = 0; i < actual.size(); ++i)
            assert(expected[i].id == actual[i].id && expected[i].score == actual[i].score);
        auto result = fresh.commit({"write", "tail", "main", "", "", 0,
                                    {Entry{"tail", "new", {}, {0, 1}, false}}});
        assert(result.ids.front() == 3051);
        fresh.checkpoint();
        Store again(path);
        assert(again.search("main", "", {0, 1}, 2).back().id == result.ids.front());
    }
    {
        Store actions(path);
        auto head = actions.status("main", "editor").head;
        Command event{"work", "edit", "main", "editor", "", head,
                      {Entry{"1", "", {}, {}, false}, Entry{"2", "", {}, {}, false}}};
        auto observed = actions.commit(event);
        assert(actions.commit(event).revision == observed.revision);
        assert(actions.suggest("other", "1").empty());
        assert(actions.suggest("main", "1", 5, head).empty());
        auto now = actions.commit({"write", "change", "main", "", "", 0,
                                   {Entry{"2", "updated", {}, {}, false}}});
        actions.compact(2);
        Store reopened(path);
        const auto hints = reopened.suggest("main", "1");
        assert(hints.size() == 1 && hints[0].exact && hints[0].support == 1);
        assert(hints[0].id == now.ids[0] && hints[0].latest == observed.revision);
        assert(reopened.suggest("main", "1", 5, observed.revision)[0].id == 3);
        assert(reopened.status("main", "editor").pending.size() == 1);
        reopened.compact(1);
        assert(Store(path).suggest("main", "1").empty());
    }
    {
        // Eight writers share flushes while readers use both the mapped base
        // and the live tail. A reader never sees a revision before it is durable
        // and never sees one of its own acknowledged writes disappear.
        const auto shared = std::string(directory) + "/group.agent";
        {
            Store seed(shared);
            for (int i = 0; i < 300; ++i)
                seed.commit({"write", "seed" + std::to_string(i), "main", "", "", 0,
                             {Entry{"seed" + std::to_string(i % 50), "common text " + std::to_string(i), {},
                                    {1, static_cast<float>(i)}, false}}});
        }
        Store store(shared);
        assert(std::filesystem::exists(shared + "-index"));
        const auto old = store.search("main", "common text", {1, 0}, 9, 200, true);
        std::atomic<int> running{8};
        std::vector<std::thread> threads;
        for (int t = 0; t < 8; ++t)
            threads.emplace_back([&, t] {
                for (int i = 0; i < 40; ++i) {
                    const auto text = "common step " + std::to_string(i);
                    const auto done = store.commit({"write", std::to_string(t) + "-" + std::to_string(i), "main", "", "", 0,
                                                    {Entry{"writer" + std::to_string(t), text, {}, {2, 1}, false}}});
                    assert(store.get("main", "writer" + std::to_string(t)).text == text);
                    assert(store.get("main", "writer" + std::to_string(t), done.revision).id == done.ids[0]);
                }
                --running;
            });
        for (int t = 0; t < 4; ++t)
            threads.emplace_back([&] {
                Revision last = 0;
                while (running) {
                    const auto now = store.status("main", "nobody").head;
                    assert(now >= last);
                    last = now;
                    assert(store.search("main", "common text", {1, 1}, 5, 0, true).size() == 5);
                    assert(store.recall("main", "common text", {1, 1}, 5).size() == 5);
                    const auto again = store.search("main", "common text", {1, 0}, 9, 200, true);
                    assert(again.size() == old.size());
                    for (std::size_t i = 0; i < old.size(); ++i)
                        assert(again[i].id == old[i].id && again[i].score == old[i].score);
                }
            });
        threads.emplace_back([&] { for (int i = 0; i < 5; ++i) { store.index(); Store(shared).verify(); } });
        for (auto& t : threads) t.join();
        assert(store.status("main", "nobody").head == 620);
        assert(Store(shared).status("main", "nobody").head == 620);
    }
    {
        Store store(std::string(directory) + "/budget.agent");
        const std::string query = "foo bar baz quux";
        std::string long_hit = "foo bar baz foo bar baz " + std::string(1000, 'x');
        store.commit({"write", "record", "main", "", "", 0,
                      {Entry{"anchor", query, {}, {}, false}, Entry{"long", long_hit, {}, {}, false},
                       Entry{"short", "foo bar baz", {}, {}, false}}});
        auto standard = store.passages("main", query, 2, 80);
        auto small = store.passages("main", query, 2, 80, 0, true);
        assert(standard.size() == 2 && small.size() == 2);
        assert(small[0].id == standard[0].id && small[0].key == "anchor");
        assert(standard[1].key == "long" && small[1].key == "short");
        assert(store.passages("main", query, 2, 4096, 0, true).at(1).key == "long");
        assert(store.passages("main", query, 2, 0, 0, true).empty());
        assert(store.passages("main", "absent", 10, 1024, 0, true).empty());
    }
    {
        Store store(std::string(directory) + "/passages.agent");
        const std::string body = std::string(100, 'x') + ". Café deployment moved to Oslo. " + std::string(100, 'z');
        auto first = store.commit({"write", "record", "main", "", "", 0,
                                   {Entry{"key", body, {}, {}, false}}});
        auto hits = store.passages("main", "cafe deployment", 1, 40);
        assert(hits.size() == 1 && hits.front().text == "Café deployment moved to Oslo.");
        store.commit({"write", "remove", "main", "", "", 0, {Entry{"key", "", {}, {}, true}}});
        assert(store.passages("main", "deployment", 1, 40).empty());
        for (std::size_t limit = 0; limit <= body.size(); ++limit) {
            for (auto& h : store.passages("main", "cafe deployment", 1, limit, first.revision)) {
                assert(h.text.size() <= limit && h.source_bytes == body.size());
                assert(body.substr(h.offset, h.text.size()) == h.text);
            }
        }
    }
    std::filesystem::remove_all(directory);
}
