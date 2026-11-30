"""One claim comparison for candidate merging (review) and provider de-duplication (hermes).

Regression: polarity was compared on term_set, which drops "not", "no" and contractions, so a
negated correction was taken as a duplicate of the statement it corrects.
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from teresis.hermes import TeresisMemoryProvider  # noqa: E402
from teresis.review import claim_relation, polarity, same_claim  # noqa: E402


class ClaimRelationTest(unittest.TestCase):
    def test_negation_is_a_different_claim(self):
        pairs = [
            ("We do not deploy on fridays to production", "We deploy on fridays to production"),
            ("I don't use tabs for Go code", "I use tabs for Go code"),
            ("No meetings before ten in the morning", "Meetings before ten in the morning"),
            ("Always run the linter before pushing", "Run the linter before pushing"),
            ("Never deploy on fridays to production", "Always deploy on fridays to production"),
        ]
        for a, b in pairs:
            with self.subTest(a=a):
                self.assertFalse(same_claim(a, b))
                self.assertFalse(same_claim(b, a))
                self.assertIsNone(claim_relation(a, b, min_overlap=0.8))

    def test_same_polarity_spelled_differently_is_the_same_claim(self):
        self.assertTrue(same_claim("I don't use tabs for Go code", "I do not use tabs for Go code"))
        self.assertEqual(polarity("We dont deploy, it isn't allowed"), frozenset({"not"}))

    def test_paraphrase_numbers_and_prefix(self):
        self.assertTrue(same_claim("User: The staging database is atlas_stage", "The staging database is atlas_stage"))
        self.assertEqual(claim_relation("Atlas dev server listens on port 4321", "Atlas dev server listens on port 5000",
                                        min_overlap=0.8), "renumbered")
        self.assertFalse(same_claim("Atlas dev server listens on port 4321", "Atlas dev server listens on port 5000"))
        self.assertEqual(claim_relation("Atlas dev server listens on port 4321", "The Atlas dev server listens on port 4321",
                                        min_overlap=0.8), "same")
        self.assertIsNone(claim_relation("Atlas uses Postgres", "Billing runs on Stripe", min_overlap=0.8))
        # Short texts fall back to exact (case-insensitive) equality, prefix included.
        self.assertTrue(same_claim("Ok", "ok"))
        self.assertFalse(same_claim("User: ok", "ok"))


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
        # Two sightings in distinct sessions on distinct days promote a candidate. A later
        # negation of the claim must not count as the second sighting.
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
        positive = next(r for r in rows if "does deploy" in r["content"])
        negative = next(r for r in rows if "does not deploy" in r["content"])
        self.assertEqual(len(positive["meta"]["seen"]), 1)
        self.assertEqual(len(negative["meta"]["seen"]), 1)
        # The same claim restated does corroborate it.
        clock[0] += 3 * 86400
        self.p.sync_turn("We decided the team does deploy on fridays to the production servers.", "ok",
                         session_id="s3", turn_author=author)
        active = [r for r in self.p._store.export()
                  if r["kind"] != "episode" and not r.get("superseded_by") and not r.get("deleted_at")]
        self.assertEqual([r["kind"] for r in active], ["candidate"])
        self.assertIn("does deploy", active[0]["content"])

    def test_duplicates_and_renumbering_still_collapse(self):
        self.p.on_memory_write("add", "memory", "Atlas dev server listens on port 4321")
        self.p.on_memory_write("add", "memory", "The Atlas dev server listens on port 4321")
        self.assertEqual(self.active(), ["Atlas dev server listens on port 4321"])
        self.p.on_memory_write("add", "memory", "Atlas dev server listens on port 5000")
        self.assertEqual(self.active(), ["Atlas dev server listens on port 5000"])


if __name__ == "__main__":
    unittest.main()
