#include "engine.h"
#include "trigrams.h"
#include "kernels.h"
#include "agent/ranking.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <cerrno>
#include <cmath>
#include <condition_variable>
#include <cstdlib>
#include <cstring>
#include <cwctype>
#include <filesystem>
#include <type_traits>
#include <limits>
#include <locale.h>
#if defined(__x86_64__)
#include <immintrin.h>
#elif defined(__aarch64__)
#include <arm_acle.h>
#include <arm_neon.h>
#if defined(__linux__)
#include <asm/hwcap.h>
#include <sys/auxv.h>
#elif defined(__APPLE__)
#include <sys/sysctl.h>
#endif
#endif
#include <map>
#include <mutex>
#include <optional>
#include <queue>
#include <regex>
#include <set>
#include <shared_mutex>
#include <span>
#include <stdexcept>
#include <string_view>
#include <system_error>
#include <thread>
#include <future>
#include <unordered_map>
#include <unordered_set>

#include <fcntl.h>
#include <pthread.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace teresis {
namespace {

constexpr std::string_view legacy_magic = "TERESIS1";
constexpr std::string_view magic = "TERESIS2";
constexpr std::string_view commit = "TRSCMIT1";
constexpr std::string_view snapshot_magic = "TRSIDX01";
constexpr std::string_view snapshot_commit = "TRSEND01";
constexpr std::size_t snapshot_header = 32;
constexpr std::size_t snapshot_footer = sizeof(std::uint64_t) + snapshot_commit.size();
constexpr std::size_t max_payload = 64 * 1024 * 1024;
constexpr std::size_t max_dimension = 16384;
constexpr std::size_t max_vectors = 256;
constexpr std::size_t legacy_header = 2 * sizeof(std::uint32_t);
constexpr std::size_t checked_header = legacy_header + sizeof(std::uint32_t);
constexpr std::size_t payload_header = 5 * sizeof(std::uint32_t) + sizeof(Id);
constexpr std::uint32_t has_session = 1u << 31;

[[noreturn]] void io_error(const char* operation) {
    throw std::system_error(errno, std::generic_category(), operation);
}

[[noreturn]] void corrupt() {
    throw std::runtime_error("invalid committed .teresis record");
}

struct File {
    int fd = -1;
    File() = default;
    explicit File(int descriptor) : fd(descriptor) {
        if (fd < 0) io_error("open");
    }
    ~File() { if (fd >= 0) close(fd); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
};

struct Mapping {
    const char* data = nullptr;
    std::size_t capacity = 0;
    ~Mapping() { reset(); }
    void reset() {
        if (data) munmap(const_cast<char*>(data), capacity);
        data = nullptr;
        capacity = 0;
    }

    void grow(int fd, std::size_t required) {
        if (required <= capacity) return;
        const auto next = std::max(required, capacity ? capacity * 2 : std::size_t{65536});
        void* ptr = mmap(nullptr, next, PROT_READ, MAP_SHARED, fd, 0);
        if (ptr == MAP_FAILED) io_error("mmap");
        if (data) munmap(const_cast<char*>(data), capacity);
        data = static_cast<const char*>(ptr);
        capacity = next;
    }
};

void flush(int fd, bool directory = false) {
    for (;;) {
#if defined(__APPLE__)
        // Darwin's fsync alone does not request a device cache flush.
        const int result = directory ? fsync(fd) : fcntl(fd, F_FULLFSYNC);
        const auto operation = directory ? "fsync directory" : "F_FULLFSYNC";
#else
        const int result = directory ? fsync(fd) : fdatasync(fd);
        const auto operation = directory ? "fsync directory" : "fdatasync";
#endif
        if (result == 0) return;
        if (errno != EINTR) io_error(operation);
    }
}

bool lock_file(int fd, int operation) {
    while (flock(fd, operation) < 0) {
        if (errno == EINTR) continue;
        if (errno == EWOULDBLOCK || errno == EAGAIN) return false;
        io_error("lock .teresis");
    }
    return true;
}

void write_at(int fd, std::string_view bytes, std::size_t offset) {
    while (!bytes.empty()) {
        const auto n = pwrite(fd, bytes.data(), bytes.size(), static_cast<off_t>(offset));
        if (n < 0) {
            if (errno == EINTR) continue;
            io_error("pwrite");
        }
        if (n == 0) throw std::runtime_error("short .teresis write");
        bytes.remove_prefix(n);
        offset += n;
    }
}

template <typename T>
inline void put(std::string& out, T value) {
    if constexpr (std::endian::native == std::endian::little) {
        char buf[sizeof(T)];
        std::memcpy(buf, &value, sizeof(T));
        out.append(buf, sizeof(T));
    } else {
        for (std::size_t i = 0; i < sizeof(T); ++i) {
            out.push_back(static_cast<char>(value & 255));
            value >>= 8;
        }
    }
}

template <typename T>
inline void patch(std::string& out, std::size_t offset, T value) {
    if constexpr (std::endian::native == std::endian::little) {
        std::memcpy(out.data() + offset, &value, sizeof(T));
    } else {
        for (std::size_t i = 0; i < sizeof(T); ++i) {
            out[offset + i] = static_cast<char>(value & 255);
            value >>= 8;
        }
    }
}

template <typename T>
inline T read_le(const char* ptr) {
    T value = 0;
    if constexpr (std::endian::native == std::endian::little) {
        std::memcpy(&value, ptr, sizeof(T));
    } else {
        for (std::size_t i = 0; i < sizeof(T); ++i) {
            value |= static_cast<T>(static_cast<unsigned char>(ptr[i])) << (8 * i);
        }
    }
    return value;
}

struct Reader {
    std::string_view rest;
    std::string_view take(std::size_t n) {
        if (n > rest.size()) corrupt();
        const auto result = rest.substr(0, n);
        rest.remove_prefix(n);
        return result;
    }
    template <typename T>
    T number() {
        const auto bytes = take(sizeof(T));
        return read_le<T>(bytes.data());
    }
};

template <std::uint32_t Polynomial = 0xEDB88320u>
std::uint32_t checksum(std::string_view bytes) {
    static constexpr auto tables = [] {
        std::array<std::array<std::uint32_t, 256>, 8> result{};
        for (std::uint32_t i = 0; i < 256; ++i) {
            auto x = i;
            for (int bit = 0; bit < 8; ++bit) x = (x >> 1) ^ (Polynomial & (0u - (x & 1)));
            result[0][i] = x;
        }
        for (std::size_t t = 1; t < 8; ++t) {
            for (std::uint32_t i = 0; i < 256; ++i) {
                const auto prev = result[t - 1][i];
                result[t][i] = result[0][prev & 255u] ^ (prev >> 8);
            }
        }
        return result;
    }();
    std::uint32_t crc = ~0u;
    const auto* p = bytes.data();
    std::size_t n = bytes.size();
    while (n >= 8) {
        const auto lo = read_le<std::uint32_t>(p) ^ crc;
        const auto hi = read_le<std::uint32_t>(p + 4);
        crc = tables[7][lo & 255u] ^
              tables[6][(lo >> 8) & 255u] ^
              tables[5][(lo >> 16) & 255u] ^
              tables[4][lo >> 24] ^
              tables[3][hi & 255u] ^
              tables[2][(hi >> 8) & 255u] ^
              tables[1][(hi >> 16) & 255u] ^
              tables[0][hi >> 24];
        p += 8;
        n -= 8;
    }
    while (n--) {
        crc = tables[0][(crc ^ static_cast<unsigned char>(*p++)) & 255u] ^ (crc >> 8);
    }
    return ~crc;
}

}  // namespace

namespace kernels {
namespace {

#if defined(__x86_64__) || defined(__aarch64__)
constexpr std::uint32_t gf2_matrix_times(const std::array<std::uint32_t, 32>& mat, std::uint32_t vec) {
    std::uint32_t sum = 0;
    for (std::size_t i = 0; vec; ++i, vec >>= 1) {
        if (vec & 1u) sum ^= mat[i];
    }
    return sum;
}

constexpr std::array<std::uint32_t, 32> gf2_matrix_square(const std::array<std::uint32_t, 32>& mat) {
    std::array<std::uint32_t, 32> out{};
    for (std::size_t i = 0; i < 32; ++i) out[i] = gf2_matrix_times(mat, mat[i]);
    return out;
}

constexpr std::array<std::array<std::uint32_t, 256>, 4> make_crc32c_shift_table(std::size_t zero_bytes) {
    std::array<std::uint32_t, 32> odd{};
    odd[0] = 0x82F63B78u;
    for (std::size_t i = 1; i < 32; ++i) odd[i] = std::uint32_t{1} << (i - 1);
    auto even = gf2_matrix_square(odd);  // 2 bits
    odd = gf2_matrix_square(even);       // 4 bits
    even = gf2_matrix_square(odd);       // 8 bits = 1 byte
    std::array<std::uint32_t, 32> basis{};
    for (std::size_t i = 0; i < 32; ++i) basis[i] = std::uint32_t{1} << i;
    auto power = even;
    for (std::size_t k = zero_bytes; k; k >>= 1) {
        if (k & 1u) {
            for (std::size_t i = 0; i < 32; ++i) basis[i] = gf2_matrix_times(power, basis[i]);
        }
        power = gf2_matrix_square(power);
    }
    std::array<std::array<std::uint32_t, 256>, 4> table{};
    for (std::size_t lane = 0; lane < 4; ++lane) {
        for (std::uint32_t v = 0; v < 256; ++v) {
            std::uint32_t acc = 0;
            for (std::size_t bit = 0; bit < 8; ++bit) {
                if (v & (1u << bit)) acc ^= basis[lane * 8 + bit];
            }
            table[lane][v] = acc;
        }
    }
    return table;
}

constexpr std::size_t kCrcStride = 1024;
constexpr auto kCrcShift1K = make_crc32c_shift_table(kCrcStride);
constexpr auto kCrcShift2K = make_crc32c_shift_table(kCrcStride * 2);

inline std::uint32_t crc32c_shift(const std::array<std::array<std::uint32_t, 256>, 4>& table, std::uint32_t crc) {
    return table[0][crc & 255u] ^
           table[1][(crc >> 8) & 255u] ^
           table[2][(crc >> 16) & 255u] ^
           table[3][crc >> 24];
}
#endif

#if defined(__x86_64__)
[[gnu::target("sse4.2")]]
std::uint32_t crc32c_hardware(std::string_view bytes) {
    std::uint64_t crc = ~0u;
    const auto* p = bytes.data();
    std::size_t n = bytes.size();
    while (n >= kCrcStride * 3) {
        std::uint64_t c0 = crc;
        std::uint64_t c1 = 0;
        std::uint64_t c2 = 0;
        const auto* p0 = p;
        const auto* p1 = p + kCrcStride;
        const auto* p2 = p + kCrcStride * 2;
        for (std::size_t i = 0; i < kCrcStride; i += 8) {
            std::uint64_t w0, w1, w2;
            std::memcpy(&w0, p0 + i, 8);
            std::memcpy(&w1, p1 + i, 8);
            std::memcpy(&w2, p2 + i, 8);
            c0 = _mm_crc32_u64(c0, w0);
            c1 = _mm_crc32_u64(c1, w1);
            c2 = _mm_crc32_u64(c2, w2);
        }
        crc = crc32c_shift(kCrcShift2K, static_cast<std::uint32_t>(c0)) ^
              crc32c_shift(kCrcShift1K, static_cast<std::uint32_t>(c1)) ^
              static_cast<std::uint32_t>(c2);
        p += kCrcStride * 3;
        n -= kCrcStride * 3;
    }
    while (n >= sizeof(std::uint64_t)) {
        std::uint64_t word;
        std::memcpy(&word, p, sizeof(word));
        crc = _mm_crc32_u64(crc, word);
        p += sizeof(word);
        n -= sizeof(word);
    }
    while (n--) crc = _mm_crc32_u8(static_cast<std::uint32_t>(crc), static_cast<unsigned char>(*p++));
    return ~static_cast<std::uint32_t>(crc);
}

[[gnu::target("avx2")]]
inline int hsum_epi32_avx2(__m256i sums) {
    auto sum = _mm_add_epi32(_mm256_castsi256_si128(sums), _mm256_extracti128_si256(sums, 1));
    sum = _mm_add_epi32(sum, _mm_srli_si128(sum, 8));
    sum = _mm_add_epi32(sum, _mm_srli_si128(sum, 4));
    return _mm_cvtsi128_si32(sum);
}

[[gnu::target("avx2")]]
int dot_avx2(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto s0 = _mm256_setzero_si256();
    auto s1 = _mm256_setzero_si256();
    auto s2 = _mm256_setzero_si256();
    auto s3 = _mm256_setzero_si256();
    while (n >= 64) {
        // Widen both operands before madd: no unsigned bias or int16 saturation.
        const auto x0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a)));
        const auto y0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b)));
        const auto x1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a + 16)));
        const auto y1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b + 16)));
        const auto x2 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a + 32)));
        const auto y2 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b + 32)));
        const auto x3 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a + 48)));
        const auto y3 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b + 48)));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(x0, y0));
        s1 = _mm256_add_epi32(s1, _mm256_madd_epi16(x1, y1));
        s2 = _mm256_add_epi32(s2, _mm256_madd_epi16(x2, y2));
        s3 = _mm256_add_epi32(s3, _mm256_madd_epi16(x3, y3));
        a += 64;
        b += 64;
        n -= 64;
    }
    s0 = _mm256_add_epi32(_mm256_add_epi32(s0, s1), _mm256_add_epi32(s2, s3));
    while (n >= 16) {
        const auto x = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a)));
        const auto y = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b)));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(x, y));
        a += 16;
        b += 16;
        n -= 16;
    }
    return hsum_epi32_avx2(s0) + dot_scalar(a, b, n);
}

[[gnu::target("avx2")]]
void dot4_avx2(const std::int8_t* a,
               const std::int8_t* b0, const std::int8_t* b1,
               const std::int8_t* b2, const std::int8_t* b3,
               std::size_t n, int out[4]) {
    auto s0 = _mm256_setzero_si256();
    auto s1 = _mm256_setzero_si256();
    auto s2 = _mm256_setzero_si256();
    auto s3 = _mm256_setzero_si256();
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const auto x = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a + i)));
        const auto y0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b0 + i)));
        const auto y1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b1 + i)));
        const auto y2 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b2 + i)));
        const auto y3 = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b3 + i)));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(x, y0));
        s1 = _mm256_add_epi32(s1, _mm256_madd_epi16(x, y1));
        s2 = _mm256_add_epi32(s2, _mm256_madd_epi16(x, y2));
        s3 = _mm256_add_epi32(s3, _mm256_madd_epi16(x, y3));
    }
    int tail[4]{};
    if (i < n) dot4_scalar(a + i, b0 + i, b1 + i, b2 + i, b3 + i, n - i, tail);
    out[0] = hsum_epi32_avx2(s0) + tail[0];
    out[1] = hsum_epi32_avx2(s1) + tail[1];
    out[2] = hsum_epi32_avx2(s2) + tail[2];
    out[3] = hsum_epi32_avx2(s3) + tail[3];
}

// Requires a[i] in [-127, 127]; b[i] may be any int8_t in [-128, 127].
// |pair sum| <= 2 * 128 * 127 = 32,512 < 32,767 so vpmaddubsw never saturates.
[[gnu::target("avx2")]]
int dot_avx2_q127(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    const auto ones = _mm256_set1_epi16(1);
    auto s0 = _mm256_setzero_si256();
    auto s1 = _mm256_setzero_si256();
    while (n >= 64) {
        const auto va0 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(a));
        const auto vb0 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b));
        const auto va1 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(a + 32));
        const auto vb1 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b + 32));
        const auto p0 = _mm256_maddubs_epi16(_mm256_abs_epi8(vb0), _mm256_sign_epi8(va0, vb0));
        const auto p1 = _mm256_maddubs_epi16(_mm256_abs_epi8(vb1), _mm256_sign_epi8(va1, vb1));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(p0, ones));
        s1 = _mm256_add_epi32(s1, _mm256_madd_epi16(p1, ones));
        a += 64;
        b += 64;
        n -= 64;
    }
    while (n >= 32) {
        const auto va = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(a));
        const auto vb = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b));
        const auto p = _mm256_maddubs_epi16(_mm256_abs_epi8(vb), _mm256_sign_epi8(va, vb));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(p, ones));
        a += 32;
        b += 32;
        n -= 32;
    }
    return hsum_epi32_avx2(_mm256_add_epi32(s0, s1)) + dot_avx2(a, b, n);
}

[[gnu::target("avx2")]]
void dot4_avx2_q127(const std::int8_t* a,
                    const std::int8_t* b0, const std::int8_t* b1,
                    const std::int8_t* b2, const std::int8_t* b3,
                    std::size_t n, int out[4]) {
    const auto ones = _mm256_set1_epi16(1);
    auto s0 = _mm256_setzero_si256();
    auto s1 = _mm256_setzero_si256();
    auto s2 = _mm256_setzero_si256();
    auto s3 = _mm256_setzero_si256();
    std::size_t i = 0;
    for (; i + 32 <= n; i += 32) {
        const auto va = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(a + i));
        const auto vb0 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b0 + i));
        const auto vb1 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b1 + i));
        const auto vb2 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b2 + i));
        const auto vb3 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b3 + i));
        s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(_mm256_maddubs_epi16(_mm256_abs_epi8(vb0), _mm256_sign_epi8(va, vb0)), ones));
        s1 = _mm256_add_epi32(s1, _mm256_madd_epi16(_mm256_maddubs_epi16(_mm256_abs_epi8(vb1), _mm256_sign_epi8(va, vb1)), ones));
        s2 = _mm256_add_epi32(s2, _mm256_madd_epi16(_mm256_maddubs_epi16(_mm256_abs_epi8(vb2), _mm256_sign_epi8(va, vb2)), ones));
        s3 = _mm256_add_epi32(s3, _mm256_madd_epi16(_mm256_maddubs_epi16(_mm256_abs_epi8(vb3), _mm256_sign_epi8(va, vb3)), ones));
    }
    int tail[4]{};
    if (i < n) dot4_scalar(a + i, b0 + i, b1 + i, b2 + i, b3 + i, n - i, tail);
    out[0] = hsum_epi32_avx2(s0) + tail[0];
    out[1] = hsum_epi32_avx2(s1) + tail[1];
    out[2] = hsum_epi32_avx2(s2) + tail[2];
    out[3] = hsum_epi32_avx2(s3) + tail[3];
}

[[gnu::target("avx2")]]
void dot_batch_avx2_q127(const std::int8_t* a, const std::int8_t* const* ptrs,
                         const float* norms, std::size_t count, std::size_t dim,
                         float qnorm, float* out_sims) {
    const auto ones = _mm256_set1_epi16(1);
    for (std::size_t k = 0; k < count; ++k) {
        if (k + 4 < count) {
            const char* p = reinterpret_cast<const char*>(ptrs[k + 4]);
            __builtin_prefetch(p, 0, 0);
            if (dim > 128) __builtin_prefetch(p + 128, 0, 0);
            if (dim > 256) __builtin_prefetch(p + 256, 0, 0);
        }
        const auto* b = ptrs[k];
        const auto* ap = a;
        std::size_t n = dim;
        auto s0 = _mm256_setzero_si256();
        auto s1 = _mm256_setzero_si256();
        while (n >= 64) {
            const auto va0 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(ap));
            const auto vb0 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b));
            const auto va1 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(ap + 32));
            const auto vb1 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b + 32));
            const auto p0 = _mm256_maddubs_epi16(_mm256_abs_epi8(vb0), _mm256_sign_epi8(va0, vb0));
            const auto p1 = _mm256_maddubs_epi16(_mm256_abs_epi8(vb1), _mm256_sign_epi8(va1, vb1));
            s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(p0, ones));
            s1 = _mm256_add_epi32(s1, _mm256_madd_epi16(p1, ones));
            ap += 64;
            b += 64;
            n -= 64;
        }
        while (n >= 32) {
            const auto va = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(ap));
            const auto vb = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(b));
            const auto p = _mm256_maddubs_epi16(_mm256_abs_epi8(vb), _mm256_sign_epi8(va, vb));
            s0 = _mm256_add_epi32(s0, _mm256_madd_epi16(p, ones));
            ap += 32;
            b += 32;
            n -= 32;
        }
        int dot = hsum_epi32_avx2(_mm256_add_epi32(s0, s1));
        if (n) dot += dot_scalar(ap, b, n);
        out_sims[k] = std::clamp(static_cast<float>(dot) * qnorm * norms[k], -1.0f, 1.0f);
    }
}

[[gnu::target("avx2")]]
void positive_hits_avx2(std::span<const float> scores, std::vector<Hit>& hits) {
    std::size_t i = 1;  // id 0 is reserved.
    const auto zero = _mm256_setzero_ps();
    for (; i + 32 <= scores.size(); i += 32) {
        const auto m0 = static_cast<unsigned>(_mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(scores.data() + i), zero, _CMP_GT_OQ)));
        const auto m1 = static_cast<unsigned>(_mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(scores.data() + i + 8), zero, _CMP_GT_OQ)));
        const auto m2 = static_cast<unsigned>(_mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(scores.data() + i + 16), zero, _CMP_GT_OQ)));
        const auto m3 = static_cast<unsigned>(_mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(scores.data() + i + 24), zero, _CMP_GT_OQ)));
        std::uint32_t mask = m0 | (m1 << 8) | (m2 << 16) | (m3 << 24);
        for (; mask; mask &= mask - 1) {
            const auto id = i + std::countr_zero(mask);
            hits.push_back({id, scores[id]});
        }
    }
    for (; i + 8 <= scores.size(); i += 8) {
        const auto block = _mm256_loadu_ps(scores.data() + i);
        auto mask = static_cast<unsigned>(_mm256_movemask_ps(_mm256_cmp_ps(block, zero, _CMP_GT_OQ)));
        for (; mask; mask &= mask - 1) {
            const auto id = i + std::countr_zero(mask);
            hits.push_back({id, scores[id]});
        }
    }
    for (; i < scores.size(); ++i)
        if (scores[i] > 0) hits.push_back({i, scores[i]});
}
#elif defined(__aarch64__)
// Compile optional instructions only in these functions, never with a global -march.
#if defined(__clang__)
[[gnu::target("crc")]]
#else
[[gnu::target("+crc")]]
#endif
std::uint32_t crc32c_hardware(std::string_view bytes) {
    std::uint32_t crc = ~0u;
    const auto* p = bytes.data();
    std::size_t n = bytes.size();
    while (n >= kCrcStride * 3) {
        std::uint32_t c0 = crc;
        std::uint32_t c1 = 0;
        std::uint32_t c2 = 0;
        const auto* p0 = p;
        const auto* p1 = p + kCrcStride;
        const auto* p2 = p + kCrcStride * 2;
        for (std::size_t i = 0; i < kCrcStride; i += 8) {
            std::uint64_t w0, w1, w2;
            std::memcpy(&w0, p0 + i, 8);
            std::memcpy(&w1, p1 + i, 8);
            std::memcpy(&w2, p2 + i, 8);
            if constexpr (std::endian::native == std::endian::big) {
                w0 = __builtin_bswap64(w0);
                w1 = __builtin_bswap64(w1);
                w2 = __builtin_bswap64(w2);
            }
            c0 = __crc32cd(c0, w0);
            c1 = __crc32cd(c1, w1);
            c2 = __crc32cd(c2, w2);
        }
        crc = crc32c_shift(kCrcShift2K, c0) ^ crc32c_shift(kCrcShift1K, c1) ^ c2;
        p += kCrcStride * 3;
        n -= kCrcStride * 3;
    }
    while (n >= 8) {
        std::uint64_t word;
        std::memcpy(&word, p, sizeof(word));
        if constexpr (std::endian::native == std::endian::big) word = __builtin_bswap64(word);
        crc = __crc32cd(crc, word);
        p += 8;
        n -= 8;
    }
    if (n >= 4) {
        std::uint32_t word;
        std::memcpy(&word, p, sizeof(word));
        if constexpr (std::endian::native == std::endian::big) word = __builtin_bswap32(word);
        crc = __crc32cw(crc, word);
        p += 4;
        n -= 4;
    }
    while (n--) crc = __crc32cb(crc, static_cast<unsigned char>(*p++));
    return ~crc;
}

int dot_neon(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto s0 = vdupq_n_s32(0);
    auto s1 = vdupq_n_s32(0);
    auto s2 = vdupq_n_s32(0);
    auto s3 = vdupq_n_s32(0);
    while (n >= 64) {
        const auto x0 = vld1q_s8(a);
        const auto y0 = vld1q_s8(b);
        const auto x1 = vld1q_s8(a + 16);
        const auto y1 = vld1q_s8(b + 16);
        const auto x2 = vld1q_s8(a + 32);
        const auto y2 = vld1q_s8(b + 32);
        const auto x3 = vld1q_s8(a + 48);
        const auto y3 = vld1q_s8(b + 48);
        s0 = vpadalq_s16(s0, vmull_s8(vget_low_s8(x0), vget_low_s8(y0)));
        s0 = vpadalq_s16(s0, vmull_high_s8(x0, y0));
        s1 = vpadalq_s16(s1, vmull_s8(vget_low_s8(x1), vget_low_s8(y1)));
        s1 = vpadalq_s16(s1, vmull_high_s8(x1, y1));
        s2 = vpadalq_s16(s2, vmull_s8(vget_low_s8(x2), vget_low_s8(y2)));
        s2 = vpadalq_s16(s2, vmull_high_s8(x2, y2));
        s3 = vpadalq_s16(s3, vmull_s8(vget_low_s8(x3), vget_low_s8(y3)));
        s3 = vpadalq_s16(s3, vmull_high_s8(x3, y3));
        a += 64;
        b += 64;
        n -= 64;
    }
    auto sums = vaddq_s32(vaddq_s32(s0, s1), vaddq_s32(s2, s3));
    while (n >= 16) {
        const auto x = vld1q_s8(a);
        const auto y = vld1q_s8(b);
        sums = vpadalq_s16(sums, vmull_s8(vget_low_s8(x), vget_low_s8(y)));
        sums = vpadalq_s16(sums, vmull_high_s8(x, y));
        a += 16;
        b += 16;
        n -= 16;
    }
    return vaddvq_s32(sums) + dot_scalar(a, b, n);
}

void dot4_neon(const std::int8_t* a,
               const std::int8_t* b0, const std::int8_t* b1,
               const std::int8_t* b2, const std::int8_t* b3,
               std::size_t n, int out[4]) {
    auto s0 = vdupq_n_s32(0);
    auto s1 = vdupq_n_s32(0);
    auto s2 = vdupq_n_s32(0);
    auto s3 = vdupq_n_s32(0);
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const auto x = vld1q_s8(a + i);
        const auto xlo = vget_low_s8(x);
        const auto y0 = vld1q_s8(b0 + i);
        const auto y1 = vld1q_s8(b1 + i);
        const auto y2 = vld1q_s8(b2 + i);
        const auto y3 = vld1q_s8(b3 + i);
        s0 = vpadalq_s16(s0, vmull_s8(xlo, vget_low_s8(y0)));
        s0 = vpadalq_s16(s0, vmull_high_s8(x, y0));
        s1 = vpadalq_s16(s1, vmull_s8(xlo, vget_low_s8(y1)));
        s1 = vpadalq_s16(s1, vmull_high_s8(x, y1));
        s2 = vpadalq_s16(s2, vmull_s8(xlo, vget_low_s8(y2)));
        s2 = vpadalq_s16(s2, vmull_high_s8(x, y2));
        s3 = vpadalq_s16(s3, vmull_s8(xlo, vget_low_s8(y3)));
        s3 = vpadalq_s16(s3, vmull_high_s8(x, y3));
    }
    int tail[4]{};
    if (i < n) dot4_scalar(a + i, b0 + i, b1 + i, b2 + i, b3 + i, n - i, tail);
    out[0] = vaddvq_s32(s0) + tail[0];
    out[1] = vaddvq_s32(s1) + tail[1];
    out[2] = vaddvq_s32(s2) + tail[2];
    out[3] = vaddvq_s32(s3) + tail[3];
}

#if defined(__clang__)
[[gnu::target("dotprod")]]
#else
// GCC declares vdotq_s32 with this target in arm_neon.h.
[[gnu::target("arch=armv8.2-a+dotprod")]]
#endif
int dot_arm_dotprod(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto s0 = vdupq_n_s32(0);
    auto s1 = vdupq_n_s32(0);
    auto s2 = vdupq_n_s32(0);
    auto s3 = vdupq_n_s32(0);
    while (n >= 64) {
        s0 = vdotq_s32(s0, vld1q_s8(a), vld1q_s8(b));
        s1 = vdotq_s32(s1, vld1q_s8(a + 16), vld1q_s8(b + 16));
        s2 = vdotq_s32(s2, vld1q_s8(a + 32), vld1q_s8(b + 32));
        s3 = vdotq_s32(s3, vld1q_s8(a + 48), vld1q_s8(b + 48));
        a += 64;
        b += 64;
        n -= 64;
    }
    auto sums = vaddq_s32(vaddq_s32(s0, s1), vaddq_s32(s2, s3));
    while (n >= 16) {
        sums = vdotq_s32(sums, vld1q_s8(a), vld1q_s8(b));
        a += 16;
        b += 16;
        n -= 16;
    }
    return vaddvq_s32(sums) + dot_scalar(a, b, n);
}

