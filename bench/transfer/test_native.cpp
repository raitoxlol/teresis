#include "rank.h"
#include <cassert>
#include <thread>

using namespace teresis::agent;

namespace {
Passage note(Id id, const std::string& text, std::size_t offset = 0) {
    return {id, {}, text, offset, offset+text.size()};
}

void teach(transfer::Ranker& r, const std::string& name, const std::string& noun, int start) {
    auto q = "How many "+noun+" did "+name+" pack?";
    auto action = name + " packed ";
    for (int stage = 0; stage < 2; ++stage) {
        for (int j = 0; j < 100; ++j) {
            auto n = std::to_string(start+j);
            auto p = note(1, action+n+" "+noun+" for the trip.");
            assert(r.note(q, p, action.size(), n.size()));
        }
        r.fit();
    }
}

void stress(const transfer::Ranker& a, const transfer::Ranker& b, unsigned seed) {
    std::mt19937 rng(seed);
    std::string question = "How many bags did Mia pack?";
    constexpr std::string_view pieces[]{"£", "21", "four", "bags", "I", "Mia", " — ", " ", "and", "packed", "…",
                                        "in", "who", "!", " ", ".", "away", "?", "Café", "percent", "€", "日"};
    for (unsigned i = 0; i < 250; ++i) {
        std::string body = "Mia packed ";
        for (unsigned j = rng()%36; j; --j) body += pieces[rng()%std::size(pieces)];
        auto input = std::array{note(6, "old. Café. Mia packed 81 bags for the trip.", 73), note(2, body)};
        auto p = a.predict(question, input);
        std::reverse(input.begin(), input.end());
        auto q = b.predict(question, input);
        assert(p.id && p.id == q.id && p.text == q.text && p.offset == q.offset && p.tie == q.tie);
        assert(p.points == q.points && p.runner_up == q.runner_up && p.points >= p.runner_up);
        const auto& cited = input[p.id == 6 ? 1 : 0];
        assert(p.offset >= cited.offset && cited.text.substr(p.offset-cited.offset, p.text.size()) == p.text);
    }
}
} // namespace

int main() {
    transfer::Ranker a, b;
    teach(a, "Pat", "boxes", 100);
    teach(b, "Jo", "coins", 800);
    assert(a.rows() == 0 && a.bytes() && a.bytes() == b.bytes());
    const std::string q = "How many bags did Mia pack?";
    auto example = note(1, "Mia packed 71 bags for the trip.");
    auto p = a.predict(q, std::array{example});
    assert(p.text == "71" && !p.tie && p.points > p.runner_up);
    auto other = note(2, "Mia packed 73 bags for the trip.");
    auto conflict = a.predict(q, std::array{example, other});
    assert(conflict.tie && conflict.points == conflict.runner_up);
    assert(a.predict("Where is the zoo?", std::array{example}).text.empty());
    assert(!a.predict(std::string(4097, 'a'), std::array{example}).id);
    try {
        a.predict(q, std::array{example, example});
        assert(false);
    } catch (const std::invalid_argument&) {}
    std::vector<std::thread> threads;
    for (unsigned i = 0; i < 4; ++i) threads.emplace_back(stress, std::cref(a), std::cref(b), i+1517);
    for (auto& thread : threads) thread.join();
}
