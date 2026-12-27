#include "model.h"
#include "unicode.h"
#include "../kernels.h"

#include <algorithm>
#include <atomic>
#include <bit>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <locale>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <utility>
#if defined(__x86_64__)
#include <immintrin.h>
#elif defined(__aarch64__)
#include <arm_neon.h>
#endif

namespace teresis::agent {
// From the word index.
std::vector<std::string> tokenize(std::string_view text);
std::size_t unspaced_pieces(std::string_view text);
}

namespace teresis::agent {
namespace {
[[noreturn]] void bad(const std::string& why) { throw std::invalid_argument("unsupported model: " + why); }

// ---- Files

// Paths can hold any bytes. A message must stay readable as UTF-8.
std::string printable(std::string path) {
    for (char& c : path) if (static_cast<unsigned char>(c) >= 0x80) c = '?';
    return path;
}
// A model folder may hold anything. Only regular files of a sane size are read,
// and opening a pipe does not wait for a writer. Everything is copied while
// loading, never mapped, so a file rewritten later cannot end the process.
constexpr std::uint64_t text_cap = 8u << 20, weight_cap = std::uint64_t{4} << 30;
struct Descriptor {
    int fd = -1;
    std::size_t size = 0;
    // An absent optional file leaves fd at -1.
    Descriptor(const std::string& path, std::uint64_t cap, bool required = true) {
        fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NONBLOCK);
        if (fd < 0) {
            // A link to nothing is a broken file, not an absent one.
            struct stat link;
            if (!required && errno == ENOENT && ::lstat(path.c_str(), &link) != 0) return;
            bad("cannot open " + printable(path));
        }
        struct stat info;
        const bool fits = ::fstat(fd, &info) == 0 && S_ISREG(info.st_mode) &&
                          static_cast<std::uint64_t>(info.st_size) <= cap;
        if (!fits) { ::close(fd); bad("not a regular file, or too large: " + printable(path)); }
        size = static_cast<std::size_t>(info.st_size);
    }
    void read(char* out, std::size_t n, std::size_t at) const {
        for (std::size_t done = 0; done < n;) {
            const auto got = ::pread(fd, out + done, n - done, static_cast<off_t>(at + done));
            if (got <= 0) bad("cannot read a file that may have changed while loading");
            done += static_cast<std::size_t>(got);
        }
    }
    ~Descriptor() { if (fd >= 0) ::close(fd); }
    Descriptor(const Descriptor&) = delete;
    Descriptor& operator=(const Descriptor&) = delete;
};
std::optional<std::string> slurp(const std::string& path, bool required = true) {
    const Descriptor file(path, text_cap, required);
    if (file.fd < 0) return std::nullopt;
    std::string out(file.size, '\0');
    file.read(out.data(), out.size(), 0);
    return out;
}

void append(std::string& out, char32_t c) {
    if (c < 0x80) out += static_cast<char>(c);
    else if (c < 0x800) { out += static_cast<char>(0xC0 | c >> 6); out += static_cast<char>(0x80 | (c & 63)); }
    else if (c < 0x10000) {
        out += static_cast<char>(0xE0 | c >> 12);
        out += static_cast<char>(0x80 | (c >> 6 & 63));
        out += static_cast<char>(0x80 | (c & 63));
    } else {
        out += static_cast<char>(0xF0 | c >> 18);
        out += static_cast<char>(0x80 | (c >> 12 & 63));
        out += static_cast<char>(0x80 | (c >> 6 & 63));
        out += static_cast<char>(0x80 | (c & 63));
    }
}

// Strict JSON. Values are kept as source text. Duplicate keys, trailing text and
// deep nesting are refused.
class Json {
    static constexpr int deepest = 64;
    std::string_view s_;
    std::size_t at_ = 0;
    void space() { while (at_ < s_.size() && (s_[at_] == ' ' || s_[at_] == '\t' || s_[at_] == '\r' || s_[at_] == '\n')) ++at_; }
    char peek() { space(); if (at_ >= s_.size()) bad("truncated JSON"); return s_[at_]; }
    char next() { if (at_ >= s_.size()) bad("truncated JSON"); return s_[at_++]; }
    char32_t unit() {
        char32_t out = 0;
        for (int i = 0; i < 4; ++i) {
            const char c = next();
            if (!std::isxdigit(static_cast<unsigned char>(c))) bad("invalid JSON escape");
            out = out * 16 + static_cast<char32_t>(c <= '9' ? c - '0' : (c | 32) - 'a' + 10);
        }
        return out;
    }
    // Returns the text with escapes resolved, so one key has one spelling.
    std::string string() {
        if (peek() != '"') bad("invalid JSON");
        ++at_;
        std::string out;
        for (char c; (c = next()) != '"';) {
            if (static_cast<unsigned char>(c) < 0x20) bad("invalid JSON");
            if (c != '\\') { out += c; continue; }
            const char escape = next();
            if (escape == 'u') {
                char32_t code = unit();
                if (code >= 0xD800 && code < 0xDC00 && s_.substr(at_, 2) == "\\u") {
                    const auto back = at_;
                    at_ += 2;
                    const char32_t low = unit();
                    if (low >= 0xDC00 && low < 0xE000) code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00);
                    else at_ = back;
                }
                append(out, code);
            } else {
                const auto which = std::string_view("\"\\/bfnrt").find(escape);
                if (which == std::string_view::npos) bad("invalid JSON escape");
                out += "\"\\/\b\f\n\r\t"[which];
            }
        }
        return out;
    }
    bool take(std::string_view word) {
        if (s_.substr(at_, word.size()) != word) return false;
        at_ += word.size();
        return true;
    }
    void digits() {
        const auto from = at_;
        while (at_ < s_.size() && s_[at_] >= '0' && s_[at_] <= '9') ++at_;
        if (at_ == from) bad("invalid JSON");
    }
    std::string_view value(int depth) {
        const char c = peek();
        const auto from = at_;
        if (c == '"') string();
        else if (c == '{') members(depth + 1);
        else if (c == '[') elements(depth + 1);
        else if (!take("true") && !take("false") && !take("null")) {
            take("-");
            if (!take("0")) digits();
            if (take(".")) digits();
            if (take("e") || take("E")) { if (!take("+")) take("-"); digits(); }
        }
        return s_.substr(from, at_ - from);
    }
    // Reads "open item, item close", calling item for each.
    template<class F> void list(char open, char close, int depth, F item) {
        if (depth > deepest) bad("JSON nested too deeply");
        if (peek() != open) bad("invalid JSON");
        ++at_;
        if (peek() == close) { ++at_; return; }
        for (;;) {
            item();
            const char c = peek();
            ++at_;
            if (c == close) return;
            if (c != ',') bad("invalid JSON");
        }
    }
    std::map<std::string, std::string_view> members(int depth) {
        std::map<std::string, std::string_view> out;
        list('{', '}', depth, [&] {
            auto key = string();
            if (peek() != ':') bad("invalid JSON");
            ++at_;
            if (!out.emplace(std::move(key), value(depth)).second) bad("duplicate JSON key");
        });
        return out;
    }
    std::vector<std::string_view> elements(int depth) {
        std::vector<std::string_view> out;
        list('[', ']', depth, [&] { out.push_back(value(depth)); });
        return out;
    }
    void end() { space(); if (at_ != s_.size()) bad("text after JSON"); }
public:
    explicit Json(std::string_view s) : s_(s) {}
    std::map<std::string, std::string_view> object() {
        auto out = members(0);
        end();
        return out;
    }
    static std::uint64_t number(std::string_view v) {
        std::uint64_t out = 0;
        if (v.empty() || v.size() > 15) bad("invalid number");
        for (char c : v) { if (c < '0' || c > '9') bad("invalid number"); out = out * 10 + (c - '0'); }
        return out;
    }
    // An array of whole numbers, none negative.
    static std::vector<std::uint64_t> numbers(std::string_view v) {
        Json json(v);
        const auto items = json.elements(0);
        json.end();
        std::vector<std::uint64_t> out;
        out.reserve(items.size());
        for (auto item : items) out.push_back(number(item));
        return out;
    }
};

