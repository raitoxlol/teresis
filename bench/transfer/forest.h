#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <numeric>
#include <random>
#include <stdexcept>
#include <vector>

namespace teresis::agent::transfer {
// Each structural property has at most 32 possible values. A branch
// asks which side of a learned partition this property's value falls on.
template<std::size_t dimensions>
class Tree {
public:
    using Row = std::array<std::uint8_t, dimensions>;
    struct Case { Row row; bool chosen; };
    static constexpr std::uint32_t unit = 65536;

    std::size_t bytes() const { return nodes.size()*sizeof(Node); }
    std::uint32_t vote(const Row& row) const {
        std::uint32_t i = 0;
        while (nodes[i].right) {
            const auto& branch = nodes[i];
            i = (branch.value >> row[branch.column]) & 1 ? i+1 : branch.right;
        }
        return nodes[i].value;
    }

    // Sample the same number of rows per tree. No floating point
    // thresholds survive induction. Leaves vote by observed frequency.
    void build(const std::vector<Case>& data, unsigned seed) {
        if (data.empty()) throw std::invalid_argument("no examples");
        std::mt19937 rng(seed);
        std::vector<std::uint32_t> indices(std::min<std::size_t>(data.size(), 1u<<18));
        for (auto& i : indices) i = rng()%data.size();
        nodes.clear();
        split(data, indices.begin(), indices.end(), 0, rng);
        nodes.shrink_to_fit();
    }
private:
    struct Node {
        std::uint32_t value, right = 0, column = 0;
    };
    struct Count {
        unsigned yes = 0, seen = 0;
        void add(bool correct) { yes += correct; ++seen; }
    };
    using Iter = std::vector<std::uint32_t>::iterator;
    std::vector<Node> nodes;

    void split(const std::vector<Case>& data, Iter first, Iter last, unsigned depth, std::mt19937& rng) {
        Count total;
        for (auto i = first; i != last; ++i) total.add(data[*i].chosen);
        auto index = nodes.size();
        nodes.push_back({std::uint32_t(std::uint64_t(unit)*total.yes/total.seen)});
        constexpr unsigned leaf = 8;
        if (depth >= 18 || total.seen < 2*leaf || !total.yes || total.yes == total.seen) return;
        std::array<unsigned, dimensions> order;
        std::iota(order.begin(), order.end(), 0u);
        auto sample = std::size_t(std::sqrt(dimensions));
        double best = 0;
        unsigned column = 0, mask = 0;
        for (std::size_t trial = 0; trial < sample; ++trial) {
            std::swap(order[trial], order[trial + rng()%(dimensions-trial)]);
            const auto feature = order[trial];
            std::array<Count, 32> bins{};
            for (auto i = first; i != last; ++i) {
                const auto& item = data[*i];
                bins[item.row[feature]].add(item.chosen);
            }
            // Group categories with similar empirical rates. Their
            // numeric IDs have no ordinal meaning. Maximize the decrease
            // in binary Gini impurity, up to a constant per parent.
            std::array<unsigned, 32> used;
            unsigned n = 0;
            for (unsigned k = 0; k < bins.size(); ++k)
                if (bins[k].seen) used[n++] = k;
            std::sort(used.begin(), used.begin()+n, [&](auto a, auto b) {
                auto l = std::uint64_t(bins[a].yes)*bins[b].seen;
                auto r = std::uint64_t(bins[b].yes)*bins[a].seen;
                return l == r ? a < b : l < r;
            });
            unsigned count = 0, correct = 0, left = 0;
            for (unsigned i = 0; i+1 < n; ++i) {
                const auto k = used[i];
                count += bins[k].seen;
                correct += bins[k].yes;
                left |= 1u << k;
                auto right = total.seen-count;
                if (count < leaf || right < leaf) continue;
                double difference = double(count)*total.yes - double(total.seen)*correct;
                double gain = difference*difference/(double(count)*right);
                if (gain > best) {
                    best = gain;
                    column = feature;
                    // Route unseen categories toward the larger sample.
                    mask = left;
                    if (count > right)
                        for (unsigned j = 0; j < bins.size(); ++j)
                            if (!bins[j].seen) mask |= 1u << j;
                }
            }
        }
        if (!mask) return;
        // Partition with fixed traversal order to reproduce across STL implementations.
        auto cut = first;
        for (auto i = first; i != last; ++i)
            if ((mask >> data[*i].row[column]) & 1) std::iter_swap(cut++, i);
        nodes[index] = {mask, 0, column};
        split(data, first, cut, depth+1, rng);
        nodes[index].right = nodes.size();
        split(data, cut, last, depth+1, rng);
    }
};
} // namespace teresis::agent::transfer