#if defined(__clang__)
[[gnu::target("dotprod")]]
#else
[[gnu::target("arch=armv8.2-a+dotprod")]]
#endif
void dot4_arm_dotprod(const std::int8_t* a,
                      const std::int8_t* b0, const std::int8_t* b1,
                      const std::int8_t* b2, const std::int8_t* b3,
                      std::size_t n, int out[4]) {
    auto s0 = vdupq_n_s32(0);
    auto s1 = vdupq_n_s32(0);
    auto s2 = vdupq_n_s32(0);
    auto s3 = vdupq_n_s32(0);
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const auto x = vld1q_s8(a + i);
        s0 = vdotq_s32(s0, x, vld1q_s8(b0 + i));
        s1 = vdotq_s32(s1, x, vld1q_s8(b1 + i));
        s2 = vdotq_s32(s2, x, vld1q_s8(b2 + i));
        s3 = vdotq_s32(s3, x, vld1q_s8(b3 + i));
    }
    int tail[4]{};
    if (i < n) dot4_scalar(a + i, b0 + i, b1 + i, b2 + i, b3 + i, n - i, tail);
    out[0] = vaddvq_s32(s0) + tail[0];
    out[1] = vaddvq_s32(s1) + tail[1];
    out[2] = vaddvq_s32(s2) + tail[2];
    out[3] = vaddvq_s32(s3) + tail[3];
}

void dot_batch_neon(const std::int8_t* a, const std::int8_t* const* ptrs,
                    const float* norms, std::size_t count, std::size_t dim,
                    float qnorm, float* out_sims) {
    for (std::size_t k = 0; k < count; ++k) {
        if (k + 4 < count) {
            const char* p = reinterpret_cast<const char*>(ptrs[k + 4]);
            __builtin_prefetch(p, 0, 0);
            if (dim > 128) __builtin_prefetch(p + 128, 0, 0);
            if (dim > 256) __builtin_prefetch(p + 256, 0, 0);
        }
        const int dot = dot_neon(a, ptrs[k], dim);
        out_sims[k] = std::clamp(static_cast<float>(dot) * qnorm * norms[k], -1.0f, 1.0f);
    }
}

#if defined(__clang__)
[[gnu::target("dotprod")]]
#else
[[gnu::target("arch=armv8.2-a+dotprod")]]
#endif
void dot_batch_arm_dotprod(const std::int8_t* a, const std::int8_t* const* ptrs,
                           const float* norms, std::size_t count, std::size_t dim,
                           float qnorm, float* out_sims) {
    for (std::size_t k = 0; k < count; ++k) {
        if (k + 4 < count) {
            const char* p = reinterpret_cast<const char*>(ptrs[k + 4]);
            __builtin_prefetch(p, 0, 0);
            if (dim > 128) __builtin_prefetch(p + 128, 0, 0);
            if (dim > 256) __builtin_prefetch(p + 256, 0, 0);
        }
        const int dot = dot_arm_dotprod(a, ptrs[k], dim);
        out_sims[k] = std::clamp(static_cast<float>(dot) * qnorm * norms[k], -1.0f, 1.0f);
    }
}

void positive_hits_neon(std::span<const float> scores, std::vector<Hit>& hits) {
    std::size_t i = 1;
    const auto zero = vdupq_n_f32(0);
    const std::uint32_t bits[] = {1, 2, 4, 8};
    const auto bit_vec = vld1q_u32(bits);
    for (; i + 16 <= scores.size(); i += 16) {
        const auto c0 = vcgtq_f32(vld1q_f32(scores.data() + i), zero);
        const auto c1 = vcgtq_f32(vld1q_f32(scores.data() + i + 4), zero);
        const auto c2 = vcgtq_f32(vld1q_f32(scores.data() + i + 8), zero);
        const auto c3 = vcgtq_f32(vld1q_f32(scores.data() + i + 12), zero);
        const auto any = vorrq_u32(vorrq_u32(c0, c1), vorrq_u32(c2, c3));
        if (vmaxvq_u32(any) == 0) continue;
        std::uint32_t mask = vaddvq_u32(vandq_u32(c0, bit_vec)) |
                             (vaddvq_u32(vandq_u32(c1, bit_vec)) << 4) |
                             (vaddvq_u32(vandq_u32(c2, bit_vec)) << 8) |
                             (vaddvq_u32(vandq_u32(c3, bit_vec)) << 12);
        for (; mask; mask &= mask - 1) {
            const auto id = i + std::countr_zero(mask);
            hits.push_back({id, scores[id]});
        }
    }
    for (; i + 4 <= scores.size(); i += 4) {
        const auto block = vld1q_f32(scores.data() + i);
        auto mask = vaddvq_u32(vandq_u32(vcgtq_f32(block, zero), bit_vec));
        for (; mask; mask &= mask - 1) {
            const auto id = i + std::countr_zero(mask);
            hits.push_back({id, scores[id]});
        }
    }
    for (; i < scores.size(); ++i)
        if (scores[i] > 0) hits.push_back({i, scores[i]});
}

#if defined(__APPLE__)
bool arm_feature(const char* key) {
    int supported = 0;
    std::size_t size = sizeof(supported);
    return sysctlbyname(key, &supported, &size, nullptr, 0) == 0 && supported != 0;
}
#endif
#endif

}  // namespace

int dot_scalar(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    int sum = 0;
    for (std::size_t i = 0; i < n; ++i) sum += a[i] * b[i];
    return sum;
}

void dot4_scalar(const std::int8_t* a,
                 const std::int8_t* b0, const std::int8_t* b1,
                 const std::int8_t* b2, const std::int8_t* b3,
                 std::size_t n, int out[4]) {
    int s0 = 0, s1 = 0, s2 = 0, s3 = 0;
    for (std::size_t i = 0; i < n; ++i) {
        const int x = a[i];
        s0 += x * b0[i];
        s1 += x * b1[i];
        s2 += x * b2[i];
        s3 += x * b3[i];
    }
    out[0] = s0;
    out[1] = s1;
    out[2] = s2;
    out[3] = s3;
}

Dot select_dot(bool allow_dotprod) {
#if defined(__aarch64__)
    if (allow_dotprod) {
#if defined(__linux__) && defined(HWCAP_ASIMDDP)
        if (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) return dot_arm_dotprod;
#elif defined(__APPLE__)
        if (arm_feature("hw.optional.arm.FEAT_DotProd")) return dot_arm_dotprod;
#endif
    }
    return dot_neon;  // Advanced SIMD is baseline on our AArch64 targets.
#else
    (void)allow_dotprod;
#if defined(__x86_64__)
    if (__builtin_cpu_supports("avx2")) return dot_avx2;
#endif
    return dot_scalar;
#endif
}

Dot4 select_dot4(bool allow_dotprod) {
#if defined(__aarch64__)
    if (allow_dotprod) {
#if defined(__linux__) && defined(HWCAP_ASIMDDP)
        if (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) return dot4_arm_dotprod;
#elif defined(__APPLE__)
        if (arm_feature("hw.optional.arm.FEAT_DotProd")) return dot4_arm_dotprod;
#endif
    }
    return dot4_neon;
#else
    (void)allow_dotprod;
#if defined(__x86_64__)
    if (__builtin_cpu_supports("avx2")) return dot4_avx2;
#endif
    return dot4_scalar;
#endif
}

Dot select_dot_q127(bool allow_dotprod) {
#if defined(__x86_64__)
    (void)allow_dotprod;
    if (__builtin_cpu_supports("avx2")) return dot_avx2_q127;
    return dot_scalar;
#else
    return select_dot(allow_dotprod);
#endif
}

Dot4 select_dot4_q127(bool allow_dotprod) {
#if defined(__x86_64__)
    (void)allow_dotprod;
    if (__builtin_cpu_supports("avx2")) return dot4_avx2_q127;
    return dot4_scalar;
#else
    return select_dot4(allow_dotprod);
#endif
}

void dot_batch_scalar(const std::int8_t* a, const std::int8_t* const* ptrs,
                      const float* norms, std::size_t count, std::size_t dim,
                      float qnorm, float* out_sims) {
    for (std::size_t k = 0; k < count; ++k) {
        const int dot = dot_scalar(a, ptrs[k], dim);
        out_sims[k] = std::clamp(static_cast<float>(dot) * qnorm * norms[k], -1.0f, 1.0f);
    }
}

DotBatch select_dot_batch_q127(bool allow_dotprod) {
#if defined(__aarch64__)
    if (allow_dotprod) {
#if defined(__linux__) && defined(HWCAP_ASIMDDP)
        if (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) return dot_batch_arm_dotprod;
#elif defined(__APPLE__)
        if (arm_feature("hw.optional.arm.FEAT_DotProd")) return dot_batch_arm_dotprod;
#endif
    }
    return dot_batch_neon;
#else
    (void)allow_dotprod;
#if defined(__x86_64__)
    if (__builtin_cpu_supports("avx2")) return dot_batch_avx2_q127;
#endif
    return dot_batch_scalar;
#endif
}

PositiveHits select_positive_hits() {
#if defined(__aarch64__)
    return positive_hits_neon;
#elif defined(__x86_64__)
    if (__builtin_cpu_supports("avx2")) return positive_hits_avx2;
#endif
    return positive_hits_scalar;
}

void positive_hits_scalar(std::span<const float> scores, std::vector<Hit>& hits) {
    for (std::size_t id = 1; id < scores.size(); ++id)
        if (scores[id] > 0) hits.push_back({id, scores[id]});
}

std::uint32_t crc32c_table(std::string_view bytes) { return checksum<0x82F63B78u>(bytes); }

Crc32c select_crc32c() {
#if defined(__x86_64__)
    if (__builtin_cpu_supports("sse4.2")) return crc32c_hardware;
#elif defined(__aarch64__) && defined(__linux__)
    if (getauxval(AT_HWCAP) & HWCAP_CRC32) return crc32c_hardware;
#elif defined(__aarch64__) && defined(__APPLE__)
    if (arm_feature("hw.optional.armv8_crc32")) return crc32c_hardware;
#endif
    return crc32c_table;
}
}  // namespace kernels

namespace {
std::uint32_t snapshot_checksum(std::string_view bytes) {
    static const auto crc = kernels::select_crc32c();
    return crc(bytes);
}

// The index and log have independent checksums. Overlap large scans without
// sharing worker state across opens or forks. Allow deferred execution when
// thread resources are exhausted; small indexes never need a worker.
static auto index_checksum(std::string_view index) {
    const auto policy = index.size() >= 1024 * 1024
        ? std::launch::async | std::launch::deferred : std::launch::deferred;
    return std::async(policy, snapshot_checksum, index);
}

kernels::Dot dot_product() {
    static const auto dot = kernels::select_dot();
    return dot;
}

std::size_t payload_extent(std::string_view bytes) {
    if (bytes.size() < payload_header) return 0;
    Reader body{bytes};
    const auto text = body.number<std::uint32_t>();
    const auto key_field = body.number<std::uint32_t>();
    const auto count = body.number<std::uint32_t>();
    const auto dim = body.number<std::uint32_t>();
    const auto links = body.number<std::uint32_t>();
    if (!text || count > max_vectors || dim > max_dimension || (!count != !dim)) return 0;
    std::uint32_t session = 0;
    if (key_field & has_session) {
        if (bytes.size() < payload_header + sizeof(session)) return 0;
        body.number<Id>();
        session = body.number<std::uint32_t>();
    }
    const auto size = payload_header + std::uint64_t{text} + (key_field & ~has_session) + count * dim +
                      (key_field & has_session ? sizeof(session) + std::uint64_t{session} : 0) +
                      std::uint64_t{links} * (sizeof(Id) + sizeof(std::uint32_t));
    return size <= max_payload ? size : 0;
}

bool valid_header(std::string_view bytes, std::size_t frame_header) {
    if (bytes.size() < frame_header) return false;
    if (frame_header == legacy_header) return true;
    Reader crc{bytes.substr(legacy_header, sizeof(std::uint32_t))};
    return checksum(bytes.substr(0, legacy_header)) == crc.number<std::uint32_t>();
}

bool committed_frame(std::string_view bytes, std::size_t frame_header) {
    if (bytes.size() < frame_header + payload_header + 1 + commit.size() ||
        !valid_header(bytes, frame_header)) return false;
    Reader header{bytes.substr(0, legacy_header)};
    const auto size = header.number<std::uint32_t>();
    const auto crc = header.number<std::uint32_t>();
    const auto body = bytes.substr(frame_header);
    return size && size == payload_extent(body) && body.size() >= size + commit.size() &&
           body.substr(size).starts_with(commit) && checksum(body.substr(0, size)) == crc;
}

bool incomplete_tail(std::string_view bytes, std::size_t frame_header) {
    const auto minimum_frame = frame_header + payload_header + 1 + commit.size();
    if (bytes.size() < minimum_frame) return true;
    Reader header{bytes.substr(0, legacy_header)};
    const auto declared = header.number<std::uint32_t>();
    const auto crc = header.number<std::uint32_t>();
    const auto payload = bytes.substr(frame_header);
    const auto size = payload_extent(payload);
    if (!size) return false;
    const auto trusted = valid_header(bytes, frame_header);
    if (payload.size() < size) return trusted && declared == size;
    if (checksum(payload.substr(0, size)) != crc) return false;
    const auto extent = frame_header + size + commit.size();
    if (bytes.size() < extent) return trusted && declared == size;

    // Only a boundary recovered from the checksummed payload can point to a successor.
    if (committed_frame(bytes.substr(extent), frame_header)) corrupt();
    return false;
}

using Quantized = std::vector<std::int8_t>;

void quantize_into(std::span<const float> vector, std::string& out) {
    float scale = 0;
    for (float x : vector) {
        if (!std::isfinite(x)) throw std::invalid_argument("vector entries must be finite");
        scale = std::max(scale, std::abs(x));
    }
    if (scale == 0) throw std::invalid_argument("vectors must be nonzero");
    const auto base = out.size();
    out.resize(base + vector.size());
    char* dst = out.data() + base;
    for (std::size_t i = 0; i < vector.size(); ++i)
        dst[i] = static_cast<char>(static_cast<std::int8_t>(std::lround((vector[i] / scale) * 127)));
}

Quantized quantize(std::span<const float> vector) {
    float scale = 0;
    for (float x : vector) {
        if (!std::isfinite(x)) throw std::invalid_argument("vector entries must be finite");
        scale = std::max(scale, std::abs(x));
    }
    if (scale == 0) throw std::invalid_argument("vectors must be nonzero");
    Quantized result(vector.size());
    for (std::size_t i = 0; i < vector.size(); ++i)
        result[i] = static_cast<std::int8_t>(std::lround((vector[i] / scale) * 127));
    return result;
}

float inverse_norm(const std::int8_t* data, std::size_t dim) {
    const int norm = dot_product()(data, data, dim);
    if (!norm) corrupt();
    return 1.0f / std::sqrt(static_cast<float>(norm));
}

std::size_t validate_vectors(const Vectors& vectors, std::size_t expected) {
    if (vectors.empty()) return 0;
    const auto dim = vectors.front().size();
    if (!dim || dim > max_dimension || (expected && dim != expected) || vectors.size() > max_vectors)
        throw std::invalid_argument("invalid vector count or dimension");
    for (const auto& vector : vectors)
        if (vector.size() != dim) throw std::invalid_argument("inconsistent vector dimensions");
    return dim;
}

std::size_t validate_vector_view(VectorView vectors, std::size_t expected) {
    if (vectors.empty()) return 0;
    if (!vectors.data || !vectors.dim || vectors.dim > max_dimension ||
        (expected && vectors.dim != expected) || vectors.count > max_vectors)
        throw std::invalid_argument("invalid vector count or dimension");
    return vectors.dim;
}

bool evidence_type(Relation relation) {
    return relation == Relation::supports || relation == Relation::contradicts || relation == Relation::derives;
}

using namespace std::string_view_literals;

inline bool digit(char c) { return c >= '0' && c <= '9'; }

inline bool is_ascii_vowel(char c) {
    return c >= 'a' && c <= 'z' && ((0x00104111u >> (c - 'a')) & 1u) != 0;
}

int shape(std::string_view word, bool* has_vowel = nullptr, bool* cvc = nullptr) {
    unsigned tail = 0;
    bool consonant = false;
    bool previous_vowel = false;
    int m = 0;
    for (char c : word) {
        const bool vowel = is_ascii_vowel(c) || (c == 'y' && consonant);
        if (has_vowel && vowel) *has_vowel = true;
        if (previous_vowel && !vowel) ++m;
        previous_vowel = vowel;
        tail = ((tail << 1) | static_cast<unsigned>(vowel)) & 7;
        consonant = !vowel;
    }
    if (cvc) {
        const char back = word.empty() ? '\0' : word.back();
        *cvc = word.size() >= 3 && tail == 2 && back != 'w' && back != 'x' && back != 'y';
    }
    return m;
}

using StemRule = std::pair<std::string_view, std::string_view>;

// Index rules by their final byte at compile time. A bucket is only a
// candidate set: still compare the full suffix and prefer the longest match.
template <std::size_t N>
struct SuffixRules {
    std::array<StemRule, N> rules{};
    std::array<std::uint32_t, 256> masks{};

    consteval SuffixRules(const StemRule (&input)[N]) {
        static_assert(N <= 32);
        for (std::size_t i = 0; i < N; ++i) {
            rules[i] = input[i];
            masks[static_cast<unsigned char>(input[i].first.back())] |= std::uint32_t{1} << i;
        }
    }

