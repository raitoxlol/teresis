"""Outcome feedback and the Hermes "(confirm?)" note: a stale report asks for confirmation,
and a fresh helped report clears it."""

import tempfile
import unittest
from pathlib import Path

from teresis import vault

from teresis.mcp import Server
from teresis.store import MemoryStore
from teresis.hermes import TeresisMemoryProvider

SCOPE = "hermes/strength"
FACT = "Standup is always at 09:30"


class ConfirmNoteTests(unittest.TestCase):
    def setUp(self):
        self.p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                        "rerank": "", "capture_turns": False})
        self.addCleanup(self.p.shutdown)
        self.p.initialize("synthetic", platform="cli")
        self.mid = self.p._store.remember(FACT, scope=SCOPE, kind="fact",
                                          source="hermes:memory-tool").id
        self.p._store.update(self.mid, pinned=True)

    def line(self):
        text = self.p.prefetch("what time is the standup")
        return next(l for l in text.splitlines() if self.mid in l)

    def test_no_feedback_no_note(self):
        self.assertNotIn("(confirm?)", self.line())

    def test_stale_report_adds_note(self):
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s1")
        self.assertIn("(confirm?)", self.line())

    def test_fresh_helped_clears_stale_note(self):
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s1")
        self.p._store.feedback(self.mid, True, outcome="helped", agent="b", session="s2")
        self.assertNotIn("(confirm?)", self.line())
        meta = self.p._store.get(self.mid).meta
        self.assertEqual(meta["feedback_outcomes"]["stale"], 1)  # history kept

    def test_stale_after_helped_brings_note_back(self):
        self.p._store.feedback(self.mid, True, outcome="helped", agent="b", session="s2")
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s3")
        self.assertIn("(confirm?)", self.line())


class McpFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        self.srv = Server(self.s)
        self.mid = self.s.remember(FACT, scope="project/x", kind="fact").id

    def test_outcome_without_helpful(self):
        self.srv.call_tool("memory_feedback", {"id": self.mid, "helpful": False})
        _, r = self.srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "helped",
                                                      "agent": "b", "session": "s2"})
        self.assertEqual(r["outcome"], "helped")
        self.assertNotIn("stale_count", self.s.get(self.mid).meta)

    def test_needs_helpful_or_outcome(self):
        with self.assertRaises(ValueError):
            self.srv.call_tool("memory_feedback", {"id": self.mid})


class ReviewFollowupTests(unittest.TestCase):
    def test_store_clock_used_for_confirmation_age(self):
        now = [10_000_000_000.0]
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("synthetic", platform="cli")
        p._store.clock = lambda: now[0]
        mid = p._store.remember(FACT, scope=SCOPE, kind="fact", source="hermes:memory-tool").id
        p._store.update(mid, pinned=True)
        p._store.feedback(mid, True, outcome="helped", agent="a", session="s")
        line = lambda: next(l for l in p.prefetch("what time is the standup").splitlines() if mid in l)
        self.assertNotIn("(confirm?)", line())
        now[0] += 91 * 86400
        self.assertIn("(confirm?)", line())

    def test_bad_custom_meta_does_not_break_feedback(self):
        s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(s.close)
        mid = s.remember(FACT, scope="project/x", kind="fact",
                         meta={"feedback_outcomes": "x", "wrong_here": "y"}).id
        s.feedback(mid, True)
        s.feedback(mid, False, outcome="wrong_here", agent="a")
        meta = s.get(mid).meta
        self.assertEqual(meta["feedback_outcomes"], {"helped": 1, "wrong_here": 1})
        self.assertIn(s.reporter_tag("a"), meta["wrong_here"][""])

    def test_hermes_feedback_carries_profile_and_session(self):
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("sess-1", platform="cli")
        mid = p._store.remember(FACT, scope=SCOPE, kind="fact", source="hermes:memory-tool").id
        p.handle_tool_call("memory_feedback", {"id": mid, "outcome": "helped"})
        meta = p._store.get(mid).meta
        self.assertEqual(meta["helped_agents"], [p._store.reporter_tag(f"hermes/{p._identity}")])
        self.assertEqual(meta["helped_sessions"], [p._store.reporter_tag("sess-1")])


