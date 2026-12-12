"""Handovers use only the selected previews and public actions in a project report."""

import unittest
from copy import deepcopy

from teresis import MemoryStore, clients
from teresis.brief import changes_markdown, resume_markdown
from teresis.mcp import Server


SCOPE = "project/夏_trip"


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.now = 1700000000
        self.store = MemoryStore(":memory:", clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.project = self.store.project(SCOPE)

    def add(self, text, **options):
        return self.store.remember(text, scope=SCOPE, **options).id

    def test_empty_owner_report_does_not_imply_access_to_tasks(self):
        text = resume_markdown(self.project.resume())
        self.assertIn(f"# Project handover · `{SCOPE}`", text)
        self.assertIn("As of 2023-11-14 22:13:20 UTC", text)
        self.assertIn("No current previews", text)
        for section in ("Changes since", "Blockers", "Open handoffs", "Next step"):
            self.assertNotIn(section, text)

    def test_out_of_range_dates_retain_the_unix_timestamp(self):
        self.now = 1e20
        self.project.checkpoint("late")
        text = resume_markdown(self.project.resume(since="late"))
        self.assertIn("As of Unix time 1e+20", text)
        self.assertIn("Saved Unix time 1e+20", text)

    def test_resume_and_changes_share_one_section_with_current_revisions(self):
        pin = self.add("Use the coastal route.", pinned=True)
        previous = self.add("Depart Tuesday.", key="departure")
        gone = self.add("Internal discussion.")
        self.project.checkpoint("day_1")
        self.now += 60
        self.store.forget(gone)
        current = self.add("Depart Wednesday.", key="departure")
        report = self.project.resume(since="day_1")
        original = deepcopy(report)
        text = resume_markdown(report)
        self.assertEqual(report, original)
        changes = changes_markdown(self.project.changes("day_1"))
        self.assertIn(f"# Project changes · `{SCOPE}`", changes)
        self.assertIn("## Changes since `day_1`", changes)
        self.assertIn("Saved 2023-11-14 22:13:20 UTC", changes)
        self.assertIn("As of 2023-11-14 22:14:20 UTC", text)
        self.assertIn(changes.split("\n\n", 1)[1].rsplit("\n\n", 1)[0], text)
        self.assertIn("0 added, 1 revised, 0 edited, 1 unavailable", changes)
        self.assertIn("1 of 1 shown", changes)
        for output in (changes, text):
            self.assertIn("Selected previews", output)
            self.assertIn("Verify the saved evidence before acting.", output)
            self.assertFalse(output.endswith("\n"))
            for private in (previous, gone, "Tuesday", "Internal discussion"):
                self.assertNotIn(private, output)
        self.assertNotIn(pin, changes)
        for mid in (current, pin):
            row = self.store.get(mid)
            lines = [line for line in text.splitlines() if mid in line]
            self.assertEqual(len(lines), 1)
            self.assertIn(row.content, lines[0])
            self.assertIn(row.revision, lines[0])
            self.assertIn("Pinned" if row.pinned else "Revised", lines[0])

    def test_only_this_page_is_shown_even_at_the_end(self):
        edited = self.add("Meeting place")
        self.project.checkpoint("plan")
        self.store.update(edited, pinned=True)
        second = self.add("Bring a map.")
        for offset, shown in ((0, 1), (1, 1), (2, 0)):
            with self.subTest(offset=offset):
                report = self.project.changes("plan", limit=1, offset=offset)
                text = changes_markdown(report)
                self.assertIn("1 added, 0 revised, 1 edited, 0 unavailable", text)
                self.assertIn(f"{shown} of 2 shown", text)
                self.assertEqual(edited in text, offset == 0)
                self.assertEqual(second in text, offset == 1)

    def test_named_client_gets_actions_and_reasons_without_task_details(self):
        for name in ("planner", "courier"):
            clients.grant(self.store, name, SCOPE, write=True)
        lead = Server(self.store, SCOPE, client="planner")
        permit = self.add("Permit number", ttl_days=1)
        task = self.add("Private itinerary.")
        lead.call_tool("memory_handoff", {"operation": "offer_review", "id": task})
        lead.call_tool("memory_decision", {"operation": "record", "id": task, "basis": [[{"source_id": permit}]]})
        project = self.store.project(SCOPE, client="courier")
        offered = resume_markdown(project.resume())
        self.assertIn(f"accept handoff `{task}`", offered)
        self.assertNotIn("Private itinerary", offered)
        self.now += 86400
        report = project.resume()
        report["handoffs"]["items"][0].update(artifact_id="internal", sha256="secret", accepted_by="courier")
        text = resume_markdown(report)
        self.assertIn(f"inspect decision `{task}`", text)
        self.assertIn("Blockers · 1 of 1 shown", text)
        self.assertIn("expired", text)
        self.assertIn("Open handoffs · 1 of 1 shown", text)
        self.assertIn(f"inspect `{task}`", text)
        for private in ("planner", "courier", "internal", "secret", "Private itinerary", permit):
            self.assertNotIn(private, text)

    def test_next_step_can_fall_outside_the_open_handoffs_page(self):
        for name, title in (("planner", "Plan the route"), ("courier", "Confirm the address")):
            clients.grant(self.store, name, SCOPE, write=True)
            task = self.add(title)
            Server(self.store, SCOPE, client=name).call_tool(
                "memory_handoff", {"operation": "offer_review", "id": task})
            self.now += 1
        report = self.store.project(SCOPE, client="planner").resume(limit=1)
        text = resume_markdown(report)
        self.assertIn("Open handoffs · 1 of 2 shown", text)
        self.assertIn(f"accept handoff `{task}`", text)
        self.assertIn(f"wait `{report['handoffs']['items'][0]['id']}`", text)

    def test_untrusted_values_cannot_insert_markup_or_new_lines(self):
        self.add("日本語")
        report = self.project.resume()
        hostile = "`a```<img src=x> ![open](https://example.org)\r\n# Injected\u2028- fake"
        report["highlights"][0].update(id=hostile, key=hostile, content=hostile + " 日本語", meta="private")
        text = resume_markdown(report)
        self.assertEqual(sum(line.startswith("- ") for line in text.splitlines()), 1)
        self.assertEqual(sum(line.startswith("# ") for line in text.splitlines()), 1)
        self.assertEqual(text.count("Injected"), 3)
        self.assertIn("日本語", text)
        for raw in ("<img", "[open](", "```", "private"):
            self.assertNotIn(raw, text)

    def test_imported_blocker_id_cannot_start_a_nested_list(self):
        clients.grant(self.store, "planner", SCOPE, write=True)
        source = self.add("Short permit")
        mid = "1) `forged`\n## Next step"
        self.store.import_([{"id": mid, "scope": SCOPE, "kind": "decision", "content": "Visit the park.",
                             "created_at": self.now}])
        lead = Server(self.store, SCOPE, client="planner")
        lead.call_tool("memory_decision", {"operation": "record", "id": mid, "basis": [[{"source_id": source}]]})
        self.store.forget(source)
        text = resume_markdown(self.store.project(SCOPE, client="planner").resume())
        self.assertEqual(text.count("forged"), 2)
        self.assertNotIn("- 1) ", text)
        self.assertNotIn("\n## Next step", text)