    StemRule match(std::string_view word) const {
        StemRule best;
        if (word.empty()) return best;
        auto candidates = masks[static_cast<unsigned char>(word.back())];
        while (candidates) {
            const auto& rule = rules[std::countr_zero(candidates)];
            if (rule.first.size() > best.first.size() && word.size() > rule.first.size() &&
                word.ends_with(rule.first)) best = rule;
            candidates &= candidates - 1;
        }
        return best;
    }
};

std::string porter(std::string w) {
    if (w.size() < 3 || w.size() > 64 || digit(w.back())) return w;
    if ((w.size() > 4 && w.ends_with("sses")) || (w.size() > 3 && w.ends_with("ies")))
        w.resize(w.size() - 2);
    else if (w.ends_with('s') && !w.ends_with("ss")) w.pop_back();
    auto stem = [&](std::size_t n) { return std::string_view(w).substr(0, w.size() - n); };
    if (w.ends_with("eed") && w.size() > 3) {
        if (shape(stem(3)) > 0) w.pop_back();
    } else {
        for (auto suffix : {"ed"sv, "ing"sv}) {
            if (!w.ends_with(suffix)) continue;
            bool vowel = false;
            shape(stem(suffix.size()), &vowel);
            if (!vowel) continue;
            w.resize(w.size() - suffix.size());
            if (w.ends_with("at") || w.ends_with("bl") || w.ends_with("iz")) w += 'e';
            else if (w.size() > 1 && w.back() == w[w.size() - 2] &&
                     !is_ascii_vowel(w.back()) && w.back() != 'l' && w.back() != 's' && w.back() != 'z') w.pop_back();
            else {
                bool cvc = false;
                if (shape(w, nullptr, &cvc) == 1 && cvc) w += 'e';
            }
            break;
        }
    }
    if (w.ends_with('y')) {
        bool vowel = false;
        shape(stem(1), &vowel);
        if (vowel) w.back() = 'i';
    }
    static constexpr StemRule step2[] = {
        {"ational","ate"}, {"tional","tion"}, {"enci","ence"}, {"anci","ance"}, {"izer","ize"},
        {"logi","log"}, {"bli","ble"}, {"alli","al"}, {"entli","ent"}, {"eli","e"}, {"ousli","ous"},
        {"ization","ize"}, {"ation","ate"}, {"ator","ate"}, {"alism","al"}, {"iveness","ive"},
        {"fulness","ful"}, {"ousness","ous"}, {"aliti","al"}, {"iviti","ive"}, {"biliti","ble"},
    };
    static constexpr StemRule step3[] = {
        {"icate","ic"}, {"ative",""}, {"alize","al"}, {"iciti","ic"}, {"ical","ic"}, {"ful",""}, {"ness",""},
    };
    static constexpr StemRule step4[] = {
        {"al",""}, {"ance",""}, {"ence",""}, {"er",""}, {"ic",""}, {"able",""}, {"ible",""},
        {"ant",""}, {"ement",""}, {"ment",""}, {"ent",""}, {"ion",""}, {"ou",""}, {"ism",""},
        {"ate",""}, {"iti",""}, {"ous",""}, {"ive",""}, {"ize",""},
    };
    static constexpr SuffixRules second(step2);
    static constexpr SuffixRules third(step3);
    static constexpr SuffixRules fourth(step4);
    const auto apply = [&](StemRule rule) {
        if (!rule.first.empty() && shape(stem(rule.first.size())) > 0)
            w.replace(w.size() - rule.first.size(), rule.first.size(), rule.second);
    };
    apply(second.match(w));
    apply(third.match(w));
    const auto best = fourth.match(w).first;
    if (!best.empty()) {
        const auto base = stem(best.size());
        if (shape(base) > 1 && (best != "ion" || base.ends_with('s') || base.ends_with('t')))
            w.resize(base.size());
    }
    if (w.ends_with('e')) {
        bool cvc = false;
        const int m = shape(stem(1), nullptr, &cvc);
        if (m > 1 || (m == 1 && !cvc)) w.pop_back();
    }
    if (w.ends_with("ll") && shape(stem(1)) > 1) w.pop_back();
    return w;
}

void utf8_append(std::string& out, std::uint32_t cp) {
    if (cp < 128) { out += static_cast<char>(cp); return; }
    const int n = cp < 0x800 ? 1 : cp < 0x10000 ? 2 : 3;
    out += static_cast<char>((0xFFu << (7 - n)) | (cp >> (6 * n)));
    for (int i = n - 1; i >= 0; --i) out += static_cast<char>(0x80 | ((cp >> (6 * i)) & 63));
}

constexpr std::array<unsigned char, 128> kAsciiLowerAlnum = [] {
    std::array<unsigned char, 128> t{};
    for (int c = '0'; c <= '9'; ++c) t[c] = static_cast<unsigned char>(c);
    for (int c = 'a'; c <= 'z'; ++c) t[c] = static_cast<unsigned char>(c);
    for (int c = 'A'; c <= 'Z'; ++c) t[c] = static_cast<unsigned char>(c + 32);
    return t;
}();

template <typename Emit>
void scan_words(std::string_view text, bool query, Emit&& emit_word) {
    static const auto locale = [] {
        const auto utf8 = newlocale(LC_CTYPE_MASK, "C.UTF-8", nullptr);
        return utf8 ? utf8 : newlocale(LC_CTYPE_MASK, "en_US.UTF-8", nullptr);
    }();
    static constexpr std::string_view latin = "aaaaaa\0ceeeeiiii\0nooooo\0\0uuuuy\0y"sv;
    std::string word;
    word.reserve(32);
    const char* start = text.data();
    auto emit = [&](const char* stop) {
        while (!word.empty() && (word.back() == '\'' || word.back() == '-' || word.back() == '.')) word.pop_back();
        if (!word.empty()) {
            if constexpr (std::is_invocable_v<Emit&, std::string&&, std::size_t, std::size_t>)
                emit_word(std::move(word), start - text.data(), stop - text.data());
            else emit_word(std::move(word));
        }
        word.clear();
    };
    const char* p = text.data();
    const char* end = p + text.size();
    while (p < end) {
        const char* unit = p;
        if (word.empty()) start = p;
        const unsigned char b = static_cast<unsigned char>(*p++);
        if (b < 128) {
            const unsigned char lo = kAsciiLowerAlnum[b];
            if (lo) {
                word.push_back(static_cast<char>(lo));
            } else if (query && (b == '_' || (!word.empty() && (b == '\'' || b == '-' || b == '.')))) {
                word.push_back(static_cast<char>(b));
            } else if (!word.empty()) {
                emit(unit);
            }
            continue;
        }
        std::uint32_t cp = b;
        int n = cp >= 0xc2 && cp <= 0xdf ? 1 : cp <= 0xef && cp >= 0xe0 ? 2 :
                cp <= 0xf4 && cp >= 0xf0 ? 3 : 0;
        cp &= n ? (1u << (6 - n)) - 1 : 0;
        for (; n; --n) {
            if (p >= end || (static_cast<unsigned char>(*p) & 0xc0) != 0x80) {
                cp = 0;
                break;
            }
            cp = (cp << 6) | (static_cast<unsigned char>(*p++) & 63);
        }
        if (cp == 0x2019) cp = '\'';
        if (cp >= 0xff01 && cp <= 0xff5e) cp -= 0xfee0;
        if (locale) cp = towlower_l(cp, locale);
        if (!query && cp >= 0xe0 && cp <= 0xff && latin[cp - 0xe0]) cp = latin[cp - 0xe0];
        if (!query && cp >= 0x300 && cp <= 0x36f && !word.empty()) continue;
        const bool alnum = locale && iswalnum_l(cp, locale);
        if (alnum || (query && (cp == '_' || (!word.empty() && (cp == '\'' || cp == '-' || cp == '.')))))
            utf8_append(word, cp);
        else if (!word.empty()) emit(unit);
    }
    if (!word.empty()) emit(end);
}

// Chinese and Japanese put no spaces between words, so a scanned word can be a
// whole sentence. Emit such runs as overlapping pairs of characters, and the
// rest of the word as it is. Splitting a piece again returns the same piece.
constexpr bool unspaced(std::uint32_t cp) {
    return (cp >= 0x3005 && cp <= 0x3007) || (cp >= 0x3040 && cp <= 0x30ff) || (cp >= 0x3400 && cp <= 0x4dbf) ||
           (cp >= 0x4e00 && cp <= 0x9fff) || (cp >= 0xf900 && cp <= 0xfaff) || (cp >= 0xff66 && cp <= 0xff9f) ||
           (cp >= 0x20000 && cp <= 0x323af);
}

bool lead_unspaced(std::string_view s) {
    const auto lead = static_cast<unsigned char>(s.empty() ? 0 : s[0]);
    const std::size_t n = lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : 0;
    if (!n || s.size() < n) return false;
    std::uint32_t cp = lead & (n == 4 ? 0x07u : 0x0fu);
    for (std::size_t i = 1; i < n; ++i) cp = (cp << 6) | (static_cast<unsigned char>(s[i]) & 0x3fu);
    return unspaced(cp);
}

template <typename Emit>
void split_unspaced(std::string&& word, Emit&& emit) {
    // Every character above starts with one of these bytes.
    if (std::none_of(word.begin(), word.end(), [](char c) { return static_cast<unsigned char>(c) >= 0xe3; })) {
        emit(std::move(word));
        return;
    }
    const auto next = [&](std::size_t at) {
        do ++at; while (at < word.size() && (static_cast<unsigned char>(word[at]) & 0xc0) == 0x80);
        return at;
    };
    const auto inside = [&](std::size_t at, std::size_t end) {
        return lead_unspaced(std::string_view(word).substr(at, end - at));
    };
    for (std::size_t at = 0; at < word.size();) {
        const auto start = at;
        auto end = next(at);
        const bool run = inside(at, end);
        std::size_t previous = start;
        bool paired = false;
        for (at = end; at < word.size(); at = end) {
            end = next(at);
            if (inside(at, end) != run) break;
            if (run) emit(word.substr(previous, end - previous));
            paired = run;
            previous = at;
        }
        if (!paired) emit(word.substr(start, at - start));
    }
}

std::vector<std::string> words(std::string_view text, bool query = false) {
    std::vector<std::string> result;
    result.reserve(std::min<std::size_t>(64, text.size() / 4 + 1));
    scan_words(text, query, [&](std::string&& w) { result.push_back(std::move(w)); });
    return result;
}

std::vector<std::string_view> sorted_word_list(std::string_view list) {
    std::vector<std::string_view> out;
    std::size_t i = 0;
    while (i < list.size()) {
        while (i < list.size() && list[i] == ' ') ++i;
        std::size_t j = i;
        while (j < list.size() && list[j] != ' ') ++j;
        if (j > i) out.push_back(list.substr(i, j - i));
        i = j;
    }
    std::sort(out.begin(), out.end());
    return out;
}

inline bool in_word_list(const std::vector<std::string_view>& sorted, std::string_view w) {
    return std::binary_search(sorted.begin(), sorted.end(), w);
}

bool is_framing_term(std::string_view term) {
    static const auto table = sorted_word_list(
        " recent late mention talk said told say tell ask happen wai activ particip partak thing exampl "sv);
    return in_word_list(table, term);
}

std::vector<std::string> query_words(std::string_view text, bool fallback = true) {
    static const auto stop = sorted_word_list(
        " a an and are as at be been but by can could did do does doing for from had has have having he her here hers"
        " him his how i if in into is it its itself just me my of on or our ours she should so some such than that"
        " the their them then there these they this those to too us was we were what when where which while who whom"
        " why will with would you your yours about after again all also am any because before being below between both"
        " down during each few further more most no nor not now off once only other out over own same under until up very "sv);
    static const auto contractions = sorted_word_list(
        " aren't can't couldn't didn't doesn't don't hadn't hasn't haven't he'd he'll he's i'd i'll i'm i've isn't"
        " it's let's mightn't mustn't shan't she'd she'll she's shouldn't that's there's they'd they'll they're"
        " they've wasn't we'd we'll we're we've weren't what's where's who's won't wouldn't you'd you'll you're you've "sv);
    auto raw = words(text, true);
    std::vector<std::string> terms;
    terms.reserve(raw.size());
    for (auto& word : raw) {
        if (in_word_list(contractions, word)) {
            if (word.ends_with("'s")) word.resize(word.size() - 2);
            continue;
        }
        if (word.ends_with("'s") && word.size() > 2) word.resize(word.size() - 2);
        if (!in_word_list(stop, word)) terms.push_back(word);
    }
    return terms.empty() && fallback ? raw : terms;
}

using Terms = std::set<std::string>;

std::vector<std::string> term_sequence(std::string_view text) {
    auto terms = query_words(text, false);
    for (auto& term : terms) {
        for (auto suffix : {"ingly"sv, "edly"sv, "ing"sv, "ed"sv, "es"sv, "ly"sv, "s"sv}) {
            if (term.size() > suffix.size() + 2 && term.ends_with(suffix)) {
                term.resize(term.size() - suffix.size());
                break;
            }
        }
    }
    return terms;
}

Terms term_set(std::string_view text) {
    const auto terms = term_sequence(text);
    return {terms.begin(), terms.end()};
}

bool includes(const Terms& a, const Terms& b) { return std::includes(a.begin(), a.end(), b.begin(), b.end()); }

std::size_t overlap(const Terms& a, const Terms& b) {
    return std::count_if(b.begin(), b.end(), [&](const auto& t) { return a.contains(t); });
}

const std::regex cue(R"(^\s*(?:no|nope|actually|correction|update)\b[\s,:!-]*|\b(?:now|anymore|any more|instead|these days|moved to|changed to|switched to|migrated to)\b)", std::regex::icase);
const std::regex polarity(R"(\b(?:no\s+longer|anymore|any\s+more|never|always|not|no|stop|avoid|without)\b|\b[\w']+n't\b)", std::regex::icase);
const std::regex negative(R"(\b(?:never|not|no|stop|avoid|without|dont)\b|\b[\w']+n't\b)", std::regex::icase);
const std::regex revision_marker(R"(\b(?:actually|correction|corrected|update[ds]?|now|no longer|instead|switched|changed|moved|migrated)\b)", std::regex::icase);
const std::regex rejection(R"(\b(?:not|instead of|rather than|no longer)\s+[\w.+#-]+)", std::regex::icase);
const std::regex copula(R"(\b(?:is|are|was)\b)", std::regex::icase);
const std::regex qualifier(R"(\b(?:on|in|at|for|with|within|during|except|outside|inside|under|from|when|while|unless|until|before|after)\s+(?:the\s+|a\s+|an\s+|our\s+|my\s+|their\s+)?([\w.-]+))", std::regex::icase);

struct Slot {
    std::string_view name;
    std::regex pattern;
    bool capitalized = false;
};

const Slot slots[] = {
    {"port", std::regex(R"(\bport\s+(\d+))", std::regex::icase)},
    {"editor", std::regex(R"(\beditor\s+is\s+(?:now\s+)?([\w.+-]+))", std::regex::icase)},
    {"city", std::regex(R"(\bliv(?:e|es|ing)\s+in\s+([\w-]+))", std::regex::icase), true},
    {"city", std::regex(R"(\bmoved\s+to\s+([\w-]+))", std::regex::icase), true},
    {"python", std::regex(R"(\bpython\s+(\d+\.\d+(?:\.\d+)?))", std::regex::icase)},
    {"deploy_day", std::regex(R"(\bdeploy\s+on\s+(\w+days?)\b)", std::regex::icase)},
    {"database", std::regex(R"(\buses\s+(postgres(?:ql)?|sqlite|mysql|mariadb|mongodb|redis|duckdb)\b)", std::regex::icase)},
    {"interval", std::regex(R"(\bevery\s+(\d+)\s+(?:days?|weeks?|months?|hours?))", std::regex::icase)},
    {"floor", std::regex(R"(\bfloor\s+(\d+))", std::regex::icase)},
    {"time", std::regex(R"(\b(?:at|is at)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|midnight)\b)", std::regex::icase)},
    {"host", std::regex(R"(\bon\s+(github|gitlab|bitbucket|codeberg)\b)", std::regex::icase)},
};

struct Claim {
    std::string_view slot;
    std::string value;
    Terms frame;
    Terms subject;
    bool rejected;
};

std::vector<Claim> claims(const std::string& text, std::string_view filter = {}) {
    static const std::regex rejection_prefix(R"(\b(?:not|instead of|rather than|no longer)\s+$)", std::regex::icase);
    std::vector<Claim> result;
    for (const auto& slot : slots) {
        if ((!filter.empty() && slot.name != filter) || (!result.empty() && slot.name != result.front().slot)) continue;
        for (auto m = std::sregex_iterator(text.begin(), text.end(), slot.pattern); m != std::sregex_iterator(); ++m) {
            auto value = (*m)[1].str();
            if (slot.capitalized && (value.front() < 'A' || value.front() > 'Z')) continue;
            if (slot.capitalized) {
                const auto pos = m->position(1) + m->length(1);
                static const std::regex city_tail(R"((?:\s+[A-Z][\w-]*)+)");
                std::smatch rest;
                if (std::regex_search(text.cbegin() + pos, text.cend(), rest, city_tail,
                                      std::regex_constants::match_continuous)) value += rest.str();
            }
            auto plain = text;
            const auto start = m->position();
            const auto value_start = m->position(1);
            const bool rejected = std::regex_search(text.cbegin(), text.cbegin() + start, rejection_prefix) ||
                                  std::regex_search(text.cbegin(), text.cbegin() + value_start, rejection_prefix);
            plain.replace(start, m->position(1) + value.size() - start,
                          m->position(1) + value.size() - start, ' ');
            const auto blank = [&](const std::regex& rx) {
                for (auto it = std::sregex_iterator(text.begin(), text.end(), rx); it != std::sregex_iterator(); ++it)
                    std::fill_n(plain.begin() + it->position(), it->length(), ' ');
            };
            blank(polarity);
            blank(cue);
            auto frame = term_set(plain);
            auto subject = frame;
            const auto before = term_sequence(std::string_view(plain).substr(0, start));
            if (!before.empty()) subject.erase(before.back());
            for (auto& ch : value) if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
            result.push_back({slot.name, std::move(value), std::move(frame), std::move(subject), rejected});
        }
    }
    return result;
}

std::pair<Terms, Terms> copula_terms(const std::string& text) {
    std::smatch m;
    if (!std::regex_search(text, m, copula)) return {};
    return {term_set(std::regex_replace(m.prefix().str(), polarity, " ")),
            term_set(std::regex_replace(m.suffix().str(), polarity, " "))};
}

bool version_swap(const std::string& a, const std::string& b) {
    static const std::regex version(R"(\b[A-Z][\w.+-]*\s+(\d+(?:\.\d+)*)\s*[.!?]?\s*$)");
    std::smatch x, y;
    if (!std::regex_search(a, x, version) || !std::regex_search(b, y, version) || x[1] == y[1]) return false;
    auto old = term_set(a), fresh = term_set(b);
    if (!old.erase(x[1].str()) || !fresh.erase(y[1].str())) return false;
    return old.size() >= 2 && old == fresh &&
           std::none_of(old.begin(), old.end(), [](const auto& t) { return std::any_of(t.begin(), t.end(), digit); });
}

bool corrects(const std::string& old, const std::string& fresh, bool relaxation = true) {
    const auto a = std::regex_replace(old, cue, " ");
    const auto b = std::regex_replace(fresh, cue, " ");
    const bool marked = std::regex_search(fresh, cue);
    const bool same_polarity = std::regex_search(a, negative) == std::regex_search(b, negative);
    if (!same_polarity) {
        const auto x = term_set(std::regex_replace(a, polarity, " "));
        const auto y = term_set(std::regex_replace(b, polarity, " "));
        const auto common = overlap(x, y);
        if (common && common >= 0.75 * (x.size() + y.size() - common)) {
            bool narrows = false;
            for (auto m = std::sregex_iterator(fresh.begin(), fresh.end(), qualifier); m != std::sregex_iterator(); ++m)
                for (const auto& t : term_set((*m)[1].str())) narrows |= !x.contains(t) && y.contains(t);
            if (marked || !narrows) return true;
        }
    }
    if (marked) {
        const auto [x, p] = copula_terms(a);
        const auto [y, q] = copula_terms(b);
        if (!x.empty() && x == y && ((p != q) == same_polarity)) return true;
    }
    if (same_polarity && version_swap(a, b)) return true;
    const auto incoming = claims(fresh);
    if (incoming.empty()) return false;
    const auto& next = incoming.front();
    // An explicit "not <previous value>" does not negate the asserted new value.
    if ((!same_polarity && !marked) ||
        (!marked && (next.slot == "database" || next.slot == "host"))) return false;
    const auto prior = claims(old, marked ? next.slot : std::string_view{});
    for (std::size_t i = 0; i < prior.size() && (marked || i == 0); ++i) {
        const auto& prev = prior[i];
        if (prev.slot != next.slot || prev.value == next.value ||
            (!includes(prev.subject, next.subject) && !includes(next.subject, prev.subject))) continue;
        const auto rejected = [&](const auto& claim) {
            for (auto m = std::sregex_iterator(fresh.begin(), fresh.end(), rejection);
                 m != std::sregex_iterator(); ++m)
                if (term_set(m->str()) == term_set(claim.value)) return true;
            return false;
        };
        if ((!same_polarity && !rejected(prev)) ||
            std::any_of(incoming.begin(), incoming.end(), [&](const auto& n) {
                return n.value != next.value && !n.rejected;
            }) || next.rejected) continue;
        const auto common = overlap(prev.frame, next.frame);
        if (common == std::min(prev.frame.size(), next.frame.size()) ||
            common >= 0.5 * (prev.frame.size() + next.frame.size() - common) ||
            (marked && relaxation && (common || next.frame.empty()))) return true;
    }
    return false;
}

std::pair<Terms, Terms> basis(const std::string& text) {
    if (text.size() > 160 || text.find_first_of("\n?") != text.npos) return {};
    static const std::regex simple(R"(^\s*(.{3,80}?)\s+(?:is|are|was|were|uses|use|runs on|=)\s+(?:now\s+)?([^.;,!?]{1,40})[.!]*\s*$)", std::regex::icase);
    std::smatch m;
    const bool match = std::regex_match(text, m, simple);
    const auto parsed = claims(text);
    const auto values = !parsed.empty() ? term_set(parsed.front().value) : match ? term_set(m[2].str()) : Terms{};
    if (std::none_of(values.begin(), values.end(), [](const auto& t) {
        return t.size() >= 3 || std::any_of(t.begin(), t.end(), digit);
    })) return {};
    auto subject = term_set(match ? m[1].str() : text);
    for (const auto& value : values) subject.erase(value);
    return {std::move(subject), values};
}

bool depends_on(const std::string& old, const std::string& fresh, const Terms& terms,
                const Terms& own_subject) {
    const auto [subject, values] = basis(old);
    if (subject.empty() || values.empty() || !includes(terms, values) || own_subject == subject) return false;
    const bool numeric = std::all_of(values.begin(), values.end(), [](const auto& t) {
        return std::any_of(t.begin(), t.end(), digit);
    });
    if (overlap(subject, terms) < (numeric ? std::min<std::size_t>(2, subject.size()) : 1)) return false;
    return terms.size() - overlap(subject, terms) - values.size() >= 2 && !corrects(old, fresh);
}

struct StringHash {
    using is_transparent = void;
    std::size_t operator()(std::string_view sv) const noexcept { return std::hash<std::string_view>{}(sv); }
    std::size_t operator()(const std::string& s) const noexcept { return std::hash<std::string_view>{}(s); }
    std::size_t operator()(const char* s) const noexcept { return std::hash<std::string_view>{}(s); }
};

struct LexicalScratch {
    std::vector<float> scores;
    std::vector<float> prf;
    std::vector<std::uint32_t> touched;
    std::vector<std::uint32_t> prf_touched;

    void prepare(std::size_t size) {
        if (scores.size() < size) scores.assign(size, 0.0f);
        if (prf.size() < size) prf.assign(size, 0.0f);
        touched.clear();
        prf_touched.clear();
    }
};

struct PackedQuery {
    std::vector<Quantized> packed;
    std::vector<float> norms;
    std::size_t dim;
    kernels::Dot dot = kernels::select_dot_q127();
    kernels::Dot4 dot4 = kernels::select_dot4_q127();
    kernels::DotBatch dot_batch = kernels::select_dot_batch_q127();

    PackedQuery(const Vectors& query, std::size_t dimension) : dim(validate_vectors(query, dimension)) {
        packed.reserve(query.size());
        norms.reserve(query.size());
        for (const auto& vector : query) {
            packed.push_back(quantize(vector));
            norms.push_back(inverse_norm(packed.back().data(), dim));
        }
    }

    PackedQuery(VectorView query, std::size_t dimension) : dim(validate_vector_view(query, dimension)) {
        packed.reserve(query.count);
        norms.reserve(query.count);
        for (std::size_t i = 0; i < query.count; ++i) {
            packed.push_back(quantize({query.data + i * dim, dim}));
            norms.push_back(inverse_norm(packed.back().data(), dim));
        }
    }

    template <typename Norm>
    float score(const std::int8_t* base, std::size_t count, Norm doc) const {
        float sum = 0;
        for (std::size_t q = 0; q < packed.size(); ++q) {
            float best = -1;
            const auto* a = packed[q].data();
            for (std::size_t v = 0; v < count; ++v) {
                const auto* b = base + v * dim;
                const auto similarity = dot(a, b, dim) * norms[q] * doc(v);
                best = std::max(best, std::clamp(similarity, -1.0f, 1.0f));
            }
            sum += best;
        }
        return sum;
    }
};

template <typename Better>
void sort_top(std::vector<Hit>& hits, std::size_t k, Better better) {
    if (hits.size() > k) {
        std::nth_element(hits.begin(), hits.begin() + k, hits.end(), better);
        hits.resize(k);
    }
    std::sort(hits.begin(), hits.end(), better);
}

const auto lexical_order = [](const Hit& a, const Hit& b) {
    return a.score != b.score ? a.score > b.score : a.id < b.id;
};

// Shared ranker. The storage adapters supply only statistics, postings and
// visible source text. Query parsing, feedback and tie breaking stay identical.
// `Pairs` also splits Chinese and Japanese, for indexes that store pairs.
template<class PostingList, bool Pairs = false, class Lookup, class Frequency, class Accumulate,
         class Content, class Neighbor, class Visible>
std::vector<Hit> lexical_rank(std::string_view text, std::size_t k, bool stale, bool expand,
                              std::size_t total, std::size_t size, std::size_t sparse_cap,
                              Lookup posting_list, Frequency df_of, Accumulate accumulate,
                              Content content, Neighbor neighbor, Visible visible) {
    const auto split = [](std::vector<std::string> list) {
        if constexpr (Pairs) {
            std::vector<std::string> out;
            out.reserve(list.size());
            for (auto& word : list) split_unspaced(std::move(word), [&](std::string&& w) { out.push_back(std::move(w)); });
            return out;
        } else return list;
    };
    const auto tokens = split(query_words(text));
    if (tokens.empty()) return {};
    std::unordered_map<std::string, unsigned, StringHash, std::equal_to<>> terms;
    for (const auto& token : tokens)
        scan_words(token, false, [&](std::string&& w) { ++terms[porter(std::move(w))]; });
    const auto has_content = std::any_of(terms.begin(), terms.end(),
                                         [](const auto& t) { return !is_framing_term(t.first); });
    thread_local LexicalScratch scratch;
    scratch.prepare(size);
    float* scores = scratch.scores.data();
    float* prf = scratch.prf.data();
    bool scores_dense = false;
    bool prf_dense = false;
    bool scores_dirty = false;
    bool prf_dirty = false;
    struct CleanGuard {
        LexicalScratch& sc;
        std::size_t size;
        bool& scores_dense;
        bool& prf_dense;
        bool& scores_dirty;
        bool& prf_dirty;
        ~CleanGuard() {
            if (scores_dirty) {
                if (scores_dense) std::memset(sc.scores.data(), 0, size * sizeof(float));
                else for (const auto id : sc.touched) sc.scores[id] = 0.0f;
            }
            if (prf_dirty) {
                if (prf_dense) std::memset(sc.prf.data(), 0, size * sizeof(float));
                else for (const auto id : sc.prf_touched) sc.prf[id] = 0.0f;
            }
        }
    } guard{scratch, size, scores_dense, prf_dense, scores_dirty, prf_dirty};

    const auto idf_for = [&](double count) {
        return total < 100 ? std::log1p((total + 1) / (count + 0.5)) :
               std::max(0.01, std::log((total - count + 0.5) / (count + 0.5)));
    };

    std::unordered_map<std::string_view, double> term_df_cache;
    term_df_cache.reserve(terms.size() * 2);
    for (const auto& [term, count] : terms) {
        const auto list = posting_list(term);
        if (list.empty()) {
            term_df_cache.emplace(term, 0.0);
            continue;
        }
        const double d = df_of(term, list);
        term_df_cache.emplace(term, d);
        double idf = idf_for(d);
        if (has_content && is_framing_term(term)) idf *= 0.25;
        if (terms.size() >= 8 && count > 1) {
            const auto tf = std::min(count, 3u);
            idf *= 8.0 * tf / (7 + tf);
        }
        accumulate(list, idf, scores, scratch.touched, scores_dense, scores_dirty);
    }
    static const auto positive_hits = kernels::select_positive_hits();
    std::vector<Hit> ranked;
    if (!scores_dense) {
        ranked.reserve(scratch.touched.size());
        for (const auto id : scratch.touched) {
            ranked.push_back({id, scores[id]});
            scores[id] = 0.0f;
        }
        scratch.touched.clear();
    } else {
        positive_hits(std::span<const float>(scores, size), ranked);
        std::memset(scores, 0, size * sizeof(float));
        scores_dense = false;
        scratch.touched.clear();
    }
    scores_dirty = false;
    sort_top(ranked, k, lexical_order);
    if (!expand || ranked.empty()) return ranked;

    std::set<std::pair<std::string, std::string>> seen_bigrams;
    struct Bigram { std::string first, second; double weight; };
    std::vector<Bigram> bigrams;
    const auto smooth_idf = [&](const std::string& term) {
        double count = 0.0;
        if (const auto it = term_df_cache.find(term); it != term_df_cache.end()) count = it->second;
        else {
            const auto list = posting_list(term);
            count = df_of(term, list);
        }
        return 1 + std::log((total + 1) / (count + 1));
    };
    std::string prev;
    for (const auto& token : tokens) {
        std::string first_stem;
        scan_words(token, false, [&](std::string&& w) {
            if (first_stem.empty()) first_stem = porter(std::move(w));
        });
        if (first_stem.empty()) continue;
        if (!prev.empty() && prev != first_stem && seen_bigrams.emplace(prev, first_stem).second)
            bigrams.push_back({prev, first_stem, smooth_idf(prev) + smooth_idf(first_stem)});
        prev = std::move(first_stem);
        if (bigrams.size() == 24) break;
    }
    const auto head = std::min<std::size_t>(40, ranked.size());
    std::vector<float> phrase(head);
    std::unordered_map<std::string, double, StringHash, std::equal_to<>> mass;
    const auto peak = ranked.front().score;
    const auto feedback = std::min<std::size_t>(8, head);
    std::vector<std::string> sequence;
    sequence.reserve(64);
    for (std::size_t i = 0; i < head; ++i) {
        if (bigrams.empty() && (i >= feedback || total < 20 || feedback < 2)) break;
        const auto id = ranked[i].id;
        const auto doc_text = content(id);
        sequence.clear();
        scan_words(doc_text, false, [&](std::string&& w) {
            if constexpr (Pairs) split_unspaced(std::move(w), [&](std::string&& p) { sequence.push_back(porter(std::move(p))); });
            else sequence.push_back(porter(std::move(w)));
        });
        if (i < feedback && total >= 20 && feedback >= 2) {
            const auto weight = std::exp((ranked[i].score - peak) / std::max(1.0f, peak * 0.25f)) /
                                std::max<std::size_t>(1, sequence.size());
            for (const auto& term : split(query_words(doc_text, false))) {
                scan_words(term, false, [&](std::string&& word) {
                    const auto stem = porter(std::move(word));
                    if (stem.size() >= 3 && !terms.contains(stem) && !is_framing_term(stem) &&
                        !std::all_of(stem.begin(), stem.end(), digit)) mass[stem] += weight;
                });
            }
        }
        for (const auto& [a, b_term, weight] : bigrams) {
            std::size_t gap = 12;
            for (std::size_t pos = 0; pos < sequence.size() && gap; ++pos) {
                if (sequence[pos] != a) continue;
                for (std::size_t d = 1; d <= gap; ++d) {
                    if ((pos + d < sequence.size() && sequence[pos + d] == b_term) ||
                        (pos >= d && sequence[pos - d] == b_term)) {
                        gap = d - 1;
                        break;
                    }
                }
            }
            if (gap < 12) phrase[i] += weight * std::exp(-0.5 * gap);
        }
    }
    struct ExpTerm {
        double weight;
        std::string_view term;
        PostingList list;
    };
    std::vector<ExpTerm> expansion;
    expansion.reserve(mass.size());
    for (const auto& [term, weight] : mass) {
        const auto list = posting_list(term);
        const auto count = df_of(term, list);
        if (count >= 2 && count <= total * 0.4) expansion.push_back({weight * idf_for(count), term, list});
    }
    std::sort(expansion.begin(), expansion.end(), [](const ExpTerm& a, const ExpTerm& b) {
        return a.weight != b.weight ? a.weight > b.weight : a.term > b.term;
    });
    for (std::size_t i = 0; i < std::min<std::size_t>(10, expansion.size()); ++i)
        accumulate(expansion[i].list, expansion[i].weight, prf, scratch.prf_touched, prf_dense, prf_dirty);
    float prf_top = 0.0f;
    if (prf_dirty) {
        if (!prf_dense) {
            for (const auto id : scratch.prf_touched) prf_top = std::max(prf_top, prf[id]);
        } else {
            for (std::size_t id = 1; id < size; ++id) prf_top = std::max(prf_top, prf[id]);
        }
    }
    const auto phrase_top = *std::max_element(phrase.begin(), phrase.end());

    scores_dirty = true;
    auto touch_score = [&](std::uint32_t id, float val) {
        if (scores[id] == 0.0f && val > 0.0f && !scores_dense) {
            if (scratch.touched.size() < sparse_cap) scratch.touched.push_back(id);
            else scores_dense = true;
        }
        scores[id] = val;
    };
    for (const auto& hit : ranked) touch_score(static_cast<std::uint32_t>(hit.id), hit.score / peak);
    if (phrase_top > 0) {
        const float inv_phrase = 0.14f / phrase_top;
        for (std::size_t i = 0; i < head; ++i)
            touch_score(static_cast<std::uint32_t>(ranked[i].id),
                        scores[ranked[i].id] + phrase[i] * inv_phrase);
    }
    if (prf_top > 0) {
        const float inv_prf = 0.20f / prf_top;
        if (!prf_dense) {
            for (const auto id : scratch.prf_touched) {
                const float add = prf[id] * inv_prf;
                prf[id] = 0.0f;
                if (add > 0.0f) touch_score(id, scores[id] + add);
            }
            scratch.prf_touched.clear();
        } else {
            scores_dense = true;
            for (std::size_t id = 1; id < size; ++id) {
                scores[id] += prf[id] * inv_prf;
                prf[id] = 0.0f;
            }
            prf_dense = false;
            scratch.prf_touched.clear();
        }
        prf_dirty = false;
    } else if (prf_dirty) {
        if (!prf_dense) {
            for (const auto id : scratch.prf_touched) prf[id] = 0.0f;
            scratch.prf_touched.clear();
        } else {
            std::memset(prf, 0, size * sizeof(float));
            prf_dense = false;
            scratch.prf_touched.clear();
        }
        prf_dirty = false;
    }
    const std::vector<Hit> anchors(ranked.begin(), ranked.begin() + std::min<std::size_t>(10, ranked.size()));
    for (const auto& hit : anchors) {
        const auto next = neighbor(hit.id, 1);
        if (!next) continue;
        const auto anchor_text = content(hit.id);
        const auto last = anchor_text.find_last_not_of(" \t\r\n\"'");
        if (last == anchor_text.npos || anchor_text[last] != '?') continue;
        for (auto id = next; id; id = neighbor(id, 1)) {
            if (!visible(id, stale)) continue;
            const float boosted = std::max(scores[id], 0.8f * scores[hit.id]);
            touch_score(static_cast<std::uint32_t>(id), boosted);
            break;
        }
    }
    ranked.clear();
    if (!scores_dense) {
        ranked.reserve(scratch.touched.size());
        for (const auto id : scratch.touched) {
            if (scores[id] > 0.0f) ranked.push_back({id, scores[id]});
            scores[id] = 0.0f;
        }
        scratch.touched.clear();
    } else {
        positive_hits(std::span<const float>(scores, size), ranked);
        std::memset(scores, 0, size * sizeof(float));
        scores_dense = false;
        scratch.touched.clear();
    }
    scores_dirty = false;
    sort_top(ranked, k, lexical_order);
    return ranked;
}

std::atomic<std::uint64_t> g_fork_generation{1};

inline std::uint64_t current_fork_generation() noexcept {
    static const int registered = [] {
        pthread_atfork(nullptr, nullptr, [] {
            g_fork_generation.fetch_add(1, std::memory_order_relaxed);
        });
        return 1;
    }();
    (void)registered;
    return g_fork_generation.load(std::memory_order_relaxed);
}

// Cache-line-striped reader-writer lock: eliminates shared reader-count cache-line bouncing across cores.
class StripedRwLock {
    static constexpr std::size_t kStripes = 16;
    struct alignas(64) Stripe {
        std::atomic<std::int32_t> readers{0};
    };
    mutable Stripe stripes_[kStripes]{};
    mutable std::atomic<std::uint32_t> writer_state_{0};
    mutable std::atomic<bool> writer_waiting_{false};
    mutable std::atomic<std::uint32_t> waiting_readers_{0};
    mutable std::mutex writer_serial_mutex_;
    mutable std::mutex cv_mutex_;
    mutable std::condition_variable reader_cv_;
    mutable std::condition_variable writer_cv_;

    static std::size_t stripe_index() noexcept {
        static std::atomic<std::size_t> next_slot{0};
        thread_local const std::size_t slot = next_slot.fetch_add(1, std::memory_order_relaxed) & (kStripes - 1);
        return slot;
    }

    bool any_readers() const noexcept {
        for (const auto& s : stripes_)
            if (s.readers.load(std::memory_order_seq_cst) > 0) return true;
        return false;
    }

public:
    std::size_t lock_shared() const {
        const auto slot = stripe_index();
        for (;;) {
            if (writer_state_.load(std::memory_order_acquire) == 0) {
                stripes_[slot].readers.fetch_add(1, std::memory_order_seq_cst);
                if (writer_state_.load(std::memory_order_seq_cst) == 0) return slot;
                if (stripes_[slot].readers.fetch_sub(1, std::memory_order_seq_cst) == 1 &&
                    writer_waiting_.load(std::memory_order_seq_cst)) {
                    std::lock_guard lk(cv_mutex_);
                    writer_cv_.notify_one();
                }
            }
            std::unique_lock lk(cv_mutex_);
            waiting_readers_.fetch_add(1, std::memory_order_seq_cst);
            reader_cv_.wait(lk, [&] { return writer_state_.load(std::memory_order_seq_cst) == 0; });
            waiting_readers_.fetch_sub(1, std::memory_order_relaxed);
        }
    }

    void unlock_shared(std::size_t slot) const {
        if (stripes_[slot].readers.fetch_sub(1, std::memory_order_seq_cst) == 1 &&
            writer_waiting_.load(std::memory_order_seq_cst)) {
            std::lock_guard lk(cv_mutex_);
            writer_cv_.notify_one();
        }
    }

