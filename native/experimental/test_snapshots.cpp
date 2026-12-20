#include "snapshots.h"
#include <cassert>
#include <random>
#include <set>

using teresis::experimental::Index;
using Members = std::set<Index::Doc>;

// Reference reads every visible document, without using the inverted index.
using Doc = std::vector<unsigned>;
static std::vector<Index::Hit> reference(const std::vector<Doc>& docs, const Members& live, const Doc& query) {
    std::vector<Index::Hit> result;
    double length = 0;
    for (auto id : live) length += docs[id].size();
    if (length == 0) return {};
    const double avg = length / live.size();
    for (auto id : live) {
        double score = 0;
        std::set<unsigned> seen;
        for (auto term : query) {
            if (!seen.insert(term).second) continue;
            const auto tf = std::count(docs[id].begin(), docs[id].end(), term);
            if (!tf) continue;
            double df = 0;
            for (auto j : live) df += std::count(docs[j].begin(), docs[j].end(), term) != 0;
            const double idf = std::log((live.size() - df + 0.5) / (df + 0.5));
            score += (idf <= 0 ? 1e-6 : idf) * ((tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * docs[id].size() / avg)));
        }
        if (score > 0) result.emplace_back(id, score);
    }
    std::sort(result.begin(), result.end(), [](auto a, auto b) {
        return a.second == b.second ? a.first < b.first : a.second > b.second;
    });
    return result;
}

static std::string text(const Doc& doc) {
    std::string result;
    for (auto term : doc) result += " t" + std::to_string(term);
    return result;
}

int main() {
    Index index;
    assert(index.search(0, "none", 5).empty());
    std::mt19937 rng(8001);
    auto generate = [&](unsigned n) {
        Doc doc;
        while (n--) doc.push_back(rng() % 30);
        return doc;
    };
    std::vector<Doc> docs(1);
    std::vector<Members> views(1);
    for (unsigned step = 0; step < 1200; ++step) {
        docs.push_back(generate(rng() % 20));
        const auto id = index.append(text(docs.back()));
        assert(id == docs.size() - 1);
        const auto parent = rng() % 5 ? views.size() - 1 : rng() % views.size();
        auto live = views[parent];
        std::vector<Index::Doc> remove, add;
        for (int j = 0; j < 4; ++j) {
            const Index::Doc candidate = 1 + rng() % id;
            if (live.insert(candidate).second) add.push_back(candidate);
        }
        for (auto prior : views[parent]) {
            if (rng() % 15 == 0) {
                live.erase(prior);
                remove.push_back(prior);
            }
        }
        const auto snap = index.fork(parent, remove, add);
        assert(snap == views.size());
        views.push_back(live);
        for (auto view : {snap, rng() % views.size()}) {
            auto query = generate(rng() % 12);
            auto k = rng() % 20;
            auto expected = reference(docs, views[view], query);
            expected.resize(std::min<std::size_t>(k, expected.size()));
            assert(index.search(view, text(query), k) == expected);
            const std::vector<std::string> forms{"unknown", "t0", "t29"};
            for (auto candidate : {id, id / 2, id + 1}) {
                const bool visible = views[view].contains(candidate);
                assert(index.matches(view, candidate, forms) ==
                       (visible && std::any_of(docs[candidate].begin(), docs[candidate].end(),
                                               [](unsigned t) { return t == 0 || t == 29; })));
            }
        }
    }

    Index edge;
    const std::vector<Index::Doc> one{edge.append("A_a")}, two{edge.append("a a")};
    auto v = edge.fork(0, {}, one);
    auto pair = edge.fork(v, {}, two);
    assert(edge.search(pair, "A!", 1).at(0).first == 1);
    assert(edge.search(v, "a", 5) == edge.search(v, "a a", 5));
    try {
        edge.fork(pair, {}, one);
        assert(false);
    } catch (const std::invalid_argument&) {}
    try {
        edge.fork(v, one, std::vector<Index::Doc>{3});
        assert(false);
    } catch (const std::out_of_range&) {}
    assert(edge.search(v, "a", 5).size() == 1);
    assert(edge.fork(v, one, {}) == pair + 1);

    // Count a matching document only once across spelling variants, even
    // after a sparse fork jumps over a whole bitmap page.
    Index variants;
    const std::vector<std::string> forms{"read", "reading"};
    std::vector<std::uint64_t> scratch;
    std::vector<Index::Doc> first{variants.append("read reading read")};
    auto base = variants.fork(0, {}, first);
    for (int i = 0; i < 4096; ++i) variants.append("reading");
    std::vector<Index::Doc> last{variants.append("read")};
    auto both = variants.fork(base, {}, last);
    auto single = variants.fork(both, first, {});
    assert(variants.document_count(both, forms, scratch) == 2);
    assert(variants.document_count(single, forms, scratch) == 1);
    assert(variants.document_count(base, forms, scratch) == 1);
    assert(variants.document_count(single, std::span(forms).last(1), scratch) == 0);
    assert(variants.document_count(0, forms, scratch) == 0);
}
