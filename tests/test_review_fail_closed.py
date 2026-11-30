"""Approval must not depend on an unverified model-delivered list.

Numbered in-chat review is retired. A legacy offer file left on disk by an older version
must stay harmless: "keep 1", "drop 2" and "keep all" replies change no rows, raise no
error, and the file is left as it was.
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from test_receipts_review import SCOPE, ProviderMixin
except ImportError:  # run as tests.test_review_fail_closed
    from tests.test_receipts_review import SCOPE, ProviderMixin


def _legacy_offers(scope, sessions, ids, now):
    """The sidecar format older versions wrote next to the db (``<db>.review.json``)."""
    return {"offers": {json.dumps([scope, s]): {"scope": scope, "session": s, "at": now, "ids": list(ids)}
                       for s in sessions}}


def _rows(store, ids):
    return [tuple(r) for r in store._q(
        f"SELECT id, kind, content, meta, deleted_at, superseded_by, updated_at FROM memories "
        f"WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", list(ids))]


class ReviewFailClosed(ProviderMixin, unittest.TestCase):
    def test_hidden_reordered_legacy_rewind_and_concurrent_chats(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "disposable.db")
            a = self.provider(db=db, session="chat-a")
            b = self.provider(db=db, session="chat-b")
            ids = [self._direct_candidate(a, "Test candidate alpha."),
                   self._direct_candidate(a, "Test candidate beta.")]
            # The tool is gone: no listing, no model-driven promote.
            self.assertNotIn("memory_review", [t["name"] for t in a.get_tool_schemas()])
            for args in ({}, {"action": "promote", "keep": [1, 2]}):
                out = json.loads(b.handle_tool_call("memory_review", args))
                self.assertIn("disabled", out["error"])
            # A legacy persisted offer for both chats, in reversed (hidden/reordered) order.
            offer = Path(db + ".review.json")
            offer.write_text(json.dumps(_legacy_offers(SCOPE, ["chat-a", "chat-b"], ids[::-1],
                                                       a._store.clock())), encoding="utf-8")
            on_disk = offer.read_bytes()
            before = _rows(a._store, ids)

            errors = []

            def turn(p, n, text):
                try:
                    p.on_turn_start(n, text, author_name="Tester")
                    packet = p.prefetch(text)
                    self.assertNotIn("Memory review", packet)
                    p.sync_turn(text, "ok", session_id=p._session_id)
                except Exception as exc:  # pragma: no cover - the assertion below reports it
                    errors.append(exc)

            threads = [threading.Thread(target=turn, args=(p, 2, text))
                       for p, text in ((a, "keep 1"), (b, "drop 2"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            a.on_session_switch("rewound", parent_session_id="chat-a", rewound=True)
            turn(a, 3, "keep all")
            b.on_session_switch("branch", parent_session_id="chat-b", reset=False)
            turn(b, 3, "keep all")

            self.assertEqual(errors, [])
            self.assertEqual(_rows(a._store, ids), before)
            for mid in ids:
                item = a._store.get(mid)
                self.assertEqual(item.kind, "candidate")
                self.assertIsNone(item.deleted_at)
            self.assertEqual(offer.read_bytes(), on_disk)


if __name__ == "__main__":
    unittest.main()
