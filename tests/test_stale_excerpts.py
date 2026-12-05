"""Past conversation that states a value a keyed fact has since replaced (hermes-ga-plan 3.2, case 7)."""

import unittest

from teresis import evidence as E
from teresis import receipt as R
from teresis import stale as S
from teresis.hermes import TeresisMemoryProvider

SCOPE = "hermes/replay"
ASK = "Which port does the Kestrel worker use now?"
OLD_TURN = "User: The Kestrel worker listens on port 4400.\nAssistant: Noted."
T0 = 1_700_000_000.0


class StaleExcerptTests(unittest.TestCase):
    def setUp(self):
        self.p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "extra_scopes": "",
                                        "embed": "", "rerank": "", "capture_turns": True})
        self.addCleanup(self.p.shutdown)
        self.p.initialize("synthetic", platform="cli")
        self.store = self.p._store
        self.now = T0
        self.store.clock = lambda: self.now

    def remember(self, content, *, kind="fact", key=None, scope=SCOPE, source="hermes:memory-tool", at=None):
        self.now = at if at is not None else self.now + 60
        return self.store.remember(content, scope=scope, kind=kind, key=key, source=source).id

    def episode(self, content, **kw):
        return self.remember(content, kind="episode", source="hermes:cli", **kw)

    def packet(self, question=ASK):
        return self.p.build_packet(question, explain=True)

    # -- case 7: unkeyed old turn, then a keyed current fact --------------------------------
    def test_old_turn_is_left_out_and_explained(self):
        old = self.episode(OLD_TURN)
        cur = self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        pk = self.packet()
        self.assertEqual(pk.ids, [cur])
        self.assertNotIn("4400", pk.text)
        dropped = next(d for d in pk.dropped if d.id == old)
        self.assertEqual(dropped.reason, E.STALE)
        self.assertEqual(dropped.via, cur)
        self.assertIn("kestrel.port is 6600 since", dropped.detail)
        self.assertIn(S.RULE_KEYED, dropped.detail)
        explained = E.explain_text(pk)
        self.assertIn("stale", explained)
        self.assertIn("kestrel.port is 6600", explained)
        # Nothing is deleted or rewritten: the turn stays searchable.
        self.assertEqual(self.store.get(old).content, OLD_TURN)
        self.assertIn(old, [m.id for m in self.store.recall("Kestrel worker port 4400", scope=SCOPE, touch=False)])

    def test_why_explains_the_stale_excerpt(self):
        old = self.episode(OLD_TURN)
        cur = self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        text, data = R.explain(self.store, [old])
        rec = data["receipts"][0]
        self.assertTrue(rec["stale_whole"])
        self.assertEqual(rec["stale"][0]["superseded_by"], cur)
        self.assertEqual((rec["stale"][0]["old_value"], rec["stale"][0]["value"]), ("4400", "6600"))
        self.assertIn('- stale: "The Kestrel worker listens on port 4400."', text)
        self.assertIn("packets leave this excerpt out", text)

    def test_superseded_version_rule(self):
        """The current text names the slot differently; the old keyed version carries the match."""
        old = self.episode("User: The Kestrel worker listens on port 4400.\nAssistant: Noted.")
        self.remember("The Kestrel worker listens on port 4400.", key="kestrel.port")
        cur = self.remember("Kestrel moved to port 6600.", key="kestrel.port")
        pk = self.packet()
        dropped = next(d for d in pk.dropped if d.id == old)
        self.assertEqual((dropped.reason, dropped.via), (E.STALE, cur))
        self.assertIn(S.RULE_SUPERSEDED, dropped.detail)

    def test_mixed_excerpt_keeps_the_other_topic(self):
        old = self.episode("User: The Kestrel worker listens on port 4400. "
                           "The Kestrel dashboard needs a dark theme for the night shift.\nAssistant: Noted.")
        self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        pk = self.packet("Kestrel worker port and dashboard theme")
        item = next(it for it in pk.items if it.id == old)
        self.assertIn(S.OMITTED, item.text)
        self.assertIn("dark theme", item.text)
        self.assertNotIn("4400", pk.text)
        self.assertIn("kestrel.port is 6600", item.detail)
        self.assertIn("kestrel.port is 6600", E.injected_note(item))

    # -- the false-flag guard: anything doubtful stays -------------------------------------
    def assert_kept(self, turn, fact="The Kestrel worker now listens on port 6600.", key="kestrel.port",
                    question=ASK, fact_first=False):
        if fact_first:
            self.remember(fact, key=key)
        old = self.episode(turn)
        if not fact_first:
            self.remember(fact, key=key)
        pk = self.packet(question)
        self.assertIn(old, pk.ids, E.explain_text(pk))
        self.assertNotIn(S.OMITTED, pk.text)
        self.assertFalse(any(d.reason == E.STALE for d in pk.dropped))

    def test_other_subject_with_the_old_number_is_kept(self):
        self.assert_kept("User: Falcon listens on port 4400.\nAssistant: Noted.",
                         question="Which port does Falcon or the Kestrel worker use?")

    def test_near_miss_sibling_component_is_kept(self):
        """Shares two terms (kestrel, listen) and has another port, but names a different part."""
        self.assert_kept("User: The Kestrel API listens on port 4400.\nAssistant: Noted.")

    def test_unkeyed_fact_never_flags(self):
        self.assert_kept(OLD_TURN, key=None)

    def test_negated_question_and_past_tense_are_kept(self):
        for turn in ("User: The Kestrel worker does not listen on port 4400.",
                     "User: Does the Kestrel worker listen on port 4400?",
                     "User: The Kestrel worker used to listen on port 4400."):
            with self.subTest(turn=turn):
                self.setUp()
                self.assert_kept(turn)

    def test_excerpt_newer_than_the_fact_is_kept(self):
        self.assert_kept(OLD_TURN, fact_first=True)

    def test_excerpt_recorded_with_the_fact_is_kept(self):
        old = self.episode(OLD_TURN, at=T0 + 600)
        self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port", at=T0 + 600)
        self.assertIn(old, self.packet().ids)

    def test_excerpt_that_also_has_the_current_value_is_kept(self):
        self.assert_kept("User: The Kestrel worker listens on port 4400 or 6600.\nAssistant: Noted.")

    def test_untrusted_fact_does_not_hide_conversation(self):
        old = self.episode(OLD_TURN)
        self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port",
                      source="hermes:auto-extract")
        pk = self.packet()
        self.assertIn(old, pk.ids)

    def test_packet_building_writes_nothing(self):
        self.episode(OLD_TURN)
        self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        before = [(m["id"], m["updated_at"], m["meta"]) for m in self.store.export()]
        self.packet()
        self.assertEqual(before, [(m["id"], m["updated_at"], m["meta"]) for m in self.store.export()])


if __name__ == "__main__":
    unittest.main()
