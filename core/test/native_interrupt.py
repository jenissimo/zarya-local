# SPDX-License-Identifier: Apache-2.0
"""Cancel a real PSEC bash job and its descendants in a disposable ConPTY.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe.
    python -B -X utf8 core/test/native_interrupt.py path/to/zarya.exe

Only the loopback model fixture and a temporary project are used. The shell
can write only to its explicit build output grant; no external network or
real model is involved. This test intentionally waits past the child delay.
"""
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_sandbox as sandbox
import native_terminal as tty


FIRST = "long-running-child"
SECOND = "must-not-run"
CANCELLED = "[Command cancelled by the operator. Do not resume that task without a new request.]"


def batch():
    # The descendant proves its output access first, then attempts a second
    # write only after five seconds. It also holds the read-only witness open.
    command = ("(/usr/bin/printf ready > build/ready; /usr/bin/sleep 5; "
               "/usr/bin/printf too-late > build/descendant-late) < witness.txt & wait")
    after = "/usr/bin/printf ran > build/second-ran; /usr/bin/printf SECOND_RAN"
    calls = [agent.function(0, FIRST, "bash", json.dumps({"command": command, "output": "build", "timeout": 20})),
             agent.function(1, SECOND, "bash", json.dumps({"command": after, "output": "build", "timeout": 20}))]
    return wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE


def exclusive_read(path):
    # The child inherited witness.txt as stdin. On Windows, a new handle that
    # refuses shared read is incompatible with that open descendant handle.
    import _winapi
    kernel = C.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.restype = C.c_void_p
    create.argtypes = (C.c_wchar_p, C.c_uint32, C.c_uint32, C.c_void_p,
                       C.c_uint32, C.c_uint32, C.c_void_p)
    handle = create(str(path), _winapi.GENERIC_READ, 0, None, _winapi.OPEN_EXISTING, 0, None)
    if handle == C.c_void_p(-1).value:
        error = C.get_last_error()
        if error not in (32, 33):
            raise C.WinError(error)
        return False
    _winapi.CloseHandle(handle)
    return True


class Interrupt(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    tearDown = wire.Chat.tearDown

    def setUp(self):
        sandbox.Sandbox.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.sessions = self.home / "sessions"
        self.assertTrue((self.tools / "sleep.exe").is_file(), "Git for Windows sleep.exe is required")
        self.witness = self.work / "witness.txt"
        self.witness.write_bytes(b"read-only child handle witness\n")
        self.assertTrue(exclusive_read(self.witness), "the witness must be unlocked before launch")
        self.ready = self.work / "build" / "ready"
        self.late = self.work / "build" / "descendant-late"
        self.second = self.work / "build" / "second-ran"
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_ready(self, app, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.ready.is_file() and self.ready.read_bytes() == b"ready":
                    return time.monotonic()
            except OSError:
                # The child may still have the just-created file open.
                pass
            if not app.alive():
                break
            threading.Event().wait(0.025)
        self.fail("the sandboxed child did not create its readiness witness:\n" + app.screen())

    def check_run(self, key, protected=False):
        self.responses.append(wire.http(batch()))
        flags = ["--sandbox", "--allow-output", "build"]
        if protected:
            # The general sandbox fixture includes a fake credential. This
            # job needs a complete snapshot before writing to its output.
            (self.work / "settings-42.txt").unlink()
            flags.append("--protect")
        app = self.terminal(*flags)
        self.expect(app, "local history")
        self.expect(app, "›")
        app.key("/build run cancellation fixture\r")
        if not app.until(lambda screen: "Running bash" in screen and "Esc stop" in screen, 10):
            output = [m.get("content") for path in self.files() for m in fixture.messages(path) if m.get("role") == "tool"]
            self.fail(f"{app.screen().strip()}\n{output}")
        running = app.screen()
        status = next(line for line in running.splitlines() if "Running bash" in line)
        self.assertIn("Esc stop", status)
        self.assertNotIn("Waiting for headers", status)
        child_started = self.assert_ready(app)
        self.assertFalse(exclusive_read(self.witness), "the background child must hold its witness before cancellation")
        self.assertEqual(len(self.requests), 1)
        app.key(key)
        self.assertTrue(app.until("Command cancelled", 8), app.screen())
        # The prompt must be redrawn after cancellation, not just left over
        # above the live status from before the task.
        self.assertTrue(app.until(lambda screen: "›" in screen.rsplit("Command cancelled", 1)[-1], 5), app.screen())
        self.assertTrue(app.alive(), app.screen())
        self.assertTrue(exclusive_read(self.witness), "a child still holds the witness after cancellation")
        self.assertEqual(len(self.requests), 1, "the cancelled batch must not trigger another inference")
        self.assertFalse(self.second.exists())
        self.assertFalse(self.late.exists())
        self.assertEqual(self.ready.read_bytes(), b"ready")

        paths = self.files()
        self.assertEqual(len(paths), 1)
        session = paths[0]
        messages = fixture.messages(session)
        results = {m.get("tool_call_id"): m.get("content", "") for m in messages if m.get("role") == "tool"}
        self.assertIn(FIRST, results)
        self.assertIn("cancel", results[FIRST].lower())
        self.assertEqual(results.get(SECOND), "Operation aborted")
        self.assertIn(CANCELLED, [m.get("content") for m in messages if m.get("role") == "user"])
        self.assertNotIn("SECOND_RAN", results.get(SECOND, ""))

        # Switch away, reopen the exact interrupted session, and start one
        # explicitly new task. Resume must replay an aborted result, not run it.
        app.key("/new\r")
        self.expect(app, lambda screen: screen.count("local history") >= 2)
        app.key("/resume " + session.name + "\r")
        self.expect(app, lambda screen: screen.count("local history") >= 3)
        self.assertNotIn("Cannot open", app.screen())
        self.assertFalse(self.second.exists())
        self.responses.append(wire.http(wire.answer("Fresh task completed")))
        app.key("/build a new independent task\r")
        self.expect(app, "Fresh task completed")
        self.assertEqual(len(self.requests), 2)
        resumed = self.requests[-1][2]["messages"]
        tool_results = {m.get("tool_call_id"): m.get("content", "") for m in resumed if m.get("role") == "tool"}
        self.assertEqual(tool_results.get(SECOND), "Operation aborted")
        self.assertIn(CANCELLED, [m.get("content") for m in resumed if m.get("role") == "user"])
        self.assertFalse(self.responses)

        # A survivor with working output permission would now have written.
        remaining = child_started + 5.5 - time.monotonic()
        if remaining > 0:
            threading.Event().wait(remaining)
        self.assertFalse(self.late.exists(), "a descendant survived long enough to write")
        self.assertFalse(self.second.exists(), "the unexecuted batch call ran after resume")
        self.assertTrue(exclusive_read(self.witness))
        self.finish(app)
        self.assertEqual(self.files(), [session])
        final = fixture.messages(session)
        results = {m.get("tool_call_id"): m.get("content", "") for m in final if m.get("role") == "tool"}
        self.assertEqual(results.get(SECOND), "Operation aborted")
        self.assertNotIn("SECOND_RAN", results.get(SECOND, ""))
        self.assertFalse(self.late.exists())
        self.assertFalse(self.second.exists())

    def test_escape_stops_sandboxed_job_and_remainder_of_batch(self):
        self.check_run("\x1b")

    def test_ctrl_c_stops_protected_job_and_remainder_of_batch(self):
        self.check_run("\x03", protected=True)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Interrupt.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