// ---- Arithmetic. Fixed-width vectors that GCC and Clang lower to AVX or NEON.

constexpr std::size_t lane = 8, panel = 16;
typedef float Vec __attribute__((vector_size(32)));
typedef std::int32_t Int __attribute__((vector_size(32)));

#if defined(__x86_64__)
#define TERESIS_WIDE __attribute__((target("avx2,fma")))
bool wide() { static const bool ok = __builtin_cpu_supports("avx2") && __builtin_cpu_supports("fma"); return ok; }
#define TERESIS_CLONE(NAME, ARGS, CALL)                              \
    TERESIS_WIDE void NAME##_wide ARGS { NAME##_body CALL; }         \
    void NAME##_plain ARGS { NAME##_body CALL; }                     \
    void NAME ARGS { wide() ? NAME##_wide CALL : NAME##_plain CALL; }
#else
#define TERESIS_CLONE(NAME, ARGS, CALL) void NAME ARGS { NAME##_body CALL; }
#endif
#define TERESIS_INLINE __attribute__((always_inline)) inline

// Macros, not functions: passing a wide vector across a target boundary warns.
#define LOAD(V, P) std::memcpy(&(V), (P), sizeof(Vec))
#define STORE(P, V) std::memcpy((P), &(V), sizeof(Vec))

#if !defined(__aarch64__)
template<std::size_t rows>
TERESIS_INLINE void block(const float* x, std::size_t stride, const float* w, std::size_t n, float* y, std::size_t out,
                          std::size_t width) {
    Vec low[rows], high[rows];
    for (std::size_t r = 0; r < rows; ++r) { low[r] = Vec{}; high[r] = Vec{}; }
    for (std::size_t k = 0; k < n; ++k, w += panel) {
        Vec a, b;
        LOAD(a, w);
        LOAD(b, w + lane);
        for (std::size_t r = 0; r < rows; ++r) {
            const float v = x[r * stride + k];
            low[r] += a * v;
            high[r] += b * v;
        }
    }
    for (std::size_t r = 0; r < rows; ++r) {
        float line[panel];
        STORE(line, low[r]);
        STORE(line + lane, high[r]);
        std::memcpy(y + r * out, line, width * sizeof(float));
    }
}
// y = x * w, where w holds panels of 16 output columns.
TERESIS_INLINE void multiply_body(const float* x, std::size_t t, std::size_t n, std::size_t stride,
                                  const float* w, std::size_t m, float* y, std::size_t out) {
    for (std::size_t c = 0; c < m; c += panel, w += n * panel) {
        const auto width = std::min(panel, m - c);
        std::size_t r = 0;
        for (; r + 4 <= t; r += 4) block<4>(x + r * stride, stride, w, n, y + r * out + c, out, width);
        for (; r < t; ++r) block<1>(x + r * stride, stride, w, n, y + r * out + c, out, width);
    }
}
#endif
#if defined(__x86_64__)
// The same sums, more at once. Each output adds its n products in order with
// one rounding, whatever the block or vector width, so both give the same bits.
// The intrinsics matter: left alone, GCC may split a fused step in two.
template<std::size_t... R>
TERESIS_WIDE TERESIS_INLINE void tile(std::index_sequence<R...>, const float* x, std::size_t stride, const float* w,
                                      std::size_t n, float* y, std::size_t out, std::size_t width) {
    __m256 low[] = {(static_cast<void>(R), _mm256_setzero_ps())...}, high[] = {(static_cast<void>(R), _mm256_setzero_ps())...};
    for (std::size_t k = 0; k < n; ++k, w += panel) {
        const __m256 a = _mm256_loadu_ps(w), b = _mm256_loadu_ps(w + lane);
        __m256 v;
        ((v = _mm256_broadcast_ss(x + R * stride + k), low[R] = _mm256_fmadd_ps(a, v, low[R]),
          high[R] = _mm256_fmadd_ps(b, v, high[R])), ...);
    }
    float line[panel];
    ((_mm256_storeu_ps(line, low[R]), _mm256_storeu_ps(line + lane, high[R]),
      std::memcpy(y + R * out, line, width * sizeof(float))), ...);
}
#define TERESIS_VAST __attribute__((target("avx512f,avx2,fma")))
template<std::size_t... R>
TERESIS_VAST TERESIS_INLINE void slab(std::index_sequence<R...>, const float* x, std::size_t stride, const float* w,
                                      std::size_t n, float* y, std::size_t out, std::size_t width) {
    __m512 sum[] = {(static_cast<void>(R), _mm512_setzero_ps())...};
    for (std::size_t k = 0; k < n; ++k, w += panel) {
        const __m512 a = _mm512_loadu_ps(w);
        ((sum[R] = _mm512_fmadd_ps(a, _mm512_set1_ps(x[R * stride + k]), sum[R])), ...);
    }
    const auto kept = static_cast<__mmask16>((1u << width) - 1);
    (_mm512_mask_storeu_ps(y + R * out, kept, sum[R]), ...);
}
#elif defined(__aarch64__)
// Clang's store is a macro, which a fold expression cannot expand.
TERESIS_INLINE void keep(float* to, float32x4_t v) { vst1q_f32(to, v); }
template<std::size_t... R>
TERESIS_INLINE void tile(std::index_sequence<R...>, const float* x, std::size_t stride, const float* w,
                         std::size_t n, float* y, std::size_t out, std::size_t width) {
    float32x4_t s0[] = {(static_cast<void>(R), vdupq_n_f32(0))...}, s1[] = {(static_cast<void>(R), vdupq_n_f32(0))...},
                s2[] = {(static_cast<void>(R), vdupq_n_f32(0))...}, s3[] = {(static_cast<void>(R), vdupq_n_f32(0))...};
    for (std::size_t k = 0; k < n; ++k, w += panel) {
        const auto a = vld1q_f32(w), b = vld1q_f32(w + 4), c = vld1q_f32(w + 8), d = vld1q_f32(w + 12);
        float32x4_t v;
        ((v = vdupq_n_f32(x[R * stride + k]), s0[R] = vfmaq_f32(s0[R], a, v), s1[R] = vfmaq_f32(s1[R], b, v),
          s2[R] = vfmaq_f32(s2[R], c, v), s3[R] = vfmaq_f32(s3[R], d, v)), ...);
    }
    float line[panel];
    ((keep(line, s0[R]), keep(line + 4, s1[R]), keep(line + 8, s2[R]), keep(line + 12, s3[R]),
      std::memcpy(y + R * out, line, width * sizeof(float))), ...);
}
#endif
#define TERESIS_TILES(NAME, TARGET, STEP, TALL)                                                                      \
    TARGET void NAME(const float* x, std::size_t t, std::size_t n, std::size_t stride, const float* w,              \
                     std::size_t m, float* y, std::size_t out) {                                                    \
        for (std::size_t c = 0; c < m; c += panel, w += n * panel) {                                                \
            const auto width = std::min(panel, m - c);                                                              \
            std::size_t r = 0;                                                                                      \
            for (; r + TALL <= t; r += TALL)                                                                        \
                STEP(std::make_index_sequence<TALL>{}, x + r * stride, stride, w, n, y + r * out + c, out, width);  \
            for (; r + 4 <= t; r += 4)                                                                              \
                STEP(std::make_index_sequence<4>{}, x + r * stride, stride, w, n, y + r * out + c, out, width);     \
            for (; r < t; ++r)                                                                                      \
                STEP(std::make_index_sequence<1>{}, x + r * stride, stride, w, n, y + r * out + c, out, width);     \
        }                                                                                                           \
    }
#if defined(__x86_64__)
TERESIS_TILES(multiply_wide, TERESIS_WIDE, tile, 6)
TERESIS_TILES(multiply_vast, TERESIS_VAST, slab, 12)
bool vast() { static const bool ok = wide() && __builtin_cpu_supports("avx512f"); return ok; }
#elif defined(__aarch64__)
TERESIS_TILES(multiply_tiled, , tile, 6)
#endif
void multiply(const float* x, std::size_t t, std::size_t n, std::size_t stride, const float* w, std::size_t m,
              float* y, std::size_t out) {
#if defined(__x86_64__)
    if (vast()) return multiply_vast(x, t, n, stride, w, m, y, out);
    if (wide()) return multiply_wide(x, t, n, stride, w, m, y, out);
#endif
#if defined(__aarch64__)
    multiply_tiled(x, t, n, stride, w, m, y, out);
#else
    multiply_body(x, t, n, stride, w, m, y, out);
#endif
}

// exp for x <= 0 and x >= 0 alike, clamped to the float range.
#define EXP(OUT, IN) do {                                                           \
    Vec e_ = (IN);                                                                  \
    const Vec lo_ = Vec{} - 87.0f, hi_ = Vec{} + 88.0f;                             \
    e_ = e_ < lo_ ? lo_ : e_;                                                       \
    e_ = e_ > hi_ ? hi_ : e_;                                                       \
    Vec f_ = e_ * 1.44269504088896341f + 12582912.0f;                               \
    Int bits_;                                                                      \
    std::memcpy(&bits_, &f_, sizeof bits_);                                         \
    f_ -= 12582912.0f;                                                              \
    e_ = e_ - f_ * 0.693359375f + f_ * 2.12194440e-4f;                              \
    Vec p_ = e_ * 1.9875691500e-4f + 1.3981999507e-3f;                              \
    p_ = p_ * e_ + 8.3334519073e-3f;                                                \
    p_ = p_ * e_ + 4.1665795894e-2f;                                                \
    p_ = p_ * e_ + 1.6666665459e-1f;                                                \
    p_ = p_ * e_ + 5.0000001201e-1f;                                                \
    p_ = p_ * e_ * e_ + e_ + 1.0f;                                                  \
    bits_ = (bits_ + 127) << 23;                                                    \
    Vec s_;                                                                         \
    std::memcpy(&s_, &bits_, sizeof s_);                                            \
    (OUT) = p_ * s_;                                                                \
} while (0)

