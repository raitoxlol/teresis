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
        # Match the port as a word. A generated citation ID can contain the same digits.
        self.assertNotRegex(pk.text, r"\b4400\b")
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
        self.assertNotRegex(pk.text, r"\b4400\b")
        self.assertIn("kestrel.port is 6600", item.detail)
        self.assertIn("kestrel.port is 6600", E.injected_note(item))

    # -- echoes and non-numeric swaps (integrity check 8) -----------------------------------
    def verdict(self, turn, fact, key):
        old = self.episode(turn)
        self.remember(fact, key=key)
        return S.check(self.store, self.store.get(old), [SCOPE])

    def test_assistant_echo_of_the_old_value_is_flagged_too(self):
        old = self.episode("User: The Kestrel worker listens on port 4400.\nAssistant: Noted, port 4400.")
        cur = self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        pk = self.packet()
        self.assertNotRegex(pk.text, r"\b4400\b")
        dropped = next(d for d in pk.dropped if d.id == old)
        self.assertEqual((dropped.reason, dropped.via), (E.STALE, cur))
        v = S.check(self.store, self.store.get(old), [SCOPE])
        self.assertTrue(v.whole)
        self.assertEqual([s.rule for s in v.spans], [S.RULE_KEYED, S.RULE_ECHO])

    def test_non_numeric_value_swap_is_flagged(self):
        old = self.episode("User: Our primary cloud region is us-east-1.\nAssistant: Okay, us-east-1.")
        cur = self.remember("Our primary cloud region is eu-west-1 now.", key="infra.region")
        pk = self.packet("What is our primary cloud region?")
        self.assertNotIn("us-east-1", pk.text)
        self.assertIn("eu-west-1", pk.text)
        v = S.check(self.store, self.store.get(old), [SCOPE])
        self.assertTrue(v.whole)
        self.assertEqual([s.rule for s in v.spans], [S.RULE_SWAP, S.RULE_ECHO])
        self.assertEqual((v.spans[0].old_value, v.spans[0].value, v.spans[0].fact_id), ("us-east-1", "eu-west-1", cur))

    def test_swap_redacts_only_the_matching_frame_after_normalization(self):
        keep = "Our backup host is api-v0. Our primary host is api-v1 for testing."
        old = self.episode("User: Our primary host is API-v1! " + keep)
        cur = self.remember("Assistant: Our primary host is api-v2 now.", key="host")
        v = S.check(self.store, self.store.get(old), [SCOPE])
        self.assertEqual(v.redacted, f"User: {S.OMITTED} {keep}")
        self.assertFalse(v.whole)
        self.assertEqual([(s.rule, s.fact_id, s.old_value, s.value) for s in v.spans],
                         [(S.RULE_SWAP, cur, "api-v1", "api-v2")])

    def test_swap_checks_time_for_each_episode_in_any_order(self):
        turn = "Our staging host is test-1."
        early = self.episode(turn)
        cur = self.remember("Our staging host is test-2.", key="staging")
        tied = self.episode("User: " + turn, at=self.now)
        self.remember("Our backup host is test-3.", key="backup")
        check = S.Checker(self.store, [SCOPE])
        self.assertIsNone(check(self.store.get(tied)))
        self.assertEqual(check(self.store.get(early)).spans[0].fact_id, cur)
        self.assertIsNone(check(self.store.get(tied)))

    def test_swap_uses_newest_match_in_checker_snapshot(self):
        old = self.store.get(self.episode("Our staging host is test-1."))
        self.remember("Our staging host is test-2.", key="first")
        cur = self.remember("Our staging host is test-3.", key="second")
        check = S.Checker(self.store, [SCOPE])
        self.assertEqual(check(old).spans[0].fact_id, cur)
        latest = self.remember("Our staging host is test-4.", key="second")
        self.assertEqual(check(old).spans[0].fact_id, cur)
        self.assertEqual(S.check(self.store, old, [SCOPE]).spans[0].fact_id, latest)

    def test_swap_rejects_a_value_already_in_the_frame(self):
        self.assertIsNone(S._swap("Mirror api-v1 sends to api-v2.", "Mirror api-v2 sends to api-v2."))
        self.assertEqual(S._swap("V2.3 powers our build!", "v2.4 powers our build now."), ("v2.3", "v2.4"))

    def test_echo_in_a_different_turn_is_kept(self):
        self.episode(OLD_TURN)
        echo = self.episode("Assistant: Noted, port 4400.")
        self.remember("The Kestrel worker now listens on port 6600.", key="kestrel.port")
        self.assertIsNone(S.check(self.store, self.store.get(echo), [SCOPE]))

    def test_echo_with_another_value_is_kept(self):
        v = self.verdict("User: Our primary cloud region is us-east-1.\nAssistant: Okay, us-east-1 and eu-west-2.",
                         "Our primary cloud region is eu-west-1 now.", "infra.region")
        self.assertEqual([s.rule for s in v.spans], [S.RULE_SWAP])
        self.assertFalse(v.whole)
        self.assertIn("eu-west-2", v.redacted)

    def test_long_sentence_or_question_repeating_the_value_is_kept(self):
        v = self.verdict("User: The Kestrel worker listens on port 4400.\n"
                         "Assistant: I will also point the Falcon proxy at port 4400 tonight. Port 4400?",
                         "The Kestrel worker now listens on port 6600.", "kestrel.port")
        self.assertEqual([s.rule for s in v.spans], [S.RULE_KEYED])
        self.assertIn("Falcon proxy at port 4400", v.redacted)
        self.assertIn("Port 4400?", v.redacted)

    def test_plain_word_swap_is_not_a_value_change(self):
        self.assertIsNone(self.verdict("User: I like tea with breakfast.\nAssistant: Okay, tea.",
                                       "I like coffee with breakfast now.", "user.drink"))

    def test_swap_needs_every_other_word_to_match(self):
        self.assertIsNone(self.verdict("User: Our backup cloud region is us-east-1.",
                                       "Our primary cloud region is eu-west-1 now.", "infra.region"))
        self.setUp()
        self.assertIsNone(self.verdict("User: Region is us-east-1.", "Region is eu-west-1 now.", "infra.region"))

    def test_swap_needs_a_keyed_later_fact(self):
        turn = "User: Our primary cloud region is us-east-1."
        self.assertIsNone(self.verdict(turn, "Our primary cloud region is eu-west-1 now.", None))
        self.setUp()
        self.remember("Our primary cloud region is eu-west-1 now.", key="infra.region")
        old = self.episode(turn)
        self.assertIsNone(S.check(self.store, self.store.get(old), [SCOPE]))

    def test_negated_or_past_swap_is_kept(self):
        for turn in ("User: Our primary cloud region is not us-east-1.",
                     "User: Our primary cloud region was us-east-1."):
            with self.subTest(turn=turn):
                self.setUp()
                self.assertIsNone(self.verdict(turn, "Our primary cloud region is eu-west-1 now.", "infra.region"))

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
