"""Typed relations: closed-rule extraction, scope-safe packet admission, and rebuilds."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock

from teresis import cli
from teresis import evidence as E
from teresis import relations as R
from teresis import sync as _sync
from teresis.store import MemoryStore, SCHEMA_VERSION

SCOPE = "project/x"


class RelationExtractionTests(unittest.TestCase):
    def assert_relation(self, text, subject, predicate, object_):
        rel = R.extract(text)
        self.assertIsNotNone(rel, text)
        self.assertEqual((rel.subject, rel.predicate, rel.object), (subject, predicate, object_))

    def test_slot_to_predicate_mapping(self):
        cases = [
            ("My editor is Neovim", "user", "prefers", "neovim"),
            ("The project uses postgres", "project", "uses", "postgres"),
            ("The repository is on GitHub", "project", "uses", "github"),
            ("The service is on port 4400", "project", "listens_on", "4400"),
            ("I live in Tokyo", "user", "located_in", "tokyo"),
            ("We deploy on Fridays", "project", "scheduled_at", "fridays"),
            ("The backup runs every 6 hours", "project", "scheduled_at", "6"),
            ("Standup is at 9am", "project", "scheduled_at", "9am"),
        ]
        for text, subject, predicate, object_ in cases:
            with self.subTest(text=text):
                self.assert_relation(text, subject, predicate, object_)

    def test_slots_without_a_predicate_class_abstain(self):
        self.assertIsNone(R.extract("The project uses python 3.12"))
        self.assertIsNone(R.extract("The import floor 3 is mandatory"))

    def test_negated_claims_abstain(self):
        self.assertIsNone(R.extract("My editor is not Vim"))
        self.assertIsNone(R.extract("We no longer deploy on Fridays"))

    def test_unmatched_text_abstains(self):
        self.assertIsNone(R.extract("The weather is mild today"))
        self.assertIsNone(R.extract(""))


class RelationStoreAndPacketTests(unittest.TestCase):
    def store(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(store.close)
        return store

    def remember(self, store, content, *, scope=SCOPE, kind="fact", meta=None, source="hermes:memory-tool"):
        return store.remember(content, scope=scope, kind=kind, source=source,
                              meta=meta if meta is not None else {"origin": "user-explicit-tool"}).id

    def packet(self, store, query, *, scopes=(SCOPE,), limit=6, budget=700):
        return E.build_packet(store, query, list(scopes), limit=limit, budget=budget,
                              options=E.PacketOptions(episodes=False))

    def test_write_time_extraction_stores_tuple_not_content(self):
        store = self.store()
        mid = self.remember(store, "My editor is Neovim", scope="user")
        rows = store.relations("user")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["subject"], row["predicate"], row["object"]), ("user", "prefers", "neovim"))
        self.assertEqual(row["evidence_id"], mid)
        self.assertNotIn("content", row)
        self.assertEqual(row["id"], R.relation_id(mid, "prefers", "user", "neovim"))

    def test_import_path_extracts_relations(self):
        source = self.store()
        mid = self.remember(source, "The project uses postgres")
        records = list(source.export())
        target = self.store()
        self.assertEqual(target.import_(records), 1)
        rows = target.relations(SCOPE)
        self.assertEqual([(r["evidence_id"], r["predicate"], r["object"]) for r in rows],
                         [(mid, "uses", "postgres")])

    def test_sync_merge_extracts_relations(self):
        source = self.store()
        mid = self.remember(source, "The project uses postgres")
        target = self.store()
        counts = _sync.merge(target, list(source.export()))
        self.assertEqual(counts["inserted"], 1)
        rows = target.relations(SCOPE)
        self.assertEqual([(r["evidence_id"], r["predicate"], r["object"]) for r in rows],
                         [(mid, "uses", "postgres")])

    def test_availability_intent_admits_scheduled_evidence_without_lexical_overlap(self):
        store = self.store()
        mid = self.remember(store, "Standup is at 9am")
        packet = self.packet(store, "when is the meeting?")
        self.assertIn(mid, packet.ids)
        item = next(it for it in packet.items if it.id == mid)
        self.assertEqual((item.role, item.reason), (E.ROLE_LINKED, E.LINKED_RELATION))
        self.assertIn("Standup is at 9am", packet.text)

    def test_non_matching_intent_does_not_admit_relation(self):
        store = self.store()
        mid = self.remember(store, "Standup is at 9am")
        packet = self.packet(store, "what editor do I prefer?")
        self.assertNotIn(mid, packet.ids)

    def test_unclassifiable_query_admits_no_relation(self):
        store = self.store()
        mid = self.remember(store, "Standup is at 9am")
        packet = self.packet(store, "what color is the dashboard?")
        self.assertNotIn(mid, packet.ids)
        self.assertEqual(packet.items, [])

    def test_usage_intent_admits_uses_and_listens_on(self):
        store = self.store()
        db = self.remember(store, "The project uses postgres")
        port = self.remember(store, "The service is on port 4400")
        packet = self.packet(store, "what framework does the api run on?")
        self.assertIn(db, packet.ids)
        self.assertIn(port, packet.ids)
        self.assertTrue(all(it.reason == E.LINKED_RELATION for it in packet.items))

    def test_forget_hides_relation_immediately_without_rebuild(self):
        store = self.store()
        mid = self.remember(store, "Standup is at 9am")
        self.assertIn(mid, self.packet(store, "when is the meeting?").ids)
        self.assertEqual(store.forget(mid), 1)
        self.assertNotIn(mid, self.packet(store, "when is the meeting?").ids)
        self.assertEqual(store.relations(SCOPE), [])

    def test_superseded_evidence_hides_its_relation(self):
        store = self.store()
        old = self.remember(store, "Standup is at 9am")
        new = store.update(old, "Standup is at 10am").id
        packet = self.packet(store, "when is the meeting?")
        self.assertNotIn(old, packet.ids)
        self.assertIn(new, packet.ids)
        rows = store.relations(SCOPE)
        self.assertEqual([r["object"] for r in rows], ["10am"])
        self.assertEqual(rows[0]["evidence_id"], new)

    def test_candidate_quarantined_and_episode_rows_yield_no_relations(self):
        store = self.store()
        self.remember(store, "Standup is at 9am", kind="candidate",
                      meta={"origin": "auto-candidate"}, source="hermes:auto-extract")
        self.remember(store, "We deploy on Fridays", source="hermes:auto-extract",
                      meta={"origin": "auto-candidate"})
        self.remember(store, "User: Standup is at 9am\nAssistant: noted", kind="episode", source="hermes:cli")
        self.assertEqual(store.relations(SCOPE), [])
        self.assertEqual(store._q("SELECT count(*) FROM relations")[0][0], 0)

    def test_scope_isolation(self):
        store = self.store()
        mid = self.remember(store, "Standup is at 9am", scope="project/a")
        packet = self.packet(store, "when is the meeting?", scopes=("project/b",))
        self.assertNotIn(mid, packet.ids)
        self.assertEqual(store.relations("project/b"), [])
        self.assertEqual(len(store.relations("project/a")), 1)

    def test_graph_only_merges_authorized_scopes(self):
        from teresis.mcp import Server

        store = self.store()
        self.remember(store, "Alina owns Private", scope="project/y")
        self.remember(store, "Alina owns Parent", scope="project")
        first = self.remember(store, "Alina owns Atlas", scope=SCOPE)
        second = self.remember(store, "Alina owns Beacon", scope="global")
        server = Server(store, default_scope=SCOPE, scope_guard=lambda sc: sc in (SCOPE, "global"))
        _, result = server.call_tool("memory_graph", {"scope": SCOPE})
        self.assertEqual([r["evidence_id"] for r in result["relations"]], [first, second])
        self.assertEqual(store.relations([], inherit=False), [])
        many = [SCOPE, "global"] + [f"other/{i}" for i in range(520)]
        self.assertEqual(store.relations(many, inherit=False, predicates=["owns"]), result["relations"])

    def test_packet_cap_budget_and_determinism(self):
        store = self.store()
        ids = [
            self.remember(store, "Alpha sync is at 9am"),
            self.remember(store, "Beta review is at 10am"),
            self.remember(store, "Gamma planning is at 11am"),
        ]
        packet = self.packet(store, "when are meetings?", limit=2)
        self.assertLessEqual(len(packet.items), 2)
        self.assertEqual(len(packet.items), 2)
        self.assertTrue(all(it.role == E.ROLE_LINKED for it in packet.items))
        self.assertTrue(set(packet.ids) <= set(ids))
        again = self.packet(store, "when are meetings?", limit=2)
        self.assertEqual(again.to_dict(), packet.to_dict())

        cramped = self.packet(store, "when are meetings?", budget=1)
        self.assertEqual(cramped.items, [])
        self.assertTrue(any(d.reason == E.OVER_BUDGET for d in cramped.dropped))

    def test_rebuild_is_idempotent(self):
        store = self.store()
        self.remember(store, "The project uses postgres")
        with store._write() as c:  # simulate a store written before relations existed
            c.execute("DELETE FROM relations")
        first = store.rebuild_relations()
        second = store.rebuild_relations()
        self.assertEqual(first["inserted"], 1)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(first["relations"], second["relations"])
        self.assertEqual(len(store.relations(SCOPE)), 1)

    def test_schema_upgrade_adds_relations_and_rebuild_backfills(self):
        import sqlite3

        path = os.path.join(tempfile.mkdtemp(), "legacy.db")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        store = MemoryStore(path, embedder=None, reranker=None)
        mid = self.remember(store, "The project uses postgres")
        store.close()
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.execute("DROP TABLE relations")
            conn.execute("PRAGMA user_version=3")
            conn.commit()
        store = MemoryStore(path, embedder=None, reranker=None)
        self.addCleanup(store.close)
        self.assertEqual(store._q("PRAGMA user_version")[0][0], SCHEMA_VERSION)
        self.assertEqual(store.relations(SCOPE), [])
        self.assertEqual(store.rebuild_relations()["inserted"], 1)
        self.assertEqual(store.relations(SCOPE)[0]["evidence_id"], mid)

    def test_parent_scope_relation_is_visible_in_child_chain(self):
        store = self.store()
        mid = self.remember(store, "The project uses postgres", scope="project")
        packet = self.packet(store, "what database does the service use?", scopes=(SCOPE,))
        self.assertIn(mid, packet.ids)

    def test_demoted_candidate_is_not_admitted_even_if_a_relation_exists(self):
        store = self.store()
        mid = self.remember(store, "The project uses postgres")
        self.assertEqual(len(store.relations(SCOPE)), 1)
        store.update(mid, kind="candidate")
        packet = self.packet(store, "what database does the service use?")
        self.assertNotIn(mid, packet.ids)
        drop = next(d for d in packet.dropped if d.id == mid and d.stage == E.ROLE_LINKED)
        self.assertEqual(drop.reason, "candidate")


class RelationCliTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = os.path.join(self.dir, "m.db")
        store = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            self.mid = store.remember("My editor is Neovim", scope="user", source="hermes:memory-tool",
                                      meta={"origin": "user-explicit-tool"}).id
        finally:
            store.close()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        env = {k: v for k, v in os.environ.items() if not k.startswith("TERESIS_")}
        with unittest.mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_relations_lists_scope_chain(self):
        rc, out, err = self.run_cli("relations", "--db", self.db, "-s", "user")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("user -[prefers]-> neovim", out)
        self.assertIn(self.mid, out)

    def test_relations_json_and_rebuild(self):
        rc, out, _ = self.run_cli("relations", "--db", self.db, "-s", "user", "--json")
        self.assertEqual(rc, 0)
        rows = json.loads(out)
        self.assertEqual(rows[0]["evidence_id"], self.mid)
        for _ in range(2):
            rc, out, _ = self.run_cli("relations", "rebuild", "--db", self.db, "--json")
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["inserted"], 0)


if __name__ == "__main__":
    unittest.main()
