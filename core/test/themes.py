# SPDX-License-Identifier: Apache-2.0
"""Exercise the real palette picker, terminal colors and keyboard input."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import console


@unittest.skipUnless(os.name == "nt", "Needs ConPTY")
class Themes(unittest.TestCase):
    def start(self, fx, rows=28, lang="en"):
        tmp = tempfile.TemporaryDirectory(prefix="zarya-theme-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        work = root / "project"
        work.mkdir()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
        env.update(ZARYA_HOME=str(root / "state"), ZARYA_LANG=lang, ZARYA_FX=fx,
                   ZARYA_URL="http://127.0.0.1:1/v1")
        with patch.dict(os.environ, env, clear=True):
            app = console.Zarya(cols=88, rows=rows, cwd=work)
        self.addCleanup(app.shut)
        self.addCleanup(self.leave, app)
        app.ready()
        return app

    def leave(self, app):
        # Let the shell release its working directory before Windows cleans
        # up the project, even when the palette is still open.
        if app.alive():
            if "/17" in app.screen():
                app.key("\x1b")
                app.until(lambda s: "/17" not in s, 2)
            app.key("/exit\r")
            if not app.ended(5000):
                app.close()
                self.assertTrue(app.ended(3000))

    def test_localized_wordmark_in_chat_and_scenes(self):
        for lang, brand, other, top in (("en", "ZARYA", "ЗАРЯ", "███████  ▄███▄"),
                                       ("ru", "ЗАРЯ", "ZARYA", "▄██████▄")):
            with self.subTest(lang=lang):
                app = self.start("calm", lang=lang)
                self.assertTrue(app.until(lambda s: brand + " │" in s and top in s), app.screen())
                self.assertNotIn(other, app.screen())
                app.key("\x1b[19~")
                self.assertTrue(app.until(lambda s: "zarya · orbit" in s and brand in s.splitlines()[1]), app.screen())
                self.assertNotIn(other, app.screen())
                app.key("\x1b[19~")
                self.assertTrue(app.until(brand + " │"), app.screen())
                app.resize(36, 24)
                self.assertTrue(app.until("▰▰ " + brand), app.screen())
                self.assertNotIn(other, app.screen())

    def test_cascade_and_cancel(self):
        app = self.start("full")
        app.key("/theme\r")
        self.assertTrue(app.until("1/17"), app.screen())
        # ConPTY sees explicit backgrounds as the wave travels. The terminal
        # default takes over again at the end without any more keystrokes.
        app.key("\x1b[A")
        self.assertTrue(app.until(lambda s: "17/17" in s and app.grid.g[0][0][2]
                                  and app.grid.g[-1][-1][2] == "#0d0b16"), app.screen())
        def finished(screen):
            corners = [app.grid.g[i][i][2] for i in (0, -1)]
            return "17/17" in screen and corners == ["#eff5fb", "#eff5fb"]
        self.assertTrue(app.until(finished), app.screen())
        self.assertIn("17 frost", app.screen())
        app.key("\x1b[A")
        self.assertTrue(app.until("16/17"), app.screen())
        app.key("\x1b")
        self.assertTrue(app.until(lambda s: "16/17" not in s), app.screen())
        app.key("/theme\r")
        self.assertTrue(app.until("1/17"), app.screen())
        self.assertTrue(app.until(lambda s: app.grid.g[0][0][2] is None), app.screen())

    def test_calm_small_window_and_translation(self):
        app = self.start("calm", rows=12, lang="ru")
        app.key("/theme arcade\r")
        self.assertTrue(app.until("Тема: arcade"), app.screen())
        self.assertIsNone(app.grid.g[0][0][2])
        app.key("/theme\r")
        self.assertTrue(app.until("неоновый розовый"), app.screen())
        self.assertIn("6/17", app.screen())
        app.key("\x1b[B")
        self.assertTrue(app.until("7/17"), app.screen())
        app.key("\r")
        self.assertTrue(app.until(lambda s: "7/17" not in s), app.screen())
        app.key("/theme\r")
        self.assertTrue(app.until("7/17"), app.screen())
        self.assertIn("07 cinder", app.screen())
        self.assertIsNone(app.grid.g[0][0][2])


if __name__ == "__main__":
    unittest.main()
