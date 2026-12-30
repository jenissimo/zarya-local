# SPDX-License-Identifier: Apache-2.0
"""Offline goal and independent-judge integration through scripted loopback.

    python -B -X utf8 core/test/native_goal.py path/to/zarya.exe

The project, model responses and judge evidence are disposable fixtures.
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_console as fixture

GOAL = "Preserve the Unicode 🐈 fixture and its exact newline."
SPOOF = "MODEL-ALTERED-GOAL-781D"
FINDING = "NOT REACHED\nThe Unicode fixture is missing."


class GoalControls(unittest.TestCase):
    setUp = fixture.Console.setUp
    tearDown = wire.Chat.tearDown
    files = fixture.Console.files

    def exchange(self, lines, replies):
        self.responses.extend(wire.http(reply) for reply in replies)
        start = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session",
                                    stdin="\n".join([*lines, "/exit", ""]))
        self.assertEqual(len(self.responses), 0, f"unconsumed replies, client stderr: {err[-1024:]}")
        requests = [item[2] for item in self.requests[start:]]
        return out, err, requests

    def judge_call(self, ident):
        return agent.call(ident, "subagent", {"agent": "judge", "task": SPOOF})

    def judge_attempt(self, ident, verdict):
        return [self.judge_call(ident), agent.call(ident + "-read", "read", {"path": self.file}),
                wire.answer(verdict)]

    def assert_evidence(self, body, ident):
        row = next(row for row in body["messages"] if row.get("tool_call_id") == ident + "-read")
        self.assertFalse(row["content"].lower().startswith("error"), row["content"])
        self.assertIn("needle.[x]", row["content"])

    def assert_judge(self, body, previous=None):
        self.assertEqual({item["function"]["name"] for item in body["tools"]},
                         {"read", "ls", "find", "grep"})
        rows = body["messages"]
        self.assertEqual([row["role"] for row in rows], ["system", "user"])
        question = rows[-1]["content"]
        self.assertIn("<goal>\n" + GOAL + "\n</goal>", question)
        self.assertNotIn(SPOOF, str(rows))
        if previous is None:
            self.assertNotIn("<found>", question)
        else:
            self.assertIn("<found>\n" + previous + "\n</found>", question)

    def test_empty_status_off_and_new_are_local(self):
        before = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session",
                                    stdin="/goal\n/goal off\n/new\n/goal\n/exit\n")
        self.assertEqual(out, "")
        self.assertGreaterEqual(err.count("There is no goal."), 2, err)
        self.assertIn("The goal is gone.", err)
        self.assertEqual(len(self.requests), before, "/goal status and off must not call the model")
        self.assertFalse(self.files())

    def test_private_goal_is_denied_and_never_sent_to_project(self):
        before = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session",
            stdin="/private\n/goal PRIVATE-GOAL-781D\n/back\n/goal\n/exit\n")
        self.assertEqual(out, "")
        self.assertIn("only at the project prompt", err.lower())
        self.assertIn("There is no goal.", err)
        self.assertEqual(len(self.requests), before)
        self.assertNotIn("PRIVATE-GOAL-781D", str(self.requests))
        self.assertFalse(self.files())

    def test_new_and_resume_do_not_invent_or_restore_a_goal(self):
        self.responses.append(wire.http(wire.answer("ordinary answer")))
        out, _ = wire.Chat.client(self, "--interactive", stdin="ordinary task\n/exit\n")
        self.assertIn("ordinary answer", out)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.files()), 1)
        out, err = wire.Chat.client(self, "--interactive", "-c",
                                    stdin="/goal\n/new\n/goal\n/exit\n")
        self.assertEqual(out, "")
        self.assertGreaterEqual(err.count("There is no goal."), 2, err)
        self.assertEqual(len(self.requests), 1)

    def test_judge_sees_exact_goal_and_prior_findings_and_is_read_only(self):
        replies = [self.judge_call("judge-1"),
                   agent.call("forged-write", "write", {"path": "judge-forbidden.txt", "content": "no"}),
                   agent.call("judge-1-read", "read", {"path": self.file}),
                   wire.answer(FINDING), self.judge_call("judge-2"),
                   agent.call("judge-2-read", "read", {"path": self.file}),
                   wire.answer("REACHED\nChecked the Unicode fixture and newline."),
                   wire.answer("FINAL-GOAL-ANSWER-781D")]
        out, err, req = self.exchange(["/goal " + GOAL, "/goal", "/goal off", "/goal"], replies)
        self.assertEqual(len(req), 8)
        self.assert_judge(req[1])
        self.assert_judge(req[5], FINDING)
        result = next(row for row in req[2]["messages"] if row.get("tool_call_id") == "forged-write")
        self.assertTrue(result["content"].lower().startswith("error"))
        self.assert_evidence(req[3], "judge-1")
        self.assert_evidence(req[6], "judge-2")
        self.assertFalse((self.work / "judge-forbidden.txt").exists())
        self.assertIn("FINAL-GOAL-ANSWER-781D", out)
        self.assertIn("Goal confirmed by the judge.", out + err)
        self.assertIn("There is no goal.", out + err)
        self.assertIn("The goal is gone.", out + err)
        self.assertNotIn("Goal unconfirmed.", out + err)

    def test_two_invalid_verdicts_do_not_confirm_and_goal_remains(self):
        replies = [*self.judge_attempt("invalid-1", "REACHED"),
                   *self.judge_attempt("invalid-2", "REACHED\nNOT REACHED\nContradictory evidence."),
                   wire.answer("INVALID-VERDICTS-FINAL")]
        out, err, req = self.exchange(["/goal " + GOAL, "/goal"], replies)
        self.assertEqual(len(req), 7)
        self.assert_judge(req[1])
        self.assert_judge(req[4])
        self.assert_evidence(req[2], "invalid-1")
        self.assert_evidence(req[5], "invalid-2")
        self.assertIn("INVALID-VERDICTS-FINAL", out)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertNotIn("Goal confirmed by the judge.", out + err)
        self.assertIn("The goal: " + GOAL, out + err)

    def test_repeated_not_reached_stops_and_preserves_goal(self):
        replies = [*self.judge_attempt("repeat-1", FINDING),
                   *self.judge_attempt("repeat-2", FINDING), wire.answer("REPEATED-FINDING-FINAL")]
        out, err, req = self.exchange(["/goal " + GOAL, "/goal"], replies)
        self.assertEqual(len(req), 7)
        self.assert_judge(req[1])
        self.assert_judge(req[4], FINDING)
        self.assert_evidence(req[2], "repeat-1")
        self.assert_evidence(req[5], "repeat-2")
        self.assertIn("REPEATED-FINDING-FINAL", out)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertNotIn("Goal confirmed by the judge.", out + err)
        self.assertIn("The goal: " + GOAL, out + err)

    def test_reached_without_successful_inspection_never_confirms(self):
        replies = [self.judge_call("no-inspection"), wire.answer("REACHED\nEverything is present and correct."),
                   self.judge_call("denied-only"),
                   agent.call("denied-write", "write", {"path": "no-access.txt", "content": "no"}),
                   wire.answer("REACHED\nEverything is present and correct."), wire.answer("NO-EVIDENCE-FINAL")]
        out, err, req = self.exchange(["/goal " + GOAL, "/goal"], replies)
        self.assertEqual(len(req), 6)
        self.assert_judge(req[1])
        self.assert_judge(req[3])
        row = next(row for row in req[4]["messages"] if row.get("tool_call_id") == "denied-write")
        self.assertTrue(row["content"].lower().startswith("error"))
        self.assertFalse((self.work / "no-access.txt").exists())
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertNotIn("Goal confirmed by the judge.", out + err)
        self.assertIn("The goal: " + GOAL, out + err)

    def test_next_ordinary_task_keeps_goal_and_findings_until_confirmed(self):
        replies = [*self.judge_attempt("repeat-1", FINDING), *self.judge_attempt("repeat-2", FINDING),
                   wire.answer("FIRST-UNCONFIRMED-FINAL"),
                   *self.judge_attempt("next-judge", "REACHED\nRead the fixture and confirmed its newline."),
                   wire.answer("SECOND-CONFIRMED-FINAL")]
        out, err, req = self.exchange(["/goal " + GOAL, "Please continue the work", "/goal"], replies)
        self.assertEqual(len(req), 11)
        self.assert_judge(req[1])
        self.assert_judge(req[4], FINDING)
        self.assert_judge(req[8], FINDING)
        self.assert_evidence(req[2], "repeat-1")
        self.assert_evidence(req[5], "repeat-2")
        self.assert_evidence(req[9], "next-judge")
        self.assertIn("FIRST-UNCONFIRMED-FINAL", out)
        self.assertIn("SECOND-CONFIRMED-FINAL", out)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertIn("Goal confirmed by the judge.", out + err)
        self.assertIn("There is no goal.", out + err)

    def test_failed_write_or_edit_after_verdict_requires_new_judge(self):
        for name, args in (("write", {"path": self.file, "content": "never replace"}),
                           ("edit", {"path": "missing-edit.txt", "edits": [{"oldText": "absent", "newText": "no"}]})):
            with self.subTest(tool=name):
                before = (self.work / self.file).read_bytes()
                # Enter the normal approval path first. A rejected Intent
                # batch is not an attempted publication and cannot test this.
                replies = [agent.call("intent", "start_intent", {"preserve": "Keep the fixture"}),
                           wire.answer("Propose checking the fixture before updating it."),
                           *self.judge_attempt("before-" + name, "REACHED\nRead the fixture."),
                           agent.call("failed-" + name, name, args),
                           *self.judge_attempt("after-" + name, "REACHED\nRead the fixture again."),
                           wire.answer("RECHECK-FINAL-" + name)]
                out, err, req = self.exchange(["/goal " + GOAL, "/approve", "/goal"], replies)
                self.assertIn("Intent", err)
                req = req[2:]
                self.assertEqual(len(req), 8)
                self.assert_judge(req[1])
                self.assert_judge(req[5])
                self.assert_evidence(req[2], "before-" + name)
                self.assert_evidence(req[6], "after-" + name)
                failed = next(row for row in req[4]["messages"] if row.get("tool_call_id") == "failed-" + name)
                self.assertTrue(failed["content"].lower().startswith("error"), failed["content"])
                self.assertNotIn("Intent", failed["content"])
                self.assertEqual((self.work / self.file).read_bytes(), before)
                self.assertFalse((self.work / "missing-edit.txt").exists())
                self.assertIn("RECHECK-FINAL-" + name, out)
                self.assertIn("Goal confirmed by the judge.", out + err)
                self.assertIn("There is no goal.", out + err)

    def test_finishing_without_judge_has_three_reminders_then_stops(self):
        replies = [wire.answer("FINISH-ONE"), wire.answer("FINISH-TWO"),
                   wire.answer("FINISH-THREE"), wire.answer("FINAL-WITHOUT-JUDGE")]
        out, err, req = self.exchange(["/goal " + GOAL, "/goal", "/goal off", "/goal"], replies)
        self.assertEqual(len(req), 4, "goal must stop after three reminders")
        for request in req[1:]:
            self.assertIn("judge", str(request["messages"]).lower())
        self.assertIn("FINAL-WITHOUT-JUDGE", out)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertNotIn("Goal confirmed by the judge.", out + err)
        self.assertIn("The goal: " + GOAL, out + err)
        self.assertIn("The goal is gone.", out + err)
        self.assertIn("There is no goal.", out + err)

    def test_new_forgets_pending_goal_without_another_model_request(self):
        replies = [wire.answer("FINISH-ONE"), wire.answer("FINISH-TWO"),
                   wire.answer("FINISH-THREE"), wire.answer("STILL-UNCONFIRMED")]
        out, err, req = self.exchange(["/goal " + GOAL, "/new", "/goal"], replies)
        self.assertEqual(len(req), 4)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertIn("There is no goal.", out + err)

    def test_successful_resume_forgets_pending_goal(self):
        self.responses.append(wire.http(wire.answer("OLD-SESSION-ANSWER")))
        wire.Chat.client(self, "--interactive", stdin="old session\n/exit\n")
        old, = self.files()
        self.responses.extend(wire.http(wire.answer(text)) for text in
                              ("FINISH-ONE", "FINISH-TWO", "FINISH-THREE", "STILL-UNCONFIRMED"))
        out, err = wire.Chat.client(self, "--interactive", stdin=(
            "/goal " + GOAL + "\n/resume " + old.name + "\n/goal\n/exit\n"))
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 5)
        self.assertIn("Goal unconfirmed. Review the result before continuing.", out + err)
        self.assertIn("There is no goal.", out + err)
        self.assertNotIn("Cannot load", err)
        self.assertNotIn("Cannot open", err)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    GoalControls.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
