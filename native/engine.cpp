#include "engine.h"
#include "kernels.h"

#include <algorithm>
#include <array>
#include <bit>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <cwctype>
#include <filesystem>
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
#include <span>
#include <stdexcept>
#include <string_view>
#include <system_error>
#include <unordered_map>
#include <unordered_set>

#include <fcntl.h>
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
void put(std::string& out, T value) {
    for (std::size_t i = 0; i < sizeof(T); ++i) {
        out.push_back(static_cast<char>(value & 255));
        value >>= 8;
    }
}

template <typename T>
void patch(std::string& out, std::size_t offset, T value) {
    for (std::size_t i = 0; i < sizeof(T); ++i) {
        out[offset + i] = static_cast<char>(value & 255);
        value >>= 8;
    }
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
        T value = 0;
        const auto bytes = take(sizeof(T));
        for (std::size_t i = 0; i < sizeof(T); ++i) {
            value |= static_cast<T>(static_cast<unsigned char>(bytes[i])) << (8 * i);
        }
        return value;
    }
};

template <std::uint32_t Polynomial = 0xEDB88320u>
std::uint32_t checksum(std::string_view bytes) {
    static constexpr auto table = [] {
        std::array<std::uint32_t, 256> result{};
        for (std::uint32_t i = 0; i < result.size(); ++i) {
            auto x = i;
            for (int bit = 0; bit < 8; ++bit) x = (x >> 1) ^ (Polynomial & (0u - (x & 1)));
            result[i] = x;
        }
        return result;
    }();
    std::uint32_t crc = ~0u;
    for (unsigned char c : bytes) crc = table[(crc ^ c) & 255] ^ (crc >> 8);
    return ~crc;
}

}  // namespace

namespace kernels {
namespace {

#if defined(__x86_64__)
[[gnu::target("sse4.2")]]
std::uint32_t crc32c_hardware(std::string_view bytes) {
    std::uint64_t crc = ~0u;
    while (bytes.size() >= sizeof(crc)) {
        std::uint64_t word;
        std::memcpy(&word, bytes.data(), sizeof(word));
        crc = _mm_crc32_u64(crc, word);
        bytes.remove_prefix(sizeof(word));
    }
    for (unsigned char c : bytes) crc = _mm_crc32_u8(crc, c);
    return ~static_cast<std::uint32_t>(crc);
}

[[gnu::target("avx2")]]
int dot_avx2(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto sums = _mm256_setzero_si256();
    while (n >= 16) {
        // Widen both operands before madd: no unsigned bias or int16 saturation.
        const auto x = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(a)));
        const auto y = _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(b)));
        sums = _mm256_add_epi32(sums, _mm256_madd_epi16(x, y));
        a += 16;
        b += 16;
        n -= 16;
    }
    auto sum = _mm_add_epi32(_mm256_castsi256_si128(sums), _mm256_extracti128_si256(sums, 1));
    sum = _mm_hadd_epi32(sum, sum);
    sum = _mm_hadd_epi32(sum, sum);
    return _mm_cvtsi128_si32(sum) + dot_scalar(a, b, n);
}

[[gnu::target("avx2")]]
void positive_hits_avx2(std::span<const float> scores, std::vector<Hit>& hits) {
    std::size_t i = 1;  // id 0 is reserved.
    const auto zero = _mm256_setzero_ps();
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
    while (bytes.size() >= 8) {
        std::uint64_t word;
        std::memcpy(&word, bytes.data(), sizeof(word));
        if constexpr (std::endian::native == std::endian::big) word = __builtin_bswap64(word);
        crc = __crc32cd(crc, word);
        bytes.remove_prefix(sizeof(word));
    }
    if (bytes.size() >= 4) {
        std::uint32_t word;
        std::memcpy(&word, bytes.data(), sizeof(word));
        if constexpr (std::endian::native == std::endian::big) word = __builtin_bswap32(word);
        crc = __crc32cw(crc, word);
        bytes.remove_prefix(sizeof(word));
    }
    for (unsigned char c : bytes) crc = __crc32cb(crc, c);
    return ~crc;
}

