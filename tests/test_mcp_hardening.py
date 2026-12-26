"""MCP tool argument hardening: `as_of` time-travel parsing and clamped numeric arguments
(negative or huge k/limit/budget inputs must not slice weirdly, scan unbounded, or flood a reply)."""
import calendar
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from teresis import MemoryStore
from teresis.mcp import MAX_BUDGET_TOKENS, MAX_K, MAX_LIMIT, Server, parse_as_of
from teresis.store import DAY


def utc(y, mo, d, h=0, mi=0):
    return float(calendar.timegm((y, mo, d, h, mi, 0)))


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class ParseAsOfTests(unittest.TestCase):
    def test_unix_timestamps_pass_through(self):
        self.assertEqual(parse_as_of(1_750_000_000), 1_750_000_000.0)
        self.assertEqual(parse_as_of(1_750_000_000.5), 1_750_000_000.5)
        self.assertEqual(parse_as_of("1750000000"), 1_750_000_000.0)
        self.assertEqual(parse_as_of(" 1750000000.25 "), 1_750_000_000.25)

    def test_absent_values_are_none(self):
        for value in (None, "", "   "):
            self.assertIsNone(parse_as_of(value))

    def test_iso_dates_and_datetimes_are_utc_unless_offset(self):
        self.assertEqual(parse_as_of("2026-03-01"), utc(2026, 3, 1))
        self.assertEqual(parse_as_of("2026-03-01T12:30:00"), utc(2026, 3, 1, 12, 30))
        self.assertEqual(parse_as_of("2026-03-01T12:30:00Z"), utc(2026, 3, 1, 12, 30))
        self.assertEqual(parse_as_of("2026-03-01t12:30:00z"), utc(2026, 3, 1, 12, 30))
        self.assertEqual(parse_as_of("2026-03-01T12:30:00+02:00"), utc(2026, 3, 1, 10, 30))
        self.assertEqual(parse_as_of("2026-03-01 12:30:00"), utc(2026, 3, 1, 12, 30))

    def test_naive_iso_does_not_depend_on_the_local_timezone(self):
        prev = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        try:
            self.assertEqual(parse_as_of("2026-03-01T12:30:00"), utc(2026, 3, 1, 12, 30))
        finally:
            if prev is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = prev
            time.tzset()

    def test_garbage_is_rejected(self):
        for value in ("yesterday", "2026-13-45", "2026-03-01T99:99:00", float("nan"), float("inf"),
                      "-inf", "nan", "Infinity"):
            with self.assertRaises(ValueError, msg=repr(value)):
                parse_as_of(value)
        with self.assertRaises(TypeError):
            parse_as_of([1_750_000_000])


class HardeningCase(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.clock = Clock()
        self.store = MemoryStore(Path(self.d.name) / "m.db", embedder=None, reranker=None, clock=self.clock)
        self.addCleanup(self.store.close)
        self.server = Server(self.store, default_scope="global")

    def spy(self, method):
        orig = getattr(self.store, method)
        seen = []

        def wrapper(*args, **kw):
            seen.append(kw)
            return orig(*args, **kw)

        setattr(self.store, method, wrapper)
        return seen


class AsOfRecallTests(HardeningCase):
    def test_time_travel_finds_the_superseded_version(self):
        a = self.store.remember("Database is MySQL", scope="user", key="db")
        self.clock.t += 10 * DAY
        b = self.store.remember("Database is PostgreSQL", scope="user", key="db")
        _, now = self.server.call_tool("memory_recall", {"query": "database", "scope": "user"})
        self.assertEqual([m["id"] for m in now["memories"]], [b.id])
        for as_of in (self.clock.t - 9 * DAY, str(self.clock.t - 9 * DAY)):
            _, then = self.server.call_tool("memory_recall", {"query": "database", "scope": "user", "as_of": as_of})
            self.assertEqual([m["id"] for m in then["memories"]], [a.id], as_of)

    def test_iso_date_string_travels_end_to_end(self):
        a = self.store.remember("Database is MySQL", scope="user", key="db")
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock.t + DAY))
        self.clock.t += 10 * DAY
        self.store.remember("Database is PostgreSQL", scope="user", key="db")
        _, then = self.server.call_tool("memory_recall", {"query": "database", "scope": "user", "as_of": day})
        self.assertEqual([m["id"] for m in then["memories"]], [a.id])

    def test_as_of_reaches_the_store_as_unix_time(self):
        seen = self.spy("recall")
        self.server.call_tool("memory_recall", {"query": "x", "as_of": "2026-03-01T12:30:00Z"})
        self.assertEqual(seen[0]["as_of"], utc(2026, 3, 1, 12, 30))
        self.server.call_tool("memory_recall", {"query": "x"})
        self.assertIsNone(seen[1]["as_of"])

    def test_bad_as_of_is_a_tool_error_not_a_crash(self):
        with self.assertRaises(ValueError):
            self.server.call_tool("memory_recall", {"query": "x", "as_of": "whenever"})
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "memory_recall",
                                              "arguments": {"query": "x", "as_of": "whenever"}}})
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("as_of", resp["result"]["content"][0]["text"])


