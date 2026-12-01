"""Claim polarity comparison across review, Hermes provider de-duplication, and MemoryStore.

Regression: polarity was compared on term_set (or omitted in store._near_duplicate), which drops
"not", "no" and contractions, so a negated correction was taken as a duplicate of the statement
it negates or counted as a corroborating sighting of a candidate.
"""

import tempfile
import unittest
from pathlib import Path

from teresis.hermes import TeresisMemoryProvider
from teresis.review import claim_relation, polarity, same_claim
from teresis.store import MemoryStore


class ClaimRelationTest(unittest.TestCase):
    def test_negation_is_a_different_claim(self):
        pairs = [
            ("We do not deploy on fridays to production", "We deploy on fridays to production"),
            ("I don't use tabs for Go code", "I use tabs for Go code"),
            ("No meetings before ten in the morning", "Meetings before ten in the morning"),
            ("Always run the linter before pushing", "Run the linter before pushing"),
            ("Never deploy on fridays to production", "Always deploy on fridays to production"),
            ("We are avoiding using tabs in the Atlas Go codebase", "We are using tabs in the Atlas Go codebase"),
            ("We stopped deploying on fridays to production", "We deploy on fridays to production"),
        ]
        for a, b in pairs:
            with self.subTest(a=a):
                self.assertFalse(same_claim(a, b))
                self.assertFalse(same_claim(b, a))
                self.assertIsNone(claim_relation(a, b, min_overlap=0.8))

    def test_same_polarity_spelled_differently_is_the_same_claim(self):
        self.assertTrue(same_claim("I don't use tabs for Go code", "I do not use tabs for Go code"))
        self.assertEqual(polarity("We dont deploy, it isn't allowed"), frozenset({"not"}))
        self.assertEqual(polarity("Editor uses 4-space tab stops"), frozenset())

    def test_paraphrase_numbers_and_prefix(self):
        self.assertTrue(same_claim("User: The staging database is atlas_stage", "The staging database is atlas_stage"))
        self.assertEqual(claim_relation("Atlas dev server listens on port 4321", "Atlas dev server listens on port 5000",
                                        min_overlap=0.8), "renumbered")
        self.assertFalse(same_claim("Atlas dev server listens on port 4321", "Atlas dev server listens on port 5000"))
        self.assertEqual(claim_relation("Atlas dev server listens on port 4321", "The Atlas dev server listens on port 4321",
                                        min_overlap=0.8), "same")
        self.assertIsNone(claim_relation("Atlas uses Postgres", "Billing runs on Stripe", min_overlap=0.8))
        self.assertTrue(same_claim("Ok", "ok"))
        self.assertFalse(same_claim("User: ok", "ok"))


