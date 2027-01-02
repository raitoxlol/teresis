#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include "shared.h"

// A small matcher for the subset of Python's `re` the safety rules use. It picks
// the same match Python picks, but visits each (step, position) pair at most
// once per search, so no input can make it backtrack forever. A step outside
// the subset throws when the rule is compiled, never while text is checked.
namespace teresis::agent {
template <std::size_t N>
bool within(const shared::Range (&table)[N], char32_t c) {
    const auto at = std::upper_bound(std::begin(table), std::end(table), c,
                                     [](char32_t x, const shared::Range& r) { return x < r.first; });
    return at != std::begin(table) && c <= std::prev(at)->last;
}
inline bool is_space(char32_t c) { return within(shared::space, c); }
inline bool is_alnum(char32_t c) { return within(shared::alphanumeric, c); }
inline bool is_word(char32_t c) { return c == '_' || is_alnum(c); }

class Pattern {
public:
    struct Span { std::size_t first = none, last = none; };
    struct Match {
        std::array<Span, 8> groups;
        std::u32string_view text;
        std::u32string_view operator[](std::size_t i) const {
            return groups[i].first == none ? std::u32string_view{}
                                           : text.substr(groups[i].first, groups[i].last - groups[i].first);
        }
    };
    static constexpr std::size_t none = ~std::size_t{0};

    explicit Pattern(const shared::Rule& rule) : source_(rule.pattern), fold_(rule.ignore_case), dots_(rule.dot_all) {
        const Node root = either();
        if (at_ != source_.size()) fail();
        emit(root);
        steps_.push_back({Op::match});
        index_starts();
    }
    std::size_t group(std::string_view name) const {
        for (const auto& [known, i] : names_) if (known == name) return i;
        throw std::logic_error("unknown group");
    }
    std::optional<Match> search(std::u32string_view text, std::size_t from = 0) const {
        std::vector<std::uint64_t> seen;
        std::vector<Todo> todo;
        for (; from <= text.size(); ++from) {
            if (from == text.size() ? !nullable_ : text[from] < starts_.size() && !starts_[text[from]]) continue;
            if (seen.empty()) seen.resize((steps_.size() * (text.size() + 1) + 63) / 64);
            if (auto found = run(text, from, seen, todo)) return found;
        }
        return {};
    }

private:
    enum class Op { one, fork, jump, save, edge, behind, ahead, match };
    struct Set { std::vector<shared::Range> ranges; std::string kinds; bool negated = false; };
    struct Step { Op op; std::size_t a = 0, b = 0; };
    struct Node {
        enum Kind { empty, one, edge, behind, ahead, join, pick, repeat, capture } kind = empty;
        std::size_t low = 0, high = 0;  // set index, repeat bounds or group number
        bool lazy = false;
        std::vector<Node> parts{};
    };

    [[noreturn]] void fail() const { throw std::logic_error("unsupported rule: " + std::string(source_)); }
    bool more() const { return at_ < source_.size(); }
    bool take(std::string_view want) {
        if (source_.substr(at_, want.size()) != want) return false;
        at_ += want.size();
        return true;
    }
    char next() { if (!more()) fail(); return source_[at_++]; }

