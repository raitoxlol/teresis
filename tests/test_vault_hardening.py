"""Vault hardening: exact-text replacement, dir_fd scan, frontmatter edits, import conflicts, manifest."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import vault as V
from teresis.store import MemoryStore, RevisionConflict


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


class ExistsAt(Base):
    def test_exists_at(self):
        d = self.tmp / "d"
        d.mkdir()
        (d / "f").write_text("x")
        fd = os.open(d, os.O_RDONLY)
        try:
            self.assertTrue(V._exists_at("f", fd))
            self.assertFalse(V._exists_at("nope", fd))
        finally:
            os.close(fd)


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
        self.s = MemoryStore(self.db, embedder=None, reranker=None)


if __name__ == "__main__":
    unittest.main()
