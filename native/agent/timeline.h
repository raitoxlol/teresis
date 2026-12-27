#pragma once
#include "calendar.h"
#include "store.h"
#include "index.h"
#include <bit>
#include <algorithm>
#include <mutex>

namespace teresis::agent {

// Keep the two most recent scopes so comparing collections doesn't
// repeatedly scan the whole account. The journal's reader lock
// pins ordinals while we use them. A different view (including an old one)
// never consumes a list compiled for another snapshot.
class EventIndex {
public:
    struct Row { Id id; std::string_view key, text; };

private:
    // View shares immutable pages with the branch until the next edit.
    template<class Emit>
    static void difference(const View& old, const View& view, Emit emit) {
        for (std::size_t i = 0; i < std::max(old.words, view.words); ++i) {
            const auto before = i < old.words ? old.word(i) : 0;
            const auto now = i < view.words ? view.word(i) : 0;
            for (auto changed = before ^ now; changed; changed &= changed - 1) {
                const auto bit = std::countr_zero(changed);
                emit(static_cast<Id>(64 * i + bit), bool((now >> bit) & 1));
            }
        }
    }

    using Text = std::string_view;
    struct Collection {
        View view;
        Id branch;
        Revision revision;
        std::string scope;
        std::vector<Id> ordinals;
    };
    std::mutex mutex_;
    std::shared_ptr<const Collection> cached_, previous_;
    static constexpr std::size_t evidence_limit = 20; // Maximum keys in memory_read.

    static Text date(const auto& r) { return Text(r.text).substr(0, 10); }
    static calendar::Day day(const auto& r) {
        if (r.text.size() > 10 && r.text[10] != '\n')
            throw std::invalid_argument("each event needs a YYYY-MM-DD first line");
        return calendar::require_day(date(r));
    }
    static std::optional<calendar::Day> member(const auto& r, Text prefix) {
        if (!r.key.starts_with(prefix)) return {};
        if (r.key.size() == prefix.size()) throw std::invalid_argument("expected a key below the collection");
        return day(r);
    }
    static Event event(const auto& r) { return {r.id, std::string(r.key), std::string(date(r))}; }

    template<class Read>
    std::shared_ptr<const Collection> collect(const View& view, Id branch, Revision revision,
                                              const std::string& scope, Read read) {
        std::shared_ptr<const Collection> base;
        {
            std::lock_guard guard(mutex_);
            if (previous_ && previous_->scope == scope) cached_.swap(previous_);
            if (cached_ && cached_->scope == scope) base = cached_;
        }
        if (base && base->branch == branch && base->revision == revision) return base;
        auto result = std::make_shared<Collection>(Collection{view, branch, revision, scope, {}});
        const auto prefix = scope + "/";
        // Every retained ordinal is immutable. XOR works in both directions,
        // including reads of an older revision or another branch. Validate
        // and sort only the records entering this collection.
        bool retired = false;
        // Reading a mapped row verifies the entire body. Sort by the day
        // we already validated, borrowing keys only while the view is pinned.
        struct Addition { Id id; calendar::Day day; Text key; };
        std::vector<Addition> added;
        const View empty;
        difference(base ? base->view : empty, view, [&](Id id, bool entering) {
            if (entering) {
                const auto r = read(id);
                if (auto d = member(r, prefix)) added.push_back({id, *d, r.key});
            } else if (!retired && read(id).key.starts_with(prefix)) retired = true;
        });
        auto order = [&](Id id) {
            const auto& r = read(id);
            return std::pair<Text, Text>{date(r), r.key};
        };
        auto less = [&](Id a, Id b) { return order(a) < order(b); };
        std::sort(added.begin(), added.end(), [](const Addition& a, const Addition& b) {
            return a.day == b.day ? a.key < b.key : a.day < b.day;
        });
        auto& ids = result->ordinals;
        ids.reserve((base ? base->ordinals.size() : 0) + added.size());
        if (base) {
            if (retired) {
                for (Id id : base->ordinals)
                    if (view.contains(id)) ids.push_back(id);
            } else ids.assign(base->ordinals.begin(), base->ordinals.end());
        }
        if (added.size() == 1) {
            const auto id = added.front().id;
            ids.insert(std::lower_bound(ids.begin(), ids.end(), id, less), id);
        } else if (!added.empty()) {
            const auto middle = ids.size();
            for (const auto& row : added) ids.push_back(row.id);
            if (middle)
                std::inplace_merge(ids.begin(), ids.begin() + middle, ids.end(), less);
        }
        std::lock_guard guard(mutex_);
        // Another reader may have switched scopes while we built the list.
        if (cached_ && cached_->scope != scope) previous_ = std::move(cached_);
        cached_ = result;
        return result;
    }

public:
    static Interval interval(Revision revision, const Record& start, const Record& end) {
        // Direction matters. Swapping the arguments must reverse the sign.
        const auto days = day(end) - day(start);
        return {revision, event(start), event(end), static_cast<int>(days.count())};
    }

    template<class Read>
    Timeline query(const View& view, Id branch, Revision revision, const std::string& scope,
                   const std::string& start, const std::string& end, Read read) {
        const auto collection = collect(view, branch, revision, scope, read);
        const auto& ids = collection->ordinals;
        auto before = [&](Id id, Text day) { return date(read(id)) < day; };
        const auto lo = start.empty() ? ids.begin() : std::lower_bound(ids.begin(), ids.end(), start, before);
        const auto hi = end.empty() ? ids.end() : std::lower_bound(lo, ids.end(), end, before);
        Timeline out;
        out.revision = revision;
        out.count = hi - lo;
        if (!out.count) return out;
        out.first = event(read(*lo));
        out.last = event(read(*(hi-1)));
        out.days = (calendar::require_day(out.last->date) - calendar::require_day(out.first->date)).count();
        if (out.count > evidence_limit) out.events.reset();
        else for (auto p = lo; p != hi; ++p) out.events->push_back(event(read(*p)));
        return out;
    }

    // The bitmap reports old and new versions separately. Join replacements
    // by key so a corrected timestamp does not inflate the number of events.
    template<class Read, class Lookup>
    static EventDelta changes(const View& old, const View& view, Revision since,
                              const std::string& scope, Text start, Text end, Read read, Lookup counterpart) {
        EventDelta out;
        out.since = since;
        const auto prefix = scope + "/";
        auto inside = [&](const auto& r) {
            return member(r, prefix) && date(r) >= start && (end.empty() || date(r) < end);
        };
        difference(old, view, [&](Id id, bool added) {
            const auto& r = read(id);
            if (!inside(r)) return;
            const auto other = counterpart(r.key, added);
            const bool both = other && inside(read(other));
            if (!added && both) return; // The new version accounts for this edit.
            if (both) ++out.corrected;
            else if (added) ++out.added;
            else ++out.removed;
            if (!out.changes) return;
            if (out.changes->size() == evidence_limit) { out.changes.reset(); return; }
            EventChange change;
            if (added) change.now = event(r);
            else change.before = event(r);
            if (both) change.before = event(read(other));
            out.changes->push_back(std::move(change));
        });
        if (out.changes) {
            auto key = [](const EventChange& c) -> Text { return c.now ? c.now->key : c.before->key; };
            std::sort(out.changes->begin(), out.changes->end(),
                      [&](const auto& a, const auto& b) { return key(a) < key(b); });
        }
        return out;
    }
};
} // namespace teresis::agent
