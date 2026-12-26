"""A migration must not publish a fact deleted or revised during the copy."""
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore
from teresis.mmap_migrate import _rename_exclusive, migrate_facts


class SnapshotFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "store.db"
        self.target = self.root / "project.teresis"
        self.scope = "project/one"
        with MemoryStore(self.source, embedder=None, reranker=None) as db:
            db.remember("North office", scope=self.scope, key="office")
            db.remember("Private destination", scope="hermes/person")

    def migrate(self, **kwargs):
        return migrate_facts(self.source, self.target, self.scope, **kwargs)


class SnapshotSafetyTests(SnapshotFixture):
    def test_private_profile_scope_cannot_be_flattened(self):
        with self.assertRaisesRegex(ValueError, "private Hermes"):
            migrate_facts(self.source, self.target, "hermes/person", dry_run=True)
        self.assertEqual(self.migrate(dry_run=True)["facts"], 1)

    def test_read_only_source_remains_available_for_preflight(self):
        self.source.chmod(0o400)
        before = self.source.read_bytes()
        self.assertTrue(self.migrate(dry_run=True)["dry_run"])
        with self.assertRaisesRegex(PermissionError, "final lock"):
            self.migrate()
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(self.target.exists())


@unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
class NativePublicationTests(SnapshotFixture):
    def test_crash_immediately_after_publication_leaves_openable_file(self):
        from teresis.mmap_store import MmapStore

        script = """
import os, sys
from pathlib import Path
from teresis import mmap_migrate as migration

rename = migration._rename_exclusive
def crash(staged, destination):
    rename(staged, destination)
    os._exit(73)

migration._rename_exclusive = crash
migration.migrate_facts(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
"""
        result = subprocess.run([sys.executable, "-c", script, self.source, self.target, self.scope])
        self.assertEqual(result.returncode, 73)
        self.assertEqual(self.target.stat().st_nlink, 1)
        with MmapStore(self.target) as native:
            self.assertEqual(native.get(native.lookup("office")).content, "North office")
            self.assertEqual(native.quarantined_bytes, 0)
            native.add("ordinary update", key="office")
        with MmapStore(self.target, read_only=True) as native:
            self.assertEqual(native.get(native.lookup("office")).content, "ordinary update")

    def test_new_log_matches_durable_single_writes_and_cannot_overwrite_them(self):
        from teresis._mmap_native import _stage_migration_log
        from teresis.mmap_store import MmapStore

        staged = self.root / "snapshot.teresis"
        rows = [("東京 office", "city"), ("No bags", ""), ("A\x00B", "k\x00y")]
        with MmapStore(self.target) as native:
            for content, key in rows:
                native.add(content, key=key)
        _stage_migration_log(str(self.root), iter(rows))
        self.assertEqual(staged.read_bytes(), self.target.read_bytes())
        with self.assertRaises(RuntimeError):
            _stage_migration_log(str(self.root), [("other", "")])
        self.assertEqual(staged.read_bytes(), self.target.read_bytes())

    def test_bulk_log_aborts_safely(self):
        from teresis._mmap_native import _stage_migration_log

        def interrupted():
            yield "first", ""
            yield "second", ""
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            _stage_migration_log(str(self.root), interrupted())
        self.assertFalse((self.root / "snapshot.teresis").exists())
        self.root.chmod(0o755)
        try:
            with self.assertRaisesRegex(ValueError, "private directory"):
                _stage_migration_log(str(self.root), [("other", "")])
        finally:
            self.root.chmod(0o700)
        self.assertFalse((self.root / "snapshot.teresis").exists())

    def test_incomplete_log_does_not_publish(self):
        from teresis._mmap_native import _stage_migration_log

        def incomplete(directory, rows):
            _stage_migration_log(directory, rows)
            with (Path(os.fsdecode(directory)) / "snapshot.teresis").open("r+b") as staged:
                staged.truncate(8)

        with patch("teresis._mmap_native._stage_migration_log", incomplete), self.assertRaisesRegex(
                RuntimeError, "incomplete"):
            self.migrate()
        self.assertFalse(self.target.exists())
        self.assertFalse(any(p.is_dir() for p in self.root.iterdir()))

    def test_large_migration_reopens_with_all_keys(self):
        from teresis.mmap_store import MmapStore

        with MemoryStore(self.source, embedder=None, reranker=None) as store:
            store.import_({"id": str(i), "scope": self.scope, "content": f"Location {i}",
                           "key": f"site.{i}", "created_at": 1000 + i} for i in range(4200))
        with patch.object(MmapStore, "add", side_effect=AssertionError("used single writes")):
            report = self.migrate()
        self.assertTrue(report["verified"])
        self.assertEqual(report["facts"], 4201)
        with MmapStore(self.target, read_only=True) as native:
            self.assertEqual(len(native), 4201)
            for i in (0, 4095, 4096, 4199):
                self.assertEqual(native.get(native.lookup(f"site.{i}")).content, f"Location {i}")

    def with_peer_write(self, sql):
        from teresis.mmap_store import MmapStore

        checkpoint = MmapStore.checkpoint

        def change(store):
            checkpoint(store)
            with closing(sqlite3.connect(self.source, timeout=0, isolation_level=None)) as peer:
                peer.execute(sql)

        with patch.object(MmapStore, "checkpoint", change):
            return self.migrate()

    def test_peer_delete_edit_or_new_expiry_aborts_publication(self):
        for action in ("content='New office'", "expires_at=4102444800", "deleted_at=123"):
            with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, "source facts changed"):
                self.with_peer_write(f"UPDATE memories SET {action} WHERE key='office'")
            self.assertFalse(self.target.exists())
            with closing(sqlite3.connect(self.source, isolation_level=None)) as peer:
                peer.execute("UPDATE memories SET expires_at=NULL WHERE key='office'")

    def test_unrelated_writes_are_allowed(self):
        self.assertTrue(self.with_peer_write(
            "UPDATE memories SET content='changed' WHERE scope='hermes/person'")["verified"])

    def test_writer_cannot_race_the_publication(self):
        def compete(staged, destination):
            with closing(sqlite3.connect(self.source, isolation_level=None, timeout=0)) as peer:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    peer.execute("DELETE FROM memories")
            _rename_exclusive(staged, destination)

        with patch("teresis.mmap_migrate._rename_exclusive", compete):
            self.assertTrue(self.migrate()["verified"])

    def test_staged_snapshot_cannot_change_while_acquiring_sqlite_guard(self):
        connect = sqlite3.connect
        other = self.root / "other.teresis"

        def interfere(database, *args, **kwargs):
            if str(database).endswith("?mode=rw"):
                staged, = self.root.glob("*/snapshot.teresis")
                info = staged.stat()
                if fault == "same-size edit":
                    with staged.open("r+b") as writer:
                        writer.write(b"BADMAGIC")
                    os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
                elif fault == "symlink":
                    staged.unlink()
                    staged.symlink_to(other)
                else:
                    other.write_bytes(staged.read_bytes())
                    other.chmod(stat.S_IMODE(info.st_mode))
                    os.utime(other, ns=(info.st_atime_ns, info.st_mtime_ns))
                    other.replace(staged)
            return connect(database, *args, **kwargs)

        for fault in ("same-size edit", "symlink", "replacement"):
            with self.subTest(fault=fault):
                self.target = self.root / f"{fault}.teresis"
                other.write_bytes(b"preserve me")
                with patch("sqlite3.connect", interfere), self.assertRaisesRegex(RuntimeError, "snapshot changed"):
                    self.migrate()
                self.assertFalse(os.path.lexists(self.target))
                self.assertFalse(any(path.is_dir() for path in self.root.iterdir()))
                if fault == "symlink":
                    self.assertEqual(other.read_bytes(), b"preserve me")

    def test_modification_during_publication_rolls_back_our_own_file(self):
        def change(staged, destination):
            _rename_exclusive(staged, destination)
            destination.write_bytes(b"truncated")

        with patch("teresis.mmap_migrate._rename_exclusive", change), self.assertRaisesRegex(
                RuntimeError, "destination changed"):
            self.migrate()
        self.assertFalse(self.target.exists())

    def test_replacement_while_publishing_is_detected(self):
        replacement = self.root / "new.db"
        with MemoryStore(replacement, embedder=None, reranker=None):
            pass

        def replace(staged, destination):
            _rename_exclusive(staged, destination)
            os.replace(replacement, self.source)

        with patch("teresis.mmap_migrate._rename_exclusive", replace), self.assertRaisesRegex(
                RuntimeError, "source was replaced"):
            self.migrate()
        self.assertFalse(self.target.exists())

    def test_failed_file_or_directory_sync_cannot_announce_success(self):
        sync = os.fsync
        for fail_directory in (False, True):
            synced = []

            def fail(fd):
                is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
                synced.append(is_dir)
                if is_dir == fail_directory and synced.count(is_dir) == 1:
                    raise OSError("sync failed")
                sync(fd)

            with self.subTest(directory=fail_directory), patch("teresis.mmap_migrate.os.fsync", side_effect=fail):
                with self.assertRaisesRegex(OSError, "sync failed"):
                    self.migrate()
                self.assertEqual(synced, [False, True, True] if fail_directory else [False])
                self.assertFalse(self.target.exists())

    def test_sync_failure_does_not_remove_a_replacement(self):
        sync = os.fsync

        def fail(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                self.target.unlink()
                self.target.write_bytes(b"somebody else")
                raise OSError("sync failed")
            sync(fd)

        with patch("teresis.mmap_migrate.os.fsync", side_effect=fail), self.assertRaisesRegex(OSError, "sync failed"):
            self.migrate()
        self.assertEqual(self.target.read_bytes(), b"somebody else")
