#pragma once

#include "engine.h"

#include <span>
#include <string_view>

// Internal kernels. Keep the scalar implementations available as test oracles.
namespace teresis::kernels {

// The engine limits n to 16,384, so even n * (-128)^2 fits in int32_t.
using Dot = int (*)(const std::int8_t*, const std::int8_t*, std::size_t);
int dot_scalar(const std::int8_t* a, const std::int8_t* b, std::size_t n);
Dot select_dot(bool allow_dotprod = true);

using Crc32c = std::uint32_t (*)(std::string_view);
std::uint32_t crc32c_table(std::string_view bytes);
Crc32c select_crc32c();

using PositiveHits = void (*)(std::span<const float>, std::vector<Hit>&);
void positive_hits_scalar(std::span<const float> scores, std::vector<Hit>& hits);
PositiveHits select_positive_hits();

}  // namespace teresis::kernels