class RecheckFollowupTests(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def test_new_wording_does_not_inherit_confirmation(self):
        mid = self.s.remember(FACT, scope="project/x", kind="fact", key="team.standup").id
        self.s.feedback(mid, True, outcome="helped", agent="a", session="s")
        new = self.s.update(mid, content="Standup is always at 11:30").id
        self.assertNotEqual(new, mid)
        meta = self.s.get(new).meta
        for k in ("last_confirmed_at", "helped_agents", "helped_sessions", "feedback_outcomes"):
            self.assertNotIn(k, meta)

    def test_malformed_counts_are_tolerated(self):
        mid = self.s.remember(FACT, scope="project/x", kind="fact",
                              meta={"feedback_outcomes": {"helped": "legacy"},
                                    "helpful_count": "x", "stale_count": [1]}).id
        self.s.feedback(mid, True)
        self.s.feedback(mid, False, outcome="stale")
        meta = self.s.get(mid).meta
        self.assertEqual(meta["feedback_outcomes"], {"helped": 1, "stale": 1})
        self.assertEqual(meta["stale_count"], 1)

    def test_hermes_ignores_caller_session(self):
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("", platform="cli")
        mid = p._store.remember(FACT, scope=SCOPE, kind="fact", source="hermes:memory-tool").id
        for sid in ("x1", "x2"):
            p.handle_tool_call("memory_feedback", {"id": mid, "outcome": "helped", "session": sid})
        self.assertNotIn("helped_sessions", p._store.get(mid).meta)


class Round3Tests(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def confirm(self, content, **kw):
        mid = self.s.remember(content, scope="project/x", kind="fact", **kw).id
        self.s.feedback(mid, True, outcome="helped", agent="a", session="s")
        return mid

    def test_sign_flip_is_a_new_wording(self):
        mid = self.confirm("Gain is -10 dB", key="audio.gain")
        new = self.s.update(mid, content="Gain is +10 dB").id
        self.assertNotIn("last_confirmed_at", self.s.get(new).meta)

    def test_vault_rekey_with_new_body_drops_feedback(self):
        mid = self.confirm("Standup is at 09:30", key="team.standup")
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        (path,) = [root / w for w in vault.export(self.s, root)["written"]]
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('key: "team.standup"', 'key: "team.meeting"')
                        .replace("09:30", "11:30"), encoding="utf-8")
        (u,) = vault.import_(self.s, root)["updates"]
        meta = self.s.get(u["new_id"]).meta
        self.assertNotIn("last_confirmed_at", meta)
        self.assertNotIn("helped_agents", meta)
        self.assertNotEqual(u["new_id"], mid)

    def test_malformed_helpful_count_and_infinity_do_not_raise(self):
        mid = self.s.remember(FACT, scope="project/x", kind="fact",
                              meta={"helpful_count": "legacy",
                                    "feedback_outcomes": {"stale": float("inf")}}).id
        r = self.s.feedback(mid, False, outcome="stale")
        self.assertEqual(r["helpful_count"], 0)
        self.assertEqual(self.s.get(mid).meta["feedback_outcomes"]["stale"], 1)


class Round4Tests(unittest.TestCase):
    def test_feedback_identities_are_redacted(self):
        s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(s.close)
        mid = s.remember(FACT, scope="project/x", kind="fact").id
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        s.feedback(mid, True, outcome="helped", agent=token, session=token)
        s.feedback(mid, False, outcome="wrong_here", agent=token)
        self.assertNotIn(token, str(s.get(mid).meta))

    def test_huge_confirmation_timestamp_is_ignored(self):
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("synthetic", platform="cli")
        mid = p._store.remember(FACT, scope=SCOPE, kind="fact", source="hermes:memory-tool",
                                meta={"last_confirmed_at": 10 ** 400}).id
        p._store.update(mid, pinned=True)
        self.assertIn(mid, p.prefetch("what time is the standup"))


class Round5Tests(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        self.mid = self.s.remember(FACT, scope="global", kind="fact").id

    def test_non_string_identities_are_dropped(self):
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        srv = Server(self.s)
        for args in ({"agent": {"x": token}}, {"session": [token]}):
            with self.assertRaises(ValueError):
                srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "helped", **args})
        self.assertNotIn("ghp_", str(self.s.get(self.mid).meta))

    def test_reporter_ids_not_readable_on_shared_memory(self):
        self.s.feedback(self.mid, True, outcome="helped", agent="hermes/alice", session="raw-sess")
        self.s.feedback(self.mid, False, outcome="wrong_here", agent="hermes/alice", where="hermes/alice")
        meta = str(self.s.get(self.mid).meta)
        import hashlib
        for secret in ("alice", "raw-sess", "hermes/alice"):
            self.assertNotIn(secret, meta)
            # An outsider cannot confirm a guess with an unkeyed hash.
            self.assertNotIn(hashlib.sha256(secret.encode()).hexdigest()[:16], meta)
        other = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(other.close)
        self.assertNotEqual(other.reporter_tag("hermes/alice"), self.s.reporter_tag("hermes/alice"))

    def test_wrong_here_keeps_reporting_scope(self):
        for scope in ("project/a", "project/b"):
            srv = Server(self.s)
            srv.write_scope = scope
            srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "wrong_here", "agent": "same"})
        wh = self.s.get(self.mid).meta["wrong_here"]
        t = self.s.reporter_tag
        # Caller-supplied agent is not identity: recorded per server scope only.
        self.assertEqual(wh[t("project/a")], {"": wh[t("project/a")][""]})
        self.assertIn(t("project/b"), wh)
        self.assertNotIn(t("same"), str(wh))
        self.assertNotIn("project/a", str(wh))

    def test_malformed_values_do_not_prompt(self):
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("synthetic", platform="cli")
        for meta in ({"last_confirmed_at": float("-inf")}, {"stale_count": "0"}):
            mid = p._store.remember(FACT + str(len(meta)) + next(iter(meta)), scope=SCOPE, kind="fact",
                                    source="hermes:memory-tool", meta=meta).id
            p._store.update(mid, pinned=True)
            line = next(l for l in p.prefetch("what time is the standup").splitlines() if mid in l)
            self.assertNotIn("(confirm?)", line)


