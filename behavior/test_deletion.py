"""Deletion: hard forget leaves no trace, soft delete stays out of exports, tombstones survive sync,
and forget-by-description never deletes the wrong thing."""

from __future__ import annotations

import json
import unittest

from .helpers import ScenarioCase


class DeletionScenarios(ScenarioCase):

    def test_confirmed_forget_keeps_a_single_contradictory_match(self):
        srv = self.server()
        for i, (saved, query) in enumerate((
            ("Run the backup before deployment", "Run the backup after deployment"),
            ("Turn on automatic backups", "Turn off automatic backups"),
            ("Do not send launch notifications", "Send launch notifications"),
            ("Atlas production database port 6600", "Atlas production database port 4400"),
            ("Production server limit < 50", "Production server limit > 50"),
            ("Alice owes Bob 500 dollars", "Bob owes Alice 500 dollars"),
        )):
            with self.subTest(query=query):
                scope = f"project/case{i}"
                mid = self.remember(srv, saved, scope=scope)
                _, data = self.call(srv, "memory_forget", {"query": query, "scope": scope, "confirm": True})
                self.assertEqual(data["forgotten"], 0)
                self.assertEqual([c["id"] for c in data["candidates"]], [mid])
                self.assertEqual(self.open_store().get(mid).content, saved)

    def test_confirmed_forget_allows_a_partial_description_and_matching_numbers(self):
        srv = self.server()
        for saved, query in (("The upload script is /opt/tools/upload", "upload script"),
                             ("Atlas production database port 6600", "Atlas database 6600")):
            mid = self.remember(srv, saved)
            _, data = self.call(srv, "memory_forget", {"query": query, "confirm": True})
            self.assertEqual(data["id"], mid)
            self.assertIsNone(self.open_store().get(mid))

    def test_hard_forget_leaves_no_trace_in_db_wal_or_export(self):
        """Given a distinctive fact saved over MCP (and updated once, so it has history),
        when memory_forget runs with its default (hard) mode,
        then neither the text nor its old version appears in the DB file, the -wal file, or `teresis export`."""
        srv = self.server()
        mid = self.remember(srv, "The garage code word is marmalade-quokka-4417")
        _, upd = self.call(srv, "memory_update", {"id": mid, "content": "The garage code word is pumpernickel-ibis-9902"})
        self.call(srv, "memory_remember", {"content": "The porch light is on a timer"})
        _, res = self.call(srv, "memory_forget", {"id": upd["id"]})
        self.assertGreaterEqual(res["forgotten"], 1)

        raw = self.db_bytes()  # while the server's connection is still open
        for needle in (b"marmalade-quokka-4417", b"pumpernickel-ibis-9902", b"quokka", b"pumpernickel"):
            self.assertNotIn(needle, raw)
        out = self.cli_ok("export").stdout
        self.assertNotIn("quokka", out)
        self.assertNotIn("pumpernickel", out)
        self.assertIn("porch light", out)

    def test_soft_deleted_memory_is_left_out_of_default_export(self):
        """Given a memory soft-deleted with hard=false,
        when the user runs `teresis export`,
        then it is not in the output; and `teresis export --include-deleted` does include it."""
        srv = self.server()
        mid = self.remember(srv, "The old VPN endpoint was vpn-legacy.example.net")
        self.remember(srv, "The current VPN endpoint is vpn.example.net")
        self.call(srv, "memory_forget", {"id": mid, "hard": False})

        out = self.cli_ok("export").stdout
        self.assertNotIn("vpn-legacy", out)
        self.assertIn("vpn.example.net", out)
        full = self.cli_ok("export", "--include-deleted").stdout
        self.assertIn("vpn-legacy", full)
        recs = [json.loads(line) for line in full.splitlines() if line.strip()]
        self.assertTrue(any(r["id"] == mid and r.get("deleted_at") for r in recs))

    def test_hard_forget_survives_merge_from_a_stale_peer_that_still_has_the_row(self):
        """Given machines A and B share a memory, and A hard-forgets it while B is offline,
        when A runs `teresis sync merge --from B.db` with B's stale copy,
        then the memory stays absent on A (recall, export and raw DB bytes)."""
        a_db, b_db = self.db, str(self.tmp / "peer-b.db")
        a = self.open_store(a_db)
        doomed = a.remember("My therapist's name is Dr. Okonkwo-Lindqvist", scope="user").id
        a.remember("My running shoes are size 44", scope="user")
        b = self.open_store(b_db)
        b.import_(list(a.export()))
        b.close()

        srv = self.server(a_db)
        self.call(srv, "memory_forget", {"id": doomed})
        self.cli_ok("sync", "merge", "--from", b_db, db=a_db)

        _, mems = self.recall(srv, "what is my therapist's name", scope="user")
        self.assertFalse([m for m in mems if "Okonkwo" in m["content"]])
        self.assertNotIn("Okonkwo", self.cli_ok("export", db=a_db).stdout)
        self.assertNotIn(b"Okonkwo", self.db_bytes(a_db))
        self.assertIn("My running shoes are size 44", self.active_contents(a_db))

    def test_forget_by_description_without_confirm_deletes_nothing_and_lists_candidates(self):
        """Given several memories, two of them about the dentist,
        when memory_forget is called with only a `query` describing them,
        then nothing is deleted and the reply lists the matching candidates with their ids."""
        srv = self.server()
        d1 = self.remember(srv, "My dentist appointment is on March 3rd")
        d2 = self.remember(srv, "The dentist's office is on Elm Street")
        self.remember(srv, "My bike lock combination hint is the house number")
        before = sorted(self.active_contents())

        res = self.rpc_call(srv, "memory_forget", {"query": "dentist"})
        self.assertFalse(res["error"], f"a query-only forget should answer with candidates: {res}")
        self.assertEqual(sorted(self.active_contents()), before)
        cand = (res["data"] or {}).get("candidates")
        self.assertIsInstance(cand, list)
        cand_ids = {c["id"] if isinstance(c, dict) else c for c in cand}
        self.assertTrue({d1, d2} <= cand_ids, cand)
        self.assertIn(d1, res["text"])
        self.assertIn(d2, res["text"])

    def test_forget_by_description_with_confirm_deletes_the_single_strong_match(self):
        """Given one memory clearly about the landlord among unrelated ones,
        when memory_forget is called with query + confirm=true,
        then exactly that memory is deleted and the others remain."""
        srv = self.server()
        self.remember(srv, "My landlord is called Mr. Pemberton")
        self.remember(srv, "The dentist is on Elm Street")
        self.remember(srv, "My bike is a blue Brompton")
        res = self.rpc_call(srv, "memory_forget", {"query": "landlord Mr. Pemberton", "confirm": True})
        self.assertFalse(res["error"], res)
        active = self.active_contents()
        self.assertNotIn("My landlord is called Mr. Pemberton", active)
        self.assertIn("The dentist is on Elm Street", active)
        self.assertIn("My bike is a blue Brompton", active)

    def test_forget_by_description_with_confirm_refuses_when_ambiguous(self):
        """Given two memories that both match "dentist" about equally,
        when memory_forget is called with query="dentist" and confirm=true,
        then nothing is deleted and the reply lists both candidates' ids."""
        srv = self.server()
        d1 = self.remember(srv, "My dentist is Dr. Alvarez")
        d2 = self.remember(srv, "My dentist cleaning is every six months")
        before = sorted(self.active_contents())
        res = self.rpc_call(srv, "memory_forget", {"query": "dentist", "confirm": True})
        self.assertEqual(sorted(self.active_contents()), before)
        blob = res["text"] + json.dumps(res["data"] or {})
        self.assertIn(d1, blob)
        self.assertIn(d2, blob)
        self.assertNotEqual((res["data"] or {}).get("forgotten"), 1)

    def test_forget_by_description_never_matches_unrelated_memories(self):
        """Given memories that do not mention the described thing,
        when memory_forget is called with query + confirm=true for something never stored,
        then nothing is deleted."""
        srv = self.server()
        self.remember(srv, "My favourite pizza topping is mushroom")
        self.remember(srv, "The car is due for inspection in May")
        before = sorted(self.active_contents())
        res = self.rpc_call(srv, "memory_forget", {"query": "landlord phone number", "confirm": True})
        self.assertEqual(sorted(self.active_contents()), before)
        self.assertNotEqual((res["data"] or {}).get("forgotten"), 1)
        self.assertIsInstance((res["data"] or {}).get("candidates", None), list,
                              f"reply should carry an (empty) candidate list: {res}")


if __name__ == "__main__":
    unittest.main()
