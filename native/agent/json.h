#pragma once
#include <charconv>
#include <cstdint>
#include <initializer_list>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

// The JSON an MCP stdio server needs. Numbers keep their original spelling.
// An escaped lone surrogate, which JSON allows, is kept as three bytes that are
// not valid UTF-8. Text checks refuse it, and the writer escapes it again.
namespace teresis::agent {
struct Json {
    enum Kind { null, boolean, number, string, array, object, raw } kind = null;
    std::string text;  // number spelling, string bytes, "true" or "false", or ready JSON
    std::vector<Json> items;
    std::vector<std::pair<std::string, Json>> fields;

    Json() = default;
    Json(bool v) : kind(boolean), text(v ? "true" : "false") {}
    Json(std::uint64_t v) : kind(number), text(std::to_string(v)) {}
    Json(std::uint32_t v) : Json(std::uint64_t{v}) {}
    Json(int v) : kind(number), text(std::to_string(v)) {}
    Json(std::string v) : kind(string), text(std::move(v)) {}
    Json(std::string_view v) : Json(std::string(v)) {}
    Json(const char* v) : Json(std::string(v)) {}
    Json(std::initializer_list<std::pair<std::string, Json>> v) : kind(object), fields(v) {}
    template <class T>
    static Json list(const std::vector<T>& values) {
        Json out;
        out.kind = array;
        out.items.reserve(values.size());
        for (const auto& v : values) out.items.emplace_back(v);
        return out;
    }
    static Json list(std::vector<Json>&& values) {
        Json out;
        out.kind = array;
        out.items = std::move(values);
        return out;
    }
    static Json empty() { Json out; out.kind = object; return out; }
    static Json ready(std::string_view json) {
        Json out{json};
        out.kind = raw;
        return out;
    }
    const Json* find(std::string_view key) const {
        for (const auto& [name, value] : fields) if (name == key) return &value;
        return nullptr;
    }
    // What Python's `value or {}` treats as missing.
    bool blank() const {
        return kind == null || (kind == boolean && text == "false") || (kind == string && text.empty())
               || (kind == array && items.empty()) || (kind == object && fields.empty())
               || (kind == number && text.find_first_of("123456789") == text.npos);
    }
    // A whole number from 0 to limit, written without a fraction or exponent.
    bool whole(std::uint64_t limit, std::uint64_t& out) const {
        if (kind != number) return false;
        if (text == "-0") { out = 0; return true; }
        const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), out);
        return error == std::errc{} && end == text.data() + text.size() && out <= limit;
    }
};

// Length of the UTF-8 character at `at`, or 0 if it is not one. Sets `code`.
inline std::size_t character(std::string_view s, std::size_t at, char32_t& code) {
    const auto byte = [&](std::size_t i) { return static_cast<unsigned char>(s[i]); };
    const auto lead = byte(at);
    const std::size_t size = lead < 0x80 ? 1 : lead >= 0xc2 && lead < 0xe0 ? 2 : lead >= 0xe0 && lead < 0xf0 ? 3
                             : lead >= 0xf0 && lead < 0xf5 ? 4 : 0;
    if (!size || size > s.size() - at) return 0;
    code = size == 1 ? lead : lead & (0x7f >> size);
    for (std::size_t i = 1; i < size; ++i) {
        if ((byte(at + i) & 0xc0) != 0x80) return 0;
        code = code << 6 | (byte(at + i) & 0x3f);
    }
    const bool good = size < 3 || (size == 3 ? code >= 0x800 && (code < 0xd800 || code > 0xdfff)
                                             : code >= 0x10000 && code <= 0x10ffff);
    return good ? size : 0;
}
inline bool decode(std::string_view s, std::u32string& out) {
    out.clear();
    for (std::size_t at = 0; at < s.size();) {
        char32_t code = 0;
        const auto size = character(s, at, code);
        if (!size) return false;
        out += code;
        at += size;
    }
    return true;
}

