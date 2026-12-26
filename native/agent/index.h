#pragma once
#include "image.h"

#include <algorithm>
#include <set>
#include <unordered_map>

namespace teresis::agent {
std::vector<std::string> tokenize(std::string_view text);
// The indexed pieces of one scanned word: itself, or pairs for Chinese and Japanese.
void pieces(std::string word, const std::function<void(std::string&&)>& emit);
// How many of those pieces are Chinese or Japanese.
std::size_t unspaced_pieces(std::string_view text);
std::string stem(const std::string& word);

// Visibility of one branch. Pages are shared until edited, so a fork or an
// older view copies the directory and only the pages that differ.
struct View {
    std::vector<std::shared_ptr<Page>> pages;
    std::size_t words = 0;
    std::uint64_t length = 0;
    Id count = 0;

    std::uint64_t word(std::size_t i) const {
        const auto& page = pages[i / 32];
        return page ? (*page)[i % 32] : 0;
    }
    bool contains(Id id) const { return id / 64 < words && ((word(id / 64) >> (id % 64)) & 1); }
    void set(Id id, bool inserting, Id tokens) {
        const std::size_t at = id / 64;
        words = std::max(words, at + 1);
        if (pages.size() <= at / 32) pages.resize(at / 32 + 1);
        auto& page = pages[at / 32];
        if (!page) page = std::make_shared<Page>();
        else if (page.use_count() > 1) page = std::make_shared<Page>(*page);
        auto& value = (*page)[at % 32];
        const auto bit = std::uint64_t{1} << (id % 64);
        if (bool(value & bit) == inserting) throw std::invalid_argument("invalid membership change");
        value ^= bit;
        if (inserting) { ++count; length += tokens; }
        else { --count; length -= tokens; }
    }
};

// Term postings: image rows plus the documents appended since. Statistics
// and scores always see one view. The caller owns document bodies.
class Index {
public:
    using Hit = std::pair<Id, double>;
    struct Tail {
        std::vector<Block> blocks;
        std::vector<Id> frequency;
        Id pending = 0;
        std::uint64_t epoch = 0;
        void publish(Id id, Id tf) {
            if (blocks.empty() || blocks.back().index != id / 64)
                blocks.push_back({0, id / 64, static_cast<Id>(frequency.size())});
            blocks.back().mask |= std::uint64_t{1} << (id % 64);
            frequency.push_back(tf);
        }
    };
    struct Term {
        std::span<const Block> base;
        const std::uint8_t* narrow = nullptr;
        const Id* wide = nullptr;
        const Tail* tail = nullptr;
        bool empty() const { return base.empty() && !tail; }
    };
    using Terms = std::vector<Term>;

private:
    std::shared_ptr<const Image> image_;
    std::unordered_map<std::string, Tail> tails_;
    std::unordered_map<std::string, std::vector<std::string>> forms_;
    std::uint64_t epoch_ = 0;

    const TermRow* row(Bytes word) const {
        return image_ ? image_->find<TermRow>(Part::terms, Part::term_slots, hash(word),
                                              [&](const TermRow& t) { return image_->text(t.word) == word; }) : nullptr;
    }
    Term base(const TermRow& t) const {
        Term out;
        out.base = image_->rows<Block>(Part::blocks, t.blocks, t.block_count);
        std::size_t n = 0;
        if (t.block_count) n = out.base.back().first + std::popcount(out.base.back().mask);
        if (t.wide) out.wide = image_->rows<Id>(Part::wide, t.frequency, n).data();
        else out.narrow = image_->rows<std::uint8_t>(Part::narrow, t.frequency, n).data();
        return out;
    }
    Tail& tail(const std::string& word) {
        auto [it, added] = tails_.try_emplace(word);
        // One spelling belongs to one stem forever. Register it once.
        if (added && !row(word)) forms_[stem(word)].push_back(word);
        return it->second;
    }

public:
    Layered<Id> lengths; // One-based. Slot zero is unused.
    Index() { lengths.push_back(0); }
    void attach(std::shared_ptr<const Image> image) {
        image_ = std::move(image);
        lengths = {image_->rows<Id>(Part::lengths), {}};
        if (lengths.empty()) corrupt();
    }
    void ready() const {
        if (image_) image_->check({Part::blocks, Part::narrow, Part::wide});
    }
    std::size_t size() const { return lengths.size() - 1; }

