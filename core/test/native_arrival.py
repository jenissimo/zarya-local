# SPDX-License-Identifier: Apache-2.0
"""Check /fx text and answer arrival in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_arrival.py path/to/zarya.exe
"""
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty


class Arrival(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    files = fixture.Console.files
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def setUp(self):
        fixture.Console.setUp(self)
        self.env.update(ZARYA_TUI="1", ZARYA_LANG="en", ZARYA_FX="full")
        self.preference = self.home / "interface.text"

    def start(self, *args):
        app = self.terminal(*args)
        self.expect(app, "›")
        return app

    def picker(self, app, index):
        app.key("/fx text\r")
        self.expect(app, "03 decrypt")
        self.expect(app, f" {index}/12 ")

    def close_picker(self, app, key):
        app.key(key)
        self.expect(app, lambda screen: "›" in screen and "03 decrypt" not in screen)

    def test_preview_cancel_commit_and_restart(self):
        app = self.start()
        self.picker(app, 1)
        app.key("\x1b[B")
        self.expect(app, " 2/12 ")
        self.close_picker(app, "\x1b")
        self.assertFalse(self.preference.exists())
        self.picker(app, 1)
        app.key("\t")
        self.expect(app, " 2/12 ")
        self.close_picker(app, "\r")
        self.finish(app)
        self.assertEqual(self.preference.read_bytes(), b"laser\n")

        again = self.start()
        self.picker(again, 2)
        self.close_picker(again, "\x1b")
        self.finish(again)
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_invalid_style_keeps_named_choice(self):
        app = self.start()
        app.key("/fx text decrypt\r")
        self.expect(app, "Letters: decrypt")
        app.key("/fx text invalid\r")
        self.expect(app, "Unknown style. Use /fx text to browse.")
        self.picker(app, 3)
        self.close_picker(app, "\x1b")
        self.finish(app)
        self.assertEqual(self.preference.read_bytes(), b"decrypt\n")
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_no_session_keeps_choice_in_memory(self):
        before = agent.files(self.home)
        app = self.start("--no-session")
        app.key("/fx text decrypt\r")
        self.expect(app, "Letters: decrypt")
        self.picker(app, 3)
        app.key("\t")
        self.expect(app, " 4/12 ")
        self.close_picker(app, "\r")
        self.picker(app, 4)
        self.close_picker(app, "\x1b")
        self.finish(app)
        self.assertEqual(self.requests, [])
        self.assertEqual(agent.files(self.home), before)

    def check_answer(self, calm):
        question = "Show the result"
        answer = "!!!Original letters and цифры 42817!!!"
        self.responses.append(wire.http(wire.event({"content": answer}) + wire.STOP + wire.DONE))
        app = self.start()
        app.key("/fx text decrypt\r")
        self.expect(app, "Letters: decrypt")
        if calm:
            app.key("/fx calm\r")
            self.expect(app, "Effects: calm")

        # Decrypt leaves punctuation alone. Only inspect rows containing both
        # delimiters so a split ConPTY write cannot pass as scrambled text.
        row = re.compile(r"!!!.+?!!!")
        seen = []
        feed = app.grid.feed

        def record(data):
            feed(data)
            screen = app.show()
            match = row.search(screen)
            if match:
                seen.append(match.group())

        with patch.object(app.grid, "feed", record):
            app.key(question + "\r")
            self.expect(app, lambda screen: bool(seen))
            app.key("draft428")
            self.expect(app, lambda screen: "draft428" in screen and answer in screen)
            if calm:
                self.assertEqual(set(seen), {answer})
            else:
                self.assertNotEqual(seen[0], answer)
        app.key("\x7f" * 8)
        self.expect(app, lambda screen: "draft428" not in screen and answer in screen)
        self.finish(app)
        self.assertEqual(len(self.requests), 1)
        path, = self.files()
        self.assertEqual([m["content"] for m in fixture.messages(path)], [question, answer])

    def test_decrypt_accepts_input_and_preserves_answer(self):
        self.check_answer(calm=False)

    def test_calm_displays_original_letters_immediately(self):
        self.check_answer(calm=True)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Arrival.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
