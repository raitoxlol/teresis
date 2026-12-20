#pragma once
#include "calendar.h"
#include "store.h"
#include "../experimental/snapshots.h"
#include <algorithm>
#include <mutex>

namespace teresis::agent {

// Keep one immutable collection per open handle. The journal's reader lock
// pins ordinals while we use them. A different view (including an old one)
// never consumes a list compiled for another snapshot.
class EventIndex {
    using Index = experimental::Index;
    using Text = std::string_view;
    struct Collection {
        Index::Snapshot view;
        std::string scope;
        std::vector<Id> ordinals;
    };
    std::mutex mutex_;
    std::shared_ptr<const Collection> cached_;
    static constexpr std::size_t evidence_limit = 20; // Maximum keys in memory_read.

    static Text date(const Record& r) { return Text(r.text).substr(0, 10); }
    static calendar::Day day(const Record& r) {
        if (r.text.size() > 10 && r.text[10] != '\n')
            throw std::invalid_argument("each event needs a YYYY-MM-DD first line");
        return calendar::require_day(date(r));
    }
    static bool member(const Record& r, Text prefix) {
        if (!r.key.starts_with(prefix)) return false;
        if (r.key.size() == prefix.size()) throw std::invalid_argument("expected a key below the collection");
        day(r);
        return true;
    }
    static Event event(const Record& r) { return {r.id, r.key, std::string(date(r))}; }

    template<class Read>
    std::shared_ptr<const Collection> collect(const Index& index, Index::Snapshot view,
                                              const std::string& scope, Read read) {
        std::shared_ptr<const Collection> base;
        {
            std::lock_guard guard(mutex_);
            if (cached_ && cached_->scope == scope) base = cached_;
        }
        if (base && base->view == view) return base;
        auto result = std::make_shared<Collection>(Collection{view, scope, {}});
        const auto prefix = scope + "/";
        // Every retained ordinal is immutable. XOR works in both directions,
        // including reads of an older revision or another branch. Validate
        // and sort only the records entering this collection.
        bool retired = false;
        std::vector<Id> added;
        index.difference(base ? base->view : 0, view, [&](Id id, bool entering) {
            if (entering) {
                if (member(read(id), prefix)) added.push_back(id);
            } else if (!retired && read(id).key.starts_with(prefix)) retired = true;
        });
        auto order = [&](Id id) {
            const auto& r = read(id);
            return std::pair<Text, Text>{date(r), r.key};
        };
        auto less = [&](Id a, Id b) { return order(a) < order(b); };
        std::sort(added.begin(), added.end(), less);
        auto& ids = result->ordinals;
        if (!base) ids = std::move(added);
        else {
            ids.reserve(base->ordinals.size() + added.size());
            if (retired) {
                for (Id id : base->ordinals)
                    if (index.contains(view, id)) ids.push_back(id);
            } else ids.assign(base->ordinals.begin(), base->ordinals.end());
            if (added.size() == 1) {
                ids.insert(std::lower_bound(ids.begin(), ids.end(), added.front(), less), added.front());
            } else if (!added.empty()) {
                const auto middle = ids.size();
                ids.insert(ids.end(), added.begin(), added.end());
                std::inplace_merge(ids.begin(), ids.begin() + middle, ids.end(), less);
            }
        }
        std::lock_guard guard(mutex_);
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
    Timeline query(const Index& index, Index::Snapshot view, Revision revision, const std::string& scope,
                   const std::string& start, const std::string& end, Read read) {
        const auto collection = collect(index, view, scope, read);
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
    static EventDelta changes(const Index& index, Index::Snapshot old, Index::Snapshot view, Revision since,
                              const std::string& scope, Text start, Text end, Read read, Lookup counterpart) {
        EventDelta out;
        out.since = since;
        const auto prefix = scope + "/";
        auto inside = [&](const Record& r) {
            return member(r, prefix) && date(r) >= start && (end.empty() || date(r) < end);
        };
        index.difference(old, view, [&](Id id, bool added) {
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
