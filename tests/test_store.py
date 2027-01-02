import io
import json
import multiprocessing as mp
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from teresis import MemoryStore, scope_chain
from teresis.mcp import Server
from teresis.store import DAY


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _writer(path, n, tag):
    s = MemoryStore(path, embedder=None)
    for i in range(n):
        s.remember(f"process {tag} wrote fact number {i} about topic{i}", scope=f"p/{tag}")
    s.close()


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "m.db"
        self.clock = Clock()
        self.s = MemoryStore(self.path, embedder=None, clock=self.clock)
        self.addCleanup(self.s.close)


class StoreTests(_StoreCase):
    def test_recall_treats_tag_punctuation_literally(self):
        target = self.s.remember("Run the billing report.", tags=["Team_A", "50%"])
        self.s.remember("Send the billing summary.", tags=["TeamXA", "500"])
        self.s.remember("Review the billing calendar.", tags=["team", "a", "x50%"])
        for query in ("", "billing"):
            for tags in (["TEAM_A"], ["50%"], ["Team_A", "50%"]):
                with self.subTest(query=query, tags=tags):
                    self.assertEqual([m.id for m in self.s.recall(query, tags=tags)], [target.id])
            self.assertEqual(self.s.recall(query, tags=["%"]), [])

    def test_tag_spelling_is_shared_by_writes_edits_and_filters(self):
        row = self.s.remember("Quarterly sales totals", tags=[" East Coast ", "east-coast"])
        self.assertEqual(self.s.get(row.id).tags, ["east-coast"])
        self.assertEqual([r.id for r in self.s.recall("", tags=["East Coast"])], [row.id])
        self.s.update(row.id, tags=[" West Coast ", "west-coast", "WEST COAST"])
        self.assertEqual(self.s.get(row.id).tags, ["West-Coast"])
        self.assertEqual([r.id for r in self.s.recall("", tags=["west coast"])], [row.id])
        self.assertEqual(self.s.recall("", tags=["East Coast"]), [])

    def test_edited_unicode_tags_match_after_reopening(self):
        row = self.s.remember("Visit the pinball museum", tags=["KÖLN"])
        self.assertEqual([m.id for m in self.s.recall("pinball", tags=["köln"])], [row.id])
        self.s.update(row.id, tags=["MÜNCHEN", "City Trip"])
        for read_only in (False, True):
            with MemoryStore(self.path, read_only=read_only, embedder=None) as reader:
                self.assertEqual(reader.get(row.id).tags, ["MÜNCHEN", "City-Trip"])
                for query in ("", "pinball"):
                    hits = reader.recall(query, tags=["München", "city trip"], touch=False)
                    self.assertEqual([m.id for m in hits], [row.id])
                    self.assertEqual(reader.recall(query, tags=["KÖLN"], touch=False), [])

    def test_backfill_keeps_completed_batches_and_retries_short_batch(self):
        class Embedder:
            name = "synthetic"
            batches = iter(([[1, 0], [1, 0]], [[1, 0]]))

            def embed(self, texts):
                return next(self.batches)

        with MemoryStore(":memory:", embedder=None, reranker=None) as store:
            for index in range(4):
                store.remember(f"Fixture number {index}", key=f"fixture-{index}")
            store.embedder = Embedder()
            with self.assertRaisesRegex(ValueError, "expected 2, got 1"):
                store.embed_missing(batch=2)
            self.assertEqual(store.stats()["vectors"], 2)
            store.embedder.batches = iter(([[1, 0], [1, 0]],))
            self.assertEqual(store.embed_missing(batch=2), 2)
            self.assertEqual(store.stats()["vectors"], 4)

    def test_scope_chain(self):
        self.assertEqual(scope_chain("project/a/agent"), ["project/a/agent", "project/a", "project", "global"])
        self.assertEqual(scope_chain("global"), ["global"])

    def test_update_preserves_absolute_expiry(self):
        original = self.s.remember('Temporary lantern is blue', scope='p', ttl_days=1)
        expiry = self.s.get(original.id).expires_at
        self.clock.t += 100
        revised = self.s.update(original.id, 'Temporary lantern is red')
        self.assertEqual(self.s.get(revised.id).expires_at, expiry)
        self.clock.t = expiry + 1
        self.assertEqual(self.s.recall('lantern', scope='p'), [])

    def test_update_can_explicitly_change_or_clear_expiry(self):
        a = self.s.remember('Temporary harbor is blue', ttl_days=1)
        b = self.s.update(a.id, 'Temporary harbor is red', expires_at=self.clock.t + 50)
        self.assertEqual(self.s.get(b.id).expires_at, self.clock.t + 50)
        c = self.s.update(b.id, 'Temporary harbor is green', expires_at=None)
        self.assertIsNone(self.s.get(c.id).expires_at)

    def test_remember_and_recall(self):
        r = self.s.remember("The API gateway retries failed requests three times", scope="project/x")
        self.assertEqual(r.status, "created")
        hits = self.s.recall("gateway retry", scope="project/x")
        self.assertEqual(hits[0].id, r.id)

    def test_exact_duplicate_reinforces(self):
        a = self.s.remember("User likes dark mode", scope="user")
        b = self.s.remember("user likes   dark mode!", scope="user", importance=0.9)
        self.assertEqual(b.status, "duplicate")
        self.assertEqual(a.id, b.id)
        m = self.s.get(a.id)
        self.assertEqual(m.access_count, 1)
        self.assertAlmostEqual(m.importance, 0.9)
        self.assertEqual(self.s.stats()["active"], 1)

    def test_refinement_supersedes(self):
        a = self.s.remember("Staging deploys happen on Fridays", scope="p")
        b = self.s.remember("Staging deploys happen on Fridays after the QA sign-off", scope="p")
        self.assertEqual(b.status, "refined")
        self.assertEqual(b.replaced, [a.id])
        self.assertEqual([m.id for m in self.s.recall("staging deploys", scope="p")], [b.id])

    def test_key_supersession_and_history(self):
        a = self.s.remember("Editor is VS Code", scope="user", key="user.editor")
        self.clock.t += DAY
        b = self.s.remember("Editor is Neovim", scope="user", key="user.editor")
        self.assertEqual(b.status, "superseded")
        self.assertEqual(b.replaced, [a.id])
        ids = [m.id for m in self.s.recall("editor", scope="user")]
        self.assertEqual(ids, [b.id])
        self.assertEqual([m.id for m in self.s.history(b.id)], [a.id, b.id])
        self.assertEqual([m.id for m in self.s.history(scope="user", key="user.editor")], [a.id, b.id])

    def test_time_travel(self):
        t0 = self.clock.t
        a = self.s.remember("Database is MySQL", scope="p", key="db")
        self.clock.t += 10 * DAY
        b = self.s.remember("Database is PostgreSQL", scope="p", key="db")
        self.assertEqual(self.s.recall("database", scope="p", as_of=t0 + DAY)[0].id, a.id)
        self.assertEqual(self.s.recall("database", scope="p")[0].id, b.id)

    def test_scope_isolation_and_inheritance(self):
        g = self.s.remember("Never push to main directly", scope="global")
        a = self.s.remember("Service port is 4000", scope="project/a")
        b = self.s.remember("Service port is 5000", scope="project/b")
        ids = {m.id for m in self.s.recall("service port push main", scope="project/a")}
        self.assertIn(a.id, ids)
        self.assertIn(g.id, ids)
        self.assertNotIn(b.id, ids)
        ids = {m.id for m in self.s.recall("service port", scope="project/a", inherit=False)}
        self.assertEqual(ids, {a.id})

    def test_typo_tolerance(self):
        r = self.s.remember("We replicate SQLite with Litestream to S3", scope="p")
        self.s.remember("Unrelated note about lunch plans", scope="p")
        self.assertEqual(self.s.recall("litstream", scope="p")[0].id, r.id)

    def test_copied_search_terms_match_literal_and_normalized_spellings(self):
        for i, (literal, normalized) in enumerate((("ＡＰＩ", "API"), ("ｶﾌｪ", "カフェ"), ("Straße", "Strasse"))):
            scope = f"demo/{i}"
            first = self.s.remember(f"Appointment near {literal}", key="one", scope=scope)
            second = self.s.remember(f"Map for {normalized}", key="two", scope=scope)
            for indexed in (False, True):
                if indexed:
                    for n in range(24):
                        self.s.remember("Unrelated reminder", key=f"filler{n}", scope=scope)
                with self.subTest(literal=literal, indexed=indexed):
                    hits = self.s.recall(literal, scope=scope, touch=False)
                    self.assertEqual({m.id for m in hits}, {first.id, second.id})

    def test_ttl_expiry_and_maintain(self):
        self.s.remember("Temporary freeze on merges", scope="p", ttl_days=1)
        self.assertEqual(len(self.s.recall("freeze", scope="p")), 1)
        self.clock.t += 2 * DAY
        self.assertEqual(self.s.recall("freeze", scope="p"), [])
        self.assertEqual(self.s.maintain()["expired"], 1)

    def test_forget(self):
        a = self.s.remember("Remove me later", scope="p")
        self.assertEqual(self.s.forget(a.id), 1)
        self.assertEqual(self.s.recall("remove", scope="p"), [])
        self.assertIsNotNone(self.s.get(a.id).deleted_at)

    def test_update_versions(self):
        a = self.s.remember("Cache TTL is 5 minutes", scope="p")
        r = self.s.update(a.id, "Cache TTL is 15 minutes")
        self.assertEqual(self.s.get(a.id).superseded_by, r.id)
        self.s.update(r.id, importance=0.9, pinned=True)
        self.assertTrue(self.s.get(r.id).pinned)

    def test_budget_packing(self):
        for i in range(30):
            self.s.remember(f"Fact {i}: " + "word " * 40 + f"marker{i}", scope="p")
        out = self.s.recall("word", scope="p", k=100, budget_tokens=200)
        self.assertTrue(0 < len(out) < 30)

    def test_recency_breaks_ties(self):
        self.clock.t -= 100 * DAY
        old = self.s.remember("Incident: resizer crashed with OOM", scope="p", kind="event")
        self.clock.t += 99 * DAY
        new = self.s.remember("Incident: resizer crashed with OOM after upgrade", scope="p", kind="event",
                              key=None)
        hits = self.s.recall("resizer OOM incident", scope="p")
        self.assertEqual(hits[0].id, new.id)
        self.assertNotIn(old.id, [h.id for h in hits])  # refinement superseded it

    def test_context_block(self):
        self.s.remember("Never commit secrets", scope="global", pinned=True, importance=1.0)
        self.s.remember("Project uses pnpm", scope="project/a")
        block = self.s.context("project/a", query="package manager")
        self.assertIn("Never commit secrets", block)
        self.assertIn("pnpm", block)
        self.assertTrue(block.startswith("<memory"))

    def test_export_import_roundtrip(self):
        self.s.remember("A", scope="p", key="k")
        self.s.remember("B", scope="p", key="k")
        recs = list(self.s.export())
        other = MemoryStore(Path(self.dir.name) / "o.db", embedder=None)
        self.assertEqual(other.import_(recs), 2)
        self.assertEqual(other.recall("B", scope="p")[0].content, "B")
        self.assertEqual(other.stats()["superseded"], 1)
        other.close()

    def test_concurrent_processes(self):
        ctx = mp.get_context("spawn")
        procs = [ctx.Process(target=_writer, args=(str(self.path), 50, t)) for t in "abcd"]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(self.s.stats()["active"], 200)

    def test_fake_embedder_vector_channel(self):
        class Emb:
            name = "fake"

            def embed(self, texts):
                vocab = ["coffee", "drink", "gpu", "graphics"]
                return [[1.0 if w in t.lower() else 0.01 for w in vocab] for t in texts]

        s = MemoryStore(Path(self.dir.name) / "v.db", embedder=Emb())
        m = s.remember("Prefers coffee drink in the morning", scope="u")
        s.remember("Has a big gpu", scope="u")
        hits = s.recall("coffee drink", scope="u", explain=True)
        self.assertEqual(hits[0].id, m.id)
        self.assertIn("vector", hits[0].why["channels"])
        s.close()

    def test_possessive_and_contraction_tokens(self):
        m = self.s.remember("Caroline uses Neovim for Rust", scope="u")
        hits = self.s.recall("What is Caroline's editor?", scope="u")
        self.assertTrue(hits and hits[0].id == m.id)

    def test_temporal_window_boost(self):
        import datetime as dt
        t_old = dt.datetime(2023, 1, 16, 12, 0, tzinfo=dt.timezone.utc).timestamp()
        t_other = dt.datetime(2022, 10, 5, 12, 0, tzinfo=dt.timezone.utc).timestamp()
        t_now = dt.datetime(2023, 2, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp()
        clock = {"t": t_other}
        s = MemoryStore(Path(self.dir.name) / "tmp.db", embedder=None, clock=lambda: clock["t"])
        s.remember("Attended an art event at the Civic Hall", scope="u")
        clock["t"] = t_old
        m_two_weeks = s.remember("Attended an art event at the River Gallery", scope="u")
        clock["t"] = t_now
        hits = s.recall("Where was the art event two weeks ago?", scope="u", explain=True)
        self.assertEqual(hits[0].id, m_two_weeks.id)
        self.assertGreater(hits[0].why["temporal"], 1.1)
        s.close()

    def test_compound_sub_query_retrieval(self):
        for i in range(6):
            self.s.remember(f"Project Atlas milestone note {i} about database migration", scope="u")
        m_helios = self.s.remember("Project Helios launched on Tuesday", scope="u")
        hits = self.s.recall("Which started first, 'Project Atlas' or 'Project Helios'?", scope="u", k=3)
        self.assertIn(m_helios.id, [h.id for h in hits[:3]])

    def test_pluggable_reranker(self):
        class FakeReranker:
            name = "fake-ce"

            def rerank(self, query, docs):
                return [10.0 if "single parent" in d else -5.0 for d in docs]

        s = MemoryStore(Path(self.dir.name) / "rr.db", embedder=None, reranker=FakeReranker())
        s.remember("Caroline talked about relationship advice with friends", scope="u")
        m_target = s.remember("Caroline said it will be tough as a single parent", scope="u")
        hits = s.recall("Caroline relationship status", scope="u", explain=True)
        self.assertEqual(hits[0].id, m_target.id)
        self.assertIn("rerank", hits[0].why)
        s.close()


class SecretScrubTests(unittest.TestCase):
    """remember()/update() rewrite credential-looking spans to [REDACTED:<kind>] so raw
    secrets are never persisted. MCP tools are covered too: they call remember()."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.s = MemoryStore(Path(self.d.name) / "m.db", embedder=None)

    def tearDown(self):
        self.s.close()
        self.d.cleanup()

    def test_remember_redacts_provider_token(self):
        key = "sk-" + "a1" * 25
        r = self.s.remember(f"Deploy uses OPENAI_API_KEY={key} on the worker", scope="p")
        self.assertEqual(r.redacted, ["openai_key"])
        stored = self.s.get(r.id).content
        self.assertNotIn(key, stored)
        self.assertIn("[REDACTED:openai_key]", stored)
        self.assertIn("Deploy uses", stored)  # surrounding fact preserved

    def test_remember_redacts_pem_and_env_assignment(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIblah\n-----END RSA PRIVATE KEY-----"
        r = self.s.remember(f"cert is {pem} and TOKEN=abcdef0123456789abcdef", scope="p")
        stored = self.s.get(r.id).content
        self.assertNotIn("MIIblah", stored)
        self.assertNotIn("abcdef0123456789abcdef", stored)
        self.assertIn("[REDACTED:private_key]", stored)
        self.assertIn("TOKEN=[REDACTED:env_secret]", stored)
        self.assertEqual(r.redacted, ["private_key", "env_secret"])

    def test_scrub_secrets_disabled_stores_verbatim(self):
        key = "sk-" + "z9" * 25
        r = self.s.remember(f"debug fixture key {key}", scope="p", scrub_secrets=False)
        self.assertEqual(r.redacted, [])
        self.assertIn(key, self.s.get(r.id).content)

    def test_update_scrubs_new_content(self):
        a = self.s.remember("Editor is VS Code", scope="u", key="u.editor")
        token = "ghp_" + "Q7" * 20
        r = self.s.update(a.id, f"Editor token is {token}")
        stored = self.s.get(r.id).content
        self.assertNotIn(token, stored)
        self.assertIn("[REDACTED:github_token]", stored)

    def test_ordinary_dev_facts_untouched(self):
        facts = [
            "Service port is 4000",
            "The docs live at https://example.com/docs/page.html",
            "DB url is postgres://localhost:5432/appdb",
            "Clone with ssh://git@github.com/org/repo.git",
            "Released commit a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
            "Run id 9b2e4c5a-1234-5678-9abc-def012345678 finished",
            "API_KEY=your-api-key-here goes in .env",
            "TOKEN=$HOME is read from the environment",
        ]
        for f in facts:
            r = self.s.remember(f, scope="p")
            self.assertEqual(r.redacted, [], f)
            self.assertEqual(self.s.get(r.id).content, f)

    def test_mcp_remember_scrubs(self):
        srv = Server(self.s, "p")
        token = "ghp_" + "w5" * 20
        text, _ = srv.call_tool("memory_remember", {"content": f"pat is {token}"})
        self.assertIn("created", text)
        hits = self.s.recall("pat", scope="p")
        self.assertTrue(hits)
        self.assertNotIn(token, hits[0].content)


class McpTests(unittest.TestCase):
    def test_protocol_roundtrip(self):
        with tempfile.TemporaryDirectory() as d, closing(MemoryStore(Path(d) / "m.db", embedder=None)) as store:
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_remember",
                 "arguments": {"content": "Atlas uses PostgreSQL", "scope": "project/atlas", "key": "db"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "memory_recall",
                 "arguments": {"query": "atlas database", "scope": "project/atlas"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "memory_update",
                 "arguments": {"id": "nope", "content": "x"}}},
                {"jsonrpc": "2.0", "id": 6, "method": "bogus"},
            ]
            out = io.StringIO()
            Server(store).serve(io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\nnot json\n"), out)
            resps = [json.loads(line) for line in out.getvalue().splitlines()]
            by_id = {r["id"]: r for r in resps}
            self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
            self.assertCountEqual([tool["name"] for tool in by_id[2]["result"]["tools"]], [
                "memory_remember", "memory_recall", "memory_get", "memory_timeline", "memory_blocks",
                "memory_graph", "memory_context", "memory_update", "memory_forget", "memory_history",
                "memory_why", "memory_feedback", "memory_conflicts", "memory_dream", "memory_stats",
                "memory_lesson", "memory_resume", "memory_ask", "memory_check_citations",
                "memory_recall_evidence",
                "memory_sessions",
                "memory_branch",
            ])
            self.assertIn("created", by_id[3]["result"]["content"][0]["text"])
            self.assertIn("PostgreSQL", by_id[4]["result"]["content"][0]["text"])
            self.assertTrue(by_id[5]["result"]["isError"])
            self.assertEqual(by_id[6]["error"]["code"], -32601)
            self.assertEqual(by_id[None]["error"]["code"], -32700)
            self.assertEqual(len(resps), 7)  # notification got no response


class ImportValidationTests(_StoreCase):
    def base_record(self, **kw):
        rec = {"id": "imp0000000000001", "scope": "global", "kind": "fact",
               "content": "an imported fact", "created_at": 1.0, "updated_at": 1.0}
        rec.update(kw)
        return rec

    def test_bad_record_writes_nothing(self):
        bad = self.base_record(importance="</dd><script>alert(1)</script><dd>")
        with self.assertRaises(ValueError):
            self.s.import_([self.base_record(id="good000000000001"), bad])
        self.assertIsNone(self.s.get("good000000000001"))

    def test_field_type_rules(self):
        from teresis.store import _import_record

        for field, value, want in (
            ("id", 5, "non-empty"), ("scope", "", "non-empty"), ("scope", "  ", "non-empty"),
            ("content", 42, "non-empty"), ("content", None, "non-empty"),
            ("kind", 7, "non-empty"), ("key", 3, "string or null"),
            ("source", [], "string or null"), ("superseded_by", 9, "string or null"),
            ("tags", {"a": 1}, "string or a list"), ("tags", ["ok", 2], "string or a list"),
            ("meta", "{}", "object or null"),
            ("importance", "0.5", "finite"), ("importance", float("nan"), "finite"),
            ("importance", float("inf"), "finite"),
            ("access_count", True, "integer"), ("access_count", 1.5, "integer"),
            ("access_count", -1, "integer"), ("access_count", "2", "integer"),
            ("created_at", None, "finite"), ("created_at", "1.0", "finite"),
            ("created_at", float("nan"), "finite"), ("created_at", True, "finite"),
            ("expires_at", "soon", "finite"), ("updated_at", float("-inf"), "finite"),
            ("accessed_at", object(), "finite"), ("superseded_at", [], "finite"),
            ("deleted_at", "yes", "finite"),
        ):
            rec = self.base_record()
            if field == "created_at" and value is None:
                rec.pop("created_at")
            else:
                rec[field] = value
            with self.assertRaises(ValueError, msg=f"{field}={value!r}") as ctx:
                _import_record(rec)
            self.assertIn(f"import record {rec['id']!r}: {field} must be", str(ctx.exception))
            self.assertIn(want, str(ctx.exception))

    def test_normalisation_and_defaults(self):
        from teresis.store import _import_record

        rec = _import_record({"id": "x", "scope": "s", "content": "c", "created_at": 1})
        self.assertEqual(rec["kind"], "fact")
        self.assertEqual(rec["importance"], 0.5)
        self.assertEqual(rec["access_count"], 0)
        self.assertEqual(rec["created_at"], 1.0)
        rec = _import_record(self.base_record(importance=7, access_count=3,
                                              tags="a b", expires_at=10, updated_at=2))
        self.assertEqual(rec["importance"], 1.0)
        self.assertEqual(rec["access_count"], 3)
        self.assertEqual(rec["expires_at"], 10.0)
        rec = _import_record(self.base_record(tags=["a", "b"], meta={"k": 1}))
        self.assertEqual(rec["tags"], ["a", "b"])

    def test_clean_import_still_works(self):
        n = self.s.import_([self.base_record(key="k1", tags=["t"], importance=0.9,
                                             expires_at=self.clock.t + 100)])
        self.assertEqual(n, 1)
        mem = self.s.get("imp0000000000001")
        self.assertEqual(mem.importance, 0.9)


class DbFileModeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "m.db"

    def tearDown(self):
        self.dir.cleanup()

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_new_db_is_owner_only_and_so_are_wal_files(self):
        import stat
        old = os.umask(0o022)
        try:
            s = MemoryStore(self.path, embedder=None)
            s.remember("private fact")
            for p in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
                self.assertTrue(p.exists(), p)
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p)
            s.close()
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_existing_db_mode_is_not_changed(self):
        import stat
        self.path.write_bytes(b"")
        os.chmod(self.path, 0o644)
        s = MemoryStore(self.path, embedder=None)
        s.close()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)


class AsOfExpiryTests(_StoreCase):
    def test_recall_as_of_respects_expiry_at_that_time(self):
        r = self.s.remember("temporary fact", ttl_days=1)
        created = self.clock.t
        self.clock.t += DAY + 1  # now expired
        self.assertEqual(
            [m.id for m in self.s.recall("temporary", lexical_only=True, as_of=self.clock.t)], [],
            "as_of after expiry must not return the row")
        self.assertEqual(
            [m.id for m in self.s.recall("temporary", lexical_only=True, as_of=created + 1)], [r.id],
            "as_of before expiry still returns the row")

    def test_as_of_hides_only_the_expired_row(self):
        timed = self.s.remember("timed fact", ttl_days=0.5)
        keep = self.s.remember("permanent fact")
        created = self.clock.t
        self.clock.t += DAY
        ids = [m.id for m in self.s.recall("fact", lexical_only=True, as_of=self.clock.t)]
        self.assertEqual(ids, [keep.id])
        ids = [m.id for m in self.s.recall("fact", lexical_only=True, as_of=created + 1)]
        self.assertIn(timed.id, ids)
        self.assertIn(keep.id, ids)


class NonFiniteTtlTests(_StoreCase):
    def test_remember_rejects_non_finite_ttl(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaisesRegex(ValueError, "ttl_days must be a finite number", msg=repr(bad)):
                self.s.remember("ttl check", ttl_days=bad)
            with self.assertRaisesRegex(ValueError, "expires_at must be a finite number", msg=repr(bad)):
                self.s.remember("ttl check", _expires_at=bad, _expires_specified=True)
        self.assertEqual(self.s.stats()["total"], 0)

    def test_negative_finite_ttl_is_born_expired(self):
        r = self.s.remember("already gone", ttl_days=-1)
        self.assertIsNotNone(self.s.get(r.id))
        self.assertEqual(self.s.recall("already gone", lexical_only=True), [])

    def test_update_rejects_non_finite_expires_at(self):
        r = self.s.remember("expiry target")
        for bad in (float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "expires_at must be a finite number"):
                self.s.update(r.id, expires_at=bad)
            with self.assertRaisesRegex(ValueError, "expires_at must be a finite number"):
                self.s.update(r.id, "expiry target v2", expires_at=bad)


class SecretFieldRedactionTests(_StoreCase):
    secret = "sk-" + "A" * 28

    def stored_row(self, mid):
        import sqlite3
        con = sqlite3.connect(self.path)
        try:
            row = con.execute("SELECT key, tags, meta, source FROM memories WHERE id=?", [mid]).fetchone()
            fts = con.execute("SELECT f.key, f.tags FROM memories_fts f JOIN memories m ON m.rowid=f.rowid"
                              " WHERE m.id=?", [mid]).fetchone()
        finally:
            con.close()
        return row, fts

    def test_remember_redacts_key_tags_meta_source(self):
        meta = {"api_token": self.secret, "nested": {"deep": [self.secret]}, "count": 3}
        r = self.s.remember("ordinary note", key=self.secret, tags=[self.secret, "plain"],
                            meta=meta, source=self.secret)
        row, fts = self.stored_row(r.id)
        for cell in (*row, *fts):
            self.assertNotIn(self.secret, str(cell))
        self.assertIn("openai_key", r.redacted)
        mem = self.s.get(r.id)
        self.assertEqual(mem.meta["count"], 3)
        self.assertIn("[REDACTED:openai_key]", mem.meta["api_token"])
        self.assertIn("[REDACTED:openai_key]", mem.meta["nested"]["deep"][0])

    def test_remember_redacts_secret_meta_keys(self):
        r = self.s.remember("note", meta={self.secret: "value"})
        mem = self.s.get(r.id)
        self.assertNotIn(self.secret, mem.meta)
        self.assertIn({"[REDACTED:openai_key]": "value"}, [mem.meta])

    def test_non_secret_fields_round_trip(self):
        r = self.s.remember("note", key="app.port", tags=["infra", "ports"],
                            meta={"path": "/etc/app", "n": 2}, source="cli")
        mem = self.s.get(r.id)
        self.assertEqual((mem.key, mem.tags, mem.meta, mem.source),
                         ("app.port", ["infra", "ports"], {"path": "/etc/app", "n": 2}, "cli"))
        self.assertEqual(r.redacted, [])

    def test_placeholder_like_fields_left_alone(self):
        r = self.s.remember("note", key="your-api-key", tags=["example-token"],
                            meta={"token": "your-api-key"}, source="cli")
        mem = self.s.get(r.id)
        self.assertEqual((mem.key, mem.meta["token"]), ("your-api-key", "your-api-key"))
        self.assertEqual(r.redacted, [])

    def test_update_fields_path_redacts(self):
        a = self.s.remember("target", scope="p", key="app.k")
        r = self.s.update(a.id, tags=[self.secret], meta={"api": self.secret}, source=self.secret)
        row, fts = self.stored_row(a.id)
        for cell in (*row, *fts):
            self.assertNotIn(self.secret, str(cell))

    def test_import_redacts_fields(self):
        rec = {"id": "impsec0000000001", "scope": "global", "kind": "fact", "content": "ordinary",
               "key": self.secret, "tags": [self.secret], "meta": {"t": self.secret},
               "source": self.secret, "created_at": 1.0, "updated_at": 1.0}
        self.s.import_([rec])
        row, fts = self.stored_row("impsec0000000001")
        for cell in (*row, *fts):
            self.assertNotIn(self.secret, str(cell))


if __name__ == "__main__":
    unittest.main()
