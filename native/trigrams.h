#pragma once

#include <array>
#include <cstdint>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>

namespace teresis {

// Bit i represents query trigram i. A repeated occurrence in a document
// still earns one vote. Non-ASCII bytes interrupt a match.
class AsciiTrigrams {
    std::array<std::array<std::uint32_t, 256>, 3> masks{};

public:
    explicit AsciiTrigrams(std::span<const std::string> grams) {
        if (grams.empty() || grams.size() > 24) throw std::invalid_argument("expected 1 to 24 trigrams");
        for (std::size_t i = 0; i < grams.size(); ++i) {
            if (grams[i].size() != 3) throw std::invalid_argument("expected ASCII trigrams");
            for (unsigned j = 0; j < 3; ++j) {
                const auto c = static_cast<unsigned char>(grams[i][j]);
                if (c > 127) throw std::invalid_argument("expected ASCII trigrams");
                masks[j][c] |= 1u << i;
                if (c >= 'a' && c <= 'z') masks[j][c - 'a' + 'A'] |= 1u << i;
            }
        }
    }

    std::uint32_t matches(std::string_view text) const {
        std::uint32_t first = 0, pair = 0, found = 0;
        for (unsigned char c : text) {
            found |= pair & masks[2][c];
            pair = first & masks[1][c];
            first = masks[0][c];
        }
        return found;
    }
};

}  // namespace teresis
