// Commits commands through the real C++ Store and prints them as write does.
// Only pass temporary files.
//   write_reference FILE OP REQUEST SESSION EXPECTED TARGET BRANCH [KEY TEXT INPUTS]...
//   write_reference FILE --burst PREFIX COUNT    (threads, so frames are grouped)
//   write_reference FILE --compact KEEP
//   write_reference FILE --checkpoint
//   write_reference FILE --serve         (one Store kept open, lines as serve.blood
//                                         reads them, and compact KEEP, checkpoint)
#include "../../native/agent/journal.h"
#include <iostream>
#include <memory>
#include <sstream>
#include <thread>
using namespace teresis::agent;

static std::string line(const Result& r) {
    std::string out = "revision " + std::to_string(r.revision) + " ids";
    for (Id id : r.ids) out += " " + std::to_string(id);
    return out + "\n";
}
static std::string unhex(const std::string& word) {
    std::string out;
    if (word != "-")
        for (std::size_t i = 0; i < word.size(); i += 2) out += std::stoul(word.substr(i, 2), nullptr, 16);
    return out;
}
static void add(Command& c, std::string key, std::string text, std::string inputs) {
    Entry e;
    e.key = key;
    e.text = text;
    e.erase = (c.op == "write" || c.op == "publish") && e.text.empty();
    for (std::size_t at = 0; inputs != "-" && at <= inputs.size();) {
        auto comma = std::min(inputs.find(',', at), inputs.size());
        e.inputs.push_back(std::stoul(inputs.substr(at, comma - at)));
        at = comma + 1;
    }
    c.entries.push_back(std::move(e));
}
static void serve(const std::string& path) {
    std::unique_ptr<Store> store;
    for (std::string text; std::getline(std::cin, text);) {
        std::istringstream in(text);
        std::vector<std::string> words;
        for (std::string w; in >> w;) words.push_back(w);
        for (;;) try {
            if (!store) store = std::make_unique<Store>(path);
            if (words[0] == "compact") store->compact(std::stoull(words[1]));
            else if (words[0] == "checkpoint") store->checkpoint();
            else {
                Command c{words.at(0), unhex(words.at(1)), unhex(words.at(5)), unhex(words.at(2)),
                          unhex(words.at(4)), std::stoull(words.at(3)), {}};
                for (std::size_t i = 6; i + 2 < words.size(); i += 3)
                    add(c, unhex(words[i]), unhex(words[i + 1]), words[i + 2]);
                std::cout << line(store->commit(c)) << std::flush;
                break;
            }
            std::cout << "done\n" << std::flush;
            break;
        } catch (const Replaced&) {
            store.reset(); // The Store asks its caller to open the new file.
        } catch (const std::exception& e) {
            std::cout << "refused: " << e.what() << "\n" << std::flush;
            break;
        }
    }
}
static int once(int argc, char** argv) {
    if (std::string(argv[2]) == "--serve") return serve(argv[1]), 0;
    Store store(argv[1]);
    if (std::string(argv[2]) == "--compact") return store.compact(std::stoull(argv[3])), 0;
    if (std::string(argv[2]) == "--checkpoint") return store.checkpoint(), 0;
    if (std::string(argv[2]) == "--burst") {
        std::vector<std::thread> threads;
        std::vector<std::string> out(std::stoul(argv[4]));
        std::vector<std::exception_ptr> failed(out.size());
        for (std::size_t i = 0; i < out.size(); ++i)
            threads.emplace_back([&, i] { try {
                const auto name = argv[3] + std::to_string(i);
                Entry e;
                e.key = e.text = name;
                out[i] = name + " " + line(store.commit({"write", name, "main", "", "", 0, {e}}));
            } catch (...) { failed[i] = std::current_exception(); } });
        for (auto& t : threads) t.join();
        // One thread meeting a replaced file fails the others with a plain
        // error, so look for it first. A retry answers what was saved.
        std::exception_ptr other;
        for (const auto& f : failed)
            if (f) try { std::rethrow_exception(f); }
                catch (const Replaced&) { throw; }
                catch (...) { other = f; }
        if (other) std::rethrow_exception(other);
        for (const auto& s : out) std::cout << s;
        return 0;
    }
    Command c{argv[2], argv[3], argv[7], argv[4], argv[6], std::stoull(argv[5]), {}};
    for (int i = 8; i + 2 < argc; i += 3) add(c, argv[i], argv[i + 1], argv[i + 2]);
    std::cout << line(store.commit(c));
    return 0;
}
int main(int argc, char** argv) try {
    // A Store whose file compaction replaced asks its caller to open it again.
    for (;;) try {
        return once(argc, argv);
    } catch (const Replaced&) {}
} catch (const std::exception& e) {
    std::cerr << "refused: " << e.what() << "\n";
    return 1;
}