    Id append(std::string_view text) {
        if (text.size() > UINT32_MAX) throw std::length_error("document limit exceeded");
        const auto id = static_cast<Id>(size() + 1);
        Id length = 0;
        ++epoch_;
        std::vector<Tail*> touched;
        for (const auto& word : tokenize(text)) {
            auto& list = tail(word);
            if (list.epoch != epoch_) {
                touched.push_back(&list);
                list.epoch = epoch_;
                list.pending = 0;
            }
            ++list.pending;
            ++length;
        }
        lengths.push_back(length);
        for (auto* list : touched) list->publish(id, list->pending);
        return id;
    }
    void restore_range(Id through) { lengths.tail.resize(through + 1 - lengths.base.size()); }
    void restore_term(const std::string& word, Id id, Id tf) {
        auto& list = tail(word);
        if (!list.blocks.empty()) {
            const auto& last = list.blocks.back();
            if (id <= last.index * 64 + 63 - std::countl_zero(last.mask)) throw std::runtime_error("unordered checkpoint");
        }
        auto& length = lengths.tail.at(id - lengths.base.size());
        if (!tf || length > UINT32_MAX - tf) throw std::runtime_error("invalid frequency");
        length += tf;
        list.publish(id, tf);
    }

    Term find(const std::string& word) const {
        Term out;
        if (const auto* t = row(word)) out = base(*t);
        if (auto it = tails_.find(word); it != tails_.end() && !it->second.blocks.empty()) out.tail = &it->second;
        return out;
    }
    Terms spellings(const std::string& stem) const {
        Terms out;
        if (image_) {
            const auto* f = image_->find<FormRow>(Part::forms, Part::form_slots, hash(stem),
                [&](const FormRow& r) { return image_->text(r.stem) == stem; });
            if (f) for (Id t : image_->rows<Id>(Part::form_terms, f->first, f->count)) {
                const auto& r = image_->rows<TermRow>(Part::terms, t, 1)[0];
                out.push_back(base(r));
                if (tails_.empty()) continue;
                auto it = tails_.find(std::string(image_->text(r.word)));
                if (it != tails_.end() && !it->second.blocks.empty()) out.back().tail = &it->second;
            }
        }
        if (auto it = forms_.find(stem); it != forms_.end())
            for (const auto& word : it->second)
                if (auto t = find(word); !t.empty()) out.push_back(t);
        return out;
    }

    // A posting can span the mapped base and the live tail.
    static bool matches(const View& view, Id id, const Terms& terms) {
        if (!view.contains(id)) return false;
        const auto block = id / 64;
        const auto bit = std::uint64_t{1} << (id % 64);
        const auto has = [&](std::span<const Block> blocks) {
            auto it = std::lower_bound(blocks.begin(), blocks.end(), block,
                                       [](const Block& b, Id n) { return b.index < n; });
            return it != blocks.end() && it->index == block && (it->mask & bit);
        };
        for (const auto& term : terms)
            if (has(term.base) || (term.tail && has(term.tail->blocks))) return true;
        return false;
    }

    template<class Emit> static void visit(const View& view, const Term& term, Emit emit) {
        auto walk = [&](std::span<const Block> blocks, const auto* frequency) {
            for (const auto& b : blocks) {
                if (b.index >= view.words) break;
                auto live = b.mask & view.word(b.index);
                while (live) {
                    const auto lower = (live & -live) - 1;
                    emit(static_cast<Id>(b.index * 64 + std::countr_zero(live)),
                         static_cast<Id>(frequency[b.first + std::popcount(b.mask & lower)]));
                    live &= live - 1;
                }
            }
        };
        if (term.wide) walk(term.base, term.wide);
        else walk(term.base, term.narrow);
        if (term.tail) walk(term.tail->blocks, term.tail->frequency.data());
    }
    // A stem may have several spellings in one record. Count the union of
    // their visible masks without decoding frequencies or building hits.
    static std::size_t document_count(const View& view, const Terms& terms, std::vector<std::uint64_t>& scratch) {
        std::size_t count = 0;
        const bool merge = terms.size() > 1;
        if (merge) scratch.assign(view.words, 0);
        for (const auto& term : terms) {
            auto walk = [&](std::span<const Block> blocks) {
                for (const auto& b : blocks) {
                    if (b.index >= view.words) break;
                    const auto live = b.mask & view.word(b.index);
                    if (merge) scratch[b.index] |= live;
                    else count += std::popcount(live);
                }
            };
            walk(term.base);
            if (term.tail) walk(term.tail->blocks);
        }
        if (merge) for (auto word : scratch) count += std::popcount(word);
        return count;
    }