class JsonReader {
public:
    static Json read(std::string_view s) {
        JsonReader reader(s);
        auto out = reader.value(0);
        reader.gap();
        if (reader.at_ != s.size()) reader.fail();
        return out;
    }

private:
    explicit JsonReader(std::string_view s) : s_(s) {}
    [[noreturn]] void fail() const { throw std::invalid_argument("parse error"); }
    void gap() { while (at_ < s_.size() && (s_[at_] == ' ' || s_[at_] == '\t' || s_[at_] == '\n' || s_[at_] == '\r')) ++at_; }
    bool take(char c) { if (at_ < s_.size() && s_[at_] == c) { ++at_; return true; } return false; }
    bool take(std::string_view word) {
        if (s_.substr(at_, word.size()) != word) return false;
        at_ += word.size();
        return true;
    }
    std::size_t digits() {
        const auto from = at_;
        while (at_ < s_.size() && s_[at_] >= '0' && s_[at_] <= '9') ++at_;
        if (at_ == from) fail();
        return at_ - from;
    }
    Json value(int depth) {
        if (depth > 64) fail();
        gap();
        Json out;
        if (take('{')) {
            out.kind = Json::object;
            gap();
            if (take('}')) return out;
            do {
                gap();
                if (!take('"')) fail();
                auto key = string();
                gap();
                if (!take(':')) fail();
                auto item = value(depth + 1);
                // The last of two equal names wins, as in Python.
                if (auto* old = const_cast<Json*>(out.find(key))) *old = std::move(item);
                else out.fields.emplace_back(std::move(key), std::move(item));
                gap();
            } while (take(','));
            if (!take('}')) fail();
        } else if (take('[')) {
            out.kind = Json::array;
            gap();
            if (take(']')) return out;
            do { out.items.push_back(value(depth + 1)); gap(); } while (take(','));
            if (!take(']')) fail();
        } else if (take('"')) out = Json(string());
        else if (take("true")) out = Json(true);
        else if (take("false")) out = Json(false);
        else if (!take("null")) {
            const auto from = at_;
            take('-');
            if (const bool zero = at_ < s_.size() && s_[at_] == '0'; digits() > 1 && zero) fail();
            if (take('.')) digits();
            if (take('e') || take('E')) { if (!take('+')) take('-'); digits(); }
            out.kind = Json::number;
            out.text = s_.substr(from, at_ - from);
        }
        return out;
    }
    char32_t hex() {
        if (s_.size() - at_ < 4) fail();
        unsigned code = 0;
        const auto [end, error] = std::from_chars(s_.data() + at_, s_.data() + at_ + 4, code, 16);
        if (error != std::errc{} || end != s_.data() + at_ + 4) fail();
        at_ += 4;
        return code;
    }
    static void append(std::string& out, char32_t c) {
        const auto tail = [&](int shift) { out += static_cast<char>(0x80 | (c >> shift & 0x3f)); };
        if (c < 0x80) out += static_cast<char>(c);
        else if (c < 0x800) { out += static_cast<char>(0xc0 | c >> 6); tail(0); }
        else if (c < 0x10000) { out += static_cast<char>(0xe0 | c >> 12); tail(6); tail(0); }
        else { out += static_cast<char>(0xf0 | c >> 18); tail(12); tail(6); tail(0); }
    }
    std::string string() {
        std::string out;
        for (;;) {
            if (at_ >= s_.size()) fail();
            const char c = s_[at_];
            if (c == '"') { ++at_; return out; }
            if (static_cast<unsigned char>(c) < 0x20) fail();
            if (c != '\\') {
                char32_t code = 0;
                const auto size = character(s_, at_, code);
                if (!size) fail();
                out += s_.substr(at_, size);
                at_ += size;
                continue;
            }
            if (++at_ >= s_.size()) fail();
            const char e = s_[at_++];
            constexpr std::string_view from = "\"\\/bfnrt", to = "\"\\/\b\f\n\r\t";
            if (const auto i = from.find(e); i != from.npos) { out += to[i]; continue; }
            if (e != 'u') fail();
            char32_t code = hex();
            if (code >= 0xd800 && code < 0xdc00 && s_.substr(at_, 2) == "\\u") {
                const auto back = at_;
                at_ += 2;
                const char32_t low = hex();
                if (low >= 0xdc00 && low < 0xe000) code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                else at_ = back;
            }
            append(out, code);
        }
    }
    std::string_view s_;
    std::size_t at_ = 0;
};

// Spelled like Python's json.dumps, with or without ensure_ascii.
inline void write(std::string& out, const Json& v, bool ascii) {
    const auto quoted = [&](std::string_view s) {
        const auto escape = [&](char32_t unit) {
            constexpr char hex[] = "0123456789abcdef";
            out += "\\u";
            for (int shift = 12; shift >= 0; shift -= 4) out += hex[unit >> shift & 15];
        };
        out += '"';
        for (std::size_t at = 0; at < s.size();) {
            // Copy ordinary ASCII in runs. Escape and validate everything else below.
            const auto begin = at;
            while (at < s.size()) {
                const auto byte = static_cast<unsigned char>(s[at]);
                if (byte < 0x20 || byte >= 0x7f || byte == '"' || byte == '\\') break;
                ++at;
            }
            if (at != begin) out.append(s.substr(begin, at - begin));
            if (at == s.size()) break;
            const char c = s[at];
            constexpr std::string_view from = "\"\\\b\f\n\r\t", to = "\"\\bfnrt";
            char32_t code = 0;
            if (const auto i = from.find(c); i != from.npos) { out += '\\'; out += to[i]; ++at; continue; }
            const auto size = character(s, at, code);
            if (!size) {
                // Only a surrogate can be here: the reader and the engine keep everything else valid.
                if (s.size() - at < 3) { escape(0xfffd); break; }
                escape((static_cast<unsigned char>(s[at]) & 15u) << 12 | (static_cast<unsigned char>(s[at + 1]) & 63u) << 6
                       | (static_cast<unsigned char>(s[at + 2]) & 63u));
                at += 3;
                continue;
            }
            if (code < 0x20 || (ascii && code > 0x7f && code < 0x10000)) escape(code);
            else if (ascii && code >= 0x10000) {
                escape(0xd800 + ((code - 0x10000) >> 10));
                escape(0xdc00 + ((code - 0x10000) & 0x3ff));
            } else out += s.substr(at, size);
            at += size;
        }
        out += '"';
    };
    switch (v.kind) {
    case Json::null: out += "null"; break;
    case Json::string: quoted(v.text); break;
    case Json::array:
        out += '[';
        for (std::size_t i = 0; i < v.items.size(); ++i) { if (i) out += ", "; write(out, v.items[i], ascii); }
        out += ']';
        break;
    case Json::object:
        out += '{';
        for (std::size_t i = 0; i < v.fields.size(); ++i) {
            if (i) out += ", ";
            quoted(v.fields[i].first);
            out += ": ";
            write(out, v.fields[i].second, ascii);
        }
        out += '}';
        break;
    default: out += v.text;
    }
}
inline std::string dump(const Json& v, bool ascii) {
    std::string out;
    write(out, v, ascii);
    return out;
}
} // namespace teresis::agent
