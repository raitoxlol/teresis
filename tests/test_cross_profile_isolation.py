import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore
from teresis.store import RevisionConflict
from teresis.mcp import Server


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.tmp.name) / "m.db", embedder=None)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store.close)
        self.birch = Server(self.store, default_scope="hermes/birch")
        self.glob = Server(self.store, allow_private=True)
        self.desktop = Server(self.store)

    def test_scoped_server_cannot_touch_siblings(self):
        s = self.store
        atlas = s.remember("atlas private launch codename falcon", scope="hermes/atlas")
        s.remember("bare hermes shared lore zebra", scope="hermes")
        s.remember("birch own note about falcon", scope="hermes/birch")
        for tool in ("memory_recall", "memory_context"):
            with self.assertRaises(PermissionError):
                self.birch.call_tool(tool, {"query": "falcon", "scope": "hermes/atlas"})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_recall", {"query": "falcon", "scope": ["hermes/birch", "hermes/atlas"]})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_remember", {"content": "forged", "scope": "hermes/atlas"})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_remember", {"content": "forged", "scope": "hermes/atlas", "key": "k"})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_forget", {"scope": "hermes/atlas", "query": "falcon", "confirm": True})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_forget", {"query": "atlas private launch codename falcon",
                                                   "scope": "hermes/atlas", "confirm": True})
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_history", {"scope": "hermes/atlas"})
        self.assertIsNotNone(s.get(atlas.id))
        # inherited bare "hermes" is never reached
        _, d = self.birch.call_tool("memory_recall", {"query": "bare hermes shared lore zebra"})
        self.assertEqual(d["memories"], [])
        text, d = self.birch.call_tool("memory_recall", {"query": "birch own note about falcon"})
        self.assertEqual(len(d["memories"]), 1)
        ctx, _ = self.birch.call_tool("memory_context", {"query": "falcon"})
        self.assertNotIn("atlas", ctx)
        self.assertNotIn("zebra", ctx)
        self.assertIn("birch", ctx)

    def test_remember_own_scope_allowed(self):
        self.birch.call_tool("memory_remember", {"content": "mine", "scope": "hermes/birch/sub"})
        self.birch.call_tool("memory_remember", {"content": "shared fact", "scope": "user"})

    def test_conflicts(self):
        s = self.store
        for sc in ("hermes/atlas", "hermes/birch"):
            s.remember("deploy target is the blue cluster in region east", scope=sc)
            s.remember("deploy target is the green cluster in region east", scope=sc)
        with self.assertRaises(PermissionError):
            self.birch.call_tool("memory_conflicts", {"scope": "hermes/atlas"})
        _, d = self.birch.call_tool("memory_conflicts", {})
        self.assertTrue(d["conflicts"])
        self.assertEqual({p["newer"]["scope"] for p in d["conflicts"]}, {"hermes/birch"})
        _, d = self.glob.call_tool("memory_conflicts", {})
        self.assertEqual({p["newer"]["scope"] for p in d["conflicts"]}, {"hermes/atlas", "hermes/birch"})

    def test_forget_by_query_ambiguous_beyond_top_ten(self):
        s = self.store
        # twelve strong matches: the ambiguity must be seen even when it is ranked past ten
        ids = [s.remember(f"passport renewal appointment office number{i} {'filler ' * i}", scope="global").id
               for i in range(12)]
        _, d = self.glob.call_tool("memory_forget", {"query": "passport renewal appointment", "confirm": True})
        self.assertEqual(d["forgotten"], 0)
        self.assertTrue(all(s.get(i) is not None and s.get(i).deleted_at is None for i in ids))

    def test_forget_by_query_second_strong_ranked_eleventh(self):
        s = self.store
        for i in range(15):
            s.remember(f"passport renewal appointment unique{i}", scope="global", importance=0.9)
        _, d = self.glob.call_tool("memory_forget", {"query": "passport renewal appointment", "confirm": True})
        self.assertEqual(d["forgotten"], 0)
        self.assertLessEqual(len(d["candidates"]), 10 + 15)
        self.assertEqual(len([m for m in s.recall("", scope="global", k=100)]), 15)

    def test_confirm_forget_refuses_with_1005_pinned_partials(self):
        s = self.store
        for i in range(1005):
            s.remember(f"passport renewal partial filler{i}", scope="global", pinned=True, importance=1.0)
        a = s.remember("passport renewal appointment office downtown", scope="global")
        b = s.remember("passport renewal appointment embassy uptown", scope="global")
        _, d = self.glob.call_tool("memory_forget", {"query": "passport renewal appointment", "confirm": True})
        self.assertEqual(d["forgotten"], 0)
        self.assertIsNotNone(s.get(a.id))
        self.assertIsNotNone(s.get(b.id))

    def _foreign_successor(self):
        s = self.store
        a = s.remember("birch shared draft", scope="hermes/birch")
        b = s.remember("atlas replacement", scope="hermes/atlas")
        with s._write() as c:
            c.execute("UPDATE memories SET superseded_by=? WHERE id=?", [b.id, a.id])
        return a, b

    def test_revision_conflict_redacts_foreign_successor(self):
        a, b = self._foreign_successor()
        for call in (lambda: self.birch.call_tool("memory_update", {"id": a.id, "content": "x y z", "expected_revision": "stale"}),
                     lambda: self.birch.call_tool("memory_forget", {"id": a.id, "expected_revision": "stale"})):
            with self.assertRaises(RevisionConflict) as cm:
                call()
            self.assertNotIn(b.id, str(cm.exception))
        with self.assertRaises(RevisionConflict) as cm:
            self.glob.call_tool("memory_forget", {"id": a.id, "expected_revision": "stale"})
        self.assertIn(b.id, str(cm.exception))

    def test_hard_deleted_successor_redacted_and_revision_kept(self):
        a, b = self._foreign_successor()
        with self.store._write() as c:
            c.execute("DELETE FROM memories WHERE id=?", [b.id])
        self.assertIsNone(self.store.get(b.id))
        true_rev = self.store.get(a.id).revision
        _, d = self.birch.call_tool("memory_history", {"id": a.id})
        self.assertFalse(d["versions"][0].get("superseded_by"))
        self.assertEqual(d["versions"][0]["revision"], true_rev)
        text, d = self.birch.call_tool("memory_why", {"id": a.id})
        self.assertFalse(d["receipts"][0]["superseded_by"])
        self.assertNotIn(b.id, text)
        with self.assertRaises(RevisionConflict) as cm:
            self.birch.call_tool("memory_update", {"id": a.id, "content": "x y z", "expected_revision": "stale"})
        self.assertNotIn(b.id, str(cm.exception))

    def test_foreign_rows_do_not_hide_authorized_conflicts(self):
        s = self.store
        s.remember("deploy target is the blue cluster in region east", scope="hermes/alpha")
        s.remember("deploy target is the green cluster in region east", scope="hermes/alpha")
        for i in range(2000):
            s.remember(f"unrelated beta row {i}", scope="hermes/beta")
        alpha = Server(s, default_scope="hermes/alpha")
        _, d = alpha.call_tool("memory_conflicts", {})
        self.assertEqual({p["newer"]["scope"] for p in d["conflicts"]}, {"hermes/alpha"})
        self.assertTrue(d["conflicts"])

    def test_abstain_weak_scope_invariance(self):
        s = self.store
        s.remember("quarterly budget meeting happens near the lake office", scope="hermes/birch")
        q = "when is the quarterly budget meeting near the lake"
        before = self.birch.call_tool("memory_recall", {"query": q})[1]["memories"]
        for i in range(30):
            s.remember(f"near the lake office budget meeting quarterly variant {i} when", scope="hermes/atlas")
        after = self.birch.call_tool("memory_recall", {"query": q})[1]["memories"]
        self.assertEqual([m["id"] for m in before], [m["id"] for m in after])
        m = s.recall(q, scope="hermes/birch", inherit=False)
        a = s.abstain_weak("when does my passport expire near which date", m, scope="hermes/birch", inherit=False)
        b = s.abstain_weak("when does my passport expire near which date", m)
        self.assertIsInstance(a, list)
        self.assertIsInstance(b, list)

    def test_stats_isolated(self):
        s = self.store
        s.remember("global fact", scope="global")
        s.remember("birch fact", scope="hermes/birch")
        s.remember("atlas fact one", scope="hermes/atlas")
        old = s.remember("atlas fact two", scope="hermes/atlas")
        s.update(old.id, "atlas fact two revised")
        s.forget(s.remember("atlas gone", scope="hermes/atlas").id)
        full = self.glob.call_tool("memory_stats", {})[1]
        self.assertEqual(full["total"], 6)
        self.assertEqual(full, s.stats())
        st = self.birch.call_tool("memory_stats", {})[1]
        self.assertEqual((st["total"], st["active"], st["superseded"], st["deleted"]), (2, 2, 0, 0))
        self.assertEqual(set(st["scopes"]), {"hermes/birch", "global"})
        guarded = Server(s, default_scope="hermes/birch", scope_guard=lambda sc: sc in ("hermes/birch", "global"))
        st = guarded.call_tool("memory_stats", {})[1]
        self.assertEqual(st["total"], 2)
        self.assertEqual(s.stats(lambda sc: sc == "hermes/atlas")["superseded"], 1)

    def test_redacted_successor(self):
        s = self.store
        a = s.remember("birch shared draft", scope="hermes/birch")
        b = s.remember("atlas replacement", scope="hermes/atlas")
        with s._write() as c:
            c.execute("UPDATE memories SET superseded_by=? WHERE id=?", [b.id, a.id])
        _, d = self.birch.call_tool("memory_history", {"id": a.id})
        self.assertEqual([v["id"] for v in d["versions"]], [a.id])
        self.assertFalse(d["versions"][0].get("superseded_by"))
        text, d = self.birch.call_tool("memory_why", {"id": a.id})
        self.assertFalse(d["receipts"][0]["superseded_by"])
        self.assertNotIn(b.id, text)
        _, d = self.glob.call_tool("memory_history", {"id": a.id})
        self.assertEqual(d["versions"][0]["superseded_by"], b.id)


