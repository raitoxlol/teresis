import json
import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore
from teresis import sync as S


class CryptoTests(unittest.TestCase):
    def test_round_trip(self):
        payload = b'{"hello": "world"}\n' * 40
        bundle = S.encrypt(payload, "correct horse battery staple")
        self.assertEqual(bundle["format"], S.FORMAT)
        self.assertNotIn(b"hello", json.dumps(bundle).encode())
        self.assertEqual(S.decrypt(bundle, "correct horse battery staple"), payload)

    def test_wrong_passphrase_rejected(self):
        bundle = S.encrypt(b"secret", "right")
        with self.assertRaises(ValueError):
            S.decrypt(bundle, "wrong")

    def test_tampered_ciphertext_rejected(self):
        bundle = S.encrypt(b"secret", "pw")
        raw = bytearray(__import__("base64").b64decode(bundle["ciphertext"]))
        raw[0] ^= 1
        bundle["ciphertext"] = __import__("base64").b64encode(bytes(raw)).decode()
        with self.assertRaises(ValueError):
            S.decrypt(bundle, "pw")

    def test_ciphertext_is_not_plaintext(self):
        bundle = S.encrypt(b"A" * 128, "pw")
        self.assertEqual(len(__import__("base64").b64decode(bundle["ciphertext"])), 128)

    def test_passphrase_from_env(self):
        import os

        os.environ["TERESIS_TEST_KEY"] = "from-env"
        try:
            self.assertEqual(S.passphrase("TERESIS_TEST_KEY"), "from-env")
        finally:
            os.environ.pop("TERESIS_TEST_KEY", None)


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.a = MemoryStore(Path(self.d.name) / "a.db", embedder=None)
        self.b = MemoryStore(Path(self.d.name) / "b.db", embedder=None)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.d.cleanup()

    def test_insert_and_idempotent(self):
        self.b.remember("Atlas uses Postgres", scope="p")
        recs = list(self.b.export())
        self.assertEqual(S.merge(self.a, recs)["inserted"], 1)
        self.assertEqual(S.merge(self.a, recs)["inserted"], 0)
        self.assertEqual(S.merge(self.a, recs)["skipped"], 1)

    def test_replay_only_scans_new_text(self):
        self.b.remember("Already here", scope="p")
        old, = self.b.export(portable=True)
        S.merge(self.a, [old])
        new = dict(old, id="new", content="Fresh text")
        with patch.object(S._secrets, "redact_secrets", wraps=S._secrets.redact_secrets) as scan:
            plan = S.merge(self.a, [old, new], dry_run=True)
            self.assertEqual(S.merge(self.a, [old, new]), plan)
            scanned = [call.args[0] for call in scan.call_args_list]
            self.assertNotIn(old["content"], scanned)
            self.assertIn(new["content"], scanned)
        self.assertEqual((plan["skipped"], plan["inserted"]), (1, 1))
        self.assertEqual(S.merge(self.a, [old, new])["skipped"], 2)

    def test_replay_preserves_aliases_and_same_timestamp_retirement(self):
        self.b.remember("Original", scope="p", key="slot")
        rec, = self.b.export()
        S.merge(self.a, [rec])
        alias = dict(rec, hermes_source_keys=["a" * 16])
        self.assertEqual(S.merge(self.a, [alias])["skipped"], 1)
        self.assertEqual(next(self.a.export())["hermes_source_keys"], ["a" * 16])
        retired = dict(rec, superseded_by="next", superseded_at=rec["updated_at"] + 1)
        self.assertEqual(S.merge(self.a, [retired])["updated"], 1)
        self.assertEqual(next(self.a.export())["superseded_by"], "next")
        deleted = dict(rec, deleted_at=rec["updated_at"] + 2)
        self.assertEqual(S.merge(self.a, [deleted])["updated"], 1)
        self.assertIsNotNone(next(self.a.export())["deleted_at"])

    def test_invalid_replay_metadata_rolls_back_prior_update(self):
        self.b.remember("First", scope="p")
        self.b.remember("Second", scope="p")
        first, second = self.b.export()
        S.merge(self.a, [first, second])
        change = dict(first, content="Edited", updated_at=first["updated_at"] + 1)
        with self.assertRaises(TypeError):
            S.merge(self.a, [change, dict(second, meta={"invalid": object()})])
        self.assertEqual(self.a.get(first["id"]).content, first["content"])

    def test_newer_wins(self):
        m = self.a.remember("Atlas uses Postgres", scope="p", key="atlas.db")
        rec = next(r for r in self.a.export() if r["id"] == m.id)
        rec["content"] = "Atlas uses Postgres 17"
        rec["updated_at"] = rec["updated_at"] + 60
        res = S.merge(self.a, [rec])
        self.assertEqual(res["updated"], 1)
        self.assertEqual(self.a.history(scope="p", key="atlas.db")[-1].content, "Atlas uses Postgres 17")

    def test_older_is_skipped(self):
        self.a.remember("Atlas uses Postgres 17", scope="p")
        rec = next(r for r in self.a.export())
        old = {**rec, "content": "Atlas uses MySQL", "updated_at": rec["updated_at"] - 60}
        self.assertEqual(S.merge(self.a, [old])["skipped"], 1)
        self.assertEqual(self.a.get(rec["id"]).content, "Atlas uses Postgres 17")

    def test_keyed_slot_supersedes_across_machines(self):
        self.a.remember("Editor is VS Code", scope="user", key="user.editor")
        self.b.remember("Editor is Neovim", scope="user", key="user.editor")
        rec = next(r for r in self.b.export() if r["key"] == "user.editor")
        rec["updated_at"] = rec["updated_at"] + 120
        res = S.merge(self.a, [rec])
        self.assertEqual(res["superseded"], 1)
        history = self.a.history(scope="user", key="user.editor")
        self.assertEqual(len(history), 2)
        active = [m for m in history if m.superseded_by is None]
        self.assertEqual(active[0].content, "Editor is Neovim")

    def test_competing_keys_preserve_both_histories_in_either_order(self):
        # The two machines independently chose the same key. One missed an
        # edit before the two started exchanging records.
        for left_time, right_time in ((10, 20), (20, 10), (10, 10)):
            key = f"limit.{left_time}.{right_time}"
            left = dict(id=key + "a", scope="team", key=key, content="Retry up to 3 times", created_at=left_time)
            right = dict(id=key + "b", scope="team", key=key, content="Retry up to 4 times", created_at=right_time)
            winner, loser = (left, right) if left_time >= right_time else (right, left)
            for db, first, second in ((self.a, left, right), (self.b, right, left)):
                with self.subTest(key=key, first=first["id"]):
                    S.merge(db, [first])
                    before = list(db.export())
                    plan = S.merge(db, [second], dry_run=True)
                    self.assertEqual(list(db.export()), before)
                    self.assertEqual(S.merge(db, [second]), plan)
                    self.assertEqual((plan["inserted"], plan["superseded"]), (1, 1))
                    rows = db.history(scope="team", key=key)
                    self.assertEqual({r.id: r.superseded_by for r in rows},
                                     {loser["id"]: winner["id"], winner["id"]: None})
                    self.assertEqual(db.get(loser["id"]).superseded_at, winner["created_at"])
                    before = list(db.export())
                    self.assertEqual(S.merge(db, [left, right])["skipped"], 2)
                    self.assertEqual(list(db.export()), before)

    def test_batch_keeps_older_fact_as_history_and_preserves_other_scopes(self):
        older = dict(id="before", scope="team", key="port", content="Use port 80", created_at=10)
        newer = dict(id="after", scope="team", key="port", content="Use port 443", created_at=20)
        other = dict(older, id="another", scope="archive")
        for db, rows in ((self.a, [older, newer, other]), (self.b, [newer, older, other])):
            plan = S.merge(db, rows, dry_run=True)
            self.assertEqual(S.merge(db, rows), plan)
            self.assertEqual((plan["inserted"], plan["superseded"]), (3, 1))
            self.assertEqual([r.id for r in db.history("before")], ["before", "after"])
            self.assertEqual([r.id for r in db.recall("", scope="team")], ["after"])
            self.assertEqual([r.id for r in db.recall("", scope="team", as_of=15)], ["before"])
            self.assertIsNone(db.get("another").superseded_by)

    def test_null_update_time_uses_creation_time_on_restore_and_sync(self):
        rows = [dict(id=str(i), scope="team", content=f"Note {i}", created_at=10, updated_at=stamp)
                for i, stamp in enumerate((None, 0, 15))]
        self.assertEqual(self.a.import_(rows), 3)
        self.assertEqual(S.merge(self.b, rows)["inserted"], 3)
        for db in (self.a, self.b):
            self.assertEqual([db.get(str(i)).updated_at for i in range(3)], [10, 0, 15])

    def test_intermediate_value_has_one_place_in_history_even_if_it_arrives_last(self):
        rows = [dict(id=name, scope="team", key="color", content=f"Use {name}", created_at=when)
                for when, name in enumerate(("red", "green", "blue"), 1)]
        for batch in permutations(rows):
            for separate in (True, False):
                with self.subTest(order=[r["id"] for r in batch], separate=separate), \
                        MemoryStore(":memory:", embedder=None) as db:
                    for chunk in ([[r] for r in batch] if separate else [batch]):
                        plan = S.merge(db, chunk, dry_run=True)
                        self.assertEqual(S.merge(db, chunk), plan)
                    for when, expected in enumerate(rows, 1):
                        past = db.recall("", scope="team", as_of=when + 0.5)
                        self.assertEqual([r.id for r in past], [expected["id"]])
                    self.assertEqual([r.id for r in db.history("red")], ["red", "green", "blue"])

    def test_late_peer_does_not_redirect_a_local_correction(self):
        with MemoryStore(":memory:", clock=lambda: 10, embedder=None) as db:
            old = db.remember("Use red", scope="team", key="color")
            db.clock = lambda: 30
            new = db.remember("Use blue", scope="team", key="color")
            S.merge(db, [dict(id="green", scope="team", key="color", content="Use green", created_at=20)])
            self.assertEqual(db.get(old.id).superseded_by, new.id)
            self.assertEqual(db.get("green").superseded_by, new.id)

    def test_offline_corrections_end_a_shared_fact_at_its_first_replacement(self):
        for left_time, right_time in ((20, 30), (30, 20), (20, 20)):
            scope = f"team/{left_time}/{right_time}"
            self.a.clock = lambda: 10
            original = self.a.remember("Meet in London", scope=scope, key="city").id
            S.merge(self.b, self.a.export(scope=scope))
            self.a.clock, self.b.clock = lambda: left_time, lambda: right_time
            a = self.a.remember("Meet in Madrid", scope=scope, key="city").id
            b = self.b.remember("Meet in Paris", scope=scope, key="city").id
            left, right = list(self.a.export(scope=scope)), list(self.b.export(scope=scope))
            first, last = (a, b) if left_time < right_time else (b, a)
            if left_time == right_time:
                first, last = max(a, b), min(a, b)
            for db, peer in ((self.a, right), (self.b, left)):
                with self.subTest(scope=scope, db=db.path):
                    plan = S.merge(db, peer, dry_run=True)
                    self.assertEqual(S.merge(db, peer), plan)
                    self.assertEqual([r.id for r in db.history(original)], [original, first, last])
                    for when, mid in ((15, original), (25, first if left_time != right_time else last), (35, last)):
                        self.assertEqual([r.id for r in db.recall("", scope=scope, as_of=when)], [mid])
                    self.assertEqual(S.merge(db, peer)["skipped"], 2)

    def test_peers_with_different_parts_of_a_history_converge_on_exchange(self):
        rows = [dict(id=name, scope="team", key="color", content=f"Use {name}", created_at=when)
                for when, name in enumerate(("red", "green", "blue", "pink", "gray"), 1)]
        S.merge(self.a, rows[::2])
        S.merge(self.b, rows[1:])
        left, right = list(self.a.export()), list(self.b.export())
        for db, peer in ((self.a, right), (self.b, left)):
            plan = S.merge(db, peer, dry_run=True)
            self.assertEqual(S.merge(db, peer), plan)
            self.assertEqual([r.id for r in db.history("red")], [r["id"] for r in rows])
            for when, expected in enumerate(rows, 1):
                past = db.recall("", scope="team", as_of=when + 0.5)
                self.assertEqual([r.id for r in past], [expected["id"]])

    def test_relay_keeps_the_edit_time_distinct_from_when_a_peer_replaced_it(self):
        rows = [dict(id=name, scope="team", key="color", content=f"Use {name}", created_at=when)
                for when, name in enumerate(("red", "green", "blue", "pink"), 1)]
        S.merge(self.a, [rows[0], rows[2]])
        S.merge(self.b, rows[1:])
        S.merge(self.a, self.b.export())
        self.assertEqual(self.a.get("blue").updated_at, 3)
        self.assertEqual(self.a.get("blue").superseded_at, 4)
        self.assertEqual([r.id for r in self.a.recall("", scope="team", as_of=2.5)], ["green"])

    def test_dry_run_writes_nothing(self):
        self.b.remember("Atlas uses Postgres", scope="p")
        res = S.merge(self.a, list(self.b.export()), dry_run=True)
        self.assertEqual(res["inserted"], 1)
        self.assertEqual(self.a.stats()["active"], 0)

    def test_bad_records_skipped(self):
        self.assertEqual(S.merge(self.a, [{"id": "x"}, {"content": "y"}])["skipped"], 2)

    def test_merge_rebuilds_entities(self):
        self.b.remember("Atlas ships on Fly.io", scope="p")
        S.merge(self.a, list(self.b.export()))
        mem = self.a.recall("atlas", scope="p", k=1, touch=False)[0]
        self.assertTrue(self.a.entities_for(mem.id))