class Round8Tests(unittest.TestCase):
    def test_tool_replies_show_counts_not_reporter_tags(self):
        s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(s.close)
        mid = s.remember(FACT, scope="global", kind="fact").id
        s.feedback(mid, True, outcome="helped", agent="hermes/alice", session="s1")
        s.feedback(mid, False, outcome="wrong_here", agent="hermes/alice", where="hermes/alice")
        _, data = Server(s).call_tool("memory_get", {"ids": [mid]})
        (m,) = data["memories"]
        self.assertNotIn(s.reporter_tag("hermes/alice"), str(m))
        self.assertNotIn(s.reporter_tag("s1"), str(m))
        self.assertEqual(m["meta"]["helped_agents_count"], 1)
        self.assertEqual(m["meta"]["helped_sessions_count"], 1)
        self.assertEqual(m["meta"]["wrong_here_count"], 1)
        # Export keeps the tags so a restore into the same database stays consistent.
        (rec,) = [r for r in s.export() if r["id"] == mid]
        self.assertEqual(rec["meta"]["helped_agents"], [s.reporter_tag("hermes/alice")])


class Round9Tests(unittest.TestCase):
    def test_wrong_here_is_bounded(self):
        from teresis.strength import MAX_IDENTITIES
        now = [1_000_000.0]
        s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(s.close)
        s.clock = lambda: now[0]
        mid = s.remember(FACT, scope="global", kind="fact").id
        for i in range(MAX_IDENTITIES + 10):
            now[0] += 1
            s.feedback(mid, False, outcome="wrong_here", agent=f"a{i}", where=f"s{i % 3}")
            s.feedback(mid, False, outcome="wrong_here", agent="x", where=f"scope{i}")
        wh = s.get(mid).meta["wrong_here"]
        self.assertLessEqual(len(wh), MAX_IDENTITIES)
        self.assertTrue(all(len(v) <= MAX_IDENTITIES for v in wh.values()))
        self.assertIn(s.reporter_tag(f"scope{MAX_IDENTITIES + 9}"), wh)  # newest kept


