# SPDX-License-Identifier: Apache-2.0
"""Exercise project, private and resumed turns in hidden Windows pseudoconsoles.

python -B -X utf8 core/test/native_terminal.py path/to/zarya.exe
"""
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture


class ConPTY(unittest.TestCase):
    setUp = fixture.Console.setUp
    tearDown = fixture.Console.tearDown
    files = fixture.Console.files
    history = fixture.Console.history

    def terminal(self, *args, cols=120, rows=44):
        # console.EXE is cached on import. A restart test can switch from
        # a fault-injection build to a regular client in this same process.
        with patch.dict(os.environ, {**self.env, "ZARYA_EXE": str(self.exe)}, clear=True):
            # The shared legacy console sets ZARYA_LANG on first import.
            # Preserve the exact test environment, including an unset language.
            with patch.dict(os.environ):
                import console
            with patch.object(console, "EXE", Path(self.exe)):
                app = console.Zarya(cwd=self.work, args=args, cols=cols, rows=rows)

        def close():
            if app.alive():
                app.close()
                app.ended()
            closing = threading.Thread(target=app.shut, daemon=True)
            closing.start()
            closing.join(4)
            self.assertFalse(closing.is_alive(), "ConPTY did not close")
            app.reader.join(4)
            self.assertFalse(app.reader.is_alive(), "ConPTY output pipe did not close")
            console.k.DeleteProcThreadAttributeList(app.keep)
            for handle in (app.pi.thread, app.pi.proc, app.iw.value, app.orr.value):
                console.k.CloseHandle(W.HANDLE(handle))
        self.addCleanup(close)
        return app

    def expect(self, app, marker):
        if not app.until(marker, 4):
            self.fail(f"Missing {marker!r}, alive={app.alive()}, requests={len(self.requests)}\n{app.screen()}")

    def finish(self, app):
        app.key("/quit\r")
        self.assertTrue(app.ended(4000), app.screen())
        code = W.DWORD()
        self.assertTrue(C.windll.kernel32.GetExitCodeProcess(W.HANDLE(app.pi.proc), C.byref(code)))
        self.assertEqual(code.value, 0, app.screen())

    def test_default_private_and_tiny_console_fallback(self):
        import console
        self.env.pop("ZARYA_TUI", None)
        captured = []
        original = console.Grid.feed

        def capture(grid, data):
            captured.append(data)
            return original(grid, data)

        for rows, fullscreen in ((30, True), (3, False)):
            with self.subTest(rows=rows), patch.object(console.Grid, "feed", capture):
                captured.clear()
                self.responses.append(wire.http(wire.answer("PRIVATE-OK")))
                app = self.terminal("--private", rows=rows, cols=100)
                self.expect(app, "/exit")
                app.key("hello\r")
                self.expect(app, "PRIVATE-OK")
                self.finish(app)
                frames = "".join(captured)
                self.assertEqual("\x1b[?1049h" in frames, fullscreen)
                self.assertEqual("\x1b[?1049l" in frames, fullscreen)
                self.assertNotIn("tools", self.requests[-1][2])
                self.assertFalse(self.files())

    def test_tiny_project_console_uses_plain_input(self):
        self.env.pop("ZARYA_TUI", None)
        self.responses.append(wire.http(wire.answer("SMALL-OK")))
        app = self.terminal("--no-session", rows=3, cols=110)
        self.expect(app, "/exit")
        app.key("/build hello\r")
        self.expect(app, "SMALL-OK")
        self.finish(app)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.files())

    def test_private_then_continue(self):
        public = ["Привет, Заря", "Доброе утро", "Вернулись в проект", "Продолжаем работу"]
        private = ["Тайный вопрос", "Скрытый ответ"]
        follow = ["Что было раньше", "История восстановлена"]
        for answer in (public[1], private[1], public[3], follow[1]):
            self.responses.append(wire.http(wire.answer(answer)))
        app = self.terminal()
        self.expect(app, "local history")
        app.key(public[0] + "\r")
        self.expect(app, public[1])
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key(private[0] + "\r")
        self.expect(app, private[1])
        app.key("/back\r")
        self.expect(app, lambda screen: screen.count("ZARYA   project edits") >= 2)
        app.key(public[2] + "\r")
        self.expect(app, public[3])
        self.finish(app)

        first, secret, resumed = [r[2] for r in self.requests]
        self.history(first, public[0])
        self.history(secret, private[0])
        self.assertNotIn("tools", secret)
        self.history(resumed, *public[:3])
        self.assertTrue(resumed["tools"])
        path, = self.files()
        self.assertEqual([row["content"] for row in fixture.messages(path)], public)
        self.assertFalse(any(s.encode() in path.read_bytes() for s in private))
        app = self.terminal("-c")
        self.expect(app, "local history")
        app.key(follow[0] + "\r")
        self.expect(app, follow[1])
        self.finish(app)
        self.assertFalse(self.responses)
        self.history(self.requests[3][2], *public, follow[0])
        self.assertEqual(self.files(), [path])
        self.assertEqual([row["content"] for row in fixture.messages(path)], public + follow)
        self.assertFalse(any(s.encode() in path.read_bytes() for s in private))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    ConPTY.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