// The exact error-function GELU, through Abramowitz and Stegun 7.1.26.
TERESIS_INLINE void gelu_body(float* x, std::size_t n) {
    for (std::size_t i = 0; i < n; i += lane) {
        const auto width = std::min(lane, n - i);
        float part[lane] = {};
        std::memcpy(part, x + i, width * sizeof(float));
        Vec v;
        LOAD(v, part);
        const Vec u = v < 0.0f ? v * -0.70710678118654752f : v * 0.70710678118654752f;
        const Vec t = 1.0f / (1.0f + 0.3275911f * u);
        Vec p = t * 1.061405429f - 1.453152027f;
        p = p * t + 1.421413741f;
        p = p * t - 0.284496736f;
        p = (p * t + 0.254829592f) * t;
        Vec e;
        EXP(e, Vec{} - u * u);
        const Vec half = 0.5f * p * e; // Upper tail probability of |v|.
        v = v < 0.0f ? v * half : v * (1.0f - half);
        STORE(part, v);
        std::memcpy(x + i, part, width * sizeof(float));
    }
}
TERESIS_CLONE(gelu, (float* x, std::size_t n), (x, n))

TERESIS_INLINE void softmax_body(float* x, std::size_t n) {
    float peak = x[0];
    for (std::size_t i = 1; i < n; ++i) peak = std::max(peak, x[i]);
    float total = 0;
    for (std::size_t i = 0; i < n; i += lane) {
        const auto width = std::min(lane, n - i);
        float part[lane];
        for (std::size_t j = 0; j < lane; ++j) part[j] = j < width ? x[i + j] - peak : -1000.0f;
        Vec v;
        LOAD(v, part);
        EXP(v, v);
        STORE(part, v);
        for (std::size_t j = 0; j < width; ++j) total += x[i + j] = part[j];
    }
    const float scale = 1 / total;
    for (std::size_t i = 0; i < n; ++i) x[i] *= scale;
}
TERESIS_CLONE(softmax, (float* x, std::size_t n), (x, n))

