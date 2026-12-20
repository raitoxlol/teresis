// Hold the question and the evidence fixed while changing every worked
// example's names and values. Only the structural counts can survive.
#include "reader.h"
#include <algorithm>
#include <cassert>
#include <random>
#include <thread>

using namespace teresis::agent;
using cases::Book;

namespace {
Passage line(Id id, const std::string& text, std::size_t offset = 0, std::size_t tail = 0) {
    return {id, {}, text, offset, offset + text.size() + tail};
}

template<class F>
void invalid(F run) {
    try {
        run();
        assert(false);
    } catch (const std::invalid_argument&) {}
}

void fill(Book& book, const std::string& name, const std::string& noun, bool reverse) {
    for (int i = 0; i < 200; ++i) {
        auto n = std::to_string((reverse ? 999-i : 100+i));
        auto prefix = name + " packed ";
        assert(book.note("How many " + noun + " did " + name + " pack?", prefix+n+" "+noun+".",
                         prefix.size(), prefix.size()+n.size()));
    }
    assert(book.seal() == 200);
}

void check(const Book& a, const Book& b, const std::string& query, std::vector<Passage> passages) {
    const auto first = a.quote(query, passages);
    std::reverse(passages.begin(), passages.end());
    const auto second = b.quote(query, passages);
    assert(first.text == second.text && first.id == second.id && first.offset == second.offset);
    assert(first.tie == second.tie && first.stable == second.stable && first.accepted == second.accepted);
    assert(first.accepted == (!first.tie && first.stable == 5));
    if (first.id) {
        auto h = std::find_if(passages.begin(), passages.end(), [&](const auto& p) { return p.id == first.id; });
        assert(h != passages.end() && first.length && first.offset >= h->offset);
        assert(h->text.substr(first.offset-h->offset, first.length) == first.text);
    } else assert(first.text.empty() && !first.length && !first.accepted);
}

void run(const Book& a, const Book& b, unsigned seed) {
    std::mt19937 random(seed);
    const std::string query = "How many bags did Mia pack?";
    constexpr std::string_view terms[]{"8", "I", "her", "bags", "packed", "never", "to", "can", "May",
        "Mia", "?", "7.", "%", "$", "€", "\n", "Café", "…", "in", "訂正", "how", "who", " when", "09:08", "!”"};
    for (unsigned i = 0; i < 1000; ++i) {
        std::vector<Passage> docs;
        for (Id id = 1; id <= 3; ++id) {
            std::string text = id == 3 ? "Mia packed " : "user: ";
            for (unsigned j = random()%60; j > 0; --j) {
                if (random()%3) text += ' ';
                text += terms[random()%std::size(terms)];
            }
            docs.push_back(line(id, text, random()%2, random()%2));
        }
        check(a, b, query, docs);
        check(a, b, docs.front().text, docs);
    }
}
} // namespace

int main() {
    Book a, b;
    invalid([&] { a.seal(); });
    invalid([&] { a.note("why", "case", 2, 5); });
    assert(!a.note("what item?", "letters", 2, 5));
    fill(a, "Jo", "boxes", false);
    fill(b, "Pat", "coins", true);
    assert(a.bytes() == b.bytes());
    std::string query = "How many bags did Mia pack?";
    auto bag = line(1, "Mia packed 81 bags.");
    invalid([&] { a.quote(query, std::array{bag, bag}); });
    invalid([&] { a.quote(query, std::array{line(1, std::string(4097, 'x'))}); });
    assert(a.quote(std::string(4097, 'x'), std::array{bag}).text.empty());
    auto clipped = line(3, "cut. Café. Mia packed 81 bags.", 60);
    auto found = a.quote(query, std::array{clipped});
    assert(found.accepted && found.text == "81" && found.offset == 60+clipped.text.find("81"));
    assert(!a.quote(query, std::array{line(4, "Mia packed 81 bags", 0, 1)}).id);
    assert(!a.quote(query, std::array{line(5, "Mia packed 81 bags?", 0)}).id);
    auto disputed = a.quote(query, std::array{bag, line(2, "Mia packed 82 bags.")});
    assert(disputed.tie && !disputed.accepted);
    auto confirmed = a.quote(query, std::array{line(2, bag.text), bag});
    assert(confirmed.id == 1 && confirmed.accepted && confirmed.text == "81");
    std::vector<std::thread> threads;
    for (unsigned i = 0; i < 4; ++i)
        threads.emplace_back(run, std::cref(a), std::cref(b), 7367+i);
    for (auto& t : threads) t.join();
}
