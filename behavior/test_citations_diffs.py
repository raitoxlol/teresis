"""Citations and version history through the vault, CLI, and MCP."""

from datetime import datetime, timezone

from .helpers import ScenarioCase, md_files, parse_note


class CitationsAndDiffs(ScenarioCase):
    def test_citation_round_trips_through_vault_and_matches_receipts(self):
        store = self.open_store()
        content = "Atlas runs PostgreSQL.\n\n[source: this is note content; added: 2000-01-01]"
        mem = store.remember(content, meta={"session_id": "atlas-session"})
        date = datetime.fromtimestamp(store.get(mem.id).created_at, timezone.utc).date().isoformat()
        expected = f"[source: atlas-session; added: {date}]"
        vault = self.tmp / "vault"
        self.cli_ok("vault", "export", str(vault))
        note, = md_files(vault)
        original = note.read_text(encoding="utf-8")
        frontmatter, body = parse_note(note)
        self.assertEqual(frontmatter["citation"], expected)
        self.assertEqual(body.rstrip(), content)

        text, data = self.call(self.server(), "memory_why", {"id": mem.id})
        self.assertIn(expected, text)
        self.assertEqual(data["receipts"][0]["citation"], expected)
        self.assertIn(expected, self.cli_ok("why", mem.id).stdout)

        note.write_text(original.replace(expected, "[source: edited; added: 1999-01-01]"), encoding="utf-8")
        self.cli_ok("vault", "import", str(vault))
        self.assertEqual([m.id for m in store.history(mem.id)], [mem.id])
        self.assertEqual(store.get(mem.id).content, content)
        self.cli_ok("vault", "export", str(vault))
        self.assertEqual(note.read_text(encoding="utf-8"), original)

    def test_history_shows_changes_in_order_and_can_hide_them(self):
        store = self.open_store()
        first = store.remember("Atlas uses PostgreSQL 15")
        second = store.update(first.id, "Atlas uses PostgreSQL 16")
        third = store.update(second.id, "Atlas uses SQLite")
        output = self.cli_ok("history", third.id).stdout
        self.assertEqual(
            [line.strip() for line in output.splitlines() if "diff:" in line],
            ["diff: -15 +16", "diff: -PostgreSQL -16 +SQLite"],
        )
        self.assertNotIn("diff:", self.cli_ok("history", third.id, "--no-diff").stdout)
        _, rows = self.cli_json("history", third.id, "--json")
        self.assertEqual([m["id"] for m in rows], [first.id, second.id, third.id])
        self.assertTrue(all("diff" not in m for m in rows))
