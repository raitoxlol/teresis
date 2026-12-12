"""Index-first recall: memory_recall detail='index', memory_get, and exact token cost."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore
from teresis import cli
from teresis.mcp import MAX_MEMORY_CHARS, MAX_TOOL_OUTPUT_CHARS, Server, _fmt, cost_footer, full_tokens
from teresis.text import estimate_tokens


class IndexRecallTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.db = Path(self.d.name) / "s.db"
        self.store = MemoryStore(self.db, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.server = Server(self.store, default_scope="project/x")
        hosts = ["alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo", "hazel", "ironwood", "juniper"]
        notes = ["nginx fronts it", "backups run nightly", "owned by the data team", "uses ipv6 only",
                 "behind the vpn", "restarts on sunday", "logs ship to loki", "tls via certbot",
                 "pinned to python 3.12", "metrics on grafana"]
        self.ids = [self.store.remember(f"walrus deploy host {h} listens on port {7000 + i}; {n}. "
                                        + " ".join(f"{h}{j}" for j in range(i * 3)), scope="project/x").id
                    for i, (h, n) in enumerate(zip(hosts, notes))]
        assert len(set(self.ids)) == 10

    def recall(self, **a):
        return self.server.call_tool("memory_recall", {"query": "walrus deploy port", **a})

    def test_default_output_unchanged_and_cost_is_a_field(self):
        text, data = self.recall(k=3)
        mems = self.store.recall("walrus deploy port", scope=["project/x", "project", "global"],
                                 inherit=False, k=3, touch=False)
        self.assertEqual(text, _fmt(mems))           # no footer appended to the default text
        self.assertEqual(len(data["memories"]), 3)
        cost = data["cost"]
        self.assertEqual(cost["shown_tokens"], estimate_tokens(text))
        self.assertEqual(cost["shown"], 3)
        self.assertEqual(cost["more"], 7)

    def test_index_mode_lines_and_footer_match_returned_text(self):
        text, data = self.recall(k=3, detail="index")
        body, footer = text.rsplit("\n", 1)
        lines = body.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(len(data["index"]), 3)
        cost = data["cost"]
        self.assertEqual(cost["shown_tokens"], estimate_tokens(body))
        self.assertEqual(footer, cost_footer(cost))
        self.assertRegex(footer, r"^~\d+ tokens shown; 7 more matches \(~[\d,]+ tokens\)$")
        for line, item in zip(lines, data["index"]):
            self.assertTrue(line.startswith(f"[{item['id']}] "))
            self.assertTrue(line.endswith(f" · {item['tokens']} tokens"))
            self.assertLessEqual(len(item["summary"]), 80)
            self.assertNotIn("content", item)
        # the advertised per-hit cost is the exact cost memory_get then charges
        first = data["index"][0]
        got, gdata = self.server.call_tool("memory_get", {"ids": [first["id"]]})
        self.assertEqual(estimate_tokens(got.rsplit("\n", 1)[0]), first["tokens"])
        self.assertEqual(gdata["cost"]["shown_tokens"], first["tokens"])
        # unshown matches are priced in full
        shown = {i["id"] for i in data["index"]}
        rest = [self.store.get(i) for i in self.ids if i not in shown]
        self.assertEqual(cost["more_tokens"], sum(full_tokens(m) for m in rest))

    def test_index_is_cheaper_than_full(self):
        _, full = self.recall(k=10)
        _, idx = self.recall(k=10, detail="index")
        self.assertLess(idx["cost"]["shown_tokens"], full["cost"]["shown_tokens"])
        self.assertEqual(idx["cost"]["more"], 0)

    def test_bad_detail_is_an_error(self):
        with self.assertRaises(ValueError):
            self.recall(detail="summary")

    def test_memory_get_returns_full_text_and_reports_missing(self):
        text, data = self.server.call_tool("memory_get", {"ids": [self.ids[2], "nope", self.ids[2]]})
        self.assertEqual([m["id"] for m in data["memories"]], [self.ids[2]])
        self.assertEqual(data["missing"], ["nope"])
        self.assertIn(self.store.get(self.ids[2]).content, text)
        self.assertIn("not found: nope", text)
        with self.assertRaises(ValueError):
            self.server.call_tool("memory_get", {"ids": []})

    def test_memory_get_hides_other_profiles_and_deleted(self):
        private = self.store.remember("walrus secret of another profile", scope="hermes/other").id
        gone = self.store.remember("walrus soft deleted", scope="project/x").id
        self.store.forget(gone, hard=False)
        _, data = self.server.call_tool("memory_get", {"ids": [private, gone]})
        self.assertEqual(data["memories"], [])
        self.assertEqual(data["missing"], [private, gone])

    def test_cli_index_and_get(self):
        self.store.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--db", str(self.db), "recall", "walrus deploy port", "-n", "2", "--index"])
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[-1], r"^~\d+ tokens shown; 8 more matches")
        mid = lines[0][1:lines[0].index("]")]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--db", str(self.db), "get", mid, "--json"])
        self.assertEqual(json.loads(out.getvalue())[0]["id"], mid)


class BoundedRecallTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.server = Server(self.store, default_scope="project/atlas")

    def save(self, text, key):
        return self.server.call_tool("memory_remember", {"content": text, "key": key})[1]["id"]

    def test_index_budgets_the_preview_and_get_reads_the_whole_statement(self):
        content = "Atlas deploy steps. ".ljust(MAX_MEMORY_CHARS - 15, "x") + " Restart Orion."
        mid = self.save(content, "deploy")
        text, data = self.server.call_tool("memory_recall", {
            "query": "Atlas", "detail": "index", "budget_tokens": 40,
        })
        self.assertEqual([row["id"] for row in data["index"]], [mid])
        self.assertLessEqual(estimate_tokens(text.rsplit("\n", 1)[0]), 40)
        self.assertNotIn("Restart Orion", text)
        full, got = self.server.call_tool("memory_get", {"ids": ["memory://project/atlas/deploy"]})
        self.assertEqual(got["memories"][0]["content"], content)
        self.assertIn(content, full)
        self.assertEqual(data["index"][0]["tokens"], estimate_tokens(full.rsplit("\n", 1)[0]))

    def test_bulk_get_reports_the_remainder_and_only_counts_delivered_rows(self):
        ids = [self.save(f"Atlas rule {i} " + "x" * 3200 + f" last step {i}", f"rule.{i}") for i in range(8)]
        private = self.store.remember("Other profile's deployment rule", scope="hermes/other").id
        text, data = self.server.call_tool("memory_get", {"ids": ids + [private, "absent"]})
        shown = [row["id"] for row in data["memories"]]
        self.assertEqual(data["missing"], [private, "absent"])
        self.assertNotIn("Other profile", text)
        self.assertEqual(data["cost"]["shown"], len(shown))
        self.assertGreater(data["cost"]["more"], 0)
        self.assertEqual(data["cost"]["more"], len(data["remaining_ids"]))
        self.assertEqual(shown + data["remaining_ids"], ids)
        self.assertIn("remaining_ids", text)
        self.assertLessEqual(len(text), MAX_TOOL_OUTPUT_CHARS + 150)
        for i, mid in enumerate(ids):
            self.assertEqual(f"last step {i}" in text, mid in shown)
            self.assertEqual(self.store.get(mid).access_count, int(mid in shown))
        _, tail = self.server.call_tool("memory_get", {"ids": data["remaining_ids"]})
        self.assertEqual([row["id"] for row in tail["memories"]], ids[len(shown):])
        self.assertEqual(tail["cost"]["more"], 0)
        self.assertEqual(self.store.get(private).access_count, 0)

    def test_rendered_budget_includes_labels_and_separators(self):
        ids = [self.save(f"Atlas host {i} runs nightly", f"nightly.deploy.region.{i}") for i in range(8)]
        for detail, field in (("full", "memories"), ("index", "index")):
            before = {mid: self.store.get(mid).access_count for mid in ids}
            text, data = self.server.call_tool("memory_recall", {
                "query": "Atlas", "detail": detail, "budget_tokens": 39,
            })
            body = text.rsplit("\n", 1)[0] if detail == "index" else text
            shown = [row["id"] for row in data[field]]
            self.assertEqual([mid for mid in ids if mid in body], shown)
            self.assertEqual(len(shown), 1)
            self.assertLessEqual(estimate_tokens(body), 39)
            self.assertEqual(data["cost"]["shown_tokens"], estimate_tokens(body))
            self.assertEqual(data["cost"]["more"], 7)
            for mid in ids:
                self.assertEqual(self.store.get(mid).access_count - before[mid], int(mid in shown))

    def test_history_browse_and_read_only_replies_do_not_touch(self):
        mid = self.save("Atlas uses Postgres", "db")
        for detail in ("index", "full"):
            _, data = self.server.call_tool("memory_recall", {
                "query": "", "detail": detail, "as_of": self.store.clock(),
            })
            self.assertEqual(data["cost"]["shown"], 1)
        self.server.touch = False
        self.server.call_tool("memory_get", {"ids": [mid]})
        self.server.call_tool("memory_recall", {"query": "Atlas", "detail": "index"})
        self.assertEqual(self.store.get(mid).access_count, 0)

    def test_historical_recall_omits_an_unreadable_successor(self):
        private = self.store.remember("Other profile's replacement", scope="hermes/other").id
        self.store.import_([{"id": "original", "scope": "project/atlas", "content": "Original schedule",
                             "created_at": 100, "updated_at": 100,
                             "superseded_by": private, "superseded_at": 120}])
        text, data = self.server.call_tool("memory_recall", {"query": "schedule", "as_of": 110})
        self.assertIn("Original schedule", text)
        self.assertNotIn(private, text)
        self.assertNotIn("superseded_by", data["memories"][0])
        revision = self.store.get("original").revision
        self.assertEqual(data["memories"][0]["revision"], revision)
        for name, args, key in (
            ("memory_recall", {"query": "schedule", "detail": "index", "as_of": 110}, "index"),
            ("memory_get", {"ids": ["original"]}, "memories"),
            ("memory_history", {"id": "original"}, "versions"),
        ):
            with self.subTest(name=name):
                text, data = self.server.call_tool(name, args)
                self.assertNotIn(private, text + json.dumps(data))
                self.assertEqual(data[key][0]["revision"], revision)

    def test_large_metadata_does_not_stall_explicit_fetch(self):
        mid = self.store.remember("Atlas runs on Tuesday", scope="project/atlas",
                                  meta={"notes": "A" * (MAX_TOOL_OUTPUT_CHARS + 1)}).id
        other = self.save("Atlas is backed up daily", "backup")
        text, data = self.server.call_tool("memory_get", {"ids": [mid, other]})
        self.assertIn("Atlas runs on Tuesday", text)
        self.assertEqual([r["id"] for r in data["memories"]], [mid, other])
        self.assertTrue(data["memories"][0]["metadata_omitted"])
        self.assertEqual(data["memories"][0]["revision"], self.store.get(mid).revision)
        self.assertNotIn("remaining_ids", data)
        self.assertLess(len(json.dumps(data)), MAX_TOOL_OUTPUT_CHARS)

    def test_full_recall_can_refill_when_the_first_result_has_a_long_label(self):
        self.store.remember("Atlas first", scope="project/atlas", key="region." + "x" * 200, pinned=True)
        second = self.save("Atlas second", "region")
        text, data = self.server.call_tool("memory_recall", {"query": "", "budget_tokens": 21})
        self.assertEqual([r["id"] for r in data["memories"]], [second])
        self.assertLessEqual(estimate_tokens(text), 21)
        self.assertEqual(data["cost"]["more"], 1)

    def test_get_counts_unresolved_references_and_remaining_ids_in_the_page(self):
        ids = [self.save(f"Rule {i} " + "a" * 2800, f"rule.{i}") for i in range(5)]
        unknown = "memory://project/atlas/" + "x" * 10000
        _, data = self.server.call_tool("memory_get", {"ids": [unknown, *ids]})
        self.assertEqual(data["missing"], [unknown])
        self.assertLessEqual(len(json.dumps(data)), MAX_TOOL_OUTPUT_CHARS + 300)
        shown = [m["id"] for m in data["memories"]]
        self.assertEqual(shown + data["remaining_ids"], ids)
        with self.assertRaisesRegex(ValueError, "Split"):
            self.server.call_tool("memory_get", {"ids": [unknown, unknown + "b"]})

    def test_full_recall_packs_in_rank_order_even_when_the_original_text_is_longer(self):
        self.store.import_([
            {"scope": "project/atlas", "id": "old", "content": "Earlier plan", "created_at": 1},
            {"scope": "project/atlas", "id": "new", "content": "Final plan " + "x" * 2000, "created_at": 2},
        ])
        full, _ = self.server.call_tool("memory_recall", {"query": "", "since": 0, "k": 1, "as_of": 3})
        for cap, expected in ((estimate_tokens(full), ["new"]), (400, ["new", "old"])):
            text, data = self.server.call_tool("memory_recall", {"query": "", "since": 0, "budget_tokens": cap})
            self.assertEqual([m["id"] for m in data["memories"]], expected)
            self.assertLessEqual(estimate_tokens(text), cap)

    def test_fetch_does_not_silently_discard_ids_past_the_tool_limit(self):
        from teresis.mcp import MAX_K

        self.store.import_({"id": f"r{i}", "scope": "project/atlas", "content": f"Entry {i}", "created_at": i}
                           for i in range(MAX_K + 10))
        _, data = self.server.call_tool("memory_recall", {"query": "", "detail": "index",
                                                             "k": MAX_K, "budget_tokens": 4000})
        self.assertEqual(len(data["index"]), MAX_K)
        self.assertEqual(data["cost"]["more"], 10)
        with self.assertRaisesRegex(ValueError, str(MAX_K)):
            self.server.call_tool("memory_get", {"ids": [str(i) for i in range(MAX_K + 1)]})

    def test_cli_budget_includes_the_whole_record_and_explanation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "memories.db"
            with MemoryStore(db, embedder=None, reranker=None) as store:
                mid = store.remember("Atlas backup runs on Tuesday", key="backup").id
                for options in ([], ["Atlas", "--explain"]):
                    with contextlib.redirect_stdout(io.StringIO()) as full:
                        self.assertEqual(cli.main(["--db", str(db), "recall", *options]), 0)
                    before = store.get(mid).access_count
                    budget = estimate_tokens(full.getvalue()) - 1
                    with contextlib.redirect_stdout(io.StringIO()) as short:
                        code = cli.main(["--db", str(db), "recall", *options, "--budget", str(budget)])
                    self.assertEqual(code, 0)
                    self.assertLessEqual(estimate_tokens(short.getvalue()), budget)
                    self.assertNotIn(mid, short.getvalue())
                    self.assertEqual(store.get(mid).access_count, before)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    code = cli.main(["--db", str(db), "recall", "--json", "--budget", "12"])
                self.assertEqual((code, json.loads(output.getvalue())), (0, []))
                self.assertLessEqual(estimate_tokens(output.getvalue()), 12)

    def test_cli_index_json_budgets_the_serialized_array(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "memories.db"
            with MemoryStore(db, embedder=None, reranker=None) as store:
                mid = store.remember("Atlas third").id
                for budget, expected in ((20, []), (100, [mid])):
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        code = cli.main(["--db", str(db), "recall", "--index", "--json", "--budget", str(budget)])
                    self.assertEqual(code, 0)
                    data = json.loads(output.getvalue())
                    self.assertEqual([r["id"] for r in data["index"]], expected)
                    body = json.dumps(data["index"], ensure_ascii=False)
                    self.assertIn(body, output.getvalue())
                    self.assertEqual(data["cost"]["shown_tokens"], estimate_tokens(body))
                    self.assertLessEqual(estimate_tokens(body), budget)
                    self.assertEqual(store.get(mid).access_count, len(expected))


if __name__ == "__main__":
    unittest.main()
