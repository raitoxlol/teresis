"""Obsidian vault round-trip via `teresis --db DB vault export|import`."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from .helpers import ScenarioCase, md_files, origin_of, parse_note, snapshot_tree

FRONTMATTER_KEYS = ("teresis_id", "scope", "kind", "origin", "created", "updated", "revision")
OLD = 1_600_000_000_000_000_000  # a fixed past mtime in ns, so any rewrite is visible


def note_for(vault: Path, mem_id: str) -> Path | None:
    for p in md_files(vault):
        fm, _ = parse_note(p)
        if fm.get("teresis_id") == mem_id:
            return p
    return None


def set_body(path: Path, new_body: str) -> None:
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    path.write_text(text[: end + 5] + new_body + "\n", encoding="utf-8")


class VaultScenarios(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        self.vault = self.tmp / "vault"
        self.vault.mkdir()

    def export(self, *extra: str):
        return self.cli_ok("vault", "export", str(self.vault), *extra)

    def import_(self, *extra: str, ok: bool = True):
        return self.cli_json("vault", "import", str(self.vault), "--json", *extra, ok=ok)

    def seed(self):
        s = self.open_store()
        ids = {
            "keyed": s.remember("The Alpha service is written in Go", scope="project/alpha", key="alpha.lang").id,
            "plain": s.remember("Alpha releases are tagged on Thursdays", scope="project/alpha").id,
            "global": s.remember("Prefer metric units in all answers", kind="preference").id,
        }
        old = s.remember("The Beta service is written in Ruby", scope="project/beta", key="beta.lang").id
        ids["beta"] = s.remember("The Beta service is written in Elixir", scope="project/beta", key="beta.lang").id
        gone = s.remember("This note was soft deleted", scope="project/alpha").id
        s.forget(gone)
        s.close()
        return ids, old, gone

    def test_export_writes_one_note_per_active_memory_with_frontmatter(self):
        """Given active, superseded and soft-deleted memories in several scopes,
        when the user runs `vault export DIR`,
        then there is exactly one note per active memory at DIR/<scope>/<slug>-<id8>.md with full frontmatter
        and the memory text as body, and none for superseded or deleted rows."""
        ids, old, gone = self.seed()
        self.export()
        notes = md_files(self.vault)
        self.assertEqual(len(notes), 4, [str(p) for p in notes])
        s = self.open_store()
        for mid in ids.values():
            m = s.get(mid)
            path = note_for(self.vault, mid)
            self.assertIsNotNone(path, f"no note for {mid}")
            self.assertEqual(path.parent, self.vault / m.scope)
            self.assertTrue(path.name.endswith(f"-{mid[:8]}.md"), path.name)
            self.assertGreater(len(path.name), len(f"-{mid[:8]}.md"), "slug missing")
            fm, body = parse_note(path)
            for k in FRONTMATTER_KEYS:
                self.assertIn(k, fm, f"{k} missing in {path}")
            self.assertEqual(fm["scope"], m.scope)
            self.assertEqual(fm["kind"], m.kind)
            self.assertEqual(body.strip(), m.content)
            if m.key:
                self.assertEqual(fm.get("key"), m.key)
        self.assertIsNone(note_for(self.vault, old))
        self.assertIsNone(note_for(self.vault, gone))

    def test_export_with_scope_only_writes_that_scope(self):
        """Given memories in project/alpha and elsewhere,
        when the user runs `vault export DIR --scope project/alpha`,
        then only project/alpha notes are written."""
        ids, _, _ = self.seed()
        self.export("--scope", "project/alpha")
        found = {parse_note(p)[0].get("teresis_id") for p in md_files(self.vault)}
        self.assertEqual(found, {ids["keyed"], ids["plain"]})

    def test_export_redacts_secrets_and_never_writes_outside_the_vault(self):
        """Given memories holding raw credential-shaped strings and one with a path-traversal scope,
        when the user exports the vault,
        then no exported file contains the secrets and nothing is written outside DIR."""
        s = self.open_store()
        s.remember("The deploy key is AKIAIOSFODNN7EXAMPLQ for the build bot", scrub_secrets=False)
        s.remember("Use sk-proj-abcdefghijklmnopqrstuvwxyz0123456789 for the eval runs", scrub_secrets=False)
        s.remember("A note filed under a hostile scope", scope="../../escaped")
        s.close()
        outside_before = {p for p in self.tmp.rglob("*") if self.vault not in p.parents and p != self.vault}
        self.export()
        outside_after = {p for p in self.tmp.rglob("*") if self.vault not in p.parents and p != self.vault}
        new_outside = {p for p in outside_after - outside_before if not p.name.startswith("memory.db")}
        self.assertEqual(new_outside, set())
        self.assertEqual(list(self.tmp.parent.glob("escaped*")), [])
        blob = "".join(p.read_text(encoding="utf-8") for p in md_files(self.vault))
        self.assertNotIn("AKIAIOSFODNN7EXAMPLQ", blob)
        self.assertNotIn("sk-proj-abcdefghijklmnopqrstuvwxyz0123456789", blob)
        self.assertIn("build bot", blob)
        self.assertIn("hostile scope", blob)

    def test_re_export_without_changes_rewrites_nothing(self):
        """Given a freshly exported vault,
        when the user exports again with no changes in the DB,
        then no file's bytes or modification time change."""
        self.seed()
        self.export()
        for p in md_files(self.vault):
            os.utime(p, ns=(OLD, OLD))
        before = snapshot_tree(self.vault)
        self.export()
        self.assertEqual(snapshot_tree(self.vault), before)

    def test_import_of_a_body_edited_in_the_vault_creates_a_new_version(self):
        """Given an exported note whose body the user edits in Obsidian (DB unchanged since export),
        when the user runs `vault import`,
        then the memory gets a new version with the edited text and origin import, and the old text is in history."""
        ids, _, _ = self.seed()
        self.export()
        path = note_for(self.vault, ids["plain"])
        set_body(path, "Alpha releases are tagged on Fridays after the demo")
        self.import_()
        active = self.active_contents()
        self.assertIn("Alpha releases are tagged on Fridays after the demo", active)
        self.assertNotIn("Alpha releases are tagged on Thursdays", active)
        srv = self.server()
        _, hist = self.call(srv, "memory_history", {"id": ids["plain"]})
        contents = [v["content"] for v in hist["versions"]]
        self.assertEqual(contents, ["Alpha releases are tagged on Thursdays",
                                    "Alpha releases are tagged on Fridays after the demo"])
        self.assertEqual(origin_of(hist["versions"][-1]), "import")

    def test_renamed_note_is_not_duplicated_or_changed(self):
        """Given an exported note that the user renames in the vault (same teresis_id),
        when the user imports,
        then no memory is added or changed."""
        ids, _, _ = self.seed()
        self.export()
        before = sorted(self.active_contents())
        path = note_for(self.vault, ids["global"])
        path.rename(path.with_name("my-units-preference.md"))
        self.import_()
        self.assertEqual(sorted(self.active_contents()), before)
        s = self.open_store()
        self.assertEqual(len(s.history(ids["global"])), 1)
        self.assertIsNone(s.get(ids["global"]).superseded_by)

    def test_new_plain_note_is_imported_and_claimed_on_next_export_without_duplicates(self):
        """Given a new note without teresis frontmatter written by the user in project/alpha,
        when the user imports and then exports,
        then it becomes one memory with origin import, and afterwards exactly one note holds it, now with teresis_id."""
        self.seed()
        self.export()
        new = self.vault / "project" / "alpha" / "groceries.md"
        new.write_text("Buy oat milk for the Alpha team fridge on Fridays\n", encoding="utf-8")
        self.import_()
        matches = [c for c in self.active_contents() if c == "Buy oat milk for the Alpha team fridge on Fridays"]
        self.assertEqual(len(matches), 1)
        srv = self.server()
        _, mems = self.recall(srv, "oat milk fridge", scope="project/alpha")
        hit = next(m for m in mems if "oat milk" in m["content"])
        self.assertEqual(origin_of(hit), "import")

        self.export()
        holders = [p for p in md_files(self.vault) if "oat milk" in parse_note(p)[1]]
        self.assertEqual(len(holders), 1, holders)
        self.assertEqual(parse_note(holders[0])[0].get("teresis_id"), hit["id"])
        self.import_()
        self.assertEqual(len([c for c in self.active_contents() if "oat milk" in c]), 1)

    def test_note_deleted_from_vault_is_only_deleted_with_accept_deletes(self):
        """Given an exported note that the user deletes from the vault,
        when the user imports without --accept-deletes,
        then the memory remains and the JSON plan lists it under deletes; with --accept-deletes it is removed."""
        ids, _, _ = self.seed()
        self.export()
        note_for(self.vault, ids["plain"]).unlink()
        _, plan = self.import_()
        self.assertIn(ids["plain"], json.dumps(plan.get("deletes")))
        self.assertIn("Alpha releases are tagged on Thursdays", self.active_contents())
        self.import_("--accept-deletes")
        self.assertNotIn("Alpha releases are tagged on Thursdays", self.active_contents())
        self.assertIn("The Alpha service is written in Go", self.active_contents())

    def test_conflicting_edits_in_vault_and_db_change_nothing_and_exit_nonzero(self):
        """Given a note edited in the vault while the same memory was also changed in the DB since export,
        when the user imports,
        then the DB keeps its own change, the command exits nonzero (2), the JSON lists a conflict,
        and the vault file is untouched."""
        ids, _, _ = self.seed()
        self.export()
        path = note_for(self.vault, ids["keyed"])
        set_body(path, "The Alpha service is written in Rust (vault edit)")
        vault_bytes = path.read_bytes()
        s = self.open_store()
        s.update(ids["keyed"], "The Alpha service is written in Zig (db edit)")
        s.close()
        res, plan = self.import_(ok=False)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(ids["keyed"], json.dumps(plan.get("conflicts")))
        active = self.active_contents()
        self.assertIn("The Alpha service is written in Zig (db edit)", active)
        self.assertNotIn("The Alpha service is written in Rust (vault edit)", active)
        self.assertEqual(path.read_bytes(), vault_bytes)

    def test_dry_run_import_changes_nothing_in_db_or_vault(self):
        """Given an edited note, a new plain note and a deleted note in the vault,
        when the user runs `vault import --dry-run --accept-deletes`,
        then neither the DB nor any vault file changes, but the plan still describes the work."""
        ids, _, _ = self.seed()
        self.export()
        set_body(note_for(self.vault, ids["plain"]), "Alpha releases are tagged on Mondays")
        (self.vault / "project" / "alpha" / "idea.md").write_text("Try canary deploys for Alpha\n", encoding="utf-8")
        note_for(self.vault, ids["global"]).unlink()
        vault_before = snapshot_tree(self.vault)
        db_before = sorted(json.dumps(r, sort_keys=True) for r in self.open_store().export())
        _, plan = self.import_("--dry-run", "--accept-deletes")
        self.assertEqual(snapshot_tree(self.vault), vault_before)
        db_after = sorted(json.dumps(r, sort_keys=True) for r in self.open_store().export())
        self.assertEqual(db_after, db_before)
        self.assertIn(ids["global"], json.dumps(plan.get("deletes")))

    def test_notes_marked_teresis_ignore_are_never_touched(self):
        """Given a user note with frontmatter `teresis: ignore` inside the vault,
        when the user exports, imports (even with --accept-deletes) and exports again,
        then that file is never modified or deleted and its text never becomes a memory."""
        self.seed()
        own = self.vault / "project" / "alpha" / "journal.md"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text("---\nteresis: ignore\n---\nPrivate journal: felt great about the Alpha launch\n",
                       encoding="utf-8")
        os.utime(own, ns=(OLD, OLD))
        stat_before = (own.read_bytes(), own.stat().st_mtime_ns)
        self.export()
        self.import_("--accept-deletes")
        self.export()
        self.assertTrue(own.exists())
        self.assertEqual((own.read_bytes(), own.stat().st_mtime_ns), stat_before)
        self.assertFalse([c for c in self.active_contents() if "Private journal" in c])

    def test_export_import_export_is_byte_identical(self):
        """Given a populated DB,
        when the user exports, imports the untouched vault, and exports again,
        then the vault bytes are identical and the DB gained no versions."""
        self.seed()
        self.export()
        first = {k: v[0] for k, v in snapshot_tree(self.vault).items()}
        rows_before = len(list(self.open_store().export()))
        self.import_()
        self.export()
        second = {k: v[0] for k, v in snapshot_tree(self.vault).items()}
        self.assertEqual(second, first)
        self.assertEqual(len(list(self.open_store().export())), rows_before)


if __name__ == "__main__":
    unittest.main()