    void lock() const {
        writer_serial_mutex_.lock();
        writer_state_.store(1, std::memory_order_seq_cst);
        if (any_readers()) {
            for (int spin = 0; spin < 64 && any_readers(); ++spin) std::this_thread::yield();
            if (any_readers()) {
                std::unique_lock lk(cv_mutex_);
                writer_waiting_.store(true, std::memory_order_seq_cst);
                writer_cv_.wait(lk, [&] { return !any_readers(); });
                writer_waiting_.store(false, std::memory_order_release);
            }
        }
    }

    void unlock() const {
        writer_state_.store(0, std::memory_order_seq_cst);
        if (waiting_readers_.load(std::memory_order_seq_cst) > 0) {
            std::lock_guard lk(cv_mutex_);
            reader_cv_.notify_all();
        }
        writer_serial_mutex_.unlock();
    }
};

}  // namespace

struct Engine::Impl {
    // Compact cache-line-sized tail record (64 bytes, zero per-record heap allocations).
    struct Record {
        std::size_t text_offset = 0;
        std::size_t key_offset = 0;
        std::size_t vector_offset = 0;
        Id previous = 0;
        Id next = 0;
        Id superseded_by = 0;
        std::uint32_t text_size = 0;
        std::uint32_t key_size = 0;
        std::uint32_t session_size = 0;
        std::uint32_t length = 0;
        std::uint32_t stale_hops = 0;
        std::uint32_t vector_count = 0;
        float norm0 = 0.0f;
        std::uint32_t extra_norms_offset = 0;
    };

    File file;
    Mapping map;
    const std::string path;
    const bool read_only;
    const Id horizon;
    const std::uint64_t owner_fork = current_fork_generation();
    mode_t permissions = 0600;
    std::size_t observed = 0;
    mutable StripedRwLock rw_mutex;
    mutable std::atomic<std::thread::id> writer_thread{};
    unsigned access_depth = 0;
    std::size_t end = magic.size();
    std::size_t frame_header = checked_header;
    std::size_t dimension = 0;
    std::size_t quarantined = 0;
    std::size_t checkpoint_records = 0;
    std::size_t mapped_index = 0;
    std::size_t mapped_index_size = 0;
    std::size_t mapped_prefix = 0;
    bool snapshot_v3 = false;
    bool pending_lexical = false;
    // Directory offsets are relative to the index, not pointers into a mapping
    // that can move when the tail grows.
    std::size_t flags_dir = 0, lengths_dir = 0, vecs_dir = 0;
    std::size_t terms_dir = 0, neighbors_dir = 0, outgoing_dir = 0, keys_dir = 0, sessions_dir = 0;
    std::size_t dirs_start = 0;
    std::size_t term_count = 0, key_count = 0, session_count = 0;
    std::size_t checkpoint_end = magic.size();
    struct Stats { std::uint64_t count = 0, length = 0; };
    std::array<Stats, 3> stats{};  // history, active (including stale), current
    bool healthy = true;
    bool running_tool = false;
    // Staleness propagates through derives at replay time. Contradictions
    // are the only additional blocker for a current node. A mapped checkpoint
    // doesn't summarize them, so conservatively use the full planner there.
    bool may_have_conflicts() const { return checkpoint_records || tail_contradiction; }
    bool tail_contradiction = false;
    bool quarantine_saved = false;
    std::vector<Record> records{1};  // tail IDs are relative to checkpoint_records
    std::vector<float> extra_norms;
    struct Revision { Id by; std::uint32_t hops; };
    std::unordered_map<Id, Revision> revisions;
    std::vector<std::uint8_t> live_flags;  // lazy COW overlay over base flags_dir when base records revise
    struct DfDelta { std::int32_t active = 0, current = 0; };
    std::unordered_map<std::string, DfDelta, StringHash, std::equal_to<>> base_df_delta;
    std::unordered_map<Id, std::vector<Edge>> new_outgoing;
    std::unordered_map<Id, std::vector<Edge>> tail_incoming;
    std::unordered_map<Id, Id> new_neighbors;
    std::unordered_map<std::string, Id, StringHash, std::equal_to<>> keys;
    struct Posting {
        std::uint32_t id;
        std::uint32_t content;
        std::uint32_t key;
    };
    std::unordered_map<std::string, std::vector<Posting>, StringHash, std::equal_to<>> postings;
    std::unordered_map<std::string, Id, StringHash, std::equal_to<>> sessions;
    std::vector<std::string> index_buf_c;
    std::vector<std::string> index_buf_k;
    std::string frame_buf;

    struct Snapshot {
        std::size_t size;
        std::uint32_t prefix_crc;
        std::uint32_t index_crc;
    };

    static std::optional<Snapshot> snapshot_header_at(std::string_view bytes) {
        if (bytes.size() < snapshot_header || !bytes.starts_with(snapshot_magic)) return {};
        Reader in{bytes.substr(snapshot_magic.size(), snapshot_header - snapshot_magic.size())};
        const auto size = in.number<std::uint64_t>();
        const auto prefix_crc = in.number<std::uint32_t>();
        const auto index_crc = in.number<std::uint32_t>();
        const auto crc = in.number<std::uint32_t>();
        if (crc != snapshot_checksum(bytes.substr(0, 24)) || in.number<std::uint32_t>() ||
            size > std::numeric_limits<off_t>::max() - snapshot_header - snapshot_footer) return {};
        return Snapshot{static_cast<std::size_t>(size), prefix_crc, index_crc};
    }

    bool restore_snapshot(std::size_t length, bool verify_crc = true) {
        const std::string_view bytes(map.data, length);
        auto marker = bytes.rfind(snapshot_commit);
        while (marker != bytes.npos && marker >= magic.size() + snapshot_header + sizeof(std::uint64_t)) {
            Reader footer{bytes.substr(marker - sizeof(std::uint64_t), sizeof(std::uint64_t))};
            const auto offset = footer.number<std::uint64_t>();
            if (offset >= magic.size() && offset <= marker - sizeof(std::uint64_t) - snapshot_header) {
                const auto header = snapshot_header_at(bytes.substr(offset));
                if (header && header->size == marker - sizeof(std::uint64_t) - offset - snapshot_header &&
                    bytes.substr(offset - commit.size(), commit.size()) == commit) {
                    const auto index = bytes.substr(offset + snapshot_header, header->size);
                    if (verify_crc) {
                        auto index_crc = index_checksum(index);
                        const auto prefix_crc = snapshot_checksum(bytes.substr(0, offset));
                        if (index_crc.get() != header->index_crc || prefix_crc != header->prefix_crc) return false;
                    }
                    Reader metadata{index};
                    if (metadata.rest.size() < 12 || metadata.number<std::uint32_t>() > max_dimension) return false;
                    const auto count = metadata.number<std::uint64_t>();
                    if (count > metadata.rest.size() / 60) return false;
                    // Older checkpoints remain readable; TRSREAD3 adds cache-friendly hot columns.
                    constexpr std::size_t footer_size = 80;
                    if (index.size() < footer_size) return false;
                    const bool is_v3 = index.ends_with("TRSREAD3");
                    const bool is_v2 = !is_v3 && index.ends_with("TRSREAD2");
                    if (!is_v3 && !is_v2) return false;
                    auto directory = index.size() - footer_size;
                    Reader trailer{index.substr(directory)};
                    const auto take_dir = [&](std::uint64_t items, unsigned width, std::size_t& start) {
                        if (items > directory / width) corrupt();
                        start = directory -= items * width;
                    };
                    term_count = trailer.number<std::uint64_t>();
                    key_count = trailer.number<std::uint64_t>();
                    session_count = trailer.number<std::uint64_t>();
                    take_dir(session_count, 8, sessions_dir);
                    take_dir(key_count, 8, keys_dir);
                    take_dir(count, 8, outgoing_dir);
                    take_dir(count, 16, neighbors_dir);
                    take_dir(term_count, 8, terms_dir);
                    if (is_v3) {
                        take_dir(count, 16, vecs_dir);
                        take_dir(count, 4, lengths_dir);
                        take_dir(count, 1, flags_dir);
                        dirs_start = flags_dir;
                    } else {
                        flags_dir = lengths_dir = vecs_dir = 0;
                        dirs_start = terms_dir;
                    }
                    for (auto& stat : stats) {
                        stat.count = trailer.number<std::uint64_t>();
                        stat.length = trailer.number<std::uint64_t>();
                        if (stat.count > count) corrupt();
                    }
                    if (stats[0].count != count) corrupt();
                    snapshot_v3 = is_v3;
                    mapped_index = offset + snapshot_header;
                    mapped_index_size = header->size;
                    mapped_prefix = offset;
                    dimension = Reader{index}.number<std::uint32_t>();
                    checkpoint_end = end = marker + snapshot_commit.size();
                    checkpoint_records = count;
                    return true;
                }
            }
            marker = bytes.rfind(snapshot_commit, marker - 1);
        }
        return false;
    }

    bool base(Id id) const { return id <= checkpoint_records; }
    Record& tail(Id id) { return records[id - checkpoint_records]; }
    const Record& tail(Id id) const { return records[id - checkpoint_records]; }
    std::size_t record_count() const { return checkpoint_records + records.size() - 1; }
    void require(Id id) const {
        if (!id || id > record_count()) throw std::out_of_range("unknown node id");
    }

    std::string_view snapshot() const { return {map.data + mapped_index, mapped_index_size}; }
    std::uint64_t entry(std::size_t offset) const {
        if (offset + sizeof(std::uint64_t) > mapped_index_size) corrupt();
        return read_le<std::uint64_t>(map.data + mapped_index + offset);
    }
    Reader snapshot_record(Id id) const {
        const auto offset = entry(12 + (id - 1) * 8);
        if (offset >= dirs_start) corrupt();
        return Reader{snapshot().substr(offset)};
    }
    const std::uint8_t* active_flags_ptr() const {
        if (!live_flags.empty()) return live_flags.data();
        return reinterpret_cast<const std::uint8_t*>(map.data + mapped_index + flags_dir);
    }

    Revision revision(Id id) const {
        if (!base(id)) return {tail(id).superseded_by, tail(id).stale_hops};
        if (!revisions.empty()) {
            const auto it = revisions.find(id);
            if (it != revisions.end()) return it->second;
        }
        auto r = snapshot_record(id);
        r.take(32);
        const auto by = r.number<Id>();
        if (by && (by <= id || by > checkpoint_records)) corrupt();
        return {by, r.number<std::uint32_t>()};
    }

    std::string_view label(Id id, bool session) const {
        if (!base(id)) {
            const auto& r = tail(id);
            if (!session) return {map.data + r.key_offset, r.key_size};
            return {map.data + r.key_offset + r.key_size, r.session_size};
        }
        auto r = snapshot_record(id);
        const auto offset = r.number<std::uint64_t>();
        const auto text = r.number<std::uint32_t>();
        const auto key = r.number<std::uint32_t>();
        const auto size = r.number<std::uint32_t>();
        if (offset > mapped_prefix || std::uint64_t{text} + key + size > mapped_prefix - offset) corrupt();
        return {map.data + offset + text + (session ? key : 0), session ? size : key};
    }

    Id head(std::string_view name, bool session = false) const {
        const auto& delta = session ? sessions : keys;
        if (const auto it = delta.find(name); it != delta.end()) return it->second;
        auto lo = std::size_t{0};
        auto hi = session ? session_count : key_count;
        const auto dir = session ? sessions_dir : keys_dir;
        while (lo < hi) {
            const auto mid = lo + (hi - lo) / 2;
            const auto id = entry(dir + mid * 8);
            if (!id || !base(id)) corrupt();
            const auto word = label(id, session);
            if (word < name) lo = mid + 1;
            else if (word > name) hi = mid;
            else return id;
        }
        return 0;
    }

    template <typename Visit>
    void each_edge(Id id, bool incoming, Visit visit) const {
        if (!base(id)) {
            const auto& map_ref = incoming ? tail_incoming : new_outgoing;
            if (const auto it = map_ref.find(id); it != map_ref.end())
                for (const auto& e : it->second) visit(e);
            return;
        }
        if (incoming) {
            auto r = snapshot_record(id);
            r.take(20);
            const auto vectors = r.number<std::uint32_t>();
            r.take(24);
            const auto count = r.number<std::uint32_t>();
            r.take(static_cast<std::size_t>(vectors) * 4);
            for (std::uint32_t i = 0; i < count; ++i) {
                const auto source = r.number<Id>();
                const auto relation = static_cast<Relation>(r.number<std::uint32_t>());
                if (!source || source >= id || (!evidence_type(relation) && relation != Relation::supersedes)) corrupt();
                visit(Edge{source, id, relation});
            }
        } else {
            const auto offset = entry(outgoing_dir + (id - 1) * 8);
            if (offset) {
                if (offset >= dirs_start) corrupt();
                Reader r{snapshot().substr(offset)};
                const auto count = r.number<std::uint32_t>();
                for (std::uint32_t i = 0; i < count; ++i) {
                    const auto target = r.number<Id>();
                    const auto relation = static_cast<Relation>(r.number<std::uint32_t>());
                    if (target <= id || !base(target) || (!evidence_type(relation) && relation != Relation::supersedes))
                        corrupt();
                    visit(Edge{id, target, relation});
                }
            }
            if (const auto it = new_outgoing.find(id); it != new_outgoing.end())
                for (const auto& e : it->second) visit(e);
        }
    }

    void checkpoint() {
        check();
        if (running_tool) throw std::runtime_error("cannot write from a tool callback");
        const auto count = record_count();
        if (quarantined || count == checkpoint_records || count > std::numeric_limits<std::uint32_t>::max()) return;
        // A shared mapping can change after the initial open without a size
        // change. Never use a damaged index to construct a new, trusted one.
        const auto damaged = [&] {
            healthy = false;
            corrupt();
        };
        std::optional<Snapshot> previous;
        if (mapped_index) {
            previous = snapshot_header_at({map.data + mapped_prefix, snapshot_header});
            if (!previous || previous->size != mapped_index_size ||
                snapshot_checksum(snapshot()) != previous->index_crc) damaged();
        }
        // Drop old recovery indexes, not log records. Relocate the offsets
        // stored in the new index using the skipped byte ranges.
        struct Gap { std::size_t start, end, removed; };
        std::vector<Gap> gaps;
        std::size_t removed = 0;
        for (std::size_t cursor = magic.size(); cursor < end;) {
            const std::string_view remaining(map.data + cursor, end - cursor);
            if (remaining.starts_with(snapshot_magic)) {
                const auto header = snapshot_header_at(remaining);
                if (!header || remaining.size() < snapshot_header + snapshot_footer ||
                    header->size > remaining.size() - snapshot_header - snapshot_footer) damaged();
                const auto next = cursor + snapshot_header + header->size + snapshot_footer;
                removed += next - cursor;
                gaps.push_back({cursor, next, removed});
                cursor = next;
            } else {
                const auto overhead = frame_header + commit.size();
                if (remaining.size() < overhead) damaged();
                const auto payload = read_le<std::uint32_t>(remaining.data());
                if (payload > remaining.size() - overhead) damaged();
                cursor += overhead + payload;
            }
        }
        const auto relocate = [&](std::uint64_t offset) {
            if (gaps.empty()) return offset;
            const auto it = std::upper_bound(gaps.begin(), gaps.end(), offset,
                [](std::uint64_t value, const Gap& gap) { return value < gap.end; });
            if (it != gaps.end() && offset >= it->start) damaged();
            return offset - (it == gaps.begin() ? 0 : std::prev(it)->removed);
        };
        const auto prefix_end = end - removed;
        std::string index;
        // Size the delta, not the whole store again. Count packed postings
        // before appending to avoid doubling a large, nearly finished index.
        // Wide frequencies and extra edges can still grow the string.
        std::size_t estimate = mapped_index_size + (count - checkpoint_records) * 120 + 4096;
        for (const auto& [term, list] : postings)
            estimate += 25 + term.size() + list.size() * 8;
        index.reserve(estimate);
        put(index, static_cast<std::uint32_t>(dimension));
        put(index, static_cast<std::uint64_t>(count));
        index.resize(index.size() + count * sizeof(std::uint64_t));

        std::vector<std::uint8_t> new_flags(count);
        std::vector<std::uint32_t> new_lengths(count);
        struct VecDesc { std::uint64_t offset; float norm0; std::uint32_t count; };
        std::vector<VecDesc> new_vecs(count);

        for (Id id = 1; id <= count; ++id) {
            const auto offset = index.size();
            patch(index, 12 + (id - 1) * 8, static_cast<std::uint64_t>(offset));
            if (base(id)) {
                auto in = snapshot_record(id);
                const char* rec_start = in.rest.data();
                const auto text_off = read_le<std::uint64_t>(rec_start);
                const auto vectors = read_le<std::uint32_t>(rec_start + 20);
                const auto vec_off = read_le<std::uint64_t>(rec_start + 24);
                const auto doc_len = read_le<std::uint32_t>(rec_start + 44);
                const auto links = read_le<std::uint32_t>(rec_start + 48);
                const auto blob_size = 52 + std::size_t{vectors} * 4 + std::size_t{links} * 12;
                const auto blob = in.take(blob_size);
                index.append(blob.data(), blob.size());
                const auto rel_text = relocate(text_off);
                const auto rel_vec = relocate(vec_off);
                patch(index, offset, rel_text);
                patch(index, offset + 24, rel_vec);
                const auto [by, hops] = revision(id);
                patch(index, offset + 32, by);
                patch(index, offset + 40, hops);
                std::uint8_t f = 0;
                if (!by) { f |= 1u; if (!hops) f |= 2u; }
                if (vectors) { f |= 4u; if (vectors == 1) f |= 8u; }
                new_flags[id - 1] = f;
                new_lengths[id - 1] = doc_len;
                const float n0 = vectors ? std::bit_cast<float>(read_le<std::uint32_t>(blob.data() + 52)) : 0.0f;
                new_vecs[id - 1] = {rel_vec, n0, vectors};
                continue;
            }
            const auto& r = tail(id);
            const auto rel_text = relocate(r.text_offset);
            const auto rel_vec = relocate(r.vector_offset);
            put(index, rel_text);
            put(index, r.text_size);
            put(index, r.key_size);
            put(index, r.session_size);
            put(index, r.vector_count);
            put(index, rel_vec);
            put(index, r.superseded_by);
            put(index, r.stale_hops);
            put(index, r.length);
            const auto inc_it = tail_incoming.find(id);
            const auto inc_count = inc_it == tail_incoming.end() ? std::uint32_t{0}
                                                                 : static_cast<std::uint32_t>(inc_it->second.size());
            put(index, inc_count);
            if (r.vector_count >= 1) {
                put(index, std::bit_cast<std::uint32_t>(r.norm0));
                for (std::uint32_t vi = 1; vi < r.vector_count; ++vi)
                    put(index, std::bit_cast<std::uint32_t>(extra_norms[r.extra_norms_offset + vi - 1]));
            }
            if (inc_it != tail_incoming.end()) {
                for (const auto& edge : inc_it->second) {
                    put(index, edge.source);
                    put(index, static_cast<std::uint32_t>(edge.relation));
                }
            }
            std::uint8_t f = 0;
            if (!r.superseded_by) { f |= 1u; if (!r.stale_hops) f |= 2u; }
            if (r.vector_count) { f |= 4u; if (r.vector_count == 1) f |= 8u; }
            new_flags[id - 1] = f;
            new_lengths[id - 1] = r.length;
            new_vecs[id - 1] = {rel_vec, r.vector_count ? r.norm0 : 0.0f, r.vector_count};
        }

        // Merge mapped terms + delta postings using flat sorted vectors (zero red-black tree allocs).
        struct DeltaTermRef {
            std::string_view term;
            const std::vector<Posting>* list;
        };
        std::vector<DeltaTermRef> delta_terms;
        delta_terms.reserve(postings.size());
        for (const auto& [term, list] : postings) delta_terms.push_back({term, &list});
        std::sort(delta_terms.begin(), delta_terms.end(),
                  [](const DeltaTermRef& a, const DeltaTermRef& b) { return a.term < b.term; });

        const auto term_count_pos = index.size();
        put(index, std::uint64_t{0});
        std::vector<std::uint64_t> term_offsets;
        term_offsets.reserve(term_count + delta_terms.size());
        const auto emit_term = [&](std::string_view term, std::string_view mapped,
                                   const std::vector<Posting>* owned,
                                   std::uint32_t mapped_n,
                                   std::uint32_t mapped_active, std::uint32_t mapped_current,
                                   std::uint8_t mapped_flags, bool mapped_df_valid) {
            term_offsets.push_back(index.size());
            put(index, static_cast<std::uint32_t>(term.size()));
            index.append(term.data(), term.size());
            const bool mapped_p8 = (mapped_flags & 1u) != 0;
            const std::size_t mapped_stride = mapped_p8 ? 8u : 12u;
            const auto owned_n = owned ? static_cast<std::uint32_t>(owned->size()) : 0u;
            const auto df_all = mapped_n + owned_n;
            std::uint32_t df_active = 0, df_current = 0;
            bool can_p8 = true;
            bool no_key = true;
            if (mapped_n) {
                const bool need_df_scan = !(mapped_df_valid && revisions.empty());
                if (mapped_p8) {
                    no_key = (mapped_flags & 2u) != 0;
                    if (need_df_scan) {
                        const char* p = mapped.data();
                        for (std::uint32_t i = 0; i < mapped_n; ++i, p += 8) {
                            const auto hid = read_le<std::uint32_t>(p);
                            if (!hid || hid > count) damaged();
                            const auto f = new_flags[hid - 1];
                            df_active += (f & 1u);
                            df_current += ((f >> 1) & 1u);
                        }
                    } else {
                        df_active = mapped_active;
                        df_current = mapped_current;
                    }
                } else {
                    if (!need_df_scan) {
                        df_active = mapped_active;
                        df_current = mapped_current;
                    }
                    const char* p = mapped.data();
                    for (std::uint32_t i = 0; i < mapped_n; ++i, p += 12) {
                        const auto hid = read_le<std::uint32_t>(p);
                        if (!hid || hid > count) damaged();
                        const auto tc = read_le<std::uint32_t>(p + 4);
                        const auto tk = read_le<std::uint32_t>(p + 8);
                        if (tc > 65535u || tk > 65535u) can_p8 = false;
                        if (tk) no_key = false;
                        if (need_df_scan) {
                            const auto f = new_flags[hid - 1];
                            df_active += (f & 1u);
                            df_current += ((f >> 1) & 1u);
                        }
                    }
                }
            }
            if (owned) {
                for (const auto& hit : *owned) {
                    const auto f = new_flags[hit.id - 1];
                    df_active += (f & 1u);
                    df_current += ((f >> 1) & 1u);
                    if (hit.content > 65535u || hit.key > 65535u) can_p8 = false;
                    if (hit.key) no_key = false;
                }
            }
            const std::uint8_t out_flags = static_cast<std::uint8_t>((can_p8 ? 1u : 0u) | (no_key ? 2u : 0u));
            put(index, df_all);
            put(index, df_active);
            put(index, df_current);
            index.push_back(static_cast<char>(out_flags));
            if (mapped_n) {
                if (can_p8 == mapped_p8) {
                    index.append(mapped.data(), mapped.size());
                } else if (can_p8 && !mapped_p8) {
                    const char* p = mapped.data();
                    for (std::uint32_t i = 0; i < mapped_n; ++i, p += 12) {
                        put(index, read_le<std::uint32_t>(p));
                        put(index, static_cast<std::uint16_t>(read_le<std::uint32_t>(p + 4)));
                        put(index, static_cast<std::uint16_t>(read_le<std::uint32_t>(p + 8)));
                    }
                } else {
                    const char* p = mapped.data();
                    for (std::uint32_t i = 0; i < mapped_n; ++i, p += mapped_stride) {
                        put(index, read_le<std::uint32_t>(p));
                        put(index, static_cast<std::uint32_t>(read_le<std::uint16_t>(p + 4)));
                        put(index, static_cast<std::uint32_t>(read_le<std::uint16_t>(p + 6)));
                    }
                }
            }
            if (owned && !owned->empty()) {
                if (can_p8) {
                    for (const auto& hit : *owned) {
                        put(index, hit.id);
                        put(index, static_cast<std::uint16_t>(hit.content));
                        put(index, static_cast<std::uint16_t>(hit.key));
                    }
                } else if constexpr (std::endian::native == std::endian::little) {
                    static_assert(sizeof(Posting) == 12);
                    index.append(reinterpret_cast<const char*>(owned->data()), owned->size() * sizeof(Posting));
                } else {
                    for (const auto& hit : *owned) {
                        put(index, hit.id);
                        put(index, hit.content);
                        put(index, hit.key);
                    }
                }
            }
        };
        std::size_t mi = 0, di = 0;
        while (mi < term_count && di < delta_terms.size()) {
            const auto mp = mapped_postings(mi);
            if (mp.word < delta_terms[di].term) {
                emit_term(mp.word, mp.list, nullptr, mp.df_all, mp.df_active, mp.df_current, mp.flags, snapshot_v3);
                ++mi;
            } else if (delta_terms[di].term < mp.word) {
                emit_term(delta_terms[di].term, {}, delta_terms[di].list, 0, 0, 0, 0, true);
                ++di;
            } else {
                emit_term(mp.word, mp.list, delta_terms[di].list, mp.df_all, mp.df_active, mp.df_current, mp.flags, snapshot_v3);
                ++mi;
                ++di;
            }
        }
        for (; mi < term_count; ++mi) {
            const auto mp = mapped_postings(mi);
            emit_term(mp.word, mp.list, nullptr, mp.df_all, mp.df_active, mp.df_current, mp.flags, snapshot_v3);
        }
        for (; di < delta_terms.size(); ++di) {
            emit_term(delta_terms[di].term, {}, delta_terms[di].list, 0, 0, 0, 0, true);
        }
        patch(index, term_count_pos, static_cast<std::uint64_t>(term_offsets.size()));

        std::vector<std::uint64_t> outgoing(count);
        for (Id id = 1; id <= count; ++id) {
            const auto offset = index.size();
            std::uint32_t links = 0;
            each_edge(id, false, [&](const Edge& e) {
                if (!links++) put(index, std::uint32_t{0});
                put(index, e.target);
                put(index, static_cast<std::uint32_t>(e.relation));
            });
            if (links) {
                outgoing[id - 1] = offset;
                patch(index, offset, links);
            }
        }
        // TRSREAD3 hot columns: flags_dir (1B*N), lengths_dir (4B*N), vecs_dir (16B*N).
        index.append(reinterpret_cast<const char*>(new_flags.data()), new_flags.size());
        if constexpr (std::endian::native == std::endian::little) {
            index.append(reinterpret_cast<const char*>(new_lengths.data()), new_lengths.size() * sizeof(std::uint32_t));
        } else {
            for (const auto len : new_lengths) put(index, len);
        }
        for (const auto& vd : new_vecs) {
            put(index, vd.offset);
            put(index, std::bit_cast<std::uint32_t>(vd.norm0));
            put(index, vd.count);
        }
        for (const auto offset : term_offsets) put(index, offset);
        for (Id id = 1; id <= count; ++id) {
            put(index, neighbor(id, -1));
            put(index, neighbor(id, 1));
        }
        for (const auto offset : outgoing) put(index, offset);
        const auto write_heads = [&](bool session) {
            const auto& delta_map = session ? sessions : keys;
            std::vector<std::pair<std::string_view, Id>> delta_heads;
            delta_heads.reserve(delta_map.size());
            for (const auto& [name, id] : delta_map) delta_heads.emplace_back(name, id);
            std::sort(delta_heads.begin(), delta_heads.end(),
                      [](const auto& a, const auto& b) { return a.first < b.first; });
            const auto n = session ? session_count : key_count;
            const auto dir = session ? sessions_dir : keys_dir;
            std::size_t bi = 0, hi = 0;
            std::uint64_t written = 0;
            while (bi < n && hi < delta_heads.size()) {
                const auto bid = entry(dir + bi * 8);
                if (!bid || !base(bid)) damaged();
                const auto bname = label(bid, session);
                if (bname < delta_heads[hi].first) { put(index, bid); ++bi; }
                else if (delta_heads[hi].first < bname) { put(index, delta_heads[hi].second); ++hi; }
                else { put(index, delta_heads[hi].second); ++bi; ++hi; }
                ++written;
            }
            for (; bi < n; ++bi) {
                const auto bid = entry(dir + bi * 8);
                if (!bid || !base(bid)) damaged();
                put(index, bid);
                ++written;
            }
            for (; hi < delta_heads.size(); ++hi) {
                put(index, delta_heads[hi].second);
                ++written;
            }
            return written;
        };
        const auto key_total = write_heads(false);
        const auto session_total = write_heads(true);
        put(index, static_cast<std::uint64_t>(term_offsets.size()));
        put(index, key_total);
        put(index, session_total);
        for (const auto& stat : stats) {
            put(index, stat.count);
            put(index, stat.length);
        }
        index += "TRSREAD3";
        const auto overhead = snapshot_header + snapshot_footer;
        if (prefix_end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - overhead ||
            index.size() > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - prefix_end - overhead)
            throw std::overflow_error(".teresis checkpoint offset overflow");
        replace_generation([&](int fd) {
            auto index_crc = index_checksum(index);
            std::size_t cursor = 0, dest = 0;
            for (const auto& gap : gaps) {
                write_at(fd, {map.data + cursor, gap.start - cursor}, dest);
                dest += gap.start - cursor;
                cursor = gap.end;
            }
            write_at(fd, {map.data + cursor, end - cursor}, dest);
#if defined(__linux__)
            // The source is read-only MAP_SHARED and fully copied. Release its
            // page mappings before scanning the replacement, without evicting
            // pages from other readers or losing the ability to retry on error.
            (void)madvise(const_cast<char*>(map.data), end, MADV_DONTNEED);
#endif
            Mapping prefix;
            prefix.grow(fd, prefix_end);
            // Check the copied log against *existing* checksums before
            // sealing it. A contiguous old prefix needs just one fast CRC.
            // Legacy logs with intervening indexes require frame validation.
            const std::string_view log(prefix.data, prefix_end);
            if (!log.starts_with(frame_header == checked_header ? magic : legacy_magic)) damaged();
            auto remaining = log.substr(magic.size());
            std::size_t verified = 0;
            if (previous && !gaps.empty() && gaps.front().start == mapped_prefix) {
                if (mapped_prefix > log.size() ||
                    snapshot_checksum(log.substr(0, mapped_prefix)) != previous->prefix_crc) damaged();
                remaining = log.substr(mapped_prefix);
                verified = checkpoint_records;
            }
            while (!remaining.empty()) {
                if (!committed_frame(remaining, frame_header)) damaged();
                const auto size = read_le<std::uint32_t>(remaining.data());
                remaining.remove_prefix(frame_header + size + commit.size());
                ++verified;
            }
            if (verified != count) damaged();
            std::string header(snapshot_magic);
            put(header, static_cast<std::uint64_t>(index.size()));
            put(header, snapshot_checksum(log));
            put(header, index_crc.get());
            put(header, snapshot_checksum(header));
            put(header, std::uint32_t{0});
            std::string footer;
            put(footer, static_cast<std::uint64_t>(prefix_end));
            footer += snapshot_commit;
            write_at(fd, header, prefix_end);
            write_at(fd, index, prefix_end + snapshot_header);
            write_at(fd, footer, prefix_end + snapshot_header + index.size());
        }, /*trust_just_written_snapshot=*/true);
    }

