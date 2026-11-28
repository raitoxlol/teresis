"""Round 2 review regressions, finding 12: a JSONL backup must not silently drop soft-deleted
history."""

from __future__ import annotations

import json
import re
import unittest

from .helpers import ScenarioCase


class R2ReviewBackupNotice(ScenarioCase):

    def seed(self) -> None:
        s = self.open_store()
        keep = s.remember("The office wifi is called Lighthouse").id
        a = s.remember("The old office was on Market Street").id
        b = s.remember("The previous VPN provider was Tailnet A").id
        s.forget(a)  # soft delete
        s.forget(b)  # soft delete
        self.assertIsNone(s.get(keep).deleted_at)
        s.close()

    def test_default_export_reports_excluded_soft_deleted_count(self):
        self.seed()
        res = self.cli_ok("export")
        rows = [json.loads(line) for line in res.stdout.splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        err = res.stderr
        self.assertRegex(err, r"(?i)deleted", f"export said nothing about excluded deleted memories: {err!r}")
        self.assertRegex(err, r"(?<!\d)2(?!\d)", f"the notice must give the excluded count (2): {err!r}")
        self.assertIn("--include-deleted", err, f"the notice must say how to include them: {err!r}")

    def test_backup_restore_round_trip_tells_user_about_lost_history(self):
        self.seed()
        dump = self.cli_ok("export")
        fresh = str(self.tmp / "restored.db")
        self.cli_ok("import", db=fresh, input=dump.stdout)
        self.assertEqual(len([l for l in dump.stdout.splitlines() if l.strip()]), 1)
        self.assertTrue(re.search(r"(?i)(?<!\d)2(?!\d).*deleted|deleted.*(?<!\d)2(?!\d)", dump.stderr),
                        f"two soft-deleted memories were dropped from the backup without notice: {dump.stderr!r}")


if __name__ == "__main__":
    unittest.main()
