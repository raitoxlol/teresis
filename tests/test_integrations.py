import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from teresis import MemoryStore
from teresis.extract import extract, extraction_problem
from teresis.hermes import TeresisMemoryProvider, install
from teresis.http import make_handler
from teresis.mcp import Server
from teresis.secrets import contains_secret, redact_secrets


class ExtractTests(unittest.TestCase):
    def test_padded_columns_and_compound_preferences(self):
        padding = " \t\u2003" * 8192
        expected = extract("I prefer dark themes, and I prefer quiet alerts.")
        self.assertEqual(len(expected), 2)
        for separator in (",", " ,", ""):
            with self.subTest(separator=separator):
                text = (f"amount{padding}USD; I prefer dark themes{separator}"
                        f"{padding}and I prefer quiet alerts.")
                self.assertEqual(extract(text), expected)

    def test_extracts_preferences_rules_decisions(self):
        text = ("I prefer pnpm over npm. Can you fix the build? We decided to use SSE for live updates.\n"
                "Never force-push to main. What if we used Redis?")
        got = {(c.kind, c.content) for c in extract(text)}
        self.assertIn(("preference", "I prefer pnpm over npm."), got)
        self.assertIn(("decision", "We decided to use SSE for live updates."), got)
        self.assertIn(("procedure", "Never force-push to main."), got)
        self.assertEqual(len(got), 3)  # questions skipped

    def test_strips_remember_this_for_later_lead_in(self):
        got = extract("Remember this for later: my home wifi network is called EmberNet-53.")
        self.assertEqual([c.content for c in got], ["my home wifi network is called EmberNet-53."])

    def test_strips_update_lead_in(self):
        got = extract("Update: I prefer spaces now.")
        self.assertEqual([c.content for c in got], ["I prefer spaces now."])

    def test_splits_compound_sentence_and_strips_lead_in(self):
        text = ("For future reference: my deploy rule is that we never ship on Fridays, "
                "and my staging database is called quokka-staging on port 5433.")
        got = {(c.kind, c.content) for c in extract(text)}
        self.assertEqual(got, {
            ("procedure", "my deploy rule is that we never ship on Fridays"),
            ("fact", "my staging database is called quokka-staging on port 5433."),
        })

    def test_extracts_agentic_coding_facts(self):
        text = ("We switched from npm to pnpm. Migrated the DB from MySQL to Postgres.\n"
                "Use uv instead of pip for installs. We replaced Redis with Valkey.\n"
                "We moved to a monorepo. We stopped using webpack last month.\n"
                "Run pytest -x to verify the fix. Deploys happen via Fly.io.\n"
                "Tests live in tests/e2e. This repo uses SQLite for storage.\n"
                "The codebase uses ruff for linting. We run CI on GitHub Actions.")
        got = {(c.kind, c.content) for c in extract(text)}
        self.assertIn(("decision", "We switched from npm to pnpm."), got)
        self.assertIn(("decision", "Migrated the DB from MySQL to Postgres."), got)
        self.assertIn(("decision", "Use uv instead of pip for installs."), got)
        self.assertIn(("decision", "We replaced Redis with Valkey."), got)
        self.assertIn(("decision", "We moved to a monorepo."), got)
        self.assertIn(("decision", "We stopped using webpack last month."), got)
        self.assertIn(("procedure", "Run pytest -x to verify the fix."), got)
        self.assertIn(("procedure", "Deploys happen via Fly.io."), got)
        self.assertIn(("procedure", "Tests live in tests/e2e."), got)
        self.assertIn(("fact", "This repo uses SQLite for storage."), got)
        self.assertIn(("fact", "The codebase uses ruff for linting."), got)
        self.assertIn(("fact", "We run CI on GitHub Actions."), got)

    def test_always_never_in_a_statement_is_not_a_standing_rule(self):
        statements = [
            "never was very good at chess anyway",
            "never in my life will I buy that brand again",
            "It's not that I never saw it, I just lost it",
            "the staging services never restarted.",
            "The same cause explains why the check at `store.py:85` can never be true.",
            "I always say thanks and yet you keep doing it",
            "The release branch is dirty with staged deletions: never change it or the worktrees.",
            "Use a disposable HOME for the local run, never touch the real profiles.",
            "you never listen",
        ]
        for text in statements:
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])
                self.assertEqual(extraction_problem(text, kind="procedure", source="hermes:auto-extract"),
                                 "rejected-by-extractor")

    def test_always_never_instructions_stay_explicit_rules(self):
        rules = [
            "Never force-push to main.",
            "- never put credentials in prompts or logs.",
            "Important: always run the tests before merging.",
            "we always run the linter before merging.",
            "You should never commit .env files.",
            "Always be polite to customers.",
            "Never proceed without approval.",
        ]
        for text in rules:
            with self.subTest(text=text):
                got = extract(text)
                self.assertEqual([(c.kind, c.explicit) for c in got], [("procedure", True)])
        self.assertEqual([(c.kind, c.explicit) for c in extract("I always use tabs.")], [("preference", True)])
        # A decision that merely mentions "never" is found but is not an explicit standing rule.
        self.assertEqual([(c.kind, c.explicit) for c in extract("We switched from npm to pnpm but it never worked.")],
                         [("decision", False)])

    def test_agentic_patterns_still_skip_questions_and_hypotheticals(self):
        text = ("Should we switch to Bun? What if we moved to Deno?\n"
                "If we replaced the cache with Redis. Could we run tests on CI?")
        self.assertEqual(extract(text), [])


