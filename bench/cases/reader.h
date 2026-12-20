#pragma once
#include "../../native/agent/store.h"
#include <array>
#include <span>
#include <string_view>

namespace teresis::agent::cases {
using Text = std::string_view;
struct Vote {
    Id id = 0;
    std::size_t offset = 0, length = 0;
    int stable = 0, anchors = 0, terms = 0;
    bool tie = false, accepted = false;
    std::string text;
};

// Counts are the only state carried from worked examples into a query.
// Keep both the number of encounters and the number of successful uses.
class Book {
    struct Bin {
        std::uint32_t seen = 0, chosen = 0;
        int gain = 0;
    };
    using Table = std::vector<Bin>;
    std::array<Table, 10> tables_;
    std::size_t examples_ = 0;
    bool closed_ = false;

public:
    Book();
    bool note(Text question, Text passage, std::size_t start, std::size_t end);
    std::size_t seal();
    bool ready() const { return closed_; }
    Vote quote(Text question, std::span<const Passage> passages) const;
    std::size_t bytes() const;
};
} // namespace teresis::agent::cases
