# SPDX-License-Identifier: Apache-2.0
"""ConPTY checks for thoughts that fold and for the effects over the conversation."""
import os
from pathlib import Path
import re
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

import console

HEAD = re.compile(r"^ ([▸▾]) (Thinking|Thought for|Thoughts)")


def row_of(screen, what):
    return next((y for y, line in enumerate(screen.splitlines()) if what in line), None)


def heads(screen):
    return [line for line in screen.splitlines() if HEAD.match(line)]


class Client(unittest.TestCase):
    """A client in a folder of its own, with a model by script."""
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="zarya-client-", ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.work = self.base / "project"
        self.work.mkdir()
        self.gates = []

    def gate(self):
        self.gates.append(Event())
        return self.gates[-1]

    def serve(self, reply):
        # Keep a handle so the HTTP listener also closes when the test fails.
        factory = console.ThreadingHTTPServer

        def server(*args):
            instance = factory(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(console, "ThreadingHTTPServer", server):
            self.url, self.requests = console.serve(reply)

    def env(self, **more):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
        env.update({k: str(self.base) for k in ("USERPROFILE", "HOME", "TMP", "TEMP", "TMPDIR")})
        env.update(ZARYA_HOME=str(self.base / "state"), ZARYA_LANG="en", ZARYA_URL=self.url)
        return {**env, **more}

    def start(self, fx="calm", cols=90, rows=24, args=(), **more):
        with patch.dict(os.environ, self.env(ZARYA_FX=fx, **more), clear=True):
            app = console.Zarya(cols=cols, rows=rows, cwd=self.work, args=args)

        def end():
            for gate in self.gates:
                gate.set()
            if app.alive():
                app.close()
                app.ended()
            app.shut()
        self.addCleanup(end)
        app.ready()
        return app

    def leave(self, app):
        app.key("/exit\r")
        self.assertTrue(app.ended(8000), app.screen())

    def wait(self, app, what, limit=10):
        self.assertTrue(app.until(what, limit), app.screen())

    def click(self, app, x, y):
        app.key(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class Thoughts(Client):
    def test_live_folded_open_and_kept(self):
        more, answer = self.gate(), self.gate()
        thought = "".join(f"step {i} считаем\n" for i in range(1, 9))

        def reply(number, _body):
            if number == 1:
                yield "zarya_tokens", 1
                yield "reasoning_content", thought
                yield "zarya_tokens", 41
                if not more.wait(15):
                    return
                yield "reasoning_content", "so the last step is clear"
                if not answer.wait(15):
                    return
                yield "content", "First answer."
            else:
                yield "reasoning_content", "second plan\nready"
                yield "content", "Second answer."

        self.serve(reply)
        app = self.start()
        app.key("Think about it.\r")
        # Live: a head with the time and the count, and only the last rows.
        self.wait(app, lambda s: "step 8 считаем" in s and " s · 41 tok" in s)
        self.assertTrue(heads(app.screen())[0].startswith(" ▸ Thinking · "), app.screen())
        self.assertNotIn("step 4", app.screen())
        self.assertIn("step 5", app.screen())
        # All of it is one key away, and one key back.
        app.key("\x14")
        self.wait(app, lambda s: "step 1 считаем" in s and "▾ Thinking" in s)
        app.key("\x14")
        self.wait(app, lambda s: "step 1 считаем" not in s and "▸ Thinking" in s)
        more.set()
        self.wait(app, "so the last step is clear")
        answer.set()
        self.wait(app, lambda s: "DONE" in s and "First answer." in s)
        # Done: one line, with the time and the last words.
        line, = heads(app.screen())
        self.assertRegex(line, r"^ ▸ Thought for [\d.]+ m?s · \d+ tok  so the last step is clear$")
        self.assertNotIn("step 8", app.screen())
        # A click opens this one, and a key closes it.
        self.click(app, 5, row_of(app.screen(), "Thought for"))
        self.wait(app, lambda s: "▾ Thought for" in s and "step 1 считаем" in s)
        app.key("\x14")
        self.wait(app, lambda s: "▸ Thought for" in s and "step 1 считаем" not in s and "First answer." in s)
        # The setting is for all of them and for later.
        app.key("/thoughts open\r")
        self.wait(app, lambda s: "Thoughts stay open" in s and "step 1 считаем" in s)
        app.key("Once more.\r")
        self.wait(app, lambda s: "DONE" in s and "Second answer." in s)
        self.assertIn("second plan", app.screen())
        self.assertIn("▾ Thought for", app.screen())
        self.leave(app)

        # An old conversation has the thoughts, but not how long they took.
        app = self.start(args=("-c",))
        self.wait(app, lambda s: "Second answer." in s and "second plan" in s)
        self.assertRegex(heads(app.screen())[-1], r"^ ▾ Thoughts +fold: click or Ctrl\+T$")
        app.key("/thoughts fold\r")
        self.wait(app, lambda s: "second plan" not in s and "▸ Thoughts  ready" in s and "so the last step is clear" in s)
        app.key("/thoughts sideways\r")
        self.wait(app, "It can be: open, fold")
        self.leave(app)
        app = self.start(args=("-c",))
        self.wait(app, "▸ Thoughts  ready")
        self.leave(app)

    def test_all_of_them_and_the_place_on_the_screen(self):
        def reply(number, _body):
            if number == 1:
                yield "reasoning_content", "".join(f"early {i}\n" for i in range(12)) + "early end"
                yield "tool", "bash", {"command": "seq 100 130"}
            else:
                yield "reasoning_content", "".join(f"late {i}\n" for i in range(12)) + "late end"
                yield "content", "\n\n".join(f"Line {i} of the answer." for i in range(16))

        self.serve(reply)
        app = self.start(rows=30)
        app.key("/build Look around.\r")
        self.wait(app, lambda s: "DONE" in s and "Line 15" in s, 20)
        app.key("\x1b[5~")
        self.wait(app, lambda s: "late end" in s and "Line 15" not in s)
        # The head that is clicked stays in its row.
        before = row_of(app.screen(), "late end")
        self.click(app, 5, before)
        self.wait(app, lambda s: "late 3" in s)
        self.assertEqual(row_of(app.screen(), "▾ Thought for"), before, app.screen())
        self.click(app, 5, before)
        self.wait(app, lambda s: "late 3" not in s)
        self.assertEqual(row_of(app.screen(), "late end"), before, app.screen())
        # Any row of it folds it. When its head is out of sight, the head comes to the mouse.
        self.click(app, 5, before)
        self.wait(app, lambda s: "late 3" in s)
        self.click(app, 9, row_of(app.screen(), "late 3"))
        self.wait(app, lambda s: "late 3" not in s)
        self.assertEqual(row_of(app.screen(), "late end"), before, app.screen())
        self.click(app, 5, before)
        self.wait(app, lambda s: "late 3" in s)
        for _ in range(12):
            if "▴ fold" in app.screen() and "▾ Thought for" not in app.screen():
                break
            app.key("\x1b[<65;5;5M")
            time.sleep(.15)
        self.assertNotIn("▾ Thought for", app.screen())
        # The field is no part of it.
        self.click(app, 5, 27)
        time.sleep(.3)
        last = row_of(app.screen(), "▴ fold")
        self.assertIsNotNone(last, app.screen())
        self.click(app, 2, last)
        self.wait(app, lambda s: "▴ fold" not in s and "late end" in s)
        self.assertEqual(row_of(app.screen(), "late end"), last, app.screen())
        # All at once, cards too.
        app.key("\x0f")
        self.wait(app, lambda s: "▸ Thought" not in s)
        for _ in range(8):
            app.key("\x1b[5~")
        self.wait(app, lambda s: "early 0" in s and "Look around." in s)
        app.key("\x0f")
        self.wait(app, lambda s: "early 0" not in s and "early end" in s and "late end" in s)
        self.assertEqual(len(heads(app.screen())), 2, app.screen())
        self.leave(app)

    def test_effects_never_change_what_is_said(self):
        words = "Рассвет над рекой: `cargo test` is green, **42 checks** passed. " * 6
        pieces = [words[i:i + 7] for i in range(0, len(words), 7)]
        plain = words.replace("`", "").replace("*", "").split()
        styles = ("ember", "laser", "decrypt", "rain", "beams", "wave", "tape", "smoke", "repair", "slide", "fade", "plain")

        def reply(number, _body):
            yield "reasoning_content", f"thought number {number}\nправильный план"
            yield 0.2
            for piece in pieces:
                yield "content", piece
                yield 0.004
            yield "content", f"\n\nThe end of {number}."

        self.serve(reply)
        app = self.start(fx="full", cols=80, rows=30)
        for number, style in enumerate(styles, 1):
            with self.subTest(style=style):
                app.key(f"/fx text {style}\r")
                self.wait(app, f"Letters: {style}")
                app.key(f"Go {number}.\r")
                self.wait(app, lambda s: "DONE" in s and f"The end of {number}." in s)
                said = lambda s: s[s.rfind("правильный план"):s.rfind(f"The end of {number}.")].split()[2:]
                # In the end every letter is there, and nothing else is.
                self.wait(app, lambda s: said(s) == plain, 4)
        app.key("/fx text nonsense\r")
        self.wait(app, "There is no such style")
        # The gallery shows them, and Esc changes nothing.
        app.key("/fx text\r")
        self.wait(app, lambda s: "01 ember" in s and "12 plain" in s)
        app.key("\x1b[A")
        app.key("\x1b")
        self.wait(app, lambda s: "01 ember" not in s and "The end of 12." in s)
        self.leave(app)

    def test_calm_and_off_stand_still(self):
        hold = self.gate()

        def reply(_number, _body):
            yield "reasoning_content", "quiet thought"
            yield 0.1
            yield "content", "Quiet words."
            hold.wait(15)

        self.serve(reply)
        for fx in ("calm", "off"):
            with self.subTest(fx=fx):
                hold.clear()
                app = self.start(fx=fx)
                app.key("Go.\r")
                self.wait(app, lambda s: "Quiet words." in s and "ANSWERING" in s)
                time.sleep(.3)
                with app.heard:
                    before = [row[:] for row in app.grid.g[:18]]
                time.sleep(1.2)
                with app.heard:
                    self.assertEqual([row[:] for row in app.grid.g[:18]], before)
                hold.set()
                self.wait(app, "DONE")
                self.leave(app)


if __name__ == "__main__":
    unittest.main()
