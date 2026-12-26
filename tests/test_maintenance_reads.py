"""Scope, order and limits for the read-only maintenance views."""

import random
import unittest
from unittest.mock import patch

from teresis import MemoryStore, dream, review
from teresis.store import DAY


class MaintenanceReads(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.store = MemoryStore(":memory:", clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)

    def test_conflicts_match_all_pairs_across_scopes_and_thresholds(self):
        rng = random.Random(14)
        rows = []
        for i in range(120):
            words = rng.sample([f"term{n}" for n in range(20)], rng.randrange(1, 15))
            rows.append({"id": f"row{i}", "scope": ["a", "b", "c"][i % 3],
                         "content": " ".join(words), "key": "host" if i % 5 == 0 else None,
                         "created_at": self.now - i})
        self.store.import_(rows)
        for low, high in ((0.3, 0.9), (0, 0.25), (0.5, 1.1)):
            expected = []
            for i, a in enumerate(rows):
                if a["scope"] == "c":
                    continue
                left = set(a["content"].split())
                for b in rows[i + 1:]:
                    if a["scope"] != b["scope"] or (a["key"] and a["key"] == b["key"]):
                        continue
                    right = set(b["content"].split())
                    score = len(left & right) / len(left | right)
                    if len(left & right) >= 2 and low <= score < high:
                        expected.append((round(score, 3), a["id"], b["id"]))
            expected.sort(key=lambda pair: -pair[0])
            self.assertGreater(len(expected), 20)
            for limit in (1, 20, 5000):
                pairs = self.store.conflicts(limit=limit, low=low, high=high, allowed=lambda s: s != "c")
                actual = [(p["similarity"], p["newer"]["id"], p["older"]["id"]) for p in pairs]
                self.assertEqual(actual, expected[:limit])

    def test_conflict_ties_skip_dismissals_before_limiting(self):
        self.store.import_([
            {"id": f"row{i}", "scope": "team", "content": f"Atlas server build {i}",
             "created_at": self.now - i}
            for i in range(100)
        ])
        self.store.dismiss_conflict("row1", "row0")
        self.store.dismiss_conflict("row0", "row2")
        self.assertEqual([(p["newer"]["id"], p["older"]["id"]) for p in self.store.conflicts(limit=3)],
                         [("row0", "row3"), ("row0", "row4"), ("row0", "row5")])
        self.assertEqual(self.store.conflicts(limit=0), [])
        self.assertEqual(len(self.store.conflicts(limit=-1)), 0)

    def test_conflict_order_is_independent_of_pins_at_the_same_timestamp(self):
        self.store.import_({"id": f"r{i}", "scope": "project/atlas", "content": f"Atlas server port {5000+i}",
                            "created_at": self.now, "pinned": i == 2} for i in range(3))
        for pairs in (self.store.conflicts("project/atlas", limit=1),
                      dream.digest(self.store, scope="project/atlas", limit=1)["conflicts"]):
            self.assertEqual((pairs[0]["newer"]["id"], pairs[0]["older"]["id"]), ("r0", "r1"))

    def test_dream_duplicate_threshold_order_and_boundaries(self):
        text = "atlas nightly staging server deploys backup snapshots before dawn weekday"
        self.store.import_([
            {"id": mid, "scope": scope, "content": body, "kind": kind, "key": key,
             "created_at": self.now - i}
            for i, (mid, scope, kind, key, body) in enumerate([
                ("first", "team", "fact", None, text),
                ("other-scope", "other", "fact", None, text),
                ("other-kind", "team", "preference", None, text),
                ("other-key", "team", "fact", "deploy", text),
                ("permuted", "team", "fact", None, text.replace("atlas nightly", "nightly atlas")),
                ("second", "team", "fact", None, text + " automatically"),
                ("third", "team", "fact", None, text),
            ])
        ])
        pairs = dream.digest(self.store)["duplicates"]
        self.assertEqual([(p["older"]["id"], p["newer"]["id"], p["similarity"]) for p in pairs],
                         [("second", "first", 0.9), ("third", "first", 1.0), ("third", "second", 0.9)])
        self.assertEqual(dream.digest(self.store, limit=2)["duplicates"], pairs[:2])

    def test_dream_skips_impossible_template_pairs_but_keeps_exact_threshold(self):
        shared = "atlas nightly staging server deploy backup snapshot dawn weekday cluster " \
                 "tenant database migration archive storage durable verified replica"
        self.store.import_([
            {"id": scope + suffix, "scope": scope, "content": body + " " + suffix,
             "created_at": self.now - i}
            for scope, body in [("short", shared.rsplit(" ", 1)[0]), ("long", shared)]
            for i, suffix in enumerate(("alpha", "bravo", "charlie"))
        ])
        # A substitution gives 17/19 or 18/20. Only the latter can qualify.
        with patch.object(dream, "jaccard", wraps=dream.jaccard) as score:
            pairs = dream.digest(self.store)["duplicates"]
        self.assertEqual(score.call_count, 3)
        self.assertEqual([(p["older"]["id"], p["newer"]["id"], p["similarity"]) for p in pairs],
                         [("longbravo", "longalpha", 0.9), ("longcharlie", "longalpha", 0.9),
                          ("longcharlie", "longbravo", 0.9)])

    def test_dream_duplicate_reports_must_agree_on_numbers(self):
        template = ("Atlas nightly staging database backup runs before dawn on weekdays and writes "
                    "verified snapshots into durable shared storage for disaster recovery using build {}")
        self.store.import_([
            {"id": mid, "scope": "team", "kind": "fact", "content": template.format(build),
             "created_at": self.now - i}
            for i, (mid, build) in enumerate([("first", 42), ("different", 43), ("same", 42)])
        ])
        pairs = dream.digest(self.store)["duplicates"]
        self.assertEqual([(p["older"]["id"], p["newer"]["id"]) for p in pairs], [("same", "first")])

    def test_dream_uses_history_for_changes_but_only_live_rows_for_review(self):
        def record(mid, days, **changes):
            return {"id": mid, "scope": "team", "content": f"version {mid}", "kind": "candidate",
                    "key": "build", "created_at": self.now - days * DAY, **changes}

        self.store.import_([
            record("start", 9, superseded_at=self.now - 7 * DAY, superseded_by="middle"),
            record("middle", 7, superseded_at=self.now - DAY, superseded_by="end"),
            record("end", 1),
            record("other", 1, scope="other", superseded_at=self.now, superseded_by="end"),
            record("expired", 3, expires_at=self.now),
            record("deleted", 5, deleted_at=self.now, superseded_at=self.now, superseded_by="end"),
            record("deleted-at-epoch", 5, deleted_at=0),
            record("legacy", 4, kind="fact", source="hermes:auto-extract"),
            record("promoted", 6, kind="fact", source="hermes:auto-extract", meta={"promoted_by": "review"}),
            record("episode", 2, kind="episode", source="hermes:auto-extract"),
        ])
        self.assertEqual([r["id"] for r in review.queue(self.store)], ["legacy", "end"])
        provenance = review.report(self.store)
        self.assertEqual([r["id"] for r in provenance["queue"]], ["legacy", "end"])
        self.assertEqual(provenance["by_kind"], {"candidate": 1, "fact": 2, "episode": 1})
        report = dream.digest(self.store, allowed=lambda scope: scope == "team")
        self.assertEqual([r["id"] for r in report["candidates"]], ["end", "legacy"])
        self.assertEqual([(r["older"]["id"], r["newer"]["id"]) for r in report["changes"]],
                         [("middle", "end"), ("start", "middle")])
        self.assertEqual(dream.digest(self.store, limit=1)["changes"], report["changes"][:1])
        self.assertEqual(dream.digest(self.store, days=6)["changes"], report["changes"][:1])
        self.assertEqual(dream.digest(self.store, days=10**400, limit=10**20)["changes"], report["changes"])

    def test_dream_filters_each_scope_before_limiting_changes(self):
        for scope, age in (("readable", 1), ("private", 0)):
            self.store.import_([
                {"id": f"{scope}-old", "scope": scope, "key": "host", "content": "old host",
                 "created_at": self.now - DAY, "superseded_by": scope, "superseded_at": self.now - age},
                {"id": scope, "scope": scope, "key": "host", "content": "new host",
                 "created_at": self.now - age},
            ])
        self.assertEqual(dream.digest(self.store, limit=1)["changes"][0]["newer"]["id"], "private")
        report = dream.digest(self.store, limit=1, allowed=lambda scope: scope == "readable")
        self.assertEqual([r["newer"]["id"] for r in report["changes"]], ["readable"])
