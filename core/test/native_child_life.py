# SPDX-License-Identifier: Apache-2.0
"""Exercise protected child lifecycle against a local scripted model.

    Set ZARYA_BASH to the PSEC-capable Git for Windows bin/bash.exe.
    python -B -X utf8 core/test/native_child_life.py path/to/zarya.exe

These checks use a disposable project and a loopback fixture without loading weights.
"""
import os
from pathlib import Path
import sys
import time
import unittest


import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_interrupt as interrupt
import native_sandbox as sandbox
import native_terminal as tty


class ChildLife(unittest.TestCase):
    setUp = interrupt.Interrupt.setUp
    tearDown = wire.Chat.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    commands = sandbox.Sandbox.commands
    assert_ready = interrupt.Interrupt.assert_ready

    def test_timeout_stops_process_tree_and_allows_fresh_command(self):
        # The running descendant holds a read handle: after the timeout the
        # exclusive-open check proves it is gone, not merely that its shell
        # returned a failure. The sleep is cut short by the job, not awaited.
        command = ("(/usr/bin/printf TIMEOUT_CHILD_STARTED; /usr/bin/sleep 12; "
                   "/usr/bin/printf LATE_TIMEOUT) < witness.txt & wait")
        self.env["ZARYA_NO_SESSION"] = "1"
        self.assertTrue(interrupt.exclusive_read(self.witness))
        first, second = self.commands(
            {"command": command, "timeout": 0.85},
            {"command": "/usr/bin/printf AFTER_TIMEOUT", "timeout": 5})
        self.assertIs(first["bad"], True, first)
        self.assertIsNone(first["exit"])
        self.assertIn("timeout", first["text"].lower())
        self.assertIn("TIMEOUT_CHILD_STARTED", first["text"])
        self.assertNotIn("LATE_TIMEOUT", first["text"])
        self.assertTrue(interrupt.exclusive_read(self.witness), "timeout left a process holding the input")
        self.assertIs(second["bad"], False, second)
        self.assertEqual(second["exit"], 0)
        self.assertIn("AFTER_TIMEOUT", second["text"])

    def test_parent_exit_does_not_release_live_descendant(self):
        # Delay the parent briefly so the child can open the witness before
        # the parent exits. The descendant inherits the output pipe and
        # outlives its shell unless the host observes and kills the WinJob.
        command = ("(/usr/bin/printf DESCENDANT_READY; /usr/bin/sleep 12; "
                   "/usr/bin/printf LATE_DESCENDANT) < witness.txt & "
                   "/usr/bin/sleep 0.4; /usr/bin/printf PARENT_RETURNED")
        self.env["ZARYA_NO_SESSION"] = "1"
        started = time.monotonic()
        first, second = self.commands(
            {"command": command, "timeout": 8},
            {"command": "/usr/bin/printf AFTER_DESCENDANT", "timeout": 5})
        self.assertLess(time.monotonic() - started, 11, "waited for the descendant instead of stopping it")
        self.assertIs(first["bad"], True, first)
        self.assertIsNone(first["exit"])
        self.assertIn("background processes", first["text"].lower())
        self.assertIn("DESCENDANT_READY", first["text"])
        self.assertIn("PARENT_RETURNED", first["text"])
        self.assertNotIn("LATE_DESCENDANT", first["text"])
        self.assertTrue(interrupt.exclusive_read(self.witness), "exited shell left a live descendant")
        self.assertIs(second["bad"], False, second)
        self.assertIn("AFTER_DESCENDANT", second["text"])

    def test_escape_cancels_while_pipe_keeps_producing_output(self):
        # Emit small chunks repeatedly instead of flooding 50 MiB. The child
        # holds the witness until termination; only build/ready is writable.
        command = ("(/usr/bin/printf ready > build/ready; "
                   "while :; do printf 'CONTINUOUS_LINE_0123456789\\n'; "
                   "/usr/bin/sleep 0.005; done) < witness.txt & wait")
        call = agent.call("continuous", "bash", {"command": command, "output": "build", "timeout": 15})
        self.responses.append(wire.http(call))
        app = self.terminal("--sandbox", "--allow-output", "build")
        self.expect(app, "local history")
        app.key("/build exercise a continuously writing job\r")
        self.assertTrue(app.until("Running bash", 10), app.screen())
        self.assert_ready(app)
        self.assertFalse(interrupt.exclusive_read(self.witness), "child must hold the witness before cancellation")
        self.assertEqual(len(self.requests), 1)
        app.key("\x1b")
        self.assertTrue(app.until("Command cancelled", 8), app.screen())
        self.assertTrue(interrupt.exclusive_read(self.witness), "cancel returned while a descendant still ran")
        self.assertEqual(len(self.requests), 1, "cancel must not start another model request")
        session, = self.files()
        messages = fixture.messages(session)
        result, = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == "continuous"]
        self.assertIn("cancel", result["content"].lower())
        self.assertIn("CONTINUOUS_LINE", result["content"])
        self.assertLessEqual(len(result["content"].encode("utf8")), 51200 + 1024)
        self.assertNotIn("flood", result["content"].lower())
        self.assertIn(interrupt.CANCELLED, [m.get("content") for m in messages if m.get("role") == "user"])
        self.finish(app)
        self.assertFalse(self.responses)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    ChildLife.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
