# SPDX-License-Identifier: Apache-2.0
"""Keyboard focus between Orbit and questions in a Windows pseudoconsole."""
import os
import time
import unittest

import thoughts


F8 = "\x1b[19~"
ORBIT = "zarya · orbit"
ASK = ("tool", "ask_user", {"question": "Which color?", "options": [{"label": "red"}, {"label": "green"}]})
FETCH = ("tool", "fetch", {"url": "https://orbit.invalid/docs", "why": "Check documentation"})


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class Orbit(thoughts.Client):
    def open_prompt(self, tool, prompt, *, key="/orbit\r", fx="calm", immediate=False, preview=False):
        # Wait for the overlay to be visible before the model asks anything.
        ask, self.finish = self.gate(), self.gate()

        def reply(number, _):
            if number == 1:
                yield "content", "Starting the check."
                if ask.wait(20):
                    yield tool
            else:
                yield "content", "Continuing."
                if self.finish.wait(20):
                    yield "content", " Finished."

        self.serve(reply)
        app = self.start(fx=fx, cols=132, rows=36)
        app.key("Run the fixture.\r")
        self.wait(app, "Starting the check.")
        app.key(key)
        self.wait(app, ORBIT)
        if preview:
            app.key("\r")
            self.wait(app, "SCENES")
            app.key("\x1b[B")
            self.wait(app, "Neon highway")
        ask.set()
        self.wait(app, lambda s: prompt in s and ORBIT not in s and "SCENES" not in s)
        self.assertEqual(len(self.requests), 1)
        if not immediate:
            time.sleep(.65)  # Wait out the guard on new choices.
        return app

    def check_answer(self, app, expected, overlay=ORBIT):
        # The answer should return focus to the live overlay before completion.
        self.wait(app, overlay)
        app.key(F8)
        self.wait(app, lambda s: "Continuing." in s and overlay not in s)
        self.assertEqual(len(self.requests), 2)
        answers = [m["content"] for m in self.requests[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(answers), 1)
        self.assertIn(expected, answers[0])
        self.finish.set()
        self.wait(app, lambda s: "Finished." in s and "DONE" in s)
        self.leave(app)

    def test_arrow_and_enter_on_first_attempt(self):
        app = self.open_prompt(ASK, "green", fx="full")
        app.key("\x1b[B")
        self.wait(app, "▸ 2")
        app.key("\r")  # No second debounce after moving the selection.
        self.check_answer(app, "The user chose: green")

    def test_free_answer_keeps_first_letter(self):
        app = self.open_prompt(ASK, "green", key=F8, immediate=True)
        app.key("turquoise\r")
        self.check_answer(app, "The user answered in their own words: turquoise")

    def test_question_interrupts_gallery_and_restores_preview(self):
        app = self.open_prompt(ASK, "green", key=F8, preview=True)
        app.key("\x1b[B")
        self.wait(app, "▸ 2")
        app.key("\r")
        self.check_answer(app, "The user chose: green", "Neon highway")

    def test_cycle_gallery_and_full_screen_preserve_draft(self):
        self.serve(lambda *_: [])
        app = self.start(cols=128, rows=36)
        app.key("draft")
        self.wait(app, "draft")
        app.key(F8)
        self.wait(app, ORBIT)
        for key, scene in [("\t", "highway"), ("\t", "train"), ("\x1b[Z", "highway")]:
            app.key(key)
            self.wait(app, "zarya · " + scene)
        app.key("\r")
        self.wait(app, "Neon highway")
        app.key("\x1b[B")
        self.wait(app, "Window seat")
        app.key("\x1b")
        self.wait(app, "zarya · highway")
        app.key("\r")
        self.wait(app, "Neon highway")
        app.key("\x1b[B")
        self.wait(app, "Window seat")
        app.key("\r")
        self.wait(app, "zarya · train")
        app.key(" ")
        self.wait(app, lambda s: "zarya ·" not in s and "draft" not in s and "▀" in s)
        app.key(" ")
        self.wait(app, "zarya · train")
        app.key(F8)
        self.wait(app, "draft")
        app.key(F8)
        self.wait(app, "zarya · train")
        app.key("x")
        self.wait(app, "draftx")
        self.assertFalse(self.requests)
        app.key("\x7f" * 6)
        self.wait(app, "describe the task")
        self.leave(app)

    def test_permission_stays_visible_without_default_approval(self):
        app = self.open_prompt(FETCH, "Allow once")
        # Neither opening an overlay nor a pasted burst ending in a valid
        # digit may authorize a request, even after the prompt is mature.
        for key in (F8, "\r", "abc2", "22", F8 + "2"):
            app.key(key)
            self.assertFalse(app.until(lambda s: ORBIT in s or "Allow once" not in s, .65), app.screen())
            self.assertEqual(len(self.requests), 1)
        app.key("2")
        # This host is rejected locally before DNS, only after authorization.
        self.check_answer(app, "Reserved .invalid domain")

    def test_permission_navigation_allows_immediate_enter(self):
        app = self.open_prompt(FETCH, "Allow once")
        for number in (1, 2):
            app.key("\x1b[B")
            self.wait(app, f"▸ {number}")
        self.assertEqual(len(self.requests), 1)
        app.key("\r")
        self.check_answer(app, "Reserved .invalid domain")

    def test_escape_cancels_question_and_leaves_orbit(self):
        app = self.open_prompt(ASK, "green")
        app.key("\x1b")
        self.wait(app, lambda s: "STOPPED" in s and ORBIT not in s)
        self.assertEqual(len(self.requests), 1)
        self.leave(app)

    def test_hotkey_preserves_unsent_draft(self):
        self.serve(lambda *_: [])
        app = self.start()
        app.key("unsent draft")
        self.wait(app, "unsent draft")
        app.key(F8)
        self.wait(app, ORBIT)
        app.key(F8)
        self.wait(app, lambda s: "unsent draft" in s and ORBIT not in s)
        self.assertFalse(self.requests)
        app.key("\x7f" * len("unsent draft"))
        self.wait(app, "describe the task")
        self.leave(app)

    def test_cell_calibration_and_return_to_editor(self):
        self.serve(lambda *_: [])
        app = self.start(cols=128, rows=36)
        app.key("/orbit 10x23\r")
        self.wait(app, "2.30  ·  F8")
        app.key("\x1b[C")
        self.wait(app, "2.35  ·  F8")
        app.key(F8)
        self.wait(app, lambda s: ORBIT not in s)
        app.key(F8)
        self.wait(app, "2.35  ·  F8")
        app.key("\x1b[D")
        self.wait(app, "2.30  ·  F8")
        app.key("hello")
        self.wait(app, lambda s: "hello" in s and ORBIT not in s)
        self.assertFalse(self.requests)
        app.key("\x7f" * 5)
        self.wait(app, "describe the task")
        self.leave(app)


if __name__ == "__main__":
    unittest.main()
