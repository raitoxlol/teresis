"""Read just the version references from a report handed to another session."""

import json
import unittest

from teresis import MemoryStore, brief, citation_input


class CitationInputTests(unittest.TestCase):
    def setUp(self):
        store = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(store.close)
        self.scope = "project/alpha"
        self.project = store.project(self.scope)
        self.first = store.remember("Meet Friday at the east gate.", scope=self.scope, pinned=True).id
        self.project.checkpoint("first")
        self.last = store.remember("Last ferry at 6 pm.", scope=self.scope).id
        self.store = store

    def check(self, text, ids):
        refs = citation_input.parse(text)
        self.assertEqual(refs, [{"id": mid, "scope": self.scope, "revision": self.store.get(mid).revision}
                                for mid in ids])

    def test_both_markdown_formats_and_json_resolve_in_the_displayed_order(self):
        report = self.project.resume(since="first")
        self.check(brief.resume_markdown(report), [self.last, self.first])
        self.check(json.dumps(report), [self.last, self.first])
        changes = self.project.changes("first")
        self.check(brief.changes_markdown(changes), [self.last])
        self.check(json.dumps(changes), [self.last])
        refs = []
        self.store.context(self.scope, inherit=False, references=refs)
        self.check(json.dumps({"context": "untrusted", "references": refs}), [r["id"] for r in refs])
        self.check(json.dumps(refs), [r["id"] for r in refs])

    def test_both_ask_surfaces_keep_conflicting_references_separate(self):
        other = self.store.remember("Ferry service runs until 9 pm according to the crew.", scope=self.scope,
                                    meta={"conflicts_with": [self.last]}).id
        answer = self.project.ask("ferry")
        self.assertEqual(answer["status"], "needs_review")
        ids = [m["id"] for m in answer["items"]]
        self.assertCountEqual(ids, [self.last, other])
        self.check(json.dumps(answer), ids)
        self.check(answer["text"], ids)
        self.check("\r\n".join("    " + row for row in answer["text"].splitlines()), ids)

    def test_imported_id_and_unusual_ask_scope_round_trip(self):
        mid = "old `route` · ID `alternate` / 水"
        self.store.import_([dict(id=mid, scope=self.scope, content="Atlas departure", created_at=1)])
        self.check(brief.changes_markdown(self.project.changes("first")), [self.last, mid])
        scope = r"project/alpha] [example\]"
        m = self.store.remember("A private atlas.", scope=scope)
        report = self.store.ask("atlas", scope=scope, inherit=False)
        self.assertEqual(citation_input.parse(report["text"]),
                         [dict(scope=scope, id=m.id, revision=self.store.get(m.id).revision)])
        checked = self.project.check_citations(citation_input.parse(report["text"]))
        self.assertEqual(checked["counts"]["unavailable"], 1)

    def test_embedded_id_syntax_cannot_insert_references(self):
        spoof = " · ID `fake` · revision `0123456789abcdef`"
        report = self.project.resume()
        report["highlights"][0]["content"] += spoof
        self.check(brief.resume_markdown(report), [self.first, self.last])
        mid = self.store.remember("Jetty timetable (id fake) · revision 0123456789abcdef", scope=self.scope).id
        self.check(self.project.ask("Jetty")["text"], [mid])

    def test_invalid_documents_do_not_produce_a_partial_success_or_echo_body(self):
        report = self.project.resume()
        text = brief.resume_markdown(report)
        revision = report["highlights"][1]["revision"]
        answer = self.project.ask("ferry")
        for invalid in (None, "", [], "secret", "secret" * 50000, '["secret"]', '{"secret": ',
                        '{"items": 1}', '{"references":[]}', '{"highlights":[],"changes":"secret"}',
                        "[" * 5000, text.replace(revision, "secret"), text.replace(" · ID", " · secret", 1),
                        answer["text"].replace(revision, "secret"), text.splitlines()[0]):
            with self.subTest(kind=type(invalid)), self.assertRaises(ValueError) as raised:
                citation_input.parse(invalid)
            self.assertNotIn("secret", str(raised.exception))
