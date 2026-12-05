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
                if case["group"] == "lookalike" or case["id"] == "value-db":
                    self.assertIsNone(got)
                else:
                    self.assertEqual(got, "correct")

    def test_same_database_value_on_different_subjects_is_not_a_correction(self):
        self.assertIsNone(relation("Atlas uses Postgres", "Billing uses Postgres"))

    def test_unrelated_negation_is_not_a_correction(self):
        self.assertIsNone(relation("We deploy on Fridays", "I don't drink coffee"))

    def test_copula_value_change(self):
        self.assertEqual(
            relation("My artifact registry is in region eu", "Actually my artifact registry is in region us"),
            "correct",
        )

    def test_copula_value_change_needs_a_cue(self):
        self.assertIsNone(
            relation("My artifact registry is in region eu", "My artifact registry is in region us")
        )

    def test_copula_value_change_with_leading_cue(self):
        self.assertEqual(
            relation("The status page is hosted internally", "Correction: the status page is hosted externally"),
            "correct",
        )

    def test_city_lives_and_moved_to(self):
        self.assertEqual(relation("Mina lives in Porto", "Mina moved to Seoul"), "correct")

    def test_host_value_change_needs_a_cue(self):
        self.assertIsNone(relation("The repo is on GitHub", "The repo is on GitLab"))
        self.assertEqual(relation("The repo is on GitHub", "No, the repo is on GitLab"), "correct")

    def test_number_swap(self):
        self.assertEqual(relation("The renderer uses WebGL 1", "The renderer uses WebGL 2"), "correct")
        # A trailing cue is not part of the claim.
        self.assertEqual(relation("The staging database runs Postgres 15", "The staging database runs Postgres 17 now"),
                         "correct")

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


    def test_slot_value_change_with_polarity_change_is_not_a_correction(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("Kestrel listens on port 4400", scope="user")
            new = store.remember("Kestrel does not listen on port 6600", scope="user")
            self.assertEqual(new.status, "created")
            self.assertIsNone(new.correction)
            self.assertIsNone(store.get(old.id).superseded_by)
            self.assertEqual(
                {m.content for m in store.recall("", scope="user", k=10, touch=False)},
                {"Kestrel listens on port 4400", "Kestrel does not listen on port 6600"},
            )
        finally:
            store.close()

    def test_additive_database_value_change_needs_a_cue(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("The staging cluster uses Postgres", scope="user")
            new = store.remember("The staging cluster uses Redis", scope="user")
            self.assertEqual(new.status, "created")
            self.assertIsNone(store.get(old.id).superseded_by)
            self.assertEqual(len(store.recall("", scope="user", k=10, touch=False)), 2)
        finally:
            store.close()

    def test_copula_independent_attributes_are_not_a_correction_without_cue(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("My office is quiet", scope="user")
            new = store.remember("My office is bright", scope="user")
            self.assertEqual(new.status, "created")
            self.assertIsNone(store.get(old.id).superseded_by)
            self.assertEqual(len(store.recall("", scope="user", k=10, touch=False)), 2)
        finally:
            store.close()

    def test_copula_independent_attributes_correct_with_cue(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("My office is quiet", scope="user")
            new = store.remember("Actually my office is loud", scope="user")
            self.assertEqual(new.status, "superseded")
            self.assertEqual(store.get(old.id).superseded_by, new.id)
        finally:
            store.close()

    def test_ambiguous_cue_only_correction_does_not_pick_a_subject(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            office = store.remember("The office is on floor 3", scope="user")
            annex = store.remember("The annex is on floor 4", scope="user")
            new = store.remember("No, floor 5", scope="user")
            self.assertEqual(new.status, "created")
            self.assertIsNone(store.get(office.id).superseded_by)
            self.assertIsNone(store.get(annex.id).superseded_by)
        finally:
            store.close()

    def test_cue_correction_without_lexical_overlap_still_finds_recent_row(self):
        for old_text, new_text in (
            ("I live in Paris", "I moved to Lisbon"),
            ("Lunch is at noon", "Actually, it's at 1pm"),
        ):
            with self.subTest(old_text=old_text):
                store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
                try:
                    old = store.remember(old_text, scope="user")
                    new = store.remember(new_text, scope="user")
                    self.assertEqual(new.status, "superseded")
                    self.assertEqual(store.get(old.id).superseded_by, new.id)
                finally:
                    store.close()

    def test_negative_rephrasing_is_not_a_correction(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("The team never deploys on Fridays", scope="user")
            new = store.remember("The team does not deploy on Fridays", scope="user")
            self.assertEqual(new.status, "created")
            self.assertIsNone(new.correction)
            self.assertIsNone(store.get(old.id).superseded_by)
        finally:
            store.close()

    def test_no_longer_and_anymore_negations_correct_positive_claims(self):
        for old_text, new_text in (
            ("We deploy on Fridays", "We no longer deploy on Fridays"),
            ("I drink coffee", "I don't drink coffee anymore"),
        ):
            with self.subTest(new_text=new_text):
                store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
                try:
                    old = store.remember(old_text, scope="user")
                    new = store.remember(new_text, scope="user")
                    self.assertEqual(new.status, "superseded")
                    self.assertEqual(store.get(old.id).superseded_by, new.id)
                finally:
                    store.close()

    def test_multiword_city_values_correct(self):
        for old_text, new_text, old_city, new_city in (
            ("Maya lives in New York", "Maya moved to New Jersey", "new york", "new jersey"),
            ("Maya lives in São Paulo", "Maya moved to São Carlos", "são paulo", "são carlos"),
        ):
            with self.subTest(new_text=new_text):
                store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
                try:
                    old = store.remember(old_text, scope="user")
                    new = store.remember(new_text, scope="user")
                    self.assertEqual(new.status, "superseded")
                    self.assertEqual(new.correction, f"city {old_city} → {new_city}")
                    self.assertEqual(store.get(old.id).superseded_by, new.id)
                finally:
                    store.close()

    def test_editor_trailing_punctuation_is_not_part_of_the_value(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000000.0)
        try:
            old = store.remember("My editor is vim.", scope="user")
            new = store.remember("My editor is now vim", scope="user")
            self.assertNotEqual(new.status, "superseded")
            self.assertIsNone(new.correction)
            self.assertIsNone(store.get(old.id).superseded_by)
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
