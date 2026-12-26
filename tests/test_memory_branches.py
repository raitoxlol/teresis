import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore
from teresis.branches import RecallProbe
from teresis.hermes_capture import NATIVE


class MemoryBranchesTest(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000)
        self.addCleanup(self.store.close)
        self.scope = "project/atlas"
        self.branches = self.store.branches(self.scope)

    def test_diff_skips_decoding_identical_snapshots(self):
        self.store.remember("Atlas uses SQLite.", scope=self.scope)
        self.branches.fork("parent")
        self.branches.fork("child", parent="parent")
        with patch("teresis.branches.json.loads", side_effect=AssertionError("decoded snapshot")):
            self.assertEqual(self.branches.diff("child"), {"name": "child", "parent": "parent", "changes": []})

    def test_diff_distinguishes_edits_deletions_and_tombstones(self):
        changed, removed, tombstone, touched = [
            self.store.remember(text, scope=self.scope).id for text in (
                "Atlas uses SQLite.", "Reports run weekly.", "Deployments require approval.", "Logs rotate daily.")
        ]
        self.branches.fork("task")
        with self.store.transaction() as c:
            head = self.branches._head(c, "task")
            head[changed]["importance"] = 0.9
            del head[removed]
            head[tombstone]["deleted_at"] = 1200
            head[touched]["access_count"] += 1
            self.branches._save(c, "task", head)
        changes = {d["id"]: d for d in self.branches.diff("task")["changes"]}
        self.assertEqual(set(changes), {changed, removed, tombstone})
        self.assertEqual(changes[changed]["after"]["importance"], 0.9)
        self.assertEqual(changes[removed]["before"]["content"], "Reports run weekly.")
        self.assertIsNone(changes[removed]["after"])
        self.assertEqual(changes[tombstone]["after"]["deleted_at"], 1200)

    def test_diff_rejects_invalid_names_and_malformed_snapshot_on_either_side(self):
        self.branches.fork("task")
        for name in ("main", "bad name", "missing"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.branches.diff(name)
        for base, head in (("{", "{}"), ("{}", "{")):
            with self.store.transaction() as c:
                c.execute("UPDATE memory_branches SET base=?, head=? WHERE scope=? AND name='task'",
                          (base, head, self.scope))
            with self.subTest(base=base, head=head), self.assertRaises(json.JSONDecodeError):
                self.branches.diff("task")

    def test_fork_from_branch_and_keep_frozen_view(self):
        old = self.store.remember("The handbook describes incident escalation.", scope=self.scope).id
        self.branches.fork("parent")
        self.branches.fork("child", parent="parent")
        incoming = self.branches.remember("child", "Artifacts include detached signatures.").id
        late = self.store.remember("Local notebooks use numbered pages.", scope=self.scope).id
        self.assertEqual({m.id for m in self.branches.recall("child")}, {old, incoming})
        self.assertEqual([d["id"] for d in self.branches.diff("child")["changes"]], [incoming])
        self.assertEqual(self.branches.diff("parent")["changes"], [])
        with self.assertRaisesRegex(ValueError, "open child branches"):
            self.branches.merge("parent")
        nested = self.branches.merge("child")
        self.assertEqual(nested["target"], "parent")
        self.assertIsNone(self.store.get(incoming))
        self.assertEqual(self.branches.rollback(nested["merge_id"])["status"], "rolled_back")
        self.assertEqual(self.branches.diff("parent")["changes"], [])
        self.branches.delete("child")
        self.branches.delete("parent")
        self.assertEqual({m.id for m in self.store.recall(scope=self.scope, inherit=False)}, {old, late})

    def test_nested_fork_freezes_current_parent_head(self):
        self.branches.fork("parent")
        first = self.branches.remember("parent", "The handbook covers incident escalation.").id
        self.branches.fork("child", parent="parent")
        self.branches.remember("parent", "Artifacts include detached signatures.")
        self.assertEqual([m.id for m in self.branches.recall("child")], [first])
        self.assertEqual(self.branches.diff("child")["changes"], [])

    def test_fork_rejects_invalid_unknown_and_merged_parents(self):
        self.branches.fork("done")
        self.branches.merge("done")
        for parent, error in (("bad name", "invalid branch name"), ("missing", "unknown branch"),
                              ("done", "branch already merged")):
            with self.subTest(parent=parent), self.assertRaisesRegex(ValueError, error):
                self.branches.fork("child", parent=parent)

    def test_contradiction_uses_live_target_and_rejects_whole_merge(self):
        self.branches.fork("task")
        bad = self.branches.remember("task", "Atlas connects to Redis.", key="atlas.backend").id
        good = self.branches.remember("task", "Artifacts include detached signatures.").id
        current = self.store.remember("Atlas connects to Postgres.", scope=self.scope, key="atlas.backend").id
        result = self.branches.merge("task")
        self.assertEqual(result, {"status": "blocked", "reason": "contradiction",
                                  "conflicts": [{"incoming_id": bad, "target_id": current}]})
        self.assertIsNone(self.store.get(bad))
        self.assertIsNone(self.store.get(good))
        self.assertFalse(self.branches.list()[1]["merged"])
        self.assertEqual(len(self.branches.diff("task")["changes"]), 2)

    def test_unkeyed_negation_is_a_contradiction_even_when_staged_as_supersession(self):
        known = self.store.remember("The exporter supports pagination.", scope=self.scope).id
        self.branches.fork("task")
        new = self.branches.remember("task", "The exporter does not support pagination.").id
        self.assertEqual(self.branches.merge("task")["conflicts"], [{"incoming_id": new, "target_id": known}])
        self.assertIsNone(self.store.get(known).superseded_by)

    def test_independent_merges_do_not_duplicate_an_identical_keyed_value(self):
        self.branches.fork("first")
        self.branches.fork("second")
        key = "atlas.backend"
        first = self.branches.remember("first", "Atlas connects to SQLite.", key=key).id
        second = self.branches.remember("second", "Atlas connects to SQLite.", key=key).id
        self.assertEqual(self.branches.merge("first")["status"], "merged")
        self.assertEqual(self.branches.merge("second"), {"status": "blocked", "reason": "duplicate_key",
                                                       "conflicts": [{"incoming_id": second, "target_id": first}]})
        self.assertEqual([m.id for m in self.store.recall(scope=self.scope) if m.key == key], [first])
        self.assertEqual([d["id"] for d in self.branches.diff("second")["changes"]], [second])

    def test_recall_gate_checks_actual_top_k_offline_and_leaves_target_unchanged(self):
        old = self.store.remember("Release artifacts use a detached signature.", scope=self.scope).id
        self.branches.fork("task")
        with patch("teresis.embed.from_env", side_effect=AssertionError("must not load embedder")), \
                patch("teresis.embed.reranker_from_env", side_effect=AssertionError("must not load reranker")):
            next_id = self.branches.remember("task", "Wallpapers rotate every weekend.", replaces=old).id
            probe = RecallProbe("release artifacts signature", old, k=1)
            result = self.branches.merge("task", probes=[probe])
        self.assertEqual(result, {"status": "blocked", "reason": "recall_regression",
                                  "regressions": [{"probe": 0, "expected_id": old, "before": 1, "after": None}]})
        self.assertIsNone(self.store.get(next_id))
        self.assertIsNone(self.store.get(old).superseded_by)
        self.assertFalse(self.branches.list()[1]["merged"])
        self.assertEqual(self.branches.merge("task", probes=[RecallProbe("absent", "no-id")])["reason"],
                         "recall_regression")

    def test_merge_and_rollback_restore_recall_and_prior_version(self):
        original = self.store.remember("Release artifacts use a detached signature.", scope=self.scope).id
        self.branches.fork("task")
        new = self.branches.remember("task", "Wallpapers rotate every weekend.", replaces=original).id
        saved = self.branches.merge("task")
        self.assertEqual(saved["changed"], 2)
        self.assertEqual(self.store.get(original).superseded_by, new)
        self.assertEqual(self.store.recall("wallpapers", scope=self.scope)[0].id, new)
        self.assertEqual(self.branches.rollback(saved["merge_id"])["status"], "rolled_back")
        self.assertIsNone(self.store.get(new))
        self.assertIsNone(self.store.get(original).superseded_by)
        self.assertEqual([m.id for m in self.store.recall("signature", scope=self.scope)], [original])
        self.assertFalse(self.store.recall("wallpapers", scope=self.scope))
        with self.assertRaisesRegex(ValueError, "unknown merge id"):
            self.branches.rollback(saved["merge_id"])

    def test_rollback_does_not_overwrite_later_writes(self):
        self.branches.fork("task")
        new = self.branches.remember("task", "The release manifest lists package checksums.").id
        merge_id = self.branches.merge("task")["merge_id"]
        other = self.store.remember("Wallpaper rotation is scheduled weekly.", scope=self.scope).id
        self.assertEqual(self.branches.rollback(merge_id), {"status": "blocked", "reason": "diverged"})
        self.assertIsNotNone(self.store.get(new))
        self.assertIsNotNone(self.store.get(other))

    def test_rollback_preserves_unrelated_work_in_later_forks(self):
        old = self.store.remember("Release artifacts use detached signatures.", scope=self.scope).id
        self.branches.fork("published")
        new = self.branches.remember("published", "Wallpapers rotate every weekend.", replaces=old).id
        merge_id = self.branches.merge("published")["merge_id"]
        self.branches.fork("later")
        self.branches.fork("nested", parent="later")
        keep = self.branches.remember("nested", "The handbook describes escalation.").id
        self.assertEqual(self.branches.rollback(merge_id)["status"], "rolled_back")
        self.assertEqual({m.id for m in self.branches.recall("nested")}, {old, keep})
        self.assertEqual([d["id"] for d in self.branches.diff("nested")["changes"]], [keep])
        self.assertEqual(self.branches.merge("nested")["status"], "merged")
        self.assertEqual(self.branches.merge("later")["status"], "merged")
        self.assertIsNotNone(self.store.get(keep))
        self.assertIsNone(self.store.get(new))

    def test_main_rollback_preserves_nested_undo_for_a_dependent_of_the_withdrawn_basis(self):
        other_basis = self.store.remember("Kestrel listens on port 5500", scope=self.scope).id
        self.branches.fork("published")
        withdrawn = self.branches.remember("published", "Kestrel serves traffic on port 4400").id
        publication = self.branches.merge("published")
        self.assertEqual(publication["status"], "merged")
        self.branches.fork("later")
        text = "The Kestrel health check probes ports 4400 and 5500 every minute"
        dependent = self.branches.remember("later", text).id
        self.branches.fork("nested", parent="later")
        replacement = self.branches.remember("nested", "The runbook now uses a managed service.",
                                             replaces=dependent).id
        nested = self.branches.merge("nested")
        self.assertEqual(nested["status"], "merged")
        saved = self.store._q("SELECT undo FROM memory_branch_merges WHERE id=?", [nested["merge_id"]])[0][0]
        self.assertIn(withdrawn, saved)
        self.assertIn(other_basis, saved)

        self.assertEqual(self.branches.rollback(publication["merge_id"])["status"], "rolled_back")
        self.assertEqual(self.branches.rollback(nested["merge_id"])["status"], "rolled_back")
        self.assertEqual({m.id for m in self.branches.recall("later")}, {other_basis, dependent})
        self.assertNotIn(replacement, [m.id for m in self.branches.recall("later")])
        self.branches.delete("nested")
        self.assertEqual(self.branches.merge("later")["status"], "merged")
        self.assertEqual([r[0] for r in self.store._q("SELECT dst FROM memory_edges WHERE src=?", [dependent])],
                         [other_basis])

    def test_main_rollback_preserves_consecutive_nested_rollbacks(self):
        self.branches.fork("published")
        basis = self.branches.remember("published", "Kestrel listens on port 4400").id
        publication = self.branches.merge("published")
        self.branches.fork("later")
        self.branches.fork("first", parent="later")
        dependent = self.branches.remember("first", "The Kestrel health check probes port 4400 every minute").id
        first = self.branches.merge("first")
        self.branches.fork("second", parent="later")
        replacement = self.branches.remember("second", "The runbook now uses a managed service.",
                                             replaces=dependent).id
        second = self.branches.merge("second")

        self.assertEqual(self.branches.rollback(publication["merge_id"])["status"], "rolled_back")
        self.assertIsNone(self.store.get(basis))
        self.assertEqual(self.branches.rollback(first["merge_id"]), {"status": "blocked", "reason": "diverged"})
        self.assertEqual([m.id for m in self.branches.recall("later")], [replacement])
        self.assertEqual(self.branches.rollback(second["merge_id"])["status"], "rolled_back")
        self.assertEqual([m.id for m in self.branches.recall("later")], [dependent])
        self.assertEqual(self.branches.rollback(first["merge_id"])["status"], "rolled_back")
        self.assertEqual(self.branches.recall("later"), [])

    def test_as_of_recall_uses_publication_time_for_branch_replacement(self):
        known = self.store.remember("Release artifacts use detached signatures.", scope=self.scope).id
        self.branches.fork("parent")
        self.branches.fork("child", parent="parent")
        self.store.clock = lambda: 2000
        incoming = self.branches.remember("child", "Wallpapers rotate every weekend.", replaces=known).id
        self.store.clock = lambda: 3000
        self.assertEqual(self.branches.merge("child")["status"], "merged")
        self.store.clock = lambda: 4000
        result = self.branches.merge("parent")
        self.assertEqual(result["status"], "merged")
        for when, expected in ((2500, known), (3500, known), (4000, incoming)):
            with self.subTest(when=when):
                self.assertEqual([m.id for m in self.store.recall(scope=self.scope, as_of=when)], [expected])
        self.assertEqual(self.store.get(known).superseded_at, 4000)
        self.assertEqual(self.store.get(incoming).created_at, 4000)
        self.assertEqual(self.branches.rollback(result["merge_id"])["status"], "rolled_back")

    def test_rollback_keeps_later_branch_replacement_linked_to_restored_predecessor(self):
        old = self.store.remember("Release artifacts use detached signatures.", scope=self.scope).id
        self.branches.fork("published")
        withdrawn = self.branches.remember("published", "Wallpapers rotate every weekend.", replaces=old).id
        merge_id = self.branches.merge("published")["merge_id"]
        self.branches.fork("later")
        replacement = self.branches.remember("later", "The handbook describes escalation.", replaces=withdrawn).id
        self.branches.fork("nested", parent="later")
        self.assertEqual(self.branches.rollback(merge_id)["status"], "rolled_back")
        self.assertEqual([m.id for m in self.branches.recall("nested")], [replacement])
        self.assertEqual(self.branches.diff("nested")["changes"], [])
        self.assertIsNone(self.store.get(old).superseded_by)
        self.assertEqual(self.branches.merge("nested")["status"], "merged")
        self.assertEqual(self.branches.merge("later")["status"], "merged")
        self.assertEqual(self.store.get(old).superseded_by, replacement)
        self.assertEqual([m.id for m in self.store.recall(scope=self.scope)], [replacement])

    def test_failed_merge_transaction_rolls_back_records_and_branch_metadata(self):
        self.branches.fork("task")
        new = self.branches.remember("task", "The release manifest lists package checksums.").id
        with patch.object(self.store, "_link_entities", side_effect=RuntimeError("injected failure")):
            with self.assertRaisesRegex(RuntimeError, "injected failure"):
                self.branches.merge("task")
        self.assertIsNone(self.store.get(new))
        self.assertFalse(self.branches.list()[1]["merged"])
        self.assertEqual(self.branches.merge("task")["status"], "merged")

    def test_hard_forget_discards_retaining_branches_and_descendants(self):
        old = self.store.remember("The confidential album uses the label crabapple.", scope=self.scope).id
        self.branches.fork("parent")
        self.branches.fork("child", parent="parent")
        self.store.forget(old, hard=True)
        self.assertEqual([b["name"] for b in self.branches.list()], ["main"])
        self.assertIsNone(self.store.get(old))

    def test_published_dependency_is_revised_after_a_main_correction(self):
        basis = self.store.remember("Kestrel listens on port 4400", scope=self.scope, key="kestrel.port").id
        self.branches.fork("task")
        dependent = self.branches.remember("task", "The Kestrel health check probes port 4400 every minute").id
        query = "what port does the Kestrel health check probe"
        self.assertNotIn(dependent, [m.id for m in self.branches.recall("main", query)])
        self.assertFalse(self.store._q("SELECT 1 FROM sqlite_master WHERE name='memory_edges'"))
        self.assertEqual(self.branches.merge("task")["status"], "merged")
        self.assertEqual([tuple(row) for row in self.store._q("SELECT src, dst FROM memory_edges")],
                         [(dependent, basis)])
        fix = self.store.remember("Kestrel listens on port 6600", scope=self.scope, key="kestrel.port").id
        hits = self.store.recall(query, scope=self.scope, explain=True, touch=False)
        self.assertEqual([m.id for m in hits[:2]], [fix, dependent])
        self.assertEqual(hits[1].why["revised"]["by"], fix)

        self.branches.fork("retaining")
        self.branches.fork("nested", parent="retaining")
        self.branches.delete("nested")
        self.assertEqual([b["name"] for b in self.branches.list()], ["main", "retaining", "task"])
        self.branches.fork("nested", parent="retaining")
        self.store.forget(fix, hard=True)
        self.assertEqual([b["name"] for b in self.branches.list()], ["main"])
        self.assertFalse(self.store._q("SELECT 1 FROM memory_edges"))

    def test_nested_merge_and_rollback_preserve_write_time_dependency(self):
        basis = self.store.remember("Kestrel listens on port 4400", scope=self.scope).id
        self.branches.fork("task")
        dependent = self.branches.remember("task", "The Kestrel health check probes port 4400 every minute").id
        self.branches.fork("child", parent="task")
        fix = self.branches.remember("child", "The runbook now uses a managed service.", replaces=basis).id
        query = "what port does the Kestrel health check probe"
        self.assertEqual([m.id for m in self.branches.recall("child", query)[:2]], [fix, dependent])
        child = self.branches.merge("child")
        self.assertEqual(child["target"], "task")
        self.assertEqual([m.id for m in self.branches.recall("task", query)[:2]], [fix, dependent])
        self.assertEqual(self.branches.rollback(child["merge_id"])["status"], "rolled_back")
        self.assertEqual(self.branches.recall("task", query)[0].id, dependent)
        self.assertNotIn(fix, [m.id for m in self.branches.recall("task", query)])

        self.branches.delete("child")
        fix = self.branches.remember("task", "The runbook now uses a managed service.", replaces=basis).id
        merged = self.branches.merge("task")
        self.assertEqual(merged["status"], "merged")
        hits = self.store.recall(query, scope=self.scope, explain=True, touch=False)
        self.assertEqual([m.id for m in hits[:2]], [fix, dependent])
        self.assertEqual(hits[1].why["revised"]["by"], fix)
        self.assertEqual(self.branches.rollback(merged["merge_id"])["status"], "rolled_back")
        self.assertFalse(self.store._q("SELECT 1 FROM memory_edges"))
        self.assertIsNone(self.store.get(basis).superseded_by)
        self.assertIsNone(self.store.get(dependent))

    def test_browse_matches_worktree_including_ties_at_cutoff(self):
        with self.store.transaction() as c:
            c.executemany(
                "INSERT INTO memories(id, scope, content, content_hash, pinned, importance, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                [(mid, self.scope, mid, mid, pinned, importance, updated)
                 for mid, pinned, importance, updated in [
                     ("z", 0, .8, 1), ("a", 0, .8, 1), ("recent", 0, .8, 2),
                     ("low", 0, .1, 3), ("pin", 1, .1, 1)]])
        self.branches.fork("task")
        for name in ("main", "task"):
            with self.store._snapshot() as c:
                rows = self.branches._head(c, name)
            with self.branches._worktree(rows, 1000) as work:
                expected = self.branches._recall(work, "", 100)
            self.assertEqual([m.id for m in expected], ["pin", "recent", "z", "a", "low"])
            with patch.object(self.branches, "_worktree", side_effect=AssertionError("rebuilt index")):
                for k in (1, 3, 100):
                    for query in ("", " \t\n"):
                        self.assertEqual(self.branches.recall(name, query, k=k), expected[:k])

    def test_browse_filters_snapshot_before_limiting_and_shares_expiry_boundary(self):
        mid = self.store.remember("Atlas deployment checklist.", scope=self.scope, tags=["ops"]).id
        self.branches.fork("task")
        with self.store.transaction() as c:
            rows = self.branches._head(c, "task")
            rows[mid]["expires_at"] = 1001
            for key, change in [
                ("deleted", {"deleted_at": 0}), ("old", {"superseded_by": mid}),
                ("expired", {"expires_at": 1000}), ("candidate", {"kind": "candidate"}),
                ("native", {"source": NATIVE}), ("other", {"scope": self.scope + "/child"}),
            ]:
                rows[key] = dict(rows[mid], id=key, pinned=1, **change)
            self.branches._save(c, "task", rows)
        with self.store._snapshot():
            first = self.branches.recall("task", k=1)
            self.assertEqual([(m.id, m.tags) for m in first], [(mid, ["ops"])])
            self.store.clock = lambda: 1001
            self.assertEqual(self.branches.recall("task"), first)
        self.assertEqual(self.branches.recall("task"), [])

    def test_browse_preserves_sqlite_defaults_and_errors_for_malformed_rows(self):
        mid = self.store.remember("Atlas deployment checklist.", scope=self.scope).id
        self.branches.fork("task")
        with self.store.transaction() as c:
            rows = self.branches._head(c, "task")
            del rows[mid]["importance"]
            self.branches._save(c, "task", rows)
        self.assertEqual(self.branches.recall("task")[0].importance, 0.5)
        with self.store.transaction() as c:
            del rows[mid]["content"]
            self.branches._save(c, "task", rows)
        with self.assertRaises(sqlite3.IntegrityError):
            self.branches.recall("task")

    def test_existing_database_opens_without_branch_migration_until_used(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "memory.db"
        with MemoryStore(path, embedder=None, reranker=None) as previous:
            old = previous.remember("Release artifacts use a detached signature.", scope=self.scope).id
        with closing(sqlite3.connect(path)) as conn:
            before = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='memory_branches'").fetchone())
        with MemoryStore(path, read_only=True, embedder=None, reranker=None) as reader:
            self.assertEqual(reader.get(old).content, "Release artifacts use a detached signature.")
            self.assertEqual(reader.branches(self.scope).list()[0]["name"], "main")
        with MemoryStore(path, embedder=None, reranker=None) as current:
            branches = current.branches(self.scope)
            branches.fork("legacy-task")
            self.assertEqual([m.id for m in branches.recall("legacy-task", "signature")], [old])
            self.assertEqual(current._q("PRAGMA user_version")[0][0], before)
