# SPDX-License-Identifier: Apache-2.0
"""Project TUI thought visibility with a scripted loopback model and ConPTY.

    python -B -X utf8 core/test/native_thoughts.py /absolute/path/to/zarya.exe
"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_live as live
import native_terminal as tty


THOUGHT = "THOUGHT-MARKER-5839"
ANSWER = "ANSWER-MARKER-5840"


class NativeThoughts(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    stream = live.Live.stream
    opened = live.Live.opened
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams
    tearDown = live.Live.tearDown

    def setUp(self):
        live.Live.setUp(self)
        self.env["ZARYA_TUI"] = "1"
        self.env["ZARYA_MOTION"] = "0"

    def start(self, *flags):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*flags)
        self.expect(app, "›")
        return app

    def test_fold_open_and_reset_project_thoughts(self):
        initial = self.stream()
        app = self.start("--read-only")
        app.key("Inspect the fixture\r")
        self.opened(initial)
        initial.send(wire.event({"reasoning_content": THOUGHT + " 猫\x1b[2J"}) +
                     wire.event({"content": ANSWER}) + wire.STOP + wire.DONE)
        initial.finish()
        self.expect(app, ANSWER)
        self.expect(app, "Thoughts (folded)")
        self.assertNotIn(THOUGHT, app.screen())
        app.key("/thoughts open\r")
        self.expect(app, THOUGHT)
        self.assertIn("猫", app.screen())
        app.key("/thoughts fold\r")
        self.expect(app, "Thoughts (folded)")
        self.assertNotIn(THOUGHT, app.screen())
        app.key("/new\r")
        self.expect(app, lambda screen: ANSWER not in screen and "›" in screen)
        self.assertNotIn(THOUGHT, app.screen())
        self.finish(app)

    def test_private_switch_does_not_restore_project_thoughts_in_private(self):
        initial, private = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("project question\r")
        self.opened(initial)
        initial.send(wire.event({"reasoning_content": THOUGHT}) +
                     wire.event({"content": ANSWER}) + wire.STOP + wire.DONE)
        initial.finish()
        self.expect(app, ANSWER)
        app.key("/thoughts open\r")
        self.expect(app, THOUGHT)
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        self.assertNotIn(THOUGHT, app.screen())
        app.key("private question\r")
        self.completed_answer(private, "PRIVATE-ANSWER-5841")
        self.expect(app, "PRIVATE-ANSWER-5841")
        self.assertNotIn(THOUGHT, app.screen())
        app.key("/back\r")
        self.expect(app, lambda screen: "PRIVATE" not in screen and "›" in screen)
        self.finish(app)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeThoughts.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
