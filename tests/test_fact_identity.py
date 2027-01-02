"""A search index can put two statements together without making them the same fact."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, review, sync
from teresis.hermes import TeresisMemoryProvider


class FactIdentityTest(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.db.close)

    def test_opposite_timing_is_neither_a_duplicate_nor_a_refinement(self):
        before = "Run the backup before deployment"
        after = "Run the backup after deployment"
        for i, (a, b) in enumerate((
            (before, after),
            (after, before),
            (before, "Run the backup AFTER deployment on staging"),
            ("Check logs before release and after restart", "Check logs after release and before restart"),
        )):
            with self.subTest(a=a, b=b):
                scope = f"p/{i}"
                self.db.remember(a, scope=scope)
                second = self.db.remember(b, scope=scope)
                self.assertEqual(second.status, "created")
                self.assertEqual({m.content for m in self.db.recall(a, scope=scope)}, {a, b})
                self.assertFalse(review.same_claim(a, b))

    def test_matching_timing_still_allows_repeats_and_added_detail(self):
        first = self.db.remember("Run the backup before deployment")
        repeat = self.db.remember("Run backup BEFORE the deployment")
        self.assertEqual(repeat.id, first.id)
        detail = self.db.remember("Run the backup before deployment on staging")
        self.assertEqual(detail.status, "refined")
        self.assertEqual(detail.replaced, [first.id])

    def test_search_stopwords_can_reverse_an_instruction(self):
        pairs = [
            ("Turn on automatic backups", "Turn off automatic backups"),
            ("Keep the timeout under 30 seconds", "Keep the timeout over 30 seconds"),
            ("Keep the timeout below 30 seconds", "Keep the timeout above 30 seconds"),
            ("Send the invoice from Alice to Bob", "Send the invoice to Alice from Bob"),
            ("Deploy only on Fridays", "Deploy on Fridays"),
            ("Archive logs but not reports", "Archive not logs but reports"),
        ]
        for i, (a, b) in enumerate(pairs):
            for first, second in ((a, b), (b, a)):
                with self.subTest(first=first, second=second):
                    scope = f"pair/{i}/{first == a}"
                    old = self.db.remember(first, scope=scope)
                    new = self.db.remember(second, scope=scope)
                    self.assertEqual(new.status, "created")
                    self.assertEqual(self.db.remember(first, scope=scope).id, old.id)
                    self.assertFalse(review.same_claim(first, second))

    def test_added_schedule_can_still_refine_an_instruction(self):
        first = self.db.remember("Turn on automatic backups")
        detail = self.db.remember("Turn on automatic backups on Mondays")
        self.assertEqual(detail.status, "refined")
        self.assertEqual(detail.replaced, [first.id])

    def test_changed_value_survives_exact_and_near_matching(self):
        pairs = [("< 5", "> 5"), ("<=5", "<5"), ("≤ 60", "≥ 60"), ("-1", "+1"),
                 ("!=0", "=0"), ("C++", "C#"), ("5%", "5"), ("0.5", "0,5"),
                 ("$10", "€10"), ("< 2 and 3", "2 and < 3")]
        for i, (old, new) in enumerate(pairs):
            for key in ("limit", None):
                with self.subTest(old=old, new=new, key=key):
                    scope = f"p/{i}/{key}"
                    a, b = "Atlas release limit " + old, "Atlas release limit " + new
                    first = self.db.remember(a, key=key, scope=scope)
                    self.assertIsNone(self.db.find(b, scope=scope))
                    second = self.db.remember(b, key=key, scope=scope)
                    self.assertNotEqual(first.id, second.id)
                    self.assertEqual(self.db.get(second.id).content, b)
                    self.assertEqual(self.db.find(b, scope=scope).id, second.id)
                    self.assertEqual(self.db.remember(b, key=key, scope=scope).id, second.id)
                    if key:
                        self.assertEqual(self.db.get(first.id).superseded_by, second.id)
                        self.assertIsNone(self.db.find(a, scope=scope))
                    self.assertFalse(review.same_claim(a, b))

    def test_surrounding_words_do_not_hide_a_changed_number(self):
        template = ("Atlas deploy retries at {} seconds when remote health probes fail after moving traffic "
                    "from billing API toward storage managed services that support all merchants across regions.")
        first = self.db.remember(template.format(45))
        second = self.db.remember(template.format(80))
        self.assertNotEqual(second.id, first.id)
        self.assertEqual(self.db.get(second.id).content, template.format(80))

    def test_find_checks_all_matches_in_the_bucket_and_respects_scope(self):
        self.db.import_([
            {"id": "earlier", "created_at": 1, "scope": "team", "content": "Atlas load < 5"},
            {"id": "later", "created_at": 2, "scope": "team", "content": "Atlas load > 5"},
            {"id": "remote", "created_at": 3, "scope": "other", "content": "Atlas load < 5"},
        ])
        self.assertEqual(self.db.find("Atlas load < 5", scope="team").id, "earlier")
        self.assertEqual(self.db.find("Atlas load < 5").id, "remote")
        self.assertEqual(self.db.remember("Atlas load > 5", scope="team").id, "later")

    def test_repeat_reinforces_the_right_slot(self):
        a = self.db.remember("Use C++", key="frontend")
        b = self.db.remember("Use C++", key="backend")
        repeat = self.db.remember("use   Ｃ++!", key="backend", pinned=True)
        self.assertEqual(repeat.id, b.id)
        self.assertTrue(self.db.get(b.id).pinned)
        self.assertFalse(self.db.get(a.id).pinned)

    def test_peer_copy_is_findable_without_inheriting_trust_for_edits(self):
        text = "Deploy on Fly.io!"
        local = self.db.remember(text, key="host", meta={"origin": "user-typed", "trust": "human"})
        record = next(self.db.export())
        record["updated_at"] += 10
        sync.merge(self.db, [record])
        self.assertEqual(self.db.get(local.id).meta["trust"], "human")
        self.assertEqual(self.db.find("deploy on fly.io").id, local.id)
        self.assertEqual(self.db.remember(text, key="host").id, local.id)
        record["updated_at"] += 10
        record["content"] = "Deploy on Fly/io!"
        sync.merge(self.db, [record])
        self.assertEqual(self.db.get(local.id).meta["trust"], "import")
        self.assertIsNone(self.db.find(text))

    def test_older_peer_index_still_finds_a_literal_repeat(self):
        text = "Deploy on Fly.io!"
        original = self.db.remember(text, key="host")
        legacy = hashlib.sha256(text.casefold().encode()).hexdigest()[:32]
        with self.db.transaction() as conn:
            conn.execute("UPDATE memories SET content_hash=? WHERE id=?", [legacy, original.id])
        self.assertEqual(self.db.find(text).id, original.id)
        self.assertEqual(self.db.remember(text, key="host").id, original.id)

    def test_branch_cannot_merge_an_opposite_limit(self):
        branches = self.db.branches("project/atlas")
        branches.fork("other")
        branches.remember("other", "Release if errors > 5", key="limit")
        self.db.remember("Release if errors < 5", scope="project/atlas", key="limit")
        self.assertEqual(branches.merge("other")["reason"], "contradiction")

    def test_hermes_does_not_drop_a_sign_or_corroborate_the_opposite(self):
        with tempfile.TemporaryDirectory() as home:
            provider = TeresisMemoryProvider(config={"db_path": str(Path(home) / "profile.db")})
            provider.initialize("session", hermes_home=home, agent_identity="writer", platform="cli")
            try:
                a, b = "Atlas offset limit -1", "Atlas offset limit 1"
                provider.on_memory_write("add", "memory", a)
                provider.on_memory_write("add", "memory", b)
                self.assertIsNotNone(provider._store.find(b))
                self.db.remember(a, kind="candidate")
                self.assertIsNone(review.find_candidate(self.db, b, "global"))
            finally:
                provider.shutdown()
