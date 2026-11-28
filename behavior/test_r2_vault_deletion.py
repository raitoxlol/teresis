"""Round 2 - deletion end to end through the Obsidian vault: a forgotten memory's untouched note is
removed by the next export, a user-edited note is kept and reported, and a stale copy of the note
can never bring the forgotten text back."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from .helpers import ScenarioCase, md_files, parse_note


def note_for(vault: Path, mem_id: str) -> Path | None:
    for p in md_files(vault):
        if parse_note(p)[0].get("teresis_id") == mem_id:
            return p
    return None


def set_body(path: Path, new_body: str) -> None:
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    path.write_text(text[: end + 5] + new_body + "\n", encoding="utf-8")


class R2VaultDeletion(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        self.vault = self.tmp / "vault"
        self.vault.mkdir()

    def export(self):
        return self.cli_json("vault", "export", str(self.vault), "--json")[1]

    def import_(self, *extra: str, ok: bool = True):
        return self.cli_json("vault", "import", str(self.vault), "--json", *extra, ok=ok)

    def seed(self) -> dict[str, str]:
        srv = self.server(scope="project/kite", client="claude-code")
        return {
            "doomed": self.remember(srv, "The Kite prototype uses a carbon spar from Halvorsen Composites"),
            "kept": self.remember(srv, "Kite field tests happen on the north beach"),
        }

    def forget(self, mid: str) -> None:
        srv = self.server()
        _, res = self.call(srv, "memory_forget", {"id": mid})
        self.assertGreaterEqual(res["forgotten"], 1)

    def test_export_removes_the_unchanged_note_of_a_forgotten_memory(self):
        """Given an exported vault and a memory then hard-forgotten over MCP,
        when the user exports again,
        then that memory's note (untouched since export) is gone from the vault, the other note stays,
        and no file anywhere in the vault still holds the forgotten text."""
        ids = self.seed()
        self.export()
        path = note_for(self.vault, ids["doomed"])
        self.assertIsNotNone(path)
        self.forget(ids["doomed"])
        self.export()
        self.assertFalse(path.exists(), "the forgotten memory's note should be removed by export")
        self.assertIsNotNone(note_for(self.vault, ids["kept"]))
        for p in self.vault.rglob("*"):
            if p.is_file():
                self.assertNotIn("Halvorsen", p.read_text(encoding="utf-8", errors="replace"), str(p))

    def test_export_keeps_a_user_edited_note_of_a_forgotten_memory_and_reports_it(self):
        """Given an exported note the user edited in Obsidian, and the memory then forgotten in the DB,
        when the user exports again with --json,
        then the edited note is kept byte for byte and the JSON lists it under kept_edited."""
        ids = self.seed()
        self.export()
        path = note_for(self.vault, ids["doomed"])
        set_body(path, "My own notes: the carbon spar cracked twice, ask Halvorsen about a refund")
        edited = path.read_bytes()
        self.forget(ids["doomed"])
        report = self.export()
        self.assertTrue(path.exists(), "export must never delete a note the user edited")
        self.assertEqual(path.read_bytes(), edited)
        kept = report.get("kept_edited")
        self.assertIsInstance(kept, list, report)
        blob = json.dumps(kept)
        self.assertTrue(ids["doomed"] in blob or path.name in blob, report)

    def test_stale_copy_of_a_forgotten_note_is_blocked_on_import(self):
        """Given a copy of an exported note the user saved elsewhere, and the memory then forgotten
        (and its note removed by the next export),
        when the user puts the stale copy back into the vault (unchanged or edited) and imports,
        then the forgotten text never becomes active again and the JSON reports the id under blocked_forgotten."""
        ids = self.seed()
        self.export()
        path = note_for(self.vault, ids["doomed"])
        stale = path.read_text(encoding="utf-8")
        self.forget(ids["doomed"])
        self.export()

        restored = self.vault / "project" / "kite" / "restored-from-backup.md"
        restored.parent.mkdir(parents=True, exist_ok=True)
        restored.write_text(stale, encoding="utf-8")
        _, plan = self.import_(ok=False)
        self.assertIn(ids["doomed"], json.dumps(plan.get("blocked_forgotten")), plan)
        self.assertFalse([c for c in self.active_contents() if "Halvorsen" in c])

        set_body(restored, "The Kite prototype uses a carbon spar from Halvorsen Composites, size 12")
        _, plan = self.import_(ok=False)
        self.assertIn(ids["doomed"], json.dumps(plan.get("blocked_forgotten")), plan)
        self.assertFalse([c for c in self.active_contents() if "Halvorsen" in c])
        self.assertIn("Kite field tests happen on the north beach", self.active_contents())


if __name__ == "__main__":
    unittest.main()
