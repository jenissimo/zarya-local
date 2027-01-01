# SPDX-License-Identifier: Apache-2.0
"""Exercise interactive theme selection and isolation in a Windows ConPTY.

    python -B -X utf8 core/test/native_themes.py path/to/zarya.exe

Themes are local UI state: these tests never make a model request and assert
that changing them alone does not create a project conversation log.
"""
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

import native_agent as agent
import native_console as fixture
import native_terminal as tty

RIGHT = "\x1b[C"
LEFT = "\x1b[D"
UP = "\x1b[A"
DOWN = "\x1b[B"
TRUECOLOR = re.compile(r"\x1b\[[0-9;]*38;2;(\d+);(\d+);(\d+)(?:;[0-9;]*)?m")


class Themes(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def setUp(self):
        fixture.Console.setUp(self)
        self.env.pop("ZARYA_THEME", None)
        self.before = agent.files(self.work)
        self.home_before = {path: content for path, content in agent.files(self.home).items()
                            if isinstance(content, bytes)}
        self.raw = []
        import console
        exe_patch = patch.object(console, "EXE", self.exe)
        exe_patch.start()
        self.addCleanup(exe_patch.stop)
        original = console.Grid.feed
        captured = self.raw
        def feed(grid, text):
            captured.append(text)
            return original(grid, text)
        feed_patch = patch.object(console.Grid, "feed", feed)
        feed_patch.start()
        self.addCleanup(feed_patch.stop)

    def start(self):
        app = self.terminal()
        self.expect(app, "local history")
        self.expect(app, "›")
        return app

    def assert_local_only(self, saved=None):
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files(), "theme commands created a session")
        self.assertEqual(agent.files(self.work), self.before)
        home_after = {path: content for path, content in agent.files(self.home).items()
                      if isinstance(content, bytes)}
        expected = self.home_before.copy()
        if saved:
            expected[Path("interface.lock")] = b""
            expected[Path("interface.theme")] = (saved + "\n").encode()
        self.assertEqual(home_after, expected)

    def mark(self, app):
        # The terminal reader appends under this same condition. Capturing a
        # boundary before each key prevents old banners/prompts satisfying a wait.
        with app.heard:
            return len("".join(self.raw))

    def fresh(self, start):
        # Called by app.until while it owns app.heard.
        return "".join(self.raw)[start:]

    def prompt_after(self, app, message, start):
        def ready(_screen):
            chunk = self.fresh(start)
            return message in chunk and "›" in chunk.split(message, 1)[-1]
        self.expect(app, ready)

    def theme(self, app, name):
        start = self.mark(app)
        app.key(f"/theme {name}\r")
        self.prompt_after(app, "Theme " + ("dawn" if name == "default" else name), start)

    def prompt_color(self, app):
        # Inspect the actual foreground assigned by received ANSI SGR to the
        # final prompt glyph, not merely an unrelated escape in the banner.
        with app.heard:
            for row in reversed(app.grid.g):
                for char, foreground, _, _ in reversed(row):
                    if char == "›":
                        self.assertRegex(foreground or "", r"^#[0-9a-f]{6}$")
                        return foreground
        self.fail("no coloured prompt glyph on screen: " + app.screen())

    @staticmethod
    def preview_line(screen):
        lines = [line.strip() for line in screen.splitlines() if "Preview" in line]
        return lines[-1] if lines else ""

    def wait_preview(self, app, name, start):
        self.expect(app, lambda screen: "Preview" in self.fresh(start) and
                    name.lower() in self.preview_line(screen).lower())
        self.assertEqual(sum("Preview" in row for row in app.screen().splitlines()), 1,
                         app.screen())

    def test_direct_names_truecolor_and_unknown_preserve_selection(self):
        app = self.start()
        self.theme(app, "green")
        green = self.prompt_color(app)
        self.theme(app, "amber")
        amber = self.prompt_color(app)
        self.assertNotEqual(green, amber)
        start = self.mark(app)
        app.key("/theme not-a-theme\r")
        self.prompt_after(app, "Unknown theme", start)
        self.assertEqual(self.prompt_color(app), amber)
        start = self.mark(app)
        app.key("/theme polar\r")
        self.prompt_after(app, "Unknown theme", start)
        self.assertEqual(self.prompt_color(app), amber)
        self.theme(app, "default")
        dawn = self.prompt_color(app)
        self.assertNotEqual(dawn, amber)
        self.finish(app)
        codes = {"#%02x%02x%02x" % tuple(map(int, match)) for match in TRUECOLOR.findall("".join(self.raw))}
        self.assertIn(green, codes)
        self.assertIn(amber, codes)
        self.assert_local_only("dawn")

    def test_preview_wraps_arrows_escape_rolls_back_and_enter_applies(self):
        app = self.start()
        self.theme(app, "default")
        dawn = self.prompt_color(app)
        start = self.mark(app)
        app.key("/theme\r")
        self.wait_preview(app, "dawn", start)
        for key, expected in ((LEFT, "frost"), (RIGHT, "dawn"), (DOWN, "phosphor"),
                              (UP, "dawn"), (RIGHT, "phosphor")):
            start = self.mark(app)
            app.key(key)
            self.wait_preview(app, expected, start)
        start = self.mark(app)
        app.key("\x1b")
        self.expect(app, lambda screen: "›" in self.fresh(start) and "Preview" not in screen)
        self.assertEqual(self.prompt_color(app), dawn)
        start = self.mark(app)
        app.key("/theme\r")
        self.wait_preview(app, "dawn", start)
        start = self.mark(app)
        app.key(RIGHT)
        self.wait_preview(app, "phosphor", start)
        start = self.mark(app)
        app.key("\r")
        self.prompt_after(app, "Theme phosphor", start)
        self.assertNotEqual(self.prompt_color(app), dawn)
        self.finish(app)
        self.assert_local_only("phosphor")

    def test_private_defaults_to_polar_and_back_restores_project_theme(self):
        app = self.start()
        self.theme(app, "green")
        project = self.prompt_color(app)
        start = self.mark(app)
        app.key("/private\r")
        self.prompt_after(app, "ZARYA PRIVATE", start)
        private = self.prompt_color(app)
        self.assertNotEqual(private, project)
        start = self.mark(app)
        app.key("/theme polar\r")
        self.prompt_after(app, "Theme polar", start)
        self.assertEqual(self.prompt_color(app), private)
        start = self.mark(app)
        app.key("/theme amber\r")
        self.prompt_after(app, "Theme amber", start)
        self.assertNotEqual(self.prompt_color(app), private)
        start = self.mark(app)
        app.key("/theme default\r")
        self.prompt_after(app, "Theme polar", start)
        self.assertEqual(self.prompt_color(app), private)
        start = self.mark(app)
        app.key("/back\r")
        self.prompt_after(app, "Theme green", start)
        self.assertEqual(self.prompt_color(app), project)
        self.finish(app)
        self.assert_local_only("green")

    def test_import_legacy_and_keep_the_new_selection_across_restarts(self):
        legacy = b'{"theme":"green","private_theme":"amber","other":[1,2]}'
        (self.home / "settings.json").write_bytes(legacy)
        self.home_before[Path("settings.json")] = legacy
        app = self.start()
        self.assertIn("Theme green", app.screen())
        previous = self.prompt_color(app)
        start = self.mark(app)
        app.key("/theme\r")
        self.wait_preview(app, "green", start)
        app.key("\x1b")
        self.prompt_after(app, "Theme green", start)
        self.assert_local_only()
        self.theme(app, "amber")
        chosen = self.prompt_color(app)
        self.assertNotEqual(chosen, previous)
        self.finish(app)
        self.assert_local_only("amber")
        again = self.start()
        self.assertEqual(self.prompt_color(again), chosen)
        self.finish(again)
        self.assert_local_only("amber")

    def test_no_session_does_not_persist_a_selection(self):
        app = self.terminal("--no-session")
        self.expect(app, "in memory")
        self.theme(app, "amber")
        self.finish(app)
        self.assert_local_only()

    def test_malformed_preference_is_never_replaced(self):
        invalid = b"polar\n"
        (self.home / "interface.theme").write_bytes(invalid)
        app = self.start()
        self.assertIn("Theme dawn", app.screen())
        app.key("/theme amber\r")
        self.expect(app, "Could not save the theme")
        self.finish(app)
        self.assertEqual((self.home / "interface.theme").read_bytes(), invalid)

    def test_environment_applies_at_start_but_changes_do_not_persist(self):
        self.env["ZARYA_THEME"] = "ice"
        first = self.start()
        initial = self.prompt_color(first)
        self.theme(first, "green")
        self.assertNotEqual(self.prompt_color(first), initial)
        self.finish(first)
        self.assert_local_only()
        second = self.start()
        self.assertEqual(self.prompt_color(second), initial)
        self.theme(second, "default")
        self.assertNotEqual(self.prompt_color(second), initial)
        self.finish(second)
        self.assert_local_only()


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Themes.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
