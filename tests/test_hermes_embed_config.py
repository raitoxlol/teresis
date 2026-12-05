"""Hermes embedder config parsing and degradation.

The wiring itself (per-profile `embed`/`embed_model`/`embed_url` under `plugins.teresis`,
profile-scoped credentials, capture indexing) is covered in test_hermes_isolation.py. These
tests pin the two failure contracts the provider must keep:

- misconfigured embedding settings warn and fall back to lexical memory; initialize never raises
- an unreachable or rejecting embedding service never crashes prefetch, recall or writes
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from teresis import embed
from teresis.hermes import DEFAULTS, TeresisMemoryProvider, _profile_embedder
from teresis.store import MemoryStore


class ProfileEmbedderConfigTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = d.name

    def build(self, **over):
        config = {**DEFAULTS, **over}
        return _profile_embedder(config, self.home)

    def test_empty_or_none_kind_builds_no_embedder(self):
        for kind in ("", "none", "NONE", "  "):
            with self.subTest(kind=kind):
                self.assertIsNone(self.build(embed=kind))

    def test_ollama_defaults_to_loopback_url(self):
        engine = self.build(embed="ollama", embed_model="nomic-embed-text", embed_timeout=42)
        self.assertIsNotNone(engine)
        inner = engine._delegate
        self.assertIsInstance(inner, embed.OllamaEmbedder)
        self.assertEqual(inner.url, "http://localhost:11434")
        self.assertEqual(inner.model, "nomic-embed-text")
        self.assertEqual(inner.timeout, 42)
        self.assertTrue(inner.no_redirect)
        self.assertEqual(engine.name, "ollama:nomic-embed-text")

    def test_openai_uses_profile_key_lookup_by_default(self):
        engine = self.build(embed="openai", embed_model="m", embed_url="https://embed.example/v1")
        inner = engine._delegate
        self.assertIsInstance(inner, embed.OpenAIEmbedder)
        self.assertEqual(inner.url, "https://embed.example/v1")
        self.assertIsNotNone(inner.key_lookup)

    def test_openai_auth_none_never_looks_up_a_key(self):
        engine = self.build(embed="openai", embed_model="m", embed_url="https://embed.example/v1",
                            embed_auth="none")
        self.assertIsNone(engine._delegate.key_lookup)

    def test_missing_model_is_rejected(self):
        for kind in ("ollama", "openai"):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError, "embed backend"):
                    self.build(embed=kind, embed_url="https://embed.example/v1")

    def test_unknown_kind_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "embed backend"):
            self.build(embed="fastembed", embed_model="m")

    def test_openai_without_url_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"HTTP\(S\) embedding base URL"):
            self.build(embed="openai", embed_model="m")

    def test_url_scheme_credentials_query_and_fragment_are_rejected(self):
        bad = ("ftp://embed.example/v1", "embed.example/v1", "https://user@embed.example/v1",
               "https://user:pass@embed.example/v1", "https://embed.example/v1?token=x",
               "https://embed.example/v1#frag")
        for url in bad:
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "embedding base URL"):
                    self.build(embed="openai", embed_model="m", embed_url=url)

    def test_timeout_must_be_positive_and_finite(self):
        for timeout in (0, -1, float("inf"), float("nan"), "abc", None):
            with self.subTest(timeout=timeout):
                with self.assertRaises((TypeError, ValueError)):
                    self.build(embed="ollama", embed_model="m", embed_timeout=timeout)

    def test_embed_auth_must_be_profile_or_none(self):
        with self.assertRaisesRegex(ValueError, "embed_auth"):
            self.build(embed="openai", embed_model="m", embed_url="https://embed.example/v1",
                       embed_auth="shared")


class EmbedConfigDegradationTests(unittest.TestCase):
    """A profile whose embedding settings are wrong still gets full lexical memory."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        constants = types.ModuleType("hermes_constants")
        constants.get_hermes_home = lambda: self.home
        secrets = types.ModuleType("agent.secret_scope")
        secrets.get_secret = lambda name: None
        self._keep(patch.dict(sys.modules, {"hermes_constants": constants, "agent.secret_scope": secrets}))
        # Ambient embedding variables must never leak into the provider, valid config or not.
        self._keep(patch.dict(os.environ, {
            "TERESIS_EMBED": "openai", "TERESIS_EMBED_MODEL": "ambient-global",
            "TERESIS_EMBED_URL": "https://ambient.invalid/v1", "TERESIS_EMBED_KEY": "ambient-key",
        }))

    def _keep(self, mgr):
        value = mgr.start()
        self.addCleanup(mgr.stop)
        return value

    def provider(self, **settings):
        p = TeresisMemoryProvider(config={"db_path": str(self.home / "synthetic.db"),
                                          "capture_turns": True, **settings})
        self.addCleanup(p.shutdown)
        p.initialize("sess", hermes_home=str(self.home), agent_identity="atlas", platform="cli")
        return p

    def assert_lexical_memory_works(self, p):
        out = json.loads(p.handle_tool_call("memory_remember", {"content": "The juniper archive is on the shelf."}))
        self.assertTrue(out.get("result", "").startswith("created"), out)
        hits = p._store.recall("juniper archive")
        self.assertTrue(any("juniper" in m.content for m in hits))
        self.assertIn("juniper", p.prefetch("where is the juniper archive"))

    def test_invalid_settings_warn_and_fall_back_to_lexical(self):
        invalid = (
            {"embed": "ollama"},  # no embed_model
            {"embed": "fastembed", "embed_model": "m"},  # unknown kind
            {"embed": "openai", "embed_model": "m"},  # openai without a URL
            {"embed": "openai", "embed_model": "m", "embed_url": "https://user@embed.example/v1"},
            {"embed": "ollama", "embed_model": "m", "embed_timeout": -5},
            {"embed": "ollama", "embed_model": "m", "embed_timeout": "abc"},
            {"embed": "openai", "embed_model": "m", "embed_url": "https://embed.example/v1",
             "embed_auth": "shared"},
        )
        for index, settings in enumerate(invalid):
            with self.subTest(settings=settings):
                home = self.home / f"case{index}"
                home.mkdir()
                p = TeresisMemoryProvider(config={"db_path": str(home / "s.db"), **settings})
                self.addCleanup(p.shutdown)
                with self.assertLogs("teresis.hermes", level="WARNING") as caught:
                    p.initialize("sess", hermes_home=str(home), agent_identity="atlas", platform="cli")
                self.assertTrue(any("embedding settings are invalid" in r.getMessage() for r in caught.records),
                                [r.getMessage() for r in caught.records])
                self.assertIsNone(p._store.embedder)
                self.assert_lexical_memory_works(p)

    def test_stuck_service_is_asked_once_with_a_short_timeout(self):
        p = self.provider(embed="ollama", embed_model="m")
        p._capture_indexer.stop()
        asked = []

        def stuck(engine, texts):
            asked.append(engine.timeout)
            raise TimeoutError("timed out")

        with patch("teresis.embed.OllamaEmbedder.embed", stuck), self.assertLogs("teresis", level="WARNING"):
            p._store.recall("juniper archive")
            p._store.recall("where is the juniper")
            self.assertEqual(asked, [4.0])
            p._store.embedder._retry_at = 0.0  # a minute later
            p._store.recall("where is the juniper")
        self.assertEqual(asked, [4.0, 4.0])

    def test_one_turn_embeds_its_question_once(self):
        p = self.provider(embed="ollama", embed_model="m")
        p._capture_indexer.stop()
        with patch("teresis.embed.OllamaEmbedder.embed", return_value=[[1.0, 0.0]]) as embed:
            p.prefetch("where is the juniper archive")
            self.assertEqual(embed.call_count, 1)

    def test_unreachable_endpoint_never_breaks_memory(self):
        down = urllib.error.URLError("connection refused")
        self._keep(patch("teresis.embed._post", side_effect=down))
        p = self.provider(embed="ollama", embed_model="synthetic", embed_url="http://localhost:9")
        self.assertIsNotNone(p._store.embedder)
        # An explicit write is stored without a vector instead of failing.
        out = json.loads(p.handle_tool_call("memory_remember", {"content": "The cobalt terminal is preferred."}))
        self.assertTrue(out.get("result", "").startswith("created"), out)
        # A captured turn is committed before its (failing) background embedding.
        p.sync_turn("For future reference, we always label backups with juniper.", "Got it.")
        # Recall and prefetch fall back to the lexical channels and still find the facts.
        self.assertTrue(p._store.recall("cobalt terminal"))
        self.assertIn("cobalt", p.prefetch("which terminal is preferred"))
        self.assertIn("juniper", p.prefetch("how are backups labeled"))
        self.assertEqual(p._store.stats()["vectors"], 0)

    def test_settings_come_from_the_profile_config_yaml(self):
        """The chain Hermes uses: plugins.teresis in config.yaml, read through hermes_cli.config."""
        package = types.ModuleType("hermes_cli")
        config_mod = types.ModuleType("hermes_cli.config")

        def cfg_get(cfg, *keys, default=None):
            node = cfg
            for key in keys:
                if not isinstance(node, dict) or key not in node:
                    return default
                node = node[key]
            return node

        yaml_like = {"plugins": {"teresis": {"db_path": str(self.home / "yaml.db"),
                                             "embed": "ollama", "embed_model": "yaml-model",
                                             "embed_url": "http://localhost:11434"}}}
        config_mod.cfg_get = cfg_get
        config_mod.load_config_readonly = lambda: yaml_like
        self._keep(patch.dict(sys.modules, {"hermes_cli": package, "hermes_cli.config": config_mod}))

        calls = []
        self._keep(patch("teresis.embed._post",
                         side_effect=lambda url, body, *a, **k: calls.append((url, body)) or {
                             "embeddings": [[1, 0] for _ in body["input"]]}))
        # No explicit config argument: the provider reads plugins.teresis itself. The poisoned
        # ambient TERESIS_EMBED* variables (see setUp) must not override or mix into it.
        p = TeresisMemoryProvider()
        self.addCleanup(p.shutdown)
        p.initialize("sess", hermes_home=str(self.home), agent_identity="atlas", platform="cli")
        self.assertIsNotNone(p._store.embedder)
        self.assertEqual(p._store.embedder.name, "ollama:yaml-model")
        json.loads(p.handle_tool_call("memory_recall", {"query": "synthetic probe"}))
        self.assertTrue(calls)
        for url, body in calls:
            self.assertEqual(url, "http://localhost:11434/api/embed")
            self.assertEqual(body["model"], "yaml-model")

    def test_valid_config_builds_profile_embedder_despite_ambient_env(self):
        calls = []
        self._keep(patch("teresis.embed._post",
                         side_effect=lambda url, body, *a, **k: calls.append((url, body)) or {
                             "embeddings": [[1, 0] for _ in body["input"]]}))
        p = self.provider(embed="ollama", embed_model="synthetic", embed_url="http://localhost:11434")
        self.assertIsNotNone(p._store.embedder)
        json.loads(p.handle_tool_call("memory_recall", {"query": "synthetic probe"}))
        self.assertTrue(calls)
        for url, body in calls:
            self.assertEqual(url, "http://localhost:11434/api/embed")
            self.assertEqual(body["model"], "synthetic")


