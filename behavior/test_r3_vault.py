"""Round 3 review regressions: Obsidian vault export/import.

Findings covered: 1 (import commits part of its plan), 2 (export discards a key-only edit and
overwrites a foreign manifest), 3 (scoped import/export cross scope boundaries), 9 (filesystem
checks race with the write)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from teresis import vault as _vault
from teresis.store import MemoryStore

from .helpers import ScenarioCase, md_files, parse_note

SENTINEL = b"SENTINEL: outside the vault, must never change\n"


class _VaultCase(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        self.vault = self.tmp / "vault"
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_bytes(SENTINEL)

    def seed(self, content: str, **kw) -> str:
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return s.remember(content, **kw).id
        finally:
            s.close()

    def export(self, *extra: str):
        return self.cli("vault", "export", str(self.vault), *extra)

    def import_(self, *extra: str):
        return self.cli("vault", "import", str(self.vault), *extra)

    def rows(self) -> list[tuple]:
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return sorted((r["id"], r["scope"], r.get("key"), r["content"], r.get("superseded_by"),
                           bool(r.get("deleted_at"))) for r in s.export())
        finally:
            s.close()

    def memory(self, mid: str):
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return s.get(mid)
        finally:
            s.close()

    def note_for(self, needle: str) -> Path:
        hits = [p for p in md_files(self.vault) if needle in p.read_text(encoding="utf-8")]
        self.assertEqual(len(hits), 1, f"expected one note containing {needle!r}: {hits}")
        return hits[0]


# --------------------------------------------------------------------------- finding 1
class R3VaultAtomicImport(_VaultCase):

    def _setup(self) -> None:
        # The "alpha" note sorts (and is applied) before the "zinc" note.
        self.zinc = self.seed("Zinc deploys go out on Mondays", key="deploy.day")
        self.alpha = self.seed("Alpha freeze window starts Thursday noon", key="deploy.freeze")
        self.assertEqual(self.export().returncode, 0)
        a = self.note_for("Alpha freeze window")
        a.write_text(a.read_text(encoding="utf-8")
                     .replace('key: "deploy.freeze"', 'key: "deploy.day"')
                     .replace("Thursday noon", "Friday noon"), encoding="utf-8")
        z = self.note_for("Zinc deploys")
        z.write_text(z.read_text(encoding="utf-8").replace("on Mondays", "on Tuesdays"), encoding="utf-8")
        (self.vault / "global" / "catering.md").write_text("The offsite catering order is due Wednesday\n",
                                                           encoding="utf-8")

    def test_key_move_into_edited_note_slot_exits_2(self):
        self._setup()
        res = self.import_()
        self.assertEqual(res.returncode, 2, f"import must report the slot clash as a conflict (exit 2):\n"
                                            f"{res.stdout}\n{res.stderr}")

    def test_key_move_into_edited_note_slot_leaves_db_unchanged(self):
        self._setup()
        before = self.rows()
        res = self.import_()
        after = self.rows()
        self.assertEqual(after, before, "a failing vault import committed part of its plan:\n"
                         f"{res.stdout}\n{res.stderr}")
        self.assertNotIn("The offsite catering order is due Wednesday", self.active_contents())
        z = self.memory(self.zinc)
        self.assertIsNone(z.superseded_by, "the destination memory was superseded by a failed import")


# --------------------------------------------------------------------------- finding 2
class R3VaultExportKeepsEdits(_VaultCase):

    def _key_edit(self) -> Path:
        self.mid = self.seed("Standup is at 9:30 in room 4", key="team.standup")
        self.assertEqual(self.export().returncode, 0)
        note = self.note_for("Standup is at 9:30")
        note.write_text(note.read_text(encoding="utf-8")
                        .replace('key: "team.standup"', 'key: "team.standup.time"'), encoding="utf-8")
        self.assertEqual(parse_note(note)[0].get("key"), "team.standup.time")
        return note

    def test_reexport_keeps_key_only_frontmatter_edit(self):
        note = self._key_edit()
        edited = note.read_bytes()
        self.export()
        self.assertTrue(note.exists(), "re-export removed the edited note")
        self.assertEqual(parse_note(note)[0].get("key"), "team.standup.time",
                         "re-export reverted the user's frontmatter key edit")
        self.assertEqual(note.read_bytes(), edited, "re-export rewrote a note with a pending key edit")

    def test_key_only_edit_survives_reexport_into_import(self):
        self._key_edit()
        self.export()
        res = self.import_()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            keys = [r.get("key") for r in s.export()
                    if r["content"] == "Standup is at 9:30 in room 4" and not r.get("superseded_by")
                    and not r.get("deleted_at")]
        finally:
            s.close()
        self.assertEqual(keys, ["team.standup.time"], "the key edit vanished from the import")

    def test_first_export_keeps_foreign_manifest_file(self):
        self.seed("The printer on floor 3 needs A4 paper")
        self.vault.mkdir()
        foreign = b'{"owner": "another-sync-tool", "devices": ["laptop", "tablet"]}\n'
        (self.vault / ".teresis-vault.json").write_bytes(foreign)
        self.export()
        self.assertEqual((self.vault / ".teresis-vault.json").read_bytes(), foreign,
                         "first export overwrote a foreign file at the manifest path")


# --------------------------------------------------------------------------- finding 3
class R3VaultScopeBoundaries(_VaultCase):

    def test_scoped_import_of_rescoped_plain_note_leaves_original_scope_alone(self):
        folder = self.vault / "project" / "alpha"
        folder.mkdir(parents=True)
        note = folder / "poker.md"
        note.write_text("Planning poker happens on Wednesdays\n", encoding="utf-8")
        self.assertEqual(self.import_().returncode, 0)
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            orig = [r for r in s.export() if r["content"] == "Planning poker happens on Wednesdays"]
        finally:
            s.close()
        self.assertEqual(len(orig), 1)
        self.assertEqual(orig[0]["scope"], "project/alpha")
        note.write_text("---\nscope: project/beta\n---\nPlanning poker happens on Thursdays\n", encoding="utf-8")
        self.import_("--scope", "project/beta")
        m = self.memory(orig[0]["id"])
        self.assertIsNotNone(m)
        self.assertIsNone(m.superseded_by, "an import scoped to project/beta replaced a project/alpha memory")
        self.assertIsNone(m.deleted_at)
        self.assertEqual(m.content, "Planning poker happens on Wednesdays")
        alpha = [r for r in self.rows() if r[1] == "project/alpha"]
        self.assertEqual(len(alpha), 1, f"an out-of-scope row was added or changed: {alpha}")

    def test_scoped_export_skips_case_variant_scopes(self):
        self.seed("Apollo uses Postgres 16", scope="project/a")
        self.seed("Apollo reports go to the sub team", scope="project/a/sub")
        self.seed("Uppercase tree note about the harbor crane", scope="Project/A/x")
        self.seed("Mixed case note about the river ferry", scope="project/A/y")
        self.assertEqual(self.export("--scope", "project/a").returncode, 0)
        scopes = sorted(parse_note(p)[0].get("scope") for p in md_files(self.vault))
        self.assertEqual(scopes, ["project/a", "project/a/sub"],
                         "scoped export included scopes outside the exact project/a subtree")


# --------------------------------------------------------------------------- finding 9
class R3VaultRaces(_VaultCase):

    def store(self) -> MemoryStore:
        return self.open_store()

    def outside_files(self) -> list[str]:
        return sorted(p.name for p in self.outside.rglob("*"))

    def test_parent_swapped_for_symlink_before_write_stays_inside_vault(self):
        s = self.store()
        s.remember("The web status page is hosted on Pages", scope="project/web")
        parent = self.vault / "project" / "web"
        real_open = os.open
        fired = []

        def racing_open(path, flags, *a, **kw):
            if not fired and flags & os.O_CREAT and parent.is_dir() and not parent.is_symlink():
                fired.append(path)
                os.rename(parent, self.vault / "project" / "web-moved")
                os.symlink(self.outside, parent)
            return real_open(path, flags, *a, **kw)

        with mock.patch.object(os, "open", racing_open):
            try:
                _vault.export(s, self.vault)
            except Exception:
                pass
        self.assertTrue(fired, "the race hook never fired (no file was created)")
        self.assertEqual(self.outside_files(), ["sentinel.txt"],
                         "vault export wrote outside the vault through a swapped-in parent symlink")
        self.assertEqual(self.sentinel.read_bytes(), SENTINEL)

    def test_destination_swapped_for_foreign_file_is_not_overwritten(self):
        s = self.store()
        mid = s.remember("Staging lives in the Frankfurt region").id
        _vault.export(s, self.vault)
        note = md_files(self.vault)[0]
        s.update(mid, "Staging lives in the Amsterdam region")
        foreign = b"---\ntitle: my own file\n---\nWritten by me at the last moment.\n"
        real_open = os.open
        fired = []

        def racing_open(path, flags, *a, **kw):
            if not fired and flags & os.O_CREAT:
                fired.append(path)
                other = note.parent / "swap.bin"
                other.write_bytes(foreign)
                real_replace(other, note)
            return real_open(path, flags, *a, **kw)

        real_replace, real_rename = os.replace, os.rename

        def late(real):
            def racing(src, dst, *a, **kw):  # fallback when no os.open(O_CREAT) was seen
                if not fired and os.fspath(dst) == os.fspath(note):
                    fired.append(dst)
                    other = note.parent / "swap.bin"
                    other.write_bytes(foreign)
                    real_replace(other, note)
                return real(src, dst, *a, **kw)
            return racing

        with mock.patch.object(os, "open", racing_open), mock.patch.object(os, "replace", late(real_replace)), \
                mock.patch.object(os, "rename", late(real_rename)):
            try:
                _vault.export(s, self.vault)
            except Exception:
                pass
        self.assertTrue(fired, "the race hook never fired (the note was not rewritten)")
        self.assertEqual(note.read_bytes(), foreign,
                         "export replaced a foreign file swapped in after its ownership check")

    def test_note_swapped_for_foreign_file_is_not_deleted(self):
        s = self.store()
        mid = s.remember("The old wiki lives on the intranet box").id
        _vault.export(s, self.vault)
        note = md_files(self.vault)[0]
        s.forget(mid, hard=True)
        foreign = b"---\ntitle: replacement note\n---\nThe user's own text, saved just now.\n"
        fired = []
        real = {"unlink": os.unlink, "remove": os.remove, "rename": os.rename, "replace": os.replace}

        def make(name):
            def racing(path, *a, **kw):
                if not fired and (os.fspath(path) == os.fspath(note) or (
                        os.fspath(path) == note.name and in_parent(kw.get("src_dir_fd", kw.get("dir_fd"))))):
                    fired.append(name)
                    other = note.parent / "swap.bin"
                    other.write_bytes(foreign)
                    real["replace"](other, note)
                return real[name](path, *a, **kw)
            return racing

        def in_parent(fd):
            if fd is None:
                return False
            st, want = os.fstat(fd), os.stat(note.parent)
            return (st.st_dev, st.st_ino) == (want.st_dev, want.st_ino)

        with mock.patch.object(os, "unlink", make("unlink")), mock.patch.object(os, "remove", make("remove")), \
                mock.patch.object(os, "rename", make("rename")), mock.patch.object(os, "replace", make("replace")):
            try:
                _vault.export(s, self.vault)
            except Exception:
                pass
        self.assertTrue(note.exists(), "export deleted a foreign file swapped in after its check")
        self.assertTrue(fired, "the race hook never fired (export never attempted to remove the note)")
        self.assertEqual(note.read_bytes(), foreign)


if __name__ == "__main__":
    unittest.main()