if __name__ == "__main__":
    unittest.main()


class DesktopScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = MemoryStore(Path(self.tmp.name) / "m.db", embedder=None)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.s.close)
        self.desktop = Server(self.s)
        self.admin = Server(self.s, allow_private=True)
        self.priv = self.s.remember("private ocelot secret plan", scope="hermes/atlas")
        self.priv2 = self.s.remember("private ocelot secret plan changed", scope="hermes/atlas", key="plan")
        self.s.remember("private ocelot secret plan other", scope="hermes/atlas", key="plan")
        self.shared = {sc: self.s.remember(f"ocelot shared note {sc}", scope=sc)
                       for sc in ("global", "user", "project/x")}

    def test_default_server_blocks_private_profiles(self):
        d = self.desktop
        for tool, args in [("memory_recall", {"query": "ocelot", "scope": "hermes/atlas"}),
                           ("memory_history", {"id": self.priv.id}),
                           ("memory_why", {"ids": [self.priv.id]}),
                           ("memory_forget", {"id": self.priv.id}),
                           ("memory_remember", {"content": "x", "scope": "hermes/atlas"})]:
            with self.assertRaises(PermissionError, msg=tool):
                d.call_tool(tool, args)
        text, _ = d.call_tool("memory_recall", {"query": "ocelot secret plan"})
        self.assertNotIn("private", text)
        _, data = d.call_tool("memory_conflicts", {})
        self.assertEqual([p for p in data["conflicts"] if p["newer"]["scope"].startswith("hermes")], [])
        st = d.call_tool("memory_stats", {})[1]
        self.assertEqual(st["total"], 3)
        self.assertFalse(any(k.startswith("hermes") for k in st["scopes"]))
        self.assertIsNotNone(self.s.get(self.priv.id))

    def test_shared_scopes_work(self):
        for sc in self.shared:
            text, _ = self.desktop.call_tool("memory_recall", {"query": "ocelot shared note", "scope": sc})
            self.assertIn(f"ocelot shared note {sc}", text)
        for sc, m in self.shared.items():
            self.desktop.call_tool("memory_history", {"id": m.id})
        self.desktop.call_tool("memory_forget", {"id": self.shared["user"].id})
        text, _ = self.desktop.call_tool("memory_recall", {"query": "ocelot shared note", "scope": "user"})
        self.assertNotIn("ocelot shared note user", text)

    def test_allow_private_reaches_everything(self):
        text, _ = self.admin.call_tool("memory_recall", {"query": "ocelot secret plan", "scope": "hermes/atlas"})
        self.assertIn("private", text)
        self.admin.call_tool("memory_history", {"id": self.priv.id})
        self.assertEqual(self.admin.call_tool("memory_stats", {})[1], self.s.stats())

    def test_explicit_profile_scope_still_works(self):
        own = Server(self.s, default_scope="hermes/atlas")
        text, _ = own.call_tool("memory_recall", {"query": "ocelot secret plan"})
        self.assertIn("private", text)
