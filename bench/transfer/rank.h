#pragma once
#include "features.h"
#include "forest.h"
#include <tuple>

namespace teresis::agent::transfer {
struct Prediction {
    Id id = 0;
    std::size_t offset = 0;
    std::string text;
    bool tie = false;
    unsigned points = 0, runner_up = 0;
};

template<class Features>
class Votes {
    using Rule = Tree<std::tuple_size_v<Features>>;
    std::vector<typename Rule::Case> rows_;
    std::vector<Rule> trees_;
    std::size_t marked_ = 0;
public:
    void note(const Features& x, bool chosen) {
        rows_.push_back({x, chosen});
        marked_ += chosen;
    }
    std::size_t rows() const { return rows_.size(); }
    bool ready() const { return !trees_.empty(); }
    std::size_t bytes() const {
        std::size_t total = 0;
        for (const auto& tree : trees_) total += tree.bytes();
        return total;
    }
    void fit(unsigned seed) {
        if (ready() || !marked_) throw std::logic_error("need fresh positive examples");
        std::vector<Rule> trees(32);
        for (unsigned i = 0; i < trees.size(); ++i) trees[i].build(rows_, seed+i);
        trees_ = std::move(trees);
        rows_.clear();
        rows_.shrink_to_fit();
    }
    unsigned score(const Features& x) const {
        unsigned points = 0;
        for (const auto& tree : trees_) points += tree.vote(x);
        return points;
    }
};

struct Rival {
    unsigned score;
    Location place;
    Row row;
    bool operator<(const Rival& b) const {
        return score > b.score;
    }
};

// Compare the best boundaries, including near misses such as "York"
// vs "New York". Neither a word nor a source ID is a split feature.
inline auto contest(const Rival& x, std::span<const Rival> options) {
    unsigned duplicate = 0, elsewhere = 0, inside = 0, outside = 0, before = 0, after = 0;
    unsigned better = 0, equal = 0, alternative = 0;
    auto& p = x.place;
    const auto end = p.offset+p.text.size();
    for (const auto& y : options) {
        if (&x == &y) continue;
        better += y.score > x.score;
        equal += y.score == x.score;
        if (p.text == y.place.text) { ++duplicate; continue; }
        alternative = std::max(alternative, y.score);
        if (p.id != y.place.id) { ++elsewhere; continue; }
        auto finish = y.place.offset + y.place.text.size();
        inside += p.offset <= y.place.offset && end >= finish;
        outside += p.offset >= y.place.offset && end <= finish;
        before += finish <= p.offset;
        after += y.place.offset >= end;
    }
    auto extra = pack(x.score>>16, (options.front().score-x.score)>>13, alternative>>16,
                      duplicate, elsewhere, inside, outside, before, after, better, equal);
    std::array<std::uint8_t, std::tuple_size_v<Row>+std::tuple_size_v<decltype(extra)>> row;
    auto next = std::copy(x.row.begin(), x.row.end(), row.begin());
    std::copy(extra.begin(), extra.end(), next);
    return row;
}

class Ranker {
    Votes<Row> first_;
    Votes<decltype(contest(std::declval<Rival>(), {}))> last_;
    std::mt19937 sample_{318511};

    std::vector<Rival> shortlist(Text q, std::span<const Passage> hits) const {
        std::vector<Rival> ranked;
        constexpr auto limit = 16;
        ranked.reserve(limit+2);
        positions(q, hits, [&](Location p, const Row& row) {
            Rival x{first_.score(row), p, row};
            if (ranked.size() > limit && !(x < ranked.back())) return;
            ranked.insert(std::lower_bound(ranked.begin(), ranked.end(), x), x);
            if (ranked.size() > limit+1) ranked.pop_back();
        });
        // If the boundary splits a tie, exclude the entire score group.
        // Otherwise the order of equal records could decide how many
        // neighbors support one answer over another.
        if (ranked.size() > limit) {
            const auto excluded = ranked.back().score;
            while (!ranked.empty() && ranked.back().score == excluded) ranked.pop_back();
        }
        return ranked;
    }

public:
    bool note(Text question, const Passage& passage, std::size_t offset, std::size_t length) {
        if (ready()) throw std::logic_error("ranker already fit");
        if (offset > passage.text.size() || length > passage.text.size()-offset)
            throw std::invalid_argument("wrong reference position");
        auto matches = [&](Location p) { return p.offset == offset && p.text.size() == length; };
        if (first_.ready()) {
            const auto options = shortlist(question, std::span(&passage, 1));
            bool found = false;
            for (const auto& option : options) {
                const bool chosen = matches(option.place);
                last_.note(contest(option, options), chosen);
                found |= chosen;
            }
            return found;
        }
        // Uniform distractors from the full field and from overlapping
        // phrases. Learn the second comparison on separate articles.
        std::array<Row, 24> any;
        std::array<Row, 8> near;
        std::size_t all = 0, similar = 0;
        std::optional<Row> correct;
        auto sample = [&](auto& pool, std::size_t& seen, const Row& row) {
            ++seen;
            auto slot = seen <= pool.size() ? seen-1 : sample_()%seen;
            if (slot < pool.size()) pool[slot] = row;
        };
        positions(question, std::span(&passage, 1), [&](Location place, const Row& row) {
            if (matches(place)) correct = row;
            else {
                sample(any, all, row);
                if (length && place.offset < offset+length && place.offset+place.text.size() > offset)
                    sample(near, similar, row);
            }
        });
        if (length && !correct) return false;
        if (correct) first_.note(*correct, true);
        for (std::size_t i = 0; i < std::min(all, any.size()); ++i) first_.note(any[i], false);
        for (std::size_t i = 0; i < std::min(similar, near.size()); ++i) first_.note(near[i], false);
        return correct.has_value();
    }
    std::size_t rows() const { return first_.rows()+last_.rows(); }
    std::size_t bytes() const { return first_.bytes()+last_.bytes(); }
    bool ready() const { return last_.ready(); }
    void fit() {
        if (!first_.ready()) first_.fit(731689);
        else last_.fit(605203);
    }
    Prediction predict(Text q, std::span<const Passage> hits) const {
        if (!ready()) throw std::logic_error("fit before reading");
        Prediction out;
        const auto options = shortlist(q, hits);
        for (const auto& option : options) {
            auto& p = option.place;
            auto points = last_.score(contest(option, options));
            if (!out.id || points > out.points) {
                if (p.text != out.text) out.runner_up = out.points;
                out.id = p.id;
                out.offset = p.offset;
                out.text = p.text;
                out.points = points;
                out.tie = false;
            } else {
                if (p.text != out.text) {
                    out.runner_up = std::max(points, out.runner_up);
                    out.tie |= points == out.points;
                }
                if (points == out.points && std::tie(p.id, p.offset) < std::tie(out.id, out.offset)) {
                    out.id = p.id;
                    out.offset = p.offset;
                    out.text = p.text;
                }
            }
        }
        return out;
    }
};
} // namespace teresis::agent::transfer