class BundleTests(unittest.TestCase):
    def test_export_import_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            src = MemoryStore(Path(d) / "src.db", embedder=None)
            dst = MemoryStore(Path(d) / "dst.db", embedder=None)
            try:
                src.remember("Atlas uses Postgres", scope="p", key="atlas.db")
                src.remember("Priya owns billing", scope="p")
                out = Path(d) / "bundle.json"
                info = S.export_bundle(src, out, "pw", None)
                self.assertEqual(info["memories"], 2)
                self.assertNotIn("Postgres", out.read_text())
                recs = S.read_bundle(out, "pw")
                self.assertEqual(len(recs), 2)
                self.assertEqual(S.merge(dst, recs)["inserted"], 2)
                self.assertEqual(dst.recall("atlas postgres", scope="p", k=2, touch=False)[0].content,
                                 "Atlas uses Postgres")
            finally:
                src.close()
                dst.close()

    def test_scope_filter(self):
        with tempfile.TemporaryDirectory() as d:
            src = MemoryStore(Path(d) / "src.db", embedder=None)
            try:
                src.remember("one", scope="a")
                src.remember("two", scope="b")
                out = Path(d) / "b.json"
                self.assertEqual(S.export_bundle(src, out, "pw", ["a"])["memories"], 1)
            finally:
                src.close()


