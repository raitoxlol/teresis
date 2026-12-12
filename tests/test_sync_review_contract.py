"""Sync contract for review-only candidates (synthetic peers, explicit temp DB paths).

Only approval recorded in the destination database takes a review-only row out of quarantine.
"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from teresis import lessons, review, sync
from teresis.store import MemoryStore

TEXT = "I prefer synthetic amber terminals."


class Peers(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.t = 1_000_000.0

    def peer(self, name):
        s = MemoryStore(str(self.root / f"{name}.db"))
        s.clock = lambda: self.t
        self.addCleanup(s.close)
        return s

    def tick(self, n=1.0):
        self.t += n

    @staticmethod
    def send(src, dst):
        return sync.merge(dst, [json.loads(json.dumps(r)) for r in src.export()])

    def learn(self, store, **meta):
        return store.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], quarantine_only=True,
                              source="hermes:session-end",
                              meta={"candidate_kind": "preference", "review_only": True, **meta}).id

    def auto_promote(self, store, mid):
        """What auto corroboration did before the mark existed (no reviewer)."""
        store.update(mid, kind="preference", tags=[], expires_at=None,
                     meta={"promoted_by": "corroboration", "promoted_at": self.t})

    def state(self, store, mid):
        m = store.get(mid)
        return m.kind, m.meta.get("promoted_by"), bool(m.meta.get("review_only"))


class ReviewOnlySyncContract(Peers):
    def test_projected_summary_survives_approval_edit_transfer_and_restore(self):
        a, b, restored = self.peer("a"), self.peer("b"), self.peer("restored")
        step = "Close the bypass"
        summary = f"Recover the pump.\n\n{step}"
        scope = "project/shop"
        meta = {"candidate_kind": "lesson", "review_only": True, "lesson": {"steps": [step]}, "legacy": "keep"}
        mid = a.remember(summary, scope=scope, kind="candidate", source="hermes:session-end",
                         ttl_days=10, meta=meta).id
        deadline = a.get(mid).expires_at
        self.assertEqual(a.get(mid).content, summary + "\n\n" + step)
        review.promote(a, mid)
        bundle = self.root / "transfer.bundle"
        sync.export_bundle(a, bundle, "synthetic-passphrase", scopes=[scope])
        sync.merge(b, sync.read_bundle(bundle, "synthetic-passphrase"))
        restored.import_(json.loads(json.dumps(list(a.export(portable=True)))))
        for peer in (b, restored):
            m = peer.get(mid)
            self.assertEqual(m.kind, "candidate")
            self.assertTrue(m.meta[lessons.SEARCH_PROJECTION])
            self.assertEqual(lessons.summary(m.content, m.kind, m.meta), summary)
            self.assertEqual(m.meta["legacy"], "keep")
        self.tick()
        b.update(mid, pinned=True)
        sync.merge(a, list(b.export(portable=True)))
        self.assertEqual(a.get(mid).kind, "lesson")
        self.assertTrue(a.get(mid).pinned)
        self.tick()
        changed = a.update(mid, meta={"lesson": {"steps": ["Open the return valve"]},
                                      "origin": "user-explicit-tool", "trust": "human"}).id
        self.assertEqual(a.get(changed).kind, "candidate")
        self.assertEqual(a.get(changed).expires_at, deadline)
        self.assertEqual(a.get(changed).content, summary + "\n\nOpen the return valve")
        sync.merge(b, list(a.export(portable=True)))
        self.assertEqual(b.get(changed).kind, "candidate")
        review.promote(b, changed)
        self.assertEqual(b.get(changed).to_dict(compact=True)["content"], summary)
        self.assertEqual(a.get(changed).kind, "candidate")

    def test_reviewer_approval_is_local(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a, profile="owner", embedding_owner="owner-token")
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.send(a, b)
        self.assertEqual(self.state(a, mid), ("preference", "review", True))
        self.assertEqual(self.state(b, mid), ("candidate", None, True))
        self.assertEqual(b.get(mid).meta["embedding_owner"], "owner-token")
        self.assertEqual(b.pending_embeddings("owner-token"), [])
        review.promote(b, mid, by="ui-review")
        self.assertEqual(self.state(b, mid), ("preference", "ui-review", True))
        self.assertEqual(b.pending_embeddings("other-token"), [])
        self.send(b, a)
        self.assertEqual(self.state(a, mid), ("preference", "review", True))

    def test_unreviewed_promotion_is_not_applied(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        self.auto_promote(b, mid)
        self.send(b, a)
        self.assertEqual(self.state(a, mid)[0], "candidate")

    def test_peer_promoted_before_the_mark_goes_back_to_review(self):  # case 1 in #98
        a, b = self.peer("a"), self.peer("b")
        mid = a.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                         meta={"candidate_kind": "preference"}).id
        self.send(a, b)
        self.tick()
        self.auto_promote(b, mid)  # b promotes without review
        self.tick()
        a.update(mid, meta={"review_only": True})  # a's session-end pass marks it
        self.tick()
        b.update(mid, pinned=True)  # b's copy is newer still
        self.send(a, b)
        self.assertEqual(self.state(b, mid), ("candidate", None, True))

    def test_newer_unreviewed_promotion_sends_a_review_back_to_the_queue(self):  # case 2 in #98
        a, b, c = self.peer("a"), self.peer("b"), self.peer("c")
        mid = self.learn(a)
        self.send(a, b)
        self.send(a, c)
        self.tick()
        review.promote(b, mid, by="review")  # reviewer at T+1
        self.tick()
        self.auto_promote(c, mid)  # stale peer at T+2
        self.send(c, a)
        self.assertEqual(self.state(a, mid)[0], "candidate")
        self.send(b, a)  # the older approval does not outrank the newer copy: fail closed
        self.assertEqual(self.state(a, mid)[:2], ("candidate", None))

    def test_newer_pin_keeps_the_local_review_and_owner(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a, profile="owner", embedding_owner="owner-token")
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.tick()
        b.update(mid, pinned=True, meta={"profile": "peer", "embedding_owner": "peer-token"})
        self.send(b, a)
        self.assertEqual(self.state(a, mid)[:2], ("preference", "review"))
        self.assertTrue(a.get(mid).pinned)
        self.assertEqual(a.get(mid).meta["embedding_owner"], "owner-token")
        self.assertEqual(a.get(mid).meta["profile"], "owner")
        self.assertEqual(a.pending_embeddings("peer-token"), [])
        self.send(a, b)
        self.assertEqual(self.state(b, mid)[:2], ("candidate", None))

    def test_dry_run_changes_nothing(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        self.auto_promote(b, mid)
        before = list(a.export())
        sync.merge(a, list(b.export()), dry_run=True)
        self.assertEqual(list(a.export()), before)

    def test_unmarked_rows_sync_as_before(self):
        a, b = self.peer("a"), self.peer("b")
        mid = a.remember("The synthetic build uses Make.", scope="project/x").id
        self.send(a, b)
        self.tick()
        b.update(mid, pinned=True)
        self.send(b, a)
        self.assertTrue(a.get(mid).pinned)

    def test_delete_and_supersession_still_travel_to_an_approved_copy(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.tick()
        b.forget(mid)  # b rejects its quarantined copy later
        self.send(b, a)
        self.assertIsNotNone(a.get(mid).deleted_at)

    def test_supersession_travels_to_an_approved_copy(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.tick()
        new = b.remember("I prefer synthetic teal terminals.", scope="user", replaces=mid).id
        self.send(b, a)
        self.assertEqual(a.get(mid).superseded_by, new)

    def test_newer_unreviewed_promotion_never_stands(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="ui-review")
        self.tick()
        self.auto_promote(b, mid)  # legacy peer, newer
        self.send(b, a)
        self.assertEqual(self.state(a, mid)[:2], ("preference", "ui-review"))

    def test_older_mark_reaches_a_newer_pinned_candidate(self):
        a, b = self.peer("a"), self.peer("b")
        mid = a.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                         meta={"candidate_kind": "preference"}).id
        self.send(a, b)
        self.tick()
        a.update(mid, meta={"review_only": True})
        self.tick()
        b.update(mid, pinned=True)
        self.send(a, b)
        self.assertTrue(b.get(mid).meta.get("review_only"))
        self.assertTrue(b.get(mid).pinned)

    def test_dry_run_counts_match_apply(self):
        a, b = self.peer("a"), self.peer("b")
        mid = a.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                         meta={"candidate_kind": "preference"}).id
        self.send(a, b)
        self.tick()
        self.auto_promote(b, mid)
        self.tick()
        a.update(mid, meta={"review_only": True})
        snap = list(a.export())
        # One snapshot: a batch repeating a row counts differently in dry run for any row (not
        # specific to review), so it is not asserted here.
        batch = [json.loads(json.dumps(r)) for r in snap]
        dry = sync.merge(b, [json.loads(json.dumps(r)) for r in batch], dry_run=True)
        real = sync.merge(b, batch)
        self.assertEqual(dry, real)

    def test_older_approval_does_not_override_newer_local_edit(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.tick()
        b.update(mid, tags=["candidate", "synthetic-local"])
        self.send(a, b)
        self.assertEqual(self.state(b, mid)[:2], ("candidate", None))
        self.assertIn("synthetic-local", b.get(mid).tags)
        self.assertIn("candidate", b.get(mid).tags)

    def test_older_mark_reaches_a_newer_legacy_promotion(self):
        a, b, c = self.peer("a"), self.peer("b"), self.peer("c")
        mid = a.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                         meta={"candidate_kind": "preference"}).id
        self.send(a, b)
        self.send(a, c)
        self.tick()
        a.update(mid, meta={"review_only": True})
        self.tick()
        review.promote(b, mid, by="review")
        self.send(a, b)  # older marked snapshot
        self.tick()
        self.auto_promote(c, mid)  # legacy peer, newest
        self.send(c, b)
        self.assertEqual(self.state(b, mid), ("candidate", None, True))

    def test_newer_proposal_controls_intended_kind_but_stays_pending(self):
        a, b, c = self.peer("a"), self.peer("b"), self.peer("c")
        mid = self.learn(a)
        self.send(a, b)
        self.send(a, c)
        self.tick()
        review.promote(b, mid, by="review")  # older approval: preference
        self.tick()
        c.update(mid, meta={"candidate_kind": "lesson"})
        self.tick()
        review.promote(c, mid, by="ui-review")  # newer approval: lesson
        batch = [*b.export(), *c.export()]
        sync.merge(a, [json.loads(json.dumps(r)) for r in batch])
        self.assertEqual(self.state(a, mid)[:2], ("candidate", None))
        self.assertEqual(a.get(mid).meta["candidate_kind"], "lesson")
        sync.merge(a, [json.loads(json.dumps(r)) for r in reversed(batch)])
        self.assertEqual(self.state(a, mid)[:2], ("candidate", None))

    def test_first_insert_of_an_unreviewed_promotion_stays_a_candidate(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.tick()
        self.auto_promote(a, mid)
        self.send(a, b)
        self.assertEqual(self.state(b, mid)[0], "candidate")
        self.assertIn("candidate", b.get(mid).tags)

    def test_sync_returns_legacy_automatic_promotion_to_review(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        self.auto_promote(b, mid)
        self.tick()
        review.promote(a, mid, by="review")
        self.send(a, b)
        self.assertEqual(self.state(b, mid)[:2], ("candidate", None))

    def test_peer_pin_preserves_local_approval_and_importance(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        approved = a.get(mid).importance
        self.tick()
        b.update(mid, pinned=True)
        self.send(b, a)
        self.assertTrue(a.get(mid).pinned)
        self.assertEqual(self.state(a, mid)[:2], ("preference", "review"))
        self.assertLessEqual(a.get(mid).importance, approved)

    def test_record_from_another_scope_never_changes_the_row(self):
        a = self.peer("a")
        mid = a.remember("The synthetic build uses Make.", scope="project/a").id
        before = a.get(mid)
        foreign = {**next(iter(a.export())), "scope": "project/b", "kind": "candidate",
                   "source": "hermes:session-end", "meta": json.dumps({"review_only": True}),
                   "updated_at": self.t + 50}
        sync.merge(a, [foreign])
        after = a.get(mid)
        self.assertEqual((after.kind, after.scope, after.meta), (before.kind, before.scope, before.meta))

    def test_legacy_auto_promotion_never_wins_in_any_batch_order(self):
        import itertools
        src = self.peer("src")
        mid = src.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                           meta={"candidate_kind": "preference"}).id
        snap0 = [json.loads(json.dumps(r)) for r in src.export()]
        self.tick()
        approved = self.peer("approved")
        sync.merge(approved, [dict(r) for r in snap0])
        review.promote(approved, mid, by="review")
        snap_review = [json.loads(json.dumps(r)) for r in approved.export()]
        self.tick()
        legacy = self.peer("legacy")
        sync.merge(legacy, [dict(r) for r in snap0])
        self.auto_promote(legacy, mid)
        snap_legacy = [json.loads(json.dumps(r)) for r in legacy.export()]
        self.tick()
        src.update(mid, meta={"review_only": True})
        snap_mark = [json.loads(json.dumps(r)) for r in src.export()]
        for i, order in enumerate(itertools.permutations([snap_review, snap_legacy, snap_mark])):
            with self.subTest(order=i):
                dst = self.peer(f"dst{i}")
                sync.merge(dst, [dict(r) for r in snap0])
                sync.merge(dst, [dict(r) for snap in order for r in snap])
                # The newest copy (the mark) carries no approval: a candidate again in every order.
                self.assertEqual(self.state(dst, mid)[:2], ("candidate", None))


    def _ordinary_approved(self):
        a, b = self.peer("a"), self.peer("b")
        mid = a.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                         meta={"candidate_kind": "preference"}).id
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        self.send(a, b)
        self.tick()
        return a, b, mid

    def test_newer_edit_of_an_ordinary_reviewed_row_wins(self):
        a, b, mid = self._ordinary_approved()
        a.update(mid, importance=0.25)
        self.send(a, b)
        self.assertEqual(b.get(mid).importance, 0.25)
        self.tick()
        a.update(mid, kind="fact", expires_at=self.t + 1000)
        self.send(a, b)
        self.assertEqual((b.get(mid).kind, b.get(mid).expires_at), ("fact", self.t + 1000))
        mine = {r["id"]: r for r in b.export()}[mid]
        theirs = {r["id"]: r for r in a.export()}[mid]
        for k in ("kind", "importance", "expires_at", "tags"):
            self.assertEqual(json.dumps(mine[k], sort_keys=True), json.dumps(theirs[k], sort_keys=True), k)

    def test_unreadable_approval_time_is_ignored_not_fatal(self):
        a = self.peer("a")
        mid = self.learn(a)
        other = a.remember("The synthetic deploy runs on Fridays.", scope="user").id
        recs = {r["id"]: r for r in a.export()}
        bad = {**recs[mid], "kind": "preference", "tags": "", "updated_at": self.t + 5,
               "meta": json.dumps({"review_only": True, "promoted_by": "review", "promoted_at": "unknown"})}
        good = {**recs[other], "content": "The synthetic deploy runs on Mondays.", "updated_at": self.t + 5}
        b = self.peer("b")
        self.send(a, b)
        sync.merge(b, [bad, good])
        self.assertEqual(self.state(b, mid)[0], "candidate")
        self.assertIn("Mondays", b.get(other).content)


    def test_edit_after_approval_wins_in_either_order(self):
        a = self.peer("a")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        review.promote(a, mid, by="review")
        snap_approved = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        a.update(mid, kind="fact")
        snap_edit = [json.loads(json.dumps(r)) for r in a.export()]
        for i, order in enumerate(([snap_approved, snap_edit], [snap_edit, snap_approved])):
            with self.subTest(order=i):
                dst = self.peer(f"dst{i}")
                sync.merge(dst, [dict(r) for r in snap0])
                sync.merge(dst, [dict(r) for snap in order for r in snap])
                self.assertEqual(self.state(dst, mid)[:2], ("candidate", None))

    def test_oversized_approval_time_is_ignored_not_fatal(self):
        a = self.peer("a")
        mid = self.learn(a)
        other = a.remember("The synthetic deploy runs on Fridays.", scope="user").id
        b = self.peer("b")
        self.send(a, b)
        recs = {r["id"]: r for r in a.export()}
        bad = {**recs[mid], "kind": "preference", "tags": "", "updated_at": self.t + 5,
               "meta": json.dumps({"review_only": True, "promoted_by": "review", "promoted_at": 10 ** 400})}
        good = {**recs[other], "content": "The synthetic deploy runs on Mondays.", "updated_at": self.t + 5}
        sync.merge(b, [bad, good])
        self.assertEqual(self.state(b, mid)[0], "candidate")
        self.assertIn("Mondays", b.get(other).content)


    def test_newer_pin_from_a_peer_that_missed_an_edit_wins_in_either_order(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        review.promote(a, mid, by="review")
        snap_approved = [json.loads(json.dumps(r)) for r in a.export()]
        self.send(a, b)
        self.tick()
        a.update(mid, kind="fact")
        snap_edit = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        b.update(mid, pinned=True)  # b never saw the edit: the newest write is b's
        snap_pin = [json.loads(json.dumps(r)) for r in b.export()]
        results = set()
        for i, order in enumerate(([snap_approved, snap_edit, snap_pin], [snap_approved, snap_pin, snap_edit],
                                   [snap_pin, snap_edit, snap_approved], [snap_edit, snap_pin, snap_approved])):
            with self.subTest(order=i):
                dst = self.peer(f"dst{i}")
                sync.merge(dst, [dict(r) for r in snap0])
                for snap in order:
                    sync.merge(dst, [dict(r) for r in snap])
                m = dst.get(mid)
                results.add((m.kind, m.pinned, m.meta.get("promoted_by")))
        self.assertEqual(results, {("candidate", True, None)})

    def test_approval_older_than_a_peer_delete_is_not_used(self):
        a = self.peer("a")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        review.promote(a, mid, by="review")
        approved = [json.loads(json.dumps(r)) for r in a.export()]
        deleted_at = self.t + 1
        self.tick(5)
        later = {**snap0[0], "pinned": True, "updated_at": self.t}  # a newer candidate copy outlives the delete
        dst = self.peer("dst")
        sync.merge(dst, [dict(r) for r in snap0])
        sync.merge(dst, [{"tombstone": mid, "deleted_at": deleted_at, "row_updated_at": approved[0]["updated_at"],
                          "scope": "user"}, later, *[dict(r) for r in approved]])
        m = dst.get(mid)
        self.assertIsNotNone(m)
        self.assertEqual(m.kind, "candidate")


    def test_pin_from_a_peer_that_missed_the_approval_converges_in_every_order(self):
        import itertools
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        snap_approved = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        a.update(mid, kind="fact")
        snap_edit = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        b.update(mid, pinned=True)  # b never saw the approval
        snap_pin = [json.loads(json.dumps(r)) for r in b.export()]
        results = set()
        for i, order in enumerate(itertools.permutations([snap_approved, snap_edit, snap_pin])):
            with self.subTest(order=i):
                dst = self.peer(f"dst{i}")
                sync.merge(dst, [dict(r) for r in snap0])
                for snap in order:
                    sync.merge(dst, [dict(r) for r in snap])
                for snap in order:  # replay changes nothing
                    sync.merge(dst, [dict(r) for r in snap])
                m = dst.get(mid)
                results.add((m.kind, m.pinned, m.meta.get("promoted_by")))
        self.assertEqual(results, {("candidate", True, None)})


    def test_approval_and_unapproved_copy_at_the_same_moment_stay_a_candidate(self):
        a, b = self.peer("a"), self.peer("b")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.send(a, b)
        self.tick()
        review.promote(a, mid, by="review")
        b.update(mid, pinned=True)
        snap_a = [json.loads(json.dumps(r)) for r in a.export()]
        snap_b = [json.loads(json.dumps(r)) for r in b.export()]
        snap_a[0]["updated_at"] = str(snap_b[0]["updated_at"])
        for i, order in enumerate(([snap_a, snap_b], [snap_b, snap_a])):
            for batch in (False, True):
                with self.subTest(order=i, batch=batch):
                    dst = self.peer(f"dst{i}{batch}")
                    sync.merge(dst, [dict(r) for r in snap0])
                    if batch:
                        sync.merge(dst, [dict(r) for snap in order for r in snap])
                    else:
                        for snap in order:
                            sync.merge(dst, [dict(r) for r in snap])
                    self.assertEqual(self.state(dst, mid)[:2], ("candidate", None))

    def test_candidate_expiry_is_the_earliest_any_copy_set(self):
        a = self.peer("a")
        mid = self.learn(a)
        base = next(iter(a.export()))
        early = {**base, "expires_at": self.t + 100, "updated_at": self.t + 1}
        late = {**base, "expires_at": self.t + 900, "updated_at": self.t + 2}
        newest = {**base, "expires_at": None, "updated_at": self.t + 3}
        seen = set()
        for i, order in enumerate(([early, late, newest], [late, early, newest], [newest, late, early])):
            dst = self.peer(f"dst{i}")
            for r in order:
                sync.merge(dst, [json.loads(json.dumps(r))])
            seen.add(dst.get(mid).expires_at)
        self.assertEqual(seen, {self.t + 100})


    def test_promotion_from_a_peer_that_missed_the_mark_never_stands_after_a_delete(self):
        src = self.peer("src")
        mid = src.remember(TEXT, scope="user", kind="candidate", tags=["candidate"], source="hermes:pre-compress",
                           meta={"candidate_kind": "preference"}).id
        snap0 = [json.loads(json.dumps(r)) for r in src.export()]
        legacy = self.peer("legacy")
        sync.merge(legacy, [dict(r) for r in snap0])
        self.tick()
        src.update(mid, meta={"review_only": True})
        marked = [json.loads(json.dumps(r)) for r in src.export()]
        self.tick()
        src.forget(mid, hard=True)
        tomb = [json.loads(json.dumps(r)) for r in sync.tombstone_records(src)]
        self.assertEqual(tomb[0]["review_only_scopes"], ["user"])
        self.tick()
        self.auto_promote(legacy, mid)
        legacy.update(mid, pinned=True)
        promo = [json.loads(json.dumps(r)) for r in legacy.export()]
        for name, steps in (("delete first", [tomb, promo]), ("promotion first", [promo, tomb]),
                            ("one batch", [tomb + promo])):
            with self.subTest(order=name):
                dst = self.peer("dst-" + name.replace(" ", "-"))
                self.assertIsNone(dst.get(mid))
                for step in steps:
                    sync.merge(dst, [dict(r) for r in step])
                for step in steps:
                    sync.merge(dst, [dict(r) for r in step])
                m = dst.get(mid)
                self.assertTrue(m is None or m.kind == "candidate", (m.kind, m.meta) if m else None)

    def test_rejected_record_never_narrows_a_delete(self):
        a = self.peer("a")
        mid = self.learn(a)
        snap0 = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        review.promote(a, mid, by="review")
        approved = [json.loads(json.dumps(r)) for r in a.export()]
        self.tick()
        tomb = {"tombstone": mid, "deleted_at": self.t, "row_updated_at": approved[0]["updated_at"],
                "scope": "user"}
        empty = {**approved[0], "content": "", "updated_at": self.t + 5}
        batch = self.peer("batch")
        sep = self.peer("separate")
        for s_ in (batch, sep):
            sync.merge(s_, [dict(r) for r in snap0])
        sync.merge(batch, [tomb, empty, *[dict(r) for r in approved]])
        for r in (tomb, empty, *approved):
            sync.merge(sep, [dict(r)])
        self.assertIsNone(sep.get(mid))
        self.assertIsNone(batch.get(mid))

    def test_keyed_record_rejected_by_newer_slot_does_not_narrow_a_delete(self):
        src, dst = self.peer("key-src"), self.peer("key-dst")
        mid = src.remember("The synthetic furnace uses oak.", scope="project/demo", key="fuel").id
        stale, = src.export()
        self.tick()
        src.forget(mid, hard=True)
        tomb, = sync.tombstone_records(src)
        self.tick(20)
        occupant = dst.remember("The synthetic furnace uses beech.", scope="project/demo", key="fuel").id
        squashed = {**stale, "content": "The synthetic furnace uses cedar.",
                    "updated_at": self.t - 1}
        sync.merge(dst, [tomb, squashed])
        self.assertTrue(dst.is_tombstoned(mid))
        self.assertIsNone(dst.get(mid))
        self.assertIsNone(dst.get(occupant).superseded_by)
        unseen = {**stale, "content": "The synthetic furnace uses birch."}
        sync.merge(dst, [{"tombstone": occupant, "scope": "project/demo", "deleted_at": self.t}, unseen])
        self.assertIsNone(dst.get(mid))

    def test_hard_delete_clears_local_approval_even_when_a_pin_survives(self):
        a, b = self.peer("pin-a"), self.peer("pin-b")
        mid = self.learn(a, embedding_owner="owner-token")
        self.send(a, b)
        self.tick()
        review.promote(a, mid)
        a.complete_embeddings("owner-token", "fake", [(mid, a.get(mid).content, b"\0" * 4)])
        self.assertTrue(a._q("SELECT 1 FROM vectors WHERE memory_id=?", [mid]))
        b.forget(mid, hard=True)
        tombs = sync.tombstone_records(b)
        self.tick()
        a.update(mid, pinned=True)
        sync.merge(a, tombs)
        self.assertEqual(self.state(a, mid), ("candidate", None, True))
        self.assertTrue(a.get(mid).pinned)
        self.assertFalse(a._q("SELECT 1 FROM vectors WHERE memory_id=?", [mid]))
        review.promote(a, mid)
        sync.merge(a, tombs)
        self.assertEqual(self.state(a, mid), ("preference", "review", True))

    def test_portable_snapshot_and_full_backup_restore(self):
        src, restored = self.peer("snap-src"), self.peer("snap-restored")
        deleted = src.remember("Review the synthetic blue terminals.", scope="user", kind="candidate",
                               source="hermes:session-end", meta={"candidate_kind": "fact"}).id
        src.forget(deleted, hard=True)
        mid = self.learn(src, embedding_owner="owner-token")
        review.promote(src, mid)
        data = json.loads(json.dumps([*src.export(portable=True), *sync.tombstone_records(src)]))
        self.assertEqual(restored.import_(data), 1)
        self.assertEqual(self.state(restored, mid), ("candidate", None, True))
        self.assertEqual(sync.tombstone_records(restored)[0]["review_only_scopes"], ["user"])
        self.assertNotIn("local_review", restored.get(mid).meta)
        bundle = self.root / "synthetic.bundle"
        sync.export_bundle(src, bundle, "synthetic-passphrase", scopes=["user"])
        self.assertEqual(sync.read_bundle(bundle, "synthetic-passphrase"), data)
        backup = self.peer("snap-full")
        with closing(sqlite3.connect(backup.path)) as target:
            src._conn.backup(target)
        backup.close()
        reopened = self.peer("snap-full")
        self.assertEqual(self.state(reopened, mid), ("preference", "review", True))
        self.assertEqual(reopened.pending_embeddings("owner-token"), [(mid, TEXT)])

    def test_revision_needs_approval_again_and_keeps_structured_lesson(self):
        src, dst = self.peer("lesson-src"), self.peer("lesson-dst")
        mid = self.learn(src, candidate_kind="lesson")
        review.promote(src, mid)
        lesson = {"steps": ["Recheck the tachometer"]}
        successor = src.update(mid, meta={"lesson": lesson}).id
        self.assertEqual(self.state(src, successor), ("candidate", None, True))
        self.assertEqual(src.get(successor).meta["lesson"], lesson)
        dst.import_(list(src.export(portable=True)))
        self.assertEqual(dst.get(successor).kind, "candidate")
        self.assertEqual(review.promote(dst, successor).meta["lesson"], lesson)
        self.assertEqual(dst.recall("tachometer")[0].id, successor)

    def test_local_supersession_waits_for_review_on_each_peer(self):
        src, dst = self.peer("correction-src"), self.peer("correction-dst")
        prior = src.remember("I prefer synthetic teal terminals.", scope="user").id
        mid = self.learn(src, supersedes=prior)
        review.promote(src, mid)
        self.assertEqual(src.get(prior).superseded_by, mid)
        sync.merge(dst, list(src.export(portable=True)))
        self.assertIsNone(dst.get(prior).superseded_by)
        self.assertEqual(dst.get(mid).kind, "candidate")
        self.tick()
        dst.update(prior, pinned=True)
        self.send(dst, src)
        self.assertTrue(src.get(prior).pinned)
        sync.merge(dst, list(src.export(portable=True)))
        self.assertIsNone(dst.get(prior).superseded_by)
        review.promote(dst, mid)
        self.assertEqual(dst.get(prior).superseded_by, mid)

    def test_deleted_payload_can_still_identify_a_review_only_note(self):
        src = self.peer("covered-src")
        mid = self.learn(src)
        marked, = src.export()
        marked = {**marked, "source": "hermes:pre-compress"}
        self.tick()
        tomb = {"tombstone": mid, "scope": "user", "deleted_at": self.t}
        older_peer = {**marked, "kind": "preference", "updated_at": self.t + 1,
                      "meta": {"candidate_kind": "preference", "promoted_by": "corroboration"}}
        for i, batches in enumerate(([[tomb, marked], [older_peer]], [[older_peer], [tomb, marked]])):
            dst = self.peer(f"covered-{i}")
            for batch in batches:
                sync.merge(dst, batch)
            self.assertEqual(self.state(dst, mid), ("candidate", None, True))


if __name__ == "__main__":
    unittest.main()
