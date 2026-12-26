"""Saved-time ranges are hard retrieval filters, independent of time travel."""

import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import MemoryStore, cli
from teresis.mcp import Server
from teresis.temporal import parse_as_of


class RecallWindowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "window.db"
        self.t0 = parse_as_of("2026-03-01")
        self.clock = self.t0
        self.s = MemoryStore(self.path, clock=lambda: self.clock, embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def add(self, t, text, scope="project/red", **kwargs):
        self.clock = self.t0 + t
        return self.s.remember(text, scope=scope, **kwargs).id

    def ids(self, query="", **kwargs):
        return [m.id for m in self.s.recall(query, scope="project/red", **kwargs)]

    def test_browse_is_newest_first_only_for_a_range_and_end_is_exclusive(self):
        first = self.add(0, "First datacenter update", pinned=True)
        last = self.add(1800, "Second datacenter update", importance=0.1)
        after = self.add(3600, "Final datacenter update", importance=1)
        self.assertEqual(self.ids(k=1), [first])
        self.assertEqual(self.ids(since=self.t0, until=self.t0 + 3600), [last, first])
        self.assertEqual(self.ids(since=self.t0 + 1800), [after, last])
        self.assertEqual(self.ids(until=self.t0), [])
        self.assertEqual(self.ids(since=self.t0, k=1), [after])
        self.assertEqual(self.ids(since=self.t0 + 3601), [])

    def test_search_intersects_tags_scopes_and_window_before_ranking(self):
        self.add(-1, "Larch provisioning instructions", tags=["docs"], pinned=True)
        hit = self.add(0, "Larch migration checklist", tags=["docs"])
        parent = self.add(1, "Larch hosting plan", scope="project", tags=["docs"])
        self.add(2, "Larch sales figures", tags=["sales"])
        self.add(3, "Larch deletion log", scope="project/blue", tags=["docs"])
        self.add(4, "Larch disaster recovery", tags=["docs"])
        options = dict(since=self.t0, until=self.t0 + 4, tags=["docs"])
        rest = []
        hits = self.ids("larch", k=1, rest=rest, **options)
        self.assertEqual(set(hits + [m.id for m in rest]), {parent, hit})
        self.assertEqual(self.ids("larch", inherit=False, **options), [hit])

    def test_half_open_ranges_remain_distinct_in_warmed_indexes(self):
        class Vector:
            name = "window-test"

            def embed(self, texts):
                return [[1.0, 0.0] for _ in texts]

        self.s.embedder = Vector()
        ids = [self.add(i, f"Log entry {i}", key=f"entry.{i}") for i in range(50)]
        for query in ("entry", "unrelated semantic match"):
            for offset in (0, 25, 0):
                with self.subTest(query=query, offset=offset):
                    matches = self.ids(query, since=self.t0 + offset, until=self.t0 + offset + 25,
                                       touch=False, k=100)
                    self.assertEqual(set(matches), set(ids[offset:offset + 25]))

    def test_as_of_and_saved_date_are_independent_and_historical_browse_never_touches(self):
        old = self.add(0, "Router is orange", key="router")
        new = self.add(60, "Router is blue", key="router")
        self.assertEqual(self.ids(as_of=self.t0), [old])
        self.assertEqual(self.s.get(old).access_count, 0)
        self.assertEqual(self.ids("router", until=self.t0 + 60), [])
        self.assertEqual(self.ids(until=self.t0 + 60, as_of=self.t0), [old])
        self.assertEqual(self.ids(since=self.t0 + 60, as_of=self.t0), [])
        self.assertEqual(self.ids(since=self.t0 + 60), [new])

    def test_historical_range_merges_scopes_at_exact_visibility_boundaries(self):
        self.s.import_([
            {"id": mid, "content": mid, "scope": "project/red", "created_at": 10, **attrs}
            for mid, attrs in (
                ("a", {"scope": "project"}), ("b", {"deleted_at": 11}),
                ("c", {"expires_at": 11}), ("d", {"superseded_at": 11, "superseded_by": "e"}),
                ("e", {"created_at": 11}), ("hidden", {"scope": "project/blue"}),
            )
        ])
        self.assertEqual(self.ids(since=10, as_of=10), ["d", "c", "b", "a"])
        self.assertEqual(self.ids(since=10, as_of=11), ["e", "a"])
        self.assertEqual(self.ids(until=11, as_of=11), ["a"])
        self.assertEqual(self.ids(since=10, as_of=11, inherit=False), ["e"])
        self.assertEqual(self.s.get("e").access_count, 0)

    def test_epoch_and_invalid_bounds(self):
        mid = self.add(-self.t0, "Clock origin")
        self.add(0, "Later than the clock origin")
        self.assertEqual(self.ids(since=0, until=1, as_of=0), [mid])
        self.assertEqual(self.ids(until=0), [])
        for args in (dict(since=2, until=1), dict(since=0, until=0), dict(since=math.inf), dict(until=math.nan)):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "since|until"):
                self.ids(**args)

    def test_mcp_windows_apply_to_index_costs_and_respect_grants(self):
        self.add(-1, "Larch before")
        hit = self.add(0, "Larch rollout")
        self.add(1, "Larch parent", scope="project")
        self.add(3600, "Larch after")
        server = Server(self.s, default_scope="project/red", scope_guard=lambda s: s == "project/red")
        args = {"query": "larch", "since": "2026-03-01", "until": "2026-03-01T03:00:00+02:00"}
        for detail, field in (("full", "memories"), ("index", "index")):
            _, data = server.call_tool("memory_recall", dict(args, detail=detail))
            self.assertEqual([m["id"] for m in data[field]], [hit])
            self.assertEqual(data["cost"]["more"], 0)
        for field in ("since", "until"):
            with self.assertRaisesRegex(ValueError, field):
                server.call_tool("memory_recall", {**args, field: "whenever"})
        _, data = server.call_tool("memory_recall", {**args, "query": "", "as_of": self.t0 + 1})
        self.assertEqual([m["id"] for m in data["memories"]], [hit])

    def test_cli_accepts_iso_and_unix_times(self):
        self.add(-1, "Outside range")
        hit = self.add(0, "Start of March")
        self.add(86400, "Outside range again")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--db", str(self.path), "recall", "--since", str(self.t0),
                             "--until", "2026-03-02", "--json"])
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual([m["id"] for m in json.loads(out.getvalue())], [hit])
