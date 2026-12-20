#include "values.h"
#include <set>

namespace teresis::agent::relations {
namespace {
// Prefer complete bindings, then evidence in the actual assertion, then
// the type and direction of the relation. Distance only breaks a tie.
struct Fit {
    int covered, local;
    Binding binding;
    int proximity;
    auto operator<=>(const Fit&) const = default;
};

struct Candidate {
    Fit fit;
    const Statement* statement;
    const Statement* context;
    Value value;
    Mask terms;
};

bool attributed(const Statement& s, const Question& q, Context link = {}) {
    if (q.speech) return !s.speaker.empty() && (!q.asking || s.ask);
    if (s.ask) return false;
    if (q.actor != Role::unspecified && q.actor != s.header.role) return false;
    if (q.actor == Role::user && (q.personal_verb ? !s.active : !s.first)) {
        if (q.personal_verb || !link.statement || !link.statement->first) return false;
    }
    return true;
}

// Look for the subject of the action in this clause. A personal
// pronoun elsewhere in the record cannot make someone else's act mine.
bool actor(const Statement& s, const Question& q, std::size_t begin) {
    if (!q.personal_verb || !s.active || !q.predicate || !(q.predicate & s.topic)) return true;
    auto i = begin;
    while (i && !(s.matches[i-1] & q.predicate)) --i;
    if (i) --i;
    else while (i < s.words.size() && !(s.matches[i] & q.predicate)) ++i;
    while (i) {
        --i;
        if (one_of(s.w(i), {"i", "we"})) return true;
        if (one_of(s.w(i), {"who", "she", "he", "they", "you", "my", "our", "their", "her", "his"})) return false;
        if (proper(s, i)) return false;
    }
    return false;
}

std::optional<Candidate> match(const Question& q, const Statement& s, Context link, Value value) {
    if (!link.name.empty() && value.quote.find(link.name) != Text::npos) return {};
    if (q.slot == Slot::polarity) {
        const auto identity = s.topic | s.author;
        if (std::popcount(identity) != int(q.terms.size())) return {};
        return Candidate{{int(q.terms.size()), int(q.terms.size()), value.binding, 0}, &s, nullptr,
                         std::move(value), identity};
    }
    if (!actor(s, q, value.begin)) return {};
    Mask left = 0, right = 0;
    std::array<int, 64> distances{};
    for (std::size_t i = 0; i < s.words.size(); ++i) {
        if (!s.matches[i] || (i >= value.begin && i < value.end)) continue;
        (i < value.begin ? left : right) |= s.matches[i];
        auto& nearest = distances[std::countr_zero(s.matches[i])];
        const int distance = int(i < value.begin ? value.begin-i : i-value.end+1);
        if (!nearest || distance < nearest) nearest = distance;
    }
    if (q.subject && (q.predicate & left) && !(q.predicate & right)) return {};
    if (q.slot == Slot::person && !q.subject && q.predicate && (right & q.predicate)) return {};
    if (q.agent && q.predicate && (q.agent & right) && (q.predicate & left)) return {};
    // An active verb has to belong to the stated actor. Reversing the
    // question must not merely swap which proper name is left unmatched.
    if (q.agent && q.predicate) {
        const auto& bits = s.matches;
        auto find = [&](Mask m) { return std::find_if(bits.begin(), bits.end(), [m](Mask b) { return b & m; }); };
        const auto actor = find(q.agent), action = find(q.predicate);
        if (actor != bits.end() && action != bits.end() && actor > action) return {};
    }
    auto local = left | right | s.author | (value.typed ? q.head : Mask{0});
    if (link.statement && link.statement->ask && !s.speaker.empty())
        for (const auto& token : tokens(s.speaker)) local |= q.mask(token.stem);
    const auto covered = local | link.topic;
    if (!covered) return {};
    int proximity = 0;
    for (int distance : distances) proximity -= distance;
    Fit score{std::popcount(covered), std::popcount(local), value.binding, proximity};
    return Candidate{score, &s, (link.topic & ~local) ? link.statement : nullptr, std::move(value), covered};
}

bool enough(const Question& q, const Candidate& best) {
    const auto missing = int(q.terms.size()) - best.fit.covered;
    if (!best.fit.local) return false;
    if (best.fit.covered <= missing && !(q.head && best.value.binding >= Binding::linked &&
        missing == 1 && !(q.head & best.terms))) return false;
    if (q.subject && missing) return false;
    if (q.slot == Slot::thing && !(best.statement->topic | (best.context ? best.context->topic : 0))) return false;
    if (q.slot == Slot::thing && !q.named && best.value.binding == Binding::linked && missing &&
        !(q.head && missing == 1 && !(q.head & best.terms))) return false;
    if ((q.required & ~best.terms) || (q.agent && !(q.agent & best.terms))) return false;
    if (q.total && !best.statement->total) return false;
    if (q.slot == Slot::count && !(best.terms & ~q.head) &&
        q.terms.size() > std::size_t(std::popcount(q.head))) return false;
    if (q.slot == Slot::thing && !q.named && q.inverted && q.predicate && !(q.predicate & best.terms))
        return false;
    if (q.slot == Slot::person && q.subject && best.value.binding < Binding::linked) return false;
    if (q.slot == Slot::place && best.value.binding < Binding::linked) return false;
    if (q.slot == Slot::thing && best.value.binding < Binding::linked && !q.named) return false;
    if (q.slot == Slot::person && q.predicate && !(q.predicate & best.terms)) return false;
    if (best.context && best.value.binding < Binding::linked) return false;
    return true;
}

bool supersedes(const Candidate& newer, const Candidate& older) {
    const auto& a = *newer.statement;
    const auto& b = *older.statement;
    if (!a.correction || a.header.role != b.header.role || a.speaker != b.speaker || newer.terms != older.terms)
        return false;
    if (a.source.id == b.source.id) return a.text.data() > b.text.data();
    return a.header.day && b.header.day && a.header.day > b.header.day;
}

void explain(const Candidate& c, Result& r) {
    auto& s = *c.statement;
    r.proposal = c.value.answer;
    r.operation = c.value.operation;
    auto add = [&](Citation cite) {
        if (std::find(r.evidence.begin(), r.evidence.end(), cite) == r.evidence.end()) r.evidence.push_back(cite);
    };
    add(s.cite(c.value.quote));
    add(s.cite(s.text));
    if (s.header.size) add(s.cite(Text(s.source.text).substr(0, s.header.size)));
    if (c.context) {
        add(c.context->cite(c.context->text));
        if (c.context->header.size) add(c.context->cite(Text(c.context->source.text).substr(0, c.context->header.size)));
    }
}

void validate(std::span<const Passage> windows) {
    std::set<Id> ids;
    std::set<Text> keys;
    std::size_t budget = 4096;
    if (windows.size() > 10) throw std::invalid_argument("too many records");
    for (const auto& p : windows) {
        if (!p.id || !ids.insert(p.id).second || p.key.empty() || !keys.insert(p.key).second ||
            p.text.empty() || p.text.size() > budget || p.offset > p.source_bytes ||
            p.text.size() > p.source_bytes - p.offset) throw std::invalid_argument("invalid evidence");
        budget -= p.text.size();
    }
}
} // namespace

static Result single(Text question, std::optional<Day> today, std::span<const Passage> windows,
                     const Grammar& grammar, bool operand = false) {
    const auto q = question.size() <= 4096 ? parse(question, grammar) : Question{};
    Result result;
    result.kind = types[static_cast<std::size_t>(q.slot)];
    if (q.slot == Slot::unsupported) { result.reason = "unsupported"; return result; }
    const auto all = statements(q, windows, today);
    const auto names = aliases(all);
    std::vector<Candidate> candidates;
    for (const auto& s : all) {
        if (!q.speech && s.uncertain && q.slot != Slot::polarity) continue;
        auto link = named_context(s, names);
        if (!link.statement) link = context(all, s);
        if (!attributed(s, q, link)) continue;
        if (!(s.topic | s.author | link.topic)) continue;
        values(s, q, today, grammar, link, [&](Value v) {
            if (auto c = match(q, s, link, std::move(v))) candidates.push_back(std::move(*c));
        });
    }
    if (candidates.empty()) { result.reason = "no binding"; return result; }
    std::sort(candidates.begin(), candidates.end(), [](const auto& a, const auto& b) {
        if (a.fit != b.fit) return a.fit > b.fit;
        if (a.statement->source.id != b.statement->source.id) return a.statement->source.id < b.statement->source.id;
        return a.value.quote.data() < b.value.quote.data();
    });
    const auto* best = &candidates.front();
    for (const auto& c : candidates) {
        if (c.fit.covered < best->fit.covered) break;
        if (supersedes(c, *best)) best = &c;
    }
    explain(*best, result);
    if (!enough(q, *best) || (operand && (best->fit.local != int(q.terms.size()) || !q.predicate)))
        result.reason = "weak binding";
    for (const auto& s : all) {
        if (q.slot == Slot::polarity || !s.denies || !attributed(s, q) || (s.topic & best->terms) != best->terms) continue;
        const auto& a = *best->statement;
        if (a.header.role != s.header.role || a.speaker != s.speaker) continue;
        if (a.correction && ((a.header.day && s.header.day && a.header.day > s.header.day) ||
            (a.source.id == s.source.id && a.text.data() > s.text.data()))) continue;
        result.reason = "denied";
    }
    for (const auto& c : candidates) {
        if (c.fit.covered < best->fit.covered) break;
        if (best->value.answer == c.value.answer || supersedes(*best, c)) continue;
        if (c.fit == best->fit || (c.terms == best->terms && c.statement != best->statement &&
                                 c.fit.binding >= best->fit.binding && c.fit.local >= best->fit.local)) {
            result.reason = "disagreement";
            break;
        }
    }
    return result;
}

namespace {
struct SumQuery {
    std::string a, b;
    bool subtract;
};

// Two named subjects and one shared predicate/unit form a closed
// calculation. Never add all the numbers the search happened to find.
std::optional<SumQuery> quantities(Text request) {
    const auto t = tokens(request);
    auto w = [&](std::size_t i) { return at(t, i); };
    if (w(0) != "how" || w(1) != "many") return {};
    const bool subtract = w(2) == "more";
    auto head = subtract ? 3u : 2u;
    auto i = head;
    while (i < t.size() && w(i) != "did") ++i;
    if (i == head || i+4 >= t.size()) return {};
    std::size_t b = i+3, action = i+4;
    if (subtract) {
        if (w(i+3) != "than" || i+5 != t.size()) return {};
        b = i+4;
        action = i+2;
    } else if (w(i+2) != "and" || w(i+5) != "in" || w(i+6) != "total" || i+7 != t.size()) return {};
    if (!capitalized(request[t[i+1].begin]) || !capitalized(request[t[b].begin]) || w(b) == w(i+1)) return {};
    auto query = [&](std::size_t index) {
        auto unit = request.substr(t[head].begin, t[i-1].end-t[head].begin);
        auto name = request.substr(t[index].begin, t[index].end-t[index].begin);
        return "How many " + std::string(unit) + " did " + std::string(name) + " " + t[action].word;
    };
    return SumQuery{query(i+1), query(b), subtract};
}

Result compute(const SumQuery& formula, std::optional<Day> today, std::span<const Passage> windows,
               const Grammar& grammar) {
    Result result{"arithmetic", "missing operand", {}, {}, {}};
    auto left = single(formula.a, today, windows, grammar, true);
    auto right = single(formula.b, today, windows, grammar, true);
    if (!left.reason.empty() || !right.reason.empty() || left.evidence.front() == right.evidence.front())
        return result;
    const auto a = reader::number(left.proposal), b = reader::number(right.proposal);
    if (a < 0 || b < 0 || (formula.subtract && a < b)) return result;
    result.reason.clear();
    result.proposal = std::to_string(std::int64_t(a) + (formula.subtract ? -b : b));
    result.operation = formula.subtract ? "subtract" : "sum";
    result.evidence = std::move(left.evidence);
    result.evidence.insert(result.evidence.end(), right.evidence.begin(), right.evidence.end());
    return result;
}

struct IntervalQuery {
    Text first, second, unit;
    bool symmetric;
};

std::optional<IntervalQuery> interval(Text question) {
    const auto t = tokens(question);
    auto w = [&](std::size_t i) { return at(t, i); };
    if (w(0) != "how" || w(1) != "many") return {};
    Text unit;
    for (auto u : {Text("day"), Text("week"), Text("month"), Text("year")}) {
        auto spelling = w(2);
        if (spelling.ends_with('s')) spelling.remove_suffix(1);
        if (spelling == u) unit = u;
    }
    if (!unit.size()) return {};
    std::size_t i = 3;
    while (i < t.size() && one_of(w(i), {"were", "are", "there", "passed", "elapsed", "had", "have"})) ++i;
    const bool between = w(i) == "between", from = w(i) == "from", before = w(i) == "before";
    if (!between && !from && !before && w(i) != "after") return {};
    auto j = i+1;
    while (j < t.size() && !(between ? w(j) == "and" : from ? w(j) == "to" : auxiliary(w(j)))) ++j;
    if (j <= i+1 || j+1 >= t.size()) return {};
    if (!between && !from && !one_of(w(j), {"did", "was", "were"})) return {};
    const auto a = question.substr(t[i+1].begin, t[j-1].end - t[i+1].begin);
    const auto b = question.substr(t[j+(between || from)].begin);
    return before ? IntervalQuery{b, a, unit, false} : IntervalQuery{a, b, unit, between};
}
} // namespace

Result read(Text question, Text reference, std::span<const Passage> windows, const Grammar& grammar) {
    validate(windows);
    std::optional<Day> today;
    if (!reference.empty()) today = calendar::require_day(reference);
    if (question.size() <= 4096) {
        if (auto formula = quantities(question)) return compute(*formula, today, windows, grammar);
        if (auto pair = interval(question)) {
            auto event = [&](Text clause) {
                return single("When " + std::string(clause), today, windows, grammar);
            };
            auto a = event(pair->first), b = event(pair->second);
            auto start = calendar::parse(a.proposal), end = calendar::parse(b.proposal);
            Result out{"interval", "missing operand", {}, {}, {}};
            if (!start || !end || a.evidence.front() == b.evidence.front()) return out;
            if (pair->symmetric && *end < *start) std::swap(start, end);
            const auto delta = reader::elapsed(*start, *end, pair->unit);
            if (!delta) { out.reason = "ambiguous interval"; return out; }
            out.proposal = std::to_string(*delta);
            out.operation = pair->unit;
            out.evidence = std::move(a.evidence);
            out.evidence.insert(out.evidence.end(), b.evidence.begin(), b.evidence.end());
            out.reason = a.reason.empty() ? b.reason : a.reason;
            return out;
        }
    }
    return single(question, today, windows, grammar);
}
} // namespace teresis::agent::relations