class ClampedLimitTests(HardeningCase):
    def test_negative_k_no_longer_browses_everything(self):
        for i in range(30):
            self.store.remember(f"orchard fact number {i}")
        # "" is the browse path: SQLite treats a negative LIMIT as unlimited.
        _, data = self.server.call_tool("memory_recall", {"query": "", "k": -1})
        self.assertEqual(len(data["memories"]), 1)
        _, data = self.server.call_tool("memory_recall", {"query": "orchard fact", "k": -5})
        self.assertEqual(len(data["memories"]), 1)

    def test_huge_k_is_capped_like_k_at_the_maximum(self):
        self.server.touch = False  # access bookkeeping would otherwise drift between the two reads
        for i in range(30):
            self.store.remember(f"orchard fact number {i}")
        capped = self.server.call_tool("memory_recall", {"query": "orchard fact", "k": MAX_K})
        huge = self.server.call_tool("memory_recall", {"query": "orchard fact", "k": 10**9})
        self.assertEqual(huge, capped)

    def test_k_is_clamped_before_the_store_sees_it(self):
        seen = self.spy("recall")
        self.server.call_tool("memory_recall", {"query": "x", "k": 0})
        self.server.call_tool("memory_recall", {"query": "x", "k": -100})
        self.server.call_tool("memory_recall", {"query": "x", "k": 10**9})
        self.assertEqual([s["k"] for s in seen], [1, 1, MAX_K])
        self.server.call_tool("memory_recall", {"query": "x", "k": "7"})
        self.assertEqual(seen[-1]["k"], 7)  # numeric strings still coerce, as int() did

    def test_non_numeric_k_is_a_tool_error(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "memory_recall", "arguments": {"query": "x", "k": "lots"}}})
        self.assertTrue(resp["result"]["isError"])

    def test_budget_tokens_are_clamped_and_absent_stays_unlimited(self):
        seen = self.spy("recall")
        self.server.call_tool("memory_recall", {"query": "x"})
        self.server.call_tool("memory_recall", {"query": "x", "budget_tokens": -50})
        self.server.call_tool("memory_recall", {"query": "x", "budget_tokens": 10**9})
        self.server.call_tool("memory_recall", {"query": "x", "budget_tokens": 300})
        self.assertEqual([s["budget_tokens"] for s in seen], [None, 1, MAX_BUDGET_TOKENS, 300])

    def test_context_budget_is_clamped(self):
        seen = self.spy("context")
        self.server.call_tool("memory_context", {})
        self.server.call_tool("memory_context", {"budget_tokens": -1})
        self.server.call_tool("memory_context", {"budget_tokens": 10**9})
        self.assertEqual([s["budget_tokens"] for s in seen], [1200, 1, MAX_BUDGET_TOKENS])

    def test_conflicts_limit_is_clamped(self):
        seen = self.spy("conflicts")
        self.server.call_tool("memory_conflicts", {})
        self.server.call_tool("memory_conflicts", {"limit": -3})
        self.server.call_tool("memory_conflicts", {"limit": 10**9})
        self.assertEqual([s["limit"] for s in seen], [20, 1, MAX_LIMIT])

    def test_negative_conflicts_limit_returns_one_pair_not_all_but_last(self):
        for a, b in (("The user's preferred deploy strategy is blue-green", "The user's preferred deploy strategy is canary"),
                     ("The team uses Postgres for the main datastore", "The team uses SQLite for the main datastore"),
                     ("The build runner is hosted on metal hardware", "The build runner is hosted on cloud hardware")):
            self.store.remember(a, scope="user")
            self.store.remember(b, scope="user")
        # three pairs: hits[:-1] slice semantics would return two, the clamped minimum returns one
        _, data = self.server.call_tool("memory_conflicts", {"scope": "user", "limit": -1})
        self.assertEqual(len(data["conflicts"]), 1)

    def test_conflicts_reply_respects_output_cap(self):
        from teresis.mcp import MAX_TOOL_OUTPUT_CHARS
        for i in range(240):
            v = "alpha" if i % 2 == 0 else "beta"
            self.store.remember(f"service config region {v} item{i} " + ("x " * 1900),
                                scope="global", key=f"k{i}")
        text, data = self.server.call_tool("memory_conflicts", {"limit": 100})
        self.assertLessEqual(len(text), MAX_TOOL_OUTPUT_CHARS + 150)
        self.assertLessEqual(len(json.dumps(data)), MAX_TOOL_OUTPUT_CHARS + 150)
        self.assertTrue(data.get("more") or "truncated" in text)
        self.assertLess(len(data["conflicts"]), 100)

    def test_conflicts_small_list_unchanged(self):
        self.store.remember("The team uses Postgres for the main datastore", scope="user")
        self.store.remember("The team uses SQLite for the main datastore", scope="user")
        text, data = self.server.call_tool("memory_conflicts", {"scope": "user"})
        self.assertEqual(len(data["conflicts"]), 1)
        self.assertNotIn("more", data)
        self.assertNotIn("truncated", text)

    def test_update_importance_is_clamped_into_unit_interval(self):
        r = self.store.remember("small fact")
        self.server.call_tool("memory_update", {"id": r.id, "importance": 42.0})
        self.assertEqual(self.store.get(r.id).importance, 1.0)
        self.server.call_tool("memory_update", {"id": r.id, "importance": -2.0})
        self.assertEqual(self.store.get(r.id).importance, 0.0)

    def test_remember_importance_is_clamped_and_non_finite_rejected(self):
        seen = self.spy("remember")
        self.server.call_tool("memory_remember", {"content": "clamped fact", "importance": 7.5})
        self.assertEqual(seen[0]["importance"], 1.0)
        with self.assertRaises(ValueError):
            self.server.call_tool("memory_remember", {"content": "nan fact", "importance": float("nan")})

    def test_ttl_days_passes_through_but_non_finite_is_rejected(self):
        seen = self.spy("remember")
        self.server.call_tool("memory_remember", {"content": "ephemeral fact", "ttl_days": 2.5})
        self.server.call_tool("memory_remember", {"content": "durable fact"})
        self.assertEqual([s["ttl_days"] for s in seen], [2.5, None])
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.server.call_tool("memory_remember", {"content": "bad ttl fact", "ttl_days": bad})

    def test_normal_arguments_are_unchanged(self):
        seen = self.spy("recall")
        self.server.call_tool("memory_recall", {"query": "x", "k": 8, "budget_tokens": 1200})
        self.assertEqual((seen[0]["k"], seen[0]["budget_tokens"]), (8, 1200))
        listed = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        schema = {t["name"]: t for t in listed}
        self.assertEqual(schema["memory_recall"]["inputSchema"]["properties"]["k"]["maximum"], MAX_K)
        self.assertIn("as_of", schema["memory_recall"]["inputSchema"]["properties"])
        self.assertEqual(schema["memory_conflicts"]["inputSchema"]["properties"]["limit"]["maximum"], MAX_LIMIT)
        json.dumps(schema)  # the schema stays plain JSON