class TrustedIdentityTests(unittest.TestCase):
    """Only host-supplied identity feeds distinct-reporter counts."""

    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        self.mid = self.s.remember(FACT, scope="global", kind="fact").id

    def test_mcp_arguments_and_client_name_never_count(self):
        srv = Server(self.s)
        srv.client_name = "some-client"
        for i in range(5):
            srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "helped",
                                              "agent": f"agent-{i}", "session": f"sess-{i}"})
        meta = self.s.get(self.mid).meta
        self.assertEqual(meta["helpful_count"], 5)          # outcome still recorded
        self.assertIn("last_confirmed_at", meta)
        self.assertNotIn("helped_agents", meta)             # but no identity aggregation
        self.assertNotIn("helped_sessions", meta)
        from teresis.strength import prior
        self.assertEqual(prior(meta), 1.0)

    def test_legacy_helpful_call_still_works(self):
        _, r = Server(self.s).call_tool("memory_feedback", {"id": self.mid, "helpful": True})
        self.assertEqual(r["outcome"], "helped")

    def test_host_reporter_is_used_and_overrides_arguments(self):
        srv = Server(self.s)
        srv.reporter = lambda: ("hermes/p1", "sess-real")
        srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "helped",
                                          "agent": "spoof", "session": "spoof"})
        meta = self.s.get(self.mid).meta
        t = self.s.reporter_tag
        self.assertEqual(meta["helped_agents"], [t("hermes/p1")])
        self.assertEqual(meta["helped_sessions"], [t("sess-real")])
        self.assertNotIn(t("spoof"), str(meta))

    def test_hermes_ignores_model_supplied_agent(self):
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                   "rerank": "", "capture_turns": False})
        self.addCleanup(p.shutdown)
        p.initialize("sess-h", platform="cli")
        mid = p._store.remember(FACT, scope=SCOPE, kind="fact", source="hermes:memory-tool").id
        p.handle_tool_call("memory_feedback", {"id": mid, "outcome": "helped", "agent": "spoof"})
        meta = p._store.get(mid).meta
        self.assertEqual(meta["helped_agents"], [p._store.reporter_tag(f"hermes/{p._identity}")])


class _PeerMergeCase(unittest.TestCase):
    def setUp(self):
        from teresis import sync
        self.merge = sync.merge
        self.now = [1_000_000.0]
        self.src = MemoryStore(":memory:", embedder=None, reranker=None)
        self.dst = MemoryStore(":memory:", embedder=None, reranker=None)
        for st in (self.src, self.dst):
            st.clock = lambda: self.now[0]
            self.addCleanup(st.close)

    def record(self, mid):
        return next(r for r in self.src.export() if r["id"] == mid)


class PeerMergeTests(_PeerMergeCase):
    def test_peer_reporter_tags_never_enter_counts(self):
        from teresis.strength import prior
        mid = self.src.remember(FACT, scope="global", kind="fact").id
        for i in range(4):
            self.src.feedback(mid, True, outcome="helped", agent=f"a{i}", session=f"s{i}")
        self.merge(self.dst, [self.record(mid)])
        meta = self.dst.get(mid).meta
        for k in ("helped_agents", "helped_sessions", "wrong_here"):
            self.assertNotIn(k, meta)
        self.assertEqual(prior(meta), 1.0)

    def test_local_tags_kept_on_same_text_dropped_on_new_text(self):
        mid = self.src.remember(FACT, scope="global", kind="fact").id
        self.merge(self.dst, [self.record(mid)])
        self.dst.feedback(mid, True, outcome="helped", agent="local", session="ls")
        mine = self.dst.reporter_tag("local")
        self.now[0] += 10
        self.src.feedback(mid, True, outcome="helped", agent="peer", session="ps")
        res = self.merge(self.dst, [dict(self.record(mid), updated_at=self.now[0])])
        self.assertEqual(res["updated"], 1)  # the peer row really applied
        self.assertEqual(self.dst.get(mid).meta["helped_agents"], [mine])
        rec = dict(self.record(mid), content="Standup is always at 11:30", updated_at=self.now[0] + 20)
        self.merge(self.dst, [rec])
        self.assertNotIn("helped_agents", self.dst.get(mid).meta)


