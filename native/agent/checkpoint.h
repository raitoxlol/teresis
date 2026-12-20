#pragma once
#include "journal.h"
#include "../experimental/snapshots.h"

namespace teresis::agent {
// Reserved prefix cannot be a valid command field length. Every segment
// uses the journal's normal CRC, lease and commit protocol.
constexpr Bytes checkpoint_magic = "POST0001";

inline std::string segment(const experimental::Index& index, Id after, Id through) {
    Encoder out;
    out.bytes = checkpoint_magic;
    out.small(after);
    out.small(through);
    const std::string* previous = nullptr;
    index.postings(after, through, [&](const std::string& word, Id id, Id tf) {
        if (previous != &word) {
            if (previous) out.small(0);
            out.text(word);
            previous = &word;
        }
        out.small(id);
        out.small(tf);
        if (out.bytes.size() > max_frame) throw std::length_error("checkpoint segment too large");
    });
    if (previous) out.small(0);
    if (out.bytes.size() > max_frame) throw std::length_error("checkpoint segment too large");
    return std::move(out.bytes);
}

constexpr Id max_segment_docs = 65536;
inline Id restore_segment(Bytes body, Id after, experimental::Index* index) {
    Decoder input{body.substr(checkpoint_magic.size())};
    if (input.small() != after) corrupt();
    const Id through = input.small();
    if (through <= after || through - after > max_segment_docs) corrupt();
    if (index) {
        index->restore_range(through);
        while (!input.bytes.empty()) {
            auto word = input.text();
            if (word.empty()) corrupt();
            while (auto id = input.small()) {
                if (id <= after || id > through) corrupt();
                index->restore_term(word, id, input.small());
            }
        }
    }
    return through;
}
} // namespace teresis::agent