    std::vector<Hit> search(const View& view, std::string_view query, std::size_t k) const {
        if (!k || !view.length) return {};
        const double avg = static_cast<double>(view.length) / view.count;
        std::set<std::string> seen;
        struct Match { Term term; double idf; std::size_t df; };
        std::vector<Match> matches;
        std::vector<std::uint64_t> scratch;
        for (const auto& word : tokenize(query)) {
            if (!seen.insert(word).second) continue;
            const Terms term{find(word)};
            const auto df = document_count(view, term, scratch);
            if (!df) continue;
            double idf = std::log((view.count - df + 0.5) / (df + 0.5));
            if (idf <= 0) idf = 1e-6;
            matches.push_back({term[0], idf, df});
        }
        if (matches.empty()) return {};
        auto score = [&](Id id, double tf, double idf) {
            return idf * ((tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * lengths[id] / avg)));
        };
        std::vector<Hit> hits;
        auto keep_best = [&] {
            k = std::min(k, hits.size());
            std::partial_sort(hits.begin(), hits.begin() + k, hits.end(), [](const Hit& a, const Hit& b) {
                return a.second != b.second ? a.second > b.second : a.first < b.first;
            });
            hits.resize(k);
        };
        // If enough records match a selective word, common words alone
        // may be unable to reach the top k. Keep the original view's IDF
        // and average length, and add scores in the original query order.
        if (matches.size() > 1) {
            const auto& seed = *std::min_element(matches.begin(), matches.end(),
                [](const Match& a, const Match& b) { return a.df < b.df; });
            double ceiling = 0;
            for (const auto& m : matches)
                if (&m != &seed) ceiling += 2.21 * m.idf; // BM25 saturates at 2.2
            if (seed.df >= k && seed.df <= view.count / 16 && seed.idf > ceiling) {
                View candidates;
                hits.reserve(seed.df);
                std::size_t winners = 0;
                visit(view, seed.term, [&](Id id, double tf) {
                    candidates.set(id, true, lengths[id]);
                    hits.emplace_back(id, 0);
                    winners += score(id, tf, seed.idf) > ceiling;
                });
                if (winners >= k) {
                    for (const auto& m : matches) {
                        // Both the mapped postings and their appended tail
                        // visit visible IDs in increasing order.
                        auto next = hits.begin();
                        visit(candidates, m.term, [&](Id id, double tf) {
                            while (next != hits.end() && next->first < id) ++next;
                            if (next == hits.end() || next->first != id) corrupt();
                            next->second += score(id, tf, m.idf);
                        });
                    }
                    keep_best();
                    return hits;
                }
                hits.clear();
            }
        }
        // A single term visits each document once. Keep its hits directly
        // when they take less space than the per-document score array.
        if (matches.size() == 1 && matches.front().df * sizeof(Hit) < view.words * 64 * sizeof(double)) {
            const auto& [term, idf, df] = matches.front();
            hits.reserve(df);
            visit(view, term, [&](Id id, double tf) {
                hits.emplace_back(id, score(id, tf, idf));
            });
            keep_best();
            return hits;
        }
        std::vector<double> scores(view.words * 64);
        std::vector<Id> touched;
        for (const auto& match : matches) {
            visit(view, match.term, [&](Id id, double tf) {
                if (!scores[id]) touched.push_back(id);
                scores[id] += score(id, tf, match.idf);
            });
        }
        k = std::min(k, touched.size());
        std::partial_sort(touched.begin(), touched.begin() + k, touched.end(), [&](Id a, Id b) {
            return scores[a] != scores[b] ? scores[a] > scores[b] : a < b;
        });
        for (std::size_t i = 0; i < k; ++i) hits.emplace_back(touched[i], scores[touched[i]]);
        return hits;
    }

