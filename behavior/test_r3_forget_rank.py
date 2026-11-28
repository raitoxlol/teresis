"""Round 3 review regressions: forget-by-query looseness and stale revisions (finding 5), and
recall ranking that depends on other scopes past 1,000 candidates (finding 6)."""

from __future__ import annotations

import time
import unittest

from teresis import sync as _sync
from teresis.store import RevisionConflict

from .helpers import ScenarioCase


class R3ForgetByQuery(ScenarioCase):

    def test_confirm_refuses_match_on_generic_terms_only(self):
        srv = self.server(client="claude-code")
        catering = self.remember(srv, "Weekly notes for the catering crew go out every Friday")
        self.remember(srv, "The car insurance renews in October")
        res = self.rpc_call(srv, "memory_forget", {"query": "weekly notes passport renewal", "confirm": True})
        self.assertEqual((res["data"] or {}).get("forgotten", 0), 0,
                         f"forget-by-query deleted a note that matches none of the distinctive terms: {res}")
        self.assertIsNotNone(self.open_store().get(catering), "the catering note was hard-deleted")

    def test_tiny_importance_change_invalidates_old_revision(self):
        srv = self.server(client="claude-code")
        mid = self.remember(srv, "The garden hose lives in the shed", importance=0.50001)
        store = self.open_store()
        old_rev = store.get(mid).revision
        self.call(srv, "memory_update", {"id": mid, "importance": 0.50002})
        self.assertAlmostEqual(store.get(mid).importance, 0.50002, places=6)
        res = self.rpc_call(srv, "memory_forget", {"id": mid, "expected_revision": old_rev})
        self.assertTrue(res["error"] or (res["data"] or {}).get("forgotten", 0) == 0,
                        f"a stale expected_revision deleted the memory after an importance change: {res}")
        self.assertIsNotNone(store.get(mid), "the memory was deleted with a stale revision")

    def test_store_update_refuses_stale_revision_after_tiny_importance_change(self):
        s = self.open_store()
        mid = s.remember("The bike lock code is kept in the drawer", importance=0.50001).id
        old_rev = s.get(mid).revision
        s.update(mid, importance=0.50002)
        with self.assertRaises(RevisionConflict, msg="stale revision accepted after an importance change"):
            s.update(mid, "The bike lock code is kept in the safe", expected_revision=old_rev)


class R3RankingScopeInvariance(ScenarioCase):

    def test_rank_in_scope_a_ignores_rows_added_to_scope_b_past_1000_candidates(self):
        start = time.monotonic()
        s = self.open_store()
        now = s.clock()
        recs = [{"id": f"a{i:015x}", "scope": "project/a", "kind": "fact",
                 "content": f"Orchid potting log entry {i}", "created_at": now - 3600, "updated_at": now - 3600}
                for i in range(1100)]
        recs.append({"id": "a" + "f" * 15, "scope": "project/a", "kind": "fact",
                     "content": "The greenhouse thermostat sits by the north door",
                     "created_at": now - 3600, "updated_at": now - 3600})
        _sync.merge(s, recs)
        query = "orchid greenhouse"
        before = [m.id for m in s.recall(query, scope="project/a", k=3, touch=False)]
        self.assertTrue(before)
        _sync.merge(s, [{"id": f"b{i:015x}", "scope": "project/b", "kind": "fact",
                         "content": f"Greenhouse vent schedule {i}", "created_at": now - 3600,
                         "updated_at": now - 3600} for i in range(3000)])
        after = [m.id for m in s.recall(query, scope="project/a", k=3, touch=False)]
        self.assertEqual(after[0], before[0],
                         "rows added only to project/b changed the first project/a result")
        self.assertLess(time.monotonic() - start, 20)


if __name__ == "__main__":
    unittest.main()