TERESIS_INLINE void normalize_body(float* x, std::size_t rows, std::size_t n, const float* weight, const float* bias,
                                   float epsilon) {
    for (std::size_t r = 0; r < rows; ++r, x += n) {
        Vec sum{}, square{};
        for (std::size_t i = 0; i < n; i += lane) { Vec v; LOAD(v, x + i); sum += v; }
        float mean = 0, variance = 0;
        for (std::size_t j = 0; j < lane; ++j) mean += sum[j];
        mean /= static_cast<float>(n);
        for (std::size_t i = 0; i < n; i += lane) { Vec v; LOAD(v, x + i); v -= mean; square += v * v; }
        for (std::size_t j = 0; j < lane; ++j) variance += square[j];
        const float scale = 1 / std::sqrt(variance / static_cast<float>(n) + epsilon);
        for (std::size_t i = 0; i < n; ++i) x[i] = (x[i] - mean) * scale * weight[i] + bias[i];
    }
}
TERESIS_CLONE(normalize, (float* x, std::size_t rows, std::size_t n, const float* weight, const float* bias,
                          float epsilon), (x, rows, n, weight, bias, epsilon))

// ---- Words

template<std::size_t N> bool within(const unicode::Range (&table)[N], char32_t c) {
    const auto* at = std::upper_bound(table, table + N, c, [](char32_t v, const auto& r) { return v < r.first; });
    return at != table && c <= at[-1].last;
}
bool ideograph(char32_t c) {
    return (c >= 0x4E00 && c <= 0x9FFF) || (c >= 0x3400 && c <= 0x4DBF) || (c >= 0x20000 && c <= 0x2A6DF) ||
           (c >= 0x2A700 && c <= 0x2B81F) || (c >= 0x2B920 && c <= 0x2CEAF) || (c >= 0xF900 && c <= 0xFAFF) ||
           (c >= 0x2F800 && c <= 0x2FA1F);
}
template<class F> void fold(char32_t c, F emit) {
    if (c < 0x80) { emit(c >= 'A' && c <= 'Z' ? c + 32 : c); return; }
    if (c >= 0xAC00 && c < 0xD7A4) {
        const auto s = c - 0xAC00;
        emit(0x1100 + s / 588);
        emit(0x1161 + s % 588 / 28);
        if (s % 28) emit(0x11A7 + s % 28);
        return;
    }
    {
        const auto* at = std::upper_bound(std::begin(unicode::shifts), std::end(unicode::shifts), c,
                                          [](char32_t v, const auto& r) { return v < r.first; });
        // Interleaved runs may overlap. A few steps back always reach the match.
        for (int back = 0; back < 4 && at != std::begin(unicode::shifts); ++back) {
            --at;
            if (c <= at->last && (c - at->first) % at->step == 0) {
                emit(static_cast<char32_t>(static_cast<std::int64_t>(c) + at->delta));
                return;
            }
        }
    }
    const auto* at = std::lower_bound(std::begin(unicode::expands), std::end(unicode::expands), c,
                                      [](const auto& r, char32_t v) { return r.from < v; });
    if (at != std::end(unicode::expands) && at->from == c) {
        for (char32_t to : at->to) if (to) emit(to);
        return;
    }
    emit(c);
}
char32_t decode(std::string_view s, std::size_t& i) {
    const auto lead = static_cast<unsigned char>(s[i++]);
    if (lead < 0x80) return lead;
    const int more = lead >= 0xF0 ? 3 : lead >= 0xE0 ? 2 : lead >= 0xC0 ? 1 : 0;
    char32_t c = more == 3 ? lead & 7 : more == 2 ? lead & 15 : lead & 31;
    if (!more) return 0xFFFD;
    for (int n = 0; n < more; ++n) {
        if (i >= s.size() || (static_cast<unsigned char>(s[i]) & 0xC0) != 0x80) return 0xFFFD;
        c = c << 6 | (static_cast<unsigned char>(s[i++]) & 63);
    }
    return c;
}