    void clear_index() {
        tail_contradiction = false;
        recent_queries.clear();
        records = std::vector<Record>(1);
        std::vector<float>{}.swap(extra_norms);
        std::vector<std::uint8_t>{}.swap(live_flags);
        decltype(base_df_delta){}.swap(base_df_delta);
        decltype(keys){}.swap(keys);
        decltype(sessions){}.swap(sessions);
        decltype(postings){}.swap(postings);
        decltype(revisions){}.swap(revisions);
        decltype(new_outgoing){}.swap(new_outgoing);
        decltype(tail_incoming){}.swap(tail_incoming);
        decltype(new_neighbors){}.swap(new_neighbors);
        snapshot_v3 = false;
        pending_lexical = false;
        mapped_index = mapped_index_size = mapped_prefix = 0;
        flags_dir = lengths_dir = vecs_dir = dirs_start = 0;
        checkpoint_records = dimension = term_count = key_count = session_count = 0;
        end = checkpoint_end = magic.size();
        stats = {};
    }

    inline bool visible(Id id, bool stale) const {
        if (base(id)) {
            if (snapshot_v3) {
                const auto f = active_flags_ptr()[id - 1];
                return (f & (stale ? 1u : 2u)) != 0;
            }
            const auto [by, hops] = revision(id);
            return !by && (stale || !hops);
        }
        const auto& r = tail(id);
        return !r.superseded_by && (stale || !r.stale_hops);
    }

    std::string_view content(Id id) const {
        if (base(id)) {
            auto r = snapshot_record(id);
            const auto offset = r.number<std::uint64_t>();
            const auto size = r.number<std::uint32_t>();
            if (offset > mapped_prefix || size > mapped_prefix - offset) corrupt();
            return {map.data + offset, size};
        }
        const auto& r = tail(id);
        return {map.data + r.text_offset, r.text_size};
    }

    std::optional<float> dense(Id id, const PackedQuery& query) const {
        if (base(id)) {
            if (snapshot_v3) {
                const char* vp = map.data + mapped_index + vecs_dir + (id - 1) * 16;
                const auto count = read_le<std::uint32_t>(vp + 12);
                if (!count) return {};
                const auto offset = read_le<std::uint64_t>(vp);
                if (count > max_vectors || offset > mapped_prefix || count * dimension > mapped_prefix - offset) corrupt();
                if (count == 1) {
                    const float n0 = std::bit_cast<float>(read_le<std::uint32_t>(vp + 8));
                    return query.score(reinterpret_cast<const std::int8_t*>(map.data + offset), 1,
                                       [n0](std::size_t) { return n0; });
                }
            }
            auto r = snapshot_record(id);
            r.take(20);
            const auto count = r.number<std::uint32_t>();
            if (!count) return {};
            const auto offset = r.number<std::uint64_t>();
            if (count > max_vectors || offset > mapped_prefix || count * dimension > mapped_prefix - offset) corrupt();
            r.take(20);
            const auto norms = r.take(count * 4);
            return query.score(reinterpret_cast<const std::int8_t*>(map.data + offset), count, [&](std::size_t i) {
                return std::bit_cast<float>(read_le<std::uint32_t>(norms.data() + i * 4));
            });
        }
        const auto& r = tail(id);
        if (!r.vector_count) return {};
        return query.score(reinterpret_cast<const std::int8_t*>(map.data + r.vector_offset), r.vector_count,
                           [&](std::size_t i) { return i == 0 ? r.norm0 : extra_norms[r.extra_norms_offset + i - 1]; });
    }

    template <typename Emit>
    void scan_dense_all(const PackedQuery& packed, bool include_stale, Emit&& emit) const {
        const auto total_records = record_count();
        const std::size_t dim = packed.dim;
        if (snapshot_v3 && packed.packed.size() == 1 && checkpoint_records > 0) {
            const auto* flags = active_flags_ptr();
            const char* vecs = map.data + mapped_index + vecs_dir;
            const auto* qa = packed.packed[0].data();
            const float qnorm = packed.norms[0];
            const auto dot_batch = packed.dot_batch;
            const auto dot1 = packed.dot;
            const std::uint8_t vis_mask = include_stale ? 1u : 2u;
            const std::uint8_t fast_mask = static_cast<std::uint8_t>(vis_mask | 0x0Cu);
            const std::uint8_t any_vec_mask = static_cast<std::uint8_t>(vis_mask | 0x04u);

            constexpr std::size_t kChunk = 64;
            Id b_ids[kChunk];
            const std::int8_t* b_ptrs[kChunk];
            float b_norms[kChunk];
            float b_sims[kChunk];
            std::size_t bn = 0;

            auto flush_chunk = [&] {
                if (!bn) return;
                dot_batch(qa, b_ptrs, b_norms, bn, dim, qnorm, b_sims);
                for (std::size_t j = 0; j < bn; ++j) emit(b_ids[j], b_sims[j]);
                bn = 0;
            };

            for (Id id = 1; id <= checkpoint_records; ++id) {
                const auto f = flags[id - 1];
                if ((f & fast_mask) == fast_mask) {
                    const char* vp = vecs + (id - 1) * 16;
                    const auto offset = read_le<std::uint64_t>(vp);
                    if (offset > mapped_prefix || dim > mapped_prefix - offset) corrupt();
                    b_ids[bn] = id;
                    b_ptrs[bn] = reinterpret_cast<const std::int8_t*>(map.data + offset);
                    b_norms[bn] = std::bit_cast<float>(read_le<std::uint32_t>(vp + 8));
                    if (++bn == kChunk) flush_chunk();
                } else if ((f & any_vec_mask) == any_vec_mask) {
                    flush_chunk();
                    if (const auto s = dense(id, packed)) emit(id, *s);
                }
            }
            flush_chunk();
            for (Id id = checkpoint_records + 1; id <= total_records; ++id) {
                if (!visible(id, include_stale)) continue;
                const auto& r = tail(id);
                if (!r.vector_count) continue;
                if (r.vector_count == 1) {
                    const auto* b = reinterpret_cast<const std::int8_t*>(map.data + r.vector_offset);
                    const float sim = std::clamp(static_cast<float>(dot1(qa, b, dim)) * qnorm * r.norm0, -1.0f, 1.0f);
                    emit(id, sim);
                } else if (const auto s = dense(id, packed)) {
                    emit(id, *s);
                }
            }
            return;
        }
        if (snapshot_v3 && checkpoint_records > 0) {
            const auto* flags = active_flags_ptr();
            const char* vecs = map.data + mapped_index + vecs_dir;
            const std::uint8_t vis_mask = include_stale ? 1u : 2u;
            const std::uint8_t fast_mask = static_cast<std::uint8_t>(vis_mask | 0x0Cu);
            const std::uint8_t any_vec_mask = static_cast<std::uint8_t>(vis_mask | 0x04u);
            for (Id id = 1; id <= checkpoint_records; ++id) {
                const auto f = flags[id - 1];
                if ((f & fast_mask) == fast_mask) {
                    const char* vp = vecs + (id - 1) * 16;
                    const auto offset = read_le<std::uint64_t>(vp);
                    if (offset > mapped_prefix || dim > mapped_prefix - offset) corrupt();
                    const float norm0 = std::bit_cast<float>(read_le<std::uint32_t>(vp + 8));
                    const auto* b = reinterpret_cast<const std::int8_t*>(map.data + offset);
                    emit(id, packed.score(b, 1, [norm0](std::size_t) { return norm0; }));
                } else if ((f & any_vec_mask) == any_vec_mask) {
                    if (const auto s = dense(id, packed)) emit(id, *s);
                }
            }
            for (Id id = checkpoint_records + 1; id <= total_records; ++id) {
                if (!visible(id, include_stale)) continue;
                if (const auto score = dense(id, packed)) emit(id, *score);
            }
            return;
        }
        for (Id id = 1; id <= total_records; ++id) {
            if (!visible(id, include_stale)) continue;
            if (const auto score = dense(id, packed)) emit(id, *score);
        }
    }

    inline std::uint32_t document_length(Id id) const {
        if (!base(id)) return tail(id).length;
        if (snapshot_v3) return read_le<std::uint32_t>(map.data + mapped_index + lengths_dir + (id - 1) * 4);
        auto r = snapshot_record(id);
        r.take(44);
        return r.number<std::uint32_t>();
    }

    Id neighbor(Id id, int direction) const {
        if (!base(id)) return direction > 0 ? tail(id).next : tail(id).previous;
        if (direction > 0 && !new_neighbors.empty()) {
            if (const auto it = new_neighbors.find(id); it != new_neighbors.end()) return it->second;
        }
        const auto next = entry(neighbors_dir + (id - 1) * 16 + (direction > 0 ? 8 : 0));
        if (next > checkpoint_records || (next && (direction > 0 ? next <= id : next >= id))) corrupt();
        return next;
    }

    struct MappedPostings {
        std::string_view word;
        std::string_view list;
        std::uint32_t df_all = 0;
        std::uint32_t df_active = 0;
        std::uint32_t df_current = 0;
        std::uint8_t flags = 0;
    };

    struct PostingList {
        const std::vector<Posting>* owned = nullptr;
        std::string_view mapped;
        std::uint32_t df_all = 0;
        std::uint32_t df_active = 0;
        std::uint32_t df_current = 0;
        std::uint8_t flags = 0;
        bool has_v3_df = false;
        bool empty() const { return !owned && mapped.empty(); }
        template <typename Visit>
        void each(Visit visit) const {
            const char* p = mapped.data();
            if (flags & 1u) {
                const std::size_t n = mapped.size() / 8;
                for (std::size_t i = 0; i < n; ++i, p += 8)
                    visit(Posting{read_le<std::uint32_t>(p), read_le<std::uint16_t>(p + 4), read_le<std::uint16_t>(p + 6)});
            } else {
                const std::size_t n = mapped.size() / 12;
                for (std::size_t i = 0; i < n; ++i, p += 12)
                    visit(Posting{read_le<std::uint32_t>(p), read_le<std::uint32_t>(p + 4), read_le<std::uint32_t>(p + 8)});
            }
            if (owned) for (const auto& hit : *owned) visit(hit);
        }
    };

    MappedPostings mapped_postings(std::size_t pos) const {
        const auto offset = entry(terms_dir + pos * 8);
        if (offset >= dirs_start) corrupt();
        Reader in{snapshot().substr(offset, dirs_start - offset)};
        const auto word = in.take(in.number<std::uint32_t>());
        const auto count = in.number<std::uint32_t>();
        if (count > checkpoint_records) corrupt();
        std::uint32_t df_act = 0, df_cur = 0;
        std::uint8_t flags = 0;
        if (snapshot_v3) {
            df_act = in.number<std::uint32_t>();
            df_cur = in.number<std::uint32_t>();
            flags = in.number<std::uint8_t>();
            if (df_act > count || df_cur > df_act) corrupt();
        }
        const std::size_t stride = (flags & 1u) ? 8u : 12u;
        return {word, in.take(static_cast<std::size_t>(count) * stride), count, df_act, df_cur, flags};
    }

    PostingList posting_list(std::string_view term) const {
        const auto it = postings.find(term);
        const auto* delta = it == postings.end() ? nullptr : &it->second;
        auto lo = std::size_t{0};
        auto hi = term_count;
        const char* base_ptr = map.data + mapped_index;
        while (lo < hi) {
            const auto mid = lo + (hi - lo) / 2;
            const auto offset = read_le<std::uint64_t>(base_ptr + terms_dir + mid * 8);
            if (offset >= dirs_start || dirs_start - offset < 4) corrupt();
            const auto wlen = read_le<std::uint32_t>(base_ptr + offset);
            if (wlen > dirs_start - offset - 4) corrupt();
            const std::string_view word(base_ptr + offset + 4, wlen);
            if (word < term) lo = mid + 1;
            else if (word > term) hi = mid;
            else {
                const auto mp = mapped_postings(mid);
                return {delta, mp.list, mp.df_all, mp.df_active, mp.df_current, mp.flags, snapshot_v3};
            }
        }
        return {delta, {}, 0, 0, 0, 0, snapshot_v3};
    }

    void index(Id id) {
        // Both local writes and replay of another writer's tail pass here
        // under exclusive access. Even unrelated records can change IDF.
        recent_queries.clear();
        index_buf_c.clear();
        index_buf_k.clear();
        scan_words(content(id), false, [&](std::string&& w) { index_buf_c.push_back(porter(std::move(w))); });
        tail(id).length = static_cast<std::uint32_t>(index_buf_c.size());
        const auto key_sv = label(id, false);
        if (!key_sv.empty()) {
            scan_words(key_sv, false, [&](std::string&& w) { index_buf_k.push_back(porter(std::move(w))); });
        }
        const auto pid = static_cast<std::uint32_t>(id);
        std::sort(index_buf_c.begin(), index_buf_c.end());
        if (index_buf_k.empty()) {
            for (std::size_t i = 0; i < index_buf_c.size();) {
                std::size_t j = i + 1;
                while (j < index_buf_c.size() && index_buf_c[j] == index_buf_c[i]) ++j;
                postings[index_buf_c[i]].push_back({pid, static_cast<std::uint32_t>(j - i), 0});
                i = j;
            }
            return;
        }
        std::sort(index_buf_k.begin(), index_buf_k.end());
        std::size_t ic = 0, ik = 0;
        while (ic < index_buf_c.size() || ik < index_buf_k.size()) {
            const bool take_c = ik == index_buf_k.size() ||
                                (ic < index_buf_c.size() && index_buf_c[ic] <= index_buf_k[ik]);
            const std::string& term = take_c ? index_buf_c[ic] : index_buf_k[ik];
            std::uint32_t tc = 0, tk = 0;
            if (ic < index_buf_c.size() && index_buf_c[ic] == term) {
                const auto s = ic;
                while (ic < index_buf_c.size() && index_buf_c[ic] == term) ++ic;
                tc = static_cast<std::uint32_t>(ic - s);
            }
            if (ik < index_buf_k.size() && index_buf_k[ik] == term) {
                const auto s = ik;
                while (ik < index_buf_k.size() && index_buf_k[ik] == term) ++ik;
                tk = static_cast<std::uint32_t>(ik - s);
            }
            postings[term].push_back({pid, tc, tk});
        }
    }

    std::vector<Hit> lexical(std::string_view text, std::size_t k, bool stale, bool expand = false,
                             bool history = false) const {
        const auto [total, length] = stats[history ? 0 : stale ? 1 : 2];
        const auto size = record_count() + 1;
        if (!total) return {};
        const double avg = length ? static_cast<double>(length) / total : 1;
        const double b = std::clamp(0.35 + 0.35 * (avg - 50) / 100, 0.35, 0.70);
        const double c0 = 1.2 * (1.0 - b);
        const double c1 = 1.2 * b / avg;
        const std::size_t sparse_cap = std::max<std::size_t>(256, size / 8);

        const auto eligible = [&](Id id) {
            if (!id || id >= size) corrupt();
            return history || visible(id, stale);
        };
        const auto df_of = [&](std::string_view term, const PostingList& list) -> double {
            if (list.empty()) return 0.0;
            if (list.has_v3_df) {
                std::int64_t count = 0;
                if (!list.mapped.empty()) {
                    if (history) {
                        count = list.df_all;
                    } else {
                        count = stale ? list.df_active : list.df_current;
                        if (!base_df_delta.empty()) {
                            if (const auto it = base_df_delta.find(term); it != base_df_delta.end())
                                count += stale ? it->second.active : it->second.current;
                        }
                    }
                }
                if (list.owned) {
                    for (const auto& hit : *list.owned) count += eligible(hit.id);
                }
                return static_cast<double>(count);
            }
            double count = 0;
            list.each([&](const Posting& hit) { count += eligible(hit.id); });
            return count;
        };
        const std::uint8_t* flags_ptr = snapshot_v3 ? active_flags_ptr() : nullptr;
        const char* lengths_ptr = snapshot_v3 ? (map.data + mapped_index + lengths_dir) : nullptr;
        const std::uint8_t vis_mask = stale ? 1u : 2u;

        // L1-resident BM25 tf-norm LUT (16 KiB) built lazily only for non-trivial posting lists.
        double lut[4][512];
        bool lut_ready = false;
        const auto ensure_lut = [&]() {
            if (lut_ready) return;
            std::memset(lut[0], 0, sizeof(lut[0]));
            for (int tc = 1; tc <= 3; ++tc) {
                const double num = 2.2 * tc;
                for (int dl = 0; dl < 512; ++dl) lut[tc][dl] = num / (tc + (c0 + c1 * dl));
            }
            lut_ready = true;
        };

        const auto accumulate = [&](const PostingList& list, double idf, float* dest,
                                    std::vector<std::uint32_t>& touched, bool& dense_mode,
                                    bool& dirty_flag) {
            const double idf22 = idf * 2.2;
            const double idf33 = idf * 3.3;
            dirty_flag = true;
            const bool is_p8 = (list.flags & 1u) != 0;
            const std::size_t mapped_n = list.mapped.empty() ? 0 : (is_p8 ? (list.mapped.size() / 8) : (list.mapped.size() / 12));
            const std::size_t owned_n = list.owned ? list.owned->size() : 0;
            if (!lut_ready && mapped_n + owned_n >= 256) ensure_lut();
            auto add_hit_sparse = [&](std::uint32_t id, std::uint32_t tc, std::uint32_t tk, std::uint32_t dlen) {
                float delta;
                if (lut_ready && tk == 0 && tc <= 3 && dlen < 512) {
                    delta = static_cast<float>(idf * lut[tc][dlen]);
                } else {
                    double d = tc ? idf22 * tc / (tc + (c0 + c1 * dlen)) : 0.0;
                    if (tk) d += idf33 * tk / (tk + 1.2);
                    delta = static_cast<float>(d);
                }
                const float prev = dest[id];
                const float next = prev + delta;
                if (prev == 0.0f && next > 0.0f && !dense_mode) {
                    if (touched.size() < sparse_cap) touched.push_back(id);
                    else dense_mode = true;
                }
                dest[id] = next;
            };
            if (mapped_n) {
                const char* p = list.mapped.data();
                const bool no_key = (list.flags & 2u) != 0;
                const std::size_t n = mapped_n;
                if (!dense_mode && touched.size() + n >= sparse_cap) dense_mode = true;
                if (snapshot_v3 && is_p8 && dense_mode) {
                    ensure_lut();
                    if (no_key && !history) {
                        for (std::size_t i = 0; i < n; ++i, p += 8) {
                            const auto id = read_le<std::uint32_t>(p);
                            if (id - 1u >= checkpoint_records) corrupt();
                            if (flags_ptr[id - 1] & vis_mask) {
                                const auto tc = read_le<std::uint16_t>(p + 4);
                                const auto dl = read_le<std::uint32_t>(lengths_ptr + (id - 1) * 4);
                                if (tc <= 3 && dl < 512) dest[id] += static_cast<float>(idf * lut[tc][dl]);
                                else dest[id] += static_cast<float>(idf22 * tc / (tc + (c0 + c1 * dl)));
                            }
                        }
                    } else if (no_key && history) {
                        for (std::size_t i = 0; i < n; ++i, p += 8) {
                            const auto id = read_le<std::uint32_t>(p);
                            if (id - 1u >= checkpoint_records) corrupt();
                            const auto tc = read_le<std::uint16_t>(p + 4);
                            const auto dl = read_le<std::uint32_t>(lengths_ptr + (id - 1) * 4);
                            if (tc <= 3 && dl < 512) dest[id] += static_cast<float>(idf * lut[tc][dl]);
                            else dest[id] += static_cast<float>(idf22 * tc / (tc + (c0 + c1 * dl)));
                        }
                    } else {
                        for (std::size_t i = 0; i < n; ++i, p += 8) {
                            const auto id = read_le<std::uint32_t>(p);
                            if (id - 1u >= checkpoint_records) corrupt();
                            if (history || (flags_ptr[id - 1] & vis_mask)) {
                                const auto tc = read_le<std::uint16_t>(p + 4);
                                const auto tk = read_le<std::uint16_t>(p + 6);
                                const auto dl = tc ? read_le<std::uint32_t>(lengths_ptr + (id - 1) * 4) : 0u;
                                if (tk == 0 && tc <= 3 && dl < 512) {
                                    dest[id] += static_cast<float>(idf * lut[tc][dl]);
                                } else {
                                    double d = tc ? idf22 * tc / (tc + (c0 + c1 * dl)) : 0.0;
                                    if (tk) d += idf33 * tk / (tk + 1.2);
                                    dest[id] += static_cast<float>(d);
                                }
                            }
                        }
                    }
                } else if (snapshot_v3 && is_p8) {
                    for (std::size_t i = 0; i < n; ++i, p += 8) {
                        const auto id = read_le<std::uint32_t>(p);
                        if (id - 1u >= checkpoint_records) corrupt();
                        if (history || (flags_ptr[id - 1] & vis_mask)) {
                            const auto tc = read_le<std::uint16_t>(p + 4);
                            const auto tk = read_le<std::uint16_t>(p + 6);
                            const auto dl = tc ? read_le<std::uint32_t>(lengths_ptr + (id - 1) * 4) : 0u;
                            add_hit_sparse(id, tc, tk, dl);
                        }
                    }
                } else if (snapshot_v3) {
                    for (std::size_t i = 0; i < n; ++i, p += 12) {
                        const auto id = read_le<std::uint32_t>(p);
                        if (id - 1u >= checkpoint_records) corrupt();
                        if (history || (flags_ptr[id - 1] & vis_mask)) {
                            const auto tc = read_le<std::uint32_t>(p + 4);
                            const auto tk = read_le<std::uint32_t>(p + 8);
                            const auto dl = tc ? read_le<std::uint32_t>(lengths_ptr + (id - 1) * 4) : 0u;
                            add_hit_sparse(id, tc, tk, dl);
                        }
                    }
                } else {
                    for (std::size_t i = 0; i < n; ++i, p += 12) {
                        const auto id = read_le<std::uint32_t>(p);
                        if (!eligible(id)) continue;
                        const auto tc = read_le<std::uint32_t>(p + 4);
                        const auto tk = read_le<std::uint32_t>(p + 8);
                        add_hit_sparse(id, tc, tk, tc ? document_length(id) : 0u);
                    }
                }
            }
            if (list.owned) {
                for (const auto& hit : *list.owned) {
                    if (!eligible(hit.id)) continue;
                    add_hit_sparse(hit.id, hit.content, hit.key, hit.content ? tail(hit.id).length : 0u);
                }
            }
        };

        return lexical_rank<PostingList>(text, k, stale, expand, total, size, sparse_cap,
            [&](std::string_view term) { return posting_list(term); }, df_of, accumulate,
            [&](Id id) { return content(id); }, [&](Id id, int direction) { return neighbor(id, direction); },
            [&](Id id, bool allow_stale) { return visible(id, allow_stale); });
    }

    explicit Impl(const std::string& file_path, bool readonly, Id last)
        : path(std::filesystem::absolute(file_path)), read_only(readonly || last), horizon(last) {
        if (file_path.empty() || file_path.find('\0') != std::string::npos)
            throw std::invalid_argument("invalid .teresis path");
        // Clean opens need only the shared generation lock. Create or recover
        // only after acquiring the stable writer lease and rechecking.
        read_view();
        if (!read_only && (file.fd < 0 || observed != end)) {
            File writer(open_writer());
            if (lock_file(writer.fd, LOCK_EX | LOCK_NB)) write_view();
            else if (observed < magic.size()) throw std::runtime_error(".teresis writer busy");
        }
        if (observed < magic.size()) throw std::runtime_error("missing .teresis header");
        if (horizon && record_count() != horizon) throw std::invalid_argument("no such commit in this store");
    }

    int open_writer() const {
        return open((path + ".lock").c_str(), O_RDWR | O_CREAT | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW, 0600);
    }

    bool is_view_current() const {
        struct stat info{};
        if (file.fd < 0) {
            if (!read_only && lstat(path.c_str(), &info) < 0 && errno == ENOENT) return true;
            return false;
        }
        // The shared lock and open descriptor pin this inode's immutable prefix.
        if (horizon) return true;
        if (fstat(file.fd, &info) < 0) io_error("fstat .teresis");
        check_generation(info);
        return info.st_nlink != 0 && static_cast<std::size_t>(info.st_size) == observed;
    }

    struct ReaderGuard {
        const Impl* impl;
        ReaderGuard* prev;
    };
    static inline thread_local ReaderGuard* active_readers = nullptr;

    static bool thread_holds_read(const Impl* ptr) noexcept {
        for (const auto* g = active_readers; g; g = g->prev)
            if (g->impl == ptr) return true;
        return false;
    }

    // Replay validates every frame and maintains revisions and counts immediately.
    // Until first text use, tail lengths are zero, so revisions only adjust
    // mapped lengths. Charge each tail length once against its final visibility.
    void finish_lexical() {
        if (!pending_lexical) return;
        healthy = false;  // Never expose a partially built index after allocation failure.
        for (Id id = checkpoint_records + 1; id <= record_count(); ++id) {
            index(id);
            const auto& row = tail(id);
            stats[0].length += row.length;
            if (row.superseded_by) continue;
            stats[1].length += row.length;
            if (!row.stale_hops) stats[2].length += row.length;
        }
        pending_lexical = false;
        healthy = true;
    }

