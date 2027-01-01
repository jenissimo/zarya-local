# SPDX-License-Identifier: Apache-2.0
"""Exercise internal reader links and Spec review in a real Windows ConPTY.

    python -B -X utf8 core/test/native_reader_jump.py path/to/zarya.exe

Uses only temporary project files and the standard local scripted model.
"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty
from native_changes import Replies, write


FILLER = "".join(f"\nПромежуточный пункт {i}.\n" for i in range(70))
DOCUMENT = (
    "# Начало\n\n"
    "[Первый](#первая-цель) [Второй](#вторая-цель) "
    "[Внешний](https://example.org/private)\n"
    + FILLER
    + "\n# Первая цель\n\nПервый результат.\n"
    + FILLER
    + "\n# Вторая цель\n\nВторой результат.\n"
)


class ReaderJump(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def setUp(self):
        fixture.Console.setUp(self)
        self.responses = Replies()
        self.doc = self.work / "links.md"
        self.doc.write_text(DOCUMENT, encoding="utf8", newline="")

    def open_offline(self):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal("--reader", self.doc.name)
        self.expect(app, "Markdown  /  links.md")
        app.key("j")
        self.expect(app, "› Первый Второй Внешний")
        return app

    def test_menu_cancel_heading_jump_and_back_across_source_view(self):
        app = self.open_offline()
        app.key("l")
        self.expect(app, "Link 1/3: Первый")
        app.key("\x1b")
        self.expect(app, "l links")
        self.assertTrue(app.alive())
        app.key("lj\r")
        self.expect(app, "› Вторая цель")
        app.resize(65, 19)
        app.key("v")
        self.expect(app, "source")
        app.key("b")
        self.expect(app, "[Первый](#первая-цель)")
        app.key("v")
        self.expect(app, "› Первый Второй Внешний")
        app.key("q")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_external_link_is_refused_without_leaving_the_reader(self):
        app = self.open_offline()
        app.key("ljj\r")
        self.expect(app, "Link is not an available project document")
        self.assertTrue(app.alive())
        self.assertIn("› Первый Второй Внешний", app.screen())
        app.key("b")
        self.expect(app, "Nowhere to go back")
        app.key("q")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_review_navigation_cannot_submit_or_approve_and_comment_still_works(self):
        import console
        self.responses.extend([
            wire.http(agent.call("draft", *write("SPEC.md", DOCUMENT))),
            wire.http(agent.call("read", "read", {"path": "SPEC.md"})),
            wire.http(wire.answer("Черновик готов")),
        ])
        with patch.object(console, "EXE", self.exe):
            app = self.terminal()
            self.expect(app, "local history")
            app.key("/spec Составь план\r")
            self.expect(app, "(0 notes)")
            count = len(self.requests)
            app.key("/reader\r")
            self.expect(app, "Markdown  /  SPEC.md")
            app.key("jl\r")
            self.expect(app, "› Первая цель")
            app.key("c")
            self.expect(app, "Comment   ▏")
            app.key("Уточнить срок\r")
            self.expect(app, "Note saved locally")
            app.key("b")
            self.expect(app, "› Первый Второй Внешний")
            self.assertEqual(len(self.requests), count)
            app.key("q")
            self.expect(app, "(1 notes)")
            self.assertEqual(len(self.requests), count)
            app.key("/cancel\r")
            self.expect(app, "Spec review cancelled.")
            self.finish(app)
            self.assertEqual(len(self.requests), count)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    ReaderJump.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
