# SPDX-License-Identifier: Apache-2.0
"""Exercise model-requested workflow selection in the native console.

    python -B -X utf8 core/test/native_workflow.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
from native_changes import Replies, write


def call(key, name, args):
    return wire.http(agent.call(key, name, args))


def batch(*calls):
    tools = [agent.function(i, f"batch-{i}", name, json.dumps(args, ensure_ascii=False))
             for i, (name, args) in enumerate(calls)]
    return wire.http(wire.event({"tool_calls": tools}) + agent.TOOL_END + wire.DONE)


def ask():
    return {"question": "Which design?", "options": [
        {"label": "Keep", "about": "Keep the data"}, {"label": "Change"}]}


def names(body):
    return {t["function"]["name"] for t in body.get("tools", [])}


def results(body):
    return [r["content"] for r in body["messages"] if r["role"] == "tool"]


class Workflow(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = Replies()
        self.observed = []

    tearDown = wire.Chat.tearDown

    def snapshot(self, answer):
        def reply():
            self.observed.append(agent.files(self.work))
            return wire.http(wire.answer(answer))
        return reply

    def console(self, lines, replies, *flags, code=0):
        self.responses.extend(replies)
        at = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", *flags,
                                    stdin="\n".join(lines) + "\n", code=code)
        self.assertFalse(self.responses, "scripted model replies were not consumed")
        self.assertNotIn(agent.SECRET, out + err)
        return out, err, [r[2] for r in self.requests[at:]]

    def assert_menus(self, body, available):
        actual = names(body)
        for tool in ("start_intent", "choose_workflow"):
            self.assertEqual(tool in actual, available, (tool, actual))

    def test_start_intent_blocks_changes_until_explicit_approval(self):
        replies = [call("begin", "start_intent", {"preserve": "Keep existing data"}),
                   call("read", "read", {"path": self.file}),
                   call("early", *write("early.txt", "wrong")), self.snapshot("Proposal"),
                   call("accepted", *write("approved.txt", "yes")), wire.http(wire.answer("Done"))]
        _, err, bodies = self.console(["work", "/approve", "/exit"], replies)
        self.assert_menus(bodies[0], True)
        self.assert_menus(bodies[1], False)
        self.assertNotIn("ask_user", names(bodies[1]))
        self.assertTrue(any(r.startswith("error:") for r in results(bodies[3])))
        self.assertNotIn(Path("early.txt"), self.observed[0])
        self.assertNotIn(Path("approved.txt"), self.observed[0])
        self.assertEqual((self.work / "approved.txt").read_bytes(), b"yes")
        self.assertFalse((self.work / "early.txt").exists())
        self.assertIn("/approve", err)

    def test_choice_build_is_one_shot_and_reentry_is_refused(self):
        replies = [call("choose", "choose_workflow", {}),
                   call("again", "choose_workflow", {}),
                   call("begin-again", "start_intent", {"preserve": "Nothing"}),
                   call("write", *write("built.txt", "done")), wire.http(wire.answer("Done"))]
        _, _, bodies = self.console(["task", "1", "/exit"], replies)
        self.assert_menus(bodies[0], True)
        self.assert_menus(bodies[1], False)
        self.assertTrue(results(bodies[2])[-1].startswith("error:"))
        self.assertTrue(results(bodies[3])[-1].startswith("error:"))
        self.assertEqual((self.work / "built.txt").read_bytes(), b"done")
        self.assertIn("ask_user", names(bodies[1]))

    def test_choice_intent_needs_review_and_cannot_reenter(self):
        replies = [call("choose", "choose_workflow", {}),
                   call("again", "start_intent", {"preserve": "Keep data"}),
                   call("early", *write("early.txt", "bad")), self.snapshot("Plan")]
        _, err, bodies = self.console(["task", "4", "/cancel", "/exit"], replies)
        self.assert_menus(bodies[1], False)
        self.assertNotIn("ask_user", names(bodies[1]))
        self.assertTrue(results(bodies[2])[-1].startswith("error:"))
        self.assertTrue(results(bodies[3])[-1].startswith("error:"))
        self.assertIn("/approve", err)
        self.assertFalse((self.work / "early.txt").exists())

    def test_choice_spec_and_interview_use_existing_task_and_inspection(self):
        for mode in ("2", "3"):
            with self.subTest(mode=mode):
                (self.work / "SPEC.md").unlink(missing_ok=True)
                replies = [call("inspect", "read", {"path": self.file}), call("choose", "choose_workflow", {})]
                if mode == "3":
                    replies.append(call("question", "ask_user", ask()))
                replies.extend([call("draft", *write("SPEC.md", "# Plan\nTest it.\n")),
                                call("full", "read", {"path": "SPEC.md"}), self.snapshot("Draft done")])
                lines = ["original task", mode] + (["1"] if mode == "3" else []) + ["/cancel", "/exit"]
                out, err, bodies = self.console(lines, replies)
                self.assert_menus(bodies[0], True)
                self.assert_menus(bodies[2], False)
                self.assertEqual("ask_user" in names(bodies[2]), mode == "3")
                self.assertIn("original task", str(bodies[2]["messages"]))
                self.assertIn("# Plan", out)
                self.assertIn("/approve", err)
                self.assertEqual((self.work / "SPEC.md").read_bytes(), b"# Plan\nTest it.\n")

    def test_cancel_menu_stops_task_without_dispatch(self):
        _, _, bodies = self.console(["task", "0", "/exit"], [call("choose", "choose_workflow", {})])
        self.assertEqual(len(bodies), 1)
        self.assertFalse((self.work / "SPEC.md").exists())

    def test_question_answer_cannot_approve_auto_or_enable_writes(self):
        replies = [call("ask", "ask_user", ask()), call("write", *write("early.txt", "bad")),
                   self.snapshot("Proposal")]
        _, _, bodies = self.console(["task", "approved", "/cancel", "/exit"], replies)
        self.assertIn("ask_user", names(bodies[0]))
        self.assertTrue(any("approved" in r for r in results(bodies[1])))
        self.assertTrue(any(r.startswith("error:") for r in results(bodies[2])))
        self.assertFalse((self.work / "early.txt").exists())

    def test_malformed_requests_do_not_select_mode(self):
        invalid = [("choose_workflow", {"mode": "build"}), ("start_intent", {}),
                   ("start_intent", {"preserve": "  "}), ("start_intent", {"preserve": 9}),
                   ("start_intent", {"preserve": "x", "approved": True})]
        replies = [call(f"bad-{i}", name, args) for i, (name, args) in enumerate(invalid)]
        replies += [call("write", *write("early.txt", "bad")), self.snapshot("Proposal")]
        _, _, bodies = self.console(["task", "/cancel", "/exit"], replies)
        for body in bodies[1:len(invalid) + 1]:
            self.assertTrue(results(body)[-1].startswith("error:"))
            self.assert_menus(body, True)
        self.assertFalse((self.work / "early.txt").exists())

    def test_menu_and_write_batch_never_changes_project(self):
        before = agent.files(self.work)
        bad = batch(("choose_workflow", {}), write("escape.txt", "bad"))
        _, err, bodies = self.console(["task", "1", "/exit"], [bad], code=1)
        self.assertEqual(len(bodies), 1)
        self.assertIn("Invalid tool call batch", err)
        self.assertEqual(agent.files(self.work), before)
        self.assertFalse((self.work / "escape.txt").exists())

    def test_menus_unavailable_headless_readonly_and_private(self):
        variants = [("--no-session", "-p", "-"), ("--interactive", "--no-session", "--read-only"),
                    ("--private", "-p", "-")]
        for flags in variants:
            with self.subTest(flags=flags):
                before = len(self.requests)
                self.responses.extend([call("forged", "choose_workflow", {}), wire.http(wire.answer("Done"))])
                data = "task\n/exit\n" if "--interactive" in flags else "task"
                p = subprocess.run([self.exe, *flags], cwd=self.work, env=self.env, input=data.encode(),
                                   capture_output=True, timeout=12)
                new = [r[2] for r in self.requests[before:]]
                if "--private" in flags:
                    self.assertEqual(p.returncode, 1)
                    self.assertEqual(len(new), 1)
                else:
                    self.assertEqual(p.returncode, 0)
                    self.assertEqual(len(new), 2)
                    self.assertTrue(results(new[-1])[-1].startswith("error:"))
                self.assert_menus(new[0], False)
                self.assertNotIn("ask_user", names(new[0]))
                self.assertNotIn(b"1 Build now", p.stderr)
                self.responses.clear()

    def test_saved_session_does_not_restore_selection(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.responses.extend([call("choose", "choose_workflow", {}),
                               call("direct", *write("first.txt", "yes")), wire.http(wire.answer("Done"))])
        wire.Chat.client(self, "--interactive", stdin="first\n1\n/exit\n")
        self.assertFalse(self.responses)
        at = len(self.requests)
        self.responses.extend([call("later", *write("second.txt", "no")), self.snapshot("Later proposal")])
        _, err = wire.Chat.client(self, "-c", "--interactive", stdin="second\n/cancel\n/exit\n")
        self.assertFalse(self.responses)
        bodies = [r[2] for r in self.requests[at:]]
        self.assert_menus(bodies[0], True)
        self.assertIn("/approve", err)
        self.assertEqual((self.work / "first.txt").read_bytes(), b"yes")
        self.assertFalse((self.work / "second.txt").exists())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Workflow.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
