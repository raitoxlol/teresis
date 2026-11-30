"""Round 2 - sync safety: tombstones only reach the scopes a bundle covers, and a tombstone never
deletes a local write made after it."""

from __future__ import annotations

import time
import unittest

from teresis.store import MemoryStore

from .helpers import ScenarioCase, clean_env

KEY_ENV = {"TERESIS_SYNC_KEY": "correct horse battery staple r2"}


class R2SyncSafety(ScenarioCase):

    def store_at(self, db: str, clock) -> MemoryStore:
        s = MemoryStore(db, embedder=None, reranker=None, clock=clock)
        self.addCleanup(s.close)
        return s

    def test_scoped_bundle_tombstones_only_delete_rows_in_the_covered_scopes(self):
        """Given machines A and B sharing a project/kestrel memory and a user memory, both hard-forgotten on B,
        when B exports a bundle for --scope project/kestrel and A imports it,
        then the project/kestrel memory is gone on A (the forget travelled) but A's user memory survives."""
        a_db, b_db = self.db, str(self.tmp / "b.db")
        a = self.open_store(a_db)
        proj = a.remember("Kestrel's build cache lives on the NAS share", scope="project/kestrel").id
        usr = a.remember("My allergist is Dr. Ferreira-Holm", scope="user").id
        b = self.open_store(b_db)
        b.import_(list(a.export()))
        b.forget(proj, hard=True)
        b.forget(usr, hard=True)
        b.close()
        a.close()
        bundle = self.tmp / "kestrel.bundle"
        env = clean_env(**KEY_ENV)
        self.cli_ok("sync", "export", "--out", str(bundle), "--scope", "project/kestrel", db=b_db, env=env)
        self.cli_ok("sync", "import", "--in", str(bundle), db=a_db, env=env)
        active = self.active_contents(a_db)
        self.assertNotIn("Kestrel's build cache lives on the NAS share", active,
                         "a forget inside the bundle's scope should reach the peer")
        self.assertIn("My allergist is Dr. Ferreira-Holm", active,
                      "a tombstone outside the bundle's scopes must not delete anything")

    def test_tombstone_never_deletes_a_local_write_made_after_it(self):
        """Given A and B share two memories, B hard-forgets both an hour ago,
        and since then A pinned one in place (same id) and rewrote the other (new version),
        when A merges B's database,
        then both of A's later writes survive with their current text."""
        past = time.time() - 7200
        a_db, b_db = self.db, str(self.tmp / "b.db")
        a = self.store_at(a_db, lambda: past)
        pinned = a.remember("The Kestrel demo laptop is the silver ThinkPad", scope="project/kestrel").id
        rewritten = a.remember("Kestrel invoices go to accounts@kestrel.test", scope="project/kestrel").id
        b = self.store_at(b_db, lambda: past + 3600)
        b.import_(list(a.export()))
        b.forget(pinned, hard=True)
        b.forget(rewritten, hard=True)
        b.close()
        a.close()

        srv = self.server(a_db, scope="project/kestrel", client="claude-code")
        self.call(srv, "memory_update", {"id": pinned, "pinned": True})
        self.call(srv, "memory_update", {"id": rewritten, "content": "Kestrel invoices go to billing@kestrel.test"})
        self.cli_ok("sync", "merge", "--from", b_db, db=a_db)
        active = self.active_contents(a_db)
        self.assertIn("The Kestrel demo laptop is the silver ThinkPad", active,
                      "a write made after the tombstone must survive the merge")
        self.assertIn("Kestrel invoices go to billing@kestrel.test", active)


if __name__ == "__main__":
    unittest.main()
