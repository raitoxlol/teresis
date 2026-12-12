"""The diagnostic and transfer commands must leave their source intact."""

import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, cli, doctor, sync


class OperationalSafetyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "local.db"
        env = {k: v for k, v in os.environ.items() if not k.startswith("TERESIS_")}
        env["TERESIS_SYNC_KEY"] = "test-only"
        clean = patch.dict(os.environ, env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--db", str(self.db), *map(str, args)])
        return code, out.getvalue(), err.getvalue()

    def test_doctor_preserves_memories_and_tombstones_even_on_a_probe_collision(self):
        with MemoryStore(self.db) as store:
            store.remember("doctor probe: teresis can write and read", scope="__doctor__", kind="event")
            store.forget(store.remember("Already forgotten").id, hard=True)
            before = list(store.export()), store.tombstones()
            for proof in (False, True):
                checks = doctor.run_doctor(self.db, home=self.home, proof=proof)["checks"]
                status = {c["name"]: c["ok"] for c in checks}
                self.assertTrue(status["store"])
                if proof:
                    self.assertTrue(status["live_proof"])
                self.assertEqual((list(store.export()), store.tombstones()), before)

    def test_failed_recall_rolls_back_and_is_reported_by_doctor(self):
        with MemoryStore(self.db) as store:
            keep = store.remember("Keep this fact").id
            with patch.object(MemoryStore, "recall", side_effect=sqlite3.OperationalError("probe failed")):
                code, out, _ = self.run_cli("doctor", "--home", self.home, "--proof", "--json")
            self.assertEqual(code, 1)
            checks = {c["name"]: c for c in json.loads(out)["checks"]}
            self.assertFalse(checks["store"]["ok"])
            self.assertIn("probe failed", checks["store"]["detail"])
            self.assertEqual([r["id"] for r in store.export()], [keep])
            self.assertEqual(store.tombstones(), [])

    def test_sync_export_refuses_database_and_hard_link(self):
        with MemoryStore(self.db) as store:
            store.remember("Keep this fact")
        alias = self.home / "alias"
        os.link(self.db, alias)
        before = self.db.read_bytes()
        for path in (alias, self.db):
            with self.subTest(path=path):
                code, _, err = self.run_cli("sync", "export", "--out", path)
                self.assertEqual(code, 1)
                self.assertIn("database", err)
                self.assertEqual(path.read_bytes(), before)

    def test_backup_and_sync_refuse_reserved_sidecar_names(self):
        with MemoryStore(self.db) as store:
            store.remember("Keep this fact")
        for command in (("backup", "--force"), ("sync", "export")):
            for suffix in ("-wal", "-shm", "-journal"):
                output = Path(f"{self.db}{suffix}")
                with self.subTest(command=command, suffix=suffix):
                    code, _, err = self.run_cli(*command, "--out", output)
                    self.assertEqual(code, 1)
                    self.assertIn("database", err)
                    self.assertFalse(output.exists())

    def test_sync_checks_inputs_and_outputs_before_sqlite_can_remove_them(self):
        peer, bundle = self.home / "peer.db", self.home / "bundle"
        with MemoryStore(peer) as store:
            store.remember("Preserve this record")
            sync.export_bundle(store, bundle, "test-only")
        for action, option, source in (("merge", "--from", peer), ("import", "--in", bundle),
                                       ("export", "--out", bundle)):
            for suffix in ("-wal", "-shm", "-journal"):
                other = Path(f"{self.db}{suffix}")
                with self.subTest(action=action, suffix=suffix):
                    data = source.read_bytes()
                    other.write_bytes(data)
                    code, _, err = self.run_cli("sync", action, option, other)
                    self.assertEqual(code, 1)
                    self.assertIn("database", err)
                    self.assertTrue(other.exists() and other.read_bytes() == data)
                    self.assertFalse(self.db.exists())
                    other.unlink()

    def test_pull_cannot_overwrite_database_or_follow_symlinks(self):
        with MemoryStore(self.db) as store:
            store.remember("Keep this fact")
        alias = self.home / "alias"
        alias.symlink_to(self.db)
        before = self.db.read_bytes()
        with patch("teresis.sync.subprocess.run") as ssh:
            ssh.return_value.stdout = b"broken"
            for output in (alias, self.db):
                with self.subTest(output=output):
                    code, _, err = self.run_cli("sync", "pull", "--from", "host:bundle", "--in", output)
                    self.assertEqual(code, 1)
                    self.assertRegex(err, "database|symlink")
                    self.assertEqual(self.db.read_bytes(), before)

    @patch("teresis.sync.shutil.which", return_value="/usr/bin/ssh")
    @patch("teresis.sync.subprocess.run")
    def test_pull_checks_download_before_replacing_a_prior_bundle(self, ssh, _which):
        target = self.home / "copy.json"
        target.write_bytes(b"previous bundle")
        command = ("sync", "pull", "--from", "host:bundle", "--in", target, "--dry-run")
        for data in (b"broken", b"[]", json.dumps(sync.encrypt(b"", "other key")).encode()):
            with self.subTest(data=data[:10]):
                ssh.return_value.stdout = data
                code, _, err = self.run_cli(*command)
                self.assertEqual(code, 1)
                self.assertTrue(err.startswith("teresis: "))
                self.assertEqual(target.read_bytes(), b"previous bundle")
        ssh.side_effect = subprocess.CalledProcessError(255, ["ssh"])
        code, _, err = self.run_cli(*command)
        self.assertEqual(code, 1)
        self.assertIn("255", err)
        self.assertEqual(target.read_bytes(), b"previous bundle")

    @patch("teresis.sync.shutil.which", return_value="/usr/bin/ssh")
    @patch("teresis.sync.subprocess.run")
    def test_pull_handles_failed_writes_dry_run_and_then_merge(self, ssh, _which):
        with MemoryStore(":memory:") as peer:
            mid = peer.remember("Sasha runs the backup").id
            bundle = self.home / "source.json"
            sync.export_bundle(peer, bundle, "test-only")
        ssh.return_value.stdout = bundle.read_bytes()
        target = self.home / "saved.json"
        target.write_bytes(b"previous bundle")
        command = ("sync", "pull", "--from", "host:bundle", "--in", target)
        with patch("teresis.sync.os.replace", side_effect=OSError("disk full")):
            code, _, err = self.run_cli(*command, "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("disk full", err)
        self.assertEqual(target.read_bytes(), b"previous bundle")
        self.assertEqual(list(self.home.glob(".saved.json.*.tmp")), [])
        for options, count in ((["--dry-run"], 0), ([], 1)):
            code, out, err = self.run_cli(*command, *options)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out.splitlines()[-1])["inserted"], 1)
            self.assertEqual(target.read_bytes(), bundle.read_bytes())
            with MemoryStore(self.db) as local:
                self.assertEqual(local.stats()["active"], count)
                if count:
                    self.assertEqual(local.get(mid).content, "Sasha runs the backup")

    def test_merge_missing_or_unrelated_source_fails_without_initialising_it(self):
        missing, other = self.home / "missing.db", self.home / "unrelated.db"
        with closing(sqlite3.connect(other)) as conn:
            conn.execute("CREATE TABLE unrelated (value TEXT)")
        before = other.read_bytes()
        for path in (missing, other):
            with self.subTest(path=path):
                code, _, err = self.run_cli("sync", "merge", "--from", path, "--dry-run")
                self.assertEqual(code, 1)
                self.assertIn(str(path), err)
        self.assertFalse(missing.exists())
        self.assertFalse(self.db.exists())
        self.assertEqual(other.read_bytes(), before)

    def test_merge_reads_a_legacy_source_without_upgrading_it(self):
        source = self.home / "legacy #1.db"
        with MemoryStore(source) as peer:
            mid = peer.remember("Mira runs the backup").id
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA user_version=3")
        before = source.read_bytes()
        code, out, err = self.run_cli("sync", "merge", "--from", source, "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["inserted"], 1)
        self.assertFalse(self.db.exists())
        self.assertEqual(source.read_bytes(), before)
        code, out, err = self.run_cli("sync", "merge", "--from", source)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["inserted"], 1)
        self.assertEqual(source.read_bytes(), before)
        with MemoryStore(self.db) as store:
            self.assertEqual(store.get(mid).content, "Mira runs the backup")

    @patch("teresis.sync.shutil.which", return_value="/usr/bin/ssh")
    @patch("teresis.sync.subprocess.run")
    def test_dry_run_neither_creates_nor_upgrades_a_destination(self, ssh, _which):
        source, bundle = self.home / "peer.db", self.home / "peer.json"
        with MemoryStore(source) as peer:
            peer.remember("Mira runs the backup")
            sync.export_bundle(peer, bundle, "test-only")
        ssh.return_value.stdout = bundle.read_bytes()
        for command in (("merge", "--from", source), ("import", "--in", bundle),
                        ("pull", "--from", "host:bundle")):
            for existing in (False, True):
                with self.subTest(command=command[0], existing=existing):
                    self.db.unlink(missing_ok=True)
                    if existing:
                        with MemoryStore(self.db) as store:
                            store.remember("Keep this fact")
                        with closing(sqlite3.connect(self.db)) as conn:
                            conn.execute("PRAGMA journal_mode=DELETE")
                            conn.execute("PRAGMA user_version=3")
                        before = self.db.read_bytes()
                    code, out, err = self.run_cli("sync", *command, "--dry-run")
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(json.loads(out)["inserted"], 1)
                    if existing:
                        self.assertTrue(self.db.read_bytes() == before, "dry run changed the destination")
                    else:
                        self.assertFalse(self.db.exists())

    def test_foreign_sqlite_files_are_refused_before_any_writes(self):
        source = self.home / "peer.db"
        with MemoryStore(source) as peer:
            peer.remember("Mira runs the backup")
        for ddl in ("CREATE TABLE unrelated (value TEXT)", "CREATE TABLE memories (id TEXT, note TEXT)",
                    "CREATE VIEW memories AS SELECT 1 AS id"):
            for command in (("doctor", "--home", self.home, "--proof", "--json"),
                            ("sync", "merge", "--from", source)):
                with self.subTest(ddl=ddl, command=command[0]):
                    self.db.unlink(missing_ok=True)
                    with closing(sqlite3.connect(self.db)) as conn:
                        conn.execute(ddl)
                    before = self.db.read_bytes()
                    code, out, err = self.run_cli(*command)
                    self.assertEqual(code, 1)
                    self.assertIn("Teresis", out + err)
                    self.assertTrue(self.db.read_bytes() == before, "unrelated database was modified")

    def test_soft_delete_at_epoch_survives_both_merge_directions(self):
        with MemoryStore(":memory:", clock=lambda: 0) as peer:
            mid = peer.remember("Old routing advice").id
            rec, = peer.export()
            peer.forget(mid)
            retired, = peer.export()
        for updated in (-1, 1):
            with self.subTest(updated=updated), MemoryStore(":memory:") as store:
                sync.merge(store, [dict(rec, updated_at=updated)])
                sync.merge(store, [retired])
                self.assertEqual(store.stats()["active"], 0)
                self.assertEqual(next(store.export())["deleted_at"], 0)

    def test_preview_counts_include_prior_changes_in_the_same_batch(self):
        def record(mid, updated, key="region", **changes):
            return dict(id=mid, scope="team", key=key, content=f"Region {mid} version {updated}",
                        created_at=updated, updated_at=updated, **changes)

        old, new = record("a", 1), record("b", 2)
        for initial, incoming in (
            ([], [old, new]),
            ([], [new, old]),
            ([], [old, old, record("a", 3)]),
            ([old], [record("a", 4), new]),
            ([old], [record("a", 4, key="editor"), new]),
            ([old], [dict(old, deleted_at=1), dict(old, deleted_at=1), new]),
            ([], [old, new, record("a", 3), record("c", 4)]),
            ([], [old, record("b", 3, superseded_by=""), record("c", 2)]),
            ([record("a", 1, key="editor"), new], [record("a", 5), record("c", 4)]),
            ([], [old, record("b", 2, key="editor"), record("b", 5), record("c", 4)]),
        ):
            with self.subTest(initial=initial, incoming=incoming), MemoryStore(":memory:") as store:
                sync.merge(store, initial)
                before = list(store.export())
                plan = sync.merge(store, incoming, dry_run=True)
                self.assertEqual(list(store.export()), before)
                self.assertEqual(plan, sync.merge(store, incoming))

    def test_key_clash_considers_the_newest_of_all_current_rows(self):
        with MemoryStore(":memory:") as store:
            old = dict(id="a", content="A", key="region", updated_at=1)
            newer = dict(old, id="b", content="B", key="city", updated_at=2)
            sync.merge(store, [old, newer])
            incoming = [dict(newer, key="region", updated_at=5),
                        dict(old, id="c", content="C", updated_at=4)]
            for preview in (True, False):
                counts = sync.merge(store, incoming, dry_run=preview)
                self.assertEqual(counts["skipped"], 1)
                self.assertEqual(counts["superseded"], 0)
                self.assertEqual(counts["inserted"], 0)

    def test_scoped_bundle_ignores_unreadable_metadata_in_other_scopes(self):
        with MemoryStore(self.db) as store:
            store.remember("Parent", scope="global")
            picked = store.remember("Visible", scope="project/red").id
            store.remember("Other", scope="project/blue")
            with store.transaction() as conn:
                conn.execute("UPDATE memories SET meta='{' WHERE scope='project/blue'")
            self.assertEqual(sync._payload(store, ["/"]), b"")
            payload = sync._payload(store, ["/project/red/", "", "project/red"])
            self.assertEqual([json.loads(line)["id"] for line in payload.splitlines()], [picked])

    def test_scoped_bundle_preserves_insertion_order_when_timestamps_tie(self):
        with MemoryStore(self.db, clock=lambda: 1234) as store:
            for i, scope in enumerate(("red", "blue", "red", "other", "blue")):
                store.remember(f"Fact {i}", scope=scope, key=f"fact-{i}")
            rows = sync._payload(store, ["red", "blue"]).splitlines()
            self.assertEqual([json.loads(row)["content"] for row in rows],
                             ["Fact 0", "Fact 1", "Fact 2", "Fact 4"])

    def test_jsonl_export_uses_one_snapshot_and_excludes_time_zero_deletes(self):
        with MemoryStore(self.db, clock=lambda: 0, busy_timeout=0) as writer:
            keep = writer.remember("Was here at export start").id
            deleted = writer.remember("Soft-deleted at the epoch").id
            writer.forget(deleted)
            original = MemoryStore.export

            def export_then_delete(store, **kwargs):
                yield from original(store, **kwargs)
                writer.forget(keep, hard=True)

            with patch.object(MemoryStore, "export", export_then_delete):
                code, out, err = self.run_cli("export")
            self.assertEqual(code, 0)
            self.assertIn("1 soft-deleted memory", err)
            self.assertEqual([json.loads(row).get("id") for row in out.splitlines()], [keep])
            code, out, _ = self.run_cli("export", "--include-deleted")
            self.assertEqual(code, 0)
            records = list(map(json.loads, out.splitlines()))
            self.assertEqual(records[0]["id"], deleted)
            self.assertEqual(records[1]["tombstone"], keep)

    def test_bundle_reads_memories_and_tombstones_from_one_snapshot(self):
        with MemoryStore(self.db) as store, MemoryStore(self.db, busy_timeout=0) as writer:
            mid = store.remember("Was here at export start").id
            original = store.export

            def export_then_delete(**kwargs):
                yield from original(**kwargs)
                writer.forget(mid, hard=True)

            with patch.object(store, "export", export_then_delete):
                records = [json.loads(line) for line in sync._payload(store).splitlines()]
            self.assertEqual([r.get("id") for r in records], [mid])
            self.assertEqual([r["id"] for r in writer.tombstones()], [mid])


class TransactionFailureTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        with self.store.transaction() as conn:
            conn.execute("CREATE TEMP TABLE parent(id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO parent VALUES(1)")
            conn.execute("CREATE TEMP TABLE child(id REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")

    def test_interrupted_entry_leaves_no_untracked_transaction(self):
        conn = self.store._conn

        def interrupt_once():
            if not conn.in_transaction:
                return 0
            conn.set_progress_handler(None, 0)
            return 1

        for start in (self.store.transaction, self.store._snapshot):
            with self.subTest(start=start.__name__):
                conn.set_progress_handler(interrupt_once, 1)
                try:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted"), start():
                        conn.execute("SELECT count(*) FROM parent").fetchone()
                finally:
                    conn.set_progress_handler(None, 0)
                self.assertFalse(conn.in_transaction)
                self.store.remember("The connection is ready", key="ready")

    def test_refused_write_keeps_an_existing_read_snapshot_open(self):
        with self.store._snapshot() as conn:
            with self.assertRaises(sqlite3.OperationalError):
                self.store.remember("Do not commit this")
            self.assertTrue(conn.in_transaction)
        self.assertEqual(list(self.store.export()), [])

    def test_automatic_rollback_preserves_the_sqlite_error_at_either_depth(self):
        for nested in (False, True):
            with self.subTest(nested=nested), self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
                with self.store.transaction() as conn:
                    self.store.remember("Part of a failed write")
                    if nested:
                        with self.store.transaction():
                            conn.execute("INSERT OR ROLLBACK INTO parent VALUES(1)")
                    else:
                        conn.execute("INSERT OR ROLLBACK INTO parent VALUES(1)")
            self.assertEqual(list(self.store.export()), [])
        self.store.remember("The next write works")

    def test_catching_a_fatal_error_cannot_turn_nested_writes_into_commits(self):
        with self.assertRaisesRegex(sqlite3.OperationalError, "rolled back"):
            with self.store.transaction() as conn:
                with self.assertRaises(sqlite3.Error), self.store.transaction():
                    conn.execute("INSERT OR ROLLBACK INTO parent VALUES(1)")
                with self.assertRaisesRegex(sqlite3.OperationalError, "rolled back"):
                    self.store.remember("This would be an independent commit")
        self.assertEqual(list(self.store.export()), [])

    def test_failed_commit_rolls_back_before_reusing_the_store(self):
        mid = self.store.remember("Retain if the commit fails").id
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
            with self.store.transaction() as conn:
                self.store.forget(mid, hard=True)
                conn.execute("INSERT INTO child VALUES(2)")
        self.assertFalse(conn.in_transaction)
        self.assertEqual(self.store.get(mid).content, "Retain if the commit fails")
        self.assertFalse(self.store._pending_scrub)
        self.store.remember("The next write works")

    def test_nested_rollback_discards_only_its_own_scrub_request(self):
        first = self.store.remember("First record").id
        second = self.store.remember("Second record").id
        with self.store.transaction():
            with self.assertRaises(RuntimeError), self.store.transaction():
                self.store.forget(first, hard=True)
                raise RuntimeError()
            self.assertFalse(self.store._pending_scrub)
            self.store.forget(second, hard=True)
            with self.assertRaises(RuntimeError), self.store.transaction():
                self.store.forget(first, hard=True)
                raise RuntimeError()
            self.assertTrue(self.store._pending_scrub)
        self.assertIsNotNone(self.store.get(first))
        self.assertIsNone(self.store.get(second))
