"""Vault hardening: exact-text replacement, dir_fd scan, frontmatter edits, import conflicts, manifest."""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import vault as V
from teresis.store import Memory, MemoryStore, RevisionConflict


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="teresis-vh-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.vault = self.tmp / "vault"
        self.db = str(self.tmp / "m.db")
        self.s = MemoryStore(self.db, embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def notes(self) -> list[Path]:
        return sorted(p for p in self.vault.rglob("*.md"))

    def only_note(self) -> Path:
        n = self.notes()
        self.assertEqual(len(n), 1, n)
        return n[0]


class WriteBinding(Base):
    def test_new_note_refuses_existing_file(self):
        self.vault.mkdir()
        (self.vault / "a.md").write_text("mine")
        with self.assertRaises(V.Refused):
            V._write_if_changed(self.vault.resolve(), self.vault.resolve() / "a.md", "new", None)
        self.assertEqual((self.vault / "a.md").read_text(), "mine")

    def test_in_place_same_inode_edit_is_refused(self):
        self.vault.mkdir()
        p = self.vault.resolve() / "a.md"
        p.write_text("scanned")
        p.write_text("edited concurrently")  # same inode, different content
        with self.assertRaises(V.Refused):
            V._write_if_changed(self.vault.resolve(), p, "replacement", "scanned")
        self.assertEqual(p.read_text(), "edited concurrently")

    def test_edit_during_write_is_refused(self):
        self.vault.mkdir()
        p = self.vault.resolve() / "a.md"
        p.write_text("scanned")
        real = os.open

        def racing(path, flags, *a, **kw):
            if flags & os.O_CREAT and str(path).endswith(".teresis-tmp"):
                p.write_text("late edit")
            return real(path, flags, *a, **kw)

        with mock.patch.object(os, "open", racing):
            with self.assertRaises(V.Refused):
                V._write_if_changed(self.vault.resolve(), p, "replacement", "scanned")
        self.assertEqual(p.read_text(), "late edit")
        self.assertEqual([x.name for x in p.parent.iterdir()], ["a.md"])

    def test_matching_expected_text_is_replaced(self):
        self.vault.mkdir()
        p = self.vault.resolve() / "a.md"
        p.write_text("scanned")
        self.assertTrue(V._write_if_changed(self.vault.resolve(), p, "replacement", "scanned"))
        self.assertEqual(p.read_text(), "replacement")


class NoHardLinks(Base):
    """Where ``os.link`` fails, a note is not moved at all; a link that fails only after the preflight
    probe loses nothing and never renames anything over the note's name."""

    def setUp(self) -> None:
        super().setUp()
        self.vault.mkdir()
        self.root = self.vault.resolve()
        self.note = self.root / "a.md"
        self.note.write_text("original")

    def _no_link(self, code: int = errno.EPERM):
        def link(*a, **kw):
            raise OSError(code, os.strerror(code))

        return mock.patch.object(V.os, "link", link)

    def _install_fails(self, *, restore: bool = False, before=None):
        """The probe works; linking onto the note's name fails (``restore``: only the install does)."""
        real = os.link

        def link(src, dst, **kw):
            if dst == "a.md" and (not restore or str(src).endswith(".teresis-tmp")):
                if before:
                    before()
                raise OSError(errno.EPERM, os.strerror(errno.EPERM))
            return real(src, dst, **kw)

        return mock.patch.object(V.os, "link", link)

    def _files(self) -> dict[str, str]:
        return {p.name: p.read_text() for p in self.root.iterdir()}

    def _replace(self) -> str:
        with self.assertRaises(V.Refused) as cm:
            V._write_if_changed(self.root, self.note, "replacement", "original")
        return str(cm.exception)

    def _only_backup(self, files: dict[str, str], reason: str) -> None:
        ((name, text),) = files.items()
        self.assertTrue(name.endswith(".teresis-bak"), name)
        self.assertEqual(text, "original")
        self.assertIn(str(self.root / name), reason)

    def test_note_is_not_moved(self):
        inode = self.note.stat().st_ino
        for code in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
            with self.subTest(code=errno.errorcode[code]):
                with self._no_link(code), mock.patch.object(V.os, "rename") as rename:
                    reason = self._replace()
                rename.assert_not_called()
                self.assertIn("without hard links", reason)
                self.assertEqual(self._files(), {"a.md": "original"})
                self.assertEqual(self.note.stat().st_ino, inode)

    def test_note_that_cannot_be_linked_back_is_not_moved(self):
        real = os.link

        def link(src, dst, **kw):
            if src == "a.md":  # new files can be linked, this one cannot (e.g. another user's)
                raise OSError(errno.EPERM, os.strerror(errno.EPERM))
            return real(src, dst, **kw)

        with mock.patch.object(V.os, "link", link), mock.patch.object(V.os, "rename") as rename:
            self.assertIn("nothing was moved", self._replace())
        rename.assert_not_called()
        self.assertEqual(self._files(), {"a.md": "original"})

    def test_unremovable_note_is_not_moved(self):
        V.export(self.s, self.tmp / "exported")
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        V.export(self.s, self.tmp / "exported")
        root = (self.tmp / "exported").resolve()
        (note,) = V.scan(root)
        with self._no_link(), mock.patch.object(V.os, "rename") as rename:
            self.assertFalse(V._remove_note(root, note))
        rename.assert_not_called()
        self.assertEqual(note.path.read_text(), note.text)

    def test_long_note_name_can_still_be_replaced(self):
        long = self.root / ("n" * 200 + ".md")
        long.write_text("original")
        self.assertTrue(V._write_if_changed(self.root, long, "replacement", "original"))
        self.assertEqual(long.read_text(), "replacement")

    def test_original_is_restored_when_a_no_replace_link_works(self):
        with self._install_fails(restore=True):
            self.assertIn("without hard links", self._replace())
        self.assertEqual(self._files(), {"a.md": "original"})

    def test_kept_backup_folder_is_synced(self):
        synced: list = []
        real = os.fsync

        def spy(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                synced.append(self._files())
            return real(fd)

        with self._install_fails(), mock.patch.object(V.os, "fsync", spy):
            reason = self._replace()
        self.assertEqual(len(synced), 1)
        self.assertIn("original", synced[0].values())
        self._only_backup(self._files(), reason)

    def test_restore_never_overwrites_a_new_file(self):
        with self._install_fails(before=lambda: self.note.write_text("saved meanwhile")):
            reason = self._replace()
        files = self._files()
        self.assertEqual(files.pop("a.md"), "saved meanwhile")
        self._only_backup(files, reason)

    def test_file_that_appears_during_install_keeps_the_previous_copy(self):
        real = os.link

        def link(src, dst, **kw):
            if dst == "a.md":
                self.note.write_text("saved meanwhile")
            return real(src, dst, **kw)

        with mock.patch.object(V.os, "link", link):
            reason = self._replace()
        self.assertIn("appeared", reason)
        files = self._files()
        self.assertEqual(files.pop("a.md"), "saved meanwhile")
        self._only_backup(files, reason)

    def test_export_keeps_the_note_and_manifest(self):
        vault = self.tmp / "exported"
        mid = self.s.remember("Deploys happen on Tuesdays", scope="work").id
        V.export(self.s, vault)
        before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
        self.s.update(mid, "Deploys happen on Wednesdays")
        with self._no_link():
            rep = V.export(self.s, vault)
        self.assertEqual(rep["written"], [])
        self.assertTrue(any("without hard links" in s["reason"] for s in rep["skipped"]), rep)
        self.assertEqual({p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}, before)


class ScanAnchored(Base):
    def test_scan_skips_symlinks_and_stays_inside(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("outside")
        (self.vault / "sub").mkdir(parents=True)
        (self.vault / "sub" / "ok.md").write_text("inside")
        os.symlink(outside, self.vault / "link")
        os.symlink(outside / "secret.md", self.vault / "sub" / "l.md")
        found = [n.rel.as_posix() for n in V.scan(self.vault.resolve())]
        self.assertEqual(found, ["sub/ok.md"])

    def test_scan_uses_descriptors_for_subfolders(self):
        (self.vault / "sub").mkdir(parents=True)
        (self.vault / "sub" / "ok.md").write_text("inside")
        real = os.open
        calls = []

        def spy(path, flags, *a, **kw):
            calls.append((str(path), kw.get("dir_fd")))
            return real(path, flags, *a, **kw)

        with mock.patch.object(os, "open", spy):
            V.scan(self.vault.resolve())
        self.assertIn(("sub", calls[1][1]), calls)
        self.assertIsNotNone(calls[1][1])


class FrontmatterEdits(Base):
    def test_carried_note_with_frontmatter_edit_is_kept(self):
        mid = self.s.remember("Standup is at 9:30", key="team.standup").id
        V.export(self.s, self.vault)
        note = self.only_note()
        note.write_text(note.read_text().replace('key: "team.standup"', 'key: "team.standup.time"'))
        edited = note.read_bytes()
        self.s.update(mid, "Standup is at 10:00")
        rep = V.export(self.s, self.vault)
        self.assertEqual(note.read_bytes(), edited)
        self.assertTrue(any("edited in the vault" in x["reason"] for x in rep["skipped"]), rep)

    def test_hard_forgotten_note_with_key_edit_is_kept(self):
        mid = self.s.remember("Standup is at 9:30", key="team.standup").id
        V.export(self.s, self.vault)
        manifest = json.loads((self.vault / V.MANIFEST).read_text())
        self.assertEqual(manifest["notes"][mid]["key"], "team.standup")
        self.assertEqual(manifest["notes"][mid]["scope"], "global")
        note = self.only_note()
        note.write_text(note.read_text().replace('key: "team.standup"', 'key: "other"'))
        self.s.forget(mid, hard=True)
        rep = V.export(self.s, self.vault)
        self.assertTrue(note.exists())
        self.assertEqual([k["id"] for k in rep["kept_edited"]], [mid])
        V.export(self.s, self.vault)  # still kept on the next run
        self.assertTrue(note.exists())

    def test_hard_forgotten_unedited_note_is_removed(self):
        mid = self.s.remember("Standup is at 9:30", key="team.standup").id
        V.export(self.s, self.vault)
        self.s.forget(mid, hard=True)
        rep = V.export(self.s, self.vault)
        self.assertEqual(self.notes(), [])
        self.assertEqual(len(rep["removed"]), 1)

    def test_scoped_export_does_not_overwrite_prior_scope_note(self):
        mid = self.s.remember("Alpha fact one", scope="project/alpha").id
        V.export(self.s, self.vault)
        old = self.only_note()
        before = old.read_bytes()
        self.s.remember("Beta fact one", scope="project/beta", replaces=mid, _any_scope=True)
        V.export(self.s, self.vault, scope="project/beta")
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(len(self.notes()), 2)


class ImportConflicts(Base):
    def _plain(self) -> Path:
        self.vault.mkdir()
        p = self.vault / "plain.md"
        p.write_text("Original plain note\n")
        res = V.import_(self.s, self.vault)
        self.assertTrue(res["applied"], res)
        return p

    def test_claim_lookup_skips_unrelated_memories(self):
        p = self._plain()
        mid = self.s.find("Original plain note").id
        self.s.import_({"id": f"log{i}", "scope": "logs", "content": f"Record {i}", "created_at": 1}
                       for i in range(3000))
        p.write_text("Edited in the vault\n")
        # A scan of the unrelated records exceeds this SQLite instruction budget.
        self.s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            plan = V.plan(self.s, self.vault)
        finally:
            self.s._conn.set_progress_handler(None, 0)
        self.assertEqual([u["id"] for u in plan["updates"]], [mid])
        self.assertEqual(plan["creates"], [])

    def test_claim_plan_is_identical_without_optional_index(self):
        p = self._plain()
        p.write_text("Edited in the vault\n")
        plan = V.plan(self.s, self.vault)
        self.assertEqual(len(plan["updates"]), 1)
        self.s._conn.execute("DROP INDEX ix_mem_vault_claims")
        self.assertEqual(V.plan(self.s, self.vault), plan)

    def test_db_edit_of_claimed_note_is_a_conflict(self):
        p = self._plain()
        mid = self.s.find("Original plain note").id
        self.s.update(mid, "Edited in the database")
        p.write_text("Edited in the vault\n")
        res = V.import_(self.s, self.vault)
        self.assertEqual(len(res["conflicts"]), 1, res)
        self.assertFalse(res["applied"])
        self.assertEqual([m.content for m in [self.s.get(self.s.find("Edited in the database").id)]],
                         ["Edited in the database"])

    def test_vault_only_edit_of_claimed_note_updates(self):
        p = self._plain()
        p.write_text("Edited in the vault\n")
        res = V.import_(self.s, self.vault)
        self.assertTrue(res["applied"], res)
        self.assertEqual(len(res["updates"]), 1)
        p.write_text("Edited again\n")
        self.assertTrue(V.import_(self.s, self.vault)["applied"])

    def test_db_edit_with_unchanged_note_is_not_reverted(self):
        self._plain()
        mid = self.s.find("Original plain note").id
        self.s.update(mid, "Edited in the database")
        res = V.import_(self.s, self.vault)
        self.assertEqual(res["conflicts"], [])
        self.assertEqual(res["updates"], [])

    def test_delete_carries_revision_and_rolls_back_on_db_edit(self):
        self.s.remember("Keep me around", scope="global")
        V.export(self.s, self.vault)
        self.only_note().unlink()
        p = V.plan(self.s, self.vault, accept_deletes=True)
        self.assertEqual(len(p["deletes"]), 1)
        d = p["deletes"][0]
        self.assertTrue(d["revision"])
        self.s.update(d["id"], "Changed meanwhile")
        with mock.patch.object(V, "plan", return_value=p):
            res = V.import_(self.s, self.vault, accept_deletes=True)
        self.assertFalse(res["applied"])
        self.assertEqual(res["conflicts"][0]["id"], d["id"])
        self.assertTrue(res["conflicts"][0]["path"])
        self.assertNotIn("forgotten", res["deletes"][0])
        self.assertEqual(self.s.get(d["id"]).deleted_at, None)

    def test_cli_exits_2_on_concurrent_revision_conflict(self):
        from teresis import cli

        conflict = {"vault": "v", "creates": [], "updates": [], "deletes": [], "blocked_forgotten": [],
                    "unchanged": 0, "applied": False, "accept_deletes": False,
                    "conflicts": [{"reason": "memory changed in the database during import: x"}]}
        proc = subprocess.run([sys.executable, "-c", (
            "import sys\n"
            "from unittest import mock\n"
            "from teresis import cli, vault\n"
            f"with mock.patch.object(vault, 'import_', return_value={conflict!r}):\n"
            f"    sys.exit(cli.main(['--db', {self.db!r}, 'vault', 'import', {str(self.vault)!r}]))\n")],
            capture_output=True, text=True, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("<unknown>", proc.stdout)
        self.assertTrue(hasattr(cli, "main"))
        self.assertTrue(issubclass(RevisionConflict, ValueError))


class ManifestValidation(Base):
    BAD = [
        "not json", "[]", '"str"', '{"version": 2, "notes": {}}', '{"notes": {}}',
        '{"version": 1, "notes": []}', '{"version": 1, "notes": {"a": "x"}}',
        '{"version": 1, "notes": {"": {}}}', '{"version": 1, "notes": {"a": {"path": "../x.md"}}}',
        '{"version": 1, "notes": {"a": {"path": "/etc/x.md"}}}', '{"version": 1, "notes": {"a": {"path": 3}}}',
        '{"version": 1, "notes": {}, "owner": "x"}',
    ]

    def test_bad_manifests_are_not_owned_and_not_overwritten(self):
        for raw in self.BAD:
            with self.subTest(raw=raw):
                self.vault.mkdir(exist_ok=True)
                for f in self.vault.rglob("*"):
                    if f.is_file():
                        f.unlink()
                m = self.vault / V.MANIFEST
                m.write_text(raw)
                self.assertEqual(V._parse_manifest(self.vault.resolve()), ({"version": 1, "notes": {}}, False))
                self.s.remember(f"fact for {len(raw)} {raw[:5]}")
                rep = V.export(self.s, self.vault)
                self.assertEqual(m.read_text(), raw)
                self.assertTrue(any(x.get("path") == V.MANIFEST for x in rep["skipped"]))
                V.plan(self.s, self.vault)  # must not raise

    def test_missing_manifest_is_owned(self):
        self.vault.mkdir()
        self.assertEqual(V._parse_manifest(self.vault.resolve()), ({"version": 1, "notes": {}}, True))

    def test_legacy_entries_without_metadata_are_valid(self):
        self.vault.mkdir()
        (self.vault / V.MANIFEST).write_text('{"version": 1, "notes": {"abc": {"path": "global/x.md"}}}')
        man, owned = V._parse_manifest(self.vault.resolve())
        self.assertTrue(owned)
        self.assertIn("abc", man["notes"])

    def test_symlink_manifest_not_owned(self):
        self.vault.mkdir()
        target = self.tmp / "t.json"
        target.write_text('{"version": 1, "notes": {}}')
        os.symlink(target, self.vault / V.MANIFEST)
        self.assertFalse(V._parse_manifest(self.vault.resolve())[1])


class ResidualFixes(Base):
    def test_scoped_export_keeps_other_scope_forgotten_edited_baseline(self):
        mid = self.s.remember("Alpha fact", key="a.k", scope="project/alpha").id
        self.s.remember("Beta fact", scope="project/beta")
        V.export(self.s, self.vault)
        note = next(p for p in self.notes() if "alpha" in p.parts)
        note.write_text(note.read_text().replace('key: "a.k"', 'key: "edited"'))
        self.s.forget(mid, hard=True)
        V.export(self.s, self.vault, scope="project/beta")
        self.assertIn(mid, json.loads((self.vault / V.MANIFEST).read_text())["notes"])
        V.export(self.s, self.vault)
        self.assertTrue(note.exists())

    def test_late_concurrent_save_survives_move_aside(self):
        self.vault.mkdir()
        root = self.vault.resolve()
        p = root / "a.md"
        p.write_text("old")
        real = os.rename

        def racing(src, dst, *a, **k):
            if src == "a.md":
                q = root / "late.tmp"
                q.write_text("late save")
                real(q, p)
            return real(src, dst, *a, **k)

        with mock.patch.object(V.os, "rename", racing):
            with self.assertRaises(V.Refused):
                V._write_if_changed(root, p, "new", "old")
        self.assertEqual(p.read_text(), "late save")
        self.assertEqual([x.name for x in root.iterdir()], ["a.md"])

    def test_pathless_manifest_entry_is_invalid_and_never_deletes(self):
        self.vault.mkdir()
        mid = self.s.remember("keep me").id
        (self.vault / V.MANIFEST).write_text(json.dumps({"version": 1, "notes": {mid: {}}}))
        self.assertEqual(V._parse_manifest(self.vault.resolve()), ({"version": 1, "notes": {}}, False))
        self.assertEqual(V.plan(self.s, self.vault)["deletes"], [])
        with mock.patch.object(V, "_load_manifest", return_value=({"version": 1, "notes": {mid: {}}}, True, None)):
            self.assertEqual(V.plan(self.s, self.vault)["deletes"], [])

    def test_legacy_claim_without_checksum_detects_db_and_note_edit(self):
        self.vault.mkdir()
        (self.vault / "n.md").write_text("original text")
        V.import_(self.s, self.vault)
        mid = next(iter(self.s._q("SELECT id FROM memories")))["id"]
        meta = dict(self.s.get(mid).meta)
        meta.pop("vault_checksum")
        self.s.update(mid, "db edit", source="agent", meta=meta)
        # DB changed only: not reverted
        self.assertEqual(V.plan(self.s, self.vault)["updates"], [])
        self.assertEqual(V.plan(self.s, self.vault)["conflicts"], [])
        (self.vault / "n.md").write_text("note edit")
        self.assertEqual(len(V.plan(self.s, self.vault)["conflicts"]), 1)

    def test_edited_frontmatter_scope_cannot_bypass_carried_scope_check(self):
        mid = self.s.remember("Alpha fact one", scope="project/alpha").id
        V.export(self.s, self.vault)
        old = self.only_note()
        old.write_text(old.read_text().replace('scope: "project/alpha"', 'scope: "project/beta"'))
        before = old.read_bytes()
        self.s.remember("Alpha fact two", scope="project/alpha", replaces=mid)
        V.export(self.s, self.vault, scope="project/beta")
        self.assertEqual(old.read_bytes(), before)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_manifest_does_not_block(self):
        self.vault.mkdir()
        os.mkfifo(self.vault / V.MANIFEST)
        self.assertEqual(V._parse_manifest(self.vault.resolve()), ({"version": 1, "notes": {}}, False))
        V.plan(self.s, self.vault)


class RemoveNoteAnchoring(Base):
    TEXT = "---\ntitle: t\n---\nbody\n"

    def setUp(self) -> None:
        super().setUp()
        self.sub = self.vault / "sub"
        self.sub.mkdir(parents=True)
        self.path = self.sub / "n.md"
        self.path.write_text(self.TEXT, encoding="utf-8")
        self.note = V.Note(self.path, Path("sub/n.md"), self.TEXT)

    def _hook_rename(self, action):
        real, fired = os.rename, []

        def racing(src, dst, *a, **kw):
            if not fired:
                fired.append(1)
                action()
            return real(src, dst, *a, **kw)

        return mock.patch.object(os, "rename", racing), fired

    def test_parent_swapped_for_symlink_before_remove_never_touches_outside(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "n.md").write_text("foreign", encoding="utf-8")
        (outside / "sentinel").write_text("keep", encoding="utf-8")
        before = sorted((p.name, p.read_bytes()) for p in outside.iterdir())
        moved = self.tmp / "moved"

        def swap():
            self.sub.rename(moved)
            self.sub.symlink_to(outside)

        patch, fired = self._hook_rename(swap)
        with patch:
            V._remove_note(self.vault, self.note)
        self.assertTrue(fired, "the race hook never fired")
        self.assertEqual(sorted((p.name, p.read_bytes()) for p in outside.iterdir()), before)
        self.assertEqual([p.name for p in outside.iterdir() if p.name.startswith(".")], [])

    def test_note_swapped_for_foreign_file_via_dir_fd_is_preserved(self):
        foreign = b"the user's own text\n"

        def swap():
            other = self.sub / "swap.bin"
            other.write_bytes(foreign)
            os.replace(other, self.path)

        patch, fired = self._hook_rename(swap)
        with patch:
            self.assertFalse(V._remove_note(self.vault, self.note))
        self.assertTrue(fired, "the race hook never fired")
        self.assertEqual(self.path.read_bytes(), foreign)
        self.assertEqual(sorted(p.name for p in self.sub.iterdir()), ["n.md"])


class ObsidianProperties(Base):
    PROPS = "aliases:\n  - foo\n  - bar\ncssclasses:\n  - wide\nowner: ops\n"

    def _exported(self):
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        V.export(self.s, self.vault)
        return self.only_note()

    def _add_props(self, note, props=None):
        text = note.read_text()
        note.write_text(text.replace("\nchecksum:", "\n" + (props or self.PROPS) + "checksum:", 1)
                        if False else text.replace("\n---\n", "\n" + (props or self.PROPS) + "---\n", 1))

    def test_reexport_preserves_user_properties_when_db_body_updates(self):
        note = self._exported()
        self._add_props(note)
        mid = V.parse(note.read_text())[0]["teresis_id"]
        self.s.update(mid, "Deploys happen on Wednesdays")
        V.export(self.s, self.vault)
        text = note.read_text()
        for line in ("aliases:", "  - foo", "  - bar", "cssclasses:", "  - wide", "owner: ops"):
            self.assertIn(line + "\n", text)
        self.assertIn("Wednesdays", text)
        self.assertEqual(V.user_frontmatter(text), self.PROPS.rstrip().split("\n"))
        before = text
        V.export(self.s, self.vault)
        self.assertEqual(note.read_text(), before)

    def test_block_list_tags_are_kept_as_the_users(self):
        self.s.remember("Rotate logs weekly", scope="work", tags=["ops"])
        V.export(self.s, self.vault)
        note = self.only_note()
        text = note.read_text().replace('tags: ["ops"]', "tags:\n  - ops\n  - infra")
        note.write_text(text)
        mid = V.parse(text)[0]["teresis_id"]
        self.s.update(mid, "Rotate logs daily")
        V.export(self.s, self.vault)
        out = note.read_text()
        self.assertIn("tags:\n  - ops\n  - infra\n", out)
        self.assertEqual(out.count("tags:"), 1)
        self.assertIn("daily", out)

    def test_plain_managed_note_has_no_user_frontmatter(self):
        self.assertEqual(V.user_frontmatter(self._exported().read_text()), [])

    def test_hard_forget_keeps_note_with_user_properties(self):
        note = self._exported()
        self._add_props(note)
        mid = V.parse(note.read_text())[0]["teresis_id"]
        self.s.forget(mid, hard=True)
        rep = V.export(self.s, self.vault)
        self.assertEqual(rep["removed"], [])
        self.assertEqual([k["id"] for k in rep["kept_edited"]], [mid])
        self.assertIn("aliases:", note.read_text())


class ForgottenImportStaysForgotten(Base):
    BODY = "Deploy freezes on Fridays"

    def _imported(self):
        self.vault.mkdir()
        note = self.vault / "ops.md"
        note.write_text(f"---\naliases:\n  - ops\n---\n{self.BODY}\n")
        res = V.import_(self.s, self.vault)
        self.assertEqual(len(res["creates"]), 1)
        V.export(self.s, self.vault)
        self.assertEqual(note.read_text(), f"---\naliases:\n  - ops\n---\n{self.BODY}\n")
        return note, res["creates"][0]["id"]

    def test_hard_forget_is_not_undone_by_reimport(self):
        note, mid = self._imported()
        self.assertEqual(self.s.forget(mid, hard=True), 1)
        res = V.import_(self.s, self.vault)
        self.assertEqual(res["creates"], [])
        self.assertEqual([b["path"] for b in res["blocked_forgotten"]], ["ops.md"])
        self.assertIsNone(self.s.find(self.BODY, scope="global"))

    def test_renamed_note_is_still_blocked(self):
        note, mid = self._imported()
        self.s.forget(mid, hard=True)
        note.rename(self.vault / "renamed.md")
        res = V.import_(self.s, self.vault)
        self.assertEqual(res["creates"], [])
        self.assertEqual([b["path"] for b in res["blocked_forgotten"]], ["renamed.md"])

    def test_rewritten_note_imports_as_new(self):
        note, mid = self._imported()
        self.s.forget(mid, hard=True)
        note.write_text("---\naliases:\n  - ops\n---\nDeploys are fine on Fridays now\n")
        res = V.import_(self.s, self.vault)
        self.assertEqual(len(res["creates"]), 1)
        self.assertEqual(res["blocked_forgotten"], [])

    def test_other_vault_is_not_blocked(self):
        note, mid = self._imported()
        self.s.forget(mid, hard=True)
        other = self.tmp / "other"
        other.mkdir()
        (other / "x.md").write_text(self.BODY + "\n")
        self.assertEqual(len(V.import_(self.s, other)["creates"]), 1)

    def test_tombstone_holds_no_text_or_path(self):
        note, mid = self._imported()
        self.s.forget(mid, hard=True)
        self.s.close()
        raw = b"".join(p.read_bytes() for p in self.tmp.glob("m.db*"))
        for needle in (b"freezes", b"Fridays", b"ops.md", b"vault_path"):
            self.assertNotIn(needle, raw)


class UserComments(Base):
    COMMENTS = ["# before the first property", "  # under a Teresis property", "# before aliases"]

    def _commented(self, *, props: bool) -> tuple[Path, str]:
        mid = self.s.remember("Deploys happen on Tuesdays", scope="work").id
        V.export(self.s, self.vault)
        note = self.only_note()
        first, second, third = self.COMMENTS
        text = note.read_text().replace("---\n", f"---\n{first}\n", 1)
        text = text.replace("\nkind:", f"\n{second}\nkind:", 1)
        tail = f"{third}\n" + ("aliases:\n  - foo\n" if props else "")
        note.write_text(text.replace("\n---\n", f"\n{tail}---\n", 1))
        return note, mid

    def test_comments_survive_reexport(self):
        note, mid = self._commented(props=True)
        self.s.update(mid, "Deploys happen on Wednesdays")
        V.export(self.s, self.vault)
        text = note.read_text()
        self.assertIn("Wednesdays", text)
        self.assertEqual(V.user_frontmatter(text), [*self.COMMENTS, "aliases:", "  - foo"])
        self.assertEqual(text.count("teresis_id:"), 1)
        self.assertEqual(text.count("\nkind:"), 1)
        V.export(self.s, self.vault)
        self.assertEqual(note.read_text(), text)

    def test_note_with_only_comments_is_kept_on_forget(self):
        note, mid = self._commented(props=False)
        self.s.forget(mid, hard=True)
        rep = V.export(self.s, self.vault)
        self.assertEqual(rep["removed"], [])
        self.assertEqual([k["id"] for k in rep["kept_edited"]], [mid])
        self.assertIn(self.COMMENTS[0], note.read_text())


class ImportAttribution(Base):
    OLD = {"author": "alice", "profile": "work", "session_id": "s-1", "platform": "cli", "agent": "codex",
           "message_id": "m-1", "turn_id": "t-1", "promoted_by": "bob", "custom": "kept"}

    def _import_edit(self, old: str, new: str) -> Memory:
        self.s.remember("Standup is at nine", scope="work", key="standup", source="mcp", meta=dict(self.OLD))
        V.export(self.s, self.vault)
        note = self.only_note()
        text = note.read_text()
        self.assertIn(old, text)
        note.write_text(text.replace(old, new, 1))
        res = V.import_(self.s, self.vault)
        self.assertTrue(res["applied"], res)
        return self.s.get(res["updates"][0]["new_id"])

    def _check(self, m: Memory) -> None:
        self.assertEqual((m.source, m.meta["origin"]), ("vault:import", "import"))
        self.assertIsNone(m.agent)
        for field in ("author", "profile", "session_id", "platform", "agent", "message_id", "turn_id",
                      "promoted_by"):
            self.assertIsNone(m.meta.get(field), field)
        self.assertEqual(m.meta["custom"], "kept")

    def test_key_edit_does_not_inherit_the_old_writer(self):
        m = self._import_edit('key: "standup"', 'key: "standup.time"')
        self.assertEqual(m.key, "standup.time")
        self._check(m)

    def test_scope_edit_does_not_inherit_the_old_writer(self):
        m = self._import_edit('scope: "work"', 'scope: "home"')
        self.assertEqual(m.scope, "home")
        self._check(m)


class LegacyRevisions(Base):
    def _edited_with_revision(self, revision) -> None:
        mid = self.s.remember("Backups run nightly", scope="work").id
        V.export(self.s, self.vault)
        note = self.only_note()
        m = self.s.get(mid)
        value = revision(m) if callable(revision) else revision
        note.write_text(note.read_text().replace(f"revision: {m.revision}", f"revision: {value}")
                        .replace("Backups run nightly", "Backups run hourly"))

    def test_single_legacy_revision_is_accepted(self):
        self._edited_with_revision(lambda m: m.legacy_revision)
        p = V.plan(self.s, self.vault)
        self.assertEqual((len(p["updates"]), p["conflicts"]), (1, []))

    def test_every_legacy_revisions_alias_is_accepted(self):
        for alias in ("round1alias", "round3alias"):
            with self.subTest(alias=alias), mock.patch.object(
                    Memory, "legacy_revisions", property(lambda m: ("round1alias", "round3alias")), create=True):
                self._edited_with_revision(alias)
                p = V.plan(self.s, self.vault)
                self.assertEqual((len(p["updates"]), p["conflicts"]), (1, []))
            for n in self.notes():
                n.unlink()
            for row in list(self.s.export()):
                self.s.forget(row["id"], hard=True)

    def test_unknown_revision_is_a_conflict(self):
        self._edited_with_revision("0000000000000000")
        p = V.plan(self.s, self.vault)
        self.assertEqual((p["updates"], len(p["conflicts"])), ([], 1))


class Durability(Base):
    @staticmethod
    def _ident(path: Path) -> tuple[int, int]:
        st = os.stat(path)
        return st.st_dev, st.st_ino

    def _spy(self, synced: list):
        real = os.fsync

        def spy(fd):
            st = os.fstat(fd)
            synced.append((st.st_dev, st.st_ino))
            return real(fd)

        return mock.patch.object(V.os, "fsync", spy)

    def test_note_manifest_and_folders_are_fsynced_before_return(self):
        self.s.remember("Deploys happen on Tuesdays", scope="project/web")
        synced: list = []
        with self._spy(synced):
            V.export(self.s, self.vault)
        for path in (self.only_note(), self.vault / V.MANIFEST, self.vault / "project" / "web",
                     self.vault / "project", self.vault):
            self.assertIn(self._ident(path), synced, path)

    def test_rewritten_note_and_its_folder_are_fsynced(self):
        mid = self.s.remember("Deploys happen on Tuesdays", scope="work").id
        V.export(self.s, self.vault)
        self.s.update(mid, "Deploys happen on Wednesdays")
        synced: list = []
        with self._spy(synced):
            V.export(self.s, self.vault)
        for path in (self.only_note(), self.vault / "work", self.vault):
            self.assertIn(self._ident(path), synced, path)

    def test_root_is_fsynced_when_nothing_changed(self):
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        V.export(self.s, self.vault)
        synced: list = []
        with self._spy(synced):
            V.export(self.s, self.vault)
        self.assertIn(self._ident(self.vault), synced)

    def _failing(self, code: int, *, folders: bool):
        real = os.fsync

        def failing(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode) is folders:
                raise OSError(code, os.strerror(code))
            return real(fd)

        return mock.patch.object(V.os, "fsync", failing)

    def test_file_sync_failure_fails_the_export_and_installs_nothing(self):
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        with self._failing(errno.EIO, folders=False), self.assertRaises(V.SyncFailed):
            V.export(self.s, self.vault)
        self.assertEqual([p for p in self.vault.rglob("*") if p.is_file()], [])

    def test_folder_sync_failure_fails_the_export(self):
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        with self._failing(errno.EIO, folders=True), self.assertRaises(V.SyncFailed):
            V.export(self.s, self.vault)

    def test_unsupported_folder_sync_is_ignored(self):
        self.s.remember("Deploys happen on Tuesdays", scope="work")
        with self._failing(errno.EINVAL, folders=True):
            rep = V.export(self.s, self.vault)
        self.assertEqual((len(rep["written"]), rep["skipped"]), (1, []))


class SlotRaces(Base):
    def _two_vaults(self) -> tuple[Path, Path, str, str]:
        a = self.s.remember("Alpha ships from Berlin", scope="work", key="a").id
        b = self.s.remember("Bravo ships from Lisbon", scope="work", key="b").id
        one, two = self.tmp / "one", self.tmp / "two"
        for vault, key in ((one, "a"), (two, "b")):
            V.export(self.s, vault)
            note = next(p for p in vault.rglob("*.md") if f'key: "{key}"' in p.read_text())
            note.write_text(note.read_text().replace(f'key: "{key}"', 'key: "target"'))
        return one, two, a, b

    def _rows(self) -> list:
        return sorted((r["id"], r.get("key"), r.get("superseded_by")) for r in self.s.export())

    def _race(self, occupant: str | None) -> None:
        one, two, a, b = self._two_vaults()
        first, second = V.plan(self.s, one), V.plan(self.s, two)
        for p in (first, second):
            self.assertEqual([(u["slot_scope"], u["slot_key"], u["slot_occupant"]) for u in p["updates"]],
                             [("work", "target", occupant and self.s.find(occupant, scope="work").id)])
        with mock.patch.object(V, "plan", return_value=first):
            self.assertTrue(V.import_(self.s, one)["applied"])
        winner = first["updates"][0]["new_id"]
        before = self._rows()
        with mock.patch.object(V, "plan", return_value=second):
            res = V.import_(self.s, two)
        self.assertFalse(res["applied"])
        self.assertEqual([c["id"] for c in res["conflicts"]], [b])
        self.assertIn("slot changed", res["conflicts"][0]["reason"])
        self.assertNotIn("new_id", res["updates"][0])
        self.assertEqual(self._rows(), before)
        self.assertIsNone(self.s.get(winner).superseded_by)
        self.assertIsNone(self.s.get(b).superseded_by)

    def test_two_plans_for_a_vacant_slot_cannot_both_apply(self):
        self._race(None)

    def test_two_plans_for_an_occupied_slot_cannot_both_apply(self):
        self.s.remember("Charlie ships from Porto", scope="work", key="target")
        self._race("Charlie ships from Porto")

    def test_slot_vacated_by_the_same_import_is_not_a_conflict(self):
        self.s.remember("Alpha ships from Berlin", scope="work", key="one")
        self.s.remember("Bravo ships from Lisbon", scope="work", key="three")
        V.export(self.s, self.vault)
        for note in self.notes():
            text = note.read_text()
            note.write_text(text.replace('key: "one"', 'key: "two"') if "Alpha" in text
                            else text.replace('key: "three"', 'key: "one"'))
        res = V.import_(self.s, self.vault)
        self.assertTrue(res["applied"], res)
        self.assertEqual({self.s.get(u["new_id"]).key for u in res["updates"]}, {"one", "two"})


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc/self/fd")
class MovedOutsideVault(Base):
    def setUp(self) -> None:
        super().setUp()
        self.mid = self.s.remember("Deploys happen on Tuesdays", scope="work").id
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def _move_on_create(self):
        real = os.open
        fired: list = []

        def racing(path, flags, *a, **kw):
            if not fired and flags & os.O_CREAT and str(path).endswith(".teresis-tmp"):
                fired.append(path)
                os.rename(self.vault / "work", self.outside / "work")
            return real(path, flags, *a, **kw)

        return mock.patch.object(os, "open", racing), fired

    def _outside(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.outside.rglob("*") if p.is_file()}

    def test_new_note_is_refused_before_install(self):
        (self.vault / "work").mkdir(parents=True)
        patch, fired = self._move_on_create()
        with patch:
            rep = V.export(self.s, self.vault)
        self.assertTrue(fired)
        self.assertEqual(rep["written"], [])
        self.assertIn("moved out of the vault", rep["skipped"][0]["reason"])
        self.assertEqual(self._outside(), {})

    def test_existing_note_is_not_replaced(self):
        V.export(self.s, self.vault)
        old = self.only_note().read_bytes()
        name = self.only_note().name
        self.s.update(self.mid, "Deploys happen on Wednesdays")
        patch, fired = self._move_on_create()
        with patch:
            rep = V.export(self.s, self.vault)
        self.assertTrue(fired)
        self.assertEqual(rep["written"], [])
        self.assertEqual(self._outside(), {name: old})

    def test_note_is_not_removed(self):
        V.export(self.s, self.vault)
        root = self.vault.resolve()
        (note,) = V.scan(root)
        old = note.path.read_bytes()
        real = V._read_regular

        def racing(name, dir_fd):
            out = real(name, dir_fd)
            os.rename(self.vault / "work", self.outside / "work")
            return out

        with mock.patch.object(V, "_read_regular", racing):
            self.assertFalse(V._remove_note(root, note))
        self.assertEqual(self._outside(), {note.rel.name: old})


if __name__ == "__main__":
    unittest.main()
