#pragma once
#include "index.h"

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
inline std::string segment(const Index& index, Id after, Id through, Read vector, Id offset = 0) {
    Encoder out;
    out.bytes = packed_magic;
    out.small(after);
    out.small(through);
    for (Id i = after; i < through; ++i) {
        pack_view(out, vector(i + 1));
        if (out.bytes.size() > max_frame) throw std::length_error("checkpoint segment too large");
    }
    index.each([&](const std::string& word, const Index::Term& term) {
        bool open = false;
        Index::all(term, [&](Id id, Id tf) {
            id += offset;
            if (id <= after || id > through) return;
            if (!open) out.text(word);
            open = true;
            out.small(id);
            out.small(tf);
        });
        if (open) out.small(0);
        if (out.bytes.size() > max_frame) throw std::length_error("checkpoint segment too large");
    });
    return std::move(out.bytes);
}

constexpr Id max_segment_docs = 65536;
inline Id restore_segment(Bytes body, Id after, Index* index,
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
        // Older segments hold unspaced Chinese and Japanese as whole runs. The
        // same pieces come out of a run now as from its text, so convert here.
        // Runs and plain words can share a piece: gather those before publishing.
        std::map<std::string, std::map<Id, std::uint64_t>> shared;
        const auto each = [&](auto use) {
            for (Decoder in = input; !in.bytes.empty();) {
                auto word = in.text();
                if (word.empty()) corrupt();
                use(word, in);
            }
        };
        const auto postings = [&](Decoder& in, auto use) {
            Id last = after;
            while (auto id = in.small()) {
                if (id <= last || id > through) corrupt();
                last = id;
                const auto tf = in.small();
                if (!tf) corrupt();
                use(id, tf);
            }
        };
        const auto whole = [](const std::string& word) {
            std::map<std::string, Id> parts;
            if (std::any_of(word.begin(), word.end(), [](char c) { return static_cast<unsigned char>(c) >= 0xe3; }))
                pieces(word, [&](std::string&& piece) { ++parts[std::move(piece)]; });
            if (parts.size() == 1 && parts.begin()->first == word) parts.clear();
            return parts;
        };
        each([&](const std::string& word, Decoder& in) {
            const auto parts = whole(word);
            postings(in, [&](Id id, Id tf) {
                for (const auto& [piece, times] : parts) shared[piece][id] += std::uint64_t{tf} * times;
            });
        });
        each([&](const std::string& word, Decoder& in) {
            const bool split = !whole(word).empty();
            const auto gathered = shared.find(word);
            postings(in, [&](Id id, Id tf) {
                if (split) return;
                if (gathered != shared.end()) gathered->second[id] += tf;
                else index->restore_term(word, id, tf);
            });
        });
        for (const auto& [piece, list] : shared)
            for (const auto& [id, tf] : list) {
                if (tf > UINT32_MAX) corrupt();
                index->restore_term(piece, id, static_cast<Id>(tf));
            }
    }
    return through;
}
} // namespace teresis::agent
