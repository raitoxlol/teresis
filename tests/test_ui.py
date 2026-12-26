import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore
from teresis.ui import make_handler, serve


class UiTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.d.name) / "ui.db", embedder=None)
        self.mem = self.store.remember("Atlas uses PostgreSQL 16", scope="project/atlas", key="atlas.db")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store, "tok"))
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()
        self.d.cleanup()

    def get(self, path, token=None):
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {token or 'tok'}"})
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())

    def post(self, path, body, token="tok"):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())

    def candidate(self, content="Quokka staging uses port 5433.", ttl_days=5.0, seen=()):
        res = self.store.remember(
            content, scope="project/atlas", kind="candidate", ttl_days=ttl_days,
            source="hermes:auto-extract",
            meta={"origin": "auto-candidate", "trust": "untrusted", "candidate_kind": "fact", "seen": list(seen)},
        )
        return res.id

    def test_index_serves_html(self):
        with urllib.request.urlopen(self.base + "/") as r:
            body = r.read().decode()
        self.assertEqual(r.status, 200)
        self.assertIn("teresis", body)
        self.assertIn("memory inspector", body)
        self.assertIn("tabReview", body)
        self.assertIn("tabConflicts", body)
        self.assertIn('data-conflict-action="dismiss"', body)
        self.assertIn("esc(r.content)", body)
        self.assertIn('"Content-Type": "application/json"', body)


    def test_post_rejects_browser_cross_site_shapes(self):
        paths = [
            "/api/memories",
            f"/api/memories/{self.mem.id}/promote",
            f"/api/memories/{self.mem.id}/forget",
            "/api/conflicts/keep",
            "/api/conflicts/dismiss",
            "/api/conflicts/reopen",
        ]
        for path in paths:
            for headers in (
                {"Authorization": "Bearer tok", "Content-Type": "text/plain"},
                {"Authorization": "Bearer tok", "Content-Type": "application/json", "Origin": "http://evil.example"},
                {"Authorization": "Bearer tok", "Content-Type": "application/json", "Host": "evil.example"},
            ):
                req = urllib.request.Request(self.base + path, data=b"{}", method="POST", headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(req)
                with caught.exception as err:
                    self.assertIn(err.code, (403, 415), path)

    def test_review_get_rejects_browser_cross_site_shapes(self):
        for path in ("/api/review", "/api/conflicts"):
            for headers in (
                {"Authorization": "Bearer tok", "Origin": "http://evil.example"},
                {"Authorization": "Bearer tok", "Host": "evil.example"},
            ):
                req = urllib.request.Request(self.base + path, headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(req)
                with caught.exception as err:
                    self.assertEqual(err.code, 403)

    def test_stats_scopes_and_list(self):
        _, stats = self.get("/api/stats")
        self.assertEqual(stats["active"], 1)
        self.assertEqual(stats["version"], self.store and stats["version"])
        _, scopes = self.get("/api/scopes")
        self.assertEqual(scopes[0]["scope"], "project/atlas")
        _, rows = self.get("/api/memories?scope=project/atlas")
        self.assertEqual(rows[0]["content"], "Atlas uses PostgreSQL 16")

    def test_detail_has_entities_and_history(self):
        _, detail = self.get(f"/api/memories/{self.mem.id}")
        self.assertEqual(detail["memory"]["id"], self.mem.id)
        self.assertTrue(any(e["key"] == "atlas" for e in detail["entities"]))
        self.assertEqual(len(detail["history"]), 1)

    def test_detail_escapes_both_versions_in_diff_html(self):
        old = self.store.update(self.mem.id, '<script>"old"&</script> Atlas')
        new = self.store.update(old.id, "<b>'new'&</b> Atlas")
        _, detail = self.get(f"/api/memories/{new.id}")
        first, previous, current = detail["history"]
        self.assertNotIn("diff_html", first)
        self.assertEqual(current["content"], "<b>'new'&</b> Atlas")
        self.assertEqual(previous["id"], old.id)
        self.assertEqual(
            current["diff_html"],
            "<del>&lt;script&gt;&quot;old&quot;&amp;&lt;/script&gt;</del> "
            "<ins>&lt;b&gt;&#x27;new&#x27;&amp;&lt;/b&gt;</ins> Atlas",
        )
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn("h.diff_html ?? esc(h.content)", r.read().decode())

    def test_recall_endpoint(self):
        _, hits = self.get("/api/recall?q=postgres&scope=project/atlas")
        self.assertEqual(hits[0]["id"], self.mem.id)

    def test_conflicts_endpoint_lists_likely_contradictions(self):
        older = self.store.remember(
            "Atlas deployment uses PostgreSQL in production", scope="project/conflict")
        newer = self.store.remember(
            "Atlas deployment uses SQLite in production", scope="project/conflict")
        _, rows = self.get("/api/conflicts?scope=project/conflict")
        self.assertEqual(len(rows), 1)
        pair = rows[0]
        self.assertEqual((pair["newer"]["id"], pair["older"]["id"]), (newer.id, older.id))
        self.assertGreaterEqual(pair["similarity"], 0.3)
        self.assertLess(pair["similarity"], 0.9)
        _, none = self.get("/api/conflicts?limit=0")
        self.assertEqual(none, [])
        _, clamped = self.get("/api/conflicts?limit=999")
        self.assertTrue(clamped)

    def conflict_pair(self):
        older = self.store.remember("Atlas deployment uses PostgreSQL in production", scope="project/conflict")
        newer = self.store.remember("Atlas deployment uses SQLite in production", scope="project/conflict")
        return older, newer

    def test_conflict_keep_newer_supersedes_older_with_history(self):
        older, newer = self.conflict_pair()
        _, res = self.post("/api/conflicts/keep", {"keep": newer.id, "other": older.id})
        self.assertEqual(res, {"kept": newer.id, "superseded": older.id})
        self.assertEqual(self.store.get(older.id).superseded_by, newer.id)
        self.assertIsNone(self.store.get(newer.id).superseded_by)
        _, rows = self.get("/api/conflicts?scope=project/conflict")
        self.assertEqual(rows, [])
        _, detail = self.get(f"/api/memories/{newer.id}")
        self.assertIn(older.id, [h["id"] for h in detail["history"]])
        with self.assertRaises(urllib.error.HTTPError) as caught:  # second click: already resolved
            self.post("/api/conflicts/keep", {"keep": newer.id, "other": older.id})
        with caught.exception as err:
            self.assertEqual(err.code, 404)

    def test_conflict_keep_older_supersedes_newer(self):
        older, newer = self.conflict_pair()
        self.post("/api/conflicts/keep", {"keep": older.id, "other": newer.id})
        self.assertEqual(self.store.get(newer.id).superseded_by, older.id)
        self.assertIsNone(self.store.get(older.id).superseded_by)

    def test_conflict_dismiss_hides_pair_but_not_memories(self):
        older, newer = self.conflict_pair()
        _, res = self.post("/api/conflicts/dismiss", {"keep": newer.id, "other": older.id})
        self.assertEqual(res, {"dismissed": True})
        _, rows = self.get("/api/conflicts?scope=project/conflict")
        self.assertEqual(rows, [])
        _, hits = self.get("/api/recall?q=atlas+deployment+production&scope=project/conflict")
        self.assertEqual({h["id"] for h in hits}, {older.id, newer.id})

    def test_conflict_actions_need_token_and_valid_pair(self):
        older, newer = self.conflict_pair()
        other_scope = self.mem.id
        for path, body, token, code in (
            ("/api/conflicts/keep", {"keep": newer.id, "other": older.id}, "bad", 401),
            ("/api/conflicts/dismiss", {"keep": newer.id, "other": older.id}, "bad", 401),
            ("/api/conflicts/keep", {"keep": newer.id, "other": newer.id}, "tok", 404),
            ("/api/conflicts/keep", {"keep": newer.id, "other": "nope"}, "tok", 404),
            ("/api/conflicts/dismiss", {"keep": newer.id, "other": other_scope}, "tok", 409),
        ):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.post(path, body, token=token)
            with caught.exception as err:
                self.assertEqual(err.code, code, (path, body))
        self.assertIsNone(self.store.get(older.id).superseded_by)
        _, rows = self.get("/api/conflicts?scope=project/conflict")
        self.assertEqual(len(rows), 1)

    def test_review_endpoint_lists_candidates_with_expiry(self):
        mid = self.candidate(
            "<img src=x onerror=alert(1)> quokka staging uses port 5433.", ttl_days=2.5,
            seen=[{"s": "chat-one", "d": "2026-12-01"}, {"s": "chat-two", "d": "2026-12-02"}],
        )
        _, rows = self.get("/api/review")
        self.assertEqual([r["id"] for r in rows], [mid])
        row = rows[0]
        self.assertEqual(row["content"], "<img src=x onerror=alert(1)> quokka staging uses port 5433.")
        self.assertEqual((row["kind"], row["intended_kind"]), ("candidate", "fact"))
        self.assertEqual((row["origin"], row["trust"]), ("auto-candidate", "untrusted"))
        self.assertEqual((row["sessions"], row["days"]), (2, 2))
        self.assertFalse(row["legacy"])
        self.assertAlmostEqual(row["days_to_expire"], 2.5, delta=0.02)
        _, stats = self.get("/api/stats")
        self.assertEqual(stats["review"], 1)
        _, limited = self.get("/api/review?limit=0")
        self.assertEqual(limited, [])
        _, clamped = self.get("/api/review?limit=999")
        self.assertEqual([r["id"] for r in clamped], [mid])

    def test_promote_candidate_endpoint(self):
        mid = self.candidate()
        status, res = self.post(f"/api/memories/{mid}/promote", {})
        self.assertEqual(status, 200)
        self.assertEqual((res["id"], res["kind"]), (mid, "fact"))
        mem = self.store.get(mid)
        self.assertEqual((mem.kind, mem.meta["promoted_by"]), ("fact", "ui-review"))
        self.assertIsNone(mem.expires_at)
        _, rows = self.get("/api/review")
        self.assertEqual(rows, [])
        self.assertEqual(self._post_status(f"/api/memories/{mid}/promote", {}), 409)

    def test_promote_gone_candidate_is_a_clean_404(self):
        mid = self.candidate()
        self.store.forget(mid)
        self.assertEqual(self._post_status(f"/api/memories/{mid}/promote", {}), 404)
        self.assertEqual(self._post_status("/api/memories/not-a-memory/promote", {}), 404)

    def test_promote_checks_only_the_selected_proposal_and_refuses_a_changed_target(self):
        mid = self.candidate()
        path = f"/api/memories/{mid}/promote"
        _, rows = self.get("/api/review")
        self.store.update(mid, meta={"supersedes": self.mem.id})
        with patch("teresis.review.queue", side_effect=AssertionError("listed the entire queue")):
            self.assertEqual(self._post_status(path, {"expected_revision": rows[0]["revision"]}), 409)
            self.assertFalse(self.store.get(self.mem.id).retired)
            self.assertEqual(self.post(path, {"expected_revision": self.store.get(mid).revision})[0], 200)
        self.assertEqual(self.store.get(self.mem.id).superseded_by, mid)

    def test_review_displays_lesson_and_compares_current_revision(self):
        fields = {"when": "Amber indicator flashes", "how": ["Open the return valve"],
                  "check": ["Confirm pressure is steady"], "source": "Pump log"}
        mid = self.store.remember("Recover the pump", kind="candidate", ttl_days=2, source="hermes:session-end",
                                  meta={"candidate_kind": "lesson", "lesson": fields, "review_only": True}).id
        _, rows = self.get("/api/review")
        row, = rows
        self.assertEqual((row["intended_kind"], row["lesson"]), ("lesson", fields))
        self.assertEqual(row["days_to_expire"], 2)
        self.store.update(mid, pinned=True)
        path = f"/api/memories/{mid}/promote"
        self.assertEqual(self._post_status(path, {"expected_revision": row["revision"]}), 409)
        self.assertEqual(self.store.get(mid).kind, "candidate")
        res = self.post(path, {"expected_revision": self.store.get(mid).revision})
        self.assertEqual((res[0], res[1]["kind"]), (200, "lesson"))

    def test_review_reject_uses_the_existing_forget_endpoint(self):
        mid = self.candidate()
        status, res = self.post(f"/api/memories/{mid}/forget", {})
        self.assertEqual((status, res["removed"]), (200, 1))
        self.assertIsNotNone(self.store.get(mid).deleted_at)
        _, rows = self.get("/api/review")
        self.assertEqual(rows, [])

    def test_serve_prints_review_notice(self):
        self.candidate("First quokka candidate.")
        self.candidate("Second quokka candidate.")
        out = io.StringIO()
        with patch.object(ThreadingHTTPServer, "serve_forever", lambda srv: None):
            with redirect_stdout(out):
                serve(self.store, port=0, open_browser=False)
        self.assertIn("2 memories awaiting review — open the Review lane", out.getvalue())
        self.assertIn("ix_mem_review", {r[1] for r in self.store._q("PRAGMA index_list(memories)")})

    def test_serve_omits_review_notice_when_queue_is_empty(self):
        out = io.StringIO()
        with patch.object(ThreadingHTTPServer, "serve_forever", lambda srv: None):
            with redirect_stdout(out):
                serve(self.store, port=0, open_browser=False)
        self.assertNotIn("awaiting review", out.getvalue())

    def test_pin_and_forget(self):
        _, res = self.post(f"/api/memories/{self.mem.id}/pin", {"pinned": True})
        self.assertEqual(res["status"], "updated")
        self.assertTrue(self.store.get(self.mem.id).pinned)
        _, res = self.post(f"/api/memories/{self.mem.id}/forget", {})
        self.assertEqual(res["removed"], 1)
        self.assertIsNotNone(self.store.get(self.mem.id).deleted_at)

    def test_writes_need_token(self):
        for path in (f"/api/memories/{self.mem.id}/pin", f"/api/memories/{self.mem.id}/promote"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.post(path, {"pinned": True}, token="bad")
                with ctx.exception as err:
                    self.assertEqual(err.code, 401)

    def test_create_and_edit(self):
        _, res = self.post("/api/memories", {"content": "Atlas moved to Postgres 17", "scope": "project/atlas",
                                             "key": "atlas.db"})
        self.assertEqual(res["status"], "superseded")
        _, detail = self.get(f"/api/memories/{res['id']}")
        self.assertEqual(len(detail["history"]), 2)

    def _assistant_memory(self):
        return self.store.remember(
            "The staging server runs in Frankfurt", scope="project/atlas", importance=0.7, tags=["infra"],
            meta={"origin": "assistant-tool", "trust": "assistant", "agent": "codex"})

    def _post_status(self, path, body):
        try:
            return self.post(path, body)[0]
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code

    def test_update_without_importance_keeps_it(self):
        mid = self._assistant_memory().id
        status, res = self.post(f"/api/memories/{mid}", {"pinned": True, "tags": ["ops"], "importance": None})
        self.assertEqual((status, res["status"]), (200, "updated"))
        mem = self.store.get(mid)
        self.assertEqual((mem.importance, mem.pinned, mem.tags), (0.7, True, ["ops"]))
        status, res = self.post(f"/api/memories/{mid}", {"content": "The staging server runs in Dublin"})
        self.assertEqual((status, res["status"]), (200, "superseded"))
        new = self.store.get(res["id"])
        self.assertEqual((new.importance, new.pinned, new.tags), (0.7, True, ["ops"]))

    def test_bad_field_values_are_400_and_change_nothing(self):
        mid = self._assistant_memory().id
        before = self.store.get(mid).revision
        for body in ({"importance": "high"}, {"importance": [1]}, {"importance": {}}, {"importance": "nan"},
                     {"importance": 10 ** 400}, {"tags": "ops"}, {"tags": [1]}, {"content": 5}):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self._post_status(f"/api/memories/{mid}", body), 400)
                self.assertEqual(self._post_status("/api/memories", {"content": "Never saved", **body}), 400)
        self.assertEqual(self.store.get(mid).revision, before)
        self.assertEqual(self.store.stats()["total"], 2)

    def test_create_stamps_human_provenance(self):
        status, res = self.post("/api/memories", {"content": "Releases ship on Fridays", "importance": None})
        self.assertEqual(status, 200)
        mem = self.store.get(res["id"])
        self.assertEqual((mem.meta["origin"], mem.meta["trust"]), ("user-explicit-tool", "human"))
        self.assertIsNone(mem.agent)
        self.assertEqual(mem.importance, 0.5)

    def test_content_edit_is_attributed_to_the_person(self):
        mid = self._assistant_memory().id
        _, res = self.post(f"/api/memories/{mid}", {"content": "The staging server runs in Dublin"})
        new = self.store.get(res["id"])
        self.assertEqual((new.meta["origin"], new.meta["trust"]), ("user-explicit-tool", "human"))
        self.assertIsNone(new.agent)
        old = self.store.get(mid)
        self.assertEqual((old.meta["origin"], old.agent), ("assistant-tool", "codex"))

    def test_metadata_and_same_text_updates_keep_provenance(self):
        mid = self._assistant_memory().id
        for body in ({"importance": 0.9}, {"content": "  The staging server runs in Frankfurt  "},
                     {"content": "The staging server runs in Frankfurt", "pinned": True}):
            with self.subTest(body=body):
                _, res = self.post(f"/api/memories/{mid}", body)
                self.assertEqual((res["status"], res["id"]), ("updated", mid))
                mem = self.store.get(mid)
                self.assertEqual((mem.meta["origin"], mem.meta["trust"], mem.agent),
                                 ("assistant-tool", "assistant", "codex"))
        self.assertEqual(self.store.get(mid).importance, 0.9)

    def test_entities_endpoint(self):
        _, ents = self.get("/api/entities?limit=10")
        self.assertTrue(any(e["key"] == "atlas" for e in ents))



    def test_api_get_requires_token(self):
        for path in ("/api/stats", "/api/scopes", "/api/memories", "/api/entities", "/api/recall?q=a", "/api/review", "/api/conflicts"):
            for hdr in ({}, {"Authorization": "Bearer nope"}):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(urllib.request.Request(self.base + path, headers=hdr))
                with cm.exception as err:
                    self.assertEqual(err.code, 401, path)

    def test_entities_scope_filter(self):
        self.store.remember("Zebra stripes are unique", scope="project/other")
        _, all_rows = self.get("/api/entities")
        _, rows = self.get("/api/entities?scope=project/atlas")
        keys = {r["key"] for r in rows}
        self.assertIn("atlas", keys)
        self.assertNotIn("zebra", keys)
        self.assertIn("zebra", {r["key"] for r in all_rows})

    def test_serve_refuses_public_bind_without_token(self):
        with patch.dict("os.environ", {"TERESIS_UI_TOKEN": ""}):
            with self.assertRaisesRegex(ValueError, "TERESIS_UI_TOKEN"):
                serve(self.store, host="0.0.0.0", port=0, open_browser=False)


class UiLoopbackNoTokenTests(unittest.TestCase):
    def test_loopback_without_token_works(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        store = MemoryStore(Path(d.name) / "ui.db", embedder=None)
        self.addCleanup(store.close)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, None))
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/stats") as r:
            self.assertEqual(r.status, 200)

    def test_is_loopback(self):
        from teresis.http import _is_loopback
        for h in ("127.0.0.1", "127.1.2.3", "::1", "localhost"):
            self.assertTrue(_is_loopback(h), h)
        for h in ("0.0.0.0", "::", "192.168.1.5", "example.com", ""):
            self.assertFalse(_is_loopback(h), h)

if __name__ == "__main__":
    unittest.main()


class ImportEscapingTests(unittest.TestCase):
    def test_imported_record_with_html_in_numeric_field_is_rejected(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        store = MemoryStore(Path(d.name) / "ui.db", embedder=None)
        self.addCleanup(store.close)
        rec = {"id": "xss0000000000001", "scope": "global", "kind": "fact", "content": "ordinary",
               "importance": '</dd><img src=x onerror="window.XSS=1"><dd>', "created_at": 1.0, "updated_at": 1.0}
        with self.assertRaises(ValueError):
            store.import_([rec])
        self.assertIsNone(store.get("xss0000000000001"))

    def test_index_has_no_raw_numeric_interpolations(self):
        from teresis import ui

        for sink in ("${m.memory.importance}", "${m.memory.access_count}", "${e.memories}",
                     "${s[k] ?? 0}", "(${r.n})"):
            self.assertNotIn(sink, ui._INDEX)


class UiForgetNotFoundTests(unittest.TestCase):
    def test_forget_unknown_id_is_404(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        store = MemoryStore(Path(d.name) / "ui.db", embedder=None)
        self.addCleanup(store.close)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, "tok"))
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        req = urllib.request.Request(
            base + "/api/memories/ghost/forget", data=b"{}", method="POST",
            headers={"Authorization": "Bearer tok", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        with ctx.exception as response:
            self.assertEqual(response.code, 404)
            self.assertIn("no memory", json.loads(response.read())["error"])