class PeerMergeFollowupTests(_PeerMergeCase):
    def test_count_aliases_are_never_trusted(self):
        mid = self.src.remember(FACT, scope="global", kind="fact",
                                meta={"helped_agents_count": 99, "wrong_here_count": 7}).id
        self.merge(self.dst, [self.record(mid)])
        self.assertNotIn("helped_agents_count", self.dst.get(mid).meta)
        _, data = Server(self.dst).call_tool("memory_get", {"ids": [mid]})
        self.assertNotIn("helped_agents_count", data["memories"][0].get("meta", {}))
        _, data = Server(self.src).call_tool("memory_get", {"ids": [mid]})
        self.assertNotIn("helped_agents_count", data["memories"][0].get("meta", {}))

    def test_bundle_payload_carries_no_reporter_tags(self):
        import json
        from teresis import sync
        mid = self.src.remember(FACT, scope="global", kind="fact").id
        self.src.feedback(mid, True, outcome="helped", agent="a", session="s")
        self.src.feedback(mid, False, outcome="wrong_here", agent="a", where="x")
        recs = [json.loads(l) for l in sync._payload(self.src).splitlines() if l.strip()]
        meta = next(r for r in recs if r.get("id") == mid)["meta"]
        for k in ("helped_agents", "helped_sessions", "wrong_here"):
            self.assertNotIn(k, meta)
        self.assertIn("helped_agents", next(r for r in self.src.export() if r["id"] == mid)["meta"])

    def test_same_text_sync_keeps_local_confirmation_state(self):
        mid = self.src.remember(FACT, scope="global", kind="fact").id
        self.merge(self.dst, [self.record(mid)])
        self.dst.feedback(mid, True, outcome="helped", agent="l", session="ls")
        self.dst.feedback(mid, False, outcome="stale")
        before = self.dst.get(mid).meta
        self.now[0] += 10
        self.src.update(mid, pinned=True)
        rec = self.record(mid)
        rec = dict(rec, updated_at=max(float(rec["updated_at"]), self.now[0]))
        self.assertEqual(self.merge(self.dst, [rec])["updated"], 1)
        after = self.dst.get(mid).meta
        self.assertEqual(after["stale_count"], before["stale_count"])
        self.assertEqual(after["last_confirmed_at"], before["last_confirmed_at"])


class Round12Tests(_PeerMergeCase):
    def test_cleared_stale_not_restored_by_peer(self):
        mid = self.src.remember(FACT, scope="global", kind="fact").id
        self.src.feedback(mid, False, outcome="stale")
        self.merge(self.dst, [self.record(mid)])
        self.dst.feedback(mid, True, outcome="helped")  # confirms here: stale_count cleared
        self.now[0] += 10
        self.src.update(mid, pinned=True)
        rec = self.record(mid)
        rec = dict(rec, updated_at=max(float(rec["updated_at"]), self.now[0]))
        self.assertEqual(self.merge(self.dst, [rec])["updated"], 1)
        self.assertNotIn("stale_count", self.dst.get(mid).meta)

    def test_mcp_caller_cannot_mark_verified(self):
        mid = self.dst.remember(FACT, scope="global", kind="fact").id
        srv = Server(self.dst)
        for args in ({"helpful": True, "agent": "human"}, {"outcome": "helped", "agent": "human"}):
            _, r = srv.call_tool("memory_feedback", {"id": mid, **args})
            self.assertIsNone(r["verified_at"])
        srv.client_name = "human"
        _, r = srv.call_tool("memory_feedback", {"id": mid, "helpful": True})
        self.assertIsNone(r["verified_at"])
        self.assertNotIn("verified_by", self.dst.get(mid).meta)


if __name__ == "__main__":
    unittest.main()
