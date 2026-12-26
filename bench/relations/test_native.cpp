// Stress only the public benchmark boundary. No data files or Python.
#include "read.h"
#include <algorithm>
#include <array>
#include <cassert>
#include <random>
#include <thread>

using namespace teresis::agent;

namespace {
Passage note(Id id, const std::string& text, std::size_t start = 0, std::size_t tail = 0) {
    return {id, "h/" + std::to_string(id), text, start, start+text.size()+tail};
}

void check(const std::string& query, const std::vector<Passage>& evidence) {
    const auto a = relations::read(query, "2025-03-19", evidence);
    assert(a.proposal.empty() == a.evidence.empty());
    assert(!a.reason.empty() || !a.proposal.empty());
    for (const auto& r : a.evidence) {
        const auto h = std::find_if(evidence.begin(), evidence.end(), [&](auto& p) { return p.id == r.id; });
        assert(h != evidence.end() && r.offset >= h->offset && r.length > 0);
        assert(r.length <= h->text.size() && r.offset-h->offset <= h->text.size()-r.length);
    }
    if (a.operation == "quote") {
        auto r = a.evidence.front();
        const auto h = std::find_if(evidence.begin(), evidence.end(), [&](auto& p) { return p.id == r.id; });
        assert(h->text.substr(r.offset-h->offset, r.length) == a.proposal);
    }
    auto shuffled = evidence;
    std::reverse(shuffled.begin(), shuffled.end());
    auto b = relations::read(query, "2025-03-19", shuffled);
    assert(a.reason == b.reason && a.proposal == b.proposal && a.operation == b.operation);
}

void trial(unsigned seed) {
    std::mt19937 random(seed);
    const std::string question = "How many crates did I order?";
    for (int step = 0; step < 1000; ++step) {
        auto n = std::to_string(random()%9000+1);
        auto distractor = std::to_string(random()%9000+10001);
        std::vector<Passage> hits{note(5, "user: I ordered " + n + " crates and " + distractor + " pallets."),
                                  note(2, "assistant: I ordered " + distractor + " crates."),
                                  note(8, "user: A friend ordered " + distractor + " crates.")};
        std::shuffle(hits.begin(), hits.end(), random);
        auto a = relations::read(question, "", hits);
        assert(a.reason.empty() && a.proposal == n && a.evidence.front().id == 5);
        hits.push_back(note(4, "user: I ordered " + distractor + " crates."));
        assert(relations::read(question, "", hits).reason == "disagreement");
        check(question, hits);
    }
    // Include malformed days, digit overflow, truncated edges, ambiguous
    // statements, repeated tokens, contractions and non-ASCII punctuation.
    constexpr std::string_view pieces[]{"1", "0", "did", "I", "crate", "two", "hundred", "may", "Monday",
        "19", "year", "million", "minutes", "2024-02-29", "1000000000000", "31", "yesterday", "no", "?", ".",
        "£", "2024/02/30", "\n", "room", "with", "Café", "A", "now", "to", "t", "called", "訂正", "…", ",", ":", "'",
        "now", "before", "next", "07", "2024", "-", "…", "“", "”", "%", "hour", "May", "Omar", "than", "after", "am"};
    const std::string requests[]{question, "How far did I travel?", "What is the room?", "Who booked a room?",
        "When did I book the room?", "Where was the room?", "How many days after I left did I run?",
        "How much did I pay?", "Did I order two crates?", "What time is the meeting?", "What did I order?"};
    for (int step = 0; step < 2000; ++step) {
        std::vector<Passage> hits;
        for (int j = 1; j <= 3; ++j) {
            std::string line = j%2 ? "2024-03-01 user: I ordered " : "Jo: The room is ";
            auto n = random()%64;
            for (unsigned t = 0; t < n; ++t) {
                if (random()%4) line += ' ';
                line += pieces[random()%std::size(pieces)];
            }
            hits.push_back(note(j, line, random()%4 == 0, random()%4 == 0));
        }
        check(requests[random()%std::size(requests)], hits);
        check(hits.front().text, hits);
    }
}
} // namespace

int main() {
    std::vector<std::thread> threads;
    for (unsigned i = 0; i < 4; ++i) threads.emplace_back(trial, 51919+i);
    for (auto& t : threads) t.join();
}
