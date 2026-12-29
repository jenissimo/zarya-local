# SPDX-License-Identifier: Apache-2.0
"""The effects over the whole screen in a real console. What each of them does is checked in juice.lua."""
import os
import re
import time
import unittest

import console
import thoughts

FIELD = 3


def without_elapsed(row):
    # Only the right-aligned duration may vary. Preserve the final column
    # even when a run crosses from two to three digits or into seconds.
    if not row.startswith("▌ $ "):
        return row
    return re.sub(r"(?<= )\d+(?:\.\d+)? m?s$", lambda m: "T".rjust(len(m[0])), row)


class ElapsedColumn(unittest.TestCase):
    def test_duration_width_can_change_but_alignment_must_not(self):
        command = "▌ $ echo broken 空中; exit 3"
        expected = command + "T".rjust(24)
        for duration in ("95 ms", "107 ms", "1.4 s"):
            self.assertEqual(without_elapsed(command + duration.rjust(24)), expected)
            self.assertNotEqual(without_elapsed(command + duration.rjust(23)), expected)
        self.assertEqual(without_elapsed("▌ output 95 ms"), "▌ output 95 ms")


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class Juice(thoughts.Client):
    def field(self, app):
        return app.show().split("\n")[-FIELD]

    def still(self, app, limit=6):
        """Waits until the letters stay as they are, and returns them."""
        end = time.time() + limit
        before = app.show()
        while time.time() < end:
            time.sleep(.35)
            now = app.show()
            if now == before:
                return now
            before = now
        self.fail("it does not come to an end:\n" + before)

    def test_the_text_is_the_same_with_and_without(self):
        """The same conversation with all effects and without them ends in the same letters."""
        def reply(number, _body):
            if number == 1:
                yield "tool", "bash", {"command": "echo broken 空中; exit 3"}
            else:
                yield "content", "The command has failed, 空中 and that is all."

        screens = []
        for fx, juice in (("calm", ""), ("full", "full"), ("full", "soft"), ("full", "off")):
            with self.subTest(fx=fx, juice=juice):
                self.serve(reply)
                app = self.start(fx=fx, rows=34)
                if juice:
                    app.key(f"/fx juice {juice}\r")
                    self.wait(app, f"The screen answers: {juice}")
                    app.key("/new\r")
                    self.wait(app, lambda s: "The screen answers" not in s)
                prompt = "/build Run it, please"
                for letter in prompt:
                    app.key(letter)
                self.wait(app, lambda s: self.field(app).strip() == prompt, 5)
                app.key("\r")
                self.wait(app, lambda s: "DONE" in s and "that is all." in s, 20)
                rows = [row for row in self.still(app).split("\n")[8:-5] if row.strip()]
                screens.append([without_elapsed(row) for row in rows])
                self.leave(app)
        for other in screens[1:]:
            self.assertEqual(other, screens[0])

    def test_menu_question_and_new_conversation(self):
        def reply(number, _body):
            if number == 1:
                yield "tool", "ask_user", {"question": "Which color?", "options": [{"label": "red"}, {"label": "green"}]}
            else:
                yield "content", "Taken."

        self.serve(reply)
        app = self.start(fx="full", rows=34)
        app.key("/")
        self.wait(app, lambda s: "▸ /" in s)
        app.key("\x1b[B")
        self.still(app)
        first = next(row for row in app.screen().splitlines() if "▸ /" in row)
        app.key("\x1b[B")
        self.wait(app, lambda s: first not in s)
        app.key("\x7f")
        self.wait(app, lambda s: "▸ /" not in s)
        app.key("Ask me.\r")
        self.wait(app, lambda s: "Which color?" in s and "green" in s)
        # Keys that come too soon after a question or after each other do not answer it.
        time.sleep(1)
        app.key("\x1b[B")
        self.wait(app, lambda s: "▸ 2" in s)
        time.sleep(1)
        app.key("\r")
        self.wait(app, lambda s: "DONE" in s and "Taken." in s, 20)
        self.still(app)
        # One can write at once while the old conversation melts, and nothing of it is left.
        app.key("/new\r")
        time.sleep(.2)  # or it is a pasted text
        app.key("next")
        self.wait(app, lambda s: self.field(app).strip() == "next", 2)
        self.assertNotIn("Taken.", self.still(app))
        # What a click lights up goes out, and nothing draws for ever.
        self.click(app, 20, 3)
        time.sleep(1)
        self.leave_field(app)
        self.leave(app)

    def leave_field(self, app):
        for _ in "next":
            app.key("\x7f")
        self.wait(app, "describe the task")


if __name__ == "__main__":
    unittest.main()
