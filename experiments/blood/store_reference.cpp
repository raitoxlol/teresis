// Prints what the real Store holds, in the format of replay.blood.
// Opening a Store can write beside the journal, so only pass temporary files.
#include "../../native/agent/checkpoint.h"
#include <iostream>
#include <map>
#include <set>
using namespace teresis::agent;

static std::string hex(Bytes s) {
    std::string out;
    for (unsigned char c : s) {
        out += "0123456789abcdef"[c >> 4];
        out += "0123456789abcdef"[c & 15];
    }
    return out.empty() ? "-" : out;
}
// Keys and branches that only a compacted file's base names. Store judges the
// body, so a damaged one just stops the listing.
static void listed(Bytes body, Revision& floor, std::set<std::string>& keys,
                   std::map<std::string, std::string>& parents) try {
    Decoder in{body.substr(base_magic.size())};
    floor = in.number();
    in.small(); in.small(); in.text();
    for (auto n = in.number(); n; --n) {
        in.small(); keys.insert(in.text()); in.text();
        for (auto m = in.number(); m; --m) in.small();
        if (const auto size = in.small()) { in.small(); in.take(size); }
    }
    for (auto n = in.number(); n; --n) {
        const auto name = in.text(), parent = in.text();
        if (!parent.empty()) parents.emplace(name, parent);
        in.number(); in.small();
        for (auto m = in.number(); m; --m) in.text();
        for (auto m = in.number(); m; --m) {
            keys.insert(in.text());
            while (in.number()) in.small();
        }
        for (auto m = in.number(); m; --m) {
            in.number();
            while (in.small()) in.small();
        }
    }
} catch (const std::exception&) {}
static void show(const std::string& path) try {
    std::set<std::string> keys;
    std::map<std::string, std::string> parents; // Every forked branch.
    Revision revision = 0, floor = 1;
    std::size_t tail = 0;
    {
        Journal journal(path);
        auto mapping = journal.map();
        journal.follow(false, [&](Revision, auto, Bytes body) {
            if (is_checkpoint(body)) return std::size_t{1};
            if (body.starts_with(base_magic)) {
                listed(body, floor, keys, parents);
                return std::size_t{1};
            }
            for (const auto& g : ungroup(body))
            {
                const auto c = decode(g.body);
                for (const auto& e : c.entries) keys.insert(e.key);
                if (c.op == "fork") parents.emplace(c.target, c.branch);
            }
            return ungroup(body).size();
        }, mapping->bytes());
        revision = journal.next() - 1;
        tail = mapping->bytes().size() - journal.end();
    }
    Store store(path);
    std::string out = "revision " + std::to_string(revision) + " tail " + std::to_string(tail) + "\n";
    auto list = [&](const std::string& branch) {
        for (const auto& key : keys) {
            const auto now = store.get(branch, key);
            if (!now.id) continue;
            // The revision that set it may be in a parent, before the fork.
            Revision since = revision;
            std::string at = branch;
            while (since > std::max<Revision>(floor, 1)) try {
                if (store.get(at, key, since - 1).id != now.id) break;
                --since;
            } catch (const std::invalid_argument&) {
                at = parents.at(at);
            }
            out += hex(key) + " " + hex(now.text) + " " + std::to_string(now.id) + " " + std::to_string(since) + "\n";
        }
    };
    list("main");
    for (const auto& [branch, parent] : parents) {
        out += "branch " + hex(branch) + "\n";
        list(branch);
    }
    std::cout << out;
} catch (const std::exception&) {
    std::cout << "invalid\n";
}
static void make(const std::string& path) {
    Store store(path);
    auto entry = [](std::string key, std::string text, bool erase = false) {
        Entry e;
        e.key = key; e.text = text; e.erase = erase;
        return e;
    };
    store.commit({"write", "r1", "main", "", "", 0, {entry("a", "one"), entry("b", "two")}});
    auto seen = store.commit({"observe", "r2", "main", "agent", "", 1, {entry("a", ""), entry("new", "")}});
    store.commit({"publish", "r3", "main", "agent", "", seen.revision, {entry("a", "three"), entry("new", "four")}});
    store.commit({"write", "r4", "main", "", "", 0, {entry("b", "", true)}});
}
int main(int argc, char** argv) {
    if (argc == 3 && Bytes(argv[1]) == "--make") return make(argv[2]), 0;
    for (int i = 1; i < argc; ++i) {
        show(argv[i]);
        std::cout << "end\n";
    }
}
