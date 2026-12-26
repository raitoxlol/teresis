"""Approval and rejection are conditional on what the reviewer actually saw."""

import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, review, sync
from teresis.memory import RevisionConflict, _record_matches_revisions, revision_of


class ProposalRevisionTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        path = Path(home.name) / "joint.db"
        self.reader = MemoryStore(path, embedder=None)
        self.writer = MemoryStore(path, embedder=None)
        self.addCleanup(self.reader.close)
        self.addCleanup(self.writer.close)

    def propose(self, **meta):
        return self.writer.remember("The Atlas alarm uses port 9000", kind="candidate",
                                    meta={"candidate_kind": "fact", **meta}).id

    def test_changed_target_cannot_retire_an_unrelated_record(self):
        old = self.writer.remember("The Atlas alarm uses port 8000").id
        other = self.writer.remember("Keep the invoice in the work folder").id
        proposal = self.propose(supersedes=old)
        row, = review.queue(self.reader)
        self.writer.update(proposal, meta={"supersedes": other})
        for action in (review.promote, review.reject):
            with self.assertRaises(RevisionConflict):
                action(self.reader, proposal, expected_revision=row["revision"])
        self.assertEqual(self.reader.get(proposal).kind, "candidate")
        self.assertFalse(self.reader.get(other).retired)
        self.writer.update(proposal, meta={"supersedes": old})
        current, = review.queue(self.reader)
        review.promote(self.reader, proposal, expected_revision=current["revision"])
        self.assertEqual(self.writer.get(old).superseded_by, proposal)
        self.assertFalse(self.writer.get(other).retired)

    def test_proposed_kind_and_importance_change_the_revision_but_sightings_do_not(self):
        mid = self.propose()
        for change in ({"candidate_kind": "decision"}, {"candidate_importance": 0.85}):
            row, = review.queue(self.reader)
            self.writer.update(mid, meta=change)
            with self.assertRaises(RevisionConflict):
                review.promote(self.reader, mid, expected_revision=row["revision"])
        row, = review.queue(self.reader)
        self.writer.update(mid, meta=review.add_sighting({}, "chat", 10))
        self.reader.recall("Atlas")
        approved = review.promote(self.reader, mid, expected_revision=row["revision"])
        self.assertEqual((approved.kind, approved.importance), ("decision", 0.85))

    def test_default_kind_shown_is_the_kind_approved(self):
        mid = self.writer.remember("Watch the west entrance", kind="candidate").id
        row, = review.queue(self.reader)
        approved = review.promote(self.reader, mid, expected_revision=row["revision"])
        self.assertEqual(row["intended_kind"], approved.kind)
        self.assertEqual(approved.kind, "fact")

    def test_approval_honors_explicit_zero_and_refuses_malformed_changes(self):
        invalid = [{"supersedes": ["another"]}, {"candidate_importance": -1},
                   {"candidate_kind": ["fact"]}, {"candidate_importance": "nan"}]
        for i, change in enumerate(invalid):
            with self.subTest(change=change):
                mid = self.writer.remember("Keep the original", kind="candidate", meta=change, scope=str(i)).id
                with self.assertRaises(ValueError):
                    review.promote(self.reader, mid)
                self.assertEqual(self.reader.get(mid).kind, "candidate")
        mid = self.propose(candidate_importance=0)
        self.assertEqual(review.promote(self.reader, mid).importance, 0)

    def test_a_proposal_cannot_retire_itself(self):
        mid = self.propose()
        self.writer.update(mid, meta={"supersedes": mid})
        with self.assertRaises(ValueError):
            review.promote(self.reader, mid)
        self.assertEqual(self.reader.get(mid).kind, "candidate")
        self.assertFalse(self.reader.get(mid).retired)

    def test_old_revisions_only_apply_within_the_original_sync_cutoff(self):
        mid = self.propose()
        m = self.reader.get(mid)
        old = revision_of(mid, m.scope, m.kind, m.key, m.content, m.tags, False, None, None,
                          importance=m.importance, provenance=(None, None, None), expiry_author=(None, None))
        self.assertNotEqual(old, m.revision)
        self.assertIn(old, m.legacy_revisions)
        hashes = frozenset({old})
        bound = {old: m.updated_at}
        self.assertTrue(_record_matches_revisions(m.to_dict(), hashes, bound, 0))
        self.writer.update(mid, meta={"candidate_kind": "decision"})
        changed = self.reader.get(mid).to_dict()
        changed["updated_at"] = m.updated_at + 10
        self.assertFalse(_record_matches_revisions(changed, hashes, bound, 0))

    def test_remote_change_to_proposed_importance_needs_review_again(self):
        mid = self.propose(review_only=True, candidate_importance=0.65)
        record = next(self.writer.export(portable=True))
        review.promote(self.reader, mid)
        record["updated_at"] += 20
        record["meta"]["candidate_importance"] = 0.95
        sync.merge(self.reader, [record])
        self.assertEqual(self.reader.get(mid).kind, "candidate")
        row, = review.queue(self.reader)
        self.assertEqual(review.promote(self.reader, mid, expected_revision=row["revision"]).importance, 0.95)