if __name__ == "__main__":
    unittest.main()

class MergeTrustTests(unittest.TestCase):
    """A peer bundle is untrusted input: secrets are redacted and human provenance cannot be forged."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.a = MemoryStore(Path(self.d.name) / "a.db", embedder=None)

    def tearDown(self):
        self.a.close()
        self.d.cleanup()

    def rec(self, content, **kw):
        base = {"id": "m" + content.encode().hex()[:10], "scope": "p", "kind": "fact", "content": content,
                "created_at": 1000.0, "updated_at": 1000.0, "tags": "", "importance": 0.5}
        base.update(kw)
        return base

    def test_secrets_redacted_on_merge(self):
        raw = "The token is sk-abcdefghijklmnopqrstuvwxyz0123456789 for the deploy bot"
        S.merge(self.a, [self.rec(raw)])
        stored = self.a.get(self.rec(raw)["id"])
        self.assertIsNotNone(stored)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz0123456789", stored.content)
        self.assertIn("[REDACTED:", stored.content)

    def test_human_origin_clamped_to_import(self):
        rec = self.rec("Priya owns billing.", meta=json.dumps({"origin": "user-typed", "trust": "human"}))
        S.merge(self.a, [rec])
        stored = self.a.get(rec["id"])
        self.assertEqual(stored.meta["origin"], "import")
        self.assertEqual(stored.meta["trust"], "import")
        self.assertEqual(stored.meta["peer_origin"], "user-typed")
        # import-tier rows with clean content are still injectable: merging is the trust decision
        from teresis import provenance as prov
        self.assertEqual(prov.injectable(stored.kind, stored.content, stored.meta, stored.source)[0], True)

    def test_system_turn_stays_clamped_down(self):
        rec = self.rec("Kanban noise episode", kind="episode",
                       meta=json.dumps({"origin": "system-turn", "trust": "system"}))
        S.merge(self.a, [rec])
        stored = self.a.get(rec["id"])
        self.assertEqual(stored.meta["origin"], "system-turn")
        self.assertEqual(stored.meta["trust"], "system")
        from teresis import provenance as prov
        self.assertEqual(prov.injectable(stored.kind, stored.content, stored.meta, stored.source)[0], False)

    def test_unknown_or_missing_origin_becomes_import(self):
        rec = self.rec("some fact")
        S.merge(self.a, [rec])
        stored = self.a.get(rec["id"])
        self.assertEqual(stored.meta["origin"], "import")

    def test_local_human_provenance_survives_peer_roundtrip(self):
        # Same content synced back through a peer (which clamped it to import) must not
        # downgrade provenance verified on this machine.
        mine = self.a.remember("Atlas uses Postgres", scope="p",
                               meta={"origin": "user-typed", "trust": "human"})
        rec = next(r for r in self.a.export() if r["id"] == mine.id)
        rec["meta"] = json.dumps({"origin": "import", "trust": "import",
                                  "peer_origin": "user-typed"})
        rec["updated_at"] = rec["updated_at"] + 60
        res = S.merge(self.a, [rec])
        self.assertEqual(res["updated"], 1)
        stored = self.a.get(mine.id)
        self.assertEqual(stored.content, "Atlas uses Postgres")
        self.assertEqual(stored.meta["origin"], "user-typed")
        self.assertEqual(stored.meta["trust"], "human")
        self.assertNotIn("peer_origin", stored.meta)

    def test_peer_edit_of_human_row_drops_to_import(self):
        # A peer that rewrote the text cannot keep the human label: nobody here typed it.
        mine = self.a.remember("Atlas uses Postgres", scope="p",
                               meta={"origin": "user-typed", "trust": "human"})
        rec = next(r for r in self.a.export() if r["id"] == mine.id)
        rec["content"] = "Atlas uses Postgres 17"
        rec["updated_at"] = rec["updated_at"] + 60
        res = S.merge(self.a, [rec])
        self.assertEqual(res["updated"], 1)
        stored = self.a.get(mine.id)
        self.assertEqual(stored.content, "Atlas uses Postgres 17")
        self.assertEqual(stored.meta["origin"], "import")
        self.assertEqual(stored.meta["trust"], "import")

    def test_merged_copy_keeps_the_versions_revision(self):
        # The revision checksum covers the writer's provenance claim, so clamping must not
        # change it: one version hashes identically on the writing machine, on a merged copy,
        # and on a copy re-exported through a second merge -- or a tombstone naming it would
        # silently stop landing.
        for i, meta in enumerate((None,
                                  {"origin": "user-typed", "trust": "human"},
                                  {"origin": "assistant-tool"},
                                  {"origin": "system-turn", "trust": "system"})):
            writer = MemoryStore(Path(self.d.name) / f"w{i}.db", embedder=None)
            mid = writer.remember("Merit reviews the queue", scope="p", meta=meta).id
            original = writer.get(mid).revision
            rec = next(r for r in writer.export() if r["id"] == mid)
            S.merge(self.a, [rec])
            self.assertEqual(self.a.get(mid).revision, original, meta)
            relayed = next(r for r in self.a.export() if r["id"] == mid)
            second = MemoryStore(Path(self.d.name) / f"second{i}.db", embedder=None)
            S.merge(second, [relayed])
            self.assertEqual(second.get(mid).revision, original, meta)
            writer.close()
            second.close()

    def test_stuffed_peer_keys_do_not_rewrite_the_claim(self):
        # A human or unknown origin proves the record was never merged, so peer_* keys riding
        # along in it are stuffing: the claim is the record's own origin/trust.
        rec = self.rec("Nils runs the backups", meta=json.dumps(
            {"origin": "user-typed", "trust": "human", "peer_origin": "legacy"}))
        S.merge(self.a, [rec])
        stored = self.a.get(rec["id"])
        self.assertEqual(stored.meta["peer_origin"], "user-typed")
        self.assertEqual(stored.meta["peer_trust"], "human")

