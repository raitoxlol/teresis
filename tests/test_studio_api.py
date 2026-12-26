"""Exercise the owner inspector over loopback with a disposable store and a controllable clock."""

import base64
import gzip
import hashlib
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, clients, decisions, handoff
from teresis.http import _MAX_BODY
from teresis.project import Project
from teresis.schema import _execute_schema
from teresis.ui import make_handler

SCOPE = "project/atlas"


class StudioApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 1_700_000_000
        self.store = MemoryStore(Path(tmp.name) / "studio.db", clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store, "owner"))
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, *, status=200, headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
            conn.request("GET" if body is None else "POST", "/api/" + path, data,
                         {"Authorization": "Bearer owner", "Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, (path, result))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if status >= 400:
                self.assertEqual(set(result), {"error"})
            return result
        finally:
            conn.close()

    def add(self, content, scope=SCOPE, **fields):
        return self.store.remember(content, scope=scope, **fields).id

    def test_scope_transfer_negotiates_gzip_without_caching(self):
        def fetch(encoding):
            with closing(HTTPConnection(*self.server.server_address, timeout=10)) as conn:
                conn.request("GET", "/api/scopes", headers={
                    "Authorization": "Bearer owner", "Accept-Encoding": encoding,
                })
                response = conn.getresponse()
                body = response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(int(response.getheader("Content-Length")), len(body))
                return response.headers, body

        self.add("First")
        headers, small = fetch("gzip")
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(json.loads(small), [{"scope": SCOPE, "n": 1}])
        for i in range(150):
            self.add(f"Note {i}", scope=f"project/client-{i:06}")

        headers, plain = fetch("br, gzip;q=0")
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(headers["Vary"], "Accept-Encoding")
        headers, compressed = fetch("GZip, deflate, br")
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(headers["Vary"], "Accept-Encoding")
        self.assertLess(len(compressed), len(plain))
        self.assertEqual(gzip.decompress(compressed), plain)

        self.add("Another")
        _, updated = fetch("gzip")
        self.assertEqual(json.loads(gzip.decompress(updated))[0], {"scope": SCOPE, "n": 2})

    def test_goal_progress_and_review_live_in_the_same_project(self):
        info = {"scope": SCOPE, "operation": "create", "outcome": "Keep guides readable", "learning": True}
        goal = self.request("goals", info)
        self.assertTrue(any(r["scope"] == SCOPE for r in self.request("scopes")))
        resume = self.request("resume?scope=project/atlas")
        self.assertEqual(resume["goals"][0]["id"], goal["id"])
        target = dict(scope=SCOPE, id=goal["id"])
        for i in ("one", "two"):
            source = self.add("Proof " + i)
            self.request("goals", dict(target, operation="choice", event_id=i, task=i, source=source,
                                       family="guides", facet="layout", selected="linear", alternative="cards"))
        self.request("goals", dict(target, operation="learn"))
        reviews = self.request("goals?scope=project/atlas&id=" + goal["id"])
        self.assertEqual(reviews["proposals"][0]["status"], "tested")
        self.request("goals", dict(target, operation="approve", proposal=reviews["proposals"][0]["id"]))
        self.request("goals", dict(target, operation="pause", version=1))
        self.request("goals", dict(target, operation="close", version=1), status=400)
        self.request("goals", dict(target, operation="receipt"), status=400)
        self.request("goals?scope=project/other&id=" + goal["id"], status=400)

    def test_resume_and_details_follow_the_same_checked_revision(self):
        from teresis.mcp import Server
        clients.grant(self.store, "editor", SCOPE, write=True)
        owner = self.store.project(SCOPE)
        gid = owner.goal("create", outcome="Keep guides readable")["id"]
        task = self.add("Check guide B")
        Server(self.store, SCOPE, client="editor").call_tool(
            "memory_handoff", dict(operation="offer_review", id=task))
        owner.goal("link", id=gid, task=task)
        check = dict(subject="Guide B", digest="a"*64, check="captions", width=360)
        owner.goal("manifest", id=gid, release="web", version=1, items=[dict(check, task=task)])
        owner.goal("receipt", id=gid, release="web", event_id="preview", origin="ci", observed_at=self.now,
                   result="fail", measured=396, **check)
        report = self.request("resume?scope=project/atlas&brief=1")
        detail = self.request("goals?scope=project/atlas&id=" + gid)["goal"]["tasks"][0]
        self.assertEqual(report["goals"][0]["tasks"][0], detail)
        self.assertIn("36 px over", detail["finding"])
        self.assertIn(detail["evidence"]["receipt"], report["markdown"])
        self.request("goals", dict(scope=SCOPE, id=gid, operation="steer", task=task,
                                   version=1, brief="Print edition"))
        self.assertNotIn("36 px over", str(self.request("resume?scope=project/atlas&brief=1")))

    def test_blocks_are_conditional_and_history_keeps_each_budget(self):
        fields = {"name": "Reading list", "scope": SCOPE, "content": "Field notes 🚢", "max_chars": 90}
        initial = self.request("blocks", {**fields, "expect_new": True})["block"]
        self.assertEqual(initial["name"], "reading-list")
        self.assertEqual(initial["chars"], len(fields["content"]))
        self.request("blocks", {**fields, "expect_new": True}, status=409)
        self.assertEqual(self.request(f"blocks?scope={SCOPE}")["blocks"][0]["id"], initial["id"])
        edit = {**fields, "expected_revision": initial["revision"], "append": True, "content": "Take the ferry."}
        self.request("blocks", {**edit, "content": "x" * 90}, status=400)
        updated = self.request("blocks", {**edit, "max_chars": 100})["block"]
        self.assertEqual(updated["content"], fields["content"] + "\nTake the ferry.")
        self.request("blocks", edit, status=409)
        detail = self.request("memories/" + updated["id"])
        self.assertEqual(detail["memory"]["block"]["name"], "reading-list")
        self.assertEqual([v["block"]["max_chars"] for v in detail["history"]], [90, 100])
        self.assertEqual(self.store.get_block("reading-list", scope=SCOPE)["id"], updated["id"])

    def test_block_editor_rejects_unconditional_changes_and_alternate_forms(self):
        fields = {"name": "notes", "scope": SCOPE, "content": "The trail is marked."}
        for invalid in ({}, {"expect_new": False}, {"expected_revision": ""}, {"expected_revision": None},
                        {"expect_new": "true"}, {"expect_new": True, "max_chars": True},
                        {"expect_new": True, "append": "false"}, {"expect_new": True, "max_chars": 63},
                        {"expect_new": True, "scope": ""}, {"expect_new": True, "scope": f"/{SCOPE}"},
                        {"expect_new": True, "client": "reader"}, {"expect_new": True, "expected_revision": "old"}):
            with self.subTest(invalid=invalid):
                self.request("blocks", {**fields, **invalid}, status=400)
        create = {**fields, "expect_new": True}
        self.request("blocks", create, headers={"Authorization": ""}, status=401)
        self.request("blocks?scope=other", create, status=400)
        self.assertFalse(self.store.list_blocks())
        self.request("memories", {"scope": SCOPE, "key": "block.notes", "content": "First"}, status=400)
        block = self.request("blocks", create)["block"]
        path = "memories/" + block["id"]
        self.request(path, {"content": "Other", "expected_revision": block["revision"]}, status=400)
        self.request(path + "/pin", {"pinned": False, "expected_revision": block["revision"]}, status=400)
        self.request(path + "/forget", {"expected_revision": block["revision"]})
        self.assertFalse(self.store.list_blocks())
        self.request("blocks", {**fields, "expected_revision": block["revision"]}, status=409)

    def test_citations_check_only_the_submitted_document_in_one_exact_scope(self):
        mid = self.add("The ferry sails in the morning.")
        answer = self.request(f"ask?scope={SCOPE}&q=ferry")
        document = {"scope": SCOPE, "text": answer["text"]}
        self.request("citations", document, headers={"Authorization": ""}, status=401)
        self.request("citations?scope=global", document, status=400)
        self.request("citations", {**document, "path": "never read"}, status=400)
        self.request("citations", {**document, "text": "no citations"}, status=400)
        self.assertTrue(self.request("citations", document)["all_current"])
        self.store.forget(mid, hard=True)
        data = self.request("citations", document)
        self.assertEqual(data["items"], [{"position": 1, "status": "unavailable"}])
        self.assertNotIn("ferry", json.dumps(data))

    def test_auth_origin_and_json_guards(self):
        mark = {"scope": SCOPE, "operation": "save", "name": "here"}
        for path, body in [(f"resume?scope={SCOPE}", None), (f"changes?scope={SCOPE}&name=here", None),
                           ("ask?q=atlas", None), ("checkpoints", mark),
                           ("restore", {"operation": "preview", "scope": SCOPE, "id": "old"})]:
            for headers, code in [({"Authorization": "Bearer wrong"}, 401), ({"Host": "invalid.example"}, 403),
                                  ({"Origin": "http://127.0.0.1:1"}, 403), ({"Origin": "https://outside.test"}, 403)]:
                self.request(path, body, headers=headers, status=code)
        self.request("checkpoints", mark, headers={"Content-Type": "text/plain"}, status=415)
        self.request("checkpoints", mark, headers={"Content-Length": str(_MAX_BODY + 1)}, status=413)
        self.request("checkpoints", b"{", status=400)
        self.request("checkpoints", [], status=400)
        self.assertEqual(self.store.project(SCOPE).checkpoints()["checkpoints"], [])
        origin = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.request("checkpoints", mark, headers={"Origin": origin})["name"], "here")

    def test_style_and_script_hashes_match_the_served_document(self):
        with closing(HTTPConnection(*self.server.server_address, timeout=10)) as conn:
            conn.request("GET", "/")
            response = conn.getresponse()
            page = response.read().decode()
            policy = response.getheader("Content-Security-Policy")
        self.assertNotIn("unsafe-inline", policy)
        for tag in ("style", "script"):
            content = page.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
            digest = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
            self.assertIn(f"{tag}-src 'sha256-{digest}'", policy)

    def test_markdown_is_opt_in_and_uses_only_the_returned_page(self):
        self.add("Hidden parent", scope="project")
        stale = self.add("Meet on Monday", key="meeting")
        self.store.project(SCOPE).checkpoint("earlier")
        now = self.add("Meet on Saturday", key="meeting")
        self.add("Bring tickets")
        self.add("Private suggestion", kind="candidate")
        report = self.request(f"resume?scope={SCOPE}&brief=1")
        self.assertIn(self.store.get(now).revision, report["markdown"])
        self.assertIn("Saturday", report["markdown"])
        for hidden in (stale, "Monday", "Hidden parent", "Private suggestion"):
            self.assertNotIn(hidden, report["markdown"])
        change_url = f"changes?scope={SCOPE}&name=earlier&limit=1"
        first = self.request(change_url)
        self.assertNotIn("markdown", first)
        page = self.request(change_url + "&offset=1&brief=1")
        self.assertIn(page["items"][0]["id"], page["markdown"])
        self.assertNotIn(first["items"][0]["id"], page["markdown"])
        self.request(change_url + "&brief=true", status=400)

    def test_owner_checkpoints_only_and_exact_scope(self):
        clients.grant(self.store, "worker", SCOPE, write=True)
        private = self.store.project(SCOPE, client="worker")
        private.checkpoint("worker-only")
        self.add("Private parent note", scope="project", pinned=True)
        self.add("Private child note", scope=SCOPE + "/branch", pinned=True)
        self.add("Private candidate", kind="candidate")
        first = self.add("Depart on Monday", key="trip")
        mark = dict(scope=SCOPE, operation="save", name="before")
        saved = self.request("checkpoints", mark)
        self.assertEqual(saved, dict(scope=SCOPE, name="before", saved_at=self.now, size=1))
        second = self.add("Depart on Tuesday", key="trip")
        pinned = self.add("Reserve the train", pinned=True)
        self.assertEqual(self.request("checkpoints", mark), saved)
        writes = self.store._conn.total_changes
        report = self.request(f"resume?scope={SCOPE}&since=before&limit=1")
        self.assertEqual(report["checkpoints"], [saved])
        self.assertEqual(set(report), {"scope", "as_of", "highlights", "changes", "checkpoints"})
        for hidden in (first, "Private", "Monday", "worker-only"):
            self.assertNotIn(hidden, json.dumps(report))
        changes = self.request(f"changes?scope={SCOPE}&name=before&limit=1")
        self.assertEqual(report["changes"], changes)
        self.assertEqual(changes["counts"], dict(added=1, revised=1, edited=0, unavailable=0))
        self.assertEqual(changes["next_offset"], 1)
        rest = self.request(f"changes?scope={SCOPE}&name=before&limit=1&offset=1")
        self.assertFalse(rest["more"])
        self.assertEqual({row["id"] for row in changes["items"] + rest["items"]}, {second, pinned})
        self.request(f"changes?scope={SCOPE}&name=worker-only", status=400)
        self.request(f"resume?scope={SCOPE}&client=worker", status=400)
        self.request("checkpoints", dict(mark, client="worker"), status=400)
        self.request("checkpoints?client=worker", mark, status=400)
        self.assertEqual(self.store._conn.total_changes, writes)
        self.assertEqual(self.request("checkpoints", dict(mark, operation="drop")), {"removed": True})
        self.assertFalse(self.request(f"resume?scope={SCOPE}")["checkpoints"])
        self.assertEqual(private.checkpoints()["checkpoints"][0]["name"], "worker-only")

    def test_empty_checkpoint_scope_remains_reachable_after_purge(self):
        mid = self.add("Temporary trip")
        self.store.project(SCOPE).checkpoint("before")
        clients.grant(self.store, "lead", "private", write=True)
        self.store.project("private", client="lead").checkpoint("private")
        self.store.forget(mid, hard=True)
        self.assertEqual(self.request("scopes"), [{"scope": SCOPE, "n": 0}])
        self.assertEqual(self.request(f"changes?scope={SCOPE}&name=before")["counts"]["unavailable"], 1)
        self.store.project(SCOPE).drop_checkpoint("before")
        self.assertEqual(self.request("scopes"), [])

    def test_expect_new_cannot_silently_infer_a_replacement(self):
        mid = self.add("Atlas uses port 3300.")
        body = {"scope": SCOPE, "content": "Atlas uses port 3400.", "expect_new": True}
        self.request("memories", body, status=409)
        self.request("memories", dict(body, content="Atlas uses port 3300.", pinned=True), status=409)
        self.assertFalse(self.store.get(mid).pinned)
        self.assertFalse(self.store.get(mid).retired)
        self.assertEqual(self.store.stats()["total"], 1)
        self.assertEqual(self.request("memories", dict(body, key="other"))["status"], "created")

    def test_conditional_edit_cannot_replace_a_competing_import(self):
        mid = self.add("Atlas uses one ticket machine.", key="machines")
        revision = self.store.get(mid).revision
        self.store.import_([{"id": "peer", "content": "Atlas uses three ticket machines.",
                             "scope": SCOPE, "key": "machines", "created_at": self.now}])
        edit = {"content": "Atlas uses two ticket machines.", "expected_revision": revision}
        self.request("memories/" + mid, edit, status=409)
        self.assertFalse(self.store.get(mid).retired)
        self.assertFalse(self.store.get("peer").retired)
        self.assertEqual(self.store.stats()["total"], 2)

    def test_conditional_create_uses_a_resumable_scope(self):
        body = dict(content="Atlas departure", scope="project/Field Guide", expect_new=True)
        self.request("memories", body, status=400)
        self.assertEqual(self.store.stats()["total"], 0)
        self.assertEqual(self.request("memories", dict(body, expect_new=False))["status"], "created")
        self.assertEqual(self.request("scopes"), [{"scope": body["scope"], "n": 1, "resumable": False}])
        rows = self.request("memories?scope=project/Field%20Guide")
        self.assertEqual([m["content"] for m in rows], [body["content"]])

    def test_keep_cannot_undo_another_persons_dismissal(self):
        a = self.add("The ferry terminal has a green ticket booth by the entrance.")
        b = self.add("The ferry terminal has a blue ticket booth by the entrance.")
        body = dict(keep=a, other=b, expected_keep_revision=self.store.get(a).revision,
                    expected_other_revision=self.store.get(b).revision)
        self.request("conflicts/dismiss", {"keep": b, "other": a})
        self.request("conflicts/keep", body, status=409)
        self.assertFalse(self.store.get(b).retired)

    def test_resume_and_headers_share_one_read_snapshot(self):
        self.add("Original plan")
        project = self.store.project(SCOPE)
        project.checkpoint("initial")
        original = Project.resume
        with MemoryStore(self.store.path, embedder=None, reranker=None) as other:
            def change_after_resume(instance, **options):
                result = original(instance, **options)
                other.project(SCOPE).drop_checkpoint("initial")
                return result

            with patch.object(Project, "resume", change_after_resume):
                result = self.request(f"resume?scope={SCOPE}&since=initial")
        self.assertEqual(result["checkpoints"], [result["changes"]["checkpoint"]])
        self.assertEqual(project.checkpoints()["checkpoints"], [])

    def test_ask_exact_scope_or_all_active_without_profile_shadowing(self):
        self.assertEqual(self.request("ask?q=Atlas")["status"], "no_match")
        local = self.add("Atlas departs Tuesday", key="trip")
        shared = self.add("Atlas uses the shared schedule", scope="user", key="trip")
        profile = self.add("Atlas has a personal route", scope="hermes/orchid/user", key="trip")
        parent = self.add("Atlas also travels north", scope="project", key="trip")
        self.add("Atlas ends here", scope="global", ttl_days=1)
        self.now += 86400
        writes = self.store._conn.total_changes
        result = self.request(f"ask?q=Atlas&scope={SCOPE}&budget=500&limit=1")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["budget_tokens"], 500)
        self.assertEqual([r["id"] for r in result["items"]], [local])
        for path in ("ask?q=Atlas", "ask?q=Atlas&scope="):
            self.assertEqual({r["id"] for r in self.request(path)["items"]}, {local, shared, profile, parent})
        self.assertEqual(self.store._conn.total_changes, writes)
        for path in ("ask?q=Atlas&budget=0", "ask?q=Atlas&limit=11", "ask?q=Atlas&client=",
                     "ask?q=Atlas&scope=&scope=user", "resume", f"resume?scope={SCOPE}&limit=9",
                     f"changes?scope={SCOPE}&offset=-1", f"resume?scope={SCOPE}&client_id=worker"):
            self.request(path, status=400)

    def test_restore_is_a_new_version_and_requires_the_current_preview(self):
        old = self.add("The launch is Friday", key="launch")
        current = self.add("The launch is Sunday", key="launch")
        request = dict(scope=SCOPE, operation="preview", id=old)
        preview = self.request("restore", request)
        self.assertEqual((preview["source"]["id"], preview["current"]["id"]), (old, current))
        apply = dict(request, operation="apply", token=preview["token"])
        self.store.update(current, pinned=True)
        writes = self.store._conn.total_changes
        self.request("restore", apply, status=409)
        self.request("restore", dict(request, operation="apply"), status=400)
        self.request("restore", dict(request, scope="project"), status=400)
        self.request("restore", dict(apply, client="worker"), status=400)
        self.assertEqual(self.store._conn.total_changes, writes)
        apply["token"] = self.request("restore", request)["token"]
        result = self.request("restore", apply)
        self.assertNotIn(result["id"], (old, current))
        restored = self.store.get(result["id"])
        self.assertEqual((restored.content, restored.pinned, restored.meta["trust"]), ("The launch is Friday", True, "human"))
        self.assertNotIn("client", restored.meta)
        self.assertEqual([m.id for m in self.store.history(old)], [old, current, restored.id])
        self.request("restore", apply, status=409)
        apply["token"] = self.request("restore", request)["token"]
        self.store.forget(restored.id)
        writes = self.store._conn.total_changes
        self.request("restore", apply, status=409)
        self.assertEqual(self.store._conn.total_changes, writes)

    def test_stale_pin_edit_and_forget_write_nothing(self):
        mid = self.add("The Atlas release ships in June")
        path = f"memories/{mid}"
        before = self.request(path)["memory"]
        self.assertEqual(before["revision"], self.store.get(mid).revision)
        self.request(path + "/pin", {"expected_revision": before["revision"], "pinned": True})
        writes = self.store._conn.total_changes
        for suffix, change in [("/pin", {"pinned": False}), ("", {"tags": ["tag"]}),
                               ("", {"content": "The date changed"}), ("/forget", {})]:
            self.request(path + suffix, dict(change, expected_revision=before["revision"]), status=409)
        self.request(path + "/forget", b"[]", status=400)
        self.assertEqual(self.store._conn.total_changes, writes)
        hit, = self.request(f"recall?q=Atlas&scope={SCOPE}")
        self.assertEqual((hit["status"], hit["revision"]), ("current", self.store.get(mid).revision))
        changed = self.request(path, {"content": "The release ships in July", "expected_revision": hit["revision"]})
        detail = self.request("memories/" + changed["id"])
        older, newer = detail["history"]
        self.assertEqual((older["status"], newer["status"]), ("superseded", "current"))
        self.assertEqual(older["revision"], self.store.get(mid).revision)
        self.assertEqual(detail["receipt"]["status"], "current")
        self.request("memories/" + newer["id"] + "/forget", {"expected_revision": newer["revision"]})
        self.assertEqual(self.request("memories/" + newer["id"])["memory"]["status"], "forgotten")

    def test_create_if_key_free_is_atomic_and_exact(self):
        create = dict(scope=SCOPE, content="Use the train", key="trip", expect_new=True)
        self.add("Other schedule", key="trip", scope="project")
        self.add("Old schedule", key="trip", ttl_days=1)
        self.now += 86400

        def attempt(_):
            with closing(HTTPConnection(*self.server.server_address, timeout=10)) as conn:
                conn.request("POST", "/api/memories", json.dumps(create),
                             {"Authorization": "Bearer owner", "Content-Type": "application/json"})
                response = conn.getresponse()
                response.read()
                return response.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [200, 409])
        writes = self.store._conn.total_changes
        self.request("memories", dict(create, scope="/" + SCOPE + "/", content="Use the ferry"), status=409)
        self.request("memories", dict(create, expect_new="yes"), status=400)
        self.assertEqual(self.store._conn.total_changes, writes)
        self.assertEqual(self.request("memories", dict(create, expect_new=False, content="Use the ferry"))["status"],
                         "superseded")

    def test_expiry_and_decision_support_on_every_read_surface(self):
        permit = self.add("Temporary travel permit", ttl_days=1)
        decision = self.add("Atlas departs Tuesday", kind="decision")
        proposal = self.add("Pending suggestion", kind="candidate", ttl_days=2)
        with self.store.transaction() as conn:
            _execute_schema(conn, handoff.SCHEMA + decisions.SCHEMA)
            decisions.record(self.store, SCOPE, decision, [[{"source_id": permit}]])
        self.now += 86400
        writes = self.store._conn.total_changes
        expected = {permit: "expired", decision: "needs_recheck", proposal: "candidate"}
        for rows in (self.request("memories"), self.request("timeline")["events"]):
            self.assertEqual({r["id"]: r["status"] for r in rows}, expected)
            for r in rows:
                self.assertEqual(r["revision"], self.store.get(r["id"]).revision)
        active = self.request("memories?active=1&page=1")
        self.assertEqual({r["id"] for r in active["items"]}, {decision, proposal})
        self.assertEqual(active["total"], 2)
        for mid, status in expected.items():
            detail = self.request("memories/" + mid)
            self.assertEqual(detail["memory"]["status"], status)
            self.assertEqual(detail["receipt"]["status"], status)
        self.request("memories/" + permit + "/pin", {"expected_revision": self.store.get(permit).revision}, status=409)
        self.assertEqual(writes, self.store._conn.total_changes)

    def test_detail_window_links_older_and_newer_versions_without_walking_the_whole_path(self):
        self.store.import_([dict(id=f"r{i}", created_at=i + 1, scope=SCOPE, content=f"Station {i}",
                                 superseded_by=f"r{i + 1}" if i < 299 else None) for i in range(300)])
        path = "memories/r184?window="
        for bad in ("0", "-1", "51", "one"):
            self.request(path + bad, status=400)
        queries = []
        self.store._conn.set_trace_callback(queries.append)
        try:
            detail = self.request(path + "2")
        finally:
            self.store._conn.set_trace_callback(None)
        self.assertLess(sum("FROM memories " in stmt for stmt in queries), 30)
        self.assertEqual(detail["memory"]["id"], "r184")
        self.assertEqual([r["id"] for r in detail["history"]], [f"r{i}" for i in range(182, 187)])
        self.assertEqual(detail["older_id"], "r181")
        self.assertEqual(detail["newer_id"], "r187")
        oldest = self.request("memories/r0?window=3")
        self.assertIsNone(oldest["older_id"])
        self.assertEqual(oldest["newer_id"], "r4")
        latest = self.request("memories/r299?window=10")
        self.assertIsNone(latest["newer_id"])
        self.assertEqual(latest["older_id"], "r288")
        self.assertEqual(len(self.request("memories/r299")["history"]), 300)

    def test_merge_keeps_the_visible_path_when_the_newest_input_is_hidden(self):
        for key, hidden in (("elsewhere", {"scope": "project/cove"}), ("gone", {"deleted_at": 35})):
            with self.subTest(key=key):
                self.store.import_([
                    dict(id=key, content="Kept", scope=SCOPE, created_at=40),
                    dict(id=key + "1", content="Earlier", scope=SCOPE, created_at=30, superseded_by=key),
                    {"id": key + "2", "content": "Other", "scope": SCOPE, "created_at": 31,
                     "superseded_by": key, **hidden},
                ])
                detail = self.request(f"memories/{key}?window=1")
                self.assertEqual([row["id"] for row in detail["history"]], [key])
                self.assertEqual(detail["memory"]["parent_count"], 1)
                self.assertIsNone(detail["older_id"])
                visible = self.request(f"predecessors?id={key}")
                self.assertEqual([row["id"] for row in visible["items"]], [key + "1"])
                self.assertNotIn("diff_html", self.request(f"memories/{key}1")["history"][-1])
                self.store.forget(key + "1")
                merged, = self.request(f"memories/{key}")["history"]
                self.assertEqual(merged["parent_count"], 0)

    def test_merged_history_offers_each_path_without_diffing_sibling_records(self):
        head = self.add("Collect tickets on board.")
        left = self.add("Tickets are available from the kiosk.")
        first = self.add("Use a printed ticket.")
        right = self.store.update(first, "Use an electronic ticket.").id
        self.store.resolve_conflict(head, left)
        self.store.resolve_conflict(head, right)
        next_id = self.store.update(head, "Show your ticket on board.").id
        writes = self.store._conn.total_changes
        detail = self.request("memories/" + next_id)
        merged, current = detail["history"]
        self.assertEqual((merged["id"], merged["parent_count"]), (head, 2))
        self.assertNotIn("diff_html", merged)
        self.assertIn("diff_html", current)
        path = f"predecessors?id={head}&limit=1"
        self.request(path, status=401, headers={"Authorization": ""})
        for invalid in ("&offset=-1", "&limit_other=2", "&id=unknown", "&client=reader"):
            self.request(path + invalid, status=400)
        self.request(f"predecessors?id={head}&scope=project/private", status=404)
        one = self.request(path)
        two = self.request(path + "&offset=1")
        self.assertEqual((one["total"], one["more"], one["next_offset"]), (2, True, 1))
        self.assertEqual((two["more"], two["next_offset"]), (False, None))
        self.assertEqual({row["id"] for row in one["items"] + two["items"]}, {left, right})
        self.assertTrue(all(row["status"] == "superseded" for row in one["items"] + two["items"]))
        earlier = self.request("memories/" + right)["history"]
        self.assertEqual([row["id"] for row in earlier], [first, right, head, next_id])
        self.assertNotIn("diff_html", earlier[2])
        self.assertEqual(self.store._conn.total_changes, writes)

    def test_history_diff_compares_only_lesson_summaries(self):
        lesson = {"trigger": "Hidden trigger", "steps": ["Hidden step"]}
        old = self.add("Original <daily> plan", kind="lesson", meta={"lesson": lesson})
        self.store.update(old, "Current <daily> plan")
        self.assertIn("Hidden step", self.store.get(old).content)
        previous, current = self.request("memories/" + old)["history"]
        self.assertEqual(previous["content"], "Original <daily> plan")
        self.assertEqual(current["content"], "Current <daily> plan")
        self.assertEqual(current["diff_html"], "<del>Original</del> <ins>Current</ins> &lt;daily&gt; plan")

    def test_browse_and_timeline_filter_before_stable_paging(self):
        self.add("Amber outside", scope="project", pinned=True)
        self.add("Amber wrong kind", kind="decision", pinned=True)
        self.add("Wrong name", pinned=True)
        old = self.add("Amber retired", key="slot")
        first = self.add("Amber active", key="slot")
        second = self.add("Second value", key="amber.key")
        third = self.add("Amber 100% match", key="third")
        for route in ("memories", "timeline"):
            path = f"{route}?page=1&scope={SCOPE}&kind=fact&q=AMBER&active=1&limit=2"
            page = self.request(path)
            self.assertEqual((page["total"], page["more"], page["next_offset"]), (3, True, 2))
            rest = self.request(path + "&offset=2")
            self.assertEqual((rest["total"], rest["more"], rest["next_offset"]), (3, False, None))
            self.assertEqual([r["id"] for r in page["items"] + rest["items"]], sorted([first, second, third], reverse=True))
            self.assertEqual(self.request(path), page)
            self.request(path + "&offset=-1", status=400)
        self.assertEqual(self.request(f"memories?q={old}")[0]["status"], "superseded")
        self.assertEqual([r["id"] for r in self.request("memories?q=%25")], [third])
        self.assertEqual(self.request("memories?page=1&offset=999")["items"], [])

    def test_review_kind_scope_and_search_precede_limit(self):
        fields = {"candidate_kind": "preference"}
        self.add("Cedar tea outside", scope="other", kind="candidate", meta=fields)
        self.add("Cedar tea fact", kind="candidate", meta={"candidate_kind": "fact"})
        self.add("Other preference", kind="candidate", meta=fields)
        first = self.add("Cedar tea for breakfast", kind="candidate", meta=fields)
        last = self.add("Cedar tea at lunch", kind="candidate", meta=fields)
        path = f"review?scope={SCOPE}&q=CEDAR&kind=preference&limit=1"
        page = self.request(path + "&page=1")
        self.assertEqual((page["total"], page["next_offset"], page["items"][0]["id"]), (2, 1, first))
        self.assertEqual(self.request(path + "&offset=1")[0]["id"], last)

    def test_conflict_search_reaches_beyond_two_thousand_ranked_pairs(self):
        self.store.import_([dict(id=f"r{i}", scope=SCOPE, content=f"Atlas deployment server build {i}",
                                 created_at=self.now - i) for i in range(70)])
        target = self.add("Atlas deployment server target", kind="decision")
        self.add("Atlas deployment server target", scope="other", kind="decision")
        self.add("Atlas deployment server build 2", scope="other")
        path = f"conflicts?page=1&scope={SCOPE}&limit=1"
        first = self.request(path)
        self.assertEqual(first["total"], 70 * 71 // 2)
        self.assertNotIn(target, json.dumps(first))
        page = self.request(path + "&q=TARGET&kind=decision&offset=69")
        self.assertEqual((page["total"], page["more"], page["next_offset"]), (70, False, None))
        pair, = page["items"]
        self.assertEqual({pair["newer"]["id"], pair["older"]["id"]}, {target, "r69"})
        self.assertEqual(pair, self.request(path + "&offset=2484")["items"][0])
        self.assertEqual(self.request(path + "&q=TARGET&kind=fact")["total"], 0)

    def test_ask_cannot_retire_a_citation_after_the_pair_becomes_ineligible(self):
        for change in ("expired permit", "hidden source", "link removed", "different attribution"):
            with self.subTest(change=change):
                scope = "project/" + change.split()[0]
                permit = self.add("Temporary approval", scope, ttl_days=1)
                a = self.add("The ferry terminal has a blue ticket booth by the entrance.", scope)
                b = self.add("The ferry terminal has a green ticket booth by the entrance.", scope,
                             kind="decision", meta={"conflicts_with": [a]})
                with self.store.transaction() as conn:
                    _execute_schema(conn, handoff.SCHEMA + decisions.SCHEMA)
                    decisions.record(self.store, scope, b, [[{"source_id": permit}]])
                path = f"ask?q=ticket+booth&scope={scope}"
                pair, = self.request(path)["conflicts"]
                body = dict(keep=b, other=a, expected_keep_revision=self.store.get(b).revision,
                            expected_other_revision=self.store.get(a).revision, ask_token=pair["ask_token"])
                if change == "expired permit":
                    self.now += 86400
                elif change == "link removed":
                    self.store.update(b, meta={"conflicts_with": []})
                else:
                    self.store.update(b, source="hermes:auto-extract" if change == "hidden source" else "field guide")
                self.assertEqual(self.store.get(b).revision, body["expected_keep_revision"])
                if change != "different attribution":
                    self.assertEqual(self.request(path)["conflicts"], [])
                writes = self.store._conn.total_changes
                for action in ("keep", "dismiss"):
                    self.request("conflicts/" + action, body, status=409)
                self.assertEqual(self.store._conn.total_changes, writes)
                self.assertFalse(self.store.get(a).retired)
                self.assertFalse(self.store.conflict_dismissed(a, b))

    def test_kept_pairs_are_searchable_and_reopen_only_after_a_fresh_review(self):
        a = self.add("Atlas deployment uses PostgreSQL in production")
        b = self.add("Atlas deployment uses SQLite in production")
        other = self.add("Private note", scope="elsewhere")
        self.store.dismiss_conflict(other, self.add("Other detail", scope="elsewhere"))
        path = f"conflicts?page=1&scope={SCOPE}&state=kept"
        self.request("conflicts?state=unknown", status=400)
        self.assertEqual(self.request(path)["total"], 0)
        self.request("conflicts/dismiss", {"keep": a, "other": b})
        pair, = self.request(path + "&q=postgreSQL")["items"]
        self.assertEqual({pair["newer"]["id"], pair["older"]["id"]}, {a, b})
        self.assertEqual(self.request(path + "&kind=decision")["items"], [])
        self.assertEqual(self.request(path + "&offset=1")["items"], [])
        self.assertEqual(pair["dismissed_at"], self.now)
        self.assertNotIn("similarity", pair)
        self.assertEqual(self.request("conflicts?state=open"), [])

        body = {"a": b, "b": a, "token": pair["token"]}
        reopen = "conflicts/reopen"
        self.request(reopen, body, status=401, headers={"Authorization": ""})
        self.request(reopen + "?scope=elsewhere", body, status=400)
        for invalid in ({"a": a, "b": b}, {**body, "client": "other"}, {**body, "token": 5}):
            self.request(reopen, invalid, status=400)
        self.store.update(a, pinned=True)
        self.request(reopen, body, status=409)
        body["token"] = self.request(path)["items"][0]["token"]
        self.assertEqual(self.request(reopen, body), {"reopened": True})
        self.request(reopen, body, status=409)
        self.assertEqual(self.request(path)["total"], 0)
        self.assertEqual(len(self.request(f"conflicts?scope={SCOPE}")), 1)
        self.assertEqual(len(self.request("conflicts?state=kept")), 1)

    def test_conflict_actions_recheck_both_revisions_before_writing(self):
        self.add("Atlas deployment uses PostgreSQL in production")
        self.add("Atlas deployment uses SQLite in production")
        pair, = self.request("conflicts")
        keep, other = pair["newer"], pair["older"]
        body = dict(keep=keep["id"], other=other["id"], expected_keep_revision=keep["revision"],
                    expected_other_revision=other["revision"])
        for row, field in ((keep, "expected_keep_revision"), (other, "expected_other_revision")):
            self.store.update(row["id"], pinned=True)
            writes = self.store._conn.total_changes
            for action in ("keep", "dismiss"):
                self.request("conflicts/" + action, body, status=409)
            self.assertEqual(self.store._conn.total_changes, writes)
            body[field] = self.store.get(row["id"]).revision
        self.assertEqual(self.request("conflicts/dismiss", body), {"dismissed": True})
        self.assertEqual(self.request("conflicts?page=1")["total"], 0)


class StudioSessionsTests(unittest.TestCase):
    """The Sessions page reads and indexes past Claude Code/Codex transcripts (invented data)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        (self.home / ".claude/projects/-work-ferry-guide").mkdir(parents=True)
        self.store = MemoryStore(Path(tmp.name) / "studio.db", embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store, "owner"))
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, *, status=200, headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request("GET" if body is None else "POST", "/api/" + path, data,
                         {"Authorization": "Bearer owner", "Content-Type": "application/json",
                          **(headers or {})})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, (path, result))
            return result
        finally:
            conn.close()

    def index(self):
        with patch("pathlib.Path.home", return_value=self.home):
            return self.request("sessions/index", {})

    def test_nav_and_escaping_are_served(self):
        conn = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            conn.request("GET", "/")
            body = conn.getresponse().read().decode()
        finally:
            conn.close()
        self.assertIn('data-view="sessions"', body)          # nav item
        self.assertIn('sessions: "Past <em>sessions</em>"', body)
        self.assertIn("esc(m.text)", body)                    # session text is always escaped
        self.assertIn("esc(h.snippet)", body)
        self.assertIn("esc(s.title", body)
        self.assertIn("${ref}#${focus}", body)                # the thread ref keeps the hit's seq
        self.assertIn('copyButton("Copy ref", fullRef)', body)

    def test_sessions_endpoints_match_python_api(self):
        from teresis import sessions
        self.assertEqual(self.request("sessions"), {"installed": False, "sessions": [], "hits": []})
        sessions.record(self.store, harness="codex", session_id="c1", path="demo/c1",
                        project="/work/ferry-guide",
                        messages=[{"role": "user", "at": 1_700_000_000.0,
                                   "text": "Which glyph marks the ferry index?"},
                                  {"role": "assistant", "at": 1_700_000_100.0,
                                   "text": "The ferry index uses the heron glyph."}])
        recent = self.request("sessions")
        self.assertEqual(recent["sessions"], sessions.recent(self.store))
        hits = self.request("sessions?q=heron+glyph")
        self.assertEqual(hits["hits"], sessions.search(self.store, "heron glyph"))
        ref = hits["hits"][0]["ref"]
        data = self.request("sessions?ref=" + ref.replace("#", "%23"))
        for key in ("session", "messages", "more_before", "more_after"):
            self.assertEqual(data[key], sessions.show(self.store, ref)[key])
        self.assertEqual(self.request("sessions?q=nosuchword")["hits"], [])
        seen = {}
        real_show = sessions.show

        def spy(store, ref, **kw):
            seen.update(kw)
            return real_show(store, ref, **kw)

        with patch("teresis.sessions.show", spy):
            self.request("sessions?ref=session://codex/c1&before=99999&after=-5")
        self.assertEqual(seen, {"before": 5000, "after": 0})  # window params clamp to 0..5000
        self.request("sessions?bogus=1", status=400)
        self.request("sessions?ref=session://codex/missing", status=400)

    def test_sessions_thread_ref_opens_at_the_hit(self):
        from teresis import sessions
        sessions.record(self.store, harness="codex", session_id="long", path="demo/long",
                        project="/work/ferry-guide",
                        messages=[{"role": "assistant", "at": 1_700_000_000.0 + i * 60,
                                   "text": f"turn {i} of the pier survey"} for i in range(12)])
        data = self.request("sessions?ref=session://codex/long%2310&before=2&after=2")
        self.assertEqual([m["seq"] for m in data["messages"]], [8, 9, 10, 11])

    def test_untrusted_session_text_stays_text(self):
        from teresis import sessions
        payload = '<script>alert(1)</script> and <img src=x onerror=alert(2)>'
        sessions.record(self.store, harness="claude-code", session_id="evil", path="demo/evil",
                        project="/work/ferry-guide",
                        messages=[{"role": "user", "at": 1_700_000_000.0, "text": payload}])
        data = self.request("sessions?ref=session://claude-code/evil")
        self.assertEqual(data["messages"][0]["text"], payload)  # verbatim in JSON; escaped at render

    def test_index_endpoint_is_protected(self):
        self.request("sessions/index", {}, status=401, headers={"Authorization": ""})
        self.request("sessions/index?x=1", {}, status=400)
        self.request("sessions/index", {"only": "codex"}, status=400)
        # demo mode never indexes the real home
        demo = ThreadingHTTPServer(("127.0.0.1", 0),
                                   make_handler(self.store, "owner", demo=True))
        self.addCleanup(demo.server_close)
        threading.Thread(target=demo.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(demo.shutdown)
        conn = HTTPConnection(*demo.server_address, timeout=10)
        try:
            conn.request("POST", "/api/sessions/index", b"{}",
                         {"Authorization": "Bearer owner", "Content-Type": "application/json"})
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            self.assertIn("practice", json.loads(response.read())["error"])
        finally:
            conn.close()

    def test_index_syncs_the_real_home(self):
        transcript = self.home / ".claude/projects/-work-ferry-guide/s1.jsonl"
        transcript.write_text(json.dumps(
            {"type": "user", "sessionId": "c-ui-1", "cwd": "/work/ferry-guide",
             "timestamp": "2026-01-10T09:00:00Z",
             "message": {"content": "Sketch the puffin colophon"}}) + "\n")
        res = self.index()
        self.assertEqual(res["harnesses"]["claude-code"]["messages_added"], 1)
        self.assertTrue(self.request("sessions?q=puffin")["hits"])