    Node either() {
        Node out{Node::pick};
        do {
            Node row{Node::join};
            while (more() && source_[at_] != '|' && source_[at_] != ')') row.parts.push_back(repeated());
            out.parts.push_back(std::move(row));
        } while (take("|"));
        return out;
    }
    std::size_t number() {
        if (!more() || source_[at_] < '0' || source_[at_] > '9') fail();
        std::size_t n = 0;
        while (more() && source_[at_] >= '0' && source_[at_] <= '9') n = n * 10 + static_cast<std::size_t>(next() - '0');
        return n;
    }
    Node repeated() {
        Node item = atom();
        std::size_t low, high;
        if (take("*")) low = 0, high = none;
        else if (take("+")) low = 1, high = none;
        else if (take("?")) low = 0, high = 1;
        else if (take("{")) {
            low = high = number();
            if (take(",")) high = more() && source_[at_] == '}' ? none : number();
            if (!take("}")) fail();
        } else return item;
        Node out{Node::repeat, low, high, take("?")};
        if (more() && (source_[at_] == '*' || source_[at_] == '+' || source_[at_] == '?' || source_[at_] == '{')) fail();
        out.parts.push_back(std::move(item));
        return out;
    }
    Node atom() {
        if (take("(")) {
            Node out{Node::join};
            if (take("?:")) out.parts.push_back(either());
            else if (const bool behind = take("?<!"); behind || take("?!")) {
                out.kind = behind ? Node::behind : Node::ahead;
                out.parts.push_back(either());
                if (out.parts[0].parts.size() != 1) fail();
                for (const auto& part : out.parts[0].parts[0].parts) if (part.kind != Node::one) fail();
            } else {
                out.kind = Node::capture;
                out.low = ++groups_;
                if (groups_ >= std::tuple_size_v<decltype(Match::groups)>) fail();
                if (take("?P<")) {
                    const auto end = source_.find('>', at_);
                    if (end == source_.npos) fail();
                    names_.push_back({source_.substr(at_, end - at_), out.low});
                    at_ = end + 1;
                } else if (take("?")) fail();
                out.parts.push_back(either());
            }
            if (!take(")")) fail();
            return out;
        }
        if (take("\\b")) return {Node::edge};
        Set set;
        if (take("[")) {
            set.negated = take("^");
            while (!take("]")) {
                const auto first = member(set);
                if (first && at_ + 1 < source_.size() && source_[at_] == '-' && source_[at_ + 1] != ']') {
                    ++at_;
                    const auto last = member(set);
                    if (!last || *last < *first) fail();
                    set.ranges.push_back({*first, *last});
                } else if (first) set.ranges.push_back({*first, *first});
            }
        } else if (take(".")) {
            set.negated = true;
            if (!dots_) set.ranges.push_back({'\n', '\n'});
        } else {
            const char c = source_[at_];
            if (c == '^' || c == '$' || c == '*' || c == '+' || c == '?' || c == '{') fail();
            if (const auto one = member(set)) set.ranges.push_back({*one, *one});
        }
        sets_.push_back(std::move(set));
        return {Node::one, sets_.size() - 1};
    }
    // One literal character, or nothing after adding a class such as \w to the set.
    std::optional<char32_t> member(Set& set) {
        const char c = next();
        if (c != '\\') return static_cast<unsigned char>(c);
        const char e = next();
        if (e == 'n') return U'\n';
        if (e == 't') return U'\t';
        if (e == 'w' || e == 's' || e == 'd' || e == 'S') { set.kinds += e; return {}; }
        if ((e >= 'a' && e <= 'z') || (e >= 'A' && e <= 'Z') || (e >= '0' && e <= '9')) fail();
        return static_cast<unsigned char>(e);
    }

    void emit(const Node& node) {
        switch (node.kind) {
        case Node::empty: break;
        case Node::one: steps_.push_back({Op::one, node.low}); break;
        case Node::edge: steps_.push_back({Op::edge}); break;
        case Node::behind:
        case Node::ahead: {
            const auto& row = node.parts[0].parts[0].parts;
            if (row.empty()) fail();
            steps_.push_back({node.kind == Node::behind ? Op::behind : Op::ahead, row[0].low, row.size()});
            break;
        }
        case Node::join: for (const auto& part : node.parts) emit(part); break;
        case Node::capture:
            steps_.push_back({Op::save, node.low * 2});
            for (const auto& part : node.parts) emit(part);
            steps_.push_back({Op::save, node.low * 2 + 1});
            break;
        case Node::pick: {
            std::vector<std::size_t> ends;
            for (std::size_t i = 0; i < node.parts.size(); ++i) {
                const auto fork = steps_.size();
                const bool last = i + 1 == node.parts.size();
                if (!last) steps_.push_back({Op::fork, fork + 1});
                emit(node.parts[i]);
                if (last) break;
                ends.push_back(steps_.size());
                steps_.push_back({Op::jump});
                steps_[fork].b = steps_.size();
            }
            for (const auto i : ends) steps_[i].a = steps_.size();
            break;
        }
        case Node::repeat: {
            const auto& body = node.parts[0];
            if (steps_.size() > 20000) fail();
            const auto fork = [&] { steps_.push_back({Op::fork}); return steps_.size() - 1; };
            const auto aim = [&](std::size_t at, std::size_t in, std::size_t out) {
                steps_[at].a = node.lazy ? out : in;
                steps_[at].b = node.lazy ? in : out;
            };
            for (std::size_t i = 0; i < node.low; ++i) emit(body);
            if (node.high == none) {
                const auto at = fork();
                emit(body);
                if (steps_.size() == at + 1) fail();
                steps_.push_back({Op::jump, at});
                aim(at, at + 1, steps_.size());
                break;
            }
            std::vector<std::size_t> forks;
            for (std::size_t i = node.low; i < node.high; ++i) { forks.push_back(fork()); emit(body); }
            for (const auto at : forks) aim(at, at + 1, steps_.size());
            break;
        }
        }
    }

