# SPDX-License-Identifier: Apache-2.0
"""Check job permissions, review modes, status and session replay on Windows.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe, then:
    python -B -X utf8 core/test/native_job_modes.py path/to/zarya.exe

The model is a local scripted loopback fixture; all project files are temporary.
No real model, GPU, external network or build is used.
"""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_interrupt as interrupt
import native_sandbox as sandbox
import native_terminal as tty
from native_changes import Replies, write


STOPPED = "Unfinished sandbox jobs were stopped"
SPEC = "# Design\n\nKeep the existing data.\n\nVerify the result.\n"


def response(key, name, args):
    return wire.http(agent.call(key, name, args))


def names(body):
    return {item["function"]["name"] for item in body.get("tools", [])}


def results(body):
    return [item["content"] for item in body["messages"] if item.get("role") == "tool"]


class JobModes(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def setUp(self):
        sandbox.Sandbox.setUp(self)
        self.responses = Replies()
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.env.update(ZARYA_QUIET="0.15", ZARYA_PATIENCE="0.25")
        self.sessions = self.home / "sessions"
        self.assertTrue((self.tools / "sleep.exe").is_file(), "Git for Windows sleep.exe is required")
        self.witness = self.work / "witness.txt"
        self.witness.write_bytes(b"read-only job witness\n")
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_forged_job_has_no_authority_without_sandbox_or_in_private(self):
        for flags in ((), ("--read-only",)):
            with self.subTest(flags=flags):
                before = len(self.requests)
                self.responses.extend([response("forged", "job", {"action": "stop", "id": 1}),
                                       wire.http(wire.answer("No job ran"))])
                out, _ = wire.Chat.client(self, *flags, "--json", "-p", "-", stdin="inspect")
                rows = [json.loads(line) for line in out.splitlines()]
                call_result, = [row for row in rows if row["type"] == "result"]
                self.assertTrue(call_result["bad"], call_result)
                self.assertIsNone(call_result["running"])
                self.assertTrue(call_result["text"].startswith("error:"), call_result)
                self.assertEqual(len(self.requests), before + 2)
                self.assertNotIn("job", names(self.requests[before][2]))
                self.assertTrue(interrupt.exclusive_read(self.witness))
        before = len(self.requests)
        self.responses.append(response("private-forgery", "job", {"action": "stop", "id": 1}))
        out, err = wire.Chat.client(self, "--private", "-p", "-", stdin="private question", code=1)
        self.assertEqual(out, "")
        self.assertTrue(err)
        self.assertEqual(len(self.requests), before + 1)
        self.assertNotIn("job", names(self.requests[-1][2]))
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_auto_and_intent_intercept_forged_job(self):
        for prompt, offered in (("Inspect and propose", True), ("/intent Inspect and propose", False)):
            with self.subTest(prompt=prompt):
                before = len(self.requests)
                self.responses.extend([response("review-job", "job", {"action": "stop", "id": 1}),
                                       wire.http(wire.answer("Proposal only"))])
                out, err = wire.Chat.client(self, "--interactive", "--no-session", "--sandbox",
                                           stdin=prompt + "\n/cancel\n/exit\n")
                self.assertEqual(len(self.requests), before + 2)
                self.assertEqual("job" in names(self.requests[before][2]), offered)
                denial = results(self.requests[before + 1][2])
                self.assertTrue(any(row.startswith("error:") and "Intent" in row for row in denial), denial)
                self.assertIn("Intent", err)
                self.assertNotIn("[Job 1 was stopped", out + err)
                self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_spec_refuses_forged_job_before_drafting(self):
        before = len(self.requests)
        self.responses.extend([
            response("spec-job", "job", {"action": "stop", "id": 1}),
            response("draft", *write("SPEC.md", SPEC)),
            response("read-spec", "read", {"path": "SPEC.md"}),
            wire.http(wire.answer("Draft ready")),
        ])
        out, err = wire.Chat.client(self, "--interactive", "--no-session", "--sandbox",
                                    stdin="/spec Plan\n/cancel\n/exit\n")
        self.assertEqual(len(self.requests), before + 4)
        self.assertNotIn("job", names(self.requests[before][2]))
        denial = results(self.requests[before + 1][2])
        self.assertTrue(any(row.startswith("error:") for row in denial), denial)
        self.assertIn("/approve", err)
        self.assertEqual((self.work / "SPEC.md").read_text(encoding="utf8"), SPEC)
        self.assertNotIn("[Job 1 was stopped", out + err)
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_explicit_zero_never_selects_latest_job(self):
        self.responses.extend([response("zero", "job", {"action": "stop", "id": 0}),
                               wire.http(wire.answer("Denied"))])
        out, _ = wire.Chat.client(self, "--sandbox", "--json", "-p", "-", stdin="inspect")
        row, = [json.loads(line) for line in out.splitlines() if json.loads(line)["type"] == "result"]
        self.assertTrue(row["bad"])
        self.assertIn("id", row["text"].lower())
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_wait_can_be_cancelled_without_a_second_inference_or_live_descendants(self):
        import console
        command = "(/usr/bin/printf WAIT_STARTED; /usr/bin/sleep 20) < witness.txt & wait"
        self.responses.extend([
            response("begin", "bash", {"command": command, "timeout": 15}),
            response("wait", "job", {"action": "wait", "seconds": 12}),
        ])
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--sandbox")
            self.expect(app, "local history")
            app.key("/build Wait for a long check\r")
            self.expect(app, lambda screen: "Job 1" in screen and "Esc stop" in screen)
            self.assertFalse(interrupt.exclusive_read(self.witness))
            app.key("\x1b")
            self.assertTrue(app.until("Command cancelled", 8), app.screen())
            self.expect(app, lambda screen: "›" in screen.rsplit("Command cancelled", 1)[-1])
            self.assertTrue(interrupt.exclusive_read(self.witness))
            self.assertEqual(len(self.requests), 2)
            self.finish(app)
        path, = self.files()
        journal = path.read_text(encoding="utf8")
        self.assertIn("cancelled by the operator", journal)

    def test_job_status_next_task_and_resume_do_not_reuse_running_ids(self):
        import console
        captured = []
        old_feed = console.Grid.feed

        def record(grid, data):
            captured.append(data)
            return old_feed(grid, data)

        first = "(/usr/bin/printf ONE_READY; /usr/bin/sleep 8) < witness.txt & wait"
        second = "(/usr/bin/printf TWO_READY; /usr/bin/sleep 8) < witness.txt & wait"
        self.responses.extend([
            response("first-bash", "bash", {"command": first, "timeout": 10}),
            wire.http(wire.answer("FIRST_FINISHED")),
            response("second-bash", "bash", {"command": second, "timeout": 10}),
            response("old-job", "job", {"action": "stop", "id": 1}),
            response("new-job", "job", {"action": "stop", "id": 2}),
            wire.http(wire.answer("SECOND_FINISHED")),
        ])
        with patch.object(console, "EXE", self.exe), patch.object(console.Grid, "feed", record):
            app = self.terminal("--sandbox")
            self.expect(app, "local history")
            app.key("/build First task\r")
            self.expect(app, STOPPED)
            self.assertTrue(interrupt.exclusive_read(self.witness), "first task left a process running")
            app.key("/build Second task\r")
            self.expect(app, "SECOND_FINISHED")
            self.assertTrue(interrupt.exclusive_read(self.witness), "second task left a process running")
            self.finish(app)

        self.assertEqual(len(self.requests), 6)
        prior, first_result, second_start, old_result, new_result, final = [r[2] for r in self.requests]
        self.assertIn("job", names(prior))
        spec, = [t["function"]["parameters"] for t in prior["tools"] if t["function"]["name"] == "job"]
        self.assertEqual(spec["required"], ["action"])
        self.assertIs(spec["additionalProperties"], False)
        self.assertEqual(set(spec["properties"]), {"action", "id", "seconds"})
        self.assertEqual(set(spec["properties"]["action"]["enum"]), {"wait", "stop"})
        self.assertIn("job 1", results(first_result)[-1].lower())
        self.assertIn(STOPPED, str(second_start["messages"]))
        self.assertIn("job 2", results(old_result)[-1].lower())
        self.assertIn("no such job", results(new_result)[-1].lower())
        self.assertIn("stopped", results(final)[-1].lower())
        output = "".join(captured)
        self.assertRegex(output.lower(), r"\[\d+\]\s+job\s+(?:\.\.\.|done|failed)")
        self.assertNotIn("unknown ...", output.lower())

        path, = self.files()
        journal = path.read_text(encoding="utf8")
        self.assertIn(STOPPED, journal)
        self.responses.extend([response("resumed-old-job", "job", {"action": "stop", "id": 1}),
                               wire.http(wire.answer("RESUMED"))])
        before = len(self.requests)
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--sandbox")
            self.expect(app, "local history")
            app.key("/resume " + path.name + "\r")
            self.expect(app, "SECOND_FINISHED")
            app.key("/build After resume\r")
            self.expect(app, "RESUMED")
            self.finish(app)
        self.assertEqual(len(self.requests), before + 2)
        replay = self.requests[before][2]["messages"]
        self.assertIn(STOPPED, str(replay))
        self.assertIn("no such job", results(self.requests[-1][2])[-1].lower())
        self.assertTrue(interrupt.exclusive_read(self.witness))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    JobModes.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