    struct Access {
        Impl& s;
        std::size_t shared_slot = 0;
        bool holds_shared = false;
        bool holds_unique = false;
        std::optional<File> writer;
        ReaderGuard reader_node{};
        bool reentrant_writer = false;
        bool owns_writer_thread = false;
        bool pushed_reader = false;
        enum class Mode { read, lexical, write };
        explicit Access(Impl& state, Mode mode = Mode::read) : s(state) {
            const bool write = mode == Mode::write;
            // An inherited mutex may have been owned by a vanished thread.
            if (current_fork_generation() != s.owner_fork)
                throw std::runtime_error("cannot use an inherited .teresis handle after fork");
            const auto me = std::this_thread::get_id();
            if (s.writer_thread.load(std::memory_order_acquire) == me) {
                s.check();
                if (write) {
                    if (s.read_only) throw std::runtime_error(".teresis handle is read-only");
                    if (s.running_tool) throw std::runtime_error("cannot write from a tool callback");
                }
                ++s.access_depth;
                reentrant_writer = true;
                return;
            }
            if (write) {
                if (thread_holds_read(&s)) throw std::runtime_error("cannot write while holding a read access");
                s.rw_mutex.lock();
                holds_unique = true;
                try {
                    s.check();
                    if (s.read_only) throw std::runtime_error(".teresis handle is read-only");
                    if (s.running_tool) throw std::runtime_error("cannot write from a tool callback");
                    writer.emplace(s.open_writer());
                    if (!lock_file(writer->fd, LOCK_EX | LOCK_NB)) throw std::runtime_error(".teresis writer busy");
                    s.write_view();
                    s.finish_lexical();
                    s.writer_thread.store(me, std::memory_order_release);
                    owns_writer_thread = true;
                    ++s.access_depth;
                } catch (...) {
                    writer.reset();
                    s.rw_mutex.unlock();
                    holds_unique = false;
                    throw;
                }
                return;
            }
            if (thread_holds_read(&s)) {
                s.check();
                return;
            }
            for (;;) {
                shared_slot = s.rw_mutex.lock_shared();
                holds_shared = true;
                try {
                    s.check();
                    if (s.is_view_current() && (mode != Mode::lexical || !s.pending_lexical)) break;
                } catch (...) {
                    s.rw_mutex.unlock_shared(shared_slot);
                    holds_shared = false;
                    throw;
                }
                s.rw_mutex.unlock_shared(shared_slot);
                holds_shared = false;
                s.rw_mutex.lock();
                try {
                    s.check();
                    s.read_view();
                    if (mode == Mode::lexical) s.finish_lexical();
                } catch (...) {
                    s.rw_mutex.unlock();
                    throw;
                }
                s.rw_mutex.unlock();
            }
            reader_node = {&s, active_readers};
            active_readers = &reader_node;
            pushed_reader = true;
        }
        ~Access() {
            if (pushed_reader) {
                active_readers = reader_node.prev;
            } else if (reentrant_writer) {
                --s.access_depth;
            } else if (owns_writer_thread) {
                --s.access_depth;
                s.writer_thread.store(std::thread::id{}, std::memory_order_release);
            }
            writer.reset();
            if (holds_shared) s.rw_mutex.unlock_shared(shared_slot);
            if (holds_unique) s.rw_mutex.unlock();
        }
    };

    static void check_generation(const struct stat& info) {
        if (!S_ISREG(info.st_mode) || info.st_nlink > 1)
            throw std::invalid_argument(".teresis requires a regular file without hard links");
    }

    void install(File& fresh, const struct stat& info, bool verify_crc = true) {
        std::swap(file.fd, fresh.fd);
        map.reset();
        permissions = info.st_mode & 0777;
        observed = quarantined = 0;
        quarantine_saved = false;
        frame_header = checked_header;
        clear_index();
        if (info.st_size < static_cast<off_t>(magic.size())) {
            if (info.st_size) {
                map.grow(file.fd, info.st_size);
                const std::string_view prefix(map.data, info.st_size);
                if (!magic.starts_with(prefix) && !legacy_magic.starts_with(prefix)) corrupt();
            }
            observed = info.st_size;
            return;
        }
        map.grow(file.fd, info.st_size);
        const std::string_view signature(map.data, magic.size());
        if (signature == legacy_magic) frame_header = legacy_header;
        else if (signature != magic) corrupt();
        restore_snapshot(info.st_size, verify_crc);
        // An index written later already contains later revisions. Replay the log instead.
        if (horizon && checkpoint_records > horizon) clear_index();
    }

    bool interrupted_snapshot = false;

    void read_view() {
        struct stat info{};
        if (file.fd >= 0) {
            if (fstat(file.fd, &info) < 0) io_error("fstat .teresis");
            check_generation(info);
            if (info.st_nlink) {
                const auto length = static_cast<std::size_t>(info.st_size);
                if (observed == length) return;
                healthy = false;
                if (length < std::max(observed, end))
                    throw std::runtime_error(".teresis was truncated outside the engine");
                observe(length);
                healthy = true;
                return;
            }
        }
        // Checkpoint/recovery rename unlinks the old inode. With hard links
        // excluded, fstat detects it without resolving the path on each read.
        const auto fd = open(path.c_str(), (read_only ? O_RDONLY : O_RDWR) | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0 && errno == ENOENT && file.fd < 0 && !read_only) return;
        File fresh(fd);
        // The shared lock excludes older, exclusive-only engines. It never
        // contends with a cooperating v1 writer.
        if (!lock_file(fresh.fd, LOCK_SH | LOCK_NB)) throw std::runtime_error(".teresis generation locked");
        if (fstat(fresh.fd, &info) < 0) io_error("fstat .teresis");
        check_generation(info);
        healthy = false;
        install(fresh, info);
        observe(info.st_size);
        healthy = true;
    }

    void observe(std::size_t length) {
        interrupted_snapshot = false;
        if (length >= magic.size()) {
            // Sampled size is only an upper bound. Validate complete markers
            // and checksums; leave an in-progress suffix unexposed. A
            // reader can classify (but never change) the bounded suffix.
            map.grow(file.fd, length);
            scan(length);
            const std::string_view suffix(map.data + end, length - end);
            quarantined = !horizon && !suffix.empty() && !interrupted_snapshot &&
                (suffix.starts_with(snapshot_magic) || !incomplete_tail(suffix, frame_header)) ? suffix.size() : 0;
        }
        observed = length;
    }

    void scan(std::size_t length) {
        while (length - end >= frame_header) {
            if (horizon && record_count() == horizon) break;
            const std::string_view tail(map.data + end, length - end);
            if (tail.starts_with(snapshot_magic)) {
                const auto header = snapshot_header_at(tail);
                if (!header) {
                    interrupted_snapshot = tail.size() < snapshot_header;
                    break;
                }
                if (header->size > tail.size() - snapshot_header ||
                    tail.size() - snapshot_header - header->size < snapshot_footer) {
                    interrupted_snapshot = true;
                    break;
                }
                const auto next = end + snapshot_header + header->size + snapshot_footer;
                Reader footer{tail.substr(snapshot_header + header->size, snapshot_footer)};
                if (footer.number<std::uint64_t>() != end || footer.rest != snapshot_commit) {
                    if (committed_frame(tail.substr(next - end), frame_header)) corrupt();
                    break;
                }
                end = next;  // Replaying the log does not depend on snapshot payload integrity.
                continue;
            }
            const std::string_view bytes(map.data + end, frame_header);
            if (!valid_header(bytes, frame_header)) break;
            Reader header{bytes};
            const auto size = header.number<std::uint32_t>();
            const auto crc = header.number<std::uint32_t>();
            if (size > max_payload || length - end - frame_header < size + commit.size()) break;
            const auto body = end + frame_header;
            if (std::string_view(map.data + body + size, commit.size()) != commit) break;
            if (checksum({map.data + body, size}) != crc) corrupt();
            if (records.size() == 1) pending_lexical = true;
            replay(body, size);
            end = body + size + commit.size();
        }
    }

