"""Round 2 - vault frontmatter edits and vault safety on import."""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from .helpers import ScenarioCase, md_files, parse_note, snapshot_tree


def note_for(vault: Path, mem_id: str) -> Path | None:
    for p in md_files(vault):
        if parse_note(p)[0].get("teresis_id") == mem_id:
            return p
    return None


def set_body(path: Path, new_body: str) -> None:
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    path.write_text(text[: end + 5] + new_body + "\n", encoding="utf-8")


def set_frontmatter(path: Path, field: str, value: str) -> None:
    """Set (or add) one frontmatter line, leaving the body and other fields alone."""
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    head, rest = text[4:end].split("\n"), text[end:]
    line = f"{field}: {json.dumps(value)}" if field != "teresis_id" else f"{field}: {value}"
    for i, ln in enumerate(head):
        if ln.startswith(f"{field}:"):
            head[i] = line
            break
    else:
        head.insert(1, line)
    path.write_text("---\n" + "\n".join(head) + rest, encoding="utf-8")


class R2VaultEdits(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        self.vault = self.tmp / "vault"
        self.vault.mkdir()

    def export(self):
        return self.cli_ok("vault", "export", str(self.vault))

    def import_(self, *extra: str, ok: bool = True):
        return self.cli_json("vault", "import", str(self.vault), "--json", *extra, ok=ok)

    def rows(self) -> list[str]:
        return sorted(json.dumps({k: v for k, v in r.items() if k not in ("accessed_at", "access_count")},
                                 sort_keys=True) for r in self.open_store().export())

    # ------------------------------------------------------------------ frontmatter
    def test_changing_key_in_frontmatter_applies_as_a_keyed_correction(self):
        """Given a keyed memory heron.region=us-east-2 and an unkeyed note saying Heron moved to eu-north-1,
        when the user sets `key: heron.region` in the unkeyed note's frontmatter and imports,
        then the note's text becomes the current value of heron.region, us-east-2 is superseded,
        and history for the key lists both values, oldest first."""
        s = self.open_store()
        s.remember("Heron is hosted in us-east-2", scope="project/heron", key="heron.region")
        loose = s.remember("Heron was moved to eu-north-1 last week", scope="project/heron").id
        s.close()
        self.export()
        set_frontmatter(note_for(self.vault, loose), "key", "heron.region")
        self.import_()
        active = self.active_contents()
        self.assertIn("Heron was moved to eu-north-1 last week", active)
        self.assertNotIn("Heron is hosted in us-east-2", active)
        _, hist = self.call(self.server(), "memory_history", {"scope": "project/heron", "key": "heron.region"})
        self.assertEqual([v["content"] for v in hist["versions"]],
                         ["Heron is hosted in us-east-2", "Heron was moved to eu-north-1 last week"])

    def test_changing_scope_to_a_scope_outside_the_import_restriction_is_a_conflict(self):
        """Given an exported note in project/heron,
        when the user edits its frontmatter scope to project/payroll and runs `vault import --scope project/heron`,
        then the import exits nonzero, lists the note under conflicts, and changes nothing in the DB."""
        s = self.open_store()
        mid = s.remember("Heron nightly reports are emailed at 06:00", scope="project/heron").id
        s.remember("Payroll runs on the 25th", scope="project/payroll")
        s.close()
        self.export()
        set_frontmatter(note_for(self.vault, mid), "scope", "project/payroll")
        before = self.rows()
        res, plan = self.import_("--scope", "project/heron", ok=False)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(mid, json.dumps(plan.get("conflicts")), plan)
        self.assertEqual(self.rows(), before)

    def test_editing_teresis_id_to_another_memorys_id_is_a_conflict_not_an_overwrite(self):
        """Given two exported memories A and B,
        when the user edits A's note so its teresis_id is B's id (and edits the body) and imports,
        then the import exits nonzero with a conflict naming B, and neither A nor B changes."""
        s = self.open_store()
        a = s.remember("Heron's on-call phone is the blue Nokia", scope="project/heron").id
        b = s.remember("Heron's status dashboard is grafana.heron.test", scope="project/heron").id
        s.close()
        self.export()
        path = note_for(self.vault, a)
        set_frontmatter(path, "teresis_id", b)
        set_body(path, "Heron's on-call phone is the red Motorola")
        before = self.rows()
        res, plan = self.import_(ok=False)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(b, json.dumps(plan.get("conflicts")), plan)
        self.assertEqual(self.rows(), before)
        active = self.active_contents()
        self.assertIn("Heron's status dashboard is grafana.heron.test", active)
        self.assertNotIn("Heron's on-call phone is the red Motorola", active)

    # ------------------------------------------------------------------ safety
    def test_symlinked_note_pointing_outside_the_vault_is_never_read_or_written(self):
        """Given an outside file and two symlinks in the vault pointing at it (one replacing an exported note,
        one a new note name),
        when the user imports and exports,
        then the outside text never becomes a memory, the memory behind the replaced note is unchanged,
        and the outside file's bytes and mtime are untouched."""
        s = self.open_store()
        mid = s.remember("Heron's staging password rotates monthly", scope="project/heron").id
        s.close()
        self.export()
        outside = self.tmp / "outside-secret.md"
        path = note_for(self.vault, mid)
        fm_text = path.read_text(encoding="utf-8")
        outside.write_text(fm_text.replace("rotates monthly", "is hunter2 OUTSIDE"), encoding="utf-8")
        os.utime(outside, ns=(1_600_000_000_000_000_000,) * 2)
        stat_before = (outside.read_bytes(), outside.stat().st_mtime_ns)
        path.unlink()
        path.symlink_to(outside)
        (self.vault / "project" / "heron" / "linked-plain.md").symlink_to(outside)

        self.import_(ok=False)
        self.export()
        self.import_("--accept-deletes", ok=False)
        self.assertFalse([c for c in self.active_contents() if "OUTSIDE" in c or "hunter2" in c])
        self.assertIn("Heron's staging password rotates monthly", self.active_contents())
        self.assertEqual((outside.read_bytes(), outside.stat().st_mtime_ns), stat_before)
        self.assertTrue(path.is_symlink(), "export must not replace the user's symlink with a file")

    def test_two_notes_claiming_the_same_teresis_id_is_a_conflict_and_nothing_is_applied(self):
        """Given an exported note duplicated into another folder (same teresis_id), one copy edited,
        plus a brand-new plain note,
        when the user imports,
        then the import exits nonzero with a conflict naming that id, and nothing is applied:
        the memory keeps its text and the new note does not become a memory."""
        s = self.open_store()
        mid = s.remember("Heron releases need two approvals", scope="project/heron").id
        s.close()
        self.export()
        path = note_for(self.vault, mid)
        copy_dir = self.vault / "archive"
        copy_dir.mkdir()
        shutil.copy2(path, copy_dir / path.name)
        set_body(copy_dir / path.name, "Heron releases need three approvals")
        (self.vault / "project" / "heron" / "new-idea.md").write_text("Heron should try feature flags\n",
                                                                      encoding="utf-8")
        before = self.rows()
        vault_before = snapshot_tree(self.vault)
        res, plan = self.import_(ok=False)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(mid, json.dumps(plan.get("conflicts")), plan)
        self.assertEqual(self.rows(), before)
        self.assertEqual(snapshot_tree(self.vault), vault_before)

    def test_non_utf8_note_is_skipped_and_reported_while_the_rest_imports(self):
        """Given a vault holding a note with invalid UTF-8 bytes and a valid new note,
        when the user imports,
        then the command succeeds, the JSON reports the bad note as skipped, and the valid note is imported."""
        self.open_store().close()
        folder = self.vault / "project" / "heron"
        folder.mkdir(parents=True)
        (folder / "latin1.md").write_bytes(b"Caf\xe9 notes for Heron \xff\xfe\n")
        (folder / "good.md").write_text("Heron's demo day is the last Friday of the month\n", encoding="utf-8")
        _, plan = self.import_()
        self.assertIn("latin1.md", json.dumps(plan.get("skipped")), plan)
        self.assertIn("Heron's demo day is the last Friday of the month", self.active_contents())


if __name__ == "__main__":
    unittest.main()
