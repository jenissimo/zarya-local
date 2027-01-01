# SPDX-License-Identifier: Apache-2.0
"""Exercise local effects and scene preferences in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_fx.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import native_agent as agent
import native_console as fixture
import native_terminal as tty

RIGHT = "\x1b[C"
ESC = "\x1b"
F8 = "\x1b[19~"
ORBIT = "zarya · orbit"
HIGHWAY = "zarya · highway"
RAIN = "WAITING FOR A TASK"


class Effects(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect

    def setUp(self):
        fixture.Console.setUp(self)
        self.env.update(ZARYA_TUI="1", ZARYA_LANG="en")
        self.env.pop("ZARYA_FX", None)
        self.env.pop("ZARYA_MOTION", None)
        self.before = agent.files(self.work)

    def finish(self, app):
        tty.ConPTY.finish(self, app)
        self.assertEqual(self.requests, [])
        self.assertFalse(fixture.Console.files(self))
        self.assertEqual(agent.files(self.work), self.before)

    def start(self, *args):
        app = self.terminal(*args)
        self.expect(app, "›")
        return app

    def preview_matrix(self, app, key):
        app.key("/fx\r")
        self.expect(app, "DECRYPT")
        app.key(RIGHT)
        self.expect(app, "MATRIX")
        app.key(key)
        self.expect(app, lambda screen: "›" in screen and "MATRIX" not in screen)

    def choose_highway(self, app):
        app.key(F8)
        self.expect(app, ORBIT)
        app.key("\t")
        self.expect(app, HIGHWAY)
        app.key(ESC)
        self.expect(app, lambda screen: "›" in screen and HIGHWAY not in screen)

    def test_gallery_cancel_then_commit_and_type_during_saved_intro(self):
        effect = self.home / "interface.effect"
        app = self.start()
        self.preview_matrix(app, ESC)
        self.assertFalse(effect.exists())
        self.preview_matrix(app, "\r")
        self.finish(app)
        self.assertEqual(effect.read_bytes(), b"matrix\n")

        again = self.terminal()
        self.expect(again, "just type")
        # The slash must both dismiss the intro and reach the editor.
        again.key("/fx calm\r")
        self.expect(again, "Effects: calm")
        self.finish(again)
        self.assertEqual((self.home / "interface.fx").read_bytes(), b"calm\n")
        self.assertEqual(effect.read_bytes(), b"matrix\n")

    def test_legacy_selection_and_language_without_rewriting_settings(self):
        self.env["ZARYA_LANG"] = "ru"
        settings = self.home / "settings.json"
        before = b'{"effect":"decrypt","last_scene":"train","fx":"full"}'
        settings.write_bytes(before)
        app = self.terminal()
        self.expect(app, "просто печатай")
        app.key("/fx\r")
        self.expect(app, "листать")
        app.key("r")
        self.expect(app, "›")
        self.finish(app)
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual((self.home / "interface.effect").read_bytes(), b"random\n")

    def test_named_effect_survives_invalid_name_and_cancelled_preview(self):
        app = self.start()
        app.key("/fx beams\r")
        self.expect(app, "just type")
        app.key("/fx invalid\r")
        self.expect(app, "Unknown effect. Use /fx to browse.")
        app.key("/fx\r")
        self.expect(app, "BEAMS")
        app.key("\x1b[D")
        self.expect(app, "MATRIX")
        app.key(ESC)
        self.expect(app, lambda screen: "›" in screen and "MATRIX" not in screen)
        self.finish(app)
        self.assertEqual((self.home / "interface.effect").read_bytes(), b"beams\n")

    def test_calm_survives_restart_and_full_reenables_scenes(self):
        app = self.start()
        app.key("/fx calm\r")
        self.expect(app, "Effects: calm")
        self.finish(app)
        again = self.start()
        again.key("/matrix\r")
        self.expect(again, "Scenes disabled by /fx calm.")
        again.key("/fx full\r")
        self.expect(again, "Effects: full")
        again.key("/matrix\r")
        self.expect(again, RAIN)
        again.key(ESC)
        self.expect(again, lambda screen: "›" in screen and RAIN not in screen)
        self.finish(again)
        self.assertEqual((self.home / "interface.fx").read_bytes(), b"full\n")

    def test_f8_reopens_last_scene_after_restart(self):
        app = self.start()
        self.choose_highway(app)
        self.finish(app)
        self.assertEqual((self.home / "interface.scene").read_bytes(), b"highway\n")
        again = self.start()
        again.key(F8)
        self.expect(again, HIGHWAY)
        again.key(ESC)
        self.expect(again, lambda screen: "›" in screen and HIGHWAY not in screen)
        self.finish(again)

    def test_no_session_leaves_preferences_untouched(self):
        before = agent.files(self.home)
        app = self.start("--no-session")
        self.preview_matrix(app, "\r")
        self.choose_highway(app)
        app.key("/fx calm\r")
        self.expect(app, "Effects: calm")
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Effects.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