    bool holds(const Set& set, char32_t c) const {
        const auto plain = [&](char32_t x) {
            return std::any_of(set.ranges.begin(), set.ranges.end(),
                               [x](const auto& r) { return r.first <= x && x <= r.last; });
        };
        bool in = plain(c);
        if (!in && fold_) {
            // The builder of shared.h checks these four letters against Python.
            const char32_t low = c == 0x130 || c == 0x131 ? U'i' : c == 0x212a ? U'k' : c == 0x17f ? U's'
                                 : c >= 'A' && c <= 'Z' ? c + 32 : c;
            if (low >= 'a' && low <= 'z') in = plain(low) || plain(low - 32);
        }
        for (const char kind : set.kinds) {
            if (in) break;
            in = kind == 'w' ? is_word(c) : kind == 's' ? is_space(c) : kind == 'S' ? !is_space(c) : within(shared::decimal, c);
        }
        return in != set.negated;
    }
    // Follow every path up to its first consuming step. Ignore assertions here:
    // they can only rule out starts. Non-ASCII always goes to the full matcher.
    void index_starts() {
        std::vector<bool> visited(steps_.size());
        std::vector<std::size_t> pending{0};
        while (!pending.empty()) {
            const auto pc = pending.back();
            pending.pop_back();
            if (visited[pc]) continue;
            visited[pc] = true;
            const auto& step = steps_[pc];
            if (step.op == Op::match) {
                nullable_ = true;
                starts_.fill(true);
                return;
            }
            if (step.op == Op::one) {
                for (char32_t c = 0; c < starts_.size(); ++c)
                    if (holds(sets_[step.a], c)) starts_[c] = true;
                continue;
            }
            if (step.op == Op::fork) pending.push_back(step.b);
            pending.push_back(step.op == Op::jump || step.op == Op::fork ? step.a : pc + 1);
        }
    }
    struct Todo { std::size_t step, at, slot, old; };
    std::optional<Match> run(std::u32string_view text, std::size_t start,
                             std::vector<std::uint64_t>& seen, std::vector<Todo>& todo) const {
        Match match;
        match.text = text;
        const auto slot = [&](std::size_t i) -> std::size_t& {
            return i % 2 ? match.groups[i / 2].last : match.groups[i / 2].first;
        };
        todo.push_back({0, start, none, 0});
        while (!todo.empty()) {
            auto [pc, at, restore, old] = todo.back();
            todo.pop_back();
            if (restore != none) { slot(restore) = old; continue; }
            for (;;) {
                const auto bit = pc * (text.size() + 1) + at;
                if (seen[bit / 64] >> (bit % 64) & 1) break;
                seen[bit / 64] |= std::uint64_t{1} << (bit % 64);
                const Step& step = steps_[pc];
                if (step.op == Op::match) {
                    match.groups[0] = {start, at};
                    return match;
                }
                if (step.op == Op::one) {
                    if (at == text.size() || !holds(sets_[step.a], text[at])) break;
                    ++at;
                } else if (step.op == Op::edge) {
                    const bool before = at && is_word(text[at - 1]), after = at < text.size() && is_word(text[at]);
                    if (before == after) break;
                } else if (step.op == Op::behind || step.op == Op::ahead) {
                    const bool behind = step.op == Op::behind;
                    bool same = behind ? at >= step.b : text.size() - at >= step.b;
                    const auto from = behind && same ? at - step.b : at;
                    for (std::size_t i = 0; same && i < step.b; ++i) same = holds(sets_[step.a + i], text[from + i]);
                    if (same) break;
                } else if (step.op == Op::save) {
                    todo.push_back({0, 0, step.a, slot(step.a)});
                    slot(step.a) = at;
                } else if (step.op == Op::fork) {
                    todo.push_back({step.b, at, none, 0});
                    pc = step.a;
                    continue;
                } else {
                    pc = step.a;
                    continue;
                }
                ++pc;
            }
        }
        return {};
    }

    std::string_view source_;
    std::array<bool, 128> starts_{};
    bool nullable_ = false;
    bool fold_, dots_;
    std::size_t at_ = 0, groups_ = 0;
    std::vector<std::pair<std::string_view, std::size_t>> names_;
    std::vector<Set> sets_;
    std::vector<Step> steps_;
};
} // namespace teresis::agent