    template <typename Write>
    void replace_generation(Write write, bool trust_just_written_snapshot = false) {
        // This staging name is reserved and only used under the writer lease.
        // A killed writer can leave it behind; readers never open it.
        const auto staging = path + ".pending";
        File fresh(open(staging.c_str(), O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600));
        try {
            if (!lock_file(fresh.fd, LOCK_SH | LOCK_NB)) throw std::runtime_error(".teresis staging file locked");
            if (file.fd >= 0 && fchmod(fresh.fd, permissions) < 0) io_error("chmod .teresis generation");
            write(fresh.fd);
            flush(fresh.fd);
            const auto parent = std::filesystem::path(path).parent_path();
            File directory(open(parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
            if (rename(staging.c_str(), path.c_str()) < 0) io_error("publish .teresis generation");
            healthy = false;
            flush(directory.fd, true);
            struct stat info{};
            if (fstat(fresh.fd, &info) < 0) io_error("fstat .teresis generation");
            install(fresh, info, !trust_just_written_snapshot);
            observe(info.st_size);
            healthy = true;
        } catch (...) {
            unlink(staging.c_str());
            throw;
        }
    }

    void write_view() {
        // Reclaim unpublished staging bytes even if the next write is an
        // append. The lease rules out an active checkpoint at this name.
        if (unlink((path + ".pending").c_str()) < 0 && errno != ENOENT) io_error("remove stale .teresis generation");
        read_view();
        if (observed < magic.size()) {
            replace_generation([&](int fd) { write_at(fd, magic, 0); });
        } else if (observed != end) {
            // Only the writer can repair or persist a copy of the suffix.
            if (!quarantined) {
                replace_generation([&](int fd) { write_at(fd, {map.data, end}, 0); });
            } else if (!quarantine_saved) {
                quarantine(path, {map.data + end, quarantined});
                const auto parent = std::filesystem::path(path).parent_path();
                File directory(open(parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
                flush(directory.fd, true);
                quarantine_saved = true;
            }
        }
    }

    void check() const {
        if (current_fork_generation() != owner_fork)
            throw std::runtime_error("cannot use an inherited .teresis handle after fork");
        if (!healthy) throw std::runtime_error(".teresis write failed; close and reopen");
    }

    static void quarantine(const std::string& path, std::string_view suffix) {
        const auto saved_path = path + ".recovery";
        const auto descriptor = open(saved_path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
        if (descriptor >= 0) {
            File saved(descriptor);
            struct stat info{};
            if (fstat(saved.fd, &info) < 0) io_error("fstat .teresis recovery file");
            if (!S_ISREG(info.st_mode) || static_cast<std::size_t>(info.st_size) != suffix.size())
                throw std::runtime_error("existing .teresis recovery file does not match the damaged suffix");
            Mapping copy;
            copy.grow(saved.fd, suffix.size());
            if (std::string_view(copy.data, suffix.size()) != suffix)
                throw std::runtime_error("existing .teresis recovery file does not match the damaged suffix");
            return;
        }
        if (errno != ENOENT) io_error("open .teresis recovery file");
        auto temporary = saved_path + "-XXXXXX";
#if defined(__APPLE__)
        File recovery(mkstemp(temporary.data()));
#else
        File recovery(mkostemp(temporary.data(), O_CLOEXEC));
#endif
        try {
#if defined(__APPLE__)
            if (fcntl(recovery.fd, F_SETFD, FD_CLOEXEC) < 0) io_error("set .teresis recovery close-on-exec");
#endif
            write_at(recovery.fd, suffix, 0);
            flush(recovery.fd);
            if (link(temporary.c_str(), saved_path.c_str()) < 0) io_error("publish .teresis recovery file");
        } catch (...) {
            unlink(temporary.c_str());
            throw;
        }
        if (unlink(temporary.c_str()) < 0) io_error("remove temporary .teresis recovery file");
    }

    Id latest(Id id, std::unordered_map<Id, Id>& cache) const {
        require(id);
        Id head = id;
        while (const auto by = revision(head).by) {
            if (const auto it = cache.find(head); it != cache.end()) {
                head = it->second;
                break;
            }
            head = by;
        }
        while (id != head && cache.emplace(id, head).second) id = revision(id).by;
        return head;
    }

    void add_edge(Id source, Id target, Relation relation) {
        if (relation == Relation::contradicts) tail_contradiction = true;
        const Edge edge{source, target, relation};
        new_outgoing[source].push_back(edge);
        tail_incoming[target].push_back(edge);
    }

    void rank_revised(std::vector<Hit>& hits, bool allow_unmatched) const {
        const auto stale_hops = [&](Id id) { return revision(id).hops; };
        const auto penalize = [](float score, std::uint32_t hops) {
            return hops ? score - std::abs(score) * 0.6f *
                                  std::ldexp(1.0f, -static_cast<int>(std::min(hops - 1, 24u))) : score;
        };
        std::unordered_map<Id, std::size_t> positions;
        // Vector scans emit increasing IDs and never insert unmatched hits.
        // Only hybrid results need a separate index as they grow.
        if (allow_unmatched)
            for (std::size_t i = 0; i < hits.size(); ++i) positions.emplace(hits[i].id, i);
        std::unordered_map<Id, Id> heads;
        std::vector<Id> path;
        const auto replacement_id = [&](Id source) {
            Id by = revision(source).by;
            // Vector hits often share long chains. Record every eighth link
            // on the way up to avoid a second walk or allocating per revision.
            // Once full, continue following uncached links as usual.
            constexpr std::size_t limit = 65536;
            path.clear();
            std::size_t depth = 0;
            while (by) {
                const auto next = revision(by).by;
                if (!next) break;
                if (!allow_unmatched) {
                    if (const auto it = heads.find(by); it != heads.end()) {
                        by = it->second;
                        break;
                    }
                    if (++depth % 8 == 0 && heads.size() + path.size() < limit) path.push_back(by);
                }
                by = next;
            }
            for (Id link : path) heads.emplace(link, by);
            return by;
        };
        const auto n = hits.size();
        for (std::size_t i = 0; i < n; ++i) {
            const auto id = hits[i].id;
            const auto hops = stale_hops(id);
            if (!hops) continue;
            const auto raw = hits[i].score;
            hits[i].score = penalize(raw, hops);
            if (hops != 1 || raw <= 0) continue;
            const auto promote = [&](Id source, Relation relation) {
                if (relation != Relation::derives) return;
                const auto by = replacement_id(source);
                if (!by || by == id) return;
                float replacement;
                if (!allow_unmatched) {
                    const auto it = std::lower_bound(hits.begin(), hits.end(), by,
                        [](const Hit& hit, Id target) { return hit.id < target; });
                    if (it == hits.end() || it->id != by) return;
                    replacement = it->score;
                } else {
                    const auto [pos, inserted] = positions.emplace(by, hits.size());
                    if (inserted) hits.push_back({by, penalize(raw * 0.95f, stale_hops(by))});
                    replacement = hits[pos->second].score;
                }
                hits[i].score = std::min(hits[i].score, replacement - 0.1f * std::abs(replacement));
            };
            each_edge(id, true, [&](const Edge& edge) { promote(edge.source, edge.relation); });
        }
    }

    void set_revision(Id id, Revision before, Revision after) {
        const auto length = document_length(id);
        std::int32_t d_active = 0;
        std::int32_t d_current = 0;
        for (std::size_t i = 1; i < stats.size(); ++i) {
            const bool was = !before.by && (i == 1 || !before.hops);
            const bool now = !after.by && (i == 1 || !after.hops);
            if (was && !now) {
                --stats[i].count;
                stats[i].length -= length;
                if (i == 1) d_active = -1; else d_current = -1;
            } else if (!was && now) {
                ++stats[i].count;
                stats[i].length += length;
                if (i == 1) d_active = 1; else d_current = 1;
            }
        }
        if (base(id)) {
            revisions[id] = after;
            if (snapshot_v3) {
                if (live_flags.empty()) {
                    const auto* src = reinterpret_cast<const std::uint8_t*>(map.data + mapped_index + flags_dir);
                    live_flags.assign(src, src + checkpoint_records);
                }
                auto& f = live_flags[id - 1];
                f = static_cast<std::uint8_t>((f & ~3u) | (!after.by ? 1u : 0u) | ((!after.by && !after.hops) ? 2u : 0u));
                if (d_active || d_current) {
                    index_buf_c.clear();
                    scan_words(content(id), false, [&](std::string&& w) { index_buf_c.push_back(porter(std::move(w))); });
                    const auto key_sv = label(id, false);
                    if (!key_sv.empty())
                        scan_words(key_sv, false, [&](std::string&& w) { index_buf_c.push_back(porter(std::move(w))); });
                    std::sort(index_buf_c.begin(), index_buf_c.end());
                    index_buf_c.erase(std::unique(index_buf_c.begin(), index_buf_c.end()), index_buf_c.end());
                    for (const auto& term : index_buf_c) {
                        auto& delta = base_df_delta[term];
                        delta.active += d_active;
                        delta.current += d_current;
                    }
                }
            }
        } else {
            tail(id).superseded_by = after.by;
            tail(id).stale_hops = after.hops;
        }
    }

    void revise(Id id, Id by) {
        const auto old = revision(id);
        set_revision(id, old, {by, old.hops});
        add_edge(id, by, Relation::supersedes);
        std::queue<std::pair<Id, std::uint32_t>> pending;
        pending.emplace(id, 0);
        while (!pending.empty()) {
            const auto [source, hops] = pending.front();
            pending.pop();
            each_edge(source, false, [&](const Edge& edge) {
                if (edge.relation != Relation::derives) return;
                const auto dest = revision(edge.target);
                if (dest.by || (dest.hops && dest.hops <= hops + 1)) return;
                set_revision(edge.target, dest, {0, hops + 1});
                pending.emplace(edge.target, hops + 1);
            });
        }
    }

    void replay(std::size_t body, std::size_t size) {
        Reader input{{map.data + body, size}};
        const auto text_size = input.number<std::uint32_t>();
        const auto key_field = input.number<std::uint32_t>();
        const auto count = input.number<std::uint32_t>();
        const auto dim = input.number<std::uint32_t>();
        const auto links = input.number<std::uint32_t>();
        const auto replaces = input.number<Id>();
        if (frame_header == legacy_header && (key_field & has_session)) corrupt();
        const auto session_size = key_field & has_session ? input.number<std::uint32_t>() : 0;
        const Id id = record_count() + 1;
        if (!text_size || count > max_vectors || dim > max_dimension || (!count != !dim) ||
            (dim && dimension && dim != dimension) || replaces >= id ||
            (replaces && revision(replaces).by)) corrupt();
        Record record;
        record.text_offset = input.take(text_size).data() - map.data;
        record.text_size = text_size;
        record.key_offset = input.rest.data() - map.data;
        const auto key_sv = input.take(key_field & ~has_session);
        record.key_size = static_cast<std::uint32_t>(key_sv.size());
        if (!key_sv.empty()) {
            const auto old = head(key_sv);
            if (old && !revision(old).by && old != replaces) corrupt();
        }
        if (session_size) {
            const auto session_sv = input.take(session_size);
            record.session_size = session_size;
            record.previous = head(session_sv, true);
            if (record.previous) {
                if (base(record.previous)) new_neighbors[record.previous] = id;
                else tail(record.previous).next = id;
            }
            if (const auto it = sessions.find(session_sv); it != sessions.end()) it->second = id;
            else sessions.emplace(std::string(session_sv), id);
        }
        const auto packed = input.take(count * dim);
        record.vector_offset = packed.data() - map.data;
        record.vector_count = count;
        if (count >= 1) {
            record.norm0 = inverse_norm(reinterpret_cast<const std::int8_t*>(packed.data()), dim);
            if (count > 1) {
                record.extra_norms_offset = static_cast<std::uint32_t>(extra_norms.size());
                for (std::size_t i = 1; i < count; ++i)
                    extra_norms.push_back(inverse_norm(reinterpret_cast<const std::int8_t*>(packed.data()) + i * dim, dim));
            }
        }
        if (input.rest.size() != static_cast<std::size_t>(links) * (sizeof(Id) + sizeof(std::uint32_t))) corrupt();
        records.push_back(std::move(record));
        for (std::uint32_t i = 0; i < links; ++i) {
            const auto source = input.number<Id>();
            const auto relation = static_cast<Relation>(input.number<std::uint32_t>());
            if (!source || source >= id || !evidence_type(relation)) corrupt();
            add_edge(source, id, relation);
            if (relation != Relation::derives) continue;
            const auto parent = revision(source);
            auto& hops = tail(id).stale_hops;
            const auto candidate = parent.by ? 1 : parent.hops ? parent.hops + 1 : 0;
            if (candidate && (!hops || candidate < hops)) hops = candidate;
        }
        if (!key_sv.empty()) {
            if (const auto it = keys.find(key_sv); it != keys.end()) it->second = id;
            else keys.emplace(std::string(key_sv), id);
        }
        if (dim) dimension = dim;
        if (!pending_lexical) index(id);
        const auto length = tail(id).length;
        for (std::size_t i = 0; i < (tail(id).stale_hops ? 2u : 3u); ++i) {
            ++stats[i].count;
            stats[i].length += length;
        }
        if (replaces) revise(replaces, id);
    }

    template <typename EmitQuantized>
    Id add_impl(std::string_view content, std::size_t vec_count, std::size_t dim,
                EmitQuantized&& emit_quantized, std::string_view key, Id replaces,
                std::span<const Evidence> evidence, std::string_view session, bool infer) {
        if (quarantined) throw std::runtime_error(".teresis store is read-only after quarantine");
        if (!session.empty() && frame_header == legacy_header)
            throw std::invalid_argument("sessions require a new .teresis store");
        if (!key.empty()) {
            const auto old = head(key);
            if (old && !revision(old).by) {
                if (replaces && replaces != old) throw std::invalid_argument("conflicting replacement ids");
                replaces = old;
            }
        }
        if (replaces) {
            require(replaces);
            if (revision(replaces).by) throw std::invalid_argument("node already superseded");
        }
        constexpr std::size_t link_size = sizeof(Id) + sizeof(std::uint32_t);
        const auto session_bytes = session.empty() ? 0 : sizeof(std::uint32_t) + session.size();
        if (content.empty() || content.size() > max_payload || key.size() > max_payload || session.size() > max_payload ||
            evidence.size() > max_payload / link_size ||
            content.size() + key.size() + session_bytes + dim * vec_count +
                evidence.size() * link_size + payload_header > max_payload)
            throw std::invalid_argument("empty content or .teresis record too large");
        for (const auto& edge : evidence) {
            require(edge.source);
            if (!evidence_type(edge.relation)) throw std::invalid_argument("invalid evidence relation");
        }
        std::vector<Evidence> inferred_edges;
        std::span<const Evidence> edges = evidence;
        if (infer && session.empty() && content.size() <= 4096) {
            inferred_edges.assign(evidence.begin(), evidence.end());
            const std::string content_str(content);
            const auto candidates = lexical(content, 12, true);
            if (!replaces && key.empty()) {
                std::vector<Id> matches;
                for (std::size_t i = 0; i < std::min<std::size_t>(10, candidates.size()); ++i) {
                    const auto id = candidates[i].id;
                    const auto old = this->content(id);
                    if (label(id, true).empty() && !label(id, false).starts_with("block.") &&
                        old.size() <= 4096 && corrects(std::string(old), content_str)) matches.push_back(id);
                }
                if (matches.size() == 1) replaces = matches.front();
            }
            if (!std::regex_search(content_str, revision_marker) && !std::regex_search(content_str, rejection)) {
                const auto terms = term_set(content);
                const auto own = basis(content_str).first;
                for (const auto& hit : candidates) {
                    if (hit.id == replaces || !label(hit.id, true).empty() || this->content(hit.id).size() > 160 ||
                        std::any_of(inferred_edges.begin(), inferred_edges.end(), [&](const auto& e) {
                            return e.source == hit.id && e.relation == Relation::derives;
                        })) continue;
                    if (depends_on(std::string(this->content(hit.id)), content_str, terms, own))
                        inferred_edges.push_back({hit.id, Relation::derives});
                }
            }
            edges = inferred_edges;
        }
        if (content.size() + key.size() + session_bytes + dim * vec_count +
                edges.size() * link_size + payload_header > max_payload)
            throw std::invalid_argument("empty content or .teresis record too large");

        const auto body_est = payload_header + content.size() + key.size() + session_bytes +
                              dim * vec_count + edges.size() * link_size;
        frame_buf.clear();
        frame_buf.reserve(frame_header + body_est);
        frame_buf.resize(frame_header, '\0');
        put(frame_buf, static_cast<std::uint32_t>(content.size()));
        put(frame_buf, static_cast<std::uint32_t>(key.size()) | (session.empty() ? 0u : has_session));
        put(frame_buf, static_cast<std::uint32_t>(vec_count));
        put(frame_buf, static_cast<std::uint32_t>(dim));
        put(frame_buf, static_cast<std::uint32_t>(edges.size()));
        put(frame_buf, replaces);
        if (!session.empty()) put(frame_buf, static_cast<std::uint32_t>(session.size()));
        frame_buf.append(content.data(), content.size());
        frame_buf.append(key.data(), key.size());
        frame_buf.append(session.data(), session.size());
        emit_quantized(frame_buf);
        for (const auto& edge : edges) {
            put(frame_buf, edge.source);
            put(frame_buf, static_cast<std::uint32_t>(edge.relation));
        }

        const auto body_size = frame_buf.size() - frame_header;
        const std::string_view body_view(frame_buf.data() + frame_header, body_size);
        patch(frame_buf, 0, static_cast<std::uint32_t>(body_size));
        patch(frame_buf, 4, checksum(body_view));
        if (frame_header == checked_header)
            patch(frame_buf, 8, checksum(std::string_view(frame_buf.data(), 8)));
        const auto delta_limit = std::clamp<std::size_t>(checkpoint_records / 16, 4096, 16384);
        if (mapped_index && (records.size() > delta_limit || revisions.size() >= 4096 ||
                             end - checkpoint_end >= 32 * 1024 * 1024)) checkpoint();
        if (end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame_buf.size() - commit.size())
            throw std::overflow_error(".teresis file offset overflow");
        const auto next = end + frame_buf.size() + commit.size();
        map.grow(file.fd, next);
        const Id id = record_count() + 1;
        healthy = false;
        write_at(file.fd, frame_buf, end);
        flush(file.fd);
        write_at(file.fd, commit, end + frame_buf.size());
        flush(file.fd);
        replay(end + frame_header, body_size);
        observed = end = next;
        healthy = true;
        return id;
    }

    std::vector<Hit> search_packed(const PackedQuery& packed, std::size_t k, bool include_stale) const {
        if (!k || !packed.dim || !dimension) return {};
        const auto better = [](const Hit& a, const Hit& b) {
            return a.score != b.score ? a.score > b.score : a.id > b.id;
        };
        if (include_stale) {
            std::vector<Hit> hits;
            hits.reserve(std::min<std::size_t>(record_count(), 65536));
            scan_dense_all(packed, true, [&](Id id, float score) { hits.push_back({id, score}); });
            rank_revised(hits, false);
            sort_top(hits, k, better);
            return hits;
        }
        std::vector<Hit> top;
        top.reserve(k);
        float thresh = -std::numeric_limits<float>::infinity();
        scan_dense_all(packed, false, [&](Id id, float score) {
            if (top.size() == k) {
                if (score < thresh) return;
                const Hit candidate{id, score};
                if (better(candidate, top.front())) {
                    std::pop_heap(top.begin(), top.end(), better);
                    top.back() = candidate;
                    std::push_heap(top.begin(), top.end(), better);
                    thresh = top.front().score;
                }
            } else {
                top.push_back({id, score});
                if (top.size() == k) {
                    std::make_heap(top.begin(), top.end(), better);
                    thresh = top.front().score;
                }
            }
        });
        std::sort(top.begin(), top.end(), better);
        return top;
    }

    struct LexicalPool {
        std::string text;
        bool stale;
        std::vector<Hit> hits;
    };
    mutable std::mutex query_mutex;
    mutable std::vector<LexicalPool> recent_queries;

    static constexpr std::size_t pool = 50;

    std::vector<Hit> hybrid_candidates(std::string_view text, std::size_t k, bool stale) const {
        if (k > pool || text.size() > 512) return lexical(text, std::max(k, pool), stale, true);

        // Access pins the index throughout. Only concurrent readers need
        // coordination, and a busy cache must never serialize ranking.
        {
            std::unique_lock lock(query_mutex, std::try_to_lock);
            if (lock) {
                for (const auto& entry : recent_queries)
                    if (entry.stale == stale && entry.text == text) return entry.hits;
            }
        }
        auto hits = lexical(text, pool, stale, true);
        if (hits.size() == pool) {
            std::unique_lock lock(query_mutex, std::try_to_lock);
            if (lock) {
                if (recent_queries.size() == 8) recent_queries.erase(recent_queries.begin());
                recent_queries.push_back({std::string(text), stale, hits});
            }
        }
        return hits;
    }

    std::vector<Hit> hybrid_packed(std::string_view text, const PackedQuery& packed,
                                   std::size_t k, bool include_stale) const {
        if (!k) return {};
        auto lex = hybrid_candidates(text, k, include_stale);
        const auto finish = [&](std::vector<Hit> hits) {
            if (include_stale) {
                rank_revised(hits, true);
                std::stable_sort(hits.begin(), hits.end(), [](const Hit& a, const Hit& b) { return a.score > b.score; });
            }
            if (hits.size() > k) hits.resize(k);
            return hits;
        };
        if (!packed.dim || !dimension) {
            return finish(std::move(lex));
        }
        std::vector<Hit> dense_hits;
        dense_hits.reserve(pool);
        double total = 0;
        std::size_t count = 0;
        const auto q_count = packed.packed.size();
        float thresh = 0.0f;
        if (q_count == 1) {
            scan_dense_all(packed, include_stale, [&](Id id, float sim) {
                total += sim;
                ++count;
                if (sim >= thresh) {
                    if (dense_hits.size() < pool) {
                        dense_hits.push_back({id, sim});
                        if (dense_hits.size() == pool) {
                            std::make_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            thresh = dense_hits.front().score;
                        }
                    } else {
                        const Hit cand{id, sim};
                        if (lexical_order(cand, dense_hits.front())) {
                            std::pop_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            dense_hits.back() = cand;
                            std::push_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            thresh = dense_hits.front().score;
                        }
                    }
                }
            });
        } else {
            scan_dense_all(packed, include_stale, [&](Id id, float score) {
                const float sim = score / q_count;
                total += sim;
                ++count;
                if (sim >= thresh) {
                    if (dense_hits.size() < pool) {
                        dense_hits.push_back({id, sim});
                        if (dense_hits.size() == pool) {
                            std::make_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            thresh = dense_hits.front().score;
                        }
                    } else {
                        const Hit cand{id, sim};
                        if (lexical_order(cand, dense_hits.front())) {
                            std::pop_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            dense_hits.back() = cand;
                            std::push_heap(dense_hits.begin(), dense_hits.end(), lexical_order);
                            thresh = dense_hits.front().score;
                        }
                    }
                }
            });
        }
        std::sort(dense_hits.begin(), dense_hits.end(), lexical_order);
        if (dense_hits.empty()) {
            return finish(std::move(lex));
        }
        const float mean = count > pool && !lex.empty() ? total / count : 0;
        const float max_dense = dense_hits.front().score > 0 ? dense_hits.front().score : 1;
        const float floor = mean > 0 && mean < max_dense - 1e-6f ? mean : 0;
        const float alpha = lex.empty() ? 1 : 0.4f;
        const float max_lex = lex.empty() ? 1 : lex.front().score;
        std::vector<Hit> fused;
        fused.reserve(pool * 2);
        std::unordered_map<Id, std::size_t> positions;
        positions.reserve(pool * 4);
        auto add_score = [&](Id id, float score) {
            const auto [pos, inserted] = positions.emplace(id, fused.size());
            if (inserted) fused.push_back({id, score});
            else fused[pos->second].score += score;
        };
        for (std::size_t i = 0; i < std::min(pool, lex.size()); ++i)
            add_score(lex[i].id, (1 - alpha) * lex[i].score / max_lex);
        for (const auto& hit : dense_hits)
            add_score(hit.id, alpha * std::max(0.0f, hit.score - floor) / (max_dense - floor));

        const auto rank = [](const Hit& a, const Hit& b) { return a.score > b.score; };
        std::stable_sort(fused.begin(), fused.end(), rank);
        positions.clear();
        for (std::size_t i = 0; i < fused.size(); ++i) positions.emplace(fused[i].id, i);
        const auto anchors = std::min(fused.size(), std::clamp(k, std::size_t{10}, std::size_t{20}));
        const std::vector<Hit> seeds(fused.begin(), fused.begin() + anchors);
        for (const auto& anchor : seeds) {
            for (int direction : {-1, 1}) {
                unsigned distance = 0;
                for (auto id = neighbor(anchor.id, direction); id && distance < 2; id = neighbor(id, direction)) {
                    if (!visible(id, include_stale)) continue;
                    const auto nb_score = dense(id, packed);
                    const float nb_sim = nb_score ? (*nb_score / q_count) : 0.0f;
                    const auto boost = nb_sim * anchor.score * (distance++ == 0 ? 0.15f : 0.075f);
                    if (boost > 0) add_score(id, boost);
                }
            }
        }
        std::stable_sort(fused.begin(), fused.end(), rank);
        const auto tail_scale = fused.back().score / max_lex;
        for (std::size_t i = pool; i < lex.size() && fused.size() < k; ++i)
            if (!positions.contains(lex[i].id)) fused.push_back({lex[i].id, lex[i].score * tail_scale});
        return finish(std::move(fused));
    }
};

Engine::Engine(const std::string& path, bool read_only, Id horizon)
    : impl_(std::make_unique<Impl>(path, read_only, horizon)) {}
Engine::~Engine() = default;

// Only the unpublished migration log may defer its flush until the final record.
// No existing store or live Engine can enter this path.
void stage_migration_log(const std::string& directory,
                         const std::function<bool(std::string&, std::string&)>& next) {
    if (directory.find('\0') != std::string::npos) throw std::invalid_argument("invalid staging path");
    File dir(open(directory.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
    struct stat info{};
    if (fstat(dir.fd, &info) < 0) io_error("stat migration directory");
    if (info.st_uid != geteuid() || (info.st_mode & 077))
        throw std::invalid_argument("migration requires a private directory");
    constexpr auto name = "snapshot.teresis";
    File out(openat(dir.fd, name, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600));
    try {
        if (!lock_file(out.fd, LOCK_EX | LOCK_NB)) throw std::runtime_error("migration file busy");
        write_at(out.fd, magic, 0);
        std::size_t offset = magic.size();
        std::string content, key, frame;
        while (next(content, key)) {
            if (content.empty() || content.size() > max_payload || key.size() > max_payload ||
                    content.size() + key.size() + payload_header > max_payload)
                throw std::invalid_argument("empty content or .teresis record too large");
            // Plain fact with no vectors, edges, session or predecessor.
            frame.assign(checked_header + payload_header, '\0');
            patch(frame, checked_header, static_cast<std::uint32_t>(content.size()));
            patch(frame, checked_header + sizeof(std::uint32_t), static_cast<std::uint32_t>(key.size()));
            frame.append(content);
            frame.append(key);
            const auto body = std::string_view(frame).substr(checked_header);
            patch(frame, 0, static_cast<std::uint32_t>(body.size()));
            patch(frame, 4, checksum(body));
            patch(frame, 8, checksum(std::string_view(frame).substr(0, legacy_header)));
            frame.append(commit);
            if (offset > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame.size())
                throw std::overflow_error("migration log too large");
            write_at(out.fd, frame, offset);
            offset += frame.size();
        }
        if (offset == magic.size()) throw std::invalid_argument("empty migration");
        flush(out.fd);
    } catch (...) {
        struct stat own{}, current{};
        if (fstat(out.fd, &own) == 0 && fstatat(dir.fd, name, &current, AT_SYMLINK_NOFOLLOW) == 0 &&
                own.st_dev == current.st_dev && own.st_ino == current.st_ino)
            unlinkat(dir.fd, name, 0);
        throw;
    }
}

void Engine::checkpoint() {
    Impl::Access access(*impl_, Impl::Access::Mode::write);
    impl_->checkpoint();
}

std::size_t Engine::size() const {
    Impl::Access access(*impl_);
    return impl_->record_count();
}

std::size_t Engine::quarantined_bytes() const {
    Impl::Access access(*impl_);
    return impl_->quarantined;
}

Id Engine::add(const std::string& content, const Vectors& vectors, const std::string& key, Id replaces,
               const std::vector<Evidence>& evidence, const std::string& session, bool infer) {
    auto& s = *impl_;
    Impl::Access access(s, Impl::Access::Mode::write);
    const auto dim = validate_vectors(vectors, s.dimension);
    return s.add_impl(content, vectors.size(), dim,
                      [&](std::string& out) {
                          for (const auto& vector : vectors) quantize_into(vector, out);
                      },
                      key, replaces, evidence, session, infer);
}

Id Engine::add_view(std::string_view content, VectorView vectors, std::string_view key, Id replaces,
                    std::span<const Evidence> evidence, std::string_view session, bool infer) {
    auto& s = *impl_;
    Impl::Access access(s, Impl::Access::Mode::write);
    const auto dim = validate_vector_view(vectors, s.dimension);
    return s.add_impl(content, vectors.count, dim,
                      [&](std::string& out) {
                          for (std::size_t i = 0; i < vectors.count; ++i)
                              quantize_into({vectors.data + i * dim, dim}, out);
                      },
                      key, replaces, evidence, session, infer);
}

Plan Engine::resume(const std::vector<Id>& goals, std::size_t limit) const {
    auto& s = *impl_;
    Impl::Access access(s);
    Plan plan;
    struct Work {
        PlanStep step;
        std::vector<Id> consumers;
        std::size_t remaining = 0;
    };
    std::unordered_map<Id, Work> work;
    std::unordered_map<Id, Id> heads;
    std::vector<Id> discovered;
    const auto discover = [&](Id id) {
        if (work.try_emplace(id).second) {
            if (work.size() > limit) throw std::invalid_argument("plan exceeds node limit");
            discovered.push_back(id);
        }
    };
    for (const auto goal : goals) {
        const auto id = s.latest(goal, heads);
        plan.goals.emplace_back(goal, id);
        discover(id);
    }
    // Rebind each input independently. A superseded step's old prerequisites
    // are not necessarily prerequisites of its replacement.
    for (std::size_t i = 0; i < discovered.size(); ++i) {
        const auto id = discovered[i];
        auto& item = work.at(id);
        auto& step = item.step;
        step.id = id;
        step.state = s.revision(id).hops ? StepState::ready : StepState::current;
        s.each_edge(id, true, [&](const Edge& edge) {
            if (edge.relation == Relation::derives) {
                const auto input = s.latest(edge.source, heads);
                step.inputs.emplace_back(edge.source, input);
                discover(input);
                work.at(input).consumers.push_back(id);
                ++item.remaining;
            } else if (edge.relation == Relation::contradicts && s.visible(edge.source, false)) {
                step.conflicts.push_back(edge.source);
            }
        });
        if (s.may_have_conflicts()) {
            s.each_edge(id, false, [&](const Edge& edge) {
                if (edge.relation == Relation::contradicts && s.visible(edge.target, false))
                    step.conflicts.push_back(edge.target);
            });
        }
        if (!step.conflicts.empty()) step.state = StepState::blocked;
    }

    std::queue<Id> queue;
    for (const auto id : discovered) if (!work.at(id).remaining) queue.push(id);
    while (!queue.empty()) {
        auto& item = work.at(queue.front());
        queue.pop();
        for (const auto consumer : item.consumers) {
            auto& child = work.at(consumer);
            if (item.step.state == StepState::blocked) child.step.state = StepState::blocked;
            else if (item.step.state != StepState::current && child.step.state != StepState::blocked)
                child.step.state = StepState::waiting;
            if (!--child.remaining) queue.push(consumer);
        }
        plan.steps.push_back(std::move(item.step));
    }
    // Append order is acyclic, but redirecting a basis to a newer revision
    // can close a cycle. Neither that cycle nor its dependents can be run.
    for (const auto id : discovered) {
        auto& item = work.at(id);
        if (item.remaining) {
            item.step.state = StepState::unresolved;
            plan.steps.push_back(std::move(item.step));
        }
    }
    return plan;
}

Plan Engine::pending(std::size_t limit) const {
    auto& s = *impl_;
    Impl::Access access(s);
    // Active records are exactly the current records plus unsuperseded stale goals.
    if (s.stats[1].count == s.stats[2].count) return {};

    std::vector<Id> goals;
    for (Id id = 1; id <= s.record_count(); ++id) {
        const auto [by, hops] = s.revision(id);
        if (!by && hops) {
            if (goals.size() == limit) throw std::invalid_argument("plan exceeds node limit");
            goals.push_back(id);
        }
    }
    return resume(goals, limit);
}

Plan Engine::focus(const std::string& text, std::size_t k, std::size_t limit) const {
    auto& s = *impl_;
    Impl::Access access(s, Impl::Access::Mode::lexical);
    std::vector<Id> goals;
    std::unordered_set<Id> seen;
    std::unordered_map<Id, Id> heads;
    if (k) {
        for (const auto& hit : s.lexical(text, size(), true, false, true)) {
            if (!seen.insert(s.latest(hit.id, heads)).second) continue;
            goals.push_back(hit.id);
            if (goals.size() == k) break;
        }
    }
    return resume(goals, limit);
}

void Engine::check_inputs(const std::vector<Id>& inputs, const std::string& key, Id repair) const {
    const auto& s = *impl_;
    if (inputs.empty()) throw std::invalid_argument("derive requires inputs");
    if (std::unordered_set<Id>(inputs.begin(), inputs.end()).size() != inputs.size())
        throw std::invalid_argument("duplicate input");
    if (repair) {
        if (!key.empty()) throw std::invalid_argument("repair inherits the original key");
        const auto plan = resume({repair}, size());
        if (plan.goals.front().second != repair || plan.steps.back().state != StepState::ready)
            throw std::invalid_argument("step is not ready for repair");
        std::vector<Id> expected;
        for (const auto& input : plan.steps.back().inputs) expected.push_back(input.second);
        if (expected != inputs) throw std::invalid_argument("repair inputs changed; resume again");
    } else {
        if (!key.empty() && s.head(key)) throw std::invalid_argument("derive requires a new key");
        if (!s.may_have_conflicts()) {
            for (const auto id : inputs) s.require(id);
            for (const auto id : inputs)
                if (s.revision(id).by) throw std::invalid_argument("input superseded; resume again");
            for (const auto id : inputs)
                if (s.revision(id).hops) throw std::invalid_argument("input stale or blocked; resume again");
            return;
        }
        const auto plan = resume(inputs, size());
        for (const auto& [original, current] : plan.goals)
            if (original != current) throw std::invalid_argument("input superseded; resume again");
        for (const auto& step : plan.steps)
            if (step.state != StepState::current) throw std::invalid_argument("input stale or blocked; resume again");
    }
}

static std::vector<Evidence> dependencies(const std::vector<Id>& inputs) {
    std::vector<Evidence> evidence;
    for (const auto id : inputs) evidence.push_back({id, Relation::derives});
    return evidence;
}

Id Engine::derive(const std::string& content, const std::vector<Id>& inputs, const std::string& key,
                  Id repair, const Vectors& vectors, const std::string& session) {
    Impl::Access access(*impl_, Impl::Access::Mode::write);
    check_inputs(inputs, key, repair);
    return add(content, vectors, repair ? std::string(impl_->label(repair, false)) : key,
               repair, dependencies(inputs), session);
}

Id Engine::derive_view(std::string_view content, const std::vector<Id>& inputs, std::string_view key,
                       Id repair, VectorView vectors, std::string_view session) {
    Impl::Access access(*impl_, Impl::Access::Mode::write);
    check_inputs(inputs, std::string(key), repair);
    const auto deps = dependencies(inputs);
    return add_view(content, vectors, repair ? impl_->label(repair, false) : key,
                    repair, deps, session);
}

Id Engine::lookup(const std::string& key) const {
    return lookup_view(key);
}

Id Engine::lookup_view(std::string_view key) const {
    auto& s = *impl_;
    Impl::Access access(s);
    const auto id = s.head(key);
    return id && !s.revision(id).by ? id : 0;
}

Id Engine::execute(const Tool& tool, const std::string& key, const std::vector<Id>& inputs, Id repair) {
    auto& s = *impl_;
    if (s.quarantined) throw std::runtime_error(".teresis store is read-only after quarantine");
    if (!tool) throw std::invalid_argument("missing tool callback");
    if (s.running_tool) throw std::runtime_error("cannot write from a tool callback");
    std::vector<Node> arguments;
    for (const auto id : inputs) arguments.push_back(get(id));
    std::string content;
    s.running_tool = true;
    try {
        content = tool(std::move(arguments));
    } catch (...) {
        s.running_tool = false;
        throw;
    }
    s.running_tool = false;
    return add(content, {}, key, repair, dependencies(inputs));
}

Id Engine::compute(const std::string& key, const std::vector<Id>& inputs, const Tool& tool) {
    Impl::Access access(*impl_, Impl::Access::Mode::write);
    if (key.empty()) throw std::invalid_argument("compute requires a key");
    const auto existing = lookup(key);
    if (existing && !impl_->revision(existing).hops) {
        std::vector<Id> expected;
        if (impl_->may_have_conflicts()) {
            const auto plan = resume({existing}, size());
            const auto& step = plan.steps.back();
            if (step.state != StepState::current) throw std::invalid_argument("cached result blocked");
            for (const auto& input : step.inputs) expected.push_back(input.first);
        } else {
            impl_->each_edge(existing, true, [&](const Edge& edge) {
                if (edge.relation == Relation::derives) expected.push_back(edge.source);
            });
        }
        if (inputs.empty() || inputs != expected) throw std::invalid_argument("cached inputs differ");
        return existing;
    }
    check_inputs(inputs, existing ? "" : key, existing);
    return execute(tool, key, inputs, existing);
}

Plan Engine::refresh(const std::vector<Id>& goals, const std::unordered_map<std::string, Tool>& tools,
                     std::size_t budget, std::size_t limit) {
    Impl::Access access(*impl_, Impl::Access::Mode::write);
    const auto plan = resume(goals, limit);
    // The writer lease and the callback write guard keep this schedule
    // valid. Only our own completed steps may change its input IDs.
    std::unordered_map<Id, Id> available;
    for (const auto& step : plan.steps) {
        if (!budget) break;
        if (step.state == StepState::current) {
            available.emplace(step.id, step.id);
            continue;
        }
        if (step.state != StepState::ready && step.state != StepState::waiting) continue;
        const std::string key(impl_->label(step.id, false));
        const auto handler = tools.find(key);
        if (key.empty() || handler == tools.end()) continue;
        std::vector<Id> inputs;
        for (const auto& input : step.inputs) {
            const auto it = available.find(input.second);
            if (it == available.end()) break;
            inputs.push_back(it->second);
        }
        if (inputs.size() != step.inputs.size()) continue;
        available.emplace(step.id, execute(handler->second, key, inputs, step.id));
        --budget;
    }
    return resume(goals, limit);
}

Node Engine::get(Id id) const {
    Impl::Access access(*impl_);
    return get_locked(id);
}

std::vector<Node> Engine::get_many(std::span<const Id> ids) const {
    Impl::Access access(*impl_);
    std::vector<Node> result;
    result.reserve(ids.size());
    for (const auto id : ids) result.push_back(get_locked(id));
    return result;
}

Node Engine::get_locked(Id id) const {
    auto& s = *impl_;
    s.require(id);
    if (s.base(id)) {
        auto r = s.snapshot_record(id);
        const auto text_off = r.number<std::uint64_t>();
        const auto text_sz = r.number<std::uint32_t>();
        const auto key_sz = r.number<std::uint32_t>();
        const auto sess_sz = r.number<std::uint32_t>();
        r.take(12);
        auto by = r.number<Id>();
        auto hops = r.number<std::uint32_t>();
        if (text_off > s.mapped_prefix || std::uint64_t{text_sz} + key_sz + sess_sz > s.mapped_prefix - text_off)
            corrupt();
        if (by && (by <= id || by > s.checkpoint_records)) corrupt();
        if (!s.revisions.empty()) {
            if (const auto it = s.revisions.find(id); it != s.revisions.end()) {
                by = it->second.by;
                hops = it->second.hops;
            }
        }
        return {id, std::string(s.map.data + text_off, text_sz),
                std::string(s.map.data + text_off + text_sz, key_sz), by, hops};
    }
    const auto& r = s.tail(id);
    return {id, std::string(s.map.data + r.text_offset, r.text_size),
            std::string(s.map.data + r.key_offset, r.key_size), r.superseded_by, r.stale_hops};
}

std::vector<Hit> Engine::literal_search(std::string_view text, std::size_t k) const {
    // The caller supplies a short UTF-8 phrase. Keep mapped views inside
    // this snapshot, including the visibility check after a correction.
    if (!k || text.empty() || text.size() > 1024) return {};
    auto& s = *impl_;
    Impl::Access access(s);
    std::vector<Hit> hits;
    const auto count = s.record_count();
    for (Id id = 1; id <= count && hits.size() < k; ++id) {
        if (!s.visible(id, false)) continue;
        if (s.content(id).find(text) != std::string_view::npos ||
            s.label(id, false).find(text) != std::string_view::npos)
            hits.push_back({id, 1.0f});
    }
    return hits;
}

std::vector<Hit> Engine::trigram_search(const std::vector<std::string>& grams, std::size_t k) const {
    if (!k || grams.empty()) return {};
    const AsciiTrigrams query(grams);
    auto& s = *impl_;
    Impl::Access access(s);
    std::vector<Hit> hits;
    const auto count = s.record_count();
    for (Id id = 1; id <= count; ++id) {
        if (!s.visible(id, false)) continue;
        const auto votes = static_cast<std::size_t>(std::popcount(query.matches(s.content(id))));
        if (2 * votes < grams.size()) continue;
        Hit hit{id, static_cast<float>(votes) / grams.size()};
        if (hits.size() == k) {
            if (!lexical_order(hit, hits.front())) continue;
            std::pop_heap(hits.begin(), hits.end(), lexical_order);
            hits.pop_back();
        }
        hits.push_back(hit);
        std::push_heap(hits.begin(), hits.end(), lexical_order);
        // The heap front is the worst retained hit. Once all k have every
        // gram, later IDs can only tie their scores and lose the tiebreak.
        if (hits.size() == k && hits.front().score == 1.0f) break;
    }
    std::sort_heap(hits.begin(), hits.end(), lexical_order);
    return hits;
}

std::vector<Hit> Engine::search(const Vectors& query, std::size_t k, bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s);
    const PackedQuery packed(query, s.dimension);
    return s.search_packed(packed, k, include_stale);
}

std::vector<Hit> Engine::search_view(VectorView query, std::size_t k, bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s);
    const PackedQuery packed(query, s.dimension);
    return s.search_packed(packed, k, include_stale);
}

std::vector<Hit> Engine::hybrid(const std::string& text, const Vectors& query, std::size_t k,
                                bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s, Impl::Access::Mode::lexical);
    const PackedQuery packed(query, s.dimension);
    return s.hybrid_packed(text, packed, k, include_stale);
}

std::vector<Hit> Engine::hybrid_view(std::string_view text, VectorView query, std::size_t k,
                                     bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s, Impl::Access::Mode::lexical);
    const PackedQuery packed(query, s.dimension);
    return s.hybrid_packed(text, packed, k, include_stale);
}

std::string Engine::context(const std::string& content, const std::string& session, const std::string& key,
                            Id replaces) const {
    return context_view(content, session, key, replaces);
}

std::string Engine::context_view(std::string_view content, std::string_view session, std::string_view key,
                                 Id replaces) const {
    auto& s = *impl_;
    Impl::Access access(s);
    if (session.empty()) return std::string(content);
    std::vector<Id> previous;
    for (Id id = s.head(session, true); id && previous.size() < 2; id = s.neighbor(id, -1))
        if (id != replaces && s.visible(id, true) && (key.empty() || s.label(id, false) != key))
            previous.push_back(id);
    std::string result;
    for (auto pos = previous.rbegin(); pos != previous.rend(); ++pos) {
        result += s.content(*pos);
        result += '\n';
    }
    result.append(content.data(), content.size());
    return result;
}

std::vector<Edge> Engine::walk(Id start, std::uint32_t depth, bool incoming) const {
    auto& s = *impl_;
    Impl::Access access(s);
    s.require(start);
    std::queue<std::pair<Id, std::uint32_t>> pending;
    std::unordered_set<Id> visited{start};
    pending.emplace(start, 0);
    std::vector<Edge> result;
    while (!pending.empty()) {
        const auto [id, hops] = pending.front();
        pending.pop();
        if (hops == depth) continue;
        s.each_edge(id, incoming, [&](const Edge& edge) {
            result.push_back(edge);
            const auto next = incoming ? edge.source : edge.target;
            if (visited.insert(next).second) pending.emplace(next, hops + 1);
        });
    }
    return result;
}

// One settling pass under a single engine lock. It visits each told record once
// per new commit range, plus anything the pass itself delivers.
class Briefing::Pass {
public:
    Pass(Engine& engine, State& state, Update& update)
        : engine_(engine), s_(*engine.impl_), state_(state), update_(update), size_(s_.record_count()) {
        if (size_ == state_.synced) return;
        for (const auto& [id, told] : state_.told) queue_.push_back(id);
        for (auto key = state_.absent.begin(); key != state_.absent.end();) {
            const auto id = s_.head(*key);
            if (id && !s_.revision(id).by) {
                deliver(id);
                key = state_.absent.erase(key);
            } else ++key;
        }
        finish();
    }

    void deliver(Id id) {
        if (tell(id)) update_.fresh.push_back(engine_.get_locked(id));
        else if (std::find(update_.known.begin(), update_.known.end(), id) == update_.known.end())
            update_.known.push_back(id);
    }

    void watches() {
        if (size_ == state_.watched) return;
        for (const auto& watch : state_.watches)
            for (const auto& hit : match(watch))
                if (hit.id > state_.watched && !state_.told.contains(hit.id)) deliver(hit.id);
        state_.watched = size_;
        finish();
    }

    std::vector<Hit> match(const Watch& watch) const {
        // A watch saved before the store held vectors is still valid as text.
        const VectorView view{watch.vectors.data(), watch.count, watch.dim};
        const PackedQuery packed(view, s_.dimension);
        return s_.hybrid_packed(watch.text, packed, watch.k, false);
    }

    void finish() {
        for (std::size_t i = 0; i < queue_.size(); ++i) settle(queue_[i]);
        queue_.clear();
        state_.synced = update_.horizon = size_;
    }

private:
    bool tell(Id id) {
        const bool added = state_.told.try_emplace(id).second;
        if (added) queue_.push_back(id);
        return added;
    }

    void correct(Change change, Id told, Id cause, Id now) {
        update_.corrections.push_back(
            {change, engine_.get_locked(told), engine_.get_locked(cause), engine_.get_locked(now)});
    }

    void settle(Id id) {
        const auto it = state_.told.find(id);
        if (it == state_.told.end()) return;
        const auto [by, hops] = s_.revision(id);
        if (by) {
            const auto now = s_.latest(id, heads_);
            state_.told.erase(it);
            correct(Change::replaced, id, by, now);
            tell(now);
            return;
        }
        auto& told = it->second;
        if (hops && !told.undercut) {
            told.undercut = true;
            const auto cause = retired_basis(id);
            const auto now = s_.latest(cause, heads_);
            correct(Change::undercut, id, cause, now);
            tell(now);
        }
        std::vector<Id> disputes;
        for (const bool incoming : {true, false})
            s_.each_edge(id, incoming, [&](const Edge& edge) {
                const auto other = incoming ? edge.source : edge.target;
                if (edge.relation == Relation::contradicts && other > told.seen && s_.visible(other, false) &&
                    pairs_.insert(std::minmax(id, other)).second) disputes.push_back(other);
            });
        told.seen = size_;
        for (const auto other : disputes) {
            correct(Change::disputed, id, other, other);
            tell(other);
        }
    }

    // The nearest superseded ancestor along derivation edges.
    Id retired_basis(Id id) const {
        std::vector<Id> pending{id};
        std::unordered_set<Id> visited{id};
        for (std::size_t i = 0; i < pending.size(); ++i) {
            if (i && s_.revision(pending[i]).by) return pending[i];
            s_.each_edge(pending[i], true, [&](const Edge& edge) {
                if (edge.relation == Relation::derives && visited.insert(edge.source).second)
                    pending.push_back(edge.source);
            });
        }
        corrupt();
    }

    Engine& engine_;
    const Engine::Impl& s_;
    State& state_;
    Update& update_;
    const Id size_;
    std::vector<Id> queue_;
    std::set<std::pair<Id, Id>> pairs_;
    std::unordered_map<Id, Id> heads_;
};

// Work on a copy and publish it only with the finished update, so an exception
// cannot swallow a correction that the caller never received.
Briefing::Briefing(Engine& engine, State state) : engine_(engine), state_(std::move(state)) {
    const auto& s = *engine.impl_;
    Engine::Impl::Access access(*engine.impl_);
    const auto size = s.record_count();
    const bool ids = std::all_of(state_.told.begin(), state_.told.end(), [&](const auto& item) {
        return item.first && item.first <= state_.synced && item.second.seen <= state_.synced;
    });
    const bool watches = std::all_of(state_.watches.begin(), state_.watches.end(), [](const Watch& watch) {
        return watch.k && watch.vectors.size() / std::max<std::size_t>(watch.dim, 1) == watch.count &&
               watch.vectors.size() == watch.count * watch.dim;
    });
    if (!ids || !watches || state_.watched > state_.synced) throw std::invalid_argument("invalid briefing state");
    if (state_.synced > size || (state_.synced && checksum(s.content(state_.synced)) != state_.fingerprint))
        throw std::invalid_argument("briefing belongs to a different .teresis store");
}

Update Briefing::ask(std::string_view text, VectorView query, std::size_t k, bool watch) {
    std::scoped_lock lock(mutex_);
    Engine::Impl::Access access(*engine_.impl_, Engine::Impl::Access::Mode::lexical);
    State next = state_;
    Update update;
    Pass pass(engine_, next, update);
    pass.watches();
    Watch request{std::string(text), {}, query.count, query.dim, k};
    if (query.count) request.vectors.assign(query.data, query.data + query.count * query.dim);
    if (k) for (const auto& hit : pass.match(request)) pass.deliver(hit.id);
    pass.finish();
    if (watch && k) {
        std::erase_if(next.watches, [&](const Watch& old) { return old.text == request.text; });
        next.watches.push_back(std::move(request));
    }
    state_ = std::move(next);
    return update;
}

Update Briefing::look(std::string_view key) {
    if (key.empty()) throw std::invalid_argument("look requires a key");
    std::scoped_lock lock(mutex_);
    auto& s = *engine_.impl_;
    Engine::Impl::Access access(s, Engine::Impl::Access::Mode::lexical);
    const auto id = s.head(key);
    const bool current = id && !s.revision(id).by;
    Update update;
    // A repeat lookup changes no account state once both corrections and
    // watched questions are caught up. Avoid copying the entire account.
    update.horizon = s.record_count();
    if (update.horizon == state_.synced && update.horizon == state_.watched) {
        if (!current && state_.absent.contains(key)) return update;
        if (current && state_.told.contains(id)) {
            update.known.push_back(id);
            return update;
        }
    }
    State next = state_;
    Pass pass(engine_, next, update);
    pass.watches();
    if (current) pass.deliver(id);
    else next.absent.emplace(key);
    pass.finish();
    state_ = std::move(next);
    return update;
}

Update Briefing::sync() {
    std::scoped_lock lock(mutex_);
    auto& s = *engine_.impl_;
    Engine::Impl::Access access(s, Engine::Impl::Access::Mode::lexical);
    Update update;
    update.horizon = s.record_count();
    if (update.horizon == state_.synced && update.horizon == state_.watched) return update;
    State next = state_;
    Pass(engine_, next, update).watches();
    state_ = std::move(next);
    return update;
}

Update Briefing::guarded(std::string_view key, Id replaces, const std::function<Id()>& write) {
    std::scoped_lock lock(mutex_);
    auto& s = *engine_.impl_;
    Engine::Impl::Access access(s, Engine::Impl::Access::Mode::write);
    State next = state_;
    Update update;
    {
        Pass check(engine_, next, update);
        if (!replaces && !key.empty()) replaces = s.head(key);
        if (replaces) s.require(replaces);
        if (replaces && !s.revision(replaces).by && !next.told.contains(replaces)) check.deliver(replaces);
        check.finish();
    }
    if (update.corrections.empty() && update.fresh.empty()) {
        const auto id = write();
        // Replacing a record is not news to its author. Breaking a conclusion
        // the author still holds is, so settle again with the new commit.
        std::erase_if(next.told, [&](const auto& item) { return s.revision(item.first).by == id; });
        for (auto& [told, entry] : next.told) entry.seen = id;
        next.told.insert_or_assign(id, Told{false, id});
        if (const auto key = next.absent.find(s.label(id, false)); key != next.absent.end()) next.absent.erase(key);
        { Pass consequences(engine_, next, update); }
        update.written = id;
    }
    state_ = std::move(next);
    return update;
}

Update Briefing::add(std::string_view content, VectorView vectors, std::string_view key, Id replaces,
                     std::span<const Evidence> evidence, std::string_view session) {
    return guarded(key, replaces, [&] { return engine_.add_view(content, vectors, key, replaces, evidence, session); });
}

Update Briefing::derive(std::string_view content, const std::vector<Id>& inputs, std::string_view key, Id repair,
                        VectorView vectors, std::string_view session) {
    return guarded({}, repair, [&] { return engine_.derive_view(content, inputs, key, repair, vectors, session); });
}

void Briefing::forget(std::span<const Id> ids) {
    std::scoped_lock lock(mutex_);
    for (const auto id : ids) state_.told.erase(id);
}

void Briefing::reset() {
    std::scoped_lock lock(mutex_);
    state_ = {};
}

Briefing::State Briefing::state() const {
    std::scoped_lock lock(mutex_);
    auto& s = *engine_.impl_;
    Engine::Impl::Access access(s);
    State copy = state_;
    copy.fingerprint = copy.synced ? checksum(s.content(copy.synced)) : 0;
    return copy;
}

namespace {

constexpr std::string_view episodic_magic = "TREPI02!";
constexpr std::string_view episodic_commit = "EPICMIT2";
constexpr std::size_t token_dim = 32;
constexpr std::size_t token_bytes = sizeof(std::uint64_t) + 1 + token_dim;
constexpr std::size_t episode_header = 3 * sizeof(std::uint32_t);

[[noreturn]] void bad_episode() {
    throw std::runtime_error("invalid .teresis v2 format or corrupt committed episode");
}

std::uint64_t token_hash(std::string_view word) {
    std::uint64_t hash = 14695981039346656037ull;
    for (unsigned char c : word) hash = (hash ^ c) * 1099511628211ull;
    return hash;
}

struct TokenVector {
    std::uint64_t exact;
    bool fuzzy;
    std::array<std::int8_t, token_dim> shape{};
};

TokenVector token_vector(const std::string& word, bool allow_fuzzy = true) {
    TokenVector token{token_hash(word), allow_fuzzy && word.size() >= 4 && std::none_of(word.begin(), word.end(), digit)};
    if (!token.fuzzy) {
        token.shape[token.exact % token_dim] = 127;
        return token;
    }
    std::array<int, token_dim> buckets{};
    const std::string padded = "^" + word + "$";
    for (std::size_t i = 0; i + 3 <= padded.size(); ++i) {
        const auto hash = token_hash(std::string_view(padded).substr(i, 3));
        buckets[hash % token_dim] += hash & token_dim ? 1 : -1;
    }
    float norm = 0;
    for (int n : buckets) norm += static_cast<float>(n) * n;
    if (norm) {
        const float scale = 127 / std::sqrt(norm);
        for (std::size_t i = 0; i < token_dim; ++i)
            token.shape[i] = static_cast<std::int8_t>(std::lround(scale * buckets[i]));
    }
    return token;
}

std::vector<TokenVector> episode_tokens(std::string_view text, bool document) {
    constexpr auto stop = " a an and are as at be been but by can could did do does for from had has have he her his"
                          " how i if in is it its me my of on or our she so than that the their them then there these"
                          " they this those to was we were what when where which who why will with would you your "sv;
    const auto normalized = words(text, false);
    std::unordered_set<std::string_view> seen;
    std::vector<TokenVector> result;
    for (const auto& word : normalized) {
        const bool stop_word = stop.find(" " + word + " ") != stop.npos;
        if ((document || !stop_word) && seen.insert(word).second)
            result.push_back(token_vector(word, !stop_word));
    }
    if (result.empty())
        for (const auto& word : normalized)
            if (seen.insert(word).second) result.push_back(token_vector(word));
    return result;
}

using Attachment = std::pair<AnchorKind, std::string>;

std::string anchor_label(std::string_view text) {
    std::string result;
    for (const auto& word : words(text, false)) {
        if (!result.empty()) result += ' ';
        result += word;
    }
    return result;
}

std::vector<Attachment> episode_anchors(const std::string& content, const std::string& session,
                                        const std::vector<std::string>& entities,
                                        const std::vector<std::string>& temporal) {
    static const std::regex dated(
        R"(\b(?:[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}:[0-9]{2}|(?:January|February|March|April|May|June|July|August|September|October|November|December) [0-9]{1,2}(?:, ?[0-9]{4})?|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b)",
        std::regex::icase);
    std::set<Attachment> result;
    for (const auto& name : entities)
        if (auto label = anchor_label(name); !label.empty()) result.emplace(AnchorKind::entity, std::move(label));
    for (const auto& date : temporal)
        if (auto label = anchor_label(date); !label.empty()) result.emplace(AnchorKind::temporal, std::move(label));
    constexpr auto word_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"sv;
    std::string_view tail = content;
    while (true) {
        const auto start = tail.find_first_of(word_chars);
        if (start == tail.npos) break;
        tail.remove_prefix(start);
        const auto name = tail.substr(0, tail.find_first_not_of(word_chars));
        if (name.size() >= 3 && name.front() >= 'A' && name.front() <= 'Z' && name.find('_') == name.npos)
            result.emplace(AnchorKind::entity, anchor_label(name));
        tail.remove_prefix(name.size());
    }
    constexpr auto whitespace = " \t\n\r\f\v"sv;
    std::string date_text;
    date_text.reserve(content.size());
    bool was_space = false;
    for (char c : content) {
        const bool space = whitespace.find(c) != whitespace.npos;
        if (!space || !was_space) date_text.push_back(space ? ' ' : c);
        was_space = space;
    }
    for (std::sregex_iterator it(date_text.begin(), date_text.end(), dated), end; it != end; ++it)
        result.emplace(AnchorKind::temporal, anchor_label(it->str()));
    if (!session.empty()) result.emplace(AnchorKind::session, session);
    return {result.begin(), result.end()};
}

std::string evidence_label(Relation relation, Id source) {
    return std::to_string(static_cast<std::uint32_t>(relation)) + ":" + std::to_string(source);
}

void string_field(std::string& out, std::string_view value) {
    if (value.size() > max_payload) throw std::invalid_argument("episode field too large");
    put(out, static_cast<std::uint32_t>(value.size()));
    out.append(value);
}

std::string_view read_field(Reader& in) {
    return in.take(in.number<std::uint32_t>());
}

}  // namespace

struct EpisodicEngine::Impl {
    struct Anchor {
        Attachment node;
        std::vector<Id> members;
        Relation relation{};
    };

    struct EdgeRef {
        std::size_t anchor;
        std::size_t position;
    };

    struct Episode {
        std::string key;
        std::size_t text_offset = 0;
        std::size_t text_size = 0;
        std::size_t tokens_offset = 0;
        std::size_t tokens_count = 0;
        Id superseded_by = 0;
        std::uint32_t stale_hops = 0;
        std::vector<EdgeRef> anchors;
        std::vector<Id> children;
    };

    File file;
    Mapping map;
    const std::uint64_t owner_fork = current_fork_generation();
    std::size_t end = episodic_magic.size();
    bool healthy = true;
    std::vector<Episode> episodes{1};
    std::vector<Anchor> hubs;
    std::array<std::unordered_map<std::string, std::size_t>, 4> hub_ids;
    std::unordered_map<std::string, Id> keys;

    explicit Impl(const std::string& path)
        : file(open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600)) {
        if (flock(file.fd, LOCK_EX | LOCK_NB) < 0) io_error("lock .teresis v2");
        struct stat info{};
        if (fstat(file.fd, &info) < 0) io_error("fstat");
        if (!S_ISREG(info.st_mode)) throw std::invalid_argument(".teresis requires a regular file");
        auto length = static_cast<std::size_t>(info.st_size);
        map.grow(file.fd, std::max(length, end));
        if (length < end) {
            if (!episodic_magic.starts_with(std::string_view(map.data, length))) bad_episode();
            write_at(file.fd, episodic_magic, 0);
            flush(file.fd);
            const auto parent = std::filesystem::path(path).parent_path();
            File directory(open(parent.empty() ? "." : parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
            flush(directory.fd, true);
            length = end;
        }
        if (std::string_view(map.data, end) != episodic_magic) bad_episode();
        while (length - end >= episode_header) {
            const std::string_view tail(map.data + end, length - end);
            Reader header{tail};
            const auto size = header.number<std::uint32_t>();
            const auto crc = header.number<std::uint32_t>();
            if (size > max_payload || header.number<std::uint32_t>() != snapshot_checksum(tail.substr(0, 8)))
                bad_episode();
            if (size > header.rest.size()) break;
            const auto body = header.take(size);
            if (header.rest.size() < episodic_commit.size()) {
                if (!episodic_commit.starts_with(header.rest)) bad_episode();
                break;
            }
            if (!header.rest.starts_with(episodic_commit) || snapshot_checksum(body) != crc) bad_episode();
            replay(body);
            end += episode_header + size + episodic_commit.size();
        }
        if (length != end) {
            if (ftruncate(file.fd, static_cast<off_t>(end)) < 0) io_error("recover .teresis v2");
            flush(file.fd);
        }
    }

    void check() const {
        if (current_fork_generation() != owner_fork)
            throw std::runtime_error("cannot use an inherited .teresis handle after fork");
        if (!healthy) throw std::runtime_error(".teresis write failed; close and reopen");
    }

    const Episode& get(Id id) const {
        if (!id || id >= episodes.size()) throw std::out_of_range("unknown episode id");
        return episodes[id];
    }

    bool active(Id id) const { return !episodes[id].superseded_by && !episodes[id].stale_hops; }

    void attach(Id episode, std::size_t anchor) {
        auto& members = hubs[anchor].members;
        episodes[episode].anchors.push_back({anchor, members.size()});
        members.push_back(episode);
    }

    std::size_t intern(AnchorKind kind, std::string label, Relation relation = {}) {
        auto& index = hub_ids[static_cast<std::size_t>(kind) - 1];
        const auto [it, added] = index.try_emplace(label, hubs.size());
        if (added) hubs.push_back({{kind, std::move(label)}, {}, relation});
        return it->second;
    }

    void evidence(Id source, Id dest, Relation relation) {
        const auto anchor = intern(AnchorKind::evidence, evidence_label(relation, source), relation);
        if (hubs[anchor].members.empty()) attach(source, anchor);
        attach(dest, anchor);
        if (relation != Relation::derives) return;
        auto& parent = episodes[source];
        auto& child = episodes[dest];
        parent.children.push_back(dest);
        const auto hops = parent.superseded_by ? 1 : parent.stale_hops ? parent.stale_hops + 1 : 0;
        if (hops && (!child.stale_hops || hops < child.stale_hops)) child.stale_hops = hops;
    }

    void revise(Id source, Id by) {
        episodes[source].superseded_by = by;
        evidence(source, by, Relation::supersedes);
        std::queue<std::pair<Id, std::uint32_t>> pending;
        pending.emplace(source, 0);
        while (!pending.empty()) {
            auto [id, hops] = pending.front();
            pending.pop();
            for (const auto next : episodes[id].children) {
                auto& child = episodes[next];
                if (child.superseded_by || (child.stale_hops && child.stale_hops <= hops + 1)) continue;
                child.stale_hops = hops + 1;
                pending.emplace(next, hops + 1);
            }
        }
    }

    void replay(std::string_view bytes) {
        Reader in{bytes};
        const auto id = static_cast<Id>(episodes.size());
        const auto replaces = in.number<Id>();
        const auto text = read_field(in);
        const auto key = read_field(in);
        if (text.empty() || replaces >= id || (replaces && episodes[replaces].superseded_by))
            bad_episode();
        Episode record;
        record.key = key;
        if (const auto it = keys.find(record.key); it != keys.end() &&
            !episodes[it->second].superseded_by && it->second != replaces) bad_episode();
        record.text_offset = text.data() - map.data;
        record.text_size = text.size();
        record.tokens_count = in.number<std::uint32_t>();
        record.tokens_offset = in.take(record.tokens_count * token_bytes).data() - map.data;
        episodes.push_back(std::move(record));
        const auto anchors = in.number<std::uint32_t>();
        for (std::uint32_t i = 0; i < anchors; ++i) {
            const auto kind = static_cast<AnchorKind>(in.number<std::uint8_t>());
            const auto label = read_field(in);
            if (kind < AnchorKind::entity || kind > AnchorKind::session || label.empty()) bad_episode();
            attach(id, intern(kind, std::string(label)));
        }
        const auto links = in.number<std::uint32_t>();
        for (std::uint32_t i = 0; i < links; ++i) {
            const auto source = in.number<Id>();
            const auto relation = static_cast<Relation>(in.number<std::uint32_t>());
            if (!source || source >= id || !evidence_type(relation)) bad_episode();
            evidence(source, id, relation);
        }
        if (!in.rest.empty()) bad_episode();
        if (!key.empty()) keys[episodes[id].key] = id;
        if (replaces) revise(replaces, id);
    }

    void spread(const std::vector<float>& seeds, std::vector<float>& scores) const {
        std::vector<Hit> origins;
        for (Id id = 1; id < episodes.size(); ++id)
            if (seeds[id] > 0 && active(id)) origins.push_back({id, seeds[id]});
        sort_top(origins, 24, lexical_order);
        std::vector<float> propagated(scores.size());
        for (const auto& origin : origins) {
            std::unordered_map<Id, float> frontier{{origin.id, origin.score}};
            for (int step = 0; step < 2 && !frontier.empty(); ++step) {
                std::unordered_map<Id, float> next;
                for (const auto& [source, activation] : frontier) {
                    for (const auto edge : episodes[source].anchors) {
                        const auto& hub = hubs[edge.anchor];
                        if (hub.relation == Relation::contradicts || hub.relation == Relation::supersedes)
                            continue;
                        auto begin = std::size_t{0}, end = hub.members.size();
                        if (hub.node.first == AnchorKind::session) {
                            begin = edge.position > 2 ? edge.position - 2 : 0;
                            end = std::min(end, edge.position + 3);
                        }
                        const auto degree = end - begin;
                        if (degree < 2 || degree > 64) continue;
                        const float attenuation = hub.node.first == AnchorKind::evidence ? 0.60f :
                                                  hub.node.first == AnchorKind::entity ? 0.35f : 0.25f;
                        const float message = activation * attenuation / std::sqrt(static_cast<float>(degree - 1));
                        for (auto i = begin; i < end; ++i) {
                            const auto dest = hub.members[i];
                            if (dest == source || dest == origin.id || !active(dest)) continue;
                            next[dest] = std::max(next[dest], message);
                            propagated[dest] = std::max(propagated[dest], message);
                        }
                    }
                }
                if (step == 0 && next.size() > 24) {
                    std::vector<Hit> ranked;
                    for (const auto& [id, score] : next) ranked.push_back({id, score});
                    sort_top(ranked, 24, lexical_order);
                    next.clear();
                    for (const auto& hit : ranked) next.emplace(hit.id, hit.score);
                }
                frontier = std::move(next);
            }
        }
        for (Id id = 1; id < episodes.size(); ++id) scores[id] += propagated[id];
    }
};

EpisodicEngine::EpisodicEngine(const std::string& path) : impl_(std::make_unique<Impl>(path)) {}
EpisodicEngine::~EpisodicEngine() = default;

std::size_t EpisodicEngine::size() const {
    impl_->check();
    return impl_->episodes.size() - 1;
}

Id EpisodicEngine::add(const std::string& content, const std::string& key, Id replaces,
                       const std::vector<Evidence>& evidence, const std::string& session,
                       const std::vector<std::string>& entities, const std::vector<std::string>& temporal) {
    auto& s = *impl_;
    s.check();
    if (content.empty() || content.size() > max_payload) throw std::invalid_argument("invalid episode size");
    const Id id = s.episodes.size();
    if (!key.empty()) {
        const auto it = s.keys.find(key);
        if (it != s.keys.end() && !s.episodes[it->second].superseded_by) {
            if (replaces && replaces != it->second) throw std::invalid_argument("replacement conflicts with key");
            replaces = it->second;
        }
    }
    if (replaces >= id || (replaces && s.episodes[replaces].superseded_by))
        throw std::invalid_argument("replacement must be a current episode");
    std::set<std::pair<Id, Relation>> links;
    for (const auto& link : evidence) {
        if (!link.source || link.source >= id || !evidence_type(link.relation))
            throw std::invalid_argument("invalid evidence");
        links.emplace(link.source, link.relation);
    }
    const auto tokens = episode_tokens(content, true);
    const auto anchors = episode_anchors(content, session, entities, temporal);
    if (tokens.size() > max_payload / token_bytes || anchors.size() > max_payload / 5 ||
        links.size() > max_payload / 12) throw std::invalid_argument("episode index too large");
    std::string body;
    put(body, replaces);
    string_field(body, content);
    string_field(body, key);
    put(body, static_cast<std::uint32_t>(tokens.size()));
    for (const auto& token : tokens) {
        put(body, token.exact);
        body.push_back(token.fuzzy);
        body.append(reinterpret_cast<const char*>(token.shape.data()), token.shape.size());
    }
    put(body, static_cast<std::uint32_t>(anchors.size()));
    for (const auto& [kind, label] : anchors) {
        body.push_back(static_cast<char>(kind));
        string_field(body, label);
    }
    put(body, static_cast<std::uint32_t>(links.size()));
    for (const auto& [source, relation] : links) {
        put(body, source);
        put(body, static_cast<std::uint32_t>(relation));
    }
    if (body.size() > max_payload) throw std::invalid_argument("episode too large");

    std::string frame;
    put(frame, static_cast<std::uint32_t>(body.size()));
    put(frame, snapshot_checksum(body));
    put(frame, snapshot_checksum(frame));
    frame += body;
    if (s.end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame.size() - episodic_commit.size())
        throw std::overflow_error(".teresis file offset overflow");
    const auto next = s.end + frame.size() + episodic_commit.size();
    s.map.grow(s.file.fd, next);
    s.healthy = false;
    write_at(s.file.fd, frame, s.end);
    flush(s.file.fd);
    write_at(s.file.fd, episodic_commit, s.end + frame.size());
    flush(s.file.fd);
    s.replay({s.map.data + s.end + episode_header, body.size()});
    s.end = next;
    s.healthy = true;
    return id;
}

Node EpisodicEngine::get(Id id) const {
    const auto& s = *impl_;
    s.check();
    const auto& episode = s.get(id);
    return {id, std::string(s.map.data + episode.text_offset, episode.text_size), episode.key,
            episode.superseded_by, episode.stale_hops};
}

std::vector<Attachment> EpisodicEngine::anchors(Id id) const {
    const auto& s = *impl_;
    s.check();
    std::vector<Attachment> result;
    for (const auto edge : s.get(id).anchors) result.push_back(s.hubs[edge.anchor].node);
    return result;
}

std::vector<Hit> EpisodicEngine::search(const std::string& query, std::size_t k, bool include_stale, bool graph) const {
    const auto& s = *impl_;
    s.check();
    if (!k || s.episodes.size() <= 1) return {};
    if (query.size() > max_payload) throw std::invalid_argument("query too large");
    const auto tokens = episode_tokens(query, false);
    if (tokens.empty()) return {};
    if (tokens.size() > max_vectors) throw std::invalid_argument("too many distinct query tokens");
    std::size_t active_count = 0;
    for (Id id = 1; id < s.episodes.size(); ++id)
        active_count += s.active(id);
    std::vector<float> scores(s.episodes.size());
    std::vector<std::uint8_t> matches(scores.size());
    std::unordered_map<std::uint64_t, std::uint8_t> fuzzy_cache;
    const auto dot_product_for_shape = dot_product();
    float total = 0;
    for (const auto& token : tokens) {
        std::size_t df = 0;
        fuzzy_cache.clear();
        for (Id id = 1; id < s.episodes.size(); ++id) {
            if (!include_stale && !s.active(id)) continue;
            const auto& episode = s.episodes[id];
            const char* packed = s.map.data + episode.tokens_offset;
            std::uint8_t best = 0;
            for (std::size_t i = 0; i < episode.tokens_count; ++i, packed += token_bytes) {
                const auto exact = Reader{{packed, sizeof(std::uint64_t)}}.number<std::uint64_t>();
                if (exact == token.exact) {
                    best = 127;
                    break;
                }
                if (!token.fuzzy || !packed[sizeof(exact)]) continue;
                const auto found = fuzzy_cache.find(exact);
                if (found != fuzzy_cache.end()) {
                    best = std::max(best, found->second);
                    continue;
                }
                const auto* shape = reinterpret_cast<const std::int8_t*>(packed + sizeof(exact) + 1);
                const auto dot = dot_product_for_shape(token.shape.data(), shape, token_dim);
                const float cosine = std::min(1.0f, dot / (127.0f * 127));
                const auto similarity = static_cast<std::uint8_t>(std::max(0.0f, (cosine - 0.5f) * 127));
                if (fuzzy_cache.size() < 8192) fuzzy_cache.emplace(exact, similarity);
                best = std::max(best, similarity);
            }
            matches[id] = best;
            df += best == 127 && s.active(id);
        }
        const float weight = 1 + std::log(static_cast<float>(active_count + 1) / (df + 1));
        total += weight * 127;
        for (Id id = 1; id < s.episodes.size(); ++id) {
            if (!include_stale && !s.active(id)) continue;
            scores[id] += matches[id] * weight;
        }
    }
    for (auto& score : scores) score /= total;
    if (graph) {
        const auto seeds = scores;
        s.spread(seeds, scores);
    }
    std::vector<Hit> result;
    for (Id id = 1; id < s.episodes.size(); ++id) {
        if (scores[id] <= 0 || (!include_stale && !s.active(id))) continue;
        const auto& episode = s.episodes[id];
        const float score = episode.superseded_by ? scores[id] * 0.1f :
                            episode.stale_hops ? scores[id] * 0.25f / episode.stale_hops : scores[id];
        result.push_back({id, score});
    }
    sort_top(result, k, lexical_order);
    return result;
}

}  // namespace teresis

namespace teresis::agent {
std::string stem(const std::string& word) { return porter(word); }
void pieces(std::string word, const std::function<void(std::string&&)>& emit) { split_unspaced(std::move(word), emit); }
std::size_t unspaced_pieces(std::string_view text) {
    std::size_t n = 0;
    scan_words(text, false, [&](std::string&& word) {
        split_unspaced(std::move(word), [&](std::string&& w) {
            // A run of n characters gives n - 1 pairs, and a lone one itself.
            n += lead_unspaced(w);
        });
    });
    return n;
}
template<class Emit>
void for_each_piece(std::string_view text, Emit&& emit) {
    scan_words(text, false, [&](std::string&& word) {
        split_unspaced(std::move(word), emit);
    });
}

Id Index::append(std::string_view text) {
    if (text.size() > UINT32_MAX) throw std::length_error("document limit exceeded");
    const auto id = static_cast<Id>(size() + 1);
    Id length = 0;
    // Document ordinals increase monotonically. While indexing a document,
    // repeated words can update its last posting directly, even across a
    // restored checkpoint. No list of all tokens or touched terms is needed.
    for_each_piece(text, [&](const std::string& piece) {
        auto& list = tail(piece);
        if (list.last_doc == id) ++list.frequency.back();
        else list.publish(id, 1);
        ++length;
    });
    lengths.push_back(length);
    return id;
}

std::vector<std::string> tokenize(std::string_view text) {
    std::vector<std::string> out;
    for_each_piece(text, [&](std::string&& w) { out.push_back(std::move(w)); });
    return out;
}

void scan_terms(std::string_view text, const TermVisitor& visit) {
    scan_words(text, false, [&](std::string&& w, std::size_t begin, std::size_t end) {
        visit(porter(std::move(w)), begin, end);
    });
}

std::vector<std::string> query_stems(std::string_view query) {
    std::vector<std::string> stems;
    for (const auto& word : query_words(query))
        scan_terms(word, [&](auto stem, auto, auto) { stems.push_back(std::move(stem)); });
    return stems;
}

std::vector<Hit> rank(const Index& index, const View& view,
                      const std::function<std::string_view(teresis::Id)>& content,
                      std::string_view text, std::size_t k) {
    const std::size_t total = view.count;
    const auto length = view.length;
    if (!total || !k) return {};
    const double avg = length ? static_cast<double>(length) / total : 1;
    const double b = std::clamp(0.35 + 0.35 * (avg - 50) / 100, 0.35, 0.70);
    const double c0 = 1.2 * (1.0 - b), c1 = 1.2 * b / avg;
    using List = Index::Terms;
    const auto size = index.size() + 1;
    const auto cap = std::max<std::size_t>(256, size / 8);
    std::vector<std::uint64_t> masks;
    std::vector<std::uint32_t> sums, combined;
    auto lookup = [&](const std::string& stem) { return index.spellings(stem); };
    auto frequency = [&](auto&, const List& list) {
        return static_cast<double>(index.document_count(view, list, masks));
    };
    auto accumulate = [&](const List& list, double idf, float* dest, std::vector<std::uint32_t>& touched,
                          bool& dense, bool& dirty) {
        dirty = true;
        auto score = [&](std::uint32_t id, std::uint32_t tf) {
            const auto delta = static_cast<float>(idf * 2.2 * tf / (tf + (c0 + c1 * index.lengths[id])));
            if (!dest[id] && delta > 0 && !dense) {
                if (touched.size() < cap) touched.push_back(id);
                else dense = true;
            }
            dest[id] += delta;
        };
        if (list.size() == 1) {
            index.visit(view, list.front(), score);
            return;
        }
        sums.resize(size);
        combined.clear();
        for (const auto& spelling : list) {
            index.visit(view, spelling, [&](auto id, auto tf) {
                if (!sums[id]) combined.push_back(id);
                sums[id] += tf;
            });
        }
        for (auto id : combined) score(id, std::exchange(sums[id], 0));
    };
    auto result = lexical_rank<List, true>(text, std::max(ranking_pool, k), false, true, total, size, cap,
        lookup, frequency,
        accumulate, content, [](auto, int) { return teresis::Id{0}; }, [](auto, bool) { return false; });
    if (result.size() > k) result.resize(k);
    return result;
}
} // namespace teresis::agent
