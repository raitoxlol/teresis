#include <array>
#include <cstdint>
#include <cstdio>
#include <string>
#include <string_view>

using namespace std;

uint32_t crc(string_view bytes) {
    static constexpr auto table = [] {
        array<uint32_t, 256> values{};
        for (unsigned i = 0; i < values.size(); ++i) {
            uint32_t x = i;
            for (int j = 0; j < 8; ++j)
                x = (x >> 1) ^ ((x & 1) * 0x82f63b78u);
            values[i] = x;
        }
        return values;
    }();
    uint32_t c = 0xffffffffu;
    for (unsigned char b : bytes) c = (c >> 8) ^ table[(c ^ b) & 255];
    return ~c;
}

uint64_t word(string_view s) {
    uint64_t v = 0;
    for (int i = 7; i >= 0; --i) v = (v << 8) | static_cast<unsigned char>(s[i]);
    return v;
}

// Commands in a GRUP0001 body, or 0 if it is malformed.
size_t group(string_view s) {
    if (s.size() < 16) return 0;
    const auto n = word(s.substr(8));
    if (!n || n > 65536) return 0;
    s.remove_prefix(16);
    for (size_t i = 0; i < n; ++i) {
        if (s.size() < 8) return 0;
        const auto len = word(s);
        if (len > 67108864 || len > s.size() - 8) return 0;
        s.remove_prefix(8 + len);
    }
    return s.empty() ? n : 0;
}

string scan(string_view s) {
    if (!s.starts_with("TRAG0001")) return "invalid";
    s.remove_prefix(8);
    size_t count = 0, revision = 0;
    while (s.size() >= 32) {
        auto n = word(s.substr(8));
        if (word(s) != revision + 1 || n > 67108864 ||
            word(s.substr(24)) != crc(s.substr(0, 24))) return "invalid";
        if (s.size() < n + 40) break;
        auto body = s.substr(32, n);
        if (s.substr(32 + n, 8) != "COMMIT08" || crc(body) != word(s.substr(16)) ||
            body.starts_with("BASE0001")) return "invalid";
        const auto used = body.starts_with("GRUP0001") ? group(body) : 1;
        if (!used) return "invalid";
        ++count;
        revision += used;
        s.remove_prefix(n + 40);
    }
    return to_string(count) + " " + to_string(s.size());
}

int main() {
    string data;
    char buf[65536];
    while (auto n = fread(buf, 1, sizeof buf, stdin)) data.append(buf, n);
    if (ferror(stdin)) return 1;
    return puts(scan(data).c_str()) < 0;
}
