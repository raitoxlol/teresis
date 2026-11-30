import unittest

from bench.corrections import CASES
from teresis.claims import CUE, parse, relation
from teresis.store import MemoryStore


class ClaimParseTests(unittest.TestCase):
    def test_slots_and_cues(self):
        self.assertEqual(parse("Kestrel listens on port 4400").attribute, "port")
        self.assertEqual(parse("My editor is now helix").value, "helix")
        self.assertEqual(parse("I moved to Lisbon, I live in Lisbon now").attribute, "city")
        self.assertEqual(parse("The CI uses Python 3.12").value, "3.12")
        self.assertEqual(parse("We deploy on Thursdays").attribute, "deploy_day")
        self.assertEqual(parse("Atlas uses SQLite").attribute, "database")
        self.assertEqual(parse("No, it rotates every 90 days").attribute, "interval")
        self.assertEqual(parse("No, floor 5").attribute, "floor")
        self.assertEqual(parse("Actually lunch is at 1pm").attribute, "time")
        self.assertEqual(parse("No, the repo is on GitLab").attribute, "host")
        self.assertIsNotNone(CUE.search("Actually lunch is at 1pm"))
        self.assertIsNone(parse("Alice prefers dark mode"))

    def test_city_requires_capitalized_value(self):
        self.assertIsNone(parse("i live in lisbon"))


class ClaimRelationTests(unittest.TestCase):
    def test_every_corrections_benchmark_pair(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                got = relation(case["writes"][0], case["writes"][-1])
                if case["group"] == "lookalike":
                    self.assertIsNone(got)
                else:
                    self.assertEqual(got, "correct")

    def test_same_database_value_on_different_subjects_is_not_a_correction(self):
        self.assertIsNone(relation("Atlas uses Postgres", "Billing uses Postgres"))

    def test_unrelated_negation_is_not_a_correction(self):
        self.assertIsNone(relation("We deploy on Fridays", "I don't drink coffee"))

    def test_copula_value_change(self):
        self.assertEqual(
            relation("My artifact registry is in region eu", "My artifact registry is in region us"),
            "correct",
        )

    def test_copula_value_change_with_leading_cue(self):
        self.assertEqual(
            relation("The status page is hosted internally", "Correction: the status page is hosted externally"),
            "correct",
        )

    def test_city_lives_and_moved_to(self):
        self.assertEqual(relation("Mina lives in Porto", "Mina moved to Seoul"), "correct")

    def test_number_swap(self):
        self.assertEqual(relation("The renderer uses WebGL 1", "The renderer uses WebGL 2"), "correct")

    def test_copula_subjects_must_match(self):
        self.assertIsNone(relation("Alice is a designer", "Bob is a designer"))
        self.assertIsNone(relation("The backend is written in Go", "The CLI is written in Go"))
        self.assertIsNone(relation("Room 4 is booked", "Room 5 is free"))

    def test_numbered_series_are_not_corrections(self):
        self.assertIsNone(relation("Build step 0 compiles the crate", "Build step 1 compiles the crate"))
        self.assertIsNone(relation("unrelated beta row 0", "unrelated beta row 1"))

    def test_holdout_lookalike_shapes_are_not_corrections(self):
        pairs = [
            ("Sam has a dog named Rex", "Lee has a dog named Rex"),
            ("Grafana runs on port 3000", "Gitea runs on port 3000"),
            ("I speak Spanish", "I speak Japanese"),
            ("The billing service uses Postgres", "The analytics service uses DuckDB"),
        ]
        for old, new in pairs:
            with self.subTest(old=old, new=new):
                self.assertIsNone(relation(old, new))


class ClaimStoreTests(unittest.TestCase):
    def test_correction_supersedes_and_keeps_old_row_in_history(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("Kestrel listens on port 4400", scope="bench")
            new = store.remember("Kestrel listens on port 6600", scope="bench")
            self.assertEqual(new.status, "superseded")
            self.assertEqual(new.replaced, [old.id])
            old_row = store.get(old.id)
            self.assertIsNotNone(old_row)
            self.assertEqual(old_row.superseded_by, new.id)
        finally:
            store.close()

    def test_episodes_are_not_superseded_by_claim_relation(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("Kestrel listens on port 4400", scope="bench", kind="episode")
            new = store.remember("Kestrel listens on port 6600", scope="bench", kind="episode")
            self.assertEqual(new.status, "created")
            self.assertEqual(new.replaced, [])
            self.assertIsNone(store.get(old.id).superseded_by)
        finally:
            store.close()

    def test_keyed_path_is_unchanged(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("My editor is vim", scope="bench", key="user.editor")
            new = store.remember("My editor is now helix", scope="bench", key="user.editor")
            self.assertEqual(new.status, "superseded")
            self.assertEqual(new.replaced, [old.id])
            self.assertEqual(store.recall("what is my editor", scope="bench", k=1)[0].content, "My editor is now helix")
        finally:
            store.close()

    def test_candidates_are_not_superseded_by_claim_relation(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            first = store.remember("We deploy on Fridays", scope="bench", kind="candidate")
            second = store.remember("We do not deploy on Fridays", scope="bench", kind="candidate")
            self.assertEqual(second.status, "created")
            rows = [store.get(first.id), store.get(second.id)]
            self.assertTrue(all(row is not None and row.superseded_by is None for row in rows))
        finally:
            store.close()

    def test_editor_correction_is_explicitly_superseded_not_a_conflict(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            store.remember("The user's code editor is VS Code", scope="user")
            result = store.remember("The user's code editor is Neovim", scope="user")
            self.assertEqual(result.status, "superseded")
            self.assertEqual(store.conflicts("user"), [])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
