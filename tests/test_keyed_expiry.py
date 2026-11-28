import unittest
from teresis.store import MemoryStore


class KeyedExpiryTests(unittest.TestCase):
    def test_keyed_correction_keeps_expiry_and_explicit_ttl_can_override(self):
        now = [1000000.0]
        store = MemoryStore(':memory:', clock=lambda: now[0])
        try:
            first = store.remember('old color blue', key='color', ttl_days=1)
            old = store.get(first.id)
            assert old is not None
            expiry = old.expires_at
            now[0] += 100
            corrected = store.remember('new color red', key='color')
            revised = store.get(corrected.id)
            assert revised is not None
            self.assertEqual(revised.expires_at, expiry)
            replaced = store.remember('new color green', key='color', ttl_days=3)
            final = store.get(replaced.id)
            assert final is not None
            self.assertEqual(final.expires_at, now[0] + 3 * 86400)
            cleared = store.update(replaced.id, content='new color violet', expires_at=None)
            cleared_row = store.get(cleared.id)
            assert cleared_row is not None
            self.assertIsNone(cleared_row.expires_at)
        finally:
            store.close()

    def test_keyed_save_with_unrelated_replacement_keeps_slot_expiry(self):
        store = MemoryStore(':memory:', clock=lambda: 1000000.0)
        try:
            timed = store.remember('blue lantern', key='lantern', ttl_days=1)
            other = store.remember('another item', key='other')
            replacement = store.remember('red lantern', key='lantern', replaces=other.id)
            old = store.get(timed.id)
            new = store.get(replacement.id)
            assert old is not None and new is not None
            self.assertEqual(new.expires_at, old.expires_at)
        finally:
            store.close()

    def test_keyed_save_replacing_same_id_keeps_expiry(self):
        store = MemoryStore(':memory:', clock=lambda: 1000000.0)
        try:
            old_id = store.remember('blue lantern', key='lantern', ttl_days=1).id
            new_id = store.remember('red lantern', key='lantern', replaces=old_id).id
            old, new = store.get(old_id), store.get(new_id)
            assert old is not None and new is not None
            self.assertEqual(new.expires_at, old.expires_at)
        finally:
            store.close()
