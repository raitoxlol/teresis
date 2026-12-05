"""Index-first recall: memory_recall detail='index', memory_get, and exact token cost."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore
from teresis import cli
from teresis.mcp import Server, _fmt, cost_footer, full_tokens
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


if __name__ == "__main__":
    unittest.main()
