#pragma once
#include "calendar.h"
#include "store.h"
#include "../experimental/snapshots.h"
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

    static Text date(const Record& r) { return Text(r.text).substr(0, 10); }

    template<class Read>
    std::shared_ptr<const Collection> collect(const Index& index, Index::Snapshot view,
                                              const std::string& scope, Read read) {
        {
            std::lock_guard guard(mutex_);
            if (cached_ && cached_->view == view && cached_->scope == scope) return cached_;
        }
        auto result = std::make_shared<Collection>(Collection{view, scope, {}});
        const auto prefix = scope + "/";
        // Snapshot zero is empty. Include inherited keys and exclude every
        // erased, superseded or invalidated version before parsing its date.
        index.difference(0, view, [&](Id id, bool) {
            const auto& r = read(id);
            if (!r.key.starts_with(prefix)) return;
            if (r.key.size() == prefix.size() || !calendar::parse(date(r)) ||
                (r.text.size() > 10 && r.text[10] != '\n'))
                throw std::invalid_argument("each event needs its own key and a YYYY-MM-DD first line");
            result->ordinals.push_back(id);
        });
        auto order = [&](Id id) {
            const auto& r = read(id);
            return std::pair<Text, Text>{date(r), r.key};
        };
        auto& ids = result->ordinals;
        std::sort(ids.begin(), ids.end(), [&](Id a, Id b) { return order(a) < order(b); });
        std::lock_guard guard(mutex_);
        cached_ = result;
        return result;
    }

public:
    template<class Read>
    Timeline query(const Index& index, Index::Snapshot view, Revision revision, const std::string& scope,
                   const std::string& start, const std::string& end, Read read) {
        const auto collection = collect(index, view, scope, read);
        const auto& ids = collection->ordinals;
        auto before = [&](Id id, Text day) { return date(read(id)) < day; };
        auto event = [&](Id id) {
            const auto& r = read(id);
            return Event{r.id, r.key, std::string(date(r))};
        };
        const auto lo = start.empty() ? ids.begin() : std::lower_bound(ids.begin(), ids.end(), start, before);
        const auto hi = end.empty() ? ids.end() : std::lower_bound(lo, ids.end(), end, before);
        Timeline out;
        out.revision = revision;
        out.count = hi - lo;
        if (!out.count) return out;
        out.first = event(*lo);
        out.last = event(*(hi-1));
        out.days = (calendar::require_day(out.last->date) - calendar::require_day(out.first->date)).count();
        // A memory_read receipt accepts at most twenty keys.
        if (out.count > 20) out.events.reset();
        else for (auto p = lo; p != hi; ++p) out.events->push_back(event(*p));
        return out;
    }
};
} // namespace teresis::agent
