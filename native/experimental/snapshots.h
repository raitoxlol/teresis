#pragma once

#include <algorithm>
#include <array>
#include <memory>
#include <bit>
#include <cmath>
#include <cstdint>
#include <limits>
#include <functional>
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

    using NewTerm = std::function<void(const std::string&)>;
    using Tokenizer = std::vector<std::string> (*)(std::string_view);
    Index() = default;
    Index(Tokenizer tokenize, NewTerm notify) : tokenize_(tokenize), notify_(std::move(notify)) {}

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
            auto& list = term(word);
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

    // Checkpoints cover disjoint ranges of immutable document IDs. Views
    // are still reconstructed from transactions, independently of postings.
    template<class Emit>
    void postings(Doc after, Doc through, Emit emit) const {
        for (const auto& [word, list] : terms_) {
            auto it = std::lower_bound(list.blocks.begin(), list.blocks.end(), after / 64,
                                       [](const Block& block, Doc n) { return block.index < n; });
            for (; it != list.blocks.end() && it->index <= through / 64; ++it) {
                auto offset = it->first;
                auto mask = it->mask;
                while (mask) {
                    Doc id = it->index * 64 + std::countr_zero(mask);
                    if (id > after && id <= through) emit(word, id, list.frequency[offset]);
                    ++offset;
                    mask &= mask - 1;
                }
            }
        }
    }

    void restore_range(Doc through) { lengths_.resize(std::size_t(through) + 1); }
    void restore_term(const std::string& word, Doc id, Doc tf) {
        auto& list = term(word);
        if (!list.blocks.empty()) {
            const auto& last = list.blocks.back();
            if (id <= last.index * 64 + 63 - std::countl_zero(last.mask))
                throw std::runtime_error("unordered checkpoint");
        }
        if (!tf || lengths_.at(id) > UINT32_MAX - tf) throw std::runtime_error("invalid frequency");
        lengths_[id] += tf;
        list.pending_tf = tf;
        list.publish(id);
    }

    auto statistics(Snapshot snapshot) const {
        const auto& v = views_.at(snapshot);
        return std::pair{v.count, v.length};
    }
    Doc length(Doc id) const { return lengths_.at(id); }
    template<class Emit>
    void matching(Snapshot snapshot, const std::string& term, Emit emit) const {
        auto it = terms_.find(term);
        if (it != terms_.end()) visit(views_.at(snapshot), it->second, emit);
    }

    // A stem may have several spellings in one record. Count the union
    // of their visible masks without decoding frequencies or building hits.
    std::size_t document_count(Snapshot snapshot, std::span<const std::string> spellings,
                               std::vector<std::uint64_t>& scratch) const {
        const auto& view = views_.at(snapshot);
        if (spellings.empty()) return 0;
        if (spellings.size() > 1) scratch.assign(view.words.size(), 0);
        std::size_t count = 0;
        for (const auto& word : spellings) {
            for (const auto& b : terms_.at(word).blocks) {
                if (b.index >= view.words.size()) break;
                const auto live = b.mask & view.words[b.index];
                if (spellings.size() == 1) count += std::popcount(live);
                else scratch[b.index] |= live;
            }
        }
        if (spellings.size() > 1)
            for (auto word : scratch) count += std::popcount(word);
        return count;
    }

    // Encode successive views as membership deltas during maintenance.
    template<class Emit>
    void difference(Snapshot before, Snapshot after, Emit emit) const {
        const auto& a = views_.at(before).words;
        const auto& b = views_.at(after).words;
        for (std::size_t i = 0; i < std::max(a.size(), b.size()); ++i) {
            const auto old = i < a.size() ? a[i] : 0;
            const auto now = i < b.size() ? b[i] : 0;
            for (auto diff = old ^ now; diff; diff &= diff - 1) {
                const auto bit = std::countr_zero(diff);
                emit(static_cast<Doc>(64 * i + bit), bool((now >> bit) & 1));
            }
        }
    }

    bool contains(Snapshot snapshot, Doc id) const {
        const auto& view = views_.at(snapshot);
        return id / 64 < view.words.size() && ((view.words[id / 64] >> (id % 64)) & 1);
    }

    // Probe a short list of candidates without decoding the full posting
    // list for a common word. A masked record cannot satisfy a term.
    bool matches(Snapshot snapshot, Doc id, std::span<const std::string> spellings) const {
        if (!contains(snapshot, id)) return false;
        const auto block = id / 64;
        const auto bit = std::uint64_t{1} << (id % 64);
        for (const auto& word : spellings) {
            auto term = terms_.find(word);
            if (term == terms_.end()) continue;
            const auto& blocks = term->second.blocks;
            auto it = std::lower_bound(blocks.begin(), blocks.end(), block,
                                       [](const Block& b, Doc n) { return b.index < n; });
            if (it != blocks.end() && it->index == block && (it->mask & bit)) return true;
        }
        return false;
    }

    Snapshot fork(Snapshot parent, std::span<const Doc> remove, std::span<const Doc> add) {
        auto next = views_.at(parent);
        auto edit = [&](Doc id, bool inserting) {
            if (!id || id > size()) throw std::out_of_range("unknown document");
            const auto block = id / 64;
            const auto bit = std::uint64_t{1} << (id % 64);
            auto& word = next.words.edit(block);
            if (bool(word & bit) == inserting)
                throw std::invalid_argument("invalid membership change");
            word ^= bit;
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
            visit(view, list, [&](Doc id, double tf) {
                if (!scores[id]) touched.push_back(id);
                scores[id] += idf * ((tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * lengths_[id] / avg)));
            });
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
    // Copy only the directory and the pages touched by this commit. Sparse
    // branch IDs can skip whole pages without allocating their contents.
    struct Bitmap {
        using Page = std::array<std::uint64_t, 32>;
        std::vector<std::shared_ptr<Page>> pages;
        std::size_t length = 0;

        std::size_t size() const { return length; }
        std::uint64_t operator[](std::size_t i) const {
            const auto& page = pages[i / 32];
            return page ? (*page)[i % 32] : 0;
        }
        std::uint64_t& edit(std::size_t i) {
            length = std::max(length, i + 1);
            if (pages.size() <= i / 32) pages.resize(i / 32 + 1);
            auto& page = pages[i / 32];
            if (!page) page = std::make_shared<Page>();
            else if (page.use_count() > 1) page = std::make_shared<Page>(*page);
            return (*page)[i % 32];
        }
    };
    struct View {
        Bitmap words;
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
    static void visit(const View& view, const List& list, Emit emit) {
        for (const Block& b : list.blocks) {
            if (b.index >= view.words.size()) break;
            auto matching = b.mask & view.words[b.index];
            while (matching) {
                const auto id = b.index * 64 + std::countr_zero(matching);
                const auto lower = (matching & -matching) - 1;
                emit(id, list.frequency[b.first + std::popcount(b.mask & lower)]);
                matching &= matching - 1;
            }
        }
    }

    List& term(const std::string& word) {
        auto [it, inserted] = terms_.try_emplace(word);
        if (inserted && notify_) notify_(it->first);
        return it->second;
    }

    template <class Emit>
    void tokens(std::string_view text, Emit emit) const {
        if (tokenize_) {
            for (const auto& word : tokenize_(text)) emit(word);
            return;
        }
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

    Tokenizer tokenize_ = nullptr;
    NewTerm notify_ = nullptr;
    std::vector<Doc> lengths_{0};
    std::vector<View> views_{1};
    std::unordered_map<std::string, List> terms_;
    std::uint64_t epoch_ = 0;
};

} // namespace teresis::experimental
