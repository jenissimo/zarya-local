# SPDX-License-Identifier: Apache-2.0
"""Exercise real Windows sandbox background jobs with a scripted loopback model.

Set ZARYA_BASH to a compatible Git for Windows bin/bash.exe, then run:
    python -B -X utf8 core/test/native_jobs.py path/to/zarya.exe

The project, output directory, model and state are disposable. This suite uses
no external endpoint or weights. It tests the native contract: a task's jobs
must not outlive that task, which is stricter than the old Rust client.
"""
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_interrupt as interrupt
import native_sandbox as sandbox


class Jobs(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    def setUp(self):
        sandbox.Sandbox.setUp(self)
        self.responses = changes.Replies()
        self.env.update(ZARYA_QUIET="0.15", ZARYA_PATIENCE="0.25")
        for tool in ("sleep.exe", "head.exe", "tr.exe"):
            self.assertTrue((self.tools / tool).is_file(), f"Git for Windows {tool} is required")
        self.witness = self.work / "witness.txt"
        self.witness.write_bytes(b"read-only handle witness\n")
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def run_steps(self, steps, *, flags=("--sandbox",), callbacks=None):
        """A callback runs on the fixture server only after the previous result arrived."""
        self.assertFalse(self.responses)
        callbacks = callbacks or {}
        for i, (tool, arguments) in enumerate(steps):
            reply = wire.http(agent.call(f"call-{i}", tool, arguments))
            if i in callbacks:
                def delayed(action=callbacks[i], body=reply):
                    action()
                    return body
                self.responses.append(delayed)
            else:
                self.responses.append(reply)
        final = wire.http(wire.answer(agent.FINAL))
        if len(steps) in callbacks:
            def finish():
                callbacks[len(steps)]()
                return final
            self.responses.append(finish)
        else:
            self.responses.append(final)
        out, err = wire.Chat.client(self, *flags, "--json", "-p", "-", stdin=agent.QUESTION)
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), len(steps) + 1)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertNotIn(agent.SECRET, out + err + str(self.requests))
        calls = [row for row in rows if row["type"] == "call"]
        results = [row for row in rows if row["type"] == "result"]
        self.assertEqual(len(calls), len(steps), rows)
        self.assertEqual(len(results), len(steps), rows)
        for i, ((tool, args), call, result) in enumerate(zip(steps, calls, results)):
            self.assertEqual(call["name"], tool)
            self.assertEqual(call["id"], f"call-{i}")
            self.assertEqual(call["args"], args)
            messages = self.requests[i + 1][2]["messages"]
            self.assertEqual(messages[-1], {"role": "tool", "tool_call_id": call["id"],
                                            "content": result["text"]})
        return results

    def assert_running(self, row, number=1):
        self.assertIs(row["bad"], False, row)
        self.assertEqual(row["running"], number, row)
        self.assertIsNone(row["exit"], row)
        self.assertIn("job", row["text"].lower())

    def test_one_runtime_thread_keeps_the_foreground_deadline_and_drain(self):
        # At width one a worker can be queued until join. The client must
        # never give the model a job that cannot run while it is waiting.
        self.env["BLOOD_THREADS"] = "1"
        done, timeout, absent = self.run_steps([
            ("bash", {"command": "sleep 0.4; printf SINGLE_THREAD_DONE", "timeout": 5}),
            ("bash", {"command": "sleep 8; printf NOT_REACHED", "timeout": 0.7}),
            ("job", {"action": "wait"}),
        ])
        self.assertIsNone(done["running"])
        self.assertEqual(done["exit"], 0)
        self.assertIn("SINGLE_THREAD_DONE", done["text"])
        self.assertIsNone(timeout["running"])
        self.assertTrue(timeout["bad"])
        self.assertIn("timeout", timeout["text"].lower())
        self.assertNotIn("NOT_REACHED", timeout["text"])
        self.assertTrue(absent["bad"])
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_default_wait_includes_the_remaining_execution(self):
        release = self.work / "build" / "release.txt"
        command = ("until test -f build/release.txt; do /usr/bin/sleep 0.05; done; "
                   "/usr/bin/sleep 1.6; printf DEFAULT_WAIT")
        first, done = self.run_steps([
            ("bash", {"command": command, "output": "build", "timeout": 10}),
            ("job", {"action": "wait"}),
        ], flags=("--sandbox", "--allow-output", "build"), callbacks={1: release.touch})
        self.assert_running(first)
        self.assertEqual(done["exit"], 0)
        self.assertIn("DEFAULT_WAIT", done["text"])
        self.assertIsNone(done["running"])

    def test_wait_latest_returns_completion_once_then_unknown_id(self):
        release = self.work / "build" / "release.txt"
        command = ("/usr/bin/printf FIRST_READY; "
                   "until test -f build/release.txt; do /usr/bin/sleep 0.05; done; "
                   "/usr/bin/printf WAIT_FINAL")
        steps = [
            ("bash", {"command": command, "output": "build", "timeout": 8}),
            ("job", {"action": "wait", "seconds": 5}),
            ("job", {"action": "wait", "id": 1, "seconds": 1}),
        ]
        first, done, twice = self.run_steps(
            steps, flags=("--sandbox", "--allow-output", "build"), callbacks={1: release.touch})
        self.assert_running(first)
        self.assertIn("FIRST_READY", first["text"] + done["text"])
        self.assertIs(done["bad"], False, done)
        self.assertIsNone(done["running"])
        self.assertEqual(done["exit"], 0, done)
        self.assertIn("WAIT_FINAL", done["text"])
        self.assertIs(twice["bad"], True, twice)
        self.assertIsNone(twice["running"])
        self.assertNotIn("WAIT_FINAL", twice["text"])
        schema = self.requests[0][2]["tools"]
        names = [tool["function"]["name"] for tool in schema]
        self.assertIn("bash", names)
        self.assertIn("job", names)

    def test_stop_kills_descendant_and_result_cannot_be_collected_twice(self):
        observations = []
        command = "(printf TREE_STARTED; /usr/bin/sleep 20) < witness.txt & wait"
        steps = [("bash", {"command": command, "timeout": 15}),
                 ("job", {"action": "wait", "id": 1, "seconds": 1}),
                 ("job", {"action": "stop", "id": 1}),
                 ("job", {"action": "wait", "id": 1, "seconds": 1})]
        def before_stop():
            observations.append(interrupt.exclusive_read(self.witness))
        first, ready, stopped, again = self.run_steps(steps, callbacks={2: before_stop})
        self.assert_running(first)
        self.assert_running(ready)
        self.assertIn("TREE_STARTED", first["text"] + ready["text"])
        self.assertEqual(observations, [False], "descendant did not hold the fixture")
        self.assertIs(stopped["bad"], False, stopped)
        self.assertIsNone(stopped["running"])
        self.assertIn("stop", stopped["text"].lower())
        self.assertIs(again["bad"], True, again)
        self.assertTrue(interrupt.exclusive_read(self.witness), "stopped job retained a process or input handle")

    def test_two_jobs_have_unique_ids_and_default_selects_latest(self):
        steps = [
            ("bash", {"command": "/usr/bin/printf ONE_READY; /usr/bin/sleep 12", "timeout": 15}),
            ("bash", {"command": "/usr/bin/printf TWO_READY; /usr/bin/sleep 12", "timeout": 15}),
            ("job", {"action": "wait", "seconds": 0.3}),
            ("job", {"action": "stop"}),
            ("job", {"action": "stop"}),
        ]
        first, second, waiting, stop_second, stop_first = self.run_steps(steps)
        self.assert_running(first, 1)
        self.assert_running(second, 2)
        self.assert_running(waiting, 2)
        for row in (stop_second, stop_first):
            self.assertIs(row["bad"], False, row)
            self.assertIsNone(row["running"], row)
            self.assertIn("stop", row["text"].lower())
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_invalid_job_requests_cannot_create_or_claim_a_job(self):
        steps = [("job", {"action": "wait", "id": 999, "seconds": 1}),
                 ("job", {"action": "invalid"}),
                 ("job", {"action": "wait", "seconds": 0})]
        for row in self.run_steps(steps):
            self.assertIs(row["bad"], True, row)
            self.assertIsNone(row["running"], row)

    def test_hard_timeout_applies_while_model_is_busy_without_job_wait(self):
        # Only build/ is writable. The attempted late write demonstrates that
        # timeout stops the tree before the assistant ends the task, not just
        # that task cleanup stops it afterwards.
        late = self.work / "build" / "late.txt"
        command = ("(/usr/bin/printf TIMEOUT_STARTED; /usr/bin/sleep 3.5; "
                   "/usr/bin/printf too-late > build/late.txt; /usr/bin/sleep 10) < witness.txt & wait")
        observation = []
        def busy_model():
            threading.Event().wait(4.5)
            observation.append((late.exists(), interrupt.exclusive_read(self.witness)))
        first, = self.run_steps([("bash", {"command": command, "output": "build", "timeout": 2.5})],
                                flags=("--sandbox", "--allow-output", "build"), callbacks={1: busy_model})
        self.assert_running(first)
        self.assertIn("TIMEOUT_STARTED", first["text"])
        self.assertEqual(observation, [(False, True)], "hard timeout did not finish while model was busy")
        self.assertFalse(late.exists())
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_firehose_drains_while_model_response_is_pending(self):
        # The process writes >64 KiB after the running result has been sent,
        # while the next model response is deliberately held. A non-draining
        # pipe stalls before FIRE_DONE and cannot pass the following wait.
        # The first running result may precede even the first printf. Use
        # a two-way handoff so the flood cannot start before the model is
        # waiting and the check does not depend on a launch-time estimate.
        ready = self.work / "build" / "ready.txt"
        release = self.work / "build" / "release.txt"
        drained = self.work / "build" / "drained.txt"
        observed = []
        command = ("printf FIRE_READY > build/ready.txt; "
                   "until test -f build/release.txt; do /usr/bin/sleep 0.05; done; "
                   "/usr/bin/head -c 160000 /dev/zero | /usr/bin/tr '\\000' X; "
                   "/usr/bin/printf drained > build/drained.txt; "
                   "/usr/bin/printf FIRE_DONE")
        def busy_model():
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not ready.is_file():
                threading.Event().wait(0.025)
            observed.append((ready.is_file(), drained.exists()))
            release.touch(exist_ok=False)
            while time.monotonic() < deadline and not drained.is_file():
                threading.Event().wait(0.025)
            observed.append(drained.is_file())
        first, final = self.run_steps([("bash", {"command": command, "output": "build", "timeout": 10}),
                                       ("job", {"action": "wait", "id": 1, "seconds": 5})],
                                      flags=("--sandbox", "--allow-output", "build"), callbacks={1: busy_model})
        self.assert_running(first)
        self.assertEqual(ready.read_bytes(), b"FIRE_READY")
        self.assertEqual(observed, [(True, False), True], "output did not drain during the held model response")
        self.assertIs(final["bad"], False, final)
        self.assertEqual(final["exit"], 0, final)
        self.assertIsNone(final["running"])
        self.assertIn("FIRE_DONE", final["text"])
        self.assertLessEqual(len(final["text"].encode()), 51200 + 2048)

    def test_task_end_closes_active_job_tree(self):
        held = []
        command = "(printf END_READY; /usr/bin/sleep 20) < witness.txt & wait"
        def before_final():
            held.append(interrupt.exclusive_read(self.witness))
        # The first progress event can precede the child opening stdin.
        # Observe a still-running job with its witness handle open before
        # testing shutdown at the task boundary.
        first, ready = self.run_steps([
            ("bash", {"command": command, "timeout": 15}),
            ("job", {"action": "wait", "id": 1, "seconds": 1}),
        ], callbacks={2: before_final})
        self.assert_running(first)
        self.assert_running(ready)
        self.assertIn("END_READY", first["text"] + ready["text"])
        self.assertEqual(held, [False])
        self.assertTrue(interrupt.exclusive_read(self.witness), "a process survived the task")

    def test_background_job_keeps_psec_and_only_its_output_grant(self):
        original = self.witness.read_bytes()
        command = ("/usr/bin/printf POLICY_READY; /usr/bin/sleep 0.8; "
                   "if { /usr/bin/printf changed > witness.txt; } 2>/dev/null; then exit 31; fi; "
                   "if /usr/bin/cat .env >/dev/null 2>&1; then exit 32; fi; "
                   "/usr/bin/printf permitted > build/ok.txt || exit 33; "
                   "/usr/bin/printf POLICY_OK")
        first, done = self.run_steps([("bash", {"command": command, "output": "build", "timeout": 8}),
                                      ("job", {"action": "wait", "id": 1, "seconds": 5})],
                                     flags=("--sandbox", "--allow-output", "build"))
        self.assert_running(first)
        self.assertIs(done["bad"], False, done)
        self.assertEqual(done["exit"], 0, done)
        self.assertIn("POLICY_OK", done["text"])
        self.assertEqual(self.witness.read_bytes(), original)
        self.assertEqual((self.work / "build" / "ok.txt").read_bytes(), b"permitted")
        self.assertTrue(interrupt.exclusive_read(self.witness))

    def test_job_is_unavailable_in_unsandboxed_read_only_and_private_modes(self):
        for flags in ((), ("--read-only",), ("--private",)):
            with self.subTest(flags=flags):
                self.responses.append(wire.http(wire.answer(agent.FINAL)))
                out, _ = wire.Chat.client(self, *flags, "-p", "-", stdin="hello")
                self.assertEqual(out.strip(), agent.FINAL)
                body = self.requests[-1][2]
                names = [t["function"]["name"] for t in body.get("tools", [])]
                self.assertNotIn("job", names)
                self.assertNotIn("bash", names)
        self.assertTrue(interrupt.exclusive_read(self.witness))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Jobs.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
