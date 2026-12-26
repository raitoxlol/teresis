#pragma once
#include "store.h"
#include <algorithm>
#include <array>
#include <span>
#include <charconv>
#include <stdexcept>
#include <string_view>

namespace teresis::agent::claims {
using Text = std::string_view;

// Same budget as an agent publication. Reject an oversized proof instead
// of dropping a dissenting report or returning a partial dependency set.
inline constexpr std::size_t limit = 100;
inline constexpr Text prefix = "@relation/1/";
inline constexpr Text marker = "Teresis sources v1\n";
inline constexpr Text quoted = "Teresis quotes v1\n";

// C++ callers can supply arbitrary bytes. Decode without the process
// locale so journal validation agrees across machines.
inline char32_t scalar(Text s, std::size_t& pos) {
    const auto lead = static_cast<unsigned char>(s[pos++]);
    if (lead < 0x80) return lead;
    constexpr auto error = "invalid UTF-8 in relation field";
    if (lead < 0xc2 || lead > 0xf4) throw std::invalid_argument(error);
    const unsigned extra = lead < 0xe0 ? 1 : lead < 0xf0 ? 2 : 3;
    if (s.size()-pos < extra) throw std::invalid_argument(error);
    char32_t c = lead & (0x3f >> extra);
    for (unsigned i = 0; i < extra; ++i) {
        const auto b = static_cast<unsigned char>(s[pos++]);
        if ((b & 0xc0) != 0x80) throw std::invalid_argument(error);
        c = (c << 6) | (b & 0x3f);
    }
    if ((extra == 2 && c < 0x800) || (extra == 3 && c < 0x10000) ||
        (c >= 0xd800 && c <= 0xdfff) || c > 0x10ffff)
        throw std::invalid_argument(error);
    return c;
}

inline void field(Text s) {
    if (s.size() > 4096) throw std::invalid_argument("relation field exceeds 4096 bytes");
    bool content = false;
    for (std::size_t pos = 0; pos < s.size(); ) {
        const auto c = scalar(s, pos);
        if (c > 0x20 && c < 0x80) { content = true; continue; }
        // Match Python's splitlines() boundaries and whitespace-only check.
        if (!c || (c >= 0x0a && c <= 0x0d) || (c >= 0x1c && c <= 0x1e) ||
            c == 0x85 || c == 0x2028 || c == 0x2029)
            throw std::invalid_argument("expected a single-line relation field");
        if (c != ' ' && c != '\t' && c != 0x1f && c != 0xa0 && c != 0x1680 &&
            !(c >= 0x2000 && c <= 0x200a) && c != 0x202f && c != 0x205f && c != 0x3000)
            content = true;
    }
    if (!content) throw std::invalid_argument("expected a nonblank relation field");
}

inline void assign_key(std::string& out, Text scope, Text subject, Text relation) {
    out.assign(prefix);
    auto append = [&](Text s) {
        field(s);
        std::size_t start = 0;
        for (std::size_t i = 0; i < s.size(); ++i) {
            if (s[i] != '/' && s[i] != '%') continue;
            out.append(s.substr(start, i-start));
            out.append(s[i] == '/' ? "%2F" : "%25");
            start = i+1;
        }
        out.append(s.substr(start));
    };
    append(scope);
    out += '/';
    append(subject);
    out += '/';
    append(relation);
    if (out.size() > 4096) throw std::invalid_argument("relation key too long");
}

// Proofs are bounded. Keep sorted names on the stack to avoid allocating
// a tree node for every source visited during a batch.
class SourceKeys {
    std::array<Text, limit-1> names_;
    std::size_t n_ = 0;
public:
    std::size_t size() const { return n_; }
    void add(Text name) {
        field(name);
        if (name.starts_with(prefix) || n_ == names_.size())
            throw std::invalid_argument("expected up to 99 source keys, not declarations");
        auto end = names_.begin()+n_;
        auto pos = std::lower_bound(names_.begin(), end, name);
        if (pos != end && *pos == name) throw std::invalid_argument("duplicate source key");
        std::move_backward(pos, end, end+1);
        *pos = name;
        ++n_;
    }
};

inline Entry declare(Text scope, Text subject, Text relation, const std::vector<std::string>& sources) {
    Entry entry;
    assign_key(entry.key, scope, subject, relation);
    if (sources.empty()) throw std::invalid_argument("expected at least one source key");
    entry.text = marker;
    SourceKeys seen;
    for (const auto& name : sources) {
        seen.add(name);
        if (seen.size() > 1) entry.text += '\n';
        entry.text += name;
    }
    return entry;
}

inline bool matches(Text text, std::size_t start, Text value) {
    if (start > text.size() || text.substr(start, value.size()) != value) return false;
    auto boundary = [&](std::size_t i) {
        return i == text.size() || (static_cast<unsigned char>(text[i]) & 0xc0) != 0x80;
    };
    return boundary(start) && boundary(start+value.size());
}

inline Report quote(Id id, const std::string& name, Text visible, std::size_t base,
                    Text value, std::optional<std::size_t> offset) {
    field(value);
    if (!id) throw std::invalid_argument("missing quote source");
    if (!offset) {
        const auto pos = visible.find(value);
        if (pos == Text::npos) throw std::invalid_argument("quote not in visible text");
        if (visible.find(value, pos+1) != Text::npos)
            throw std::invalid_argument("ambiguous quote, specify a byte offset");
        offset = base+pos;
    }
    if (*offset < base || !matches(visible, *offset-base, value))
        throw std::invalid_argument("quote does not match the visible bytes");
    return {id, name, std::string(value), offset};
}

// Each pair of lines is "offset:key" followed by the exact quote. The
// ordinary input list pins the sources in order. Edits retire the entire
// declaration, so old offsets never silently apply to a new document.
inline Entry cite(Text scope, Text subject, Text relation, const std::vector<Report>& quotes) {
    if (quotes.empty()) throw std::invalid_argument("expected at least one quote");
    Entry entry;
    assign_key(entry.key, scope, subject, relation);
    entry.text = quoted;
    SourceKeys seen;
    for (const auto& report : quotes) {
        seen.add(report.key);
        field(report.text);
        if (!report.id || !report.offset) throw std::invalid_argument("expected a pinned quote");
        if (!entry.inputs.empty()) entry.text += '\n';
        entry.inputs.push_back(report.id);
        entry.text += std::to_string(*report.offset) + ":" + report.key + "\n" + report.text;
    }
    return entry;
}

// Borrow journal bytes only while the caller holds the pinned read view.
struct Evidence {
    Id id;
    Text key, text;
    std::span<const Id> inputs;
};

struct Source {
    Text name;
    std::optional<std::size_t> offset;
    Text literal;