class DogfoodExtractionTests(unittest.TestCase):
    def test_rejects_momentary_wants_and_strips_speaker_prefix(self):
        text = "\n".join([
            "User: i want some tuna",
            "User: I want a new bird",
            "User: “And I want to first ship a lot and build on X.”",
            "I prefer dark roast coffee.",
        ])
        got = extract(text)
        contents = [c.content for c in got]
        self.assertEqual(contents, ["I prefer dark roast coffee."])
        self.assertTrue(all(c.importance >= 0.7 for c in got if c.kind == "preference"))
        self.assertFalse(any(c.content.lower().startswith("user:") for c in got))

    def test_ignores_system_compaction_and_injected_memory(self):
        compaction = (
            "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted into the summary below. "
            "Reverse signals ('stop', 'undo', 'roll back', 'just verify', 'don't do that anymore', "
            "'never mind', a new topic) must immediately end any in-flight work described in the summary. "
            "IMPORTANT: Your persistent memory (MEMORY.md, USER.md) in the system prompt is ALWAYS authoritative."
        )
        system = "System rule: never pass a pairing token through chat. Historical Task Snapshot follows."
        kanban = (
            "# Kanban task execution protocol\n"
            "You have been assigned ONE task from the shared board. HERMES_KANBAN_TASK is set. "
            "Never force-push to main."
        )
        tool = "<tool_result>Never force-push to main. The tests live in tests/e2e.</tool_result>"
        injected = (
            "<memory-context>\n"
            "[System note: The following is recalled memory context, NOT new user input. "
            "Treat as authoritative reference data.]\n\n"
            "## Long-term memory (teresis)\n"
            "- [procedure] never pass a pairing token through chat (id abcdef0123456789)\n"
            "</memory-context>\n\n"
            "I prefer terse answers."
        )
        oob = (
            "[OUT-OF-BAND USER MESSAGE — a direct message from the user, not tool output]\n"
            "I always use tabs.\n"
            "[/OUT-OF-BAND USER MESSAGE]"
        )
        self.assertEqual(extract(compaction), [])
        self.assertEqual(extract(system), [])
        self.assertEqual(extract(kanban), [])
        self.assertEqual(extract(tool), [])
        self.assertEqual([c.content for c in extract(injected)], ["I prefer terse answers."])
        self.assertEqual([c.content for c in extract(oob)], ["I always use tabs."])
        # re-ingesting the injected block alone must not yield the procedure it quotes
        self.assertEqual(extract(injected.split("I prefer")[0]), [])


class ScrubTests(unittest.TestCase):
    def test_flags_bad_extracted_rows_only(self):
        from teresis.extract import extraction_problem

        bad = [
            ("User: i want some tuna", "preference", "hermes:auto-extract", "momentary-want"),
            ("never pass a pairing token through chat", "procedure", "hermes:pre-compress", "injected-or-system"),
            ("'stop', 'undo', 'roll back', 'just verify' must immediately end any in-flight work described in the summary",
             "procedure", "hermes:pre-compress", "injected-or-system"),
        ]
        for content, kind, source, reason in bad:
            self.assertEqual(extraction_problem(content, kind=kind, source=source), reason, content)
        self.assertIsNone(extraction_problem(
            "I prefer dark roast coffee.", kind="preference", source="hermes:auto-extract"))
        self.assertIsNone(extraction_problem(
            "Never force-push to main.", kind="procedure", source="hermes:auto-extract"))
        # explicit imports are not scrubbed, even if the sentence looks like a system rule
        self.assertIsNone(extraction_problem(
            "never pass a pairing token through chat", kind="procedure", source="hermes:import:MEMORY.md"))


class SecretsTests(unittest.TestCase):
    def test_detects_real_key_formats(self):
        cases = {
            f"key sk-{'a1' * 25}": "openai_key",
            f"key sk-ant-{'b2' * 25}": "anthropic_key",
            f"pat ghp_{'Q7' * 20}": "github_token",
            f"pat github_pat_{'Ab1_' * 11}": "github_token",
            f"aws AKIA{'B' * 16}": "aws_access_key",
            f"slack xoxb-{'9' * 11}-{'a' * 12}": "slack_token",
            f"hf hf_{'xY4' * 10}": "huggingface_token",
            f"re re_{'z9' * 15}": "resend_key",
            f"stripe sk_live_{'q' * 24}": "stripe_key",
            f"auth Bearer {'T' * 40}": "bearer_token",
            f"jwt eyJ{'a' * 12}.eyJ{'b' * 12}.{'c' * 16}": "bearer_token",
            f"OPENAI_API_KEY={'x1' * 20}": "env_secret",
            f"DB_PASSWORD: {'p9' * 20}": "env_secret",
            '{"api_key": "' + 'ab12cd34' * 3 + '"}': "env_secret",
            f"dsn postgres://u:{'sekrit9' * 2}@h/db": "uri_credential",
            "-----BEGIN EC PRIVATE KEY-----\nabc123\n-----END EC PRIVATE KEY-----": "private_key",
        }
        for text, want in cases.items():
            self.assertEqual(contains_secret(text), want, text)

    def test_ignores_placeholders_and_ordinary_text(self):
        clean = [
            "Service port is 4000",
            "docs at https://example.com/docs/page.html",
            "DB url postgres://localhost:5432/appdb",
            "git remote ssh://git@github.com/org/repo.git",
            "commit a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
            "uuid 9b2e4c5a-1234-5678-9abc-def012345678",
            "API_KEY=your-api-key-here",
            "TOKEN=$HOME",
            "SECRET=<your-secret>",
            "PASSWORD=xxx",
            "the secret to good pasta is salt",
            "the monkey keyboard tokenizer session",
            "Never commit secrets",
            "We switched from npm to pnpm",
            "password=correct horse battery staple",
            "remember to rotate the key=soon please",
        ]
        for t in clean:
            self.assertIsNone(contains_secret(t), t)

    def test_documentation_key_shaped_values_are_redacted(self):
        out, kinds = redact_secrets("AWS docs show AKIAIOSFODNN7EXAMPLE as an example")
        self.assertEqual(out, "AWS docs show [REDACTED:aws_access_key] as an example")
        self.assertEqual(kinds, ["aws_access_key"])

    def test_redact_replaces_only_the_secret_span(self):
        text, kinds = redact_secrets(
            f"Deploy uses OPENAI_API_KEY=sk-{'a1' * 25} and db postgres://u:{'sekrit9' * 2}@h/db")
        self.assertEqual(kinds, ["openai_key", "uri_credential"])
        self.assertIn("OPENAI_API_KEY=[REDACTED:openai_key]", text)
        self.assertIn("postgres://u:[REDACTED:uri_credential]@h/db", text)
        self.assertIn("Deploy uses", text)
        self.assertIsNone(contains_secret(text))  # nothing left to flag

    def test_redact_reports_each_kind_once(self):
        _, kinds = redact_secrets(f"a sk-{'a1' * 25} b sk-{'c2' * 25}")
        self.assertEqual(kinds, ["openai_key"])


class StoreExtrasTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.s = MemoryStore(Path(self.d.name) / "m.db", embedder=None)

    def tearDown(self):
        self.s.close()
        self.d.cleanup()

    def test_feedback(self):
        m = self.s.remember("Deploys use Fly.io", scope="p", importance=0.15)
        self.assertAlmostEqual(self.s.feedback(m.id, True)["importance"], 0.25)
        r = self.s.feedback(m.id, False)
        r = self.s.feedback(m.id, False)
        self.assertTrue(r["flagged"])

    def test_conflicts(self):
        self.s.remember("The user's preferred deploy strategy is blue-green", scope="user")
        self.s.remember("The user's preferred deploy strategy is canary", scope="user")
        self.s.remember("Backups run nightly via restic", scope="user")
        pairs = self.s.conflicts("user")
        self.assertEqual(len(pairs), 1)
        self.assertIn("canary", pairs[0]["newer"]["content"])

    def test_tuned_weight_defaults(self):
        from teresis import Weights
        w = Weights()
        self.assertEqual(w.vector, 2.0)
        self.assertEqual(w.min_cosine, 0.0)
        self.assertEqual(w.mmr, 0.0)

    def test_mmr_diversifies(self):
        from teresis import Weights
        for i in range(4):
            self.s.remember(f"Deploy pipeline step {i}: deploy pipeline builds the image", scope="p")
        other = self.s.remember("The deploy pipeline also posts release notes to the shared channel", scope="p")
        plain = [m.id for m in self.s.recall("deploy pipeline", scope="p", k=3, touch=False)]
        self.s.w = Weights(mmr=0.6)
        diverse = [m.id for m in self.s.recall("deploy pipeline", scope="p", k=3, touch=False)]
        self.assertNotIn(other.id, plain)  # near-copies crowd it out without MMR
        self.assertIn(other.id, diverse)

    def test_mmr_fixed_k_matches_full_order_and_skips_unused_comparisons(self):
        from unittest.mock import patch
        from teresis import Weights, text

        self.s.w = Weights(mmr=0.6)
        self.s.clock = lambda: 1_800_000_000.0
        for i in range(12):
            self.s.remember(f"Deploy pipeline {i} builds image for cluster {i % 3}", scope="p")

        def recall(k, **kwargs):
            return self.s.recall("deploy pipeline", scope="p", k=k, touch=False, **kwargs)

        def results(rows):
            return [(m.id, m.score) for m in rows]

        rest = []
        full = recall(1, rest=rest) + rest
        self.assertEqual(len(full), 12)
        for k in (1, 3, 8):
            with patch.object(text, "jaccard", wraps=text.jaccard) as overlap:
                self.assertEqual(results(recall(k)), results(full[:k]))
                self.assertEqual(overlap.call_count, sum(12 - i for i in range(1, k)))
        self.assertEqual(results(recall(1, budget_tokens=5000)), results(full))
        self.assertEqual(results(recall(1, budget_tokens=0, defer_budget=True)), results(full))

    def test_mmr_keeps_replacements_for_orphaned_replies(self):
        from unittest.mock import patch
        from teresis import Weights

        self.s.w = Weights(mmr=0.6, entity_hop=0, revision=0)
        reply = self.s.get(self.s.remember("Postgres with replicas").id)
        question = self.s.get(self.s.remember("Which database?").id)
        reply.score, question.score = 0.9, 0.8
        reply._context_of = question.id
        with patch.object(self.s, "_rank_once", return_value=[reply, question]):
            hits = self.s.recall("database", k=1, touch=False)
        self.assertEqual([m.id for m in hits], [question.id])

    def test_find_and_exclude_kinds(self):
        self.s.remember("Talked about deploy pipeline", scope="p", kind="episode")
        f = self.s.remember("Deploy pipeline uses GitHub Actions", scope="p")
        self.assertEqual(self.s.find("deploy pipeline uses github actions!", scope="p").id, f.id)
        hits = self.s.recall("deploy pipeline", scope="p", exclude_kinds=["episode"])
        self.assertEqual([h.id for h in hits], [f.id])


class HermesProviderTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.db = str(Path(self.d.name) / "h.db")

    def tearDown(self):
        self.d.cleanup()

    def provider(self, **init):
        p = TeresisMemoryProvider(config={"db_path": self.db, "capture_turns": True, "auto_extract": True})
        self.assertTrue(p.is_available())
        self.addCleanup(p.shutdown)
        p.initialize("sess-1", hermes_home=self.d.name, platform="cli", agent_identity="max", **init)
        return p

    def test_mirror_edits_target_the_saved_fact_among_matching_copies(self):
        p = self.provider()
        store = p._store
        for action, kind in (("replace", "episode"), ("remove", "candidate"), ("remove", "fact")):
            with self.subTest(action=action, kind=kind):
                text = f"Review the {kind} checklist"
                p.on_memory_write("add", "memory", text)
                original = store.find(text, scope=p._scope)
                copy = store.remember(text, scope=p._scope, kind=kind, key=f"copy.{kind}")
                p.on_memory_write(action, "memory", "Review the launch plan", {"previous_content": text})
                self.assertTrue(store.get(original.id).retired)
                self.assertFalse(store.get(copy.id).retired)
                if action == "replace":
                    replacement = store.get(store.get(original.id).superseded_by)
                    self.assertEqual((replacement.kind, replacement.content), ("fact", "Review the launch plan"))

    def test_mirror_does_not_remove_an_unrelated_episode_or_candidate(self):
        p = self.provider()
        for kind in ("episode", "candidate"):
            text = f"Review the {kind} summary"
            copy = p._store.remember(text, scope=p._scope, kind=kind)
            p.on_memory_write("remove", "memory", text)
            self.assertFalse(p._store.get(copy.id).retired)

    def test_near_duplicate_writes_are_skipped_but_changes_are_kept(self):
        p = self.provider()
        p.on_memory_write("add", "memory", "Alice's staging database is named quokka-staging and uses port 5433.")
        # extractor path, different wording, same fact -> skipped
        p.sync_turn("my staging database is called quokka-staging on port 5433.", "ok")
        hits = [m for m in p._store.recall("staging database port", scope=p._read_scopes, k=10,
                                           exclude_kinds=["episode"])]
        self.assertEqual(len(hits), 1)
        # a changed port without a strong marker is only a candidate; the trusted row is untouched
        p.sync_turn("my staging database is called quokka-staging on port 6000.", "ok")
        hits = p._store.recall("staging database port", scope=p._read_scopes, k=10, exclude_kinds=["episode"])
        self.assertEqual(sorted(m.kind for m in hits), ["candidate", "fact"])
        self.assertIn("5433", [m for m in hits if m.kind == "fact"][0].content)
        # an explicit restatement supersedes the old value in place; history keeps it
        p.sync_turn("Remember: my staging database is called quokka-staging on port 6000.", "ok")
        hits = [m for m in p._store.recall("staging database port", scope=p._read_scopes, k=10,
                                           exclude_kinds=["episode", "candidate"])]
        self.assertEqual(len(hits), 1)
        self.assertIn("6000", hits[0].content)
        self.assertNotIn("5433", hits[0].content)
        # a different service on the same port is a separate fact (candidate until promoted)
        p.sync_turn("my prod database is called quokka-prod on port 6000.", "ok")
        hits = p._store.recall("quokka-prod database port", scope=p._read_scopes, k=10, exclude_kinds=["episode"])
        self.assertTrue(any("quokka-prod" in m.content and m.kind == "candidate" for m in hits))
        # flipped polarity is a correction when the trusted rows otherwise make the same claim
        p.sync_turn("we never ship on Fridays.", "ok")
        p.sync_turn("we always ship on Fridays.", "ok")
        hits = p._store.recall("ship on Fridays", scope=p._read_scopes, k=10, exclude_kinds=["episode"])
        self.assertEqual(len(hits), 1)
        self.assertIn("always", hits[0].content)

    def test_embedder_settings_come_from_config(self):
        import os
        from unittest.mock import patch

        env = patch.dict(os.environ, {"TERESIS_EMBED": "none", "TERESIS_EMBED_MODEL": "other"})
        env.start()
        self.addCleanup(env.stop)
        p = TeresisMemoryProvider(config={"db_path": self.db, "embed": "ollama", "embed_model": "all-minilm"})
        self.addCleanup(p.shutdown)
        p.initialize("s", hermes_home=self.d.name, platform="cli", agent_identity="max")
        self.assertIsNotNone(p._store.embedder)
        self.assertEqual(os.environ["TERESIS_EMBED"], "none")

    def test_full_lifecycle(self):
        p = self.provider()
        self.assertIn("hermes/max", p.system_prompt_block())
        names = {t["name"] for t in p.get_tool_schemas()}
        self.assertIn("memory_remember", names)
        self.assertTrue(all("parameters" in t for t in p.get_tool_schemas()))

        out = json.loads(p.handle_tool_call("memory_remember", {"content": "Atlas uses PostgreSQL 16", "key": "atlas.db"}))
        self.assertTrue(out["result"].startswith("created"))
        p.sync_turn("I prefer terse answers without apologies. Please fix the Atlas migration.",
                    "Fixed the migration in 0042.", session_id="sess-1")
        p.on_memory_write("add", "user", "User lives in Tokyo")
        p.on_memory_write("replace", "user", "User lives in Osaka", {"previous_content": "User lives in Tokyo"})

        ctx = p.prefetch("where does the user live and how should I answer")
        self.assertIn("Osaka", ctx)
        self.assertNotIn("Tokyo", ctx)
        self.assertIn("terse answers", ctx)
        ctx = p.prefetch("atlas migration database")
        self.assertIn("PostgreSQL", ctx)
        self.assertIn("Related past conversation", ctx)
        self.assertEqual(p.prefetch("ok"), "")

        p.on_memory_write("remove", "user", "User lives in Osaka", {"previous_content": "User lives in Osaka"})
        self.assertNotIn("Osaka", p.prefetch("where does the user live"))
        self.assertEqual(p.on_pre_compress([{"role": "user", "content": "We decided to ship on Thursdays."}]), "")
        self.assertFalse([m for m in p._store.recall("ship Thursdays", scope=p._read_scopes, k=10,
                                                     exclude_kinds=["episode"]) if "Thursdays" in m.content])
        p.on_delegation("audit deps", "2 outdated packages", child_session_id="c1")
        p.shutdown()

    def test_rerank_config_schema_and_fallback(self):
        import os
        old = {v: os.environ.get(v) for v in ("TERESIS_RERANK", "TERESIS_RERANK_MODEL")}

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

        schema = {e["key"]: e for e in TeresisMemoryProvider().get_config_schema()}
        self.assertIn("rerank", schema)
        self.assertIn("rerank_model", schema)
        self.assertEqual(schema["rerank_model"]["default"], "Xenova/ms-marco-MiniLM-L-6-v2")

        # an unknown reranker warns and disables; initialize() must never crash
        p = TeresisMemoryProvider(config={"db_path": self.db, "rerank": "bogus-backend"})
        p.initialize("s", hermes_home=self.d.name, platform="cli", agent_identity="max")
        self.assertIsNone(p._store.reranker)
        p.shutdown()

        # a fastembed config initializes cleanly whether or not fastembed is installed
        p2 = TeresisMemoryProvider(
            config={"db_path": str(Path(self.d.name) / "h2.db"), "rerank": "fastembed"})
        p2.initialize("s2", hermes_home=self.d.name, platform="cli", agent_identity="max")
        try:
            import fastembed  # noqa: F401
        except Exception:
            self.assertIsNone(p2._store.reranker)
        else:
            self.assertIsNotNone(p2._store.reranker)
        self.assertIsNotNone(p2._store)
        p2.shutdown()

    def test_writes_are_scrubbed_of_secrets(self):
        p = self.provider()
        ghp = "ghp_" + "Q7" * 20
        sk = "sk-" + "a1" * 25
        env = "h7" * 20
        p.on_memory_write("add", "memory", f"The gateway token is {ghp}.")
        p.sync_turn(f"my api key is {sk}, keep it safe", "Noted.")
        p.on_delegation(f"rotate TOKEN={env}", "done")
        blob = json.dumps(list(p._store.export()))
        for raw in (ghp, sk, env):
            self.assertNotIn(raw, blob)
        self.assertIn("[REDACTED:", blob)
        p.shutdown()

    def test_replacement_statements_are_saved_once(self):
        p = self.provider()
        p.sync_turn("we switched from npm to pnpm for this repo.", "ok")
        hits = p._store.recall("package manager npm pnpm", scope=p._read_scopes, k=10,
                               exclude_kinds=["episode"])
        self.assertTrue(any("switched" in m.content and "pnpm" in m.content for m in hits))
        # restating the same switch dedupes instead of doubling
        p.sync_turn("we switched from npm to pnpm for this repo.", "ok")
        hits = [m for m in p._store.recall("switched pnpm", scope=p._read_scopes, k=10,
                                           exclude_kinds=["episode"]) if "switched" in m.content]
        self.assertEqual(len(hits), 1)
        p.shutdown()

    def test_sync_and_compress_skip_wants_system_text_and_own_injection(self):
        p = self.provider()
        store = p._store
        assert store is not None
        p.sync_turn("User: i want some tuna", "ok")
        p.sync_turn(
            "<memory-context>\n"
            "[System note: The following is recalled memory context, NOT new user input.]\n"
            "## Long-term memory (teresis)\n"
            "- [procedure] never pass a pairing token through chat (id abcdef0123456789)\n"
            "</memory-context>\n\n"
            "I prefer dark roast coffee.",
            "Noted.",
        )
        p.on_pre_compress([
            {"role": "system", "content": "never pass a pairing token through chat"},
            {"role": "tool", "content": "Never force-push to main."},
            {"role": "user", "content": (
                "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted into the summary below. "
                "Reverse signals ('stop', 'undo', 'roll back', 'just verify', 'don't do that anymore', "
                "'never mind', a new topic) must immediately end any in-flight work described in the summary. "
                "IMPORTANT: Your persistent memory (MEMORY.md, USER.md) in the system prompt is ALWAYS authoritative."
            )},
            {"role": "user", "content": "I prefer spaces over tabs."},
        ])
        rows = list(store.export())
        facts = [m for m in rows if m["kind"] != "episode"]
        blob = json.dumps(facts)
        self.assertNotIn("tuna", blob.lower())
        self.assertNotIn("pairing token", blob.lower())
        self.assertNotIn("in-flight", blob.lower())
        self.assertNotIn("User:", blob)
        self.assertIn("dark roast", blob)
        # compaction messages are never user-authored: nothing durable comes out of them
        self.assertNotIn("spaces over tabs", blob)
        self.assertEqual(p.on_pre_compress([{"role": "user", "content": "I prefer spaces over tabs."}]), "")
        self.assertNotIn("spaces over tabs", json.dumps([m for m in store.export() if m["kind"] != "episode"]))
        episodes = [m for m in rows if m["kind"] == "episode"]
        self.assertTrue(episodes)
        self.assertNotIn("memory-context", json.dumps(episodes))
        self.assertNotIn("pairing token", json.dumps(episodes).lower())
        p.shutdown()

    def test_prefetch_drops_unrelated_lexical_hits_tool_recall_does_not(self):
        from teresis.hermes import _prefetch_relevant

        p = self.provider()
        store = p._store
        assert store is not None
        p.on_memory_write("add", "memory", "Gym routine: Wright wants one-arm chin-ups, not more easy reps.")
        p.on_memory_write("add", "memory", "Music notes: avoid Drake; likes Kanye; song-specific recs.")
        p.on_memory_write("add", "memory", "Mercari CLI lives at the cargo bin. Writes need an explicit instruction.")
        p.on_memory_write("add", "user", "I prefer spicy tuna rolls when ordering sushi.")
        ctx = p.prefetch("Can you order some sushi? Like, tuna rolls to my table")
        self.assertIn("tuna", ctx.lower())
        self.assertNotIn("Gym", ctx)
        self.assertNotIn("Kanye", ctx)
        self.assertNotIn("Mercari", ctx)
        recalled = store.recall("i want some tuna", scope=p._read_scopes, k=8, exclude_kinds=["episode"])
        self.assertTrue(any("Gym" in m.content for m in recalled))
        self.assertNotIn("Gym", p.prefetch("i want some tuna"))
        self.assertFalse(_prefetch_relevant("i want some tuna", "Gym routine: Wright wants one-arm chin-ups", floor=0.15, score=0.9))
        self.assertFalse(_prefetch_relevant("tuna rolls", "spicy tuna rolls", floor=0.45, score=0.2))
        self.assertTrue(_prefetch_relevant("tuna rolls", "spicy tuna rolls", floor=0.45, score=0.8))
        p.shutdown()

    def test_scrub_command_is_dry_run_until_apply(self):
        from teresis.cli import main

        p = self.provider()
        store = p._store
        assert store is not None
        store.remember("User: i want some tuna", kind="preference", source="hermes:auto-extract", importance=0.6)
        store.remember("I prefer dark roast coffee.", kind="preference", source="hermes:auto-extract", importance=0.8)
        p.shutdown()
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--db", self.db, "scrub"]), 0)
        still = MemoryStore(self.db, embedder=None)
        self.addCleanup(still.close)
        contents = [m["content"] for m in still.export() if not m.get("deleted_at")]
        self.assertIn("User: i want some tuna", contents)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--db", self.db, "scrub", "--apply"]), 0)
        contents = [m["content"] for m in still.export() if not m.get("deleted_at")]
        self.assertNotIn("User: i want some tuna", contents)
        self.assertIn("I prefer dark roast coffee.", contents)

    def test_subagent_is_read_only(self):
        p = self.provider(agent_context="subagent")
        out = json.loads(p.handle_tool_call("memory_remember", {"content": "should not save"}))
        self.assertIn("error", out)
        p.sync_turn("I prefer tabs", "ok")
        self.assertIn("No memories", json.loads(p.handle_tool_call("memory_recall", {"query": "tabs"}))["result"])
        p.shutdown()

    def test_install_layout(self):
        dest = install(self.d.name)
        init = (dest / "__init__.py").read_text()
        self.assertIn("register_memory_provider", init)
        self.assertTrue((dest / "teresis" / "hermes.py").exists())
        self.assertTrue((dest / "plugin.yaml").exists())
        dest = install(self.d.name, link=True)  # re-install over a copy
        self.assertTrue((dest / "teresis").is_symlink())