class Vocabulary {
    // Ordered, not hashed: a crafted file cannot make lines collide and stall loading.
    std::map<std::string, int, std::less<>> ids_;
    int unknown_ = 0;

    void word(const std::string& w, std::size_t characters, std::vector<int>& out) const {
        if (characters > 100) { out.push_back(unknown_); return; }
        const auto start = out.size();
        std::string piece;
        for (std::size_t from = 0; from < w.size();) {
            int found = -1;
            auto part = std::string_view(w).substr(from);
            if (from) part = piece.assign("##").append(part);
            const std::size_t prefix = from ? 2 : 0;
            for (;;) {
                auto it = ids_.upper_bound(part);
                if (it == ids_.begin()) break;
                --it;
                const std::string_view key = it->first;
                if (key == part) { found = it->second; break; }
                // Every matching prefix sorts at or before this predecessor.
                // It must also be a prefix of the predecessor, so skip the
                // entire differing suffix, stopping at a character boundary.
                std::size_t length = 0;
                while (length < key.size() && length < part.size() && key[length] == part[length]) ++length;
                while (length && length < part.size() && (static_cast<unsigned char>(part[length]) & 0xC0) == 0x80)
                    --length;
                part = part.substr(0, length);
                if (length <= prefix) break;
                if (length == key.size()) { found = it->second; break; }
            }
            if (found < 0) { out.resize(start); out.push_back(unknown_); return; }
            out.push_back(found);
            from += part.size() - prefix;
        }
    }
public:
    int open = 0, close = 0;
    std::size_t unspaced = 0;  // Entries in Chinese or Japanese.
    // A token's id is its line number, so the file holds each of `count` ids once.
    // Appends the words to `sample`: moving one to another row changes every vector.
    void load(const std::string& path, std::uint64_t count, std::string& sample) {
        std::istringstream in(*slurp(path));
        std::string line;
        int id = 0;
        while (std::getline(in, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            sample.append(line).push_back('\n');
            unspaced += unspaced_pieces(line) > 0;
            if (!ids_.emplace(line, id++).second) bad("duplicate word in the vocabulary");
        }
        if (ids_.size() != count) bad("vocabulary size");
        auto need = [&](const char* w) {
            auto it = ids_.find(w);
            if (it == ids_.end()) bad("vocabulary lacks " + std::string(w));
            return it->second;
        };
        unknown_ = need("[UNK]");
        open = need("[CLS]");
        close = need("[SEP]");
    }
    // Stop once `limit` pieces are known. Later text cannot change them.
    std::vector<int> split(std::string_view text, std::size_t limit) const {
        std::vector<int> out;
        std::string w;
        std::size_t characters = 0;
        auto finish = [&] {
            if (characters) word(w, characters, out);
            w.clear();
            characters = 0;
        };
        for (std::size_t i = 0; i < text.size() && out.size() < limit;) {
            const auto raw = decode(text, i);
            if (raw == ' ' || raw == '\t' || raw == '\n' || raw == '\r' ||
                (raw >= 0x80 && within(unicode::spaces, raw))) { finish(); continue; }
            if (raw < 0x20 || raw == 0x7F || raw == 0xFFFD || (raw >= 0x80 && within(unicode::removed, raw))) continue;
            const bool alone = ideograph(raw);
            if (alone) finish();
            fold(raw, [&](char32_t c) {
                const bool mark = c < 0x80 ? (c >= 33 && c <= 47) || (c >= 58 && c <= 64) ||
                                             (c >= 91 && c <= 96) || (c >= 123 && c <= 126)
                                           : within(unicode::punctuation, c);
                if (mark) finish();
                append(w, c);
                ++characters;
                if (mark) finish();
            });
            if (alone) finish();
        }
        finish();
        if (out.size() > limit) out.resize(limit);
        return out;
    }
};

struct Dense {
    std::vector<float> weight; // Panels of 16 outputs.
    const float* bias = nullptr;
    std::size_t in = 0, out = 0;
    void apply(const float* x, std::size_t t, float* y) const {
        multiply(x, t, in, in, weight.data(), out, y, out);
        for (std::size_t r = 0; r < t; ++r) for (std::size_t c = 0; c < out; ++c) y[r * out + c] += bias[c];
    }
};
struct Norm { const float* weight; const float* bias; };
struct Layer {
    Dense query, key, value, output, up, down;
    Norm attended, fed;
};

template<class F> void share(std::size_t jobs, std::size_t threads, F run) {
    if (!threads) threads = std::min(4u, std::max(1u, std::thread::hardware_concurrency()));
    threads = std::min({threads, jobs, std::size_t{64}});
    std::atomic<std::size_t> next = 0;
    std::exception_ptr error;
    std::atomic<bool> stopped = false;
    auto work = [&] {
        try {
            for (std::size_t i; !stopped && (i = next++) < jobs;) run(i);
        } catch (...) {
            if (!stopped.exchange(true)) error = std::current_exception();
        }
    };
    std::vector<std::thread> crew;
    for (std::size_t i = 1; i < threads; ++i) {
        // A machine out of threads still finishes on this one.
        try { crew.emplace_back(work); } catch (const std::system_error&) { break; }
    }
    work();
    for (auto& t : crew) t.join();
    if (error) std::rethrow_exception(error);
}
} // namespace

