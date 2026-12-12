import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore


class ConflictResolveTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = Path(self.d.name) / "c.db"
        self.store = MemoryStore(self.path, embedder=None)
        self.older = self.store.remember("Atlas deployment uses PostgreSQL in production", scope="project/c")
        self.newer = self.store.remember("Atlas deployment uses SQLite in production", scope="project/c")

    def tearDown(self):
        self.store.close()
        self.d.cleanup()

    def test_dismissal_hides_pair_survives_restart_and_keeps_recall(self):
        self.assertEqual(len(self.store.conflicts("project/c")), 1)
        version = self.store._q("PRAGMA user_version")[0][0]
        self.assertTrue(self.store.dismiss_conflict(self.older.id, self.newer.id))
        self.assertFalse(self.store.dismiss_conflict(self.newer.id, self.older.id))  # order does not matter
        self.assertEqual(self.store.conflicts("project/c"), [])
        self.assertEqual(self.store._q("PRAGMA user_version")[0][0], version)
        self.store.close()
        self.store = MemoryStore(self.path, embedder=None)
        self.assertEqual(self.store.conflicts("project/c"), [])
        ids = {h.id for h in self.store.recall("Atlas deployment production", scope="project/c")}
        self.assertEqual(ids, {self.older.id, self.newer.id})
        with self.assertRaises(ValueError):
            self.store.dismiss_conflict(self.older.id, self.older.id)

    def test_owner_cli_lists_and_conditionally_reopens_one_kept_pair(self):
        def cli(*args, code=0, path=self.path):
            env = {"HOME": self.d.name, "PATH": os.environ["PATH"],
                   "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
            p = subprocess.run([sys.executable, "-m", "teresis", "--db", str(path), *args],
                               env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
            self.assertNotIn("Traceback", p.stderr)
            return p.stdout if not code else p.stderr

        missing = self.path.with_name("unopened.db")
        for args in (("--token", "secret"), ("--reopen", "a", "b"), ("--offset", "1"),
                     ("--kept", "--reopen", "a", "b", "--token", "invalid")):
            cli("conflicts", *args, path=missing, code=2)
        cli("--client", "worker", "conflicts", "--kept", path=missing, code=2)
        self.assertEqual(json.loads(cli("conflicts", "--kept", "--json", path=missing)), [])
        self.assertFalse(missing.exists())

        a, b = self.older.id, self.newer.id
        self.store.dismiss_conflict(a, b)
        self.assertEqual(json.loads(cli("conflicts", "--json")), [])
        self.assertEqual(json.loads(cli("conflicts", "--kept", "--offset", "1", "--json")), [])
        pair, = json.loads(cli("conflicts", "--kept", "-s", "project/c", "--json"))
        self.assertEqual({pair["newer"]["id"], pair["older"]["id"]}, {a, b})
        self.assertIn(pair["token"], cli("conflicts", "--kept"))
        command = ["conflicts", "--reopen", b, a, "--token", pair["token"]]
        self.assertIn("changed", cli(*command, "-s", "other", code=1))
        self.assertTrue(self.store.conflict_dismissed(a, b))
        self.assertEqual(json.loads(cli(*command, "--json")), {"reopened": True})
        self.assertIn("changed", cli(*command, code=1))
        self.assertIn("similarity", json.loads(cli("conflicts", "--json"))[0])
        self.assertFalse(self.store.conflict_dismissed(a, b))

    def test_resolution_checks_liveness_under_the_same_write_lock_as_the_change(self):
        s = self.store
        s.clock = lambda: 1_900_000_000
        scoped = s.remember("Atlas uses local storage", scope="project/c", ttl_days=1)
        s.clock = lambda: 1_900_086_400
        for action in ("keep", "dismiss"):
            with self.assertRaises(KeyError):
                s.resolve_conflict(scoped.id, self.newer.id, action=action)
        self.assertFalse(s.get(self.newer.id).retired)
        self.assertFalse(s.conflict_dismissed(scoped.id, self.newer.id))
        checked = []

        def allowed(scope):
            checked.append((scope, s._conn.in_transaction))
            return True

        s.resolve_conflict(self.newer.id, self.older.id, allowed=allowed)
        self.assertEqual(checked, [("project/c", True)] * 2)
        self.assertEqual(s.get(self.older.id).superseded_by, self.newer.id)

    def test_dismissal_is_per_pair(self):
        self.store.dismiss_conflict(self.older.id, self.newer.id)
        third = self.store.remember("Atlas deployment uses MySQL in production", scope="project/c")
        pairs = {frozenset((p["newer"]["id"], p["older"]["id"])) for p in self.store.conflicts("project/c")}
        self.assertEqual(pairs, {frozenset((third.id, self.older.id)), frozenset((third.id, self.newer.id))})

    def test_hard_forget_drops_dismissal(self):
        self.store.dismiss_conflict(self.older.id, self.newer.id)
        self.store.forget(self.older.id, hard=True)
        self.assertEqual(self.store._q("SELECT count(*) FROM conflict_dismissals")[0][0], 0)


if __name__ == "__main__":
    unittest.main()
