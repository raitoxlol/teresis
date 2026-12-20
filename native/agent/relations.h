#pragma once
#include "store.h"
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
        Text list = rule->text;
        if (!list.starts_with(marker)) throw std::invalid_argument("invalid relation declaration");
        list.remove_prefix(marker.size());
        std::set<Text> seen;
        Text value;
        do {
            auto end = list.find('\n');
            const auto name = list.substr(0, end);
            source(name, seen);
            if (!remaining) throw std::invalid_argument("resolution exceeds 100 evidence records");
            --remaining;
            std::string address(name);
            const auto* record = lookup(address);
            if (!record) {
                if (result.status != "conflict") result.status = "missing";
            } else {
                field(record->text);
                if (value.empty()) value = record->text;
                else if (value != record->text) result.status = "conflict";
            }
            if constexpr (detail == Detail::proof) {
                const Id source_id = record ? record->id : 0;
                include(address, source_id);
                auto& reports = result.steps.back().reports;
                reports.push_back({source_id, std::move(address), record ? record->text : std::string{}});
            }
            if (end == Text::npos) break;
            list.remove_prefix(end+1);
        } while (true);
        if (result.status != "resolved") break;
        subject = value;
    }
    if (result.status == "resolved") result.value = subject;
    if (detail != Detail::proof || !result.value) result.inputs.reset();
    return result;
}
} // namespace teresis::agent::claims