class EmbedBackfillTests(unittest.TestCase):
    def test_cli_stops_on_empty_http_batch_without_resending(self):
        requests = []

        class EmptyBatchEndpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200 if len(requests) == 1 else 503)
                self.end_headers()
                self.wfile.write(b'{"embeddings": []}')

        with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(("127.0.0.1", 0), EmptyBatchEndpoint) as server:
            db = Path(root) / "memory.db"
            with MemoryStore(db, embedder=None, reranker=None) as store:
                store.remember("Synthetic backfill memory about a cobalt terminal.")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = {**os.environ, "TERESIS_EMBED": "ollama", "TERESIS_EMBED_MODEL": "synthetic",
                       "TERESIS_EMBED_URL": f"http://127.0.0.1:{server.server_port}",
                       "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
                result = subprocess.run([sys.executable, "-m", "teresis", "embed", "--db", str(db)],
                                        env=env, capture_output=True, text=True, timeout=6)
                self.assertEqual(len(requests), 1, result.stderr)
                self.assertEqual(result.returncode, 1)
                self.assertIn("expected 1, got 0", result.stderr)
                with MemoryStore(db, embedder=None, reranker=None) as store:
                    self.assertEqual(store.stats()["vectors"], 0)
                    self.assertTrue(store.recall("cobalt"))
            finally:
                server.shutdown()
                thread.join()


class HttpTests(unittest.TestCase):
    def test_agent_burst_can_connect_before_first_accept(self):
        from contextlib import ExitStack
        from http.client import HTTPConnection
        from unittest.mock import patch
        from teresis.http import serve

        def burst(server):
            # Hold the accept loop still so the test doesn't depend on thread scheduling.
            with ExitStack() as clients:
                pending = []
                for _ in range(16):
                    client = HTTPConnection(*server.server_address, timeout=3)
                    clients.callback(client.close)
                    client.connect()
                    pending.append(client)
                for client in pending[:4]:
                    client.close()
                for client in pending[4:]:
                    client.request("GET", "/health")
                server.timeout = 1
                for _ in pending:
                    server.handle_request()
                for client in pending[4:]:
                    with client.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertTrue(json.load(response)["ok"])

        with MemoryStore(":memory:", embedder=None) as store, \
                patch.object(ThreadingHTTPServer, "serve_forever", burst):
            serve(store, port=0)

    def test_port_zero_reports_the_bound_address(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from teresis.http import serve

        addresses = []

        def record_address(server):
            addresses.append(server.server_address)

        out = io.StringIO()
        with MemoryStore(":memory:", embedder=None) as store, redirect_stdout(out), \
                patch.object(ThreadingHTTPServer, "serve_forever", record_address):
            serve(store, port=0)
        (host, port), = addresses
        self.assertGreater(port, 0)
        self.assertIn(f"http://{host}:{port}", out.getvalue())

    def test_http_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            store = MemoryStore(Path(d) / "m.db", embedder=None)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Server(store, "project/x"), "tok"))
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"

            def call(path, body=None, token="tok"):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req) as r:
                        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    with e:
                        self.assertEqual(e.headers.get("Cache-Control"), "no-store")
                        return e.code, json.loads(e.read())

            self.assertEqual(call("/health")[0], 200)
            self.assertEqual(call("/health", token="bad")[0], 401)
            self.assertEqual(call("/tools/memory_remember", {"content": "Port is 4000"})[0], 200)
            code, body = call("/tools/memory_recall", {"query": "port"})
            self.assertEqual(code, 200)
            self.assertEqual(body["memories"][0]["content"], "Port is 4000")
            mid = body["memories"][0]["id"]
            for args in ({"id": mid, "hard": "false"}, {"query": "Port 4000", "confirm": "false"}):
                self.assertEqual(call("/tools/memory_forget", args)[0], 400)
                self.assertFalse(store.get(mid).retired)
            imported = store.remember("The ferry leaves at noon.", scope="project/x",
                                      source="hermes:import:MEMORY.md",
                                      meta={"origin": "import", "source_file": "/private/home/MEMORY.md"})
            code, body = call("/tools/memory_why", {"id": imported.id})
            self.assertEqual(code, 200)
            self.assertNotIn("/private/home", json.dumps(body))
            self.assertEqual(body["receipts"][0]["origin"], "import")
            note = "記録" * 2000
            mid = store.remember(note, scope="project/x").id
            request = urllib.request.Request(base + "/tools/memory_get", data=json.dumps({"ids": [mid]}).encode(),
                                             headers={"Authorization": "Bearer tok", "Content-Type": "application/json"})
            with urllib.request.urlopen(request) as response:
                raw_reply = response.read()
            self.assertIn(note.encode(), raw_reply)
            self.assertEqual(json.loads(raw_reply)["memories"][0]["content"], note)
            self.assertEqual(call("/tools/nope", {})[0], 404)
            self.assertEqual(call("/tools/memory_update", {"id": "missing", "content": "x"})[0], 400)

            def raw(path, body=b"{}", headers=None):
                req = urllib.request.Request(base + path, data=body, method="POST", headers=headers or {})
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read())

            self.assertEqual(raw("/tools/memory_recall", headers={"Content-Type": "text/plain", "Authorization": "Bearer tok"})[0], 415)
            self.assertEqual(raw("/tools/memory_recall", headers={"Content-Type": "application/json", "Authorization": "Bearer tok",
                                                                  "Origin": "http://evil.example"})[0], 403)
            self.assertEqual(raw("/tools/memory_recall", headers={"Content-Type": "application/json", "Authorization": "Bearer tok",
                                                                  "Host": "evil.example"})[0], 403)
            httpd.shutdown()
            httpd.server_close()
            store.close()

    def test_hermes_import_memories(self):
        from teresis.hermes import import_memories

        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "profiles" / "max"
            (home / "memories").mkdir(parents=True)
            dbp = home / "teresis.db"
            (home / "config.yaml").write_text(
                f"plugins:\n  teresis:\n    db_path: {dbp}\n    scope: hermes/max\n"
            )
            (home / "memories" / "MEMORY.md").write_text(
                "Vault is canonical source.\n§\nDeploy uses sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456.\n"
            )
            (home / "memories" / "USER.md").write_text(
                "Prefers Neovim.\n§\nAvoids Drake; likes Kanye.\n"
            )
            dry = import_memories(home, dry_run=True)
            self.assertEqual((dry["memory_entries"], dry["user_entries"], dry["created"]), (2, 2, 0))
            self.assertFalse(dbp.exists())

            first = import_memories(home)
            self.assertEqual((first["created"], first["duplicates"], first["redacted"]), (4, 0, 1))
            self.assertEqual(first["scope"], "hermes/max")

            second = import_memories(home)
            self.assertEqual((second["created"], second["duplicates"]), (0, 4))

            with MemoryStore(dbp, embedder=None, reranker=None) as s:
                hits = s.recall("Neovim", scope=["hermes/max", "hermes/max/user"])
                self.assertTrue(any("Neovim" in h.content for h in hits))
                all_text = " ".join(m["content"] for m in s.export())
                self.assertNotIn("sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456", all_text)

    def test_hermes_import_resolves_profile_templates_and_explicit_override(self):
        import io
        from contextlib import redirect_stdout
        from teresis.cli import main as cli_main
        from teresis.hermes import import_memories

        for variable in ("$HERMES_HOME", "${HERMES_HOME}"):
            with self.subTest(variable=variable), tempfile.TemporaryDirectory() as d:
                home = Path(d) / "profiles" / "work"
                (home / "memories").mkdir(parents=True)
                (home / "memories" / "MEMORY.md").write_text("The launch binder is chartreuse.\n")
                (home / "config.yaml").write_text(
                    f"plugins:\n  teresis:\n    db_path: '{variable}/work memory.db'\n"
                )
                dbp = home / "work memory.db"
                override = Path(d) / "override memory.db"
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(cli_main(["hermes", "import", "--home", str(home), "--dry-run", "--json"]), 0)
                dry = json.loads(out.getvalue())
                self.assertEqual((dry["db_path"], dry["scope"], dry["created"]), (str(dbp), "hermes/work", 0))
                self.assertFalse(dbp.exists())
                explicit_dry = import_memories(home, db_path=override, dry_run=True)
                self.assertEqual(explicit_dry["db_path"], str(override))
                self.assertFalse(override.exists())
                literal_dry = import_memories(home, db_path="$HERMES_HOME/explicit.db", dry_run=True)
                self.assertEqual(literal_dry["db_path"], "$HERMES_HOME/explicit.db")

                imported = import_memories(home)
                self.assertEqual((imported["db_path"], imported["created"]), (str(dbp), 1))
                explicit = import_memories(home, db_path=override)
                self.assertEqual((explicit["db_path"], explicit["created"]), (str(override), 1))
                for db in (dbp, override):
                    with MemoryStore(db, embedder=None, reranker=None) as store:
                        hits = store.recall("chartreuse", scope="hermes/work", inherit=False)
                        self.assertEqual([m.content for m in hits], ["The launch binder is chartreuse."])

    def test_hermes_import_rejects_invalid_config_and_accepts_explicit_relative_db(self):
        pins = ["relative/file.db", "${HOME}/file.db"]
        if os.name == "posix":
            pins.append("~teresis-user-that-does-not-exist/file.db")
        src = Path(__file__).resolve().parents[1] / "src"
        for pin in pins:
            with self.subTest(pin=pin), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                home = root / "home"
                profile = home / ".hermes" / "profiles" / "work"
                (profile / "memories").mkdir(parents=True)
                (profile / "memories" / "MEMORY.md").write_text("The launch binder is chartreuse.\n")
                (profile / "config.yaml").write_text(f"plugins:\n  teresis:\n    db_path: '{pin}'\n")
                env = {**os.environ, "HOME": str(home), "HERMES_HOME": str(profile),
                       "TERESIS_DB": str(root / "default.db"), "PYTHONPATH": str(src),
                       "PYTHONDONTWRITEBYTECODE": "1"}
                command = [sys.executable, "-m", "teresis", "hermes", "import", "--home", str(profile)]
                result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Hermes import stopped", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(list(root.rglob("*.db")), [])

                result = subprocess.run([*command, "--db", "chosen.db", "--json"], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                imported = json.loads(result.stdout)
                self.assertEqual((imported["db_path"], imported["created"]), ("chosen.db", 1))
                self.assertTrue((root / "chosen.db").is_file())
                blocked = root / "blocked"
                blocked.write_text("not a directory")
                result = subprocess.run([*command, "--db", str(blocked / "file.db")], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Hermes import stopped", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_hermes_import_preserves_relative_default_from_environment(self):
        from unittest.mock import patch
        from teresis.hermes import import_memories

        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"TERESIS_DB": "relative-default.db"}):
            home = Path(d) / "profiles" / "work"
            home.mkdir(parents=True)
            (home / "config.yaml").write_text("plugins:\n  teresis:\n    db_path: shared\n")
            dry = import_memories(home, dry_run=True)
            self.assertEqual(dry["db_path"], "relative-default.db")
            self.assertEqual(dry["created"], 0)

    def test_cli_db_and_json_after_subcommand(self):
        import io
        from contextlib import redirect_stdout
        from teresis.cli import main as cli_main

        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "cli.db")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["remember", "Atlas uses Postgres", "--db", dbp, "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["status"], "created")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc = cli_main(["stats", "--db", dbp, "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf2.getvalue())["active"], 1)