class StoreNegationTest(unittest.TestCase):
    def test_negated_fact_is_not_dropped_as_duplicate_or_refinement(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            a = s.remember("We deploy on Fridays", scope="project/demo")
            b = s.remember("We do not deploy on Fridays", scope="project/demo")
            # Never a duplicate of the claim it negates; the claim ledger may supersede it.
            self.assertIn(b.status, ("created", "superseded"))
            self.assertNotEqual(b.id, a.id)
            self.assertIn(s.get(a.id).superseded_by, (None, b.id))
            self.assertIsNone(s.get(b.id).superseded_by)

            c = s.remember("We use Postgres for analytics", scope="project/demo")
            d = s.remember("We do not use Postgres for analytics on staging", scope="project/demo")
            self.assertEqual(d.status, "created")
            self.assertIsNone(s.get(c.id).superseded_by)

            e = s.remember("Prefers concise replies", scope="user")
            f = s.remember("Does not prefer concise replies", scope="user")
            self.assertIn(f.status, ("created", "superseded"))
            self.assertNotEqual(f.id, e.id)

            g = s.remember("We are using tabs in the Atlas Go codebase", scope="project/demo")
            h = s.remember("We are avoiding using tabs in the Atlas Go codebase", scope="project/demo")
            self.assertIn(h.status, ("created", "superseded"))
            self.assertNotEqual(h.id, g.id)
            self.assertIsNone(s.get(h.id).superseded_by)

    def test_same_polarity_duplicates_and_refinements_still_work(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            a = s.remember("We don't deploy on Fridays", scope="project/demo")
            b = s.remember("We do not deploy on Fridays", scope="project/demo")
            self.assertEqual(b.status, "duplicate")
            self.assertEqual(b.id, a.id)

            c = s.remember("Atlas runs on Postgres 16", scope="project/demo")
            d = s.remember("Atlas runs on Postgres 16 in us-east-1", scope="project/demo")
            self.assertEqual(d.status, "refined")
            self.assertEqual(s.get(c.id).superseded_by, d.id)

    def test_link_corrections_skips_already_negated_row(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            neg = s.remember("Billing does not run on Fly.io", scope="project/demo")
            pos = s.remember("Billing runs on Fly.io", scope="project/demo")
            corr = s.remember("Billing moved from Fly.io to Render", scope="project/demo")
            self.assertNotIn(corr.id, s.get(neg.id).meta.get("conflicts_with") or [])
            self.assertIn(corr.id, s.get(pos.id).meta.get("conflicts_with") or [])


class ProviderDedupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        home = Path(self.dir.name)
        self.p = TeresisMemoryProvider(config={"db_path": str(home / "m.db")})
        self.p.initialize("s1", hermes_home=str(home), agent_identity="dedup", platform="cli")
        self.addCleanup(self.p.shutdown)

    def active(self):
        return sorted(r["content"] for r in self.p._store.export()
                      if not r.get("superseded_by") and not r.get("deleted_at"))

    def test_opposite_statement_does_not_corroborate_a_candidate(self):
        self.p._config["auto_extract"] = True
        author = {"name": "Ryan", "role": "user", "is_bot": False}
        clock = [1_800_000_000.0]
        self.p._store.clock = lambda: clock[0]
        self.p.sync_turn("We decided the team does deploy on fridays to the production servers.", "ok",
                         session_id="s1", turn_author=author)
        clock[0] += 3 * 86400
        self.p.sync_turn("We decided the team does not deploy on fridays to the production servers.", "ok",
                         session_id="s2", turn_author=author)
        rows = [r for r in self.p._store.export() if r["kind"] != "episode"]
        self.assertEqual([r["kind"] for r in rows], ["candidate", "candidate"])
        self.assertTrue(all(len(r["meta"]["seen"]) == 1 for r in rows))
        clock[0] += 3 * 86400
        self.p.sync_turn("We decided the team does deploy on fridays to the production servers.", "ok",
                         session_id="s3", turn_author=author)
        rows = [r for r in self.p._store.export() if r["kind"] != "episode" and not r.get("superseded_by")]
        by_neg = {"not" in r["content"].lower(): r["kind"] for r in rows}
        self.assertEqual(by_neg, {False: "decision", True: "candidate"})

    def test_duplicates_and_renumbering_still_collapse(self):
        self.p.on_memory_write("add", "memory", "Atlas dev server listens on port 4321")
        self.p.on_memory_write("add", "memory", "The Atlas dev server listens on port 4321")
        self.assertEqual(self.active(), ["Atlas dev server listens on port 4321"])
        self.p.on_memory_write("add", "memory", "Atlas dev server listens on port 5000")
        self.assertEqual(self.active(), ["Atlas dev server listens on port 5000"])

    def test_avoiding_does_not_dedup_against_affirmative_in_provider(self):
        self.p.on_memory_write("add", "memory", "We are using tabs in the Atlas Go codebase")
        self.p.on_memory_write("add", "memory", "We are avoiding using tabs in the Atlas Go codebase")
        # The negation is kept (never folded into the affirmative); a correction may retire the old claim.
        self.assertIn("We are avoiding using tabs in the Atlas Go codebase", self.active())


if __name__ == "__main__":
    unittest.main()
