#pragma once
#include "../../native/agent/store.h"
#include "grammar.h"
#include <span>
#include <string_view>

namespace teresis::agent::relations {
// Offsets in the original UTF-8 record. No input pointer escapes read().
struct Citation {
    Id id;
    std::size_t offset, length;
    bool operator==(const Citation&) const = default;
};

struct Result {
    std::string kind, reason, proposal, operation;
    std::vector<Citation> evidence;
};

Result read(std::string_view question, std::string_view reference, std::span<const Passage> windows,
            const Grammar& grammar = Grammar{});
} // namespace teresis::agent::relations
