#include "engine.h"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <cwctype>
#include <filesystem>
#include <limits>
#include <locale.h>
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
    int fd;
    explicit File(int descriptor) : fd(descriptor) {
        if (fd < 0) io_error("open");
    }
    ~File() { close(fd); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
};

void flush(int fd, bool directory = false) {
    while ((directory ? fsync(fd) : fdatasync(fd)) < 0) {
        if (errno != EINTR) io_error(directory ? "fsync directory" : "fdatasync");
    }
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

std::uint32_t checksum(std::string_view bytes) {
    static constexpr auto table = [] {
        std::array<std::uint32_t, 256> result{};
        for (std::uint32_t i = 0; i < result.size(); ++i) {
            auto x = i;
            for (int bit = 0; bit < 8; ++bit) x = (x >> 1) ^ (0xEDB88320u & (0u - (x & 1)));
            result[i] = x;
        }
        return result;
    }();
    std::uint32_t crc = ~0u;
    for (unsigned char c : bytes) crc = table[(crc ^ c) & 255] ^ (crc >> 8);
    return ~crc;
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
    const auto next = bytes.substr(extent);
    if (next.size() >= minimum_frame && valid_header(next, frame_header)) {
        Reader candidate{next.substr(0, legacy_header)};
        const auto next_size = candidate.number<std::uint32_t>();
        const auto next_crc = candidate.number<std::uint32_t>();
        const auto body = next.substr(frame_header);
        if (next_size && next_size == payload_extent(body) &&
            body.size() >= next_size + commit.size() &&
            body.substr(next_size).starts_with(commit) &&
            checksum(body.substr(0, next_size)) == next_crc) corrupt();
    }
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
    int norm = 0;
    for (std::size_t i = 0; i < dim; ++i) norm += data[i] * data[i];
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
    static const auto locale = newlocale(LC_CTYPE_MASK, "C.UTF-8", nullptr);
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
            if (query && cp >= 0xff01 && cp <= 0xff5e) cp -= 0xfee0;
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
};

std::vector<Claim> claims(const std::string& text, std::string_view filter = {}) {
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
            result.push_back({slot.name, std::move(value), std::move(frame), std::move(subject)});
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
    if (!same_polarity || incoming.empty()) return false;
    const auto& next = incoming.front();
    if (std::any_of(incoming.begin(), incoming.end(), [&](const auto& n) { return n.value != next.value; }) ||
        (!marked && (next.slot == "database" || next.slot == "host"))) return false;
    const auto prior = claims(old, marked ? next.slot : std::string_view{});
    for (std::size_t i = 0; i < prior.size() && (marked || i == 0); ++i) {
        const auto& prev = prior[i];
        if (prev.slot != next.slot || prev.value == next.value ||
            (!includes(prev.subject, next.subject) && !includes(next.subject, prev.subject))) continue;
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

    PackedQuery(const Vectors& query, std::size_t dimension) : dim(validate_vectors(query, dimension)) {
        for (const auto& vector : query) {
            packed.push_back(quantize(vector));
            norms.push_back(inverse_norm(packed.back().data(), dim));
        }
    }

    float score(const std::int8_t* base, const std::vector<float>& doc) const {
        float sum = 0;
        for (std::size_t q = 0; q < packed.size(); ++q) {
            float best = -1;
            const auto* a = packed[q].data();
            for (std::size_t v = 0; v < doc.size(); ++v) {
                const auto* b = base + v * dim;
                int dot = 0;
                for (std::size_t j = 0; j < dim; ++j) dot += a[j] * b[j];
                best = std::max(best, std::clamp(dot * norms[q] * doc[v], -1.0f, 1.0f));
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
        std::size_t session_pos = 0;
        const std::vector<Id>* session = nullptr;
        std::size_t vector_offset = 0;
        std::vector<float> norms;
        Id superseded_by = 0;
        std::uint32_t stale_hops = 0;
        std::vector<Edge> outgoing;
        std::vector<Edge> incoming;
    };

    struct Mapping {
        const char* data = nullptr;
        std::size_t capacity = 0;
        ~Mapping() { if (data) munmap(const_cast<char*>(data), capacity); }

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

    File file;
    Mapping map;
    const pid_t owner = getpid();
    std::size_t end = magic.size();
    std::size_t frame_header = checked_header;
    std::size_t dimension = 0;
    std::size_t quarantined = 0;
    bool healthy = true;
    std::vector<Record> records{1};
    std::unordered_map<std::string, Id> keys;
    struct Posting {
        Id id;
        std::uint32_t content;
        std::uint32_t key;
    };
    std::unordered_map<std::string, std::vector<Posting>> postings;
    std::unordered_map<std::string, std::vector<Id>> sessions;

    bool visible(Id id, bool stale) const {
        return !records[id].superseded_by && (stale || !records[id].stale_hops);
    }

    std::string_view content(Id id) const {
        const auto& r = records[id];
        return {map.data + r.text_offset, r.text_size};
    }

    float dense(Id id, const PackedQuery& query) const {
        const auto& r = records[id];
        return query.score(reinterpret_cast<const std::int8_t*>(map.data + r.vector_offset), r.norms);
    }

    void index(Id id) {
        auto terms = words(content(id));
        records[id].length = terms.size();
        std::unordered_map<std::string, std::pair<std::uint32_t, std::uint32_t>> counts;
        for (auto& term : terms) ++counts[porter(std::move(term))].first;
        for (auto& term : words(records[id].key)) ++counts[porter(std::move(term))].second;
        for (const auto& [term, tf] : counts) postings[term].push_back({id, tf.first, tf.second});
    }

    std::vector<Hit> lexical(std::string_view text, std::size_t k, bool stale) const {
        const auto tokens = query_words(text);
        if (tokens.empty()) return {};
        std::unordered_map<std::string, unsigned> terms;
        for (const auto& token : tokens)
            for (auto& word : words(token)) ++terms[porter(std::move(word))];
        constexpr auto framing = " recent late mention talk said told say tell ask happen wai activ particip partak thing exampl "sv;
        const auto frame = [&](const std::string& term) { return framing.find(" " + term + " ") != framing.npos; };
        const auto has_content = std::any_of(terms.begin(), terms.end(), [&](const auto& t) { return !frame(t.first); });
        double length = 0;
        std::size_t total = 0;
        for (Id id = 1; id < records.size(); ++id) if (visible(id, stale)) {
            ++total;
            length += records[id].length;
        }
        if (!total) return {};
        const double avg = length ? length / total : 1;
        const double b = std::clamp(0.35 + 0.35 * (avg - 50) / 100, 0.35, 0.70);
        std::vector<float> scores(records.size());
        for (const auto& [term, count] : terms) {
            const auto it = postings.find(term);
            if (it == postings.end()) continue;
            const auto& list = it->second;
            const double df = std::count_if(list.begin(), list.end(), [&](const auto& hit) {
                return visible(hit.id, stale);
            });
            double idf = total < 100 ? std::log1p((total + 1) / (df + 0.5)) :
                         std::max(0.01, std::log((total - df + 0.5) / (df + 0.5)));
            if (has_content && frame(term)) idf *= 0.25;
            if (terms.size() >= 8 && count > 1) {
                const auto tf = std::min(count, 3u);
                idf *= 8.0 * tf / (7 + tf);
            }
            for (const auto& hit : list) if (visible(hit.id, stale)) {
                const auto norm = 1.2 * (1 - b + b * records[hit.id].length / avg);
                scores[hit.id] += idf * (hit.content * 2.2 / (hit.content + norm) +
                                         1.5 * hit.key * 2.2 / (hit.key + 1.2));
            }
        }
        std::vector<Hit> ranked;
        for (Id id = 1; id < scores.size(); ++id)
            if (scores[id] > 0) ranked.push_back({id, scores[id]});
        sort_top(ranked, k, lexical_order);
        return ranked;
    }

    explicit Impl(const std::string& path) : file(open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600)) {
        if (flock(file.fd, LOCK_EX | LOCK_NB) < 0) io_error("lock .teresis");
        struct stat info{};
        if (fstat(file.fd, &info) < 0) io_error("fstat");
        if (!S_ISREG(info.st_mode)) throw std::invalid_argument(".teresis requires a regular file");
        auto length = static_cast<std::size_t>(info.st_size);
        if (length < magic.size()) {
            if (length) {
                map.grow(file.fd, length);
                const std::string_view prefix(map.data, length);
                if (!magic.starts_with(prefix) && !legacy_magic.starts_with(prefix)) corrupt();
            }
            write_at(file.fd, magic, 0);
            length = magic.size();
        }
        map.grow(file.fd, length);
        const std::string_view signature(map.data, magic.size());
        if (signature == legacy_magic) frame_header = legacy_header;
        else if (signature != magic) corrupt();
        while (length - end >= frame_header) {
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
        auto parent = std::filesystem::path(path).parent_path();
        File directory(open(parent.empty() ? "." : parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
        if (length != end) {
            const std::string_view suffix(map.data + end, length - end);
            if (incomplete_tail(suffix, frame_header)) {
                if (ftruncate(file.fd, static_cast<off_t>(end)) < 0) io_error("recover .teresis");
            } else {
                quarantine(path, suffix);
                quarantined = suffix.size();
            }
        }
        flush(file.fd);
        flush(directory.fd, true);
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
        File recovery(mkostemp(temporary.data(), O_CLOEXEC));
        try {
            write_at(recovery.fd, suffix, 0);
            flush(recovery.fd);
            if (link(temporary.c_str(), saved_path.c_str()) < 0) io_error("publish .teresis recovery file");
        } catch (...) {
            unlink(temporary.c_str());
            throw;
        }
        if (unlink(temporary.c_str()) < 0) io_error("remove temporary .teresis recovery file");
    }

    const Record& get(Id id) const {
        check();
        if (!id || id >= records.size()) throw std::out_of_range("unknown node id");
        return records[id];
    }

    void add_edge(Id source, Id target, Relation relation) {
        const Edge edge{source, target, relation};
        records[source].outgoing.push_back(edge);
        records[target].incoming.push_back(edge);
    }

    void revise(Id id, Id by) {
        records[id].superseded_by = by;
        add_edge(id, by, Relation::supersedes);
        std::queue<std::pair<Id, std::uint32_t>> pending;
        pending.emplace(id, 0);
        while (!pending.empty()) {
            const auto [source, hops] = pending.front();
            pending.pop();
            for (const auto& edge : records[source].outgoing) {
                if (edge.relation != Relation::derives) continue;
                auto& dest = records[edge.target];
                if (dest.superseded_by || (dest.stale_hops && dest.stale_hops <= hops + 1)) continue;
                dest.stale_hops = hops + 1;
                pending.emplace(edge.target, hops + 1);
            }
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
        const Id id = records.size();
        if (!text_size || count > max_vectors || dim > max_dimension || (!count != !dim) ||
            (dim && dimension && dim != dimension) || replaces >= id ||
            (replaces && records[replaces].superseded_by)) corrupt();
        Record record;
        record.text_offset = input.take(text_size).data() - map.data;
        record.text_size = text_size;
        record.key = input.take(key_field & ~has_session);
        if (!record.key.empty()) {
            const auto old = keys.find(record.key);
            if (old != keys.end() && !records[old->second].superseded_by && old->second != replaces) corrupt();
        }
        if (session_size) {
            auto& session = sessions[std::string(input.take(session_size))];
            record.session = &session;
            record.session_pos = session.size();
            session.push_back(id);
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
            const auto& parent = records[source];
            auto& hops = records[id].stale_hops;
            const auto candidate = parent.superseded_by ? 1 : parent.stale_hops ? parent.stale_hops + 1 : 0;
            if (candidate && (!hops || candidate < hops)) hops = candidate;
        }
        if (!records[id].key.empty()) keys[records[id].key] = id;
        if (replaces) revise(replaces, id);
        if (dim) dimension = dim;
        index(id);
    }
};

Engine::Engine(const std::string& path) : impl_(std::make_unique<Impl>(path)) {}
Engine::~Engine() = default;

std::size_t Engine::size() const {
    impl_->check();
    return impl_->records.size() - 1;
}

std::size_t Engine::quarantined_bytes() const {
    impl_->check();
    return impl_->quarantined;
}

Id Engine::add(const std::string& content, const Vectors& vectors, const std::string& key, Id replaces,
               const std::vector<Evidence>& evidence, const std::string& session, bool infer) {
    auto& s = *impl_;
    s.check();
    if (s.quarantined) throw std::runtime_error(".teresis store is read-only after quarantine");
    if (!session.empty() && s.frame_header == legacy_header)
        throw std::invalid_argument("sessions require a new .teresis store");
    const auto dim = validate_vectors(vectors, s.dimension);
    if (!key.empty()) {
        const auto old = s.keys.find(key);
        if (old != s.keys.end() && !s.records[old->second].superseded_by) {
            if (replaces && replaces != old->second) throw std::invalid_argument("conflicting replacement ids");
            replaces = old->second;
        }
    }
    if (replaces && s.get(replaces).superseded_by) throw std::invalid_argument("node already superseded");
    constexpr std::size_t link_size = sizeof(Id) + sizeof(std::uint32_t);
    const auto session_bytes = session.empty() ? 0 : sizeof(std::uint32_t) + session.size();
    if (content.empty() || content.size() > max_payload || key.size() > max_payload || session.size() > max_payload ||
        evidence.size() > max_payload / link_size ||
        content.size() + key.size() + session_bytes + dim * vectors.size() +
            evidence.size() * link_size + payload_header > max_payload)
        throw std::invalid_argument("empty content or .teresis record too large");
    for (const auto& edge : evidence) {
        s.get(edge.source);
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
                if (!s.records[id].session && !s.records[id].key.starts_with("block.") &&
                    old.size() <= 4096 && corrects(std::string(old), content)) matches.push_back(id);
            }
            if (matches.size() == 1) replaces = matches.front();
        }
        if (!std::regex_search(content, revision_marker) && !std::regex_search(content, rejection)) {
            const auto terms = term_set(content);
            const auto own = basis(content).first;
            for (const auto& hit : candidates) {
                if (hit.id == replaces || s.records[hit.id].session || s.content(hit.id).size() > 160 ||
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
    if (s.end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame.size() - commit.size())
        throw std::overflow_error(".teresis file offset overflow");
    const auto next = s.end + frame.size() + commit.size();
    s.map.grow(s.file.fd, next);
    const Id id = s.records.size();
    s.healthy = false;
    write_at(s.file.fd, frame, s.end);
    flush(s.file.fd);
    write_at(s.file.fd, commit, s.end + frame.size());
    flush(s.file.fd);
    s.replay(s.end + s.frame_header, body.size());
    s.end = next;
    s.healthy = true;
    return id;
}

Node Engine::get(Id id) const {
    const auto& s = *impl_;
    const auto& record = s.get(id);
    return {id, std::string(s.map.data + record.text_offset, record.text_size), record.key,
            record.superseded_by, record.stale_hops};
}

std::vector<Hit> Engine::search(const Vectors& query, std::size_t k, bool include_stale) const {
    const auto& s = *impl_;
    s.check();
    const PackedQuery packed(query, s.dimension);
    if (!k || !packed.dim || !s.dimension) return {};

    const auto better = [](const Hit& a, const Hit& b) {
        return a.score != b.score ? a.score > b.score : a.id > b.id;
    };
    std::priority_queue<Hit, std::vector<Hit>, decltype(better)> top(better);
    for (Id id = 1; id < s.records.size(); ++id) {
        const auto& record = s.records[id];
        if (!s.visible(id, include_stale) || record.norms.empty()) continue;
        const Hit candidate{id, s.dense(id, packed)};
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
    const auto& s = *impl_;
    s.check();
    if (!k) return {};
    constexpr std::size_t pool = 50;
    auto lex = s.lexical(text, std::max(k, pool), include_stale);
    const PackedQuery packed(query, s.dimension);
    if (!packed.dim || !s.dimension) {
        if (lex.size() > k) lex.resize(k);
        return lex;
    }
    std::vector<float> similarities(s.records.size());
    std::vector<Hit> dense;
    double total = 0;
    std::size_t count = 0;
    for (Id id = 1; id < s.records.size(); ++id) {
        if (!s.visible(id, include_stale) || s.records[id].norms.empty()) continue;
        const auto sim = s.dense(id, packed) / packed.packed.size();
        similarities[id] = sim;
        total += sim;
        ++count;
        if (sim >= 0) dense.push_back({id, sim});
    }
    sort_top(dense, pool, lexical_order);
    if (dense.empty()) {
        if (lex.size() > k) lex.resize(k);
        return lex;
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
        const auto& record = s.records[anchor.id];
        if (!record.session) continue;
        const auto& session = *record.session;
        for (int direction : {-1, 1}) {
            auto pos = static_cast<std::ptrdiff_t>(record.session_pos) + direction;
            unsigned distance = 0;
            for (; pos >= 0 && static_cast<std::size_t>(pos) < session.size() && distance < 2; pos += direction) {
                const auto id = session[pos];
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
    if (fused.size() > k) fused.resize(k);
    return fused;
}

std::string Engine::context(const std::string& content, const std::string& session, const std::string& key,
                            Id replaces) const {
    const auto& s = *impl_;
    s.check();
    const auto it = s.sessions.find(session);
    if (it == s.sessions.end()) return content;
    std::vector<Id> previous;
    for (auto pos = it->second.rbegin(); pos != it->second.rend() && previous.size() < 2; ++pos)
        if (*pos != replaces && s.visible(*pos, true) && (key.empty() || s.records[*pos].key != key))
            previous.push_back(*pos);
    std::string result;
    for (auto pos = previous.rbegin(); pos != previous.rend(); ++pos) {
        result += s.content(*pos);
        result += '\n';
    }
    return result + content;
}

std::vector<Edge> Engine::walk(Id start, std::uint32_t depth, bool incoming) const {
    const auto& s = *impl_;
    s.get(start);
    std::queue<std::pair<Id, std::uint32_t>> pending;
    std::unordered_set<Id> visited{start};
    pending.emplace(start, 0);
    std::vector<Edge> result;
    while (!pending.empty()) {
        const auto [id, hops] = pending.front();
        pending.pop();
        if (hops == depth) continue;
        const auto& edges = incoming ? s.records[id].incoming : s.records[id].outgoing;
        for (const auto& edge : edges) {
            result.push_back(edge);
            const auto next = incoming ? edge.source : edge.target;
            if (visited.insert(next).second) pending.emplace(next, hops + 1);
        }
    }
    return result;
}

}  // namespace teresis