class ShutdownLeavesNothingOpenTests(unittest.TestCase):
    """Shutdown must not leave a thread or connection that outlives the profile directory.

    Before the fix the capture indexer was signalled but not joined, so a pass still running
    after ``shutdown`` could reach the closed store while the directory was being removed; the
    store saw its file gone, reopened (recreating it) and the new connection was never closed.
    """

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)

    def test_closed_store_never_reopens_its_file(self):
        path = self.home / "m.db"
        store = MemoryStore(path, embedder=None, reranker=None)
        store.remember("The juniper archive is on the shelf.", scope="user")
        store.close()
        for name in os.listdir(self.home):
            os.unlink(self.home / name)
        with self.assertRaises(sqlite3.ProgrammingError):
            store.remember("A late write after close.", scope="user")
        with self.assertRaises(sqlite3.ProgrammingError):
            store.pending_embeddings("owner")
        self.assertEqual(os.listdir(self.home), [])

    def test_shutdown_waits_for_the_capture_indexer(self):
        constants = types.ModuleType("hermes_constants")
        constants.get_hermes_home = lambda: self.home
        secrets = types.ModuleType("agent.secret_scope")
        secrets.get_secret = lambda name: None
        mods = patch.dict(sys.modules, {"hermes_constants": constants, "agent.secret_scope": secrets})
        mods.start()
        self.addCleanup(mods.stop)
        entered, release = threading.Event(), threading.Event()

        def slow(engine, texts):
            entered.set()
            release.wait(2)
            return [[1.0, 0.0] for _ in texts]

        emb = patch("teresis.embed.OllamaEmbedder.embed", slow)
        emb.start()
        self.addCleanup(emb.stop)
        p = TeresisMemoryProvider(config={"db_path": str(self.home / "s.db"), "capture_turns": True,
                                          "embed": "ollama", "embed_model": "m"})
        p.initialize("sess", hermes_home=str(self.home), agent_identity="atlas", platform="cli")
        p.sync_turn("For future reference, we always label backups with juniper.", "Got it.")
        thread = p._capture_indexer.thread
        self.assertTrue(entered.wait(5), "the indexer never started a pass")
        threading.Timer(0.2, release.set).start()
        p.shutdown()
        self.assertFalse(thread.is_alive())


