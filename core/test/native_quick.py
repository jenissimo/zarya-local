# SPDX-License-Identifier: Apache-2.0
"""Exercise /next in a hidden Windows ConPTY with a scripted loopback model.

    python -B -X utf8 core/test/native_quick.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import native_console as fixture
import native_tui as tui


class Quick(unittest.TestCase):
    terminal = tui.NativeTui.terminal
    expect = tui.NativeTui.expect
    finish = tui.NativeTui.finish
    files = tui.NativeTui.files
    stream = tui.NativeTui.stream
    opened = tui.NativeTui.opened
    completed_answer = tui.NativeTui.completed_answer
    release_streams = tui.NativeTui.release_streams
    tearDown = tui.NativeTui.tearDown
    start = tui.NativeTui.start

    def setUp(self):
        tui.NativeTui.setUp(self)
        self.env.update(ZARYA_MODEL="main", ZARYA_QUICK="fast", ZARYA_LANG="en")

    def test_alt_sends_only_the_selected_line_as_a_regular_turn(self):
        first, quick, selected, again = [self.stream() for _ in range(4)]
        app = self.start()
        app.key("Review the parser\r")
        self.completed_answer(first, "Parser reviewed")
        self.completed_answer(quick, '1. Check inputs\nCheck inputs\n- "Add tests"\nRun tests\nExtra option')
        self.expect(app, "Run tests")
        main, fast = self.live_requests
        self.assertEqual(main["model"], "main")
        self.assertEqual(fast["model"], "fast")
        self.assertEqual(fast["max_tokens"], 200)
        self.assertNotIn("tools", fast)
        self.assertIn("Parser reviewed", str(fast["messages"]))
        screen = app.screen()
        for i, line in enumerate(("Check inputs", "Add tests", "Run tests"), 1):
            self.assertIn(f"Alt+{i}", screen)
            self.assertEqual(screen.count(line), 1, screen)
        self.assertNotIn("Extra option", screen)
        app.key("\x1b2")
        self.completed_answer(selected, "Tests added")
        self.completed_answer(again, "nothing")
        self.expect(app, "Tests added")
        followup = self.live_requests[2]
        self.assertEqual(followup["model"], "main")
        self.assertEqual(followup["messages"][-1]["content"], "Add tests")
        self.assertNotIn("Check inputs", str(followup["messages"]))
        self.finish(app)
        path, = self.files()
        self.assertEqual([m["content"] for m in fixture.messages(path)],
                         ["Review the parser", "Parser reviewed", "Add tests", "Tests added"])

    def test_typing_interrupts_pending_suggestions_without_losing_the_first_key(self):
        first, pending, typed, again = [self.stream() for _ in range(4)]
        app = self.start()
        app.key("First question\r")
        self.completed_answer(first, "First reply")
        self.opened(pending)
        self.assertEqual(self.live_requests[-1]["model"], "fast")
        app.key("Xmanual question\r")
        self.opened(typed)
        pending.finish()
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "Xmanual question")
        self.completed_answer(typed, "Manual reply")
        self.completed_answer(again, "nothing")
        self.finish(app)

    def test_next_disables_and_reenables_suggestions(self):
        first, second, quick = [self.stream() for _ in range(3)]
        app = self.start()
        app.key("/next\r")
        self.expect(app, "Suggestions are off")
        app.key("Without suggestions\r")
        self.completed_answer(first, "First reply")
        self.expect(app, "First reply")
        self.assertFalse(second.arrived.wait(0.6), app.screen())
        app.key("/next\r")
        self.expect(app, "Suggestions are on")
        app.key("With suggestions\r")
        self.completed_answer(second, "Second reply")
        self.completed_answer(quick, "Inspect logs")
        self.expect(app, "Inspect logs")
        self.assertEqual([r["model"] for r in self.live_requests], ["main", "main", "fast"])
        self.finish(app)

    def test_private_answer_never_triggers_a_quick_request(self):
        first, unexpected = self.stream(), self.stream()
        app = self.start("--private")
        app.key("Private question\r")
        self.completed_answer(first, "Private reply")
        self.expect(app, "Private reply")
        self.assertFalse(unexpected.arrived.wait(0.6), app.screen())
        self.finish(app)
        self.assertEqual(len(self.live_requests), 1)
        self.assertFalse(self.files())

    def test_no_extra_request_without_quick_model(self):
        self.env.pop("ZARYA_QUICK")
        first, unexpected = self.stream(), self.stream()
        app = self.start()
        app.key("Plain question\r")
        self.completed_answer(first, "Plain reply")
        self.expect(app, "Plain reply")
        self.assertFalse(unexpected.arrived.wait(0.6), app.screen())
        self.finish(app)
        self.assertEqual(len(self.live_requests), 1)

    def test_only_complete_noncommand_suggestions_can_be_sent(self):
        first, quick, selected, again = [self.stream() for _ in range(4)]
        app = self.start()
        app.key("Review this\r")
        self.completed_answer(first, "Review complete")
        self.completed_answer(quick, '/exit\n' + '猫' * 180 + '\nПроверь сборку')
        self.expect(app, "Проверь сборку")
        self.assertIn("Alt+1", app.screen())
        self.assertNotIn("Alt+2", app.screen())
        self.assertNotIn("猫", app.screen())
        app.key("\x1b1")
        self.completed_answer(selected, "Checked")
        self.completed_answer(again, "nothing")
        self.assertEqual(self.live_requests[2]["messages"][-1]["content"], "Проверь сборку")
        self.finish(app)

    def test_entering_private_mode_cancels_even_before_headers(self):
        first, pending, private = self.stream(), self.stream(hold_headers=True), self.stream()
        app = self.start()
        app.key("Ordinary turn\r")
        self.completed_answer(first, "Public reply")
        self.assertTrue(pending.arrived.wait(4))
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key("Do not suggest\r")
        self.completed_answer(private, "Private answer")
        self.expect(app, "Private answer")
        pending.finish()
        self.assertEqual([r["model"] for r in self.live_requests], ["main", "fast", "main"])
        self.finish(app)
        path, = self.files()
        self.assertNotIn(b"Do not suggest", path.read_bytes())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Quick.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
