#pragma once

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>
#include <limits>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace teresis::experimental {

// Rebuildable term index. The caller owns immutable document bodies and the
// mapping from keys to versions. One-based document IDs, snapshot 0 is empty.
// Publish changes by forking any snapshot. Concurrent const reads are safe
// in the absence of a writer.
class Index {
public:
    using Doc = std::uint32_t;
    using Snapshot = std::size_t;
    using Hit = std::pair<Doc, double>;

    std::size_t size() const { return lengths_.size() - 1; }

    Doc append(std::string_view text) {
        if (size() == std::numeric_limits<Doc>::max() || text.size() > std::numeric_limits<Doc>::max())
            throw std::length_error("document limit exceeded");
        const auto id = static_cast<Doc>(size() + 1);
        Doc length = 0;
        ++epoch_;
        // Allocate all new capacity before publishing postings. An allocation
        // failure can leave empty terms but cannot consume the next ID.
        std::vector<List*> touched;
        tokens(text, [&](const std::string& word) {
            auto& list = terms_[word];
            if (list.epoch != epoch_) {
                touched.push_back(&list);
                list.epoch = epoch_;
                list.pending_tf = 0;
            }
            ++list.pending_tf;
            ++length;
        });
        for (auto* list : touched) list->prepare(id);
        lengths_.push_back(length);
        for (auto* list : touched) list->publish(id);
        return id;
    }

    Snapshot fork(Snapshot parent, std::span<const Doc> remove, std::span<const Doc> add) {
        auto next = views_.at(parent);
        auto edit = [&](Doc id, bool inserting) {
            if (!id || id > size()) throw std::out_of_range("unknown document");
            const auto block = id / 64;
            const auto bit = std::uint64_t{1} << (id % 64);
            if (block >= next.words.size()) next.words.resize(block + 1);
            if (bool(next.words[block] & bit) == inserting)
                throw std::invalid_argument("invalid membership change");
            next.words[block] ^= bit;
            if (inserting) {
                ++next.count;
                next.length += lengths_[id];
            } else {
                --next.count;
                next.length -= lengths_[id];
            }
        };
        for (Doc id : remove) edit(id, false);
        for (Doc id : add) edit(id, true);
        views_.push_back(std::move(next));
        return views_.size() - 1;
    }

    std::vector<Hit> search(Snapshot snapshot, std::string_view query, std::size_t k) const {
        const auto& view = views_.at(snapshot);
        if (!k || !view.length) return {};
        const double avg = static_cast<double>(view.length) / view.count;
        std::unordered_set<const List*> seen;
        std::vector<double> scores(view.words.size() * 64);
        std::vector<Doc> touched;
        tokens(query, [&](const std::string& word) {
            auto it = terms_.find(word);
            if (it == terms_.end() || !seen.insert(&it->second).second) return;
            const auto& list = it->second;
            // Both corpus statistics AND scoring see only this branch.
            std::uint64_t df = 0;
            for (const Block& b : list.blocks) {
                if (b.index >= view.words.size()) break;
                df += std::popcount(b.mask & view.words[b.index]);
            }
            if (!df) return;
            double idf = std::log((view.count - df + 0.5) / (df + 0.5));
            if (idf <= 0) idf = 1e-6;
            for (const Block& b : list.blocks) {
                if (b.index >= view.words.size()) break;
                auto matching = b.mask & view.words[b.index];
                while (matching) {
                    const auto id = b.index * 64 + std::countr_zero(matching);
                    const auto lower = (matching & -matching) - 1;
                    const double tf = list.frequency[b.first + std::popcount(b.mask & lower)];
                    if (!scores[id]) touched.push_back(id);
                    scores[id] += idf * ((tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * lengths_[id] / avg)));
                    matching &= matching - 1;
                }
            }
        });
        k = std::min(k, touched.size());
        std::partial_sort(touched.begin(), touched.begin() + k, touched.end(), [&](Doc a, Doc b) {
            return scores[a] != scores[b] ? scores[a] > scores[b] : a < b;
        });
        std::vector<Hit> hits;
        hits.reserve(k);
        for (std::size_t i = 0; i < k; ++i) hits.emplace_back(touched[i], scores[touched[i]]);
        return hits;
    }

private:
    struct View {
        std::vector<std::uint64_t> words;
        std::uint64_t length = 0;
        Doc count = 0;
    };
    // Nonempty 64-document blocks, in ID order. Frequencies are packed in
    // bit order. Rank within the block gives a direct offset even after edits.
    struct Block {
        std::uint64_t mask;
        Doc index, first;
    };
    struct List {
        std::vector<Block> blocks;
        std::vector<Doc> frequency;
        Doc pending_tf = 0;
        std::uint64_t epoch = 0;

        bool new_block(Doc id) const { return blocks.empty() || blocks.back().index != id / 64; }
        void prepare(Doc id) {
            if (new_block(id) && blocks.size() == blocks.capacity()) blocks.reserve(2 * blocks.size() + 1);
            if (frequency.size() == frequency.capacity()) frequency.reserve(2 * frequency.size() + 1);
        }
        void publish(Doc id) {
            if (new_block(id)) blocks.push_back({0, id / 64, static_cast<Doc>(frequency.size())});
            blocks.back().mask |= std::uint64_t{1} << (id % 64);
            frequency.push_back(pending_tf);
        }
    };

    template <class Emit>
    static void tokens(std::string_view text, Emit emit) {
        std::string word;
        for (unsigned char c : text) {
            if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
            if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
                word.push_back(static_cast<char>(c));
            } else if (!word.empty()) {
                emit(word);
                word.clear();
            }
        }
        if (!word.empty()) emit(word);
    }

    std::vector<Doc> lengths_{0};
    std::vector<View> views_{1};
    std::unordered_map<std::string, List> terms_;
    std::uint64_t epoch_ = 0;
};

} // namespace teresis::experimental