struct Model::Impl {
    // Judging reads less than embedding: 128 tokens kept the same recall for half the time.
    static constexpr std::size_t embedded = 256, judged = 128;
    // Used only while loading.
    std::optional<Descriptor> file;
    std::map<std::string, std::string_view> header;
    std::size_t start = 0, body = 0; // Where the tensor data begins in the file, and its length.
    std::string prefix, name;
    Vocabulary words;
    std::vector<std::vector<float>> kept; // Tensors used as they are stored.
    std::size_t hidden = 0, heads = 0, inner = 0, positions = 0;
    float epsilon = 1e-12f;
    bool mean = false;
    const float *word_rows = nullptr, *position_rows = nullptr, *type_rows = nullptr;
    Norm entry{};
    std::vector<Layer> layers;
    Dense pooler, head;

    std::vector<float> load(const std::string& key, std::size_t rows, std::size_t columns) const {
        const auto it = header.find(key);
        if (it == header.end()) bad("missing " + key);
        auto field = Json(it->second).object();
        if (field["dtype"] != "\"F32\"") bad("weights must be float32");
        const auto shape = Json::numbers(field["shape"]);
        const auto span = Json::numbers(field["data_offsets"]);
        std::uint64_t count = 1;
        for (auto n : shape) { if (!n || n > 1u << 28 || (count *= n) > 1u << 30) bad("tensor shape"); }
        if (span.size() != 2 || span[1] > body || span[0] > span[1] || span[1] - span[0] != count * sizeof(float))
            bad("tensor bounds");
        if (shape.size() != (columns ? 2u : 1u) || shape[0] != rows || (columns && shape[1] != columns)) bad("shape of " + key);
        std::vector<float> values(count);
        file->read(reinterpret_cast<char*>(values.data()), count * sizeof(float), start + span[0]);
        if (!std::all_of(values.begin(), values.end(), [](float v) { return std::isfinite(v); }))
            bad("weights that are not finite in " + key);
        return values;
    }
    // No two tensors, used or not, may claim the same bytes.
    void separate() const {
        std::vector<std::pair<std::uint64_t, std::uint64_t>> spans;
        for (const auto& [key, described] : header) {
            if (key == "__metadata__") continue;
            auto field = Json(described).object();
            const auto it = field.find("data_offsets");
            if (it == field.end()) continue;
            const auto span = Json::numbers(it->second);
            if (span.size() != 2 || span[0] > span[1] || span[1] > body) bad("tensor bounds");
            if (span[0] < span[1]) spans.emplace_back(span[0], span[1]);
        }
        std::sort(spans.begin(), spans.end());
        for (std::size_t i = 1; i < spans.size(); ++i)
            if (spans[i].first < spans[i - 1].second) bad("tensors overlap");
    }
    const float* tensor(const std::string& key, std::size_t rows, std::size_t columns = 0) {
        kept.push_back(load(key, rows, columns));
        return kept.back().data();
    }
    Dense dense(const std::string& key, std::size_t in, std::size_t out) {
        const auto w = load(key + ".weight", out, in);
        Dense d;
        d.in = in;
        d.out = out;
        d.bias = tensor(key + ".bias", out);
        d.weight.resize((out + panel - 1) / panel * panel * in);
        for (std::size_t o = 0; o < out; ++o)
            for (std::size_t i = 0; i < in; ++i) d.weight[o / panel * panel * in + i * panel + o % panel] = w[o * in + i];
        return d;
    }
    Norm norm(const std::string& key) { return {tensor(key + ".weight", hidden), tensor(key + ".bias", hidden)}; }

