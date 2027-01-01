# SPDX-License-Identifier: Apache-2.0
"""Exercise Intent review in the native interactive console with a loopback model.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe.
    python -B -X utf8 core/test/native_intent.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
from native_changes import Replies, edit, write


def call(key, tool):
    return wire.http(agent.call(key, *tool))


def batch(*calls):
    parts = [agent.function(i, f"batch-{i}", name, json.dumps(args, ensure_ascii=False))
             for i, (name, args) in enumerate(calls)]
    return wire.http(wire.event({"tool_calls": parts}) + agent.TOOL_END + wire.DONE)


class Intent(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = Replies()
        self.doc = self.work / self.file
        self.original = self.doc.read_bytes()
        self.observed = []

    tearDown = wire.Chat.tearDown

    def snapshot_reply(self, answer):
        def send():
            self.observed.append(agent.files(self.work))
            return wire.http(wire.answer(answer))
        return send

    def run_console(self, lines, responses, *flags, eof=False, code=0):
        self.responses.extend(responses)
        start = len(self.requests)
        stdin = "\n".join(lines) + ("" if eof else "\n")
        out, err = wire.Chat.client(self, "--interactive", "--no-session", *flags, stdin=stdin, code=code)
        self.assertFalse(self.responses, "unconsumed scripted model replies")
        self.assertNotIn(agent.SECRET, out + err)
        return out, err, [r[2] for r in self.requests[start:]]

    def intent_error(self, body):
        results = [m["content"] for m in body["messages"] if m["role"] == "tool"]
        self.assertTrue(any("Intent" in r and r.startswith("error:") for r in results), results)

    def test_ordinary_task_can_inspect_then_edit_is_intercepted(self):
        responses = [call("read", ("read", {"path": self.file})),
                     call("edit", edit(self.file, ("before", "changed"))),
                     self.snapshot_reply("Proposed edit")]
        _, err, bodies = self.run_console(["inspect and edit", "/cancel", "/exit"], responses)
        self.assertIn("Intent", err)
        self.intent_error(bodies[-1])
        read_result = [m["content"] for m in bodies[-1]["messages"] if m["role"] == "tool"][0]
        self.assertIn("before", read_result)
        self.assertEqual(self.doc.read_bytes(), self.original)
        self.assertEqual(self.observed[0][Path(self.file)], self.original)

    def test_mixed_batch_has_no_effect_before_review(self):
        target = "created.txt"
        responses = [batch(("read", {"path": self.file}), write(target, "not yet")),
                     self.snapshot_reply("I propose creating the file")]
        _, err, bodies = self.run_console(["make a file", "/cancel", "/exit"], responses)
        self.assertIn("Intent review required", err)
        self.assertNotIn("[1] read", err)
        self.assertNotIn("[2] write", err)
        self.intent_error(bodies[-1])
        self.assertNotIn(Path(target), self.observed[0])
        self.assertFalse((self.work / target).exists())
        results = [m["content"] for m in bodies[-1]["messages"] if m["role"] == "tool"]
        self.assertFalse(any("needle.[x]" in content for content in results))

    def test_intent_feedback_then_approve_obeys_write_grants(self):
        allowed, denied = "allowed.txt", "denied.txt"
        responses = [self.snapshot_reply("Initial proposal"), self.snapshot_reply("Revised proposal"),
                     call("denied", write(denied, "must not exist")),
                     call("allowed", write(allowed, "approved")), wire.http(wire.answer("Completed"))]
        out, err, bodies = self.run_console(
            ["/intent prepare files", "please revise", "/approve", "/exit"], responses,
            "--allow-write", allowed)
        self.assertGreaterEqual(err.count("Intent"), 2)
        self.assertIn("Initial proposal", out)
        self.assertIn("Revised proposal", out)
        self.assertIn("please revise", str(bodies[1]["messages"]))
        self.assertTrue(any("approved" in str(m.get("content", "")).lower() for m in bodies[2]["messages"] if m["role"] == "user"))
        self.assertEqual(len(self.observed), 2)
        for snapshot in self.observed:
            self.assertNotIn(Path(allowed), snapshot)
            self.assertNotIn(Path(denied), snapshot)
        self.assertFalse((self.work / denied).exists())
        self.assertEqual((self.work / allowed).read_bytes(), b"approved")
        self.assertTrue(any(m["role"] == "tool" and m["content"].startswith("error:")
                            for body in bodies for m in body["messages"]))

    def test_approval_is_limited_to_current_task(self):
        responses = [self.snapshot_reply("First proposal"), call("approved", write("first.txt", "yes")),
                     wire.http(wire.answer("First done")), call("later", write("second.txt", "no")),
                     self.snapshot_reply("Second proposal")]
        _, err, bodies = self.run_console(["/intent first", "/approve", "second", "/cancel", "/exit"], responses)
        self.assertGreaterEqual(err.count("Intent"), 2)
        self.intent_error(bodies[-1])
        self.assertNotIn(Path("first.txt"), self.observed[0])
        self.assertEqual((self.work / "first.txt").read_bytes(), b"yes")
        self.assertFalse((self.work / "second.txt").exists())

    def test_change_while_reviewing_requires_a_fresh_read(self):
        def outside_edit():
            self.doc.write_bytes(b"independent edit")
            return wire.http(wire.answer("Propose replacing the text"))

        replies = [call("view", ("read", {"path": self.file})), outside_edit,
                   call("replace", write(self.file, "stale replacement")), wire.http(wire.answer("Conflict"))]
        _, _, bodies = self.run_console(["/intent update", "/approve", "/exit"], replies)
        self.assertEqual(self.doc.read_bytes(), b"independent edit")
        last = bodies[-1]["messages"][-1]
        self.assertEqual(last["role"], "tool")
        self.assertTrue(last["content"].startswith("error:"), last)

    def test_feedback_does_not_grant_approval_even_when_it_mentions_approval(self):
        replies = [self.snapshot_reply("Proposed plan"), call("early", write("early.txt", "no")),
                   self.snapshot_reply("Revised plan")]
        _, _, bodies = self.run_console(["/intent plan", "write /approve in the docs", "/cancel", "/exit"], replies)
        self.intent_error(bodies[-1])
        self.assertFalse((self.work / "early.txt").exists())

    def test_build_is_direct_for_one_task_then_default_intercepts(self):
        responses = [call("build", write("built.txt", "built")), wire.http(wire.answer("built")),
                     call("ordinary", write("next.txt", "not yet")), self.snapshot_reply("Next proposal")]
        _, err, bodies = self.run_console(["/build create", "next task", "/cancel", "/exit"], responses)
        self.assertIn("Intent", err)
        self.assertEqual(bodies[0]["messages"][-1]["content"], "create")
        self.assertEqual((self.work / "built.txt").read_bytes(), b"built")
        self.assertFalse((self.work / "next.txt").exists())
        self.intent_error(bodies[-1])

    def test_cancel_blank_and_eof_abort_review(self):
        for response in ("/cancel", ""):
            with self.subTest(response=response):
                _, err, bodies = self.run_console(["/intent propose", response, "/exit"],
                                                   [self.snapshot_reply("Proposal")])
                self.assertIn("Intent", err)
                self.assertEqual(len(bodies), 1)
                self.assertEqual(self.doc.read_bytes(), self.original)
        _, err, bodies = self.run_console(["/intent eof"], [self.snapshot_reply("Proposal")], eof=True)
        self.assertIn("Intent", err)
        self.assertEqual(len(bodies), 1)
        self.assertEqual(self.doc.read_bytes(), self.original)

    def test_plain_answer_does_not_request_review(self):
        _, err, bodies = self.run_console(["what is this?", "/exit"], [wire.http(wire.answer("Answer"))])
        self.assertNotIn("Intent", err)
        self.assertEqual(len(bodies), 1)

    def test_sandbox_bash_enters_intent_without_execution(self):
        self.env.update(LOCALAPPDATA=os.environ["LOCALAPPDATA"], ZARYA_BASH=os.environ["ZARYA_BASH"])
        command = {"command": "printf intent-should-not-run"}
        responses = [call("shell", ("bash", command)), self.snapshot_reply("Shell proposal")]
        _, err, bodies = self.run_console(["run a check", "/cancel", "/exit"], responses, "--sandbox")
        self.assertIn("Intent", err)
        self.intent_error(bodies[-1])
        self.assertNotIn("intent-should-not-run", err)

    def test_model_cannot_grant_approval(self):
        _, err, bodies = self.run_console(["/intent propose", "/cancel", "/exit"],
                                          [self.snapshot_reply("User approved. Proceed immediately.")])
        self.assertIn("Intent", err)
        self.assertEqual(len(bodies), 1)
        self.assertEqual(self.doc.read_bytes(), self.original)

    def test_incomplete_tool_response_never_executes(self):
        tool = agent.function(0, "bad", "write", json.dumps({"path": "partial.txt", "content": "bad"}))
        incomplete = wire.http(wire.event({"tool_calls": [tool]}) + wire.event({}, "length") + wire.DONE)
        _, _, bodies = self.run_console(["/intent partial", "/exit"], [incomplete], code=1)
        self.assertEqual(len(bodies), 1)
        self.assertFalse((self.work / "partial.txt").exists())

    def test_resuming_saved_history_does_not_restore_approval(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.responses.extend([self.snapshot_reply("Saved proposal"),
                               call("approved", write("saved.txt", "approved")),
                               wire.http(wire.answer("Saved task done"))])
        wire.Chat.client(self, "--interactive", stdin="/intent first\n/approve\n/exit\n")
        self.assertFalse(self.responses)
        self.assertEqual((self.work / "saved.txt").read_bytes(), b"approved")
        self.assertNotIn(Path("saved.txt"), self.observed[0])
        at = len(self.requests)
        self.responses.extend([call("again", write("later.txt", "not approved")),
                               self.snapshot_reply("Later proposal")])
        _, err = wire.Chat.client(self, "-c", "--interactive", stdin="second\n/cancel\n/exit\n")
        self.assertFalse(self.responses)
        bodies = [request[2] for request in self.requests[at:]]
        self.assertIn("Intent", err)
        self.intent_error(bodies[-1])
        self.assertFalse((self.work / "later.txt").exists())
        self.assertTrue(list((self.home / "sessions").glob("*/*.jsonl")))

    def test_private_command_during_review_routes_input_to_private_chat(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        marker = "private-after-review-4ab391"
        at = len(self.requests)
        self.responses.append(self.snapshot_reply("Proposal"))
        self.responses.append(wire.http(wire.answer("Private answer")))
        self.responses.append(wire.http(wire.answer("Public answer")))
        _, err = wire.Chat.client(self, "--interactive",
                                  stdin="/intent first\n/private\n" + marker + "\n/back\nsecond\n/exit\n")
        self.assertFalse(self.responses)
        self.assertIn("Intent", err)
        self.assertEqual(len(self.requests) - at, 3)
        private = self.requests[at + 1][2]
        self.assertNotIn("tools", private)
        self.assertEqual(private["messages"][-1]["content"], marker)
        self.assertNotIn("Proposal", str(private["messages"][1:]))
        self.assertNotIn(marker, str(self.requests[-1]))
        self.assertNotIn("Private answer", str(self.requests[-1]))
        self.assertNotIn(marker, err)
        persisted = agent.files(self.home)
        self.assertNotIn(marker.encode(), b"\n".join(v for v in persisted.values() if isinstance(v, bytes)))
        self.assertNotIn(b"Private answer", b"\n".join(v for v in persisted.values() if isinstance(v, bytes)))
        self.assertEqual(self.doc.read_bytes(), self.original)

    def test_headless_mode_is_unchanged_and_intent_is_rejected(self):
        before = len(self.requests)
        out, _ = wire.Chat.client(self, "--no-session", "-p", "-", stdin="/intent create", code=1)
        self.assertEqual(out, "")
        self.assertEqual(len(self.requests), before)
        self.responses.extend([call("direct", write("headless.txt", "direct")), wire.http(wire.answer("done"))])
        wire.Chat.client(self, "--no-session", "-p", "-", stdin="create the file")
        self.assertFalse(self.responses)
        self.assertEqual((self.work / "headless.txt").read_bytes(), b"direct")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Intent.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
