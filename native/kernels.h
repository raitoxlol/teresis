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

using Dot4 = void (*)(const std::int8_t* a,
                      const std::int8_t* b0, const std::int8_t* b1,
                      const std::int8_t* b2, const std::int8_t* b3,
                      std::size_t n, int out[4]);
void dot4_scalar(const std::int8_t* a,
                 const std::int8_t* b0, const std::int8_t* b1,
                 const std::int8_t* b2, const std::int8_t* b3,
                 std::size_t n, int out[4]);
Dot4 select_dot4(bool allow_dotprod = true);

// Fast paths when the first operand is guaranteed in [-127, 127] (as produced by quantize()).
// Second operand may still span the full int8_t range [-128, 127].
Dot select_dot_q127(bool allow_dotprod = true);
Dot4 select_dot4_q127(bool allow_dotprod = true);

using DotBatch = void (*)(const std::int8_t* a, const std::int8_t* const* ptrs,
                          const float* norms, std::size_t count, std::size_t dim,
                          float qnorm, float* out_sims);
void dot_batch_scalar(const std::int8_t* a, const std::int8_t* const* ptrs,
                      const float* norms, std::size_t count, std::size_t dim,
                      float qnorm, float* out_sims);
DotBatch select_dot_batch_q127(bool allow_dotprod = true);

using Crc32c = std::uint32_t (*)(std::string_view);
std::uint32_t crc32c_table(std::string_view bytes);
Crc32c select_crc32c();

using PositiveHits = void (*)(std::span<const float>, std::vector<Hit>&);
void positive_hits_scalar(std::span<const float> scores, std::vector<Hit>& hits);
PositiveHits select_positive_hits();

}  // namespace teresis::kernels
