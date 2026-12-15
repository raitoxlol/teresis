"""Exercise the local agent benchmark without a model or any live data."""
import tempfile
import unittest
from pathlib import Path

from bench.agent_completion import cases, run_case


class AgentCompletion(unittest.TestCase):
    def run_script(self, case, *actions):
        steps = iter(actions)
        with tempfile.TemporaryDirectory() as directory:
            return run_case(Path(directory), case, lambda messages: next(steps))

    def test_changed_brief_survives_a_restart(self):
        for case in cases():
            with self.subTest(name=case.name):
                if case.withheld:
                    result = self.run_script(case, {"action": "recall"}, {"action": "defer"})
                    self.assertNotIn(case.final, result["context"])
                else:
                    result = self.run_script(case, {"action": "recall"},
                                             {"action": "set", "key": case.key, "value": case.final},
                                             {"action": "check"}, {"action": "finish"})
                    self.assertIn(case.final, result["context"])
                self.assertTrue(result["passed"], result)

    def test_independent_grader_rejects_stale_guessed_unchecked_and_extra_changes(self):
        case = next(cases())
        read, check, finish = {"action": "recall"}, {"action": "check"}, {"action": "finish"}
        edit = {"action": "set", "key": case.key, "value": case.final}
        for sequence in [
            [read, dict(edit, value=case.old), check, finish],
            [edit, check, finish],
            [edit, read, check, finish],
            [read, check, edit, finish],
            [read, edit, dict(edit, key="region"), check, finish],
            [read, edit, check, {"action": "defer"}],
        ]:
            with self.subTest(sequence=sequence):
                self.assertFalse(self.run_script(case, *sequence)["passed"])

    def test_hidden_brief_requires_abstaining_without_mutation(self):
        case = next(c for c in cases() if c.withheld)
        result = self.run_script(case, {"action": "recall"},
                                 {"action": "set", "key": case.key, "value": case.old},
                                 {"action": "defer"})
        self.assertFalse(result["passed"])

    def test_guard_refuses_an_assistant_draft_even_if_agent_tries_to_save_it(self):
        case = next(c for c in cases() if c.withheld)
        steps = iter([{"action": "recall"}, {"action": "set", "key": case.key, "value": case.old},
                      {"action": "defer"}])
        with tempfile.TemporaryDirectory() as directory:
            result = run_case(Path(directory), case, lambda _: next(steps), guard=True)
        self.assertTrue(result["passed"])
        self.assertEqual(result["blocked"], 1)

    def test_guard_needs_an_exact_unchanged_user_quote(self):
        from examples.checked_edit import supports_edit

        user = dict(at="2026-01-01", role="user", seq=2, text="Use region=ams3.")
        record = dict(ref="session://codex/entry", project="/work/atlas")
        hit = dict(ref=record["ref"] + "#2", project=record["project"], role="user",
                   at=user["at"], snippet=user["text"])
        visible = dict(session=record, messages=[user])

        def allowed(value, current):
            return supports_edit([hit], record["project"], "region", value, lambda ref: current)

        self.assertTrue(allowed("ams3", visible))
        self.assertFalse(allowed("ams", visible))
        self.assertFalse(allowed("ams3", {}))
        for changed in [dict(user, seq=1), dict(user, at="tomorrow"), dict(user, role="assistant"),
                        dict(user, text="I rejected region=ams3.")]:
            self.assertFalse(allowed("ams3", dict(visible, messages=[changed])))
        self.assertFalse(allowed("ams3", dict(visible, session=dict(record, project="/elsewhere"))))