int dot_neon(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto sums = vdupq_n_s32(0);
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

#if defined(__clang__)
[[gnu::target("dotprod")]]
#else
// GCC declares vdotq_s32 with this target in arm_neon.h.
[[gnu::target("arch=armv8.2-a+dotprod")]]
#endif
int dot_arm_dotprod(const std::int8_t* a, const std::int8_t* b, std::size_t n) {
    auto sums = vdupq_n_s32(0);
    while (n >= 16) {
        sums = vdotq_s32(sums, vld1q_s8(a), vld1q_s8(b));
        a += 16;
        b += 16;
        n -= 16;
    }
    return vaddvq_s32(sums) + dot_scalar(a, b, n);
}

void positive_hits_neon(std::span<const float> scores, std::vector<Hit>& hits) {
    std::size_t i = 1;
    const auto zero = vdupq_n_f32(0);
    const std::uint32_t bits[] = {1, 2, 4, 8};
    for (; i + 4 <= scores.size(); i += 4) {
        const auto block = vld1q_f32(scores.data() + i);
        auto mask = vaddvq_u32(vandq_u32(vcgtq_f32(block, zero), vld1q_u32(bits)));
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

Quantized quantize(const std::vector<float>& vector) {
    float scale = 0;
    for (float x : vector) {
        if (!std::isfinite(x)) throw std::invalid_argument("vector entries must be finite");
        scale = std::max(scale, std::abs(x));
    }
    if (scale == 0) throw std::invalid_argument("vectors must be nonzero");
    Quantized result;
    result.reserve(vector.size());
    for (float x : vector) result.push_back(static_cast<std::int8_t>(std::lround((x / scale) * 127)));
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

bool evidence_type(Relation relation) {
    return relation == Relation::supports || relation == Relation::contradicts || relation == Relation::derives;
}

using namespace std::string_view_literals;

bool digit(char c) { return c >= '0' && c <= '9'; }

int shape(std::string_view word, bool* has_vowel = nullptr, bool* cvc = nullptr) {
    unsigned tail = 0;
    bool consonant = false;
    bool previous_vowel = false;
    int m = 0;
    for (char c : word) {
        const bool vowel = "aeiou"sv.find(c) != std::string_view::npos || (c == 'y' && consonant);
        if (has_vowel && vowel) *has_vowel = true;
        if (previous_vowel && !vowel) ++m;
        previous_vowel = vowel;
        tail = ((tail << 1) | static_cast<unsigned>(vowel)) & 7;
        consonant = !vowel;
    }
    if (cvc) *cvc = word.size() >= 3 && tail == 2 && "wxy"sv.find(word.back()) == std::string_view::npos;
    return m;
}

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
                     "aeioulsz"sv.find(w.back()) == std::string_view::npos) w.pop_back();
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
    using Rule = std::pair<std::string_view, std::string_view>;
    static constexpr Rule step2[] = {
        {"ational","ate"}, {"tional","tion"}, {"enci","ence"}, {"anci","ance"}, {"izer","ize"},
        {"logi","log"}, {"bli","ble"}, {"alli","al"}, {"entli","ent"}, {"eli","e"}, {"ousli","ous"},
        {"ization","ize"}, {"ation","ate"}, {"ator","ate"}, {"alism","al"}, {"iveness","ive"},
        {"fulness","ful"}, {"ousness","ous"}, {"aliti","al"}, {"iviti","ive"}, {"biliti","ble"},
    };
    static constexpr Rule step3[] = {
        {"icate","ic"}, {"ative",""}, {"alize","al"}, {"iciti","ic"}, {"ical","ic"}, {"ful",""}, {"ness",""},
    };
    for (const auto rules : {std::span<const Rule>(step2), std::span<const Rule>(step3)}) {
        Rule best;
        for (const auto& rule : rules)
            if (rule.first.size() > best.first.size() && w.size() > rule.first.size() && w.ends_with(rule.first))
                best = rule;
        if (!best.first.empty() && shape(stem(best.first.size())) > 0)
            w.replace(w.size() - best.first.size(), best.first.size(), best.second);
    }
    std::string_view best;
    for (auto suffix : {"al"sv,"ance"sv,"ence"sv,"er"sv,"ic"sv,"able"sv,"ible"sv,"ant"sv,"ement"sv,
                        "ment"sv,"ent"sv,"ion"sv,"ou"sv,"ism"sv,"ate"sv,"iti"sv,"ous"sv,"ive"sv,"ize"sv})
        if (suffix.size() > best.size() && w.size() > suffix.size() && w.ends_with(suffix)) best = suffix;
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

std::vector<std::string> words(std::string_view text, bool query = false) {
    static const auto locale = [] {
        const auto utf8 = newlocale(LC_CTYPE_MASK, "C.UTF-8", nullptr);
        return utf8 ? utf8 : newlocale(LC_CTYPE_MASK, "en_US.UTF-8", nullptr);
    }();
    static constexpr std::string_view latin = "aaaaaa\0ceeeeiiii\0nooooo\0\0uuuuy\0y"sv;
    std::vector<std::string> result;
    std::string word;
    auto emit = [&] {
        while (!word.empty() && (word.back() == '\'' || word.back() == '-' || word.back() == '.')) word.pop_back();
        if (!word.empty()) result.push_back(std::move(word));
        word.clear();
    };
    while (!text.empty()) {
        std::uint32_t cp = static_cast<unsigned char>(text.front());
        text.remove_prefix(1);
        bool alnum;
        if (cp < 128) {
            if (cp >= 'A' && cp <= 'Z') cp += 32;
            alnum = (cp >= 'a' && cp <= 'z') || (cp >= '0' && cp <= '9');
        } else {
            int n = cp >= 0xc2 && cp <= 0xdf ? 1 : cp <= 0xef && cp >= 0xe0 ? 2 :
                    cp <= 0xf4 && cp >= 0xf0 ? 3 : 0;
            cp &= n ? (1u << (6 - n)) - 1 : 0;
            for (; n; --n) {
                if (text.empty() || (static_cast<unsigned char>(text.front()) & 0xc0) != 0x80) {
                    cp = 0;
                    break;
                }
                cp = (cp << 6) | (static_cast<unsigned char>(text.front()) & 63);
                text.remove_prefix(1);
            }
            if (cp == 0x2019) cp = '\'';
            if (cp >= 0xff01 && cp <= 0xff5e) cp -= 0xfee0;
            if (locale) cp = towlower_l(cp, locale);
            if (!query && cp >= 0xe0 && cp <= 0xff && latin[cp - 0xe0]) cp = latin[cp - 0xe0];
            if (!query && cp >= 0x300 && cp <= 0x36f && !word.empty()) continue;
            alnum = locale && iswalnum_l(cp, locale);
        }
        if (alnum || (query && (cp == '_' || (!word.empty() && (cp == '\'' || cp == '-' || cp == '.')))))
            utf8_append(word, cp);
        else emit();
    }
    emit();
    return result;
}

std::vector<std::string> query_words(std::string_view text, bool fallback = true) {
    static constexpr auto stop =
        " a an and are as at be been but by can could did do does doing for from had has have having he her here hers"
        " him his how i if in into is it its itself just me my of on or our ours she should so some such than that"
        " the their them then there these they this those to too us was we were what when where which while who whom"
        " why will with would you your yours about after again all also am any because before being below between both"
        " down during each few further more most no nor not now off once only other out over own same under until up very "sv;
    static constexpr auto contractions =
        " aren't can't couldn't didn't doesn't don't hadn't hasn't haven't he'd he'll he's i'd i'll i'm i've isn't"
        " it's let's mightn't mustn't shan't she'd she'll she's shouldn't that's there's they'd they'll they're"
        " they've wasn't we'd we'll we're we've weren't what's where's who's won't wouldn't you'd you'll you're you've "sv;
    auto raw = words(text, true);
    std::vector<std::string> terms;
    for (auto& word : raw) {
        if (contractions.find(" " + word + " ") != std::string_view::npos) {
            if (word.ends_with("'s")) word.resize(word.size() - 2);
            continue;
        }
        if (word.ends_with("'s") && word.size() > 2) word.resize(word.size() - 2);
        if (stop.find(" " + word + " ") == std::string_view::npos) terms.push_back(word);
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

struct PackedQuery {
    std::vector<Quantized> packed;
    std::vector<float> norms;
    std::size_t dim;
    kernels::Dot dot = dot_product();

    PackedQuery(const Vectors& query, std::size_t dimension) : dim(validate_vectors(query, dimension)) {
        for (const auto& vector : query) {
            packed.push_back(quantize(vector));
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

}  // namespace

struct Engine::Impl {
    struct Record {
        std::size_t text_offset = 0;
        std::size_t text_size = 0;
        std::string key;
        std::uint32_t length = 0;
        std::size_t session_size = 0;
        Id previous = 0;
        Id next = 0;
        std::size_t vector_offset = 0;
        std::size_t key_offset = 0;
        std::vector<float> norms;
        Id superseded_by = 0;
        std::uint32_t stale_hops = 0;
        std::vector<Edge> outgoing;
        std::vector<Edge> incoming;
    };

    File file;
    Mapping map;
    const std::string path;
    const bool read_only;
    const pid_t owner = getpid();
    mode_t permissions = 0600;
    std::size_t observed = 0;
    std::recursive_mutex mutex;
    unsigned access_depth = 0;
    std::size_t end = magic.size();
    std::size_t frame_header = checked_header;
    std::size_t dimension = 0;
    std::size_t quarantined = 0;
    std::size_t checkpoint_records = 0;
    std::size_t mapped_index = 0;
    std::size_t mapped_index_size = 0;
    std::size_t mapped_prefix = 0;
    // Directory offsets are relative to the index, not pointers into a mapping
    // that can move when the tail grows.
    std::size_t terms_dir = 0, neighbors_dir = 0, outgoing_dir = 0, keys_dir = 0, sessions_dir = 0;
    std::size_t term_count = 0, key_count = 0, session_count = 0;
    std::size_t checkpoint_end = magic.size();
    struct Stats { std::uint64_t count = 0, length = 0; };
    std::array<Stats, 3> stats{};  // history, active (including stale), current
    bool healthy = true;
    bool running_tool = false;
    bool quarantine_saved = false;
    std::vector<Record> records{1};  // tail IDs are relative to checkpoint_records
    struct Revision { Id by; std::uint32_t hops; };
    std::unordered_map<Id, Revision> revisions;
    std::unordered_map<Id, std::vector<Edge>> new_outgoing;
    std::unordered_map<Id, Id> new_neighbors;
    std::unordered_map<std::string, Id> keys;
    struct Posting {
        Id id;
        std::uint32_t content;
        std::uint32_t key;
    };
    std::unordered_map<std::string, std::vector<Posting>> postings;
    std::unordered_map<std::string, Id> sessions;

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

    bool restore_snapshot(std::size_t length) {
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
                    if (snapshot_checksum(index) != header->index_crc ||
                        snapshot_checksum(bytes.substr(0, offset)) != header->prefix_crc) return false;
                    Reader metadata{index};
                    if (metadata.rest.size() < 12 || metadata.number<std::uint32_t>() > max_dimension) return false;
                    const auto count = metadata.number<std::uint64_t>();
                    if (count > metadata.rest.size() / 60) return false;
                    // Older checkpoints are still readable by replaying the checked log.
                    constexpr std::size_t footer_size = 80;
                    if (index.size() < footer_size || !index.ends_with("TRSREAD2")) return false;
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
                    for (auto& stat : stats) {
                        stat.count = trailer.number<std::uint64_t>();
                        stat.length = trailer.number<std::uint64_t>();
                        if (stat.count > count) corrupt();
                    }
                    if (stats[0].count != count) corrupt();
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
        return Reader{snapshot().substr(offset)}.number<std::uint64_t>();
    }
    Reader snapshot_record(Id id) const {
        const auto offset = entry(12 + (id - 1) * 8);
        if (offset >= terms_dir) corrupt();
        return Reader{snapshot().substr(offset)};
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
            if (!session) return r.key;
            return {map.data + r.key_offset + r.key.size(), r.session_size};
        }
        auto r = snapshot_record(id);
        const auto offset = r.number<std::uint64_t>();
        const auto text = r.number<std::uint32_t>();
        const auto key = r.number<std::uint32_t>();
        const auto size = r.number<std::uint32_t>();
        if (offset > mapped_prefix || std::uint64_t{text} + key + size > mapped_prefix - offset) corrupt();
        return {map.data + offset + text + (session ? key : 0), session ? size : key};
    }

    Id head(const std::string& name, bool session = false) const {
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
            for (const auto& e : incoming ? tail(id).incoming : tail(id).outgoing) visit(e);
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
                if (offset >= terms_dir) corrupt();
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
                    header->size > remaining.size() - snapshot_header - snapshot_footer) corrupt();
                const auto next = cursor + snapshot_header + header->size + snapshot_footer;
                removed += next - cursor;
                gaps.push_back({cursor, next, removed});
                cursor = next;
            } else {
                const auto payload = Reader{remaining}.number<std::uint32_t>();
                const auto length = frame_header + payload + commit.size();
                if (length > remaining.size()) corrupt();
                cursor += length;
            }
        }
        const auto relocate = [&](std::uint64_t offset) {
            const auto it = std::upper_bound(gaps.begin(), gaps.end(), offset,
                [](std::uint64_t value, const Gap& gap) { return value < gap.end; });
            if (it != gaps.end() && offset >= it->start) corrupt();
            return offset - (it == gaps.begin() ? 0 : std::prev(it)->removed);
        };
        const auto prefix_end = end - removed;
        std::string index;
        put(index, static_cast<std::uint32_t>(dimension));
        put(index, static_cast<std::uint64_t>(count));
        index.resize(index.size() + count * sizeof(std::uint64_t));
        for (Id id = 1; id <= count; ++id) {
            const auto offset = index.size();
            patch(index, 12 + (id - 1) * 8, static_cast<std::uint64_t>(offset));
            if (base(id)) {
                auto in = snapshot_record(id);
                auto fields = in;
                fields.take(20);
                const auto vectors = fields.number<std::uint32_t>();
                fields.take(24);
                const auto links = fields.number<std::uint32_t>();
                index += in.take(52 + std::size_t{vectors} * 4 + std::size_t{links} * 12);
                auto positions = snapshot_record(id);
                patch(index, offset, relocate(positions.number<std::uint64_t>()));
                positions.take(16);
                // A vector-less record can end at the commit marker, but
                // both offsets still lie within a preserved record frame.
                patch(index, offset + 24, relocate(positions.number<std::uint64_t>()));
                const auto [by, hops] = revision(id);
                patch(index, offset + 32, by);
                patch(index, offset + 40, hops);
                continue;
            }
            const auto& r = tail(id);
            put(index, relocate(r.text_offset));
            put(index, static_cast<std::uint32_t>(r.text_size));
            put(index, static_cast<std::uint32_t>(r.key.size()));
            put(index, static_cast<std::uint32_t>(r.session_size));
            put(index, static_cast<std::uint32_t>(r.norms.size()));
            put(index, relocate(r.vector_offset));
            put(index, r.superseded_by);
            put(index, r.stale_hops);
            put(index, r.length);
            put(index, static_cast<std::uint32_t>(r.incoming.size()));
            for (const auto norm : r.norms) put(index, std::bit_cast<std::uint32_t>(norm));
            for (const auto& edge : r.incoming) {
                put(index, edge.source);
                put(index, static_cast<std::uint32_t>(edge.relation));
            }
        }
        std::map<std::string_view, PostingList> sorted_terms;
        for (std::size_t i = 0; i < term_count; ++i) {
            const auto [term, list] = mapped_postings(i);
            sorted_terms.emplace(term, PostingList{nullptr, list});
        }
        for (const auto& [term, list] : postings) sorted_terms[term].owned = &list;
        put(index, static_cast<std::uint64_t>(sorted_terms.size()));
        std::vector<std::uint64_t> term_offsets;
        term_offsets.reserve(sorted_terms.size());
        for (const auto& [term, list] : sorted_terms) {
            term_offsets.push_back(index.size());
            put(index, static_cast<std::uint32_t>(term.size()));
            index += term;
            put(index, static_cast<std::uint32_t>(list.mapped.size() / 12 + (list.owned ? list.owned->size() : 0)));
            index += list.mapped;
            if (list.owned) for (const auto& hit : *list.owned) {
                put(index, static_cast<std::uint32_t>(hit.id));
                put(index, hit.content);
                put(index, hit.key);
            }
        }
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
        for (const auto offset : term_offsets) put(index, offset);
        for (Id id = 1; id <= count; ++id) {
            put(index, neighbor(id, -1));
            put(index, neighbor(id, 1));
        }
        for (const auto offset : outgoing) put(index, offset);
        const auto write_heads = [&](bool session) {
            std::map<std::string_view, Id> heads;
            const auto n = session ? session_count : key_count;
            const auto dir = session ? sessions_dir : keys_dir;
            for (std::size_t i = 0; i < n; ++i) {
                const auto id = entry(dir + i * 8);
                if (!id || !base(id)) corrupt();
                heads.emplace(label(id, session), id);
            }
            for (const auto& [name, id] : session ? sessions : keys) heads[name] = id;
            for (const auto& [name, id] : heads) put(index, id);
            return static_cast<std::uint64_t>(heads.size());
        };
        const auto key_total = write_heads(false);
        const auto session_total = write_heads(true);
        put(index, static_cast<std::uint64_t>(sorted_terms.size()));
        put(index, key_total);
        put(index, session_total);
        for (const auto& stat : stats) {
            put(index, stat.count);
            put(index, stat.length);
        }
        index += "TRSREAD2";
        const auto overhead = snapshot_header + snapshot_footer;
        if (prefix_end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - overhead ||
            index.size() > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - prefix_end - overhead)
            throw std::overflow_error(".teresis checkpoint offset overflow");
        replace_generation([&](int fd) {
            std::size_t cursor = 0, dest = 0;
            for (const auto& gap : gaps) {
                write_at(fd, {map.data + cursor, gap.start - cursor}, dest);
                dest += gap.start - cursor;
                cursor = gap.end;
            }
            write_at(fd, {map.data + cursor, end - cursor}, dest);
            Mapping prefix;
            prefix.grow(fd, prefix_end);
            std::string header(snapshot_magic);
            put(header, static_cast<std::uint64_t>(index.size()));
            put(header, snapshot_checksum({prefix.data, prefix_end}));
            put(header, snapshot_checksum(index));
            put(header, snapshot_checksum(header));
            put(header, std::uint32_t{0});
            std::string footer;
            put(footer, static_cast<std::uint64_t>(prefix_end));
            footer += snapshot_commit;
            write_at(fd, header, prefix_end);
            write_at(fd, index, prefix_end + snapshot_header);
            write_at(fd, footer, prefix_end + snapshot_header + index.size());
        });
    }

    void clear_index() {
        records = std::vector<Record>(1);
        decltype(keys){}.swap(keys);
        decltype(sessions){}.swap(sessions);
        decltype(postings){}.swap(postings);
        decltype(revisions){}.swap(revisions);
        decltype(new_outgoing){}.swap(new_outgoing);
        decltype(new_neighbors){}.swap(new_neighbors);
        mapped_index = mapped_index_size = mapped_prefix = 0;
        checkpoint_records = dimension = term_count = key_count = session_count = 0;
        end = checkpoint_end = magic.size();
        stats = {};
    }

    bool visible(Id id, bool stale) const {
        const auto [by, hops] = revision(id);
        return !by && (stale || !hops);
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
            auto r = snapshot_record(id);
            r.take(20);
            const auto count = r.number<std::uint32_t>();
            if (!count) return {};
            const auto offset = r.number<std::uint64_t>();
            if (count > max_vectors || offset > mapped_prefix || count * dimension > mapped_prefix - offset) corrupt();
            r.take(20);
            const auto norms = r.take(count * 4);
            return query.score(reinterpret_cast<const std::int8_t*>(map.data + offset), count, [&](std::size_t i) {
                return std::bit_cast<float>(Reader{norms.substr(i * 4, 4)}.number<std::uint32_t>());
            });
        }
        const auto& r = tail(id);
        if (r.norms.empty()) return {};
        return query.score(reinterpret_cast<const std::int8_t*>(map.data + r.vector_offset), r.norms.size(),
                           [&](std::size_t i) { return r.norms[i]; });
    }

    std::uint32_t document_length(Id id) const {
        if (!base(id)) return tail(id).length;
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

    struct PostingList {
        const std::vector<Posting>* owned = nullptr;
        std::string_view mapped;
        bool empty() const { return !owned && mapped.empty(); }
        template <typename Visit>
        void each(Visit visit) const {
            Reader in{mapped};
            while (!in.rest.empty())
                visit(Posting{in.number<std::uint32_t>(), in.number<std::uint32_t>(), in.number<std::uint32_t>()});
            if (owned) for (const auto& hit : *owned) visit(hit);
        }
    };

    std::pair<std::string_view, std::string_view> mapped_postings(std::size_t pos) const {
        const auto offset = entry(terms_dir + pos * 8);
        if (offset >= terms_dir) corrupt();
        Reader in{snapshot().substr(offset, terms_dir - offset)};
        const auto word = in.take(in.number<std::uint32_t>());
        const auto count = in.number<std::uint32_t>();
        if (count > checkpoint_records) corrupt();
        return {word, in.take(static_cast<std::size_t>(count) * 12)};
    }

    PostingList posting_list(const std::string& term) const {
        const auto it = postings.find(term);
        const auto* delta = it == postings.end() ? nullptr : &it->second;
        auto lo = std::size_t{0};
        auto hi = term_count;
        while (lo < hi) {
            const auto mid = lo + (hi - lo) / 2;
            const auto [word, list] = mapped_postings(mid);
            if (word < term) lo = mid + 1;
            else if (word > term) hi = mid;
            else return {delta, list};
        }
        return {delta, {}};
    }

    void index(Id id) {
        auto terms = words(content(id));
        tail(id).length = terms.size();
        std::unordered_map<std::string, std::pair<std::uint32_t, std::uint32_t>> counts;
        for (auto& term : terms) ++counts[porter(std::move(term))].first;
        for (auto& term : words(tail(id).key)) ++counts[porter(std::move(term))].second;
        for (const auto& [term, tf] : counts) postings[term].push_back({id, tf.first, tf.second});
    }

    std::vector<Hit> lexical(std::string_view text, std::size_t k, bool stale, bool expand = false,
                             bool history = false) const {
        const auto tokens = query_words(text);
        if (tokens.empty()) return {};
        std::unordered_map<std::string, unsigned> terms;
        for (const auto& token : tokens)
            for (auto& word : words(token)) ++terms[porter(std::move(word))];
        constexpr auto framing = " recent late mention talk said told say tell ask happen wai activ particip partak thing exampl "sv;
        const auto frame = [&](const std::string& term) { return framing.find(" " + term + " ") != framing.npos; };
        const auto has_content = std::any_of(terms.begin(), terms.end(), [&](const auto& t) { return !frame(t.first); });
        const auto [total, length] = stats[history ? 0 : stale ? 1 : 2];
        const auto size = record_count() + 1;
        const auto eligible = [&](Id id) {
            if (!id || id >= size) corrupt();
            return history || visible(id, stale);
        };
        if (!total) return {};
        const double avg = length ? static_cast<double>(length) / total : 1;
        const double b = std::clamp(0.35 + 0.35 * (avg - 50) / 100, 0.35, 0.70);
        std::vector<float> scores(size);
        auto df = [&](const auto& list) -> double {
            double count = 0;
            list.each([&](const Posting& hit) { count += eligible(hit.id); });
            return count;
        };
        const auto idf_for = [&](double count) {
            return total < 100 ? std::log1p((total + 1) / (count + 0.5)) :
                   std::max(0.01, std::log((total - count + 0.5) / (count + 0.5)));
        };
        const auto accumulate = [&](const auto& list, double idf, auto& dest) {
            list.each([&](const Posting& hit) {
                if (!eligible(hit.id)) return;
                const auto norm = 1.2 * (1 - b + b * document_length(hit.id) / avg);
                dest[hit.id] += idf * (hit.content * 2.2 / (hit.content + norm) +
                                      1.5 * hit.key * 2.2 / (hit.key + 1.2));
            });
        };
        for (const auto& [term, count] : terms) {
            const auto list = posting_list(term);
            if (list.empty()) continue;
            double idf = idf_for(df(list));
            if (has_content && frame(term)) idf *= 0.25;
            if (terms.size() >= 8 && count > 1) {
                const auto tf = std::min(count, 3u);
                idf *= 8.0 * tf / (7 + tf);
            }
            accumulate(list, idf, scores);
        }
        static const auto positive_hits = kernels::select_positive_hits();
        std::vector<Hit> ranked;
        positive_hits(scores, ranked);
        sort_top(ranked, k, lexical_order);
        if (!expand || ranked.empty()) return ranked;

        std::set<std::pair<std::string, std::string>> seen_bigrams;
        struct Bigram { std::string first, second; double weight; };
        std::vector<Bigram> bigrams;
        const auto smooth_idf = [&](const auto& term) {
            const auto count = df(posting_list(term));
            return 1 + std::log((total + 1) / (count + 1));
        };
        std::string prev;
        for (const auto& token : tokens) {
            auto stems = words(token);
            if (stems.empty()) continue;
            auto term = porter(std::move(stems.front()));
            if (!prev.empty() && prev != term && seen_bigrams.emplace(prev, term).second)
                bigrams.push_back({prev, term, smooth_idf(prev) + smooth_idf(term)});
            prev = std::move(term);
            if (bigrams.size() == 24) break;
        }
        const auto head = std::min<std::size_t>(40, ranked.size());
        std::vector<float> phrase(head);
        std::unordered_map<std::string, double> mass;
        const auto peak = ranked.front().score;
        const auto feedback = std::min<std::size_t>(8, head);
        for (std::size_t i = 0; i < head; ++i) {
            if (bigrams.empty() && (i >= feedback || total < 20 || feedback < 2)) break;
            const auto id = ranked[i].id;
            auto sequence = words(content(id));
            for (auto& term : sequence) term = porter(std::move(term));
            if (i < feedback && total >= 20 && feedback >= 2) {
                const auto weight = std::exp((ranked[i].score - peak) / std::max(1.0f, peak * 0.25f)) /
                                    std::max<std::size_t>(1, sequence.size());
                for (const auto& term : query_words(content(id), false)) {
                    for (auto word : words(term)) {
                        const auto stem = porter(std::move(word));
                        if (stem.size() >= 3 && !terms.contains(stem) && !frame(stem) &&
                            !std::all_of(stem.begin(), stem.end(), digit)) mass[stem] += weight;
                    }
                }
            }
            for (const auto& [a, b, weight] : bigrams) {
                std::size_t gap = 12;
                for (std::size_t pos = 0; pos < sequence.size() && gap; ++pos) {
                    if (sequence[pos] != a) continue;
                    for (std::size_t d = 1; d <= gap; ++d) {
                        if ((pos + d < sequence.size() && sequence[pos + d] == b) ||
                            (pos >= d && sequence[pos - d] == b)) {
                            gap = d - 1;
                            break;
                        }
                    }
                }
                if (gap < 12) phrase[i] += weight * std::exp(-0.5 * gap);
            }
        }
        std::vector<std::pair<double, std::string>> expansion;
        for (const auto& [term, weight] : mass) {
            const auto count = df(posting_list(term));
            if (count >= 2 && count <= total * 0.4) expansion.emplace_back(weight * idf_for(count), term);
        }
        std::sort(expansion.rbegin(), expansion.rend());
        std::vector<float> prf(size);
        for (std::size_t i = 0; i < std::min<std::size_t>(10, expansion.size()); ++i)
            accumulate(posting_list(expansion[i].second), expansion[i].first, prf);
        const auto prf_top = *std::max_element(prf.begin(), prf.end());
        const auto phrase_top = *std::max_element(phrase.begin(), phrase.end());
        std::fill(scores.begin(), scores.end(), 0);
        for (const auto& hit : ranked) scores[hit.id] = hit.score / peak;
        if (phrase_top > 0)
            for (std::size_t i = 0; i < head; ++i) scores[ranked[i].id] += 0.14f * phrase[i] / phrase_top;
        if (prf_top > 0)
            for (Id id = 1; id < scores.size(); ++id) scores[id] += 0.20f * prf[id] / prf_top;
        const std::vector<Hit> anchors(ranked.begin(), ranked.begin() + std::min<std::size_t>(10, ranked.size()));
        for (const auto& hit : anchors) {
            const auto next = neighbor(hit.id, 1);
            if (!next) continue;
            const auto text = content(hit.id);
            const auto last = text.find_last_not_of(" \t\r\n\"'");
            if (last == text.npos || text[last] != '?') continue;
            for (auto id = next; id; id = neighbor(id, 1)) {
                if (!visible(id, stale)) continue;
                scores[id] = std::max(scores[id], 0.8f * scores[hit.id]);
                break;
            }
        }
        ranked.clear();
        positive_hits(scores, ranked);
        sort_top(ranked, k, lexical_order);
        return ranked;
    }

    explicit Impl(const std::string& file_path, bool readonly)
        : path(std::filesystem::absolute(file_path)), read_only(readonly) {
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
    }

    int open_writer() const {
        return open((path + ".lock").c_str(), O_RDWR | O_CREAT | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW, 0600);
    }

    struct Access {
        Impl& s;
        std::unique_lock<std::recursive_mutex> local;
        std::optional<File> writer;
        explicit Access(Impl& state, bool write = false) : s(state) {
            // An inherited mutex may have been owned by a vanished thread.
            if (getpid() != s.owner) throw std::runtime_error("cannot use an inherited .teresis handle after fork");
            local = std::unique_lock(s.mutex);
            s.check();
            if (write) {
                if (s.read_only) throw std::runtime_error(".teresis handle is read-only");
                if (s.running_tool) throw std::runtime_error("cannot write from a tool callback");
                if (!s.access_depth) {
                    writer.emplace(s.open_writer());
                    if (!lock_file(writer->fd, LOCK_EX | LOCK_NB)) throw std::runtime_error(".teresis writer busy");
                    s.write_view();
                }
            } else if (!s.access_depth) {
                s.read_view();
            }
            ++s.access_depth;
        }
        ~Access() { --s.access_depth; }
    };

    static void check_generation(const struct stat& info) {
        if (!S_ISREG(info.st_mode) || info.st_nlink > 1)
            throw std::invalid_argument(".teresis requires a regular file without hard links");
    }

    void install(File& fresh, const struct stat& info) {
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
        restore_snapshot(info.st_size);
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
            quarantined = !suffix.empty() && !interrupted_snapshot &&
                (suffix.starts_with(snapshot_magic) || !incomplete_tail(suffix, frame_header)) ? suffix.size() : 0;
        }
        observed = length;
    }

    void scan(std::size_t length) {
        while (length - end >= frame_header) {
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
            replay(body, size);
            end = body + size + commit.size();
        }
    }

    template <typename Write>
    void replace_generation(Write write) {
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
            install(fresh, info);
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
        if (getpid() != owner) throw std::runtime_error("cannot use an inherited .teresis handle after fork");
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
        const Edge edge{source, target, relation};
        (base(source) ? new_outgoing[source] : tail(source).outgoing).push_back(edge);
        tail(target).incoming.push_back(edge);
    }

    void rank_revised(std::vector<Hit>& hits, bool allow_unmatched) const {
        const auto stale_hops = [&](Id id) { return revision(id).hops; };
        const auto penalize = [](float score, std::uint32_t hops) {
            return hops ? score - std::abs(score) * 0.6f *
                                  std::ldexp(1.0f, -static_cast<int>(std::min(hops - 1, 24u))) : score;
        };
        std::unordered_map<Id, std::size_t> positions;
        for (std::size_t i = 0; i < hits.size(); ++i) positions.emplace(hits[i].id, i);
        const auto n = hits.size();
        for (std::size_t i = 0; i < n; ++i) {
            const auto id = hits[i].id;
            const auto hops = stale_hops(id);
            if (!hops) continue;
            const auto raw = hits[i].score;
            hits[i].score = penalize(raw, hops);
            if (hops != 1 || raw <= 0) continue;
            const auto successor = [&](Id node) { return revision(node).by; };
            const auto promote = [&](Id source, Relation relation) {
                if (relation != Relation::derives) return;
                auto by = successor(source);
                if (!by) return;
                while (const auto next = successor(by)) by = next;
                if (by == id) return;
                if (!allow_unmatched && !positions.contains(by)) return;
                const auto [pos, inserted] = positions.emplace(by, hits.size());
                if (inserted) hits.push_back({by, penalize(raw * 0.95f, stale_hops(by))});
                const auto replacement = hits[pos->second].score;
                hits[i].score = std::min(hits[i].score, replacement - 0.1f * std::abs(replacement));
            };
            each_edge(id, true, [&](const Edge& edge) { promote(edge.source, edge.relation); });
        }
    }

    void set_revision(Id id, Revision before, Revision after) {
        const auto length = document_length(id);
        for (std::size_t i = 1; i < stats.size(); ++i) {
            const bool was = !before.by && (i == 1 || !before.hops);
            const bool now = !after.by && (i == 1 || !after.hops);
            if (was && !now) {
                --stats[i].count;
                stats[i].length -= length;
            } else if (!was && now) {
                ++stats[i].count;
                stats[i].length += length;
            }
        }
        if (base(id)) revisions[id] = after;
        else {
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
        record.key = input.take(key_field & ~has_session);
        if (!record.key.empty()) {
            const auto old = head(record.key);
            if (old && !revision(old).by && old != replaces) corrupt();
        }
        if (session_size) {
            const std::string session(input.take(session_size));
            record.session_size = session_size;
            record.previous = head(session, true);
            if (record.previous) {
                if (base(record.previous)) new_neighbors[record.previous] = id;
                else tail(record.previous).next = id;
            }
            sessions[session] = id;
        }
        const auto packed = input.take(count * dim);
        record.vector_offset = packed.data() - map.data;
        for (std::size_t i = 0; i < count; ++i)
            record.norms.push_back(inverse_norm(reinterpret_cast<const std::int8_t*>(packed.data()) + i * dim, dim));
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
        if (!tail(id).key.empty()) keys[tail(id).key] = id;
        if (dim) dimension = dim;
        index(id);
        const auto length = tail(id).length;
        for (std::size_t i = 0; i < (tail(id).stale_hops ? 2u : 3u); ++i) {
            ++stats[i].count;
            stats[i].length += length;
        }
        if (replaces) revise(replaces, id);
    }
};

Engine::Engine(const std::string& path, bool read_only) : impl_(std::make_unique<Impl>(path, read_only)) {}
Engine::~Engine() = default;

void Engine::checkpoint() {
    Impl::Access access(*impl_, true);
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
    Impl::Access access(s, true);
    if (s.quarantined) throw std::runtime_error(".teresis store is read-only after quarantine");
    if (!session.empty() && s.frame_header == legacy_header)
        throw std::invalid_argument("sessions require a new .teresis store");
    const auto dim = validate_vectors(vectors, s.dimension);
    if (!key.empty()) {
        const auto old = s.head(key);
        if (old && !s.revision(old).by) {
            if (replaces && replaces != old) throw std::invalid_argument("conflicting replacement ids");
            replaces = old;
        }
    }
    if (replaces) {
        s.require(replaces);
        if (s.revision(replaces).by) throw std::invalid_argument("node already superseded");
    }
    constexpr std::size_t link_size = sizeof(Id) + sizeof(std::uint32_t);
    const auto session_bytes = session.empty() ? 0 : sizeof(std::uint32_t) + session.size();
    if (content.empty() || content.size() > max_payload || key.size() > max_payload || session.size() > max_payload ||
        evidence.size() > max_payload / link_size ||
        content.size() + key.size() + session_bytes + dim * vectors.size() +
            evidence.size() * link_size + payload_header > max_payload)
        throw std::invalid_argument("empty content or .teresis record too large");
    for (const auto& edge : evidence) {
        s.require(edge.source);
        if (!evidence_type(edge.relation)) throw std::invalid_argument("invalid evidence relation");
    }
    auto edges = evidence;
    if (infer && session.empty() && content.size() <= 4096) {
        const auto candidates = s.lexical(content, 12, true);
        if (!replaces && key.empty()) {
            std::vector<Id> matches;
            for (std::size_t i = 0; i < std::min<std::size_t>(10, candidates.size()); ++i) {
                const auto id = candidates[i].id;
                const auto old = s.content(id);
                if (s.label(id, true).empty() && !s.label(id, false).starts_with("block.") &&
                    old.size() <= 4096 && corrects(std::string(old), content)) matches.push_back(id);
            }
            if (matches.size() == 1) replaces = matches.front();
        }
        if (!std::regex_search(content, revision_marker) && !std::regex_search(content, rejection)) {
            const auto terms = term_set(content);
            const auto own = basis(content).first;
            for (const auto& hit : candidates) {
                if (hit.id == replaces || !s.label(hit.id, true).empty() || s.content(hit.id).size() > 160 ||
                    std::any_of(edges.begin(), edges.end(), [&](const auto& e) {
                        return e.source == hit.id && e.relation == Relation::derives;
                    })) continue;
                if (depends_on(std::string(s.content(hit.id)), content, terms, own))
                    edges.push_back({hit.id, Relation::derives});
            }
        }
    }
    if (content.size() + key.size() + session_bytes + dim * vectors.size() +
            edges.size() * link_size + payload_header > max_payload)
        throw std::invalid_argument("empty content or .teresis record too large");

    std::string body;
    put(body, static_cast<std::uint32_t>(content.size()));
    put(body, static_cast<std::uint32_t>(key.size()) | (session.empty() ? 0u : has_session));
    put(body, static_cast<std::uint32_t>(vectors.size()));
    put(body, static_cast<std::uint32_t>(dim));
    put(body, static_cast<std::uint32_t>(edges.size()));
    put(body, replaces);
    if (!session.empty()) put(body, static_cast<std::uint32_t>(session.size()));
    body += content;
    body += key;
    body += session;
    for (const auto& vector : vectors) {
        const auto packed = quantize(vector);
        body.append(reinterpret_cast<const char*>(packed.data()), packed.size());
    }
    for (const auto& edge : edges) {
        put(body, edge.source);
        put(body, static_cast<std::uint32_t>(edge.relation));
    }

    std::string frame;
    put(frame, static_cast<std::uint32_t>(body.size()));
    put(frame, checksum(body));
    if (s.frame_header == checked_header) put(frame, checksum(frame));
    frame += body;
    if (s.mapped_index && (s.records.size() > 4096 || s.revisions.size() >= 4096 ||
                           s.end - s.checkpoint_end >= 32 * 1024 * 1024)) s.checkpoint();
    if (s.end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame.size() - commit.size())
        throw std::overflow_error(".teresis file offset overflow");
    const auto next = s.end + frame.size() + commit.size();
    s.map.grow(s.file.fd, next);
    const Id id = s.record_count() + 1;
    s.healthy = false;
    write_at(s.file.fd, frame, s.end);
    flush(s.file.fd);
    write_at(s.file.fd, commit, s.end + frame.size());
    flush(s.file.fd);
    s.replay(s.end + s.frame_header, body.size());
    s.observed = s.end = next;
    s.healthy = true;
    return id;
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
        s.each_edge(id, false, [&](const Edge& edge) {
            if (edge.relation == Relation::contradicts && s.visible(edge.target, false))
                step.conflicts.push_back(edge.target);
        });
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
    Impl::Access access(s);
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
    Impl::Access access(*impl_, true);
    check_inputs(inputs, key, repair);
    return add(content, vectors, repair ? std::string(impl_->label(repair, false)) : key,
               repair, dependencies(inputs), session);
}

Id Engine::lookup(const std::string& key) const {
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
    Impl::Access access(*impl_, true);
    if (key.empty()) throw std::invalid_argument("compute requires a key");
    const auto existing = lookup(key);
    if (existing && !impl_->revision(existing).hops) {
        const auto plan = resume({existing}, size());
        const auto& step = plan.steps.back();
        if (step.state != StepState::current) throw std::invalid_argument("cached result blocked");
        std::vector<Id> expected;
        for (const auto& input : step.inputs) expected.push_back(input.first);
        if (inputs.empty() || inputs != expected) throw std::invalid_argument("cached inputs differ");
        return existing;
    }
    check_inputs(inputs, existing ? "" : key, existing);
    return execute(tool, key, inputs, existing);
}

Plan Engine::refresh(const std::vector<Id>& goals, const std::unordered_map<std::string, Tool>& tools,
                     std::size_t budget, std::size_t limit) {
    Impl::Access access(*impl_, true);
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
    auto& s = *impl_;
    Impl::Access access(s);
    s.require(id);
    const auto [by, hops] = s.revision(id);
    return {id, std::string(s.content(id)), std::string(s.label(id, false)), by, hops};
}

std::vector<Hit> Engine::search(const Vectors& query, std::size_t k, bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s);
    const PackedQuery packed(query, s.dimension);
    if (!k || !packed.dim || !s.dimension) return {};

    const auto better = [](const Hit& a, const Hit& b) {
        return a.score != b.score ? a.score > b.score : a.id > b.id;
    };
    if (include_stale) {
        std::vector<Hit> hits;
        for (Id id = 1; id <= s.record_count(); ++id)
            if (s.visible(id, true))
                if (const auto score = s.dense(id, packed)) hits.push_back({id, *score});
        s.rank_revised(hits, false);
        sort_top(hits, k, better);
        return hits;
    }
    std::priority_queue<Hit, std::vector<Hit>, decltype(better)> top(better);
    for (Id id = 1; id <= s.record_count(); ++id) {
        if (!s.visible(id, include_stale)) continue;
        const auto score = s.dense(id, packed);
        if (!score) continue;
        const Hit candidate{id, *score};
        if (top.size() == k && better(candidate, top.top())) top.pop();
        if (top.size() < k) top.push(candidate);
    }
    std::vector<Hit> result(top.size());
    for (auto it = result.rbegin(); it != result.rend(); ++it) {
        *it = top.top();
        top.pop();
    }
    return result;
}

std::vector<Hit> Engine::hybrid(const std::string& text, const Vectors& query, std::size_t k,
                                bool include_stale) const {
    auto& s = *impl_;
    Impl::Access access(s);
    if (!k) return {};
    constexpr std::size_t pool = 50;
    auto lex = s.lexical(text, std::max(k, pool), include_stale, true);
    const auto finish = [&](std::vector<Hit> hits) {
        if (include_stale) {
            s.rank_revised(hits, true);
            std::stable_sort(hits.begin(), hits.end(), [](const Hit& a, const Hit& b) { return a.score > b.score; });
        }
        if (hits.size() > k) hits.resize(k);
        return hits;
    };
    const PackedQuery packed(query, s.dimension);
    if (!packed.dim || !s.dimension) {
        return finish(std::move(lex));
    }
    std::vector<float> similarities(s.record_count() + 1);
    std::vector<Hit> dense;
    double total = 0;
    std::size_t count = 0;
    for (Id id = 1; id <= s.record_count(); ++id) {
        if (!s.visible(id, include_stale)) continue;
        const auto score = s.dense(id, packed);
        if (!score) continue;
        const auto sim = *score / packed.packed.size();
        similarities[id] = sim;
        total += sim;
        ++count;
        if (sim >= 0) dense.push_back({id, sim});
    }
    sort_top(dense, pool, lexical_order);
    if (dense.empty()) {
        return finish(std::move(lex));
    }
    const float mean = count > pool && !lex.empty() ? total / count : 0;
    const float max_dense = dense.front().score > 0 ? dense.front().score : 1;
    const float floor = mean > 0 && mean < max_dense - 1e-6f ? mean : 0;
    const float alpha = lex.empty() ? 1 : 0.4f;
    const float max_lex = lex.empty() ? 1 : lex.front().score;
    std::vector<Hit> fused;
    std::unordered_map<Id, std::size_t> positions;
    auto add_score = [&](Id id, float score) {
        const auto [pos, inserted] = positions.emplace(id, fused.size());
        if (inserted) fused.push_back({id, score});
        else fused[pos->second].score += score;
    };
    for (std::size_t i = 0; i < std::min(pool, lex.size()); ++i)
        add_score(lex[i].id, (1 - alpha) * lex[i].score / max_lex);
    for (const auto& hit : dense)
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
            for (auto id = s.neighbor(anchor.id, direction); id && distance < 2; id = s.neighbor(id, direction)) {
                if (!s.visible(id, include_stale)) continue;
                const auto boost = similarities[id] * anchor.score * (distance++ == 0 ? 0.15f : 0.075f);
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

std::string Engine::context(const std::string& content, const std::string& session, const std::string& key,
                            Id replaces) const {
    auto& s = *impl_;
    Impl::Access access(s);
    if (session.empty()) return content;
    std::vector<Id> previous;
    for (Id id = s.head(session, true); id && previous.size() < 2; id = s.neighbor(id, -1))
        if (id != replaces && s.visible(id, true) && (key.empty() || s.label(id, false) != key))
            previous.push_back(id);
    std::string result;
    for (auto pos = previous.rbegin(); pos != previous.rend(); ++pos) {
        result += s.content(*pos);
        result += '\n';
    }
    return result + content;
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
    const pid_t owner = getpid();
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
        if (getpid() != owner) throw std::runtime_error("cannot use an inherited .teresis handle after fork");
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
