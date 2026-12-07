from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import MemoryStore, cli
from teresis.doctor import setup


class _StubEmbedder:
    name = "stub:dim4"

    def __init__(self, table: dict[str, list[float]]):
        self.table = table

    def embed(self, texts):
        return [self.table.get(t, [0.25, 0.25, 0.25, 0.25]) for t in texts]


class VectorCacheAndFusionTests(unittest.TestCase):
    def test_vector_index_is_scope_isolated_and_invalidates_on_write_and_forget(self) -> None:
        vecs = {
            "alpha secret": [1.0, 0.0, 0.0, 0.0],
            "beta public": [0.99, 0.1, 0.0, 0.0],
            "gamma added": [1.0, 0.0, 0.0, 0.0],
            "find alpha": [1.0, 0.0, 0.0, 0.0],
        }
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "m.db", embedder=_StubEmbedder(vecs))
            try:
                a = store.remember("alpha secret", scope="project/a")
                b = store.remember("beta public", scope="project/b")
                hits_b = store.recall("find alpha", scope="project/b", inherit=False, k=5, touch=False)
                self.assertEqual([m.id for m in hits_b], [b.id])
                self.assertEqual(len(store._vector_index_cache), 1)

                # Adding a new memory in project/b invalidates the cache via generation change.
                g = store.remember("gamma added", scope="project/b")
                hits_b2 = store.recall("find alpha", scope="project/b", inherit=False, k=5, touch=False)
                self.assertEqual(hits_b2[0].id, g.id)

                # Hard-forgetting clears the vector cache and removes the row.
                store.forget(g.id, hard=True)
                self.assertEqual(len(store._vector_index_cache), 0)
                hits_b3 = store.recall("find alpha", scope="project/b", inherit=False, k=5, touch=False)
                self.assertEqual([m.id for m in hits_b3], [b.id])
                self.assertNotIn(a.id, [m.id for m in hits_b3])
            finally:
                store.close()

    def test_vector_index_matches_uncached_top_k(self) -> None:
        from teresis import embed as _embed

        rows = [
            ("m1", _embed.pack([1.0, 0.0, 0.0, 0.0])),
            ("m2", _embed.pack([0.8, 0.6, 0.0, 0.0])),
            ("m3", _embed.pack([0.0, 1.0, 0.0, 0.0])),
            ("m4", _embed.pack([0.6, 0.8, 0.0, 0.0])),
        ]
        q = [0.9, 0.1, 0.0, 0.0]
        idx = _embed.VectorIndex(rows)
        self.assertEqual([m for m, _ in idx.top_k(q, 3)], [m for m, _ in _embed.top_k(q, rows, 3)])


class HermesSetupUXTests(unittest.TestCase):
    def test_setup_with_hermes_profile_activates_in_one_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".hermes").mkdir()
            db = home / "memory.db"
            with mock.patch("teresis.hermes_install.activate", return_value={
                "status": "activated", "profile": "default", "db": str(db),
            }) as act:
                rows = setup(home, db=db, only=["hermes"], hermes_profile="default")
            act.assert_called_once_with("default", db.resolve(), dry_run=False)
            self.assertEqual(rows[0]["status"], "configured")
            self.assertIn("activated: profile default", rows[0]["detail"])

    def test_hermes_install_activate_defaults_to_default_profile(self) -> None:
        with mock.patch("teresis.hermes_install.activate", return_value={
            "status": "activated", "profile": "default", "db": "/tmp/memory.db", "capture_turns": "on",
        }) as act:
            rc = cli.main(["hermes", "install", "--activate"])
        self.assertEqual(rc, 0)
        act.assert_called_once_with("default", None, dry_run=False, capture_turns=None)


if __name__ == "__main__":
    unittest.main()
