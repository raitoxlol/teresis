#pragma once
#include "journal.h"
#include "../experimental/snapshots.h"

namespace teresis::agent {
// Reserved prefix cannot be a valid command field length. Every segment
// uses the journal's normal CRC, lease and commit protocol.
constexpr Bytes checkpoint_magic = "POST0001";

constexpr Bytes packed_magic = "POST0002";

inline bool is_checkpoint(Bytes b) {
    return b.starts_with(checkpoint_magic) || b.starts_with(packed_magic);
}

struct VectorView {
    Bytes data;
    float inverse = 0;
};

inline void pack_view(Encoder& out, VectorView v) {
    out.small(v.data.size());
    if (!v.data.empty()) {
        out.small(std::bit_cast<Id>(v.inverse));
        out.bytes.append(v.data);
    }
}

inline VectorView unpack_view(Decoder& in) {
    const auto n = in.small();
    if (!n) return {};
    const float inverse = std::bit_cast<float>(in.small());
    if (n > max_dimension || !std::isfinite(inverse) || inverse <= 0) corrupt();
    return {in.take(n), inverse};
}

template<class Read>
inline std::string segment(const experimental::Index& index, Id after, Id through, Read vector) {
    Encoder out;
    out.bytes = packed_magic;
    out.small(after);
    out.small(through);
    for (Id i = after; i < through; ++i) {
        pack_view(out, vector(i + 1));
        if (out.bytes.size() > max_frame) throw std::length_error("checkpoint segment too large");
    }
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
inline Id restore_segment(Bytes body, Id after, experimental::Index* index,
                          std::vector<VectorView>* packed = nullptr) {
    Decoder input{body.substr(checkpoint_magic.size())};
    if (input.small() != after) corrupt();
    const Id through = input.small();
    if (through <= after || through - after > max_segment_docs) corrupt();
    if (index) {
        index->restore_range(through);
        if (body.starts_with(packed_magic)) {
            packed->resize(through);
            for (Id i = after; i < through; ++i) (*packed)[i] = unpack_view(input);
        }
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
