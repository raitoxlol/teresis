"""Round 2 review regressions: recall isolation and bookkeeping.

Findings covered: 9 (private scopes influence another profile's recall), 10 (shared words cause
false corrections), 11 (read-only Hermes contexts write recall bookkeeping)."""

from __future__ import annotations

import json
import unittest

from teresis.hermes import TeresisMemoryProvider
from teresis.store import MemoryStore

from .helpers import ScenarioCase


# --------------------------------------------------------------------------- finding 9
class R2ReviewScopeIsolation(ScenarioCase):

    QUERY = "redis cache eviction"
    BOB = [
        "Redis holds the session store; redis restarts drop logins",
        "Cache eviction on the CDN uses an LRU policy",
        "The redis cache is sized at 2 GB",
        "Eviction alerts page the on-call engineer",
        "Redis runs on the db host next to Postgres",
        "Our cache warms itself after every deploy",
    ]

    def bob_ids(self, s: MemoryStore) -> list[str]:
        return [m.id for m in s.recall(self.QUERY, scope="hermes/bob", k=6, touch=False)]

    def test_alice_private_rows_do_not_change_bob_recall(self):
        s = self.open_store()
        for text in self.BOB:
            s.remember(text, scope="hermes/bob")
        before = self.bob_ids(s)
        self.assertTrue(before)
        for i in range(300):
            s.remember(f"Alice note {i}: redis instance r{i} handles queue shard {i} for tenant t{i}",
                       scope="hermes/alice")
        after = self.bob_ids(s)
        self.assertEqual(after, before, "rows in hermes/alice changed what hermes/bob recalls")

    def test_alice_private_rows_do_not_change_bob_prefetch_packet(self):
        s = self.open_store()
        for text in self.BOB:
            s.remember(text, scope="hermes/bob")
        s.close()

        def packet_ids() -> list[str]:
            home = self.tmp / "hermes-bob"
            home.mkdir(exist_ok=True)
            p = TeresisMemoryProvider(config={"db_path": self.db})
            p.initialize("sess-bob", hermes_home=str(home), agent_identity="bob", platform="cli",
                         agent_context="primary")
            try:
                return list(p.build_packet(self.QUERY).ids)
            finally:
                p.shutdown()

        before = packet_ids()
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            for i in range(300):
                s.remember(f"Alice note {i}: redis instance r{i} handles queue shard {i} for tenant t{i}",
                           scope="hermes/alice")
        finally:
            s.close()
        self.assertEqual(packet_ids(), before, "rows in hermes/alice changed Bob's prefetch packet")


# --------------------------------------------------------------------------- finding 10
class R2ReviewFalseCorrection(ScenarioCase):

    ANALYTICS = "The analytics service is deployed on Fly"

    def _seed(self, billing: str) -> tuple[MemoryStore, str]:
        s = self.open_store()
        aid = s.remember(self.ANALYTICS, scope="project/ops").id
        s.remember(billing, scope="project/ops")
        return s, aid

    def check(self, billing: str) -> None:
        s, aid = self._seed(billing)
        meta = s.get(aid).meta
        self.assertNotIn("corrected_by", meta, f"{billing!r} was linked as a correction of {self.ANALYTICS!r}")
        self.assertFalse(meta.get("conflicts_with"))
        top = s.recall("where is the analytics service deployed", scope="project/ops", k=3, touch=False)
        self.assertTrue(top)
        self.assertEqual(top[0].id, aid, "the still-true analytics memory is no longer first")

    def test_billing_moved_off_fly_does_not_demote_analytics(self):
        self.check("We moved the billing deploy off Fly to Hetzner")

    def test_billing_moved_from_fly_does_not_demote_analytics(self):
        self.check("We moved the billing service deploy from Fly to Hetzner")


# --------------------------------------------------------------------------- finding 11
class R2ReviewReadOnlyContexts(ScenarioCase):

    TEXT = "The atlas on-call rotation changes on Mondays"

    def counts(self, mid: str) -> tuple[int, float | None]:
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            m = s.get(mid)
            return m.access_count, m.accessed_at
        finally:
            s.close()

    def run_context(self, ctx: str) -> None:
        seed = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            mid = seed.remember(self.TEXT, scope="hermes/atlas").id
        finally:
            seed.close()
        before = self.counts(mid)
        home = self.tmp / f"hermes-{ctx}"
        home.mkdir()
        p = TeresisMemoryProvider(config={"db_path": self.db})
        p.initialize(f"sess-{ctx}", hermes_home=str(home), agent_identity="atlas", platform="cli",
                     agent_context=ctx)
        self.addCleanup(p.shutdown)
        p.prefetch("when does the atlas on-call rotation change")
        res = json.loads(p.handle_tool_call("memory_recall", {"query": "atlas on-call rotation"}))
        self.assertNotIn("error", res, res)
        self.assertIn(mid, json.dumps(res), "recall did not find the seeded memory")
        p.handle_tool_call("memory_context", {"query": "atlas on-call rotation"})
        p.shutdown()
        self.assertEqual(self.counts(mid), before,
                         f"a read-only {ctx} context wrote recall bookkeeping (access count / accessed_at)")

    def test_subagent_recall_writes_no_bookkeeping(self):
        self.run_context("subagent")

    def test_cron_recall_writes_no_bookkeeping(self):
        self.run_context("cron")

    def test_flush_recall_writes_no_bookkeeping(self):
        self.run_context("flush")


if __name__ == "__main__":
    unittest.main()
