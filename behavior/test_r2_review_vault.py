"""Round 2 review regressions: Obsidian vault export/import safety.

Findings covered: 1 (predictable temp path through a planted symlink), 2 (re-export clobbers an
ignored or unreadable note), 3 (partial commit on a conflicting import), 6 (credential text in
paths and frontmatter), 7 (missing-note detection soft-deletes notes that still exist)."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path

from teresis import sync as _sync
from teresis.store import MemoryStore
from teresis.vault import slug as _slug

from .helpers import ScenarioCase, md_files

SENTINEL = b"SENTINEL: this file lives outside the vault and must never change\n"


class _VaultCase(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        self.vault = self.tmp / "vault"
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_bytes(SENTINEL)

    def seed(self, content: str, **kw) -> str:
        s = self.open_store()
        mid = s.remember(content, **kw).id
        s.close()
        return mid

    def export(self, *extra: str):
        return self.cli("vault", "export", str(self.vault), *extra)

    def import_(self, *extra: str):
        return self.cli("vault", "import", str(self.vault), *extra)

    def snapshot_db(self) -> list[dict]:
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return sorted(s.export(), key=lambda r: r["id"])
        finally:
            s.close()

    def memory(self, mid: str):
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return s.get(mid)
        finally:
            s.close()

    def assert_active(self, mid: str) -> None:
        m = self.memory(mid)
        self.assertIsNotNone(m, "memory row is gone")
        self.assertIsNone(m.deleted_at, "memory was deleted although its note still exists")
        self.assertIsNone(m.superseded_by)

    def only_note(self) -> Path:
        notes = md_files(self.vault)
        self.assertEqual(len(notes), 1, notes)
        return notes[0]

    def make_unreadable(self, path: Path) -> None:
        old = stat.S_IMODE(path.stat().st_mode)
        os.chmod(path, 0)
        self.addCleanup(lambda: os.chmod(path, old) if os.path.lexists(path) else None)


# --------------------------------------------------------------------------- finding 1
class R2ReviewVaultTempSymlink(_VaultCase):

    def test_first_export_does_not_write_through_planted_temp_symlink(self):
        content = "The deploy pipeline runs on Buildkite agents"
        mid = self.seed(content)
        note_dir = self.vault / "global"
        note_dir.mkdir(parents=True)
        name = f"{_slug(content)}-{mid[:8]}.md"
        (note_dir / f".{name}.teresis-tmp").symlink_to(self.sentinel)
        self.export()
        self.assertEqual(self.sentinel.read_bytes(), SENTINEL,
                         "vault export wrote through a symlink planted at its temp path")
        note = note_dir / name
        if os.path.lexists(note):
            self.assertFalse(note.is_symlink(), "the note itself became a symlink to an outside file")

    def test_reexport_does_not_write_through_planted_temp_symlink(self):
        s = self.open_store()
        mid = s.remember("Staging lives in the Frankfurt region").id
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        s.update(mid, "Staging lives in the Amsterdam region")  # the note is rewritten in place
        s.close()
        (note.parent / f".{note.name}.teresis-tmp").symlink_to(self.sentinel)
        self.export()
        self.assertEqual(self.sentinel.read_bytes(), SENTINEL,
                         "vault re-export wrote through a symlink planted at its temp path")
        self.assertFalse(note.is_symlink(), "the note became a symlink to a file outside the vault")

    def test_manifest_write_does_not_follow_planted_temp_symlink(self):
        self.seed("Postgres backups are kept for 30 days")
        self.vault.mkdir()
        for name in ("..teresis-vault.json.teresis-tmp", ".teresis-vault.json.teresis-tmp"):
            (self.vault / name).symlink_to(self.sentinel)
        self.export()
        self.assertEqual(self.sentinel.read_bytes(), SENTINEL,
                         "the manifest write followed a symlink planted at its temp path")
        self.assertFalse((self.vault / ".teresis-vault.json").is_symlink())


# --------------------------------------------------------------------------- finding 2
class R2ReviewVaultClobber(_VaultCase):

    def test_reexport_keeps_teresis_ignore_on_managed_note_at_default_path(self):
        self.seed("The VPN gateway is wg0 on the edge router")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        text = note.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        mine = ("---\nteresis: ignore\n" + text[4:]).replace(
            "The VPN gateway is wg0 on the edge router", "My own notes about the VPN gateway; hands off")
        note.write_text(mine, encoding="utf-8")
        before = note.read_bytes()
        self.export()
        self.assertEqual(note.read_bytes(), before,
                         "re-export rewrote a note the user marked `teresis: ignore`")

    def test_reexport_does_not_overwrite_unreadable_file_at_default_path(self):
        self.seed("Grafana dashboards live in the ops folder")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        users = b"---\ntitle: my private file\n---\nNothing Teresis wrote.\n"
        note.write_bytes(users)
        self.make_unreadable(note)
        self.export()
        os.chmod(note, 0o600)
        self.assertFalse(note.is_symlink())
        self.assertEqual(note.read_bytes(), users,
                         "re-export replaced a file it could not even read")

    def test_reexport_does_not_overwrite_non_utf8_file_at_default_path(self):
        self.seed("The release checklist is in the wiki")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        users = b"\xff\xfe\x00binary attachment the user dropped here\x00\xff"
        note.write_bytes(users)
        self.export()
        self.assertEqual(note.read_bytes(), users,
                         "re-export replaced a file it could not read as text")


# --------------------------------------------------------------------------- finding 3
class R2ReviewVaultPartialImport(_VaultCase):

    def _setup_two_copies_and_new_note(self) -> None:
        self.seed("Deploys go out on Mondays")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        text = note.read_text(encoding="utf-8")
        copy = note.parent / "deploy-day-copy.md"
        note.write_text(text.replace("Deploys go out on Mondays", "Deploys go out on Tuesdays"), encoding="utf-8")
        copy.write_text(text.replace("Deploys go out on Mondays", "Deploys go out on Thursdays"), encoding="utf-8")
        (note.parent / "frankfurt.md").write_text("The staging cluster lives in Frankfurt\n", encoding="utf-8")

    def test_two_edited_copies_of_one_id_exit_2(self):
        self._setup_two_copies_and_new_note()
        res = self.import_()
        self.assertEqual(res.returncode, 2,
                         f"two edited copies of one memory must be a conflict (exit 2):\n{res.stdout}\n{res.stderr}")

    def test_two_edited_copies_of_one_id_leave_db_unchanged(self):
        self._setup_two_copies_and_new_note()
        before = self.snapshot_db()
        self.import_()
        after = self.snapshot_db()
        self.assertEqual([r["content"] for r in after if not r.get("superseded_by")],
                         [r["content"] for r in before if not r.get("superseded_by")],
                         "a conflicting import applied part of its plan")
        self.assertEqual(after, before, "a conflicting import changed the database")
        self.assertNotIn("The staging cluster lives in Frankfurt", self.active_contents(),
                         "the new note was created although the import had a conflict")


# --------------------------------------------------------------------------- finding 6
SECRET_BODY = "Zq8Lm3Vt7Rk2Wp9Xn4Bc6Hd1Fs5Jg0KyTe"
SECRET = "ghp_" + SECRET_BODY


class R2ReviewVaultRedaction(_VaultCase):

    def assert_no_secret_in_tree(self) -> None:
        needle = SECRET_BODY[:16].casefold()
        for p in sorted(self.vault.rglob("*")):
            rel = p.relative_to(self.vault).as_posix()
            self.assertNotIn(needle, rel.casefold(), f"credential text leaked into the path {rel!r}")
            if p.is_file() and not p.is_symlink():
                data = p.read_bytes().decode("utf-8", "replace").casefold()
                self.assertNotIn(needle, data, f"credential text leaked into {rel!r}")

    def test_credential_in_content_not_in_filename_or_frontmatter(self):
        # A peer running an older version can sync in raw content; export must still redact it.
        s = self.open_store()
        now = s.clock()
        _sync.merge(s, [{"id": "a1b2c3d4e5f60718", "scope": "global", "kind": "fact",
                         "content": f"{SECRET} is the CI deploy token", "created_at": now, "updated_at": now}])
        s.close()
        self.export()
        self.assertTrue(md_files(self.vault), "nothing exported")
        self.assert_no_secret_in_tree()

    def test_credential_in_key_not_in_frontmatter_or_paths(self):
        srv = self.server()
        self.remember(srv, "The CI deploy token rotates monthly", key=f"ci.{SECRET}")
        self.export()
        self.assertTrue(md_files(self.vault), "nothing exported")
        self.assert_no_secret_in_tree()


# --------------------------------------------------------------------------- finding 7
class R2ReviewVaultMissingNotes(_VaultCase):

    def test_renamed_and_ignored_note_is_not_soft_deleted(self):
        mid = self.seed("Our on-call handbook is in Notion")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        text = note.read_text(encoding="utf-8")
        moved = note.parent / "kept-by-me.md"
        moved.write_text("---\nteresis: ignore\n" + text[4:], encoding="utf-8")
        note.unlink()
        self.import_("--accept-deletes")
        self.assert_active(mid)

    def test_note_inside_unreadable_folder_is_not_soft_deleted(self):
        mid = self.seed("The status page is hosted on Cloudflare Pages", scope="project/web")
        self.assertEqual(self.export().returncode, 0)
        note = self.only_note()
        folder = note.parent
        self.assertNotEqual(folder, self.vault)
        old = stat.S_IMODE(folder.stat().st_mode)
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, old)
        self.import_("--accept-deletes")
        os.chmod(folder, old)
        self.assertTrue(note.is_file())
        self.assert_active(mid)


if __name__ == "__main__":
    unittest.main()
