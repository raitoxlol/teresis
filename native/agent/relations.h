#pragma once
#include "store.h"
#include <charconv>
#include <set>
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

inline void field(Text s) {
    if (s.size() > 4096 || s.find_first_not_of(" \t") == Text::npos || s.find_first_of("\0\n\r", 0, 3) != Text::npos)
        throw std::invalid_argument("expected a nonempty single-line relation field of at most 4096 bytes");
}

inline std::string key(Text scope, Text subject, Text relation) {
    std::string out(prefix);
    auto append = [&](Text s) {
        field(s);
        for (char ch : s) {
            if (ch == '/') out += "%2F";
            else if (ch == '%') out += "%25";
            else out += ch;
        }
    };
    append(scope);
    out += '/';
    append(subject);
    out += '/';
    append(relation);
    if (out.size() > 4096) throw std::invalid_argument("relation key too long");
    return out;
}

inline void source(Text name, std::set<Text>& seen) {
    field(name);
    if (name.starts_with(prefix) || !seen.emplace(name).second || seen.size() >= limit)
        throw std::invalid_argument("expected up to 99 distinct source keys, not declarations");
}

inline Entry declare(Text scope, Text subject, Text relation, const std::vector<std::string>& sources) {
    Entry entry;
    entry.key = key(scope, subject, relation);
    if (sources.empty()) throw std::invalid_argument("expected at least one source key");
    entry.text = marker;
    std::set<Text> seen;
    for (const auto& name : sources) {
        source(name, seen);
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
    entry.key = key(scope, subject, relation);
    entry.text = quoted;
    std::set<Text> seen;
    for (const auto& report : quotes) {
        source(report.key, seen);
        field(report.text);
        if (!report.id || !report.offset) throw std::invalid_argument("expected a pinned quote");
        if (!entry.inputs.empty()) entry.text += '\n';
        entry.inputs.push_back(report.id);
        entry.text += std::to_string(*report.offset) + ":" + report.key + "\n" + report.text;
    }
    return entry;
}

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

    Text read(const Record& record, const std::vector<Id>& inputs, std::size_t index) const {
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
void sources(Text list, const std::vector<Id>& inputs, Visit visit) {
    const bool pinned = list.starts_with(quoted);
    if (!pinned && !list.starts_with(marker)) throw std::invalid_argument("invalid relation declaration");
    list.remove_prefix(pinned ? quoted.size() : marker.size());
    std::set<Text> seen;
    do {
        const Source item(list, pinned);
        source(item.name, seen);
        if (pinned && seen.size() > inputs.size()) throw std::invalid_argument("missing quote input");
        visit(item, seen.size()-1);
        if (list.empty()) break;
        list.remove_prefix(1);
    } while (true);
    if (pinned && seen.size() != inputs.size())
        throw std::invalid_argument("wrong number of quote inputs");
}

// The lookup returns pointers into one immutable view. Only the copied
// proof survives the read lock. No additional index or journal format.
enum class Detail { proof, summary };
template<Detail detail = Detail::proof, class Lookup>
Resolution follow(Revision at, Text scope, Text subject, const std::vector<std::string>& path, Lookup lookup) {
    if (path.empty() || path.size() > limit/2) throw std::invalid_argument("expected 1 to 50 relations");
    for (const auto& part : path) field(part);
    Resolution result{at, "resolved", {}, {}, {}, std::vector<Id>{}};
    std::set<Id> used;
    auto include = [&](const std::string& k, Id id) {
        if (!id || used.insert(id).second) {
            result.keys.push_back(k);
            result.inputs->push_back(id);
        }
    };
    std::size_t remaining = limit;
    for (const auto& relation : path) {
        auto k = key(scope, subject, relation);
        if (!remaining) throw std::invalid_argument("resolution exceeds 100 evidence records");
        --remaining;
        const auto* rule = lookup(k);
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
            std::string address(item.name);
            const auto* record = lookup(address);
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
    if (result.status == "resolved") result.value = subject;
    if (detail != Detail::proof || !result.value) result.inputs.reset();
    return result;
}
} // namespace teresis::agent::claims
