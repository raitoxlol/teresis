"""Invented checks for the two research readers, outside the installed package."""
from pathlib import Path
import tempfile
import unittest

from teresis.agent_store import AgentStore, Entry

from .answers import read_answer


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = AgentStore(Path(tmp.name) / "test.agent")
        self.addCleanup(self.store.close)

    def ask(self, question, *, today="", spans=False, **kwargs):
        return read_answer(self.store.conversation(question, speaker_first=True, **kwargs), question, today, spans)

    def test_answer_anchors_relative_time_and_shows_the_source(self):
        db = self.store
        body = "2024/03/01 (Fri) 22:15 user: I deployed the search index yesterday."
        rev = db.write("seed", [Entry("log/0", body), Entry("log/1", "assistant: Try deploying on Sunday.")])
        a = self.ask("When did I deploy the search index?")
        self.assertEqual((a.value, a.operation), ("2024-02-29", "date"))
        self.assertEqual([(e.key, e.id, e.text, e.offset) for e in a.evidence], [("log/0", rev.ids[0], body, 0)])
        self.assertEqual(self.ask("Which weekday did I deploy the search index?").value, "Thursday")
        q = "How many days since I deployed the search index?"
        self.assertIsNone(self.ask(q).value)
        elapsed = self.ask(q, today="2024-03-04")
        self.assertEqual(elapsed.value, "4 days")
        self.assertEqual(elapsed.operands, ["2024-02-29", "2024-03-04"])
        self.assertIsNone(self.ask(q, today="2024-02-28").value)
        self.assertIsNone(self.ask(q, today="2024-03-04", budget=18).value)
        self.assertIsNone(self.ask("When did I deploy the payment service?").value)
        with self.assertRaises(ValueError):
            self.ask(q, today="2023-02-29")

    def test_answer_combines_only_complete_supported_dates(self):
        db = self.store
        left = "The staging rollout happened on February 28, 2024."
        right = "2024-03-03 user: The cache rollback happened two days ago."
        rev = db.write("seed", [Entry("a/0", left), Entry("b/0", right)])
        q = "How many days between the staging rollout and the cache rollback?"
        diff = self.ask(q)
        self.assertEqual((diff.value, diff.operands), ("2 days", ["2024-02-28", "2024-03-01"]))
        self.assertEqual({e.key for e in diff.evidence}, {"a/0", "b/0"})
        self.assertIsNone(self.ask(q, k=1).value)
        self.assertIsNone(self.ask(q.replace("days", "weeks")).value)
        db.write("move", [Entry("a/0", "The staging rollout was on 1 March 2024.")])
        self.assertEqual(self.ask(q).value, "0 days")
        self.assertEqual(self.ask(q, at=rev.revision).value, "2 days")
        db.write("erase", [Entry("b/0", erase=True)])
        self.assertIsNone(self.ask(q).value)

    def test_answer_distinguishes_an_explicit_quantity_from_a_partial_count(self):
        db = self.store
        db.write("seed", [Entry("a", "I maintain four servers."), Entry("b", "I restarted a server."),
                          Entry("c", "I restarted a different server.")])
        self.assertEqual(self.ask("How many servers do I maintain?").value, "4")
        self.assertIsNone(self.ask("How many servers did I restart?").value)
        db.write("another", [Entry("d", "I maintain six servers.")])
        answer = self.ask("How many servers do I maintain?")
        self.assertIsNone(answer.value)
        self.assertEqual(answer.reason, "conflicting evidence")
        self.assertEqual(answer.evidence, [])

    def test_answer_accepts_only_unambiguous_corrections(self):
        db = self.store
        q = "What is my build channel?"
        old = db.write("first", [Entry("s/0", "2025-03-12 user: My build channel is beta.")])
        db.write("new", [Entry("t/0", "2025-03-14 user: I changed my build channel to stable.")])
        self.assertEqual(self.ask(q).value, "stable")
        self.assertEqual(self.ask(q, at=old.revision).value, "beta")
        db.write("ambiguous", [Entry("t/1", "2025-03-14 user: My build channel is canary.")])
        self.assertIsNone(self.ask(q).value)
        self.assertIsNone(self.ask("What was my original build channel?").value)

    def test_answer_rejects_guesses_and_unanchored_dates(self):
        q = "When did I deploy the dashboard?"
        for i, claim in enumerate(("I deployed the dashboard yesterday.",
                                   "I might deploy the dashboard on 2024-01-02.",
                                   "I did not deploy the dashboard on 2024-01-02.",
                                   "I deployed the dashboard on 2024-02-30.",
                                   "2024-03-09 user: I deployed the dashboard.",
                                   "2024-03-09 user: I deployed the dashboard today or yesterday.",
                                   "assistant: I deployed the dashboard on 2024-03-08.",
                                   "user: Did I deploy the dashboard on 2024-03-08?",
                                   "user: I plan to deploy the dashboard on 2024-03-08.")):
            self.store.write(str(i), [Entry("x", claim)])
            self.assertIsNone(self.ask(q).value, claim)

    def test_answer_preserves_the_precision_of_a_stated_date(self):
        db = self.store
        for i, (claim, expected) in enumerate((
            ("I moved in 2019.", "2019"),
            ("I moved in January 2019.", "2019-01"),
            ("I moved last month.", "2023-12"),
            ("I moved last year.", "2023"),
            ("I moved two months ago.", "2023-11"),
            ("I moved three years ago.", "2021"),
        )):
            db.write(str(i), [Entry("x", "2024-01-03 user: " + claim)])
            self.assertEqual(self.ask("When did I move?").value, expected)
            self.assertEqual(self.ask("What year did I move?").value, expected[:4])
            self.assertIsNone(self.ask("How many days since I moved?", today="2025-02-01").value)
            self.assertIsNone(self.ask("What weekday did I move?").value)

    def test_answer_keeps_signs_and_does_not_assign_another_persons_event(self):
        db = self.store
        db.write("charge", [Entry("a", "The annual fee is -$99.")])
        self.assertEqual(self.ask("What is the annual fee?").value, "-$99")
        for i, (q, claim) in enumerate((
            ("What is my build channel?", "John's build channel is beta."),
            ("When did I visit Boise?", "My friend visited Boise on 2024-02-25."),
            ("When did I visit Boise?", "I was going to visit Boise on 2024-02-25."),
            ("When did I visit Boise?", "I said 'I visited Boise on 2024-02-25' as an example."),
            ("How many days between the launch and the launch party?", "The launch party was on 2024-03-01."),
            ("How many books do I own?", "I own more than 12 books."),
            ("How many books do I own?", "I own at least 12 books."),
            ("How many books do I own?", "I own 10-12 books."),
            ("How many books do I own?", "I own 2.5 books."),
        )):
            db.write(str(i), [Entry("a", "2024-03-15 user: " + claim)])
            self.assertIsNone(self.ask(q).value, claim)

    def test_name_and_date_consider_distinct_subject_terms(self):
        self.store.write("seed", [Entry("archive/0", "Mira West maintains the document index. "
                                                   "Ravi wrote the index. The index shipped in 2016.")])
        self.assertEqual(self.ask("Who maintains the document index?", spans=True).value, "Mira West")
        self.assertEqual(self.ask("What year did the index ship?", spans=True).value, "2016")
        self.assertIsNone(self.ask("Who indexed the payment appeal?", spans=True).value)

    def test_tied_names_abstain_and_local_quantities_prefer_the_closest(self):
        self.store.write("seed", [Entry("ops/0", "Enid repairs the docks. Dale repairs the docks. "
                                               "Of 70 devices the lab maintains 6 laptops.")])
        self.assertIsNone(self.ask("Who repairs the docks?", spans=True).value)
        self.assertEqual(self.ask("How many laptops does the lab maintain?", spans=True).value, "6")

    def test_spans_accept_whole_sentences_in_clipped_passages(self):
        from types import SimpleNamespace

        hit = SimpleNamespace(text="engineers. Hana delivered the reports. Jorge delivered",
                              id=7, offset=11, source_bytes=120)
        question = "Who delivered the reports?"
        out = read_answer([hit], question, "", True)
        self.assertEqual((out.value, out.citations), ("Hana", [7]))
        hit.text = "Hana delivered the reports. June delivered the reports"
        self.assertIsNone(read_answer([hit], question, "", True).value)

    def test_spans_use_explicit_dates_and_decline_uncertain_quantities(self):
        self.store.write("seed", [Entry("a/0", "2024-03-01 user: I revised the manual yesterday."),
                                  Entry("a/1", "assistant: The shipment includes -4 units.")])
        out = self.ask("When did I revise the manual?", spans=True)
        self.assertEqual((out.value, out.operands), ("2024-02-29", ["yesterday", "2024-03-01"]))
        self.assertIsNone(self.ask("How many units does the shipment include?", spans=True).value)
