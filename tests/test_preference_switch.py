"""Ordinary preference changes across Hermes turns, reconnects and MCP reads."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server


def line(n):
    return f"Remember that I prefer a line limit of {n} characters for all Atlas documents."


QUERY = "What is my preferred character line limit for Atlas documents?"
MILK = "Which milk should I put in my tea?"


class Preferences(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)

    def open(self, **opts):
        provider = TeresisMemoryProvider(dict(db_path=str(Path(self.home.name)/"memory.db"),
                                            scope="project/atlas", auto_extract=True, **opts))
        provider.initialize("demo", hermes_home=self.home.name, platform="cli")
        self.addCleanup(provider.shutdown)
        self.p = provider
        return provider

    def say(self, text, stamp, *, session="demo", uid=None, origin="human"):
        event = dict(role="user", content=text, message_uid=uid or f"msg-{stamp}", timestamp=1700000000+stamp)
        self.p.sync_turn(text, "", messages=[event], turn_origin=origin, session_id=session)

    def versions(self):
        return [dict(row) for row in self.p._store._conn.execute(
            "SELECT * FROM memories WHERE kind='preference' ORDER BY rowid")]

    def assertCurrent(self, value, stale, query=QUERY):
        texts = [self.p.prefetch(query), Server(self.p._store, self.p._user_scope).call_tool(
            "memory_context", {"query": query})[0]]
        for text in texts:
            self.assertIn(value, text)
            self.assertNotIn(stale, text)
        active = [r for r in self.versions() if not r["superseded_by"]]
        self.assertEqual(len(active), 1)
        self.assertIn(value, active[0]["content"])

    def test_replaying_a_superseded_turn_after_restart_cannot_undo_the_change(self):
        self.open(capture_turns=True)
        self.say(line(70), 1)
        self.say(line(80), 2)
        self.open(capture_turns=True)
        self.say(line(70), 1)
        self.assertCurrent("80 characters", "70 characters")
        old, new = self.versions()
        self.assertEqual(old["superseded_by"], new["id"])
        self.assertIn("70 characters", old["content"])

    def test_late_event_is_history_even_when_it_is_the_last_insert(self):
        self.open(capture_turns=True)
        self.say(line(80), 2)
        self.say(line(70), 1)
        self.assertCurrent("80 characters", "70 characters")
        self.assertEqual(len(self.versions()), 1)
        self.assertEqual(self.p._store._conn.execute("SELECT count(*) FROM memories WHERE kind='episode'").fetchone()[0], 2)

    def test_separate_agent_needs_a_user_grant_and_loses_it_on_revocation(self):
        p = self.open(capture_turns=True)
        clients.grant(p._store, "editor", "project/atlas")
        self.say(line(70), 1)
        with MemoryStore(p._store.path, embedder=None) as other:
            reader = Server(other, ["project/atlas", p._user_scope], client="editor")

            def context():
                return reader.call_tool("memory_context", {"query": QUERY})[0]

            self.assertNotIn("70 characters", context())
            clients.grant(p._store, "editor", p._user_scope)
            self.assertIn("70 characters", context())
            self.say(line(80), 2)
            self.say(line(70), 1)
            prompt = context()
            self.assertIn("80 characters", prompt)
            self.assertNotIn("70 characters", prompt)
            clients.revoke(p._store, "editor", p._user_scope)
            self.assertNotIn("80 characters", context())

    def test_independent_restatement_advances_time_without_a_duplicate(self):
        self.open(capture_turns=True)
        self.say(line(70), 1)
        self.say(line(70), 3)
        self.say(line(80), 2)
        self.assertCurrent("70 characters", "80 characters")
        self.assertEqual(len(self.versions()), 1)
        self.say(line(80), 4)
        self.say(line(70), 5)
        self.assertCurrent("70 characters", "80 characters")
        self.assertEqual(len(self.versions()), 3)

    def test_explicit_correction_without_transcripts_survives_a_switch(self):
        self.open(capture_turns=False)
        self.p.sync_turn("I prefer whole milk in my tea.", "", session_id="old")
        self.p.sync_turn("Actually, I prefer oat milk in my tea.", "", session_id="new")
        self.assertCurrent("oat milk", "whole milk", MILK)
        self.assertEqual(len(self.versions()), 2)

    def test_correction_omits_only_the_old_sentence(self):
        self.open(capture_turns=True)
        self.say("I prefer whole milk in my tea. The gingernut biscuit tin belongs to Arun.", 1)
        self.say("Actually, I prefer oat milk in my tea.", 2)
        self.assertCurrent("oat milk", "whole milk", MILK)
        extra = self.p.prefetch("Who owns the gingernut biscuit tin?")
        self.assertIn("Arun", extra)
        self.assertNotIn("whole milk", extra)

    def test_unrelated_shapes_and_nonhuman_messages_do_not_supersede(self):
        self.open(capture_turns=False)
        self.say("I prefer whole milk in my tea.", 1)
        self.say("Actually, I prefer oat milk in my coffee.", 2)
        self.say("Actually, I prefer green tea in my tea.", 3)
        self.say("Actually, I prefer oat milk in my tea.", 4, origin="system")
        self.say("I prefer soy milk in my tea.", 5)
        self.assertEqual(len(self.versions()), 4)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))
        self.say("Actually, I prefer rice milk in my tea.", 6)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))

    def test_a_curated_preference_is_never_silently_revised(self):
        self.open(capture_turns=False)
        saved = self.p._store.remember(line(70).removeprefix("Remember that "), scope=self.p._user_scope,
                                         kind="preference", pinned=True, source="owner", key="print.rule")
        self.say(line(80), 2)
        self.assertFalse(self.p._store.get(saved.id).retired)

    def test_correction_awaiting_review_is_visible_only_as_conversation(self):
        p = self.open(capture_turns=True)
        self.say("I prefer whole milk in my tea.", 1)
        self.say("I prefer soy milk in my tea.", 2)
        correction = "Actually, I prefer rice milk in my tea. The gingernut biscuit tin belongs to Arun."
        self.say(correction, 3)
        self.say(correction, 3)
        prompt = p.prefetch("Who owns the gingernut biscuit tin? And what milk in tea?")
        self.assertIn(correction, prompt)
        self.assertNotIn("rice milk", Server(p._store, p._user_scope).call_tool(
            "memory_context", {"query": MILK})[0])
        self.assertEqual(len(self.versions()), 2)
        self.assertEqual(p._store._conn.execute("SELECT count(*) FROM memories WHERE kind='candidate'").fetchone()[0], 1)

    def test_pending_change_to_a_pin_preserves_the_newer_user_quote(self):
        p = self.open(capture_turns=True)
        pin = p._store.remember(line(70).removeprefix("Remember that "), scope=p._user_scope,
                                kind="preference", pinned=True, source="owner", key="print.rule")
        self.say(line(80), 2)
        self.assertIn("80 characters", p.prefetch(QUERY))
        self.assertFalse(p._store.get(pin.id).retired)
        self.assertEqual(len(self.versions()), 1)

    def test_retry_after_capture_before_extraction_can_finish(self):
        self.open(capture_turns=True)
        with patch.object(self.p, "_store_explicit", side_effect=ValueError("interrupted")):
            self.say(line(70), 1)
        self.assertFalse(self.versions())
        self.say(line(70), 1)
        self.assertIn("70 characters", self.p.prefetch(QUERY))

    def test_different_people_with_same_display_name_cannot_revise_each_other(self):
        self.open(capture_turns=True)
        for i, value in enumerate((70, 80)):
            self.p.sync_turn(line(value), "", session_id=f"chat-{i}", turn_origin="human",
                             turn_author={"name": "Alex", "id": i+1})
        self.assertIn("70 characters", self.versions()[0]["content"])
        self.assertFalse(self.versions()[0]["superseded_by"])

    def test_known_author_mixed_turn_retains_independent_sentence(self):
        self.open(capture_turns=True)
        for i, msg in enumerate(("I prefer whole milk in my tea. The gingernut biscuit tin belongs to Arun.",
                                 "Actually, I prefer oat milk in my tea.")):
            self.p.sync_turn(msg, "", session_id=f"chat-{i}", turn_origin="human",
                             turn_author={"name": "Alex", "id": 1})
        self.assertCurrent("oat milk", "whole milk", MILK)
        extra = self.p.prefetch("Who owns the gingernut biscuit tin?")
        self.assertIn("Arun", extra)
        self.assertNotIn("whole milk", extra)

    def test_forgetting_then_replaying_does_not_restore_old_values(self):
        self.open(capture_turns=True)
        self.say(line(70), 1)
        self.say(line(80), 2)
        self.p._store.forget(self.versions()[-1]["id"], hard=True)
        self.say(line(70), 1)
        self.say(line(80), 2)
        text = self.p.prefetch(QUERY)
        self.assertNotIn("70 characters", text)
        self.assertNotIn("80 characters", text)
        self.assertFalse([r for r in self.versions() if not r["superseded_by"]])

    def test_an_unrelated_modifier_needs_a_correction_marker_even_on_late_arrival(self):
        self.open(capture_turns=True)
        self.say("I prefer warm milk in my tea.", 2)
        self.say("I prefer whole milk in my tea.", 1)
        self.assertEqual(len(self.versions()), 2)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))

    def test_two_numeric_units_or_distinct_qualifiers_are_independent(self):
        self.open(capture_turns=True)
        self.say("I prefer a limit of 50 words for the web guide.", 1)
        self.say("I prefer a limit of 80 characters for the web guide.", 2)
        self.say("I prefer a limit of 30 words for the print guide.", 3)
        self.assertEqual(len(self.versions()), 3)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))

    def test_two_compatible_preferences_from_one_message_survive_a_retry(self):
        self.open(capture_turns=True)
        for _ in range(2):
            self.say("I prefer warm milk in my tea. I prefer whole milk in my tea.", 1)
        self.assertEqual(len(self.versions()), 2)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))

    def test_conflicting_values_in_one_turn_do_not_choose_the_first(self):
        self.open(capture_turns=True)
        self.say(line(70), 1)
        self.say(f"{line(80)} {line(90)} I prefer whole milk in my tea.", 2)
        self.assertEqual(len(self.versions()), 2)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))
        pending = self.p._store._conn.execute("SELECT content FROM memories WHERE kind='candidate'").fetchall()
        self.assertEqual(len(pending), 2)
        prompt = self.p.prefetch(QUERY)
        self.assertIn("70 characters", prompt)
        self.assertNotIn("80 characters", prompt)
        self.assertNotIn("90 characters", prompt)

    def test_exact_match_behind_unrelated_preferences_uses_index(self):
        from teresis import hermes_preferences

        p = self.open(capture_turns=False)
        self.say(line(70).replace("Atlas", "ATLAS"), 1)
        p._store.import_({"id": f"note{i:012d}", "created_at": 1700000000+i, "kind": "preference", "scope": p._user_scope,
                          "content": f"I prefer a margin of 50 pixels for project code-{i}."}
                         for i in range(100))
        with patch.object(hermes_preferences, "_shape", wraps=hermes_preferences._shape) as shape:
            self.say(line(80), 2)
        self.assertLess(shape.call_count, 10)
        self.assertTrue(self.versions()[0]["superseded_by"])
        self.assertIn("80 characters", self.versions()[-1]["content"])

    def test_ambiguous_target_outside_first_page_blocks_the_edit(self):
        p = self.open(capture_turns=False)
        self.say(line(70), 1)
        p._store.import_({"id": f"note{i:012d}", "created_at": 1700000000+i, "kind": "preference", "scope": p._user_scope,
                          "content": line(60+i).removeprefix("Remember that ").replace("Atlas", "ATLAS")}
                         for i in range(20))
        self.say(line(95), 3)
        self.assertEqual(len(self.versions()), 21)
        self.assertTrue(all(not r["superseded_by"] for r in self.versions()))
