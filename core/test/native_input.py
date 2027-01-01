# SPDX-License-Identifier: Apache-2.0
"""Exercise the interactive project prompt editor in a Windows ConPTY.

    python -B -X utf8 core/test/native_input.py path/to/zarya.exe

Uses the existing isolated loopback model and temporary project fixture. No
real model, terminal, user sessions, or network services are required.
"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_terminal as tty

UP = "\x1b[A"
DOWN = "\x1b[B"
RIGHT = "\x1b[C"
LEFT = "\x1b[D"
HOME = "\x1b[H"
END = "\x1b[F"
BACKSPACE = "\x7f"


class PromptInput(unittest.TestCase):
    setUp = fixture.Console.setUp
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def answers(self, *texts):
        for text in texts:
            self.responses.append(wire.http(wire.answer(text)))

    def start(self, *args):
        # console.EXE is a module global, cached between ConPTY instances.
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*args)
        self.expect(app, "in memory" if "--no-session" in args else "local history")
        return app

    def question(self, index):
        body = self.requests[index][2]
        return [m["content"] for m in body["messages"] if m["role"] == "user"][-1]

    def test_history_draft_restore_and_recalled_edits_do_not_mutate_history(self):
        self.answers("Первый ответ", "第二 ответ", "Повтор получен", "Черновик получен")
        app = self.start()
        self.expect(app, "›")
        app.key("Первый вопрос\r")
        self.expect(app, "Первый ответ")
        app.key("第二 вопрос\r")
        self.expect(app, "第二 ответ")
        app.key("Текущий草稿")
        self.expect(app, "Текущий草稿")
        app.key(UP + "!")                # Edit a recalled copy.
        self.expect(app, "第二 вопрос!")
        app.key(DOWN)                    # Restore the unsubmitted draft.
        self.expect(app, "Текущий草稿")
        app.key(UP + END + "?\r")       # Recall the original, not the edited copy.
        self.expect(app, "Повтор получен")
        self.assertEqual(self.question(2), "第二 вопрос?")
        app.key("Текущий草稿\r")
        self.expect(app, "Черновик получен")
        self.assertEqual(self.question(3), "Текущий草稿")
        self.finish(app)
        self.assertFalse(self.responses)

    def test_home_end_arrows_backspace_and_unicode_scalars(self):
        self.answers("Исправлено")
        app = self.start()
        app.key("аб猫Z" + HOME + "前" + END + LEFT + BACKSPACE + LEFT + "界" + RIGHT + "中" + END + "!\r")
        self.expect(app, "Исправлено")
        self.assertEqual(self.question(0), "前а界б中Z!")
        self.finish(app)

    def test_non_bmp_input_survives_alt_release_and_single_backspace(self):
        self.answers("Проверено")
        app = self.start()
        app.key("начало 🐾猫🐈" + BACKSPACE + " конец\r")
        self.expect(app, "Проверено")
        self.assertEqual(self.question(0), "начало 🐾猫 конец")
        self.finish(app)

    def test_long_input_keeps_all_text_when_cursor_moves_outside_viewport(self):
        self.answers("Длинная строка получена")
        app = self.start()
        question = "начало " + "x" * 180 + " конец"
        app.key(question + HOME + "前" + END + "後\r")
        self.expect(app, "Длинная строка получена")
        self.assertEqual(self.question(0), "前" + question + "後")
        self.finish(app)

    def test_escape_clears_only_the_current_draft(self):
        self.answers("Готово")
        app = self.start()
        app.key("не отправлять 秘密")
        self.expect(app, "не отправлять 秘密")
        app.key("\x1b")
        self.expect(app, lambda screen: "не отправлять 秘密" not in screen)
        self.assertEqual(self.requests, [])
        app.key("Отправить это\r")
        self.expect(app, "Готово")
        self.assertEqual(self.question(0), "Отправить это")
        self.finish(app)

    def test_paste_does_not_run_a_queued_build(self):
        self.answers("First accepted", "Fresh accepted")
        app = self.start()
        self.expect(app, "›")
        app.key("first\r/build unintended\r")
        self.expect(app, "Queued input discarded")
        self.expect(app, "First accepted")
        app.key("fresh\r")
        self.expect(app, "Fresh accepted")
        self.assertEqual([self.question(0), self.question(1)], ["first", "fresh"])
        self.finish(app)

    def test_pasted_text_is_batched_without_truncating_the_request(self):
        self.answers("Complete")
        app = self.start()
        self.expect(app, "›")
        text = "line" * 16384
        app.key(text + "\r")
        self.assertTrue(app.until("Complete", 12), app.screen())
        self.assertEqual(self.question(0), text)
        self.finish(app)

    def test_ctrl_c_at_idle_exits_without_submitting_draft(self):
        app = self.start()
        app.key("не отправлять never-submit")
        self.expect(app, "never-submit")
        app.key("\x03")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_no_session_keeps_no_project_history_across_relaunch(self):
        self.answers("Ответ один", "Ответ два")
        app = self.start("--no-session")
        app.key("старый вопрос\r")
        self.expect(app, "Ответ один")
        self.finish(app)
        self.assertFalse(self.files())
        again = self.start("--no-session")
        again.key(UP + "новый вопрос\r")
        self.expect(again, "Ответ два")
        self.assertEqual(self.question(1), "новый вопрос")
        self.finish(again)
        self.assertFalse(self.files())

    def test_private_back_and_new_clear_project_input_history(self):
        self.answers("Открытый ответ", "Секретный ответ", "После private", "После new")
        app = self.start()
        app.key("открытый вопрос\r")
        self.expect(app, "Открытый ответ")
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key("секретный вопрос\r")
        self.expect(app, "Секретный ответ")
        app.key("/back\r")
        self.expect(app, lambda screen: screen.count("ZARYA   project edits") >= 2)
        app.key(UP + "после возврата\r")
        self.expect(app, "После private")
        self.assertEqual(self.question(2), "после возврата")
        app.key("/new\r")
        self.expect(app, lambda screen: screen.count("ZARYA   project edits") >= 3)
        app.key(UP + "новый проектный вопрос\r")
        self.expect(app, "После new")
        self.assertEqual(self.question(3), "новый проектный вопрос")
        self.finish(app)
        for path in self.files():
            self.assertNotIn("секретный вопрос".encode(), path.read_bytes())

    def test_piped_interactive_input_remains_line_oriented(self):
        self.answers("Поток один", "Поток два")
        out, _ = wire.Chat.client(self, "--interactive", "--no-session",
                                  stdin="первая строка\n第二 строка\n/exit\n")
        self.assertEqual(out.splitlines(), ["Поток один", "Поток два"])
        self.assertEqual(self.question(0), "первая строка")
        self.assertEqual(self.question(1), "第二 строка")
        self.assertFalse(self.files())

    def test_private_paste_cannot_cross_back_into_project(self):
        self.answers("Fresh answer")
        app = self.start()
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key("/back\r/build private-tail\r")
        self.expect(app, lambda screen: screen.count("ZARYA   project edits") >= 2)
        app.key("fresh\r")
        self.expect(app, "Fresh answer")
        self.assertEqual(self.question(0), "fresh")
        self.finish(app)
        for path in self.files():
            self.assertNotIn(b"private-tail", path.read_bytes())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    PromptInput.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