    explicit Source(Text& list, bool pinned) {
        if (pinned) {
            auto colon = list.find(':');
            std::size_t n = 0;
            if (colon == Text::npos) throw std::invalid_argument("missing quote offset");
            auto end = list.data()+colon;
            auto parsed = std::from_chars(list.data(), end, n);
            if (parsed.ec != std::errc{} || parsed.ptr != end) throw std::invalid_argument("bad quote offset");
            offset = n;
            list.remove_prefix(colon+1);
        }
        name = list.substr(0, list.find('\n'));
        list.remove_prefix(name.size());
        if (pinned) {
            if (list.empty()) throw std::invalid_argument("missing quote");
            list.remove_prefix(1);
            literal = list.substr(0, list.find('\n'));
            field(literal);
            list.remove_prefix(literal.size());
        }
    }

    Text read(const Evidence& record, std::span<const Id> inputs, std::size_t index) const {
        if (!offset) {
            field(record.text);
            return record.text;
        }
        if (index >= inputs.size() || inputs[index] != record.id || record.key != name ||
            !matches(record.text, *offset, literal))
            throw std::invalid_argument("quote does not match its source");
        return literal;
    }
};

template<class Visit>
void sources(Text list, std::span<const Id> inputs, Visit visit) {
    const bool pinned = list.starts_with(quoted);
    if (!pinned && !list.starts_with(marker)) throw std::invalid_argument("invalid relation declaration");
    list.remove_prefix(pinned ? quoted.size() : marker.size());
    SourceKeys seen;
    do {
        const Source item(list, pinned);
        seen.add(item.name);
        if (pinned && seen.size() > inputs.size()) throw std::invalid_argument("missing quote input");
        visit(item, seen.size()-1);
        if (list.empty()) break;
        list.remove_prefix(1);
    } while (true);
    if (pinned && seen.size() != inputs.size())
        throw std::invalid_argument("wrong number of quote inputs");
}

// Both modes read the same immutable view. A proof owns its text.
// A summary borrows from a record until the batch copies it under lock.
struct Scratch { std::string key, address; };
struct Summary { Text value; bool conflict; };
enum class Detail { proof, summary };
template<Detail detail = Detail::proof, class Lookup>
auto follow(Revision at, Text scope, Text subject, const std::vector<std::string>& path, Scratch& scratch, Lookup lookup) {
    if (path.empty() || path.size() > limit/2) throw std::invalid_argument("expected 1 to 50 relations");
    for (const auto& part : path) field(part);
    Resolution result{at, "resolved", {}, {}, {}, std::vector<Id>{}};
    auto include = [&](const std::string& k, Id id) {
        if (!id || std::find(result.inputs->begin(), result.inputs->end(), id) == result.inputs->end()) {
            result.keys.push_back(k);
            result.inputs->push_back(id);
        }
    };
    std::size_t remaining = limit;
    for (const auto& relation : path) {
        auto& k = scratch.key;
        assign_key(k, scope, subject, relation);
        if (!remaining) throw std::invalid_argument("resolution exceeds 100 evidence records");
        --remaining;
        const auto rule = lookup(k);
        if constexpr (detail == Detail::proof) {
            const Id id = rule ? rule->id : 0;
            include(k, id);
            result.steps.push_back({id, std::move(k), std::string(subject), relation, {}});
        }
        if (!rule) { result.status = "missing"; break; }
        Text value;
        sources(rule->text, rule->inputs, [&](const Source& item, std::size_t index) {
            if (!remaining) throw std::invalid_argument("resolution exceeds 100 evidence records");
            --remaining;
            auto& address = scratch.address;
            address.assign(item.name);
            const auto record = lookup(address);
            Text reported;
            if (!record) {
                if (result.status != "conflict") result.status = "missing";
            } else {
                reported = item.read(*record, rule->inputs, index);
                if (value.empty()) value = reported;
                else if (value != reported) result.status = "conflict";
            }
            if constexpr (detail == Detail::proof) {
                const Id source_id = record ? record->id : 0;
                include(address, source_id);
                auto& reports = result.steps.back().reports;
                reports.push_back({source_id, std::move(address), std::string(reported), item.offset});
            }
        });
        if (result.status != "resolved") break;
        subject = value;
    }
    if constexpr (detail == Detail::summary) {
        return Summary{result.status == "resolved" ? subject : Text{}, result.status == "conflict"};
    } else {
        if (result.status == "resolved") result.value = subject;
        else result.inputs.reset();
        return result;
    }
}
} // namespace teresis::agent::claims