    // Every known word with its postings: image rows first, then new words.
    template<class Emit> void each(Emit emit) const {
        if (image_) for (const auto& r : image_->rows<TermRow>(Part::terms)) {
            const std::string word(image_->text(r.word));
            auto term = base(r);
            if (auto it = tails_.find(word); it != tails_.end() && !it->second.blocks.empty()) term.tail = &it->second;
            emit(word, term);
        }
        for (const auto& [word, list] : tails_)
            if (!list.blocks.empty() && !row(word)) emit(word, Term{{}, nullptr, nullptr, &list});
    }
    template<class Emit> static void all(const Term& term, Emit emit) {
        auto walk = [&](std::span<const Block> blocks, const auto* frequency) {
            for (const auto& b : blocks) {
                auto at = b.first;
                for (auto mask = b.mask; mask; mask &= mask - 1)
                    emit(static_cast<Id>(b.index * 64 + std::countr_zero(mask)), static_cast<Id>(frequency[at++]));
            }
        };
        if (term.wide) walk(term.base, term.wide);
        else walk(term.base, term.narrow);
        if (term.tail) walk(term.tail->blocks, term.tail->frequency.data());
    }

    void save(ImageWriter& out) const {
        ready();
        std::vector<TermRow> rows;
        std::vector<std::string> words;
        std::uint64_t block_total = 0, narrow_total = 0, wide_total = 0;
        std::map<std::string, std::vector<Id>> stems;
        each([&](const std::string& word, const Term& term) {
            TermRow r{out.text(word), block_total, 0, 0, 0};
            Id last = UINT32_MAX;
            std::size_t postings = 0;
            all(term, [&](Id id, Id tf) {
                if (id / 64 != last) { ++r.block_count; last = id / 64; }
                r.wide |= tf > UINT8_MAX;
                ++postings;
            });
            block_total += r.block_count;
            auto& total = r.wide ? wide_total : narrow_total;
            r.frequency = total;
            total += postings;
            stems[stem(word)].push_back(static_cast<Id>(rows.size()));
            rows.push_back(r);
            words.push_back(word);
        });
        out.stream(Part::blocks, [&](auto emit) {
            each([&](const std::string&, const Term& term) {
                Block block{0, 0, 0};
                Id n = 0;
                all(term, [&](Id id, Id) {
                    if (block.mask && block.index != id / 64) { emit(&block, sizeof block); block.mask = 0; }
                    if (!block.mask) block = {0, id / 64, n};
                    block.mask |= std::uint64_t{1} << (id % 64);
                    ++n;
                });
                if (block.mask) emit(&block, sizeof block);
            });
        });
        for (const bool wide : {false, true})
            out.stream(wide ? Part::wide : Part::narrow, [&](auto emit) {
                std::size_t i = 0;
                each([&](const std::string&, const Term& term) {
                    if (bool(rows[i++].wide) != wide) return;
                    all(term, [&](Id, Id tf) {
                        const auto small = static_cast<std::uint8_t>(tf);
                        if (wide) emit(&tf, sizeof tf);
                        else emit(&small, 1);
                    });
                });
            });
        out.put(Part::term_slots, slots(rows.size(), [&](auto i) { return hash(words[i]); }));
        out.put(Part::terms, rows);
        std::vector<FormRow> forms;
        std::vector<Id> members;
        std::vector<std::uint64_t> hashes;
        for (const auto& [name, list] : stems) {
            forms.push_back({out.text(name), members.size(), static_cast<Id>(list.size()), 0});
            members.insert(members.end(), list.begin(), list.end());
            hashes.push_back(hash(name));
        }
        out.put(Part::form_slots, slots(forms.size(), [&](auto i) { return hashes[i]; }));
        out.put(Part::forms, forms);
        out.put(Part::form_terms, members);
        out.stream(Part::lengths, [&](auto emit) { lengths.write(emit); });
    }
};
} // namespace teresis::agent
