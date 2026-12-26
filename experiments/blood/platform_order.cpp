#include <cstddef>
#include <cstdint>
#include <string_view>
#include <unordered_map>

// Match the native ranker's unordered_map iteration for unique query stems.
extern "C" void teresis_stem_order(const char* data, std::size_t size,
                                   std::uint64_t* order, std::size_t) {
    std::unordered_map<std::string_view, std::uint64_t> terms;
    std::uint64_t index = 0;
    for (std::size_t start = 0; start < size; ++index) {
        const std::string_view rest(data + start, size - start);
        const auto end = rest.find('\0');
        terms.emplace(rest.substr(0, end), index);
        start += end + 1;
    }
    for (const auto& term : terms) *order++ = term.second;
}

extern "C" void teresis_id_order(const std::uint64_t* ids, std::size_t size,
                                 std::uint64_t* order, std::size_t) {
    std::unordered_map<std::uint32_t, std::uint64_t> known;
    for (std::size_t i = 0; i < size; ++i) known.emplace(static_cast<std::uint32_t>(ids[i]), i);
    for (const auto& item : known) *order++ = item.second;
}
