"""A rule and its exception travel together on ordinary Hermes and MCP turns."""

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from teresis import evidence
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from teresis.text import estimate_tokens


SCOPE = "project/atlas"
QUERY = "How should I lay out the print guide?"
FACT = "For the print guide use two columns."


class CompleteContextTests(unittest.TestCase):
    def provider(self, **settings):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        p = TeresisMemoryProvider(dict(db_path=":memory:", scope=SCOPE, embed="", rerank="", **settings))
        p.initialize("test", hermes_home=root.name)
        self.addCleanup(p.shutdown)
        return p

    def check_packet(self, p):
        packet = p.build_packet(QUERY, explain=True)
        self.assertEqual(p.prefetch(QUERY), packet.text)
        self.assertEqual(packet.render(), packet.text)
        self.assertLessEqual(packet.tokens, packet.budget)
        self.assertEqual(sum(item.tokens for item in packet.items), packet.tokens)
        self.assertEqual(len(set(packet.ids)), len(packet.items))
        self.assertLessEqual(len(packet.items), packet.limit)
        return packet

    def context(self, p, **options):
        args = dict(query=QUERY, include_references=True, **options)
        _, data = Server(p._store, SCOPE).call_tool("memory_context", args)
        text = data["context"]
        self.assertEqual(data["tokens"], estimate_tokens(text) if text else 0)
        self.assertLessEqual(data["tokens"], data["budget_tokens"])
        positions = [text.index(ref["id"]) for ref in data["references"]]
        self.assertEqual(positions, sorted(set(positions)))
        return data

    def check_atomic(self, p, mid, exception):
        packet = self.check_packet(p)
        self.assertEqual(packet.ids, [mid])
        # A shorter heading can allow a second admission. Step below the exact cost of
        # each delivered section until no section fits.
        while packet.text:
            self.assertIn(exception, packet.text)
            self.assertNotIn("hidden procedure", packet.text)
            p._config["prefetch_budget_tokens"] = packet.tokens - 1
            packet = self.check_packet(p)
            self.assertEqual(packet.budget, p._config["prefetch_budget_tokens"])
        self.assertIn((mid, evidence.OVER_BUDGET), [(d.id, d.reason) for d in packet.dropped])
        self.assertEqual(p._store.get(mid).access_count, 0)

        delivered = 0
        data = self.context(p)
        while data["context"]:
            delivered += 1
            self.assertIn(exception, data["context"])
            self.assertNotIn("hidden procedure", data["context"])
            self.assertEqual([r["id"] for r in data["references"]], [mid])
            budget = data["tokens"] - 1
            data = self.context(p, budget_tokens=budget)
            self.assertEqual(data["budget_tokens"], budget)
        self.assertGreater(delivered, 0)
        self.assertEqual(data["references"], [])
        self.assertEqual(p._store.get(mid).access_count, delivered)

    def test_long_block_includes_trailing_exception_or_is_omitted(self):
        p = self.provider()
        rule = "Use one column for all guides." + " Archive notes." * 80 + " " + FACT
        block = p._store.set_block("layout", rule, scope=SCOPE, max_chars=1800)
        self.check_atomic(p, block["id"], rule)

    def test_lesson_includes_exception_without_revealing_conditional_steps(self):
        p = self.provider()
        lesson = {"when": "Print guide layout", "how": ["hidden procedure"],
                  "check": ["Review" + " template." * 125], "source": "Style manual", "exception": FACT}
        row = p._store.remember("Print guide layout", kind="lesson", scope=SCOPE, meta={"lesson": lesson})
        self.check_atomic(p, row.id, f"Exception: {FACT}")

    def test_direct_fact_survives_one_phrase_difference_in_standing_notes(self):
        for repeats in (71, 72, 73):
            with self.subTest(repeats=repeats):
                p = self.provider()
                s = p._store
                blocks = [s.set_block(f"other-{i}", f"Editorial {i}." + " Archive notes." * repeats,
                                      scope=SCOPE)["id"] for i in range(5)]
                hit = s.remember(FACT, key="print-columns", scope=SCOPE)
                packet = self.check_packet(p)
                self.assertIn(FACT, packet.text)
                self.assertEqual(packet.ids, blocks[:len(packet.ids) - 1] + [hit.id])
                self.assertEqual(packet.items[-1].role, evidence.ROLE_DIRECT)
                self.assertEqual(len(packet.ids), 6 if repeats == 71 else 5)
                self.assertTrue(all(s.get(mid).access_count == 0 for mid in blocks + [hit.id]))

                data = self.context(p)
                self.assertIn(FACT, data["context"])
                refs = data["references"]
                self.assertEqual([r["id"] for r in refs], blocks[4:1:-1] + [hit.id])
                self.assertEqual([r["section"] for r in refs], ["standing"] * 3 + ["relevant"])
                for mid in blocks + [hit.id]:
                    self.assertEqual(s.get(mid).access_count, int(mid in data["context"]))

    def test_item_limit_protects_first_block_and_keeps_drop_receipt(self):
        p = self.provider(prefetch_k=2)
        s = p._store
        first = s.set_block("style", "Write in English.", scope=SCOPE)["id"]
        second = s.set_block("general", "Keep notes short.", scope=SCOPE)["id"]
        hit = s.remember(FACT, scope=SCOPE)
        packet = self.check_packet(p)
        self.assertEqual(packet.ids, [first, hit.id])
        self.assertIn((second, evidence.ROLE_CORE, evidence.PACKET_FULL),
                      [(d.id, d.stage, d.reason) for d in packet.dropped])
        p._config["prefetch_k"] = 1
        self.assertEqual(self.check_packet(p).ids, [first])

    def test_release_only_enough_small_blocks_and_only_if_the_fact_will_fit(self):
        p = self.provider(prefetch_budget_tokens=140)
        s = p._store
        pins = [s.set_block(f"other-{i}", f"Editorial {i}.", scope=SCOPE)["id"] for i in range(5)]
        hit = s.remember(FACT + " Sample." * 9, scope=SCOPE)
        packet = self.check_packet(p)
        self.assertEqual(packet.ids, pins[:3] + [hit.id])
        self.assertEqual([d.id for d in packet.dropped if d.reason == evidence.OVER_BUDGET], pins[3:])
        refs = self.context(p, budget_tokens=140)["references"]
        self.assertEqual([r["id"] for r in refs], pins[4:1:-1] + [hit.id])
        self.assertEqual([s.get(mid).access_count for mid in pins], [0, 0, 1, 1, 1])

        p._config["prefetch_budget_tokens"] = 70
        self.assertEqual(self.check_packet(p).ids, pins[:2])
        refs = self.context(p, budget_tokens=74)["references"]
        self.assertEqual([r["id"] for r in refs], pins[4:2:-1])

    def test_keep_pins_for_unreviewed_weak_or_oversized_matches(self):
        for body, source in ((FACT, "hermes:auto-extract"), ("A guide to gardening.", "user"),
                             (FACT + " Appendix." * 120, "user")):
            with self.subTest(source=source, size=len(body)):
                p = self.provider(prefetch_k=2)
                s = p._store
                pins = [s.set_block(f"other-{i}", f"Editorial {i}.", scope=SCOPE)["id"] for i in range(2)]
                s.remember(body, source=source, scope=SCOPE)
                self.assertEqual(self.check_packet(p).ids, pins)
                self.assertEqual([r["id"] for r in self.context(p, budget_tokens=92)["references"]], pins[::-1])

    def test_candidate_episode_and_low_score_do_not_take_a_slot(self):
        p = self.provider(prefetch_k=2, prefetch_min_score=1000.0)
        s = p._store
        pins = [s.set_block(f"other-{i}", f"Editorial {i}.", scope=SCOPE)["id"] for i in range(2)]
        candidate = s.remember(FACT, scope=SCOPE, kind="candidate")
        episode = s.remember("Print guide uses two columns.", scope=SCOPE, kind="episode")
        self.assertEqual(self.check_packet(p).ids, pins)
        self.assertEqual([r["id"] for r in self.context(p, budget_tokens=92)["references"]], pins[::-1])
        hit = s.remember("Print guide layout uses two columns.", scope=SCOPE)
        packet = self.check_packet(p)
        self.assertEqual(packet.ids, pins)
        self.assertIn((hit.id, evidence.BELOW_FLOOR), [(d.id, d.reason) for d in packet.dropped])
        for row in (candidate, episode, hit):
            self.assertEqual(s.get(row.id).access_count, 0)

    def test_secondary_context_cannot_displace_its_parent(self):
        p = self.provider(prefetch_k=2, capture_turns=False)
        s = p._store
        pins = [s.set_block(f"other-{i}", f"Editorial {i}.", scope=SCOPE)["id"] for i in range(2)]
        row = s.get(s.remember(FACT, scope=SCOPE).id)
        row.score = 1.0
        row._context_of = pins[0]
        with patch.object(s, "recall", return_value=[row]):
            self.assertEqual(self.check_packet(p).ids, pins)
            self.assertEqual([r["id"] for r in self.context(p, budget_tokens=92)["references"]], pins[::-1])
        self.assertEqual(s.get(row.id).access_count, 0)

    def test_no_eviction_of_explicit_pin_or_matching_block(self):
        for name in ("style", "print-guide", ""):
            with self.subTest(name=name):
                p = self.provider(prefetch_k=2)
                s = p._store
                first = s.set_block("general", "Keep guide notes short.", scope=SCOPE)["id"]
                if name:
                    body = "Print guide style." if name == "style" else "Use short titles."
                    second = s.set_block(name, body, scope=SCOPE)["id"]
                else:
                    second = s.remember("Write in English.", pinned=True, scope=SCOPE).id
                s.remember(FACT, scope=SCOPE)
                self.assertEqual(self.check_packet(p).ids, [first, second])
                refs = self.context(p, budget_tokens=90)["references"]
                self.assertEqual([r["id"] for r in refs], [second, first] if name else [first, second])

    def test_ordinary_long_rows_still_have_a_per_item_limit(self):
        p = self.provider()
        p._store.remember(FACT + " Appendix." * 130 + " Long tail.", scope=SCOPE)
        for text in (self.check_packet(p).text, self.context(p)["context"]):
            self.assertIn(FACT, text)
            self.assertIn("…", text)
            self.assertNotIn("Long tail.", text)
