# SPDX-License-Identifier: Apache-2.0
"""Exercise /fx juice preferences and visible scroll feedback in Windows ConPTY.

    python -B -X utf8 core/test/native_juice.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty


class Juice(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect

    def setUp(self):
        fixture.Console.setUp(self)
        self.env.update(ZARYA_TUI="1", ZARYA_LANG="en", ZARYA_FX="full")
        self.preference = self.home / "interface.juice"
        self.before = agent.files(self.work)

    def start(self, *args):
        app = self.terminal(*args)
        self.expect(app, "›")
        return app

    def finish(self, app):
        tty.ConPTY.finish(self, app)
        self.assertEqual(self.requests, [])
        self.assertFalse(fixture.Console.files(self))
        self.assertEqual(agent.files(self.work), self.before)

    def juice(self, app, mode=None, *, current=None):
        marker = f"The screen answers: {current or mode}"
        count = app.screen().count(marker)
        app.key(f"/fx juice {mode}\r" if mode else "/fx juice\r")
        self.expect(app, lambda screen: screen.count(marker) > count)

    def test_default_and_named_choices_survive_restart(self):
        app = self.start()
        self.juice(app, current="off")
        self.assertFalse(self.preference.exists())
        for mode in ("full", "soft", "off"):
            with self.subTest(mode=mode):
                self.juice(app, mode)
                self.finish(app)
                self.assertEqual(self.preference.read_bytes(), (mode + "\n").encode())
                app = self.start()
                self.juice(app, current=mode)
        self.finish(app)

    def test_done_sparks_preserve_wide_answer_and_next_key(self):
        answer = "Original letters / цифры 42817 / 猫"
        self.responses.append(wire.http(wire.event({"content": answer}) + wire.STOP + wire.DONE))
        app = self.start("--no-session")
        self.juice(app, "full")
        app.key("Show the result\r")
        def sparks(screen):
            return (answer in screen and any("\u2801" <= ch <= "\u28ff" for ch in screen))
        self.expect(app, sparks)
        app.key("draft428")
        self.expect(app, lambda s: answer in s and "draft428" in s and not sparks(s))
        app.key("\x7f" * 8)
        self.expect(app, lambda s: "draft428" not in s)
        tty.ConPTY.finish(self, app)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.preference.exists())
        self.assertEqual(agent.files(self.work), self.before)

    def check_top(self, app, active):
        # Grid decodes ANSI background colors. On an empty history Ctrl+PgUp
        # reaches the upper edge without changing any conversation text.
        def edge():
            mid = app.grid.cols // 2
            return [cell[2] for cell in app.grid.g[0][mid - 2:mid + 3]]

        with app.heard:
            original = edge()
        app.key("\x1b[5;5~")
        changed = lambda screen: edge() != original
        if active:
            self.expect(app, changed)
        else:
            self.assertFalse(app.until(changed, .5), app.screen())
        app.key("draft428")
        self.expect(app, lambda screen: "draft428" in screen and edge() == original)
        app.key("\x7f" * 8)
        self.expect(app, lambda screen: "draft428" not in screen)

    def test_no_session_feedback_and_calm_keep_choice_in_memory(self):
        before = agent.files(self.home)
        app = self.start("--no-session")
        self.check_top(app, False)
        self.juice(app, "full")
        self.check_top(app, True)
        app.key("/fx calm\r")
        self.expect(app, "Effects: calm")
        self.juice(app, current="full")
        self.check_top(app, False)
        app.key("/fx full\r")
        self.expect(app, "Effects: full")
        self.check_top(app, True)
        self.juice(app, "off")
        self.check_top(app, False)
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Juice.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