if __name__ == "__main__":
    unittest.main()


class MalformedRequestTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.store = MemoryStore(Path(self.d.name) / "m.db", embedder=None)
        self.addCleanup(self.store.close)
        self.server = Server(self.store, default_scope="global")

    def replies(self, payload):
        import io
        out = io.StringIO()
        self.server.serve(io.StringIO(payload + "\n"), out)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_non_object_messages_get_invalid_request(self):
        for payload in ("[]", "null", "5", '"x"'):
            (resp,) = self.replies(payload)
            self.assertEqual(resp["id"], None, payload)
            self.assertEqual(resp["error"]["code"], -32600, payload)
            self.assertEqual(resp["error"]["message"], "invalid request")

    def test_wrong_jsonrpc_version_is_invalid_request(self):
        (resp,) = self.replies('{"jsonrpc":"1.0","method":"ping","id":1}')
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["error"]["code"], -32600)
        self.assertEqual(resp["error"]["message"], "invalid request")

    def test_bad_notification_without_id_gets_no_reply(self):
        self.assertEqual(self.replies('{"jsonrpc":"1.0","method":"ping"}'), [])

    def test_non_string_method_is_invalid_request(self):
        for payload in ('{"jsonrpc":"2.0","method":5,"id":2}', '{"jsonrpc":"2.0","id":3}'):
            (resp,) = self.replies(payload)
            self.assertEqual(resp["error"]["code"], -32600, payload)
            self.assertEqual(resp["error"]["message"], "invalid request", payload)

    def test_valid_request_and_notification_unchanged(self):
        (resp,) = self.replies('{"jsonrpc":"2.0","method":"ping","id":1}')
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"], {})
        self.assertEqual(self.replies('{"jsonrpc":"2.0","method":"ping"}'), [])
        (resp,) = self.replies('{"jsonrpc":"2.0","method":"initialize","id":9,"params":{}}')
        self.assertIn("protocolVersion", resp["result"])


