from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from teresis import clients, vault
from teresis.evidence import build_packet
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import MAX_MEMORY_CHARS, MAX_TOOL_OUTPUT_CHARS, Server
from teresis.store import MemoryStore
from teresis.text import estimate_tokens


LESSON = {
    "trigger": "Amber indicator flashes",
    "steps": ["Read the tachometer", "Close the bypass"],
    "checks": ["Confirm pressure is steady"],
    "why": "This isolates the return loop",
    "dead_ends": ["Resetting the panel only clears the indicator"],
}
ACCOUNTABLE = {
    "when": "Amber indicator flashes",
    "how": ["Open the return valve"],
    "check": ["Confirm pressure is steady"],
    "source": "Pump log entry 14",
    "exception": "Pressure is below the minimum",
}


class StructuredLessons(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "memory.db"
        self.store = self.open()

    def open(self, db=None):
        store = MemoryStore(db or self.db, embedder=None, reranker=None)
        self.addCleanup(store.close)
        return store

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "teresis", "--db", str(self.db), *args],
            env={**os.environ, "TERESIS_EMBED": ""}, text=True, capture_output=True, check=True,
        ).stdout

    def test_cli_recall_and_context(self):
        self.cli("remember", "Recover the pump", "--kind", "lesson",
                 "--trigger", LESSON["trigger"], "--step", LESSON["steps"][0],
                 "--step", LESSON["steps"][1], "--check", LESSON["checks"][0],
                 "--why", LESSON["why"], "--dead-end", LESSON["dead_ends"][0])
        text = self.cli("recall", "tachometer")
        self.assertIn("When: Amber indicator flashes", text)
        self.assertLess(text.index("Step 1: Read the tachometer"), text.index("Step 2: Close the bypass"))
        self.assertIn("Dead end: Resetting the panel", text)
        context = self.store.context(query="tachometer", budget_tokens=300)
        self.assertIn("Check: Confirm pressure is steady", context)
        self.assertLessEqual(estimate_tokens(context), 300)
        self.assertEqual(self.store.recall("tachometer", budget_tokens=10), [])

    def test_mcp_and_hermes_packet(self):
        server = Server(self.store)
        _, saved = server._call_tool("memory_remember", {
            "content": "Recover the pump", "kind": "lesson", "lesson": LESSON,
        })
        with self.assertRaisesRegex(ValueError, "kind lesson"):
            server._call_tool("memory_remember", {"content": "Pump", "lesson": LESSON})
        text, result = server._call_tool("memory_recall", {"query": "Amber indicator"})
        self.assertIn("Why: This isolates the return loop", text)
        self.assertEqual(result["memories"][0]["meta"]["lesson"], LESSON)
        packet = build_packet(self.store, "Amber indicator", ["global"], limit=4, budget=180)
        self.assertIn(saved["id"], packet.text)
        self.assertIn("Step 1: Read the tachometer", packet.text)
        self.assertLessEqual(estimate_tokens(packet.text), 180)
        small = build_packet(self.store, "Amber indicator", ["global"], limit=4, budget=12)
        self.assertNotIn(saved["id"], small.text)
        self.assertLessEqual(estimate_tokens(small.text), 12)

    def test_named_client_mcp_and_hermes_lesson_grants(self):
        scope, other = "hermes/alpha", "hermes/beta"
        private = self.store.remember("Hidden impeller", scope=other, kind="lesson",
                                      meta={"lesson": {"steps": ["Use the purple spindle"]}}).id
        clients.grant(self.store, "alpha", scope, write=True)
        clients.grant(self.store, "alpha", other)
        server = Server(self.store, default_scope=scope, client="alpha", allow_private=True)
        lesson = {"content": "Recover the pump", "kind": "lesson", "lesson": LESSON}
        _, saved = server.call_tool("memory_remember", lesson)
        mid = saved["id"]
        self.assertEqual(self.store.get(mid).meta["client"], "alpha")
        older = self.store.remember("Previous pump procedure", scope=other, kind="lesson", meta={"lesson": LESSON})
        moved = self.store.remember("Moved pump procedure", scope=scope, kind="lesson", meta={"lesson": LESSON},
                                    replaces=older.id, _any_scope=True)
        self.assertEqual(server.call_tool("memory_forget", {"id": moved.id})[1]["forgotten"], 1)
        self.assertIsNotNone(self.store.get(older.id))
        clients.grant(self.store, "alpha", scope)
        with self.assertRaisesRegex(PermissionError, "no write grant"):
            server.call_tool("memory_update", {"id": mid, "content": "Change the lesson"})
        p = TeresisMemoryProvider({"client": "alpha", "db_path": str(self.db), "embed": "none",
                                   "prefetch_min_score": 0.0})
        p.initialize("test", hermes_home=str(self.root), agent_identity="alpha", platform="cli")
        self.addCleanup(p.shutdown)
        self.assertIn(LESSON["steps"][0], p.prefetch("tachometer standby pump"))
        self.assertNotIn("purple spindle", p.handle_tool_call("memory_get", {"ids": [private]}))
        self.assertIn("error", json.loads(p.handle_tool_call("memory_remember", lesson)))
        clients.revoke(self.store, "alpha", scope)
        self.assertEqual(p.prefetch("tachometer standby pump"), "")
        self.assertEqual(server.call_tool("memory_get", {"ids": [mid]})[1]["memories"], [])

    def test_named_client_cli_and_vault_lesson_grants(self):
        scope, other = "project/shop", "project/private"
        flags = ("--kind", "lesson", "--step", LESSON["steps"][0])
        clients.grant(self.store, "reader", scope)
        clients.grant(self.store, "writer", scope, write=True)
        private = self.store.remember("Private vault lesson", scope=other, kind="lesson", meta={"lesson": LESSON})
        saved = json.loads(self.cli("--client", "writer", "--json", "remember", "Recover the pump",
                                    "--scope", scope, *flags))
        target = saved["id"]
        folder = self.root / "notes"
        self.cli("--client", "reader", "vault", "export", str(folder), "--scope", scope)
        note, = folder.rglob("*.md")
        before = note.read_text()
        self.assertIn(LESSON["steps"][0], before)
        self.assertNotIn(private.id, before)
        note.write_text(before.replace(LESSON["steps"][0], "Open the return valve"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("--client", "reader", "vault", "import", str(folder), "--scope", scope)
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("--client", "reader", "update", target, "Replace the summary")
        self.assertEqual(self.store.get(target).meta["lesson"]["steps"], LESSON["steps"][:1])
        note.write_text(note.read_text().replace(f'scope: "{scope}"', f'scope: "{other}"'))
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("--client", "writer", "vault", "import", str(folder), "--scope", scope)
        note.write_text(note.read_text().replace(f'scope: "{other}"', f'scope: "{scope}"'))
        self.cli("--client", "writer", "vault", "import", str(folder), "--scope", scope)
        text = self.cli("--client", "reader", "recall", "return valve", "--scope", scope)
        self.assertIn("Open the return valve", text)
        self.assertNotIn("Private vault lesson", text)
        clients.revoke(self.store, "reader", scope)
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli("--client", "reader", "vault", "export", str(folder), "--scope", scope)

    def test_accountable_lesson_steps_require_evaluation_and_revoke_is_final(self):
        scope = "project/shop"
        clients.grant(self.store, "pump", scope)
        server = Server(self.store, default_scope=scope, client="pump")
        mid = self.store.remember("Recover the pump", kind="lesson", scope=scope,
                                  meta={"lesson": ACCOUNTABLE}).id
        args = {"id": mid, "observed": " AMBER indicator  flashes "}
        for extra in ({}, {"exception_present": True}, {"observed": "Different condition", "exception_present": False}):
            _, result = server.call_tool("memory_lesson", {**args, **extra})
            self.assertEqual(result["status"], "not_applicable")
            self.assertNotIn("how", result)
        normal = server.call_tool("memory_recall", {"query": "Recover pump"})
        self.assertNotIn(ACCOUNTABLE["how"][0], str(normal))
        _, result = server.call_tool("memory_lesson", {**args, "exception_present": False})
        self.assertEqual(result, {"status": "apply", **{k: ACCOUNTABLE[k] for k in ("how", "check", "source")}})
        with self.assertRaises(PermissionError):
            server.call_tool("memory_lesson", {"id": mid, "action": "revoke"})
        clients.grant(self.store, "pump", scope, write=True)
        self.cli("--client", "pump", "lesson", "revoke", mid)
        _, result = server.call_tool("memory_lesson", {**args, "exception_present": False})
        self.assertEqual(result, {"status": "revoked"})
        self.assertNotIn(ACCOUNTABLE["how"][0], str(server.call_tool("memory_history", {"id": mid})))
        self.assertEqual(server.call_tool("memory_get", {"ids": [mid]})[1]["memories"], [])

    def test_named_client_cli_review_limits_queue_and_checks_write_grants(self):
        def proposal(scope, content):
            return self.store.remember(content, scope=scope, kind="candidate", source="hermes:session-end",
                                       meta={"candidate_kind": "lesson", "review_only": True,
                                             "lesson": ACCOUNTABLE}).id

        mid = proposal("project/shop", "Recover the pump")
        hidden = proposal("project/other", "Private schematic")
        clients.grant(self.store, "inspector", "project/shop")
        flags = ("--client", "inspector", "--json", "review")
        row, = json.loads(self.cli(*flags, "list"))
        self.assertEqual((row["id"], row["lesson"]), (mid, ACCOUNTABLE))
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli(*flags, "promote", mid)
        clients.grant(self.store, "inspector", "project/shop", write=True)
        with self.assertRaises(subprocess.CalledProcessError):
            self.cli(*flags, "reject", hidden)
        self.cli(*flags, "promote", mid)
        self.assertEqual(json.loads(self.cli(*flags, "list")), [])
        self.assertEqual(self.store.get(hidden).kind, "candidate")
        clients.revoke(self.store, "inspector", "project/shop")
        self.assertEqual(json.loads(self.cli(*flags, "list")), [])

    def test_normalization_and_revisions(self):
        store = self.store
        plain = store.remember("Recover the pump", kind="lesson")
        saved = store.remember("Recover the pump", kind="lesson", meta={
            "lesson": {**LESSON, "trigger": " Amber indicator flashes "}, "custom": True,
        })
        self.assertNotEqual(plain.id, saved.id)
        self.assertEqual(store.get(saved.id).meta["lesson"], LESSON)
        self.assertIs(store.get(saved.id).meta["custom"], True)
        self.assertEqual(store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON}).id, saved.id)
        changed = store.update(saved.id, meta={"lesson": {"steps": ["Inspect the impeller"]}})
        self.assertIn("impeller", store.get(changed.id).content)
        self.assertNotIn("tachometer", store.get(changed.id).content)
        self.assertEqual(store.get(plain.id).content, "Recover the pump")
        for fields in (None, {"steps": "one"}, {"why": " "}, {"unknown": []}, {"checks": [True]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                store.remember("Invalid lesson", kind="lesson", meta={"lesson": fields})

    def test_export_and_vault_round_trip(self):
        saved = self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        imported = self.open(self.root / "imported.db")
        self.assertEqual(imported.import_(json.loads(json.dumps(list(self.store.export())))), 1)
        self.assertEqual(imported.get(saved.id).meta["lesson"], LESSON)
        self.assertEqual(imported.recall("tachometer")[0].id, saved.id)

        folder = self.root / "vault"
        vault.export(self.store, folder)
        restored = self.open(self.root / "restored.db")
        report = vault.import_(restored, folder)
        self.assertTrue(report["applied"], report)
        self.assertEqual(restored.recall("tachometer")[0].meta["lesson"], LESSON)
        self.assertEqual(vault.import_(restored, folder)["unchanged"], 1)
        note, = folder.rglob("*.md")
        note.write_text(note.read_text().replace("Recover the pump", "Recover the standby pump"))
        update = vault.import_(self.store, folder)
        self.assertTrue(update["applied"], update)
        self.assertEqual(self.store.recall("tachometer")[0].meta["lesson"], LESSON)

    def test_vault_step_edit_replaces_search_content(self):
        self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        folder = self.root / "vault"
        vault.export(self.store, folder)
        note, = folder.rglob("*.md")
        text = note.read_text()
        self.assertEqual(vault.parse(text)[1].strip(), "Recover the pump")
        note.write_text(text.replace("Close the bypass", "Open the return valve"))
        vault.export(self.store, folder)
        self.assertIn("Open the return valve", note.read_text())
        report = vault.import_(self.store, folder)
        self.assertTrue(report["applied"], report)
        current = self.store.recall("valve")[0]
        self.assertEqual(current.meta["lesson"]["steps"], ["Read the tachometer", "Open the return valve"])
        self.assertNotIn("Close the bypass", current.content)
        self.assertEqual(self.store.recall("bypass"), [])
        vault.export(self.store, folder)
        self.assertEqual(vault.import_(self.store, folder)["unchanged"], 1)

    def test_vault_preserves_summary_that_repeats_a_step(self):
        step = "Photograph the ziggurat"
        body = f"Recover the relic\n\n{step}"
        self.store.remember("Recover the relic", kind="lesson", meta={"lesson": {"steps": [step]}})
        folder = self.root / "vault"
        vault.export(self.store, folder)
        note, = folder.rglob("*.md")
        note.write_text(note.read_text().replace("\n---\nRecover the relic\n", f"\n---\n{body}\n"))
        report = vault.import_(self.store, folder)
        self.assertEqual(len(report["updates"]), 1, report)
        vault.export(self.store, folder)
        self.assertEqual(vault.parse(note.read_text())[1].strip(), body)
        note.write_text("\n".join(line for line in note.read_text().splitlines() if not line.startswith("teresis_lesson:")))
        report = vault.import_(self.store, folder)
        self.assertEqual(len(report["updates"]), 1, report)
        self.assertEqual(self.store.recall("ziggurat")[0].content, body)

        saved = self.store.remember(body, kind="lesson", meta={"lesson": {"steps": [step]}},
                                    scope="project/replica")
        replica = self.open(self.root / "summary.db")
        replica.import_(list(self.store.export(scope="project/replica")))
        edited = replica.update(saved.id, meta={"lesson": {}})
        self.assertEqual(replica.get(edited.id).content, body)

    def test_restored_vault_lesson_accepts_field_removal_and_exports_in_place(self):
        for i, replacement in enumerate(('teresis_lesson: "{}"', "")):
            with self.subTest(replacement=replacement):
                origin = self.open(self.root / f"origin-{i}.db")
                origin.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
                folder = self.root / f"vault-{i}"
                vault.export(origin, folder)
                restored = self.open(self.root / f"restored-{i}.db")
                self.assertTrue(vault.import_(restored, folder)["applied"])
                note, = folder.rglob("*.md")
                note.write_text("\n".join(replacement if line.startswith("teresis_lesson:") else line
                                          for line in note.read_text().splitlines()) + "\n")
                report = vault.import_(restored, folder)
                self.assertEqual(len(report["updates"]), 1, report)
                self.assertEqual(restored.recall("tachometer"), [])
                vault.export(restored, folder)
                self.assertEqual(list(folder.rglob("*.md")), [note])
                self.assertNotIn("teresis_lesson:", note.read_text())
                self.assertEqual(vault.import_(restored, folder)["unchanged"], 1)

    def test_json_restore_preserves_legacy_lesson_metadata(self):
        ordinary = self.store.remember("Legacy chapter").id
        other = self.store.remember("Keep the other record").id
        rows = list(self.store.export())
        next(row for row in rows if row["id"] == ordinary)["meta"] = {"lesson": "chapter three"}
        restored = self.open(self.root / "legacy.db")
        self.assertEqual(restored.import_(rows), 2)
        self.assertEqual(restored.get(ordinary).meta, {"lesson": "chapter three"})
        self.assertEqual(restored.get(other).content, "Keep the other record")

    def test_cli_json_read_can_be_passed_back_to_update(self):
        saved = json.loads(self.cli("remember", "--json", "Inspect the kiln", "--kind", "lesson",
                                    "--step", "Record the pyrometer"))
        row, = json.loads(self.cli("recall", "--json", "pyrometer"))
        self.assertEqual(row["content"], "Inspect the kiln")
        updated = json.loads(self.cli("update", "--json", saved["id"], row["content"]))
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(len(self.store.history(saved["id"])), 1)
        self.assertEqual(self.store.get(saved["id"]).content, "Inspect the kiln\n\nRecord the pyrometer")

    def test_copied_note_preserves_pending_field_removal_on_export(self):
        self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        origin = self.root / "original"
        vault.export(self.store, origin)
        original, = origin.rglob("*.md")
        for i, replacement in enumerate(('teresis_lesson: "{}"', "")):
            with self.subTest(replacement=replacement):
                folder = self.root / f"copied-{i}"
                folder.mkdir()
                note = folder / original.name
                note.write_bytes(original.read_bytes())
                restored = self.open(self.root / f"copied-{i}.db")
                self.assertTrue(vault.import_(restored, folder)["applied"])
                edited = "\n".join(replacement if line.startswith("teresis_lesson:") else line
                                   for line in note.read_text().splitlines()) + "\n"
                note.write_text(edited)
                report = vault.export(restored, folder)
                self.assertEqual(len(report["skipped"]), 1, report)
                self.assertEqual(note.read_text(), edited)
                self.assertEqual(len(vault.import_(restored, folder)["updates"]), 1)
                vault.export(restored, folder)
                self.assertEqual(list(folder.rglob("*.md")), [note])
                self.assertEqual(restored.recall("tachometer"), [])

    def test_export_keeps_pending_fields_if_database_summary_changed(self):
        for i, (clear, manifest) in enumerate(((True, True), (False, False), (True, False))):
            with self.subTest(clear=clear, manifest=manifest):
                store = self.open(self.root / f"pending-{i}.db")
                saved = store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
                folder = self.root / f"pending-{i}"
                vault.export(store, folder)
                note, = folder.rglob("*.md")
                if clear:
                    note.write_text("\n".join(line for line in note.read_text().splitlines()
                                              if not line.startswith("teresis_lesson:")) + "\n")
                    update, = vault.import_(store, folder)["updates"]
                    current = update["new_id"]
                    vault.export(store, folder)
                else:
                    current = saved.id
                if not manifest:
                    (folder / vault.MANIFEST).unlink()
                store.update(current, "Recover the standby pump")
                before_edit = note.read_text()
                edited = before_edit
                if clear:
                    fields = json.dumps(json.dumps({"steps": ["Open the return valve"]}))
                    edited = edited.replace('kind: "lesson"\n', f'kind: "lesson"\nteresis_lesson: {fields}\n')
                else:
                    edited = edited.replace("Close the bypass", "Open the return valve")
                note.write_text(edited)
                self.assertEqual(len(vault.import_(store, folder, dry_run=True)["conflicts"]), 1)
                report = vault.export(store, folder)
                self.assertEqual(len(report["skipped"]), 1, report)
                self.assertEqual(note.read_text(), edited)
                note.write_text(before_edit)
                self.assertEqual(len(vault.export(store, folder)["written"]), 1)
                self.assertEqual(vault.parse(note.read_text())[1].strip(), "Recover the standby pump")

    def test_cleared_lesson_can_be_restored_with_or_without_manifest(self):
        self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        folder = self.root / "vault"
        vault.export(self.store, folder)
        note, = folder.rglob("*.md")
        note.write_text("\n".join(line for line in note.read_text().splitlines()
                                  if not line.startswith("teresis_lesson:")) + "\n")
        self.assertEqual(len(vault.import_(self.store, folder)["updates"]), 1)
        vault.export(self.store, folder)
        for i, keep_manifest in enumerate((True, False)):
            with self.subTest(keep_manifest=keep_manifest):
                copy = self.root / f"restore-{i}"
                copy.mkdir()
                for source in (note, folder / vault.MANIFEST) if keep_manifest else (note,):
                    (copy / source.name).write_bytes(source.read_bytes())
                restored = self.open(self.root / f"restore-{i}.db")
                report = vault.import_(restored, copy)
                self.assertEqual(len(report["creates"]), 1, report)
                self.assertEqual(restored.recall("pump")[0].content, "Recover the pump")
                self.assertEqual(restored.recall("tachometer"), [])
                vault.export(restored, copy)
                self.assertEqual(list(copy.rglob("*.md")), [copy / note.name])

    def test_restored_keyed_note_follows_rename(self):
        self.store.remember("Recover the pump", scope="project/shop", key="pump.start", kind="lesson",
                            meta={"lesson": LESSON})
        folder = self.root / "vault"
        vault.export(self.store, folder)
        note, = folder.rglob("*.md")
        occupied = self.open(self.root / "occupied-key.db")
        occupant = occupied.remember("Preserve the existing entry", scope="project/shop", key="pump.start")
        conflict = vault.import_(occupied, folder)
        self.assertFalse(conflict["applied"])
        self.assertEqual(occupied.resolve_uri("memory://project/shop/pump.start").id, occupant.id)

        restored = self.open(self.root / "restored-key.db")
        self.assertEqual(len(vault.import_(restored, folder)["creates"]), 1)
        saved = restored.resolve_uri("memory://project/shop/pump.start")
        self.assertEqual(saved.key, "pump.start")
        renamed = note.with_name("renamed.md")
        note.rename(renamed)
        self.assertEqual(vault.import_(restored, folder)["unchanged"], 1)
        restored.update(saved.id, "Recover the standby pump")
        vault.export(restored, folder)
        self.assertEqual(list(folder.rglob("*.md")), [renamed])
        self.assertEqual(vault.parse(renamed.read_text())[0]["key"], "pump.start")
        self.assertEqual(vault.parse(renamed.read_text())[1].strip(), "Recover the standby pump")

    def test_large_lesson_is_identifiable_in_single_mcp_result(self):
        server = Server(self.store)
        _, saved = server._call_tool("memory_remember", {
            "content": "Valve notebook", "kind": "lesson", "lesson": {"checks": ["確" * 3600]},
        })
        for name, args in (("memory_recall", {"query": "Valve notebook", "k": 1}),
                           ("memory_get", {"ids": [saved["id"]]})):
            with self.subTest(name=name):
                _, result = server._call_tool(name, args)
                row, = result["memories"]
                self.assertEqual(row["id"], saved["id"])
                self.assertTrue(row["lesson_omitted"])
                self.assertLessEqual(len(json.dumps(result["memories"])), MAX_TOOL_OUTPUT_CHARS)

    def test_mcp_lesson_output_budget_and_scope(self):
        server = Server(self.store, default_scope="hermes/owner")
        for n in range(4):
            server._call_tool("memory_remember", {
                "content": f"Notebook {n}", "kind": "lesson", "lesson": {"checks": ["確" * 2400]},
            })
        sibling = self.store.remember("Notebook sibling", scope="hermes/sibling", kind="lesson",
                                      meta={"lesson": {"steps": ["Sibling reference"]}})
        with self.assertRaisesRegex(ValueError, "lesson fields exceed"):
            server._call_tool("memory_remember", {
                "content": "Notebook", "kind": "lesson", "lesson": {"why": "x" * MAX_MEMORY_CHARS},
            })
        text, result = server._call_tool("memory_recall", {"query": "Notebook"})
        self.assertIn("Notebook", text)
        self.assertNotIn(sibling.id, text)
        self.assertTrue(result["memories"])
        self.assertTrue(all(m["scope"] == "hermes/owner" for m in result["memories"]))
        self.assertLessEqual(len(json.dumps(result["memories"])), MAX_TOOL_OUTPUT_CHARS)
        text, result = server._call_tool("memory_recall", {"query": "Notebook", "budget_tokens": 30})
        self.assertEqual(result["memories"], [])

    def test_vault_scope_move_strips_private_conflict_and_source_file_for_scoped_reader(self):
        from teresis import clients

        private_other = self.store.remember("Internal pump calibration policy alpha", scope="project/internal")
        private_corr = self.store.remember("Internal pump correction gamma", scope="project/internal")
        moved = self.store.remember("Internal pump calibration policy beta", scope="project/internal",
                                    kind="lesson", meta={"lesson": {"steps": ["Check gauge"]},
                                                         "conflicts_with": [private_other.id],
                                                         "corrected_by": private_corr.id})
        folder = self.root / "move-vault"
        vault.export(self.store, folder)
        note = next(p for p in folder.rglob("*.md") if moved.id in p.read_text())
        note.write_text(note.read_text().replace('scope: "project/internal"', 'scope: "project/shop"'))
        res = vault.import_(self.store, folder)
        self.assertTrue(res["applied"])
        new_id = res["updates"][0]["new_id"]

        clients.grant(self.store, "shop-reader", "project/shop", write=False)
        server = Server(self.store, default_scope="project/shop", client="shop-reader")
        _, got = server._call_tool("memory_get", {"ids": [new_id]})
        row, = got["memories"]
        self.assertNotIn("conflicts_with", row)
        self.assertNotIn(private_other.id, json.dumps(got))
        self.assertNotIn(private_corr.id, json.dumps(got))
        self.assertNotIn("project/internal", json.dumps(got))

        import io
        from contextlib import redirect_stdout
        from teresis import cli
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["--db", str(self.db), "--client", "shop-reader", "get", new_id, "--json"])
        self.assertEqual(rc, 0)
        cli_text = out.getvalue()
        self.assertNotIn(private_other.id, cli_text)
        self.assertNotIn(private_corr.id, cli_text)
        self.assertNotIn("project/internal", cli_text)
        self.assertNotIn("vault_root", cli_text)
        self.assertNotIn("vault_path", cli_text)

    def test_mcp_conflicts_respects_output_cap_with_large_multibyte_lessons(self):
        server = Server(self.store, default_scope="project/shop")
        server._call_tool("memory_remember", {
            "content": "Always run valve pressure test before starting pump",
            "kind": "lesson", "lesson": {"checks": ["確" * 2000]},
        })
        server._call_tool("memory_remember", {
            "content": "Never run valve pressure test before starting pump",
            "kind": "lesson", "lesson": {"checks": ["認" * 2000]},
        })
        _, data = server._call_tool("memory_conflicts", {"scope": "project/shop"})
        self.assertTrue(data["conflicts"])
        self.assertLessEqual(len(json.dumps(data)), MAX_TOOL_OUTPUT_CHARS)
        self.assertTrue(any(side.get("lesson_omitted")
                            for pair in data["conflicts"] for side in (pair["newer"], pair["older"])))
