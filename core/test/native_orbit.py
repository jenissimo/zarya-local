# SPDX-License-Identifier: Apache-2.0
"""Exercise orbit calibration in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_orbit.py path/to/zarya.exe
"""
import os
from pathlib import Path
import re
import sys
import unittest

import native_agent as agent
import native_fx as fx

LEFT = "\x1b[D"
RATIO = re.compile(r"← →  (\d\.\d\d)  ·  F8 / Esc")


class Orbit(unittest.TestCase):
    setUp = fx.Effects.setUp
    tearDown = fx.Effects.tearDown
    terminal = fx.Effects.terminal
    expect = fx.Effects.expect
    start = fx.Effects.start
    finish = fx.Effects.finish

    def enter(self, app, command="/orbit"):
        app.key(command + "\r")
        self.expect(app, fx.ORBIT)
        self.expect(app, lambda screen: RATIO.search(screen))
        return RATIO.search(app.screen()).group(1)

    def leave(self, app):
        app.key(fx.ESC)
        self.expect(app, lambda screen: "›" in screen and fx.ORBIT not in screen)

    def test_pixels_and_arrow_adjustments_survive_restart(self):
        saved = self.home / "interface.orbit"
        app = self.start()
        self.assertEqual(self.enter(app, "/orbit 10x23"), "2.30")
        self.leave(app)
        self.finish(app)
        self.assertEqual(saved.read_bytes(), b"2.3\n")

        app = self.start()
        self.assertEqual(self.enter(app), "2.30")
        for key, ratio in [(LEFT, "2.25"), (fx.RIGHT, "2.30"), (fx.RIGHT, "2.35")]:
            app.key(key)
            self.expect(app, "← →  " + ratio)
        self.leave(app)
        self.finish(app)
        self.assertEqual(saved.read_bytes(), b"2.35\n")

        app = self.start()
        self.assertEqual(self.enter(app), "2.35")
        self.leave(app)
        self.finish(app)

    def test_auto_overrides_legacy_number_after_restart(self):
        app = self.start()
        automatic = self.enter(app)
        self.leave(app)
        self.finish(app)

        settings = self.home / "settings.json"
        before = b'{"orbit_cell_aspect":1.75}'
        settings.write_bytes(before)
        app = self.start()
        self.assertEqual(self.enter(app), "1.75")
        self.leave(app)
        self.assertEqual(self.enter(app, "/orbit auto"), automatic)
        self.leave(app)
        self.finish(app)
        self.assertEqual((self.home / "interface.orbit").read_bytes(), b"auto\n")

        app = self.start()
        self.assertEqual(self.enter(app), automatic)
        self.leave(app)
        self.finish(app)
        self.assertEqual(settings.read_bytes(), before)

    def test_invalid_arguments_preserve_decimal_calibration(self):
        app = self.start()
        self.assertEqual(self.enter(app, "/orbit 2,3"), "2.30")
        self.leave(app)
        self.finish(app)
        for value in ("0x23", "0.49", "4.01", "2.3junk"):
            with self.subTest(value=value):
                app = self.start()
                app.key("/orbit " + value + "\r")
                self.expect(app, "Use /orbit 10x23")
                self.assertEqual(self.enter(app), "2.30")
                self.leave(app)
                self.finish(app)
                self.assertEqual((self.home / "interface.orbit").read_bytes(), b"2.3\n")

    def test_no_session_keeps_calibration_in_memory_only(self):
        (self.home / "interface.orbit").write_bytes(b"1.75\n")
        before = agent.files(self.home)
        app = self.start("--no-session")
        self.assertEqual(self.enter(app, "/orbit 2.3"), "2.30")
        app.key(LEFT)
        self.expect(app, "← →  2.25")
        self.leave(app)
        self.assertEqual(self.enter(app), "2.25")
        self.leave(app)
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Orbit.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