    explicit Impl(const std::string& folder) {
        static_assert(std::endian::native == std::endian::little);
        file.emplace(folder + "/model.safetensors", weight_cap);
        std::uint64_t length = 0;
        if (file->size < 8) bad("truncated weights");
        file->read(reinterpret_cast<char*>(&length), 8, 0);
        if (length > file->size - 8 || length > 16u << 20) bad("truncated weights");
        start = 8 + static_cast<std::size_t>(length);
        body = file->size - start;
        std::string front(start, '\0');
        file->read(front.data(), start, 0);
        header = Json(std::string_view(front).substr(8)).object();
        separate();

        const auto text = *slurp(folder + "/config.json");
        auto config = Json(text).object();
        if (config["model_type"] != "\"bert\"") bad("only BERT encoders");
        if (config["hidden_act"] != "\"gelu\"") bad("activation");
        if (auto it = config.find("position_embedding_type"); it != config.end() && it->second != "\"absolute\"")
            bad("position embeddings");
        hidden = Json::number(config["hidden_size"]);
        heads = Json::number(config["num_attention_heads"]);
        inner = Json::number(config["intermediate_size"]);
        positions = Json::number(config["max_position_embeddings"]);
        const auto depth = Json::number(config["num_hidden_layers"]);
        const auto vocabulary = Json::number(config["vocab_size"]);
        if (!heads || !hidden || hidden > 4096 || hidden % heads || hidden % lane || !depth || depth > 48 ||
            !inner || inner > 16384 || positions < 8) bad("dimensions");
        if (auto it = config.find("layer_norm_eps"); it != config.end()) {
            // The value is valid JSON, so only a number can be read whole.
            std::istringstream in{std::string(it->second)};
            in.imbue(std::locale::classic());
            if (!(in >> epsilon) || in.peek() != std::char_traits<char>::eof() || !std::isfinite(epsilon) || epsilon <= 0)
                bad("layer_norm_eps");
        }
        if (const auto settings = slurp(folder + "/tokenizer_config.json", false))
            if (Json(*settings).object()["do_lower_case"] == "false") bad("cased vocabulary");
        std::string sample;
        words.load(folder + "/vocab.txt", vocabulary, sample);

        prefix = header.contains("bert.embeddings.word_embeddings.weight") ? "bert." : "";
        const auto e = prefix + "embeddings.";
        word_rows = tensor(e + "word_embeddings.weight", vocabulary, hidden);
        position_rows = tensor(e + "position_embeddings.weight", positions, hidden);
        type_rows = tensor(e + "token_type_embeddings.weight", 2, hidden);
        entry = norm(e + "LayerNorm");
        for (std::size_t i = 0; i < depth; ++i) {
            const auto at = prefix + "encoder.layer." + std::to_string(i) + ".";
            layers.push_back({dense(at + "attention.self.query", hidden, hidden),
                              dense(at + "attention.self.key", hidden, hidden),
                              dense(at + "attention.self.value", hidden, hidden),
                              dense(at + "attention.output.dense", hidden, hidden),
                              dense(at + "intermediate.dense", hidden, inner),
                              dense(at + "output.dense", inner, hidden),
                              norm(at + "attention.output.LayerNorm"), norm(at + "output.LayerNorm")});
        }
        if (header.contains("classifier.weight")) {
            pooler = dense(prefix + "pooler.dense", hidden, hidden);
            head = dense("classifier", hidden, 1);
        }
        // A folder linked to nothing is broken too, not absent.
        struct stat linked, target;
        const auto pooling_folder = folder + "/1_Pooling";
        if (::lstat(pooling_folder.c_str(), &linked) == 0 && ::stat(pooling_folder.c_str(), &target) != 0)
            bad("cannot open " + printable(pooling_folder));
        const auto pooled = slurp(pooling_folder + "/config.json", false);
        if (pooled) mean = Json(*pooled).object()["pooling_mode_mean_tokens"] == "true";
        const auto pooling = pooled.value_or("");

        // The header fixes every tensor. Samples across the data tell two trainings apart.
        sample += text + pooling + front;
        for (std::size_t i = 0; i < 64; ++i) {
            const auto at = body / 64 * i;
            std::string part(std::min<std::size_t>(4096, body - at), '\0');
            file->read(part.data(), part.size(), start + at);
            sample += part;
        }
        const auto sum = [&](std::string_view s) { return kernels::select_crc32c()(s); };
        char tag[64];
        std::snprintf(tag, sizeof tag, "native:bert-%zux%zu:%08x%08x", layers.size(), hidden,
                      sum(sample), sum(sample + "teresis"));
        name = tag;
        header.clear();
        file.reset();
    }

