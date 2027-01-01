# SPDX-License-Identifier: Apache-2.0
"""Test per-command output approvals with a scripted model and a real Windows ConPTY.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe.
    python -B -X utf8 core/test/native_approval.py path/to/zarya.exe
"""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import re
import sys
import threading
import unittest

import blood_chat as wire
import native_agent as agent
from native_changes import Replies
import native_console as fixture
import native_sandbox as sandbox
import native_terminal as tty


ASK = ("--sandbox", "--ask-output")
WRITE = {"command": "printf approved > build/result", "output": "build"}
CHALLENGE = re.compile(r"Type ([0-9]{6}) then Enter to allow once")


class Approval(unittest.TestCase):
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
        self.result = self.work / "build/result"

    def start(self, *commands, paste=""):
        for i, args in enumerate(commands):
            self.responses.append(wire.http(agent.call(f"step-{i}", "bash", args)))
        self.responses.append(wire.http(wire.answer("finished task")))
        app = self.terminal(*ASK)
        self.expect(app, "local history")
        app.key("/build run fixture\r" + paste)
        return app

    def challenge(self, app, step, args):
        def prompt(screen):
            _, sep, tail = screen.partition(f'Bash "{args["command"]}"')
            return sep and CHALLENGE.search(tail)

        self.expect(app, prompt)
        screen = app.screen()
        self.assertIn("Write access for one command", screen)
        self.assertIn('Output "build"', screen)
        self.assertEqual(len(self.requests), step + 1, screen)
        return prompt(screen).group(1)

    def complete(self, app, *codes, marker="finished task"):
        self.expect(app, marker)
        self.finish(app)
        self.assertFalse(self.responses)
        self.assertNotIn(agent.SECRET, str(self.requests))
        path, = self.files()
        messages = fixture.messages(path)
        for code in codes:
            # The challenge and the keyboard response belong only to the local UI.
            self.assertNotRegex(str(messages), rf"\b{code}\b")
            for _, _, body in self.requests:
                self.assertNotRegex(str(body["messages"]), rf"\b{code}\b")

    def test_matrix_releases_keyboard_before_output_request(self):
        release = threading.Event()
        def command():
            release.wait(10)
            return wire.http(agent.call("rain", "bash", WRITE))
        self.responses = Replies([command, wire.http(wire.answer("finished task"))])
        app = self.terminal(*ASK)
        self.expect(app, "local history")
        try:
            app.key("/build request permission\r")
            self.expect(app, "Esc stop")
            app.key("\x1b[18~")
            self.expect(app, "READING THE CONTEXT")
        finally:
            release.set()
        code = self.challenge(app, 0, WRITE)
        self.assertNotIn("READING THE CONTEXT", app.screen())
        app.key("\r")
        self.complete(app, code)
        self.assertFalse(self.result.parent.exists())

    def test_intent_approval_does_not_grant_sandbox_write_access(self):
        self.responses.extend([
            wire.http(agent.call("attempt", "bash", WRITE)),
            wire.http(wire.answer("I propose writing the build output")),
            wire.http(wire.answer("Revised build proposal")),
            wire.http(agent.call("retry", "bash", WRITE)),
            wire.http(wire.answer("finished task")),
        ])
        app = self.terminal(*ASK)
        self.expect(app, "local history")
        app.key("run fixture\r/approve\r")
        self.expect(app, "/approve to proceed")
        app.key("a quick correction\r")
        self.expect(app, lambda screen: screen.count("/approve to proceed") == 2)
        self.assertNotIn("Write access for one command", app.screen())
        self.assertFalse(self.result.parent.exists())
        self.assertEqual(len(self.requests), 3)
        app.key("/approve\r")
        code = self.challenge(app, 3, WRITE)
        self.assertFalse(self.result.parent.exists())
        app.key(code + "\r")
        self.complete(app, code)
        self.assertEqual(self.result.read_bytes(), b"approved")

    def test_pasted_input_is_discarded_and_approval_expires_after_one_command(self):
        # The extra input is queued before the model even returns a tool call.
        again = {"command": "printf again > build/result", "output": "build"}
        app = self.start(WRITE, {"command": "printf unasked > build/result"}, again, paste="yes\r")
        code = self.challenge(app, 0, WRITE)
        self.assertFalse(self.result.parent.exists())
        shell, = [tool["function"] for tool in self.requests[0][2]["tools"]
                  if tool["function"]["name"] == "bash"]
        self.assertIn("output", shell["parameters"]["properties"])
        app.key(code + "\r")
        second = self.challenge(app, 2, again)
        self.assertEqual(self.result.read_bytes(), b"approved")
        app.key("\x1b")
        self.complete(app, code, second)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.result.read_bytes(), b"approved")

    def test_wrong_code_denies_and_same_task_cannot_prompt_again_for_that_path(self):
        again = {"command": "printf retry > build/retry", "output": "build"}
        app = self.start(WRITE, again)
        code = self.challenge(app, 0, WRITE)
        wrong = f"{(int(code) + 1) % 1000000:06d}"
        app.key(wrong + "\r")
        self.complete(app, code, wrong)
        self.assertEqual(len(self.requests), 3)
        for _, _, body in self.requests[1:]:
            result = body["messages"][-1]
            self.assertEqual(result["role"], "tool")
            self.assertTrue(result["content"].startswith("error:"), result)
        self.assertFalse(self.result.parent.exists())

    def test_decline_expires_on_the_next_user_task(self):
        app = self.start(WRITE)
        first = self.challenge(app, 0, WRITE)
        app.key("\r")
        self.expect(app, "finished task")
        self.assertFalse(self.result.parent.exists())
        again = {"command": "printf second > build/result", "output": "build"}
        self.responses.extend([wire.http(agent.call("next-task", "bash", again)),
                               wire.http(wire.answer("finished second task"))])
        app.key("/build run another fixture\r")
        second = self.challenge(app, 2, again)
        self.assertFalse(self.result.parent.exists())
        app.key(second + "\r")
        self.complete(app, first, second, marker="finished second task")
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.result.read_bytes(), b"second")

    def test_unsafe_commands_and_nonempty_output_are_refused_without_prompting(self):
        self.result.parent.mkdir()
        self.result.write_bytes(b"existing data")
        before = agent.files(self.work)
        app = self.start({"command": "git reset --hard", "output": "reset-out"},
                         {"command": "git push", "output": "push-out"}, WRITE)
        # No keys between the user request and the final answer.
        self.complete(app)
        self.assertNotIn("Write access for one command", app.screen())
        self.assertEqual(len(self.requests), 4)
        for _, _, body in self.requests[1:]:
            result = body["messages"][-1]
            self.assertEqual(result["role"], "tool")
            self.assertIn("error: output directory not granted or unsafe", result["content"])
        self.assertEqual(agent.files(self.work), before)

    def test_host_fills_directory_while_approval_is_pending(self):
        self.result.parent.mkdir()
        app = self.start(WRITE)
        code = self.challenge(app, 0, WRITE)
        self.result.write_bytes(b"host data")
        app.key(code + "\r")
        self.complete(app, code)
        self.assertEqual(len(self.requests), 2)
        result = self.requests[-1][2]["messages"][-1]
        self.assertEqual(result["role"], "tool")
        self.assertIn("error: output directory not granted or unsafe", result["content"])
        self.assertEqual(self.result.read_bytes(), b"host data")

    def test_redirected_input_never_grants_access(self):
        for args in (ASK, (*ASK, "--interactive"), (*ASK, "-p", "-"), (*ASK, "--json", "-p", "-")):
            with self.subTest(args=args):
                out, _ = wire.Chat.client(self, *args, stdin="run fixture\nyes\n123456\n/quit\n", code=1)
                self.assertFalse(out)
                self.assertFalse(self.requests)
                self.assertFalse(self.result.parent.exists())
                self.assertFalse(self.files())

    def test_conflicting_modes_rejected_even_with_a_terminal(self):
        for args in (("--ask-output",), (*ASK, "--interactive"), (*ASK, "--allow-write", self.file),
                     (*ASK, "-p", "run fixture"), (*ASK, "--json")):
            with self.subTest(args=args):
                app = self.terminal(*args)
                self.assertTrue(app.ended(4000), app.screen())
                code = W.DWORD()
                self.assertTrue(C.windll.kernel32.GetExitCodeProcess(W.HANDLE(app.pi.proc), C.byref(code)))
                self.assertEqual(code.value, 1, app.screen())
                self.assertFalse(self.requests)
                self.assertFalse(self.result.parent.exists())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Approval.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