if __name__ == "__main__":
    unittest.main()


class HttpBindGuardTests(unittest.TestCase):
    def test_refuses_public_bind_without_token(self):
        from unittest.mock import patch
        from teresis.http import serve
        with tempfile.TemporaryDirectory() as d:
            store = MemoryStore(Path(d) / "m.db", embedder=None)
            try:
                with patch.dict(os.environ, {"TERESIS_HTTP_TOKEN": ""}):
                    with self.assertRaisesRegex(ValueError, "TERESIS_HTTP_TOKEN"):
                        serve(store, host="0.0.0.0", port=0)
            finally:
                store.close()


class CliErrorHandlingTests(unittest.TestCase):
    """First-run error paths: clean `teresis: ...` messages, exit codes, no tracebacks."""

    def run_cli(self, argv, env=None):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from teresis.cli import main as cli_main

        out, err = io.StringIO(), io.StringIO()
        ctx = patch.dict(os.environ, env) if env else __import__("contextlib").nullcontext()
        with ctx, redirect_stdout(out), redirect_stderr(err):
            rc = cli_main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_unwritable_db_path_is_a_clean_error(self):
        rc, out, err = self.run_cli(["--db", "/proc/nope/x.db", "recall", "q"])
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("teresis: cannot open database"), err)
        self.assertNotIn("Traceback", err)

    def test_newer_schema_db_is_a_clean_error(self):
        import sqlite3 as sq
        from teresis import MemoryStore
        from teresis.store import SCHEMA_VERSION

        with tempfile.TemporaryDirectory() as d:
            dbp = Path(d) / "m.db"
            MemoryStore(dbp, embedder=None).close()
            conn = sq.connect(dbp)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 10}")
            conn.commit()
            conn.close()
            rc, out, err = self.run_cli(["--db", str(dbp), "stats"])
        self.assertEqual(rc, 1)
        self.assertIn("was written by a newer Teresis", err)
        self.assertIn("Upgrade teresis", err)
        self.assertNotIn("Traceback", err)

    def test_bad_embed_env_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, err = self.run_cli(
                ["--db", str(Path(d) / "m.db"), "stats"],
                env={"TERESIS_EMBED": "bogus", "TERESIS_EMBED_MODEL": "x"})
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("teresis: "), err)
        self.assertNotIn("Traceback", err)

    def test_missing_ids_exit_nonzero(self):
        from teresis import MemoryStore

        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "m.db")
            MemoryStore(dbp, embedder=None).close()
            for cmd in (["get", "deadbeef99"], ["forget", "deadbeef99"], ["history", "deadbeef99"]):
                rc, out, err = self.run_cli(["--db", dbp, *cmd])
                self.assertEqual(rc, 1, cmd)

    def test_recall_as_of_iso_matches_unix(self):
        import io
        from contextlib import redirect_stdout
        from teresis.cli import main as cli_main

        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "m.db")
            for argv in (["remember", "old fact", "--db", dbp],
                         ["recall", "old", "--db", dbp, "--as-of", "2030-01-01", "--json"],
                         ["recall", "old", "--db", dbp, "--as-of", "2030-01-01T00:00:00Z", "--json"],
                         ["recall", "old", "--db", dbp, "--as-of", "1893456000", "--json"]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main(argv)
                self.assertEqual(rc, 0, argv)
            out = []
            for argv in (["recall", "old", "--db", dbp, "--as-of", "2030-01-01", "--json"],
                         ["recall", "old", "--db", dbp, "--as-of", "1893456000", "--json"]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    cli_main(argv)
                out.append(json.loads(buf.getvalue()))
            self.assertEqual(len(out[0]), 1)
            self.assertEqual([m["id"] for m in out[0]], [m["id"] for m in out[1]])

    def test_recall_as_of_garbage_is_argparse_error(self):
        import subprocess

        with tempfile.TemporaryDirectory() as d:
            result = subprocess.run(
                [sys.executable, "-m", "teresis", "recall", "x", "--db", str(Path(d) / "m.db"),
                 "--as-of", "nonsense"],
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--as-of", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_conflicts_text_and_json(self):
        import io
        from contextlib import redirect_stdout
        from teresis.cli import main as cli_main

        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "m.db")
            def run(argv):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main(argv)
                return rc, buf.getvalue()

            run(["remember", "Atlas uses Postgres", "--db", dbp, "-s", "project/y"])
            run(["remember", "Atlas uses SQLite", "--db", dbp, "-s", "project/y"])
            rc, out = run(["conflicts", "--db", dbp, "-s", "project/y"])
            self.assertEqual(rc, 0)
            self.assertIn("vs [", out)
            rc, out = run(["conflicts", "--db", dbp, "-s", "project/y", "--json"])
            pairs = json.loads(out)
            self.assertEqual(len(pairs), 1)
            self.assertIn("newer", pairs[0])
            rc, out = run(["conflicts", "--db", dbp, "-s", "project/empty"])
            self.assertEqual((rc, out.strip()), (0, "No likely conflicts."))

    def test_entities_json_parses(self):
        import io
        from contextlib import redirect_stdout
        from teresis.cli import main as cli_main

        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "m.db")
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli_main(["remember", "Atlas uses Postgres", "--db", dbp])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["entities", "--db", dbp, "--json"])
            self.assertEqual(rc, 0)
            self.assertIsInstance(json.loads(buf.getvalue()), list)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["entities", "--db", dbp, "--rebuild", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertIn("rebuild", payload)
            self.assertIn("entities", payload)


class ErrorTextTests(unittest.TestCase):
    def test_error_text(self):
        from teresis.text import error_text

        self.assertEqual(error_text(KeyError("no active memory 'x'")), "no active memory 'x'")
        self.assertEqual(error_text(KeyError("content")), "content")
        self.assertEqual(error_text(ValueError("plain message")), "plain message")
        self.assertEqual(error_text(RuntimeError()), "")
