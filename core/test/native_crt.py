# SPDX-License-Identifier: Apache-2.0
"""Read the CRT shader settings from the ANSI output of a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_crt.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import native_agent as agent
import native_console as fixture
import native_terminal as tty
import shader


def packet(grid, row):
    colors = []
    for _, _, bg, _ in grid.g[row][:shader.FIRST + len(shader.NAMES) + 1]:
        if bg is None:
            return None
        colors.append(int(bg[1:], 16))
    return shader.read(colors)


class CRT(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect

    def setUp(self):
        fixture.Console.setUp(self)
        self.env.update(ZARYA_TUI="1", ZARYA_LANG="en", ZARYA_FX="calm", ZARYA_CRT="1")
        self.before = agent.files(self.work)
        self.saved = self.home / "interface.crt"

    def start(self, *args):
        app = self.terminal(*args)
        self.expect(app, "›")
        return app

    def finish(self, app):
        tty.ConPTY.finish(self, app)
        self.assertEqual(self.requests, [])
        self.assertFalse(fixture.Console.files(self))
        self.assertEqual(agent.files(self.work), self.before)

    def picture(self, app, **expected):
        # The editor owns the last row in chat. Full overlays send both copies.
        def ready(screen):
            grid = app.grid
            top = packet(grid, 0)
            return (top and top[:2] == (grid.cols, grid.rows)
                    and ("arcade" not in screen or top == packet(grid, -1))
                    and expected.items() <= top[3].items())
        self.expect(app, ready)

    def preset(self, number):
        record = self.saved.read_bytes().rstrip(b"\r\n")
        self.assertEqual(len(record), 35)
        self.assertEqual(record[:1], str(number).encode())

    def test_named_preset_survives_restart(self):
        app = self.start()
        self.picture(app, **shader.DAY)
        app.key("/crt green\r")
        self.picture(app, phosphor=63, kind=1, curve=16)
        self.finish(app)
        self.preset(3)
        again = self.start()
        self.picture(again, phosphor=63, kind=1, curve=16)
        self.finish(again)

    def test_panel_resize_and_custom_settings(self):
        app = self.start()
        app.key("/crt\r")
        self.expect(app, "arcade")
        app.key("4")
        self.picture(app, bloom=30, phosphor=63, kind=2)
        app.resize(75, 23)
        self.expect(app, "arcade")
        self.picture(app, bloom=30, phosphor=63, kind=2)
        app.key("\x1b[C")
        self.picture(app, bloom=33)
        app.key(" ")
        self.picture(app, bloom=0)
        app.key("\x1b")
        self.expect(app, lambda s: "›" in s and "arcade" not in s)
        self.finish(app)
        self.preset(0)
        again = self.start()
        self.picture(again, bloom=0, phosphor=63, kind=2)
        again.key("/crt\r")
        self.expect(again, "arcade")
        again.key(" ")
        self.picture(again, bloom=33)
        again.key("\x1b")
        self.expect(again, lambda s: "›" in s and "arcade" not in s)
        self.finish(again)

    def test_no_session_changes_only_the_live_picture(self):
        before = agent.files(self.home)
        app = self.start("--no-session")
        app.key("/crt amber\r")
        self.picture(app, phosphor=63, kind=2)
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)

    def test_without_shader_profile(self):
        self.env.pop("ZARYA_CRT")
        before = agent.files(self.home)
        app = self.start()
        app.key("/crt green\r")
        self.expect(app, "Windows Terminal")
        with app.heard:
            for row in (0, -1):
                self.assertIsNone(packet(app.grid, row))
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    CRT.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