    // Returns the final hidden states, one row per token. With `first`, only the
    // first token's row, so the last layer works out nothing else.
    std::vector<float> run(const std::vector<int>& ids, std::size_t question, bool first) const {
        const auto t = ids.size(), h = hidden, size = h / heads;
        std::vector<float> x(t * h), q(t * h), k(t * h), v(t * h), y(t * std::max(h, inner));
        for (std::size_t r = 0; r < t; ++r) {
            const auto* w = word_rows + static_cast<std::size_t>(ids[r]) * h;
            const auto* p = position_rows + r * h;
            const auto* s = type_rows + (r >= question ? h : 0);
            for (std::size_t c = 0; c < h; ++c) x[r * h + c] = w[c] + p[c] + s[c];
        }
        normalize(x.data(), t, h, entry.weight, entry.bias, epsilon);
        const auto wide = (t + panel - 1) / panel * panel;
        std::vector<float> keys(wide * size), weights(t * t), packed((size + panel - 1) / panel * panel * t);
        const float scale = 1 / std::sqrt(static_cast<float>(size));
        for (const auto& layer : layers) {
            const auto rows = first && &layer == &layers.back() ? 1 : t;
            layer.query.apply(x.data(), rows, q.data());
            layer.key.apply(x.data(), t, k.data());
            layer.value.apply(x.data(), t, v.data());
            for (std::size_t n = 0; n < heads; ++n) {
                const auto at = n * size;
                for (std::size_t r = 0; r < t; ++r) for (std::size_t c = 0; c < size; ++c) {
                    keys[r / panel * panel * size + c * panel + r % panel] = k[r * h + at + c] * scale;
                    packed[c / panel * panel * t + r * panel + c % panel] = v[r * h + at + c];
                }
                multiply(q.data() + at, rows, size, h, keys.data(), t, weights.data(), t);
                for (std::size_t r = 0; r < rows; ++r) softmax(weights.data() + r * t, t);
                multiply(weights.data(), rows, t, t, packed.data(), size, y.data() + at, h);
            }
            layer.output.apply(y.data(), rows, q.data());
            for (std::size_t i = 0; i < rows * h; ++i) x[i] += q[i];
            normalize(x.data(), rows, h, layer.attended.weight, layer.attended.bias, epsilon);
            layer.up.apply(x.data(), rows, y.data());
            gelu(y.data(), rows * inner);
            layer.down.apply(y.data(), rows, q.data());
            for (std::size_t i = 0; i < rows * h; ++i) x[i] += q[i];
            normalize(x.data(), rows, h, layer.fed.weight, layer.fed.bias, epsilon);
        }
        return x;
    }
};

Model::Model(const std::string& folder) : impl_(std::make_unique<Impl>(folder)) {}
Model::~Model() = default;
const std::string& Model::name() const { return impl_->name; }
std::size_t Model::dimension() const { return impl_->hidden; }
bool Model::reads() const { return impl_->head.out == 1; }
bool Model::understands(std::string_view text) const {
    // English BERT vocabularies hold under 1,000 of these, Chinese ones over 7,000.
    if (impl_->words.unspaced >= 3000) return true;
    const auto total = tokenize(text).size();
    return unspaced_pieces(text) * 2 <= total;
}
std::vector<int> Model::tokens(std::string_view text) const { return impl_->words.split(text, SIZE_MAX); }

std::vector<std::vector<float>> Model::encode(const std::vector<std::string>& texts, std::size_t threads) const {
    const auto& s = *impl_;
    if (reads()) throw std::invalid_argument("this model scores passages. It does not produce embeddings");
    std::vector<std::vector<float>> out(texts.size());
    share(texts.size(), threads, [&](std::size_t i) {
        auto ids = s.words.split(texts[i], std::min(Impl::embedded, s.positions) - 2);
        ids.insert(ids.begin(), s.words.open);
        ids.push_back(s.words.close);
        const auto x = s.run(ids, ids.size(), !s.mean);
        std::vector<float> v(x.begin(), x.begin() + static_cast<std::ptrdiff_t>(s.hidden));
        if (s.mean) for (std::size_t r = 1; r < ids.size(); ++r) for (std::size_t c = 0; c < s.hidden; ++c) v[c] += x[r * s.hidden + c];
        double norm = 0;
        for (float n : v) norm += static_cast<double>(n) * n;
        if (!std::isfinite(norm)) bad("it produced a non-finite vector");
        norm = 1 / std::max(std::sqrt(norm), 1e-12);
        for (float& n : v) n = static_cast<float>(n * norm);
        out[i] = std::move(v);
    });
    return out;
}

std::vector<float> Model::score(std::string_view query, const std::vector<std::string>& passages,
                                std::size_t threads) const {
    const auto& s = *impl_;
    if (!reads()) throw std::invalid_argument("this model has no scoring head");
    std::vector<float> out(passages.size());
    if (passages.empty()) return out;
    const auto room = std::min(Impl::judged, s.positions) - 3;
    const auto question = s.words.split(query, room);
    share(passages.size(), threads, [&](std::size_t i) {
        const auto passage = s.words.split(passages[i], room);
        // Trim the longer side first, as the reference tokenizer does.
        const auto first = std::min(question.size(), std::max(room / 2, room - passage.size()));
        const auto second = std::min(passage.size(), room - first);
        std::vector<int> ids{s.words.open};
        ids.insert(ids.end(), question.begin(), question.begin() + static_cast<std::ptrdiff_t>(first));
        ids.push_back(s.words.close);
        const auto split = ids.size();
        ids.insert(ids.end(), passage.begin(), passage.begin() + static_cast<std::ptrdiff_t>(second));
        ids.push_back(s.words.close);
        const auto x = s.run(ids, split, true);
        std::vector<float> pooled(s.hidden);
        s.pooler.apply(x.data(), 1, pooled.data());
        for (float& n : pooled) n = std::tanh(n);
        s.head.apply(pooled.data(), 1, &out[i]);
        if (!std::isfinite(out[i])) bad("it produced a non-finite score");
    });
    return out;
}
} // namespace teresis::agent
