"""`teresis backup`: an online, consistent snapshot of the whole SQLite file."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import cli
from teresis.store import MemoryStore


class BackupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db = self.tmp / "m.db"
        store = MemoryStore(str(self.db), embedder=None, reranker=None)
        store.remember("Atlas uses PostgreSQL 16", scope="project/atlas", key="atlas.database")
        store.remember("Nils runs the backups", scope="global")
        store.link(store.recall("PostgreSQL", scope="project/atlas", k=1)[0].id, "postgresql")
        store.close()

    def run_cli(self, *args: str):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["--db", str(self.db), "backup", *args])
        return rc, out.getvalue(), err.getvalue()

    def test_backup_copies_everything_and_passes_quick_check(self):
        target = self.tmp / "copy.db"
        rc, out, _ = self.run_cli("--out", str(target))
        self.assertEqual(rc, 0)
        self.assertIn(str(target), out)
        self.assertIn("quick_check ok", out)
        copy = MemoryStore(str(target), embedder=None, reranker=None)
        try:
            hits = copy.recall("PostgreSQL", scope="project/atlas", k=3)
            self.assertTrue(any("PostgreSQL 16" in m.content for m in hits))
            self.assertEqual(copy.stats()["total"], 2)
            names = [e["name"] for hit in hits for e in copy.entities_for(hit.id)]
            self.assertIn("postgresql", names)
        finally:
            copy.close()
        conn = sqlite3.connect(str(target))
        try:
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            conn.close()

    def test_refuses_to_overwrite_without_force(self):
        target = self.tmp / "copy.db"
        target.write_bytes(b"sentinel")
        rc, _, err = self.run_cli("--out", str(target))
        self.assertEqual(rc, 1)
        self.assertIn("--force", err)
        self.assertEqual(target.read_bytes(), b"sentinel")
        rc, out, _ = self.run_cli("--out", str(target), "--force")
        self.assertEqual(rc, 0)
        self.assertNotEqual(target.read_bytes(), b"sentinel")

    def test_refuses_to_replace_the_live_database(self):
        for args in (("--out", str(self.db)), ("--out", str(self.db), "--force")):
            rc, _, err = self.run_cli(*args)
            self.assertEqual(rc, 1)
            self.assertIn("itself", err)
        store = MemoryStore(str(self.db), embedder=None, reranker=None)
        try:
            self.assertEqual(store.stats()["total"], 2)
        finally:
            store.close()

    def test_refuses_a_symlink_target(self):
        link = self.tmp / "link.db"
        link.symlink_to(self.tmp / "elsewhere.db")
        rc, _, err = self.run_cli("--out", str(link), "--force")
        self.assertEqual(rc, 1)
        self.assertIn("symlink", err)
        self.assertFalse((self.tmp / "elsewhere.db").exists())

    def test_missing_database_is_an_error_not_an_empty_backup(self):
        missing = self.tmp / "missing.db"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["--db", str(missing), "backup", "--out", str(self.tmp / "x.db")])
        self.assertEqual(rc, 1)
        self.assertIn("no database", err.getvalue())
        self.assertFalse((self.tmp / "x.db").exists())
        self.assertFalse(missing.exists())

    def test_json_output(self):
        target = self.tmp / "copy.db"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["--db", str(self.db), "--json", "backup", "--out", str(target)])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual((payload["path"], payload["quick_check"]), (str(target), "ok"))
        self.assertEqual(payload["bytes"], target.stat().st_size)

    def test_backup_is_consistent_while_an_agent_writes(self):
        # A writer holding an open transaction neither blocks the backup nor leaks into it.
        writer = sqlite3.connect(str(self.db), isolation_level=None, timeout=30)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO memories (id, scope, kind, content, content_hash, created_at,"
                           " updated_at) VALUES ('uncommitted', 'global', 'fact', 'not yet committed',"
                           " 'x', 1, 1)")
            target = self.tmp / "during.db"
            rc, out, _ = self.run_cli("--out", str(target))
            self.assertEqual(rc, 0, out)
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        conn = sqlite3.connect(str(target))
        try:
            ids = [r[0] for r in conn.execute("SELECT id FROM memories")]
        finally:
            conn.close()
        self.assertNotIn("uncommitted", ids)
        self.assertEqual(len(ids), 2)

    def test_parent_directory_is_created(self):
        target = self.tmp / "deep" / "nested" / "copy.db"
        rc, out, _ = self.run_cli("--out", str(target))
        self.assertEqual(rc, 0)
        self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