class RecallQueryRedactionTests(unittest.TestCase):
    """A credential pasted into a recall query must not reach the embedding endpoint.

    Stored content is already scrubbed at write time; the query text is the one remaining
    egress path, and it is redacted for every store user (CLI, MCP, Hermes alike).
    """

    class Recorder:
        name = "recorder:synthetic"

        def __init__(self):
            self.batches = []

        def embed(self, texts):
            self.batches.append(list(texts))
            return [[1.0, 0.0] for _ in texts]

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.recorder = self.Recorder()
        self.store = MemoryStore(Path(d.name) / "m.db", embedder=self.recorder, reranker=None)
        self.addCleanup(self.store.close)

    def test_secret_in_recall_query_is_redacted_before_embedding(self):
        self.store.remember("The juniper archive is on the shelf.", scope="user")
        credential = "sk-" + ("qa" * 25)
        hits = self.store.recall(f"is the juniper archive near {credential}", scope="user")
        self.assertTrue(self.recorder.batches, "recall never embedded the query")
        sent = [text for batch in self.recorder.batches for text in batch]
        self.assertTrue(any("[REDACTED:openai_key]" in text for text in sent), sent)
        self.assertNotIn(credential, " ".join(sent))
        # Redaction changes nothing about which memory the lexical channels find.
        self.assertTrue(any("juniper" in m.content for m in hits))

    def test_secret_in_compound_sub_query_is_redacted_before_embedding(self):
        self.store.remember("The juniper archive is on the shelf.", scope="user")
        credential = "sk-" + ("qa" * 25)
        # "compare X and Y" splits into sub-queries; every clause is scrubbed, not just the whole.
        self.store.recall(f"compare the juniper archive and {credential}?", scope="user")
        sent = [text for batch in self.recorder.batches for text in batch]
        self.assertTrue(len(sent) > 1, sent)  # the full query plus at least one clause
        self.assertNotIn(credential, " ".join(sent))
        self.assertTrue(any("[REDACTED:openai_key]" in text for text in sent), sent)

    def test_credential_free_queries_pass_through_unchanged(self):
        self.store.remember("The juniper archive is on the shelf.", scope="user")
        self.store.recall("where is the juniper archive", scope="user")
        sent = [text for batch in self.recorder.batches for text in batch]
        self.assertIn("where is the juniper archive", sent)

    def test_vector_channel_still_scores_after_redaction(self):
        memory = self.store.remember("Prefers the cobalt terminal for daily work", scope="user")
        hits = self.store.recall("cobalt terminal preference", scope="user", explain=True)
        self.assertTrue(hits and hits[0].id == memory.id)
        self.assertIn("vector", hits[0].why["channels"])


if __name__ == "__main__":
    unittest.main()
