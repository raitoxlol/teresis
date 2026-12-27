// Blood 0.0.19 generic builds use software CRC32C on x86-64. Keep optional
// instructions inside this function. Other CPUs use std.hash.crc32c.
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if defined(__x86_64__)
#include <nmmintrin.h>
__attribute__((target("sse4.2")))
static uint32_t crc_words(const unsigned char *p, size_t n) {
    uint64_t sum = UINT32_MAX;
    while (n >= 8) {
        uint64_t word;
        memcpy(&word, p, sizeof word);
        sum = _mm_crc32_u64(sum, word);
        n -= 8;
        p += 8;
    }
    while (n--) sum = _mm_crc32_u8((uint32_t)sum, *p++);
    return ~(uint32_t)sum;
}
#endif

// Return a value above UINT32_MAX to request the portable fallback.
uint64_t teresis_image_crc(const unsigned char *p, size_t n) {
#if defined(__x86_64__)
    if (__builtin_cpu_supports("sse4.2")) return crc_words(p, n);
#endif
    return UINT64_MAX;
}
