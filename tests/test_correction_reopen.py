"""Keep a corrected fact reachable under its project key across sessions."""
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore
from teresis.store import AmbiguousKey

SCOPE = "project/kestrel"
KEY = "api.port"
URI = f"memory://{SCOPE}/{KEY}"


class CorrectionReopenTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "memory.db"

    def connect(self):
        return MemoryStore(self.path, embedder=None, reranker=None)

    def test_automatic_correction_remains_addressable_and_replaceable(self):
        with self.connect() as store:
            other = store.remember("Kestrel listens on port 5500", scope="project/other", key=KEY)
            original = store.remember("Kestrel listens on port 4400", scope=SCOPE, key=KEY, ttl_days=1)
            correction = store.remember("Kestrel listens on port 6600", scope=SCOPE)
            self.assertEqual(correction.replaced, [original.id])
        with self.connect() as store:
            self.assertEqual(store.resolve_uri(URI), store.get(correction.id))
            latest = store.remember("Kestrel listens on port 8800", scope=SCOPE, key=KEY)
            self.assertEqual(latest.replaced, [correction.id])
        with self.connect() as store:
            self.assertEqual([m.id for m in store.history(scope=SCOPE, key=KEY)],
                             [original.id, correction.id, latest.id])
            self.assertEqual(store.resolve_uri(URI).expires_at, store.get(original.id).expires_at)
            self.assertEqual([m.id for m in store.recall("Kestrel port", scope=SCOPE)], [latest.id])
            self.assertEqual(store.resolve_uri(f"memory://project/other/{KEY}").id, other.id)

    def test_refinement_retains_the_key(self):
        with self.connect() as store:
            store.remember("Atlas runs on Postgres 16", scope=SCOPE, key="db.engine")
            refined = store.remember("Atlas runs on Postgres 16 in us-east-1", scope=SCOPE)
            self.assertEqual(refined.status, "refined")
        with self.connect() as store:
            self.assertEqual(store.resolve_uri(f"memory://{SCOPE}/db.engine"), store.get(refined.id))

    def test_explicit_replacement_can_remove_the_key(self):
        with self.connect() as store:
            old = store.remember("Kestrel listens on port 4400", scope=SCOPE, key=KEY)
            new = store.remember("Kestrel listens on port 6600", scope=SCOPE, replaces=old.id)
        with self.connect() as store:
            self.assertIsNone(store.resolve_uri(URI))
            self.assertIsNone(store.get(new.id).key)
            self.assertEqual(store.get(old.id).superseded_by, new.id)

    def test_reassertion_resolves_competing_imports_but_conditional_edit_does_not(self):
        with self.connect() as store:
            store.import_([dict(id=str(port), key=KEY, scope=SCOPE, created_at=port,
                                content=f"Kestrel listens on port {port}") for port in (4400, 6600)])
            old = store.get("4400")
            with self.assertRaises(AmbiguousKey):
                store.update(old.id, content="Kestrel listens on port 8800", expected_revision=old.revision)
            chosen = store.remember(old.content, scope=SCOPE, key=KEY)
            self.assertCountEqual(chosen.replaced, ["4400", "6600"])
        with self.connect() as store:
            self.assertEqual(store.resolve_uri(URI), store.get(chosen.id))
            self.assertEqual([m.id for m in store.keyed_facts(SCOPE)], [chosen.id])
            repeated = store.remember(old.content, scope=SCOPE, key=KEY)
            self.assertEqual((repeated.status, repeated.id), ("duplicate", chosen.id))
