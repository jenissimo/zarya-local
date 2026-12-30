# SPDX-License-Identifier: Apache-2.0
"""Exercise local /help, /effort and /thoughts with a scripted loopback model.

    python -B -X utf8 core/test/native_controls.py path/to/zarya.exe [path/to/zarya-chat.exe]

Uses hidden Windows ConPTY, temporary files and no real model or GPU.
"""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_terminal as tty


class Controls(unittest.TestCase):
    chat_exe = None
    setUp = fixture.Console.setUp
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def start(self, *args):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*args)
        self.expect(app, "local history" if not args else "ZARYA")
        return app

    def test_project_effort_is_local_and_changes_next_request(self):
        self.responses.extend([wire.http(wire.answer("Первый ответ")),
                               wire.http(wire.answer("Второй ответ"))])
        app = self.start()
        app.key("/help\r")
        self.expect(app, "/effort")
        app.key("/effort low\r")
        self.expect(app, "Effort: low")
        self.assertEqual(len(self.requests), 0)
        app.key("Первый вопрос\r")
        self.expect(app, "Первый ответ")
        app.key("/effort HIGH\r")
        self.expect(app, "It can be: low, medium, high, xhigh")
        self.assertEqual(len(self.requests), 1)
        app.key("Второй вопрос\r")
        self.expect(app, "Второй ответ")
        self.assertEqual(len(self.requests), 2)
        for _, _, body in self.requests:
            self.assertEqual(body["reasoning_effort"], "low")
            self.assertNotIn("/effort", str(body["messages"]))
            self.assertNotIn("/help", str(body["messages"]))
        self.finish(app)

    def test_effort_menu_applies_selected_option_and_cancel_preserves_it(self):
        self.responses.append(wire.http(wire.answer("Готово")))
        app = self.start()
        app.key("/effort\r")
        self.expect(app, "How long should the model think?")
        app.key("2\r")
        self.expect(app, "Effort: medium")
        app.key("/effort\r")
        self.expect(app, "2  medium  ← now")
        app.key("0\r")
        self.expect(app, "Effort unchanged.")
        app.key("Продолжай\r")
        self.expect(app, "Готово")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0][2]["reasoning_effort"], "medium")
        self.finish(app)

    def test_private_commands_do_not_change_project_effort_or_escape_private(self):
        self.responses.extend([wire.http(wire.answer("Приватный ответ")),
                               wire.http(wire.answer("Ответ проекта"))])
        app = self.start()
        app.key("/effort low\r")
        self.expect(app, "Effort: low")
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key("/help\r")
        self.expect(app, "/back          return to the project")
        app.key("/effort high\r")
        self.expect(app, "Effort: high")
        app.key("Приватный вопрос\r")
        self.expect(app, "Приватный ответ")
        app.key("/back\r")
        self.expect(app, lambda screen: screen.count("ZARYA   project edits") >= 2)
        app.key("Вопрос проекта\r")
        self.expect(app, "Ответ проекта")
        self.assertEqual(len(self.requests), 2)
        private, project = [request[2] for request in self.requests]
        self.assertEqual(private["reasoning_effort"], "high")
        self.assertEqual(project["reasoning_effort"], "low")
        self.assertNotIn("Приватный вопрос", str(project["messages"]))
        self.assertNotIn("/effort", str(private["messages"]))
        self.finish(app)

    def test_thoughts_is_local_and_reports_unsupported(self):
        self.env["ZARYA_TUI"] = "1"
        app = self.start()
        app.key("/thoughts open\r")
        self.expect(app, "Thought display is not available in this client.")
        self.assertEqual(len(self.requests), 0)
        app.key("draft-ctrl-423")
        self.expect(app, "draft-ctrl-423")
        app.key("\x1b")
        self.expect(app, lambda screen: "draft-ctrl-423" not in screen and "›" in screen)
        self.finish(app)

    def test_redirected_project_and_private_commands_use_the_same_reader(self):
        for args in (("--interactive",), ("--private",)):
            with self.subTest(args=args):
                self.responses.append(wire.http(wire.answer("Ответ")))
                before = len(self.requests)
                lines = "/help\n/effort\n2\n/thoughts\nВопрос\n/exit\n"
                done = subprocess.run([str(self.exe), *args], cwd=self.work, env=self.env,
                                      input=lines.encode(), capture_output=True, timeout=12)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Effort: medium", done.stderr.decode())
                self.assertIn("Thought display is not available", done.stderr.decode())
                self.assertEqual(len(self.requests), before + 1)
                body = self.requests[-1][2]
                self.assertEqual(body["reasoning_effort"], "medium")
                self.assertNotIn("/thoughts", str(body["messages"]))

    def test_standalone_private_controls(self):
        if self.chat_exe is None:
            self.skipTest("standalone executable not supplied")
        self.responses.append(wire.http(wire.answer("Ответ")))
        lines = "/help\n/effort low\n/thoughts open\nВопрос\n/exit\n"
        done = subprocess.run([str(self.chat_exe)], cwd=self.work, env=self.env,
                              input=lines.encode(), capture_output=True, timeout=12)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Effort: low", done.stderr.decode())
        self.assertIn("Thought display is not available", done.stderr.decode())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0][2]["reasoning_effort"], "low")
        self.assertNotIn("/thoughts", str(self.requests[0][2]["messages"]))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    Controls.exe = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) == 3:
        Controls.chat_exe = Path(sys.argv[2]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