class ToolOutputLabelTests(HardeningCase):
    def test_recall_labels_flatten_legacy_rows(self):
        import sqlite3
        con = sqlite3.connect(Path(self.d.name) / "m.db")
        con.execute("INSERT INTO memories (id, scope, kind, content, content_hash, created_at,"
                    " updated_at) VALUES (?,?,?,?,?,?,?)",
                    ["craft00000000001", 's"\nINJECT', 'kind"\nINJECT', "recallable otter", "hh",
                     1.0, 1.0])
        con.commit(); con.close()
        _, data = self.server.call_tool("memory_recall", {"query": "otter"})
        text, _ = self.server.call_tool("memory_recall", {"query": "otter", "detail": "full"})
        for line in text.splitlines():
            self.assertFalse(line.startswith("INJECT"), line)


class ErrorShapeTests(HardeningCase):
    def tool_call(self, name, arguments=None):
        return self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments or {}}})

    def test_forget_rejects_non_boolean_flags_before_deleting(self):
        query = "Crimson kestrel launchpad"
        mid = self.store.remember(query, key="launch").id
        for field, args in (
            ("confirm", {"query": query}),
            ("hard", {"query": query, "confirm": True}),
            ("hard", {"id": mid}),
            ("hard", {"scope": "global", "key": "launch"}),
            ("inherit", {"scope": "project/atlas", "query": query, "confirm": True}),
        ):
            for bad in ("false", "true", "", 0, 1, None, [], {"yes": False}):
                with self.subTest(field=field, args=args, value=bad):
                    reply = self.tool_call("memory_forget", {**args, field: bad})["result"]
                    self.assertTrue(reply["isError"])
                    self.assertIn(field, reply["content"][0]["text"])
                    self.assertFalse(self.store.get(mid).retired)
        for flags in ({}, {"confirm": False}, {"scope": "project/atlas", "inherit": False, "confirm": True}):
            reply = self.tool_call("memory_forget", {"query": query, **flags})["result"]
            self.assertEqual(reply["structuredContent"]["forgotten"], 0)
        reply = self.tool_call("memory_forget", {"query": query, "confirm": True, "hard": False})["result"]
        self.assertEqual(reply["structuredContent"]["forgotten"], 1)
        self.assertIsNotNone(self.store.get(mid).deleted_at)

    def test_a_query_preview_cannot_turn_into_a_direct_delete(self):
        mid = self.store.remember("Unrelated project plan", key="plan").id
        for target in ({"id": mid}, {"scope": "global", "key": "plan"}):
            args = {**target, "query": "Crimson kestrel launchpad", "confirm": False}
            reply = self.tool_call("memory_forget", args)["result"]
            self.assertTrue(reply["isError"])
            self.assertFalse(self.store.get(mid).retired)

    def test_flags_do_not_pin_or_reinforce_by_truthiness(self):
        mid = self.store.remember("Kept unchanged").id
        before = self.store.get(mid)
        for name, args in (
            ("memory_remember", {"content": "Another note", "pinned": "false"}),
            ("memory_update", {"id": mid, "pinned": 1}),
            ("memory_feedback", {"id": mid, "helpful": "false"}),
        ):
            with self.subTest(tool=name):
                self.assertTrue(self.tool_call(name, args)["result"]["isError"])
        self.assertEqual(self.store.get(mid), before)
        self.assertEqual(self.store.stats()["total"], 1)

    def test_unknown_tool_is_invalid_params(self):
        resp = self.tool_call("bogus_tool")
        err = resp["error"]
        self.assertEqual(err["code"], -32602)
        self.assertEqual(err["message"], "unknown tool: bogus_tool")

    def test_missing_tool_name_is_invalid_params(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"arguments": {}}})
        self.assertEqual(resp["error"]["code"], -32602)
        self.assertEqual(resp["error"]["message"], "tools/call needs a tool name")

    def test_missing_required_argument_names_it(self):
        resp = self.tool_call("memory_remember", {})
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("missing required argument: content",
                      resp["result"]["content"][0]["text"])

    def test_out_of_scope_is_a_tool_error_not_a_protocol_error(self):
        resp = self.tool_call("memory_recall", {"query": "x", "scope": "hermes/other-profile"})
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("scope", resp["result"]["content"][0]["text"])

        resp = self.tool_call("memory_update", {"id": "project/y/aaaaaaaaaaaa", "content": "x"})
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])

    def test_bad_id_message_has_no_repr_quotes(self):
        resp = self.tool_call("memory_update", {"id": "ghost", "content": "x"})
        text = resp["result"]["content"][0]["text"]
        self.assertIn("no active memory 'ghost'", text)
        self.assertNotIn('"no active memory', text)
