from __future__ import annotations

import os
import subprocess
import sys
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
    def test_lexical_commands_do_not_import_the_optional_accelerator(self) -> None:
        # Check even on a minimal installation, where the attempted import would fail silently.
        probe = """
import sys
class Trace:
    def find_spec(self, name, *args):
        if name == 'numpy':
            attempts.append(name)

attempts = []
sys.meta_path.insert(0, Trace())
from teresis import cli, embed
assert cli.main(['--db', ':memory:', 'resume']) == 0
assert not attempts, attempts
assert embed.top_k([1], [('record', embed.pack([1]))], 1) == [('record', 1.0)]
assert attempts == ['numpy'], attempts
"""
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        subprocess.run([sys.executable, "-S", "-c", probe], env=env, check=True,
                       stdout=subprocess.DEVNULL, timeout=15)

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

    def test_setup_hermes_without_db_keeps_the_private_profile_default(self) -> None:
        # Review blocker 2: no --db must not pin the standalone shared database.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".hermes").mkdir()
            with mock.patch("teresis.hermes_install.activate", return_value={
                "status": "configured", "profile": "work", "db": str(home / ".hermes/teresis/memory.db"),
            }) as act:
                setup(home, only=["hermes"], hermes_profile="work")
            act.assert_called_once_with("work", None, dry_run=False)

    def test_hermes_install_activate_defaults_to_default_profile(self) -> None:
        with mock.patch("teresis.hermes_install.activate", return_value={
            "status": "activated", "profile": "default", "db": "/tmp/memory.db", "capture_turns": "on",
        }) as act:
            rc = cli.main(["hermes", "install", "--activate"])
        self.assertEqual(rc, 0)
        act.assert_called_once_with("default", None, dry_run=False, capture_turns=None, import_existing=None)

    def test_sub_queries_skips_long_paragraphs(self) -> None:
        from teresis import text as T

        self.assertEqual(T.sub_queries("Compare Postgres and SQLite?"), ["Postgres", "SQLite"])
        long_para = (
            "In a long multi-sentence discussion about policy and engineering trade-offs, "
            "someone wrote between humans and China in the middle of a paragraph with "
            "extra context about databases, deployments, security, and budgets that "
            "exceeds a short comparison question by far."
        )
        self.assertEqual(T.sub_queries(long_para), [])

    def test_activate_auto_imports_existing_hermes_memories_on_first_install(self) -> None:
        from teresis.hermes_install import activate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "hermes-home"
            (home / "memories").mkdir(parents=True)
            (home / "config.yaml").write_text("memory:\n  provider: builtin\n", encoding="utf-8")
            (home / "memories" / "MEMORY.md").write_text("- Staging database listens on port 5432\n", encoding="utf-8")
            (home / "memories" / "USER.md").write_text("- Prefer pnpm over npm\n", encoding="utf-8")
            db = root / "memory.db"
            cfg_state: dict[str, object] = {}

            def fake_run(cmd, capture_output=True, text=True, timeout=30):
                sub = cmd[4]
                res = mock.Mock(returncode=0, stdout="", stderr="")
                if sub == "path":
                    res.stdout = str(home / "config.yaml")
                elif sub == "get":
                    key = cmd[5]
                    if key not in cfg_state:
                        res.returncode = 1
                        res.stderr = f"Config key not set: {key}"
                    else:
                        import json
                        res.stdout = json.dumps(cfg_state[key])
                elif sub == "set":
                    cfg_state[cmd[5]] = cmd[6]
                return res

            with mock.patch("shutil.which", return_value="/usr/bin/hermes"), \
                 mock.patch("subprocess.run", side_effect=fake_run):
                out = activate("default", db)

            self.assertEqual(out["status"], "configured")
            self.assertEqual(out["imported"]["created"], 2)
            self.assertEqual(out["imported"]["memory_entries"], 1)
            self.assertEqual(out["imported"]["user_entries"], 1)
            with MemoryStore(db, embedder=None) as store:
                hits = store.recall("staging database port", scope="hermes/default", inherit=False, touch=False)
                self.assertTrue(any("5432" in m.content for m in hits))
                uhits = store.recall("pnpm", scope="hermes/default/user", inherit=False, touch=False)
                self.assertTrue(any("pnpm" in m.content for m in uhits))


if __name__ == "__main__":
    unittest.main()
