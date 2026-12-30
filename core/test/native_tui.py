# SPDX-License-Identifier: Apache-2.0
"""Exercise the default full-screen project chat in a real Windows ConPTY.

    python -B -X utf8 core/test/native_tui.py path/to/zarya.exe

The model is a scripted loopback SSE server. No GPU or external network is used.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_agent as agent
import native_live as live
import native_terminal as tty


PGUP = "\x1b[5~"
PGDN = "\x1b[6~"
FIRST = "FIRST_VISIBLE_MARKER_217"
LAST = "LAST_VISIBLE_MARKER_218"
PRIVATE_Q = "PRIVATE_QUESTION_719"
PRIVATE_A = "PRIVATE_ANSWER_720"


@contextmanager
def frames_from_terminal():
    import console
    captured = []
    feed = console.Grid.feed

    def record(grid, data):
        captured.append(data)
        return feed(grid, data)

    with patch.object(console.Grid, "feed", record):
        yield captured


class NativeTui(unittest.TestCase):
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
        self.env.pop("ZARYA_TUI", None)

    def start(self, *flags):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*flags)
        self.expect(app, "ZARYA")
        self.expect(app, "›")
        return app

    def page_until(self, app, key, target, limit=20):
        for _ in range(limit):
            if target in app.screen():
                return
            previous = app.screen()
            app.key(key)
            self.assertTrue(app.until(lambda screen: screen != previous, 2), app.screen())
        self.fail(f"{target!r} did not appear after paging:\n{app.screen()}")

    def test_submit_scroll_and_persistent_history(self):
        stream = self.stream()
        answer = "\n".join([FIRST] + [f"line-{i:03d} for scrolling" for i in range(160)] + [LAST])
        with frames_from_terminal() as captured:
            app = self.start()
            app.key("Покажи длинный ответ 🐾\r")
            self.completed_answer(stream, answer)
            self.expect(app, LAST)
            self.assertNotIn(FIRST, app.screen())
            app.key("\x1b[<64;9;6M")
            self.expect(app, lambda screen: LAST not in screen and "line-150" in screen)
            app.key("\x1b[<65;9;6M")
            self.expect(app, LAST)
            self.page_until(app, PGUP, FIRST)
            self.assertNotIn(LAST, app.screen())
            self.page_until(app, PGDN, LAST)
            self.assertNotIn(FIRST, app.screen())
            self.finish(app)
        frames = "".join(captured)
        self.assertIn("\x1b[?1049h", frames)
        self.assertIn("\x1b[?1049l", frames)
        self.assertEqual(self.live_requests[0]["messages"][-1]["content"], "Покажи длинный ответ 🐾")
        path, = self.files()
        saved = fixture.messages(path)
        self.assertEqual([m["content"] for m in saved], ["Покажи длинный ответ 🐾", answer])

    def test_start_cancel_restores_full_screen_and_scroll(self):
        stream = self.stream()
        with frames_from_terminal() as captured:
            app = self.start("--no-session")
            app.key("scrollable question\r")
            self.completed_answer(stream, FIRST + "\n" + "filler\n" * 100 + LAST)
            self.expect(app, LAST)
            app.key("/start choose a workflow\r")
            self.expect(app, "1 Build now")
            self.assertIn("\x1b[?1049l", "".join(captured))
            app.key("0\r")
            self.expect(app, lambda s: "ZARYA" in s and "›" in s and LAST in s)
            self.page_until(app, PGUP, FIRST)
            self.page_until(app, PGDN, LAST)
            self.assertEqual(len(self.live_requests), 1)
            frames = "".join(captured)
            left = frames.index("\x1b[?1049l")
            self.assertIn("\x1b[?1049h", frames[left:])
            self.finish(app)

    def test_long_interview_leaves_screen_until_answer_and_returns(self):
        question = "QUESTION_731 " + "details " * 100
        choice = "CHOICE_TWO_732"
        ask, answer = self.stream(), self.stream()
        with frames_from_terminal() as captured:
            app = self.start("--no-session")
            app.resize(70, 12)
            app.key("/build choose an approach\r")
            self.opened(ask)
            ask.send(agent.call("ask-733", "ask_user", {"question": question,
                     "options": [{"label": "CHOICE_ONE_731"}, {"label": choice}]}))
            ask.finish()
            self.expect(app, "Choose a number")
            frames = "".join(captured)
            left = frames.rfind("\x1b[?1049l")
            self.assertGreaterEqual(left, 0, frames)
            self.assertIn("QUESTION_731", frames[left:])
            self.assertIn(choice, frames[left:])
            self.assertNotIn("\x1b[?1049h", frames[left:])
            app.key("2\r")
            self.completed_answer(answer, "chosen-answer-734")
            self.expect(app, "chosen-answer-734")
            self.assertIn("\x1b[?1049h", "".join(captured)[left:])
            self.assertEqual(self.live_requests[-1]["messages"][-1]["content"],
                             "The user chose: " + choice)
            self.finish(app)

    def test_resume_picker_restores_session_and_screen(self):
        stream = self.stream()
        with frames_from_terminal() as captured:
            app = self.start()
            app.key("picker question-741\r")
            self.completed_answer(stream, "picker answer-742")
            self.expect(app, "picker answer-742")
            app.key("/new\r")
            self.expect(app, lambda s: "›" in s and "picker answer-742" not in s)
            app.key("/resume\r")
            self.expect(app, "Resume a conversation by number")
            left = "".join(captured).rfind("\x1b[?1049l")
            self.assertGreaterEqual(left, 0)
            app.key("1\r")
            self.expect(app, lambda s: "picker answer-742" in s and "›" in s)
            self.assertIn("\x1b[?1049h", "".join(captured)[left:])
            self.assertEqual(len(self.live_requests), 1)
            self.finish(app)

    def test_explicit_zero_keeps_line_terminal(self):
        self.env["ZARYA_TUI"] = "0"
        stream = self.stream()
        with frames_from_terminal() as captured:
            app = self.terminal("--no-session")
            self.expect(app, "in memory")
            app.key("line-mode-751\r")
            self.completed_answer(stream, "line-answer-752")
            self.expect(app, "line-answer-752")
            self.finish(app)
        self.assertNotIn("\x1b[?1049h", "".join(captured))
        self.assertNotIn("\x1b[?1049l", "".join(captured))

    def test_ctrl_page_jumps_between_questions_and_back_to_tail(self):
        first, second = self.stream(), self.stream()
        app = self.start()
        for stream, marker in ((first, "first-896"), (second, "second-897")):
            app.key("question-" + marker + "\r")
            self.completed_answer(stream, ("filler line\n" * 100) + "tail-" + marker)
            self.expect(app, "tail-" + marker)
            self.assertNotIn("question-" + marker, app.screen())
        for key, marker in (("\x1b[5;5~", "question-second-897"),
                            ("\x1b[5;5~", "question-first-896"),
                            ("\x1b[6;5~", "question-second-897"),
                            ("\x1b[6;5~", "tail-second-897")):
            app.key(key)
            self.expect(app, marker)
        self.assertEqual(len(self.live_requests), 2)
        self.finish(app)

    def test_resume_restores_safe_tool_cards_without_private_data(self):
        tool, answer, private = self.stream(), self.stream(), self.stream()
        name = "resume-argument-8451.txt"
        payload = "resume-tool-result-secret-8452"
        call_id = "resume-call-id-secret-8453"
        question = "public-resume-question-8454"
        result = "public-resume-answer-8455"
        (self.work / name).write_text(payload, encoding="utf-8")

        app = self.start()
        app.key(question + "\r")
        self.opened(tool)
        tool.send(agent.call(call_id, "read", {"path": name}))
        tool.finish()
        self.completed_answer(answer, result)
        self.expect(app, result)
        path, = self.files()
        rows = fixture.messages(path)
        self.assertTrue(any(m.get("role") == "tool" and payload in m.get("content", "") for m in rows))
        self.assertIn(name, path.read_text(encoding="utf-8"))
        self.assertIn(wire.HIDDEN, path.read_text(encoding="utf-8"))

        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key(PRIVATE_Q + "\r")
        self.completed_answer(private, PRIVATE_A)
        self.expect(app, PRIVATE_A)
        app.key("/back\r")
        self.expect(app, lambda screen: "PRIVATE" not in screen and "›" in screen)
        app.key("/new\r")
        self.expect(app, lambda screen: question not in screen and "›" in screen)
        before = len(self.live_requests)
        with frames_from_terminal() as captured:
            app.key(f"/resume {path.name}\r")
            self.expect(app, result)
            self.expect(app, "Tool")
            self.expect(app, "read")
            rendered = "".join(captured) + app.screen()
            for secret in (name, payload, call_id, wire.HIDDEN, PRIVATE_Q, PRIVATE_A):
                self.assertNotIn(secret, rendered)
            self.assertEqual(len(self.live_requests), before)
        self.finish(app)
        self.assertNotIn(PRIVATE_Q.encode(), path.read_bytes())
        self.assertNotIn(PRIVATE_A.encode(), path.read_bytes())

    def test_private_back_clears_screen_and_never_enters_project_history(self):
        public, private, after = self.stream(), self.stream(), self.stream()
        app = self.start()
        app.key("public-before-721\r")
        self.completed_answer(public, "public-before-answer-722")
        self.expect(app, "public-before-answer-722")
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key(PRIVATE_Q + "\r")
        self.completed_answer(private, PRIVATE_A)
        self.expect(app, PRIVATE_A)
        app.key("/back\r")
        self.expect(app, lambda screen: "ZARYA" in screen and "PRIVATE" not in screen and PRIVATE_A not in screen)
        app.key("public-after-723\r")
        self.completed_answer(after, "public-after-answer-724")
        self.expect(app, "public-after-answer-724")
        app.key(PGUP + "sync-after-private")
        self.expect(app, "sync-after-private")
        self.assertNotIn(PRIVATE_Q, app.screen())
        self.assertNotIn(PRIVATE_A, app.screen())
        app.key("\x1b")  # Clear the synchronization draft.
        self.expect(app, lambda screen: "sync-after-private" not in screen and "›" in screen)
        self.page_until(app, PGUP, "public-before-answer-722")
        self.assertNotIn(PRIVATE_Q, app.screen())
        self.assertNotIn(PRIVATE_A, app.screen())
        self.finish(app)
        self.assertNotIn(PRIVATE_Q, json.dumps(self.live_requests[-1], ensure_ascii=False))
        self.assertNotIn(PRIVATE_A, json.dumps(self.live_requests[-1], ensure_ascii=False))
        for path in self.files():
            self.assertNotIn(PRIVATE_Q.encode(), path.read_bytes())
            self.assertNotIn(PRIVATE_A.encode(), path.read_bytes())

    def test_private_clear_drops_answer_from_ui_and_next_request(self):
        first, second = self.stream(), self.stream()
        app = self.start("--private")
        self.expect(app, "PRIVATE")
        app.key(PRIVATE_Q + "\r")
        self.completed_answer(first, PRIVATE_A)
        self.expect(app, PRIVATE_A)
        app.key("/clear\r")
        self.expect(app, lambda screen: "›" in screen and PRIVATE_A not in screen and PRIVATE_Q not in screen)
        app.key("fresh-after-clear-725\r")
        self.completed_answer(second, "fresh-private-answer-726")
        self.expect(app, "fresh-private-answer-726")
        app.key(PGUP + "sync-after-clear")
        self.expect(app, "sync-after-clear")
        self.assertNotIn(PRIVATE_Q, app.screen())
        self.assertNotIn(PRIVATE_A, app.screen())
        app.key("\x1b")
        self.expect(app, lambda screen: "sync-after-clear" not in screen and "›" in screen)
        self.finish(app)
        body = json.dumps(self.live_requests[-1], ensure_ascii=False)
        self.assertNotIn(PRIVATE_Q, body)
        self.assertNotIn(PRIVATE_A, body)
        self.assertFalse(self.files())

    def test_escape_cancels_generation_and_ctrl_c_exits(self):
        interrupted, after = self.stream(), self.stream()
        with frames_from_terminal() as captured:
            app = self.start()
            app.key("draft-cleared-by-esc")
            self.expect(app, "draft-cleared-by-esc")
            app.key("\x1b")
            self.expect(app, lambda screen: "draft-cleared-by-esc" not in screen and "›" in screen)
            self.assertEqual(self.live_requests, [])
            app.key("cancel-this-generation-727\r")
            self.opened(interrupted)
            interrupted.send(wire.event({"content": "private-partial-728"}))
            app.key("\x1b")
            self.expect(app, "cancelled")
            interrupted.finish()
            self.assertTrue(app.alive(), app.screen())
            app.key("fresh-after-cancel-729\r")
            self.completed_answer(after, "after-cancel-730")
            self.expect(app, "after-cancel-730")
            app.key("draft-never-sent")
            self.expect(app, "draft-never-sent")
            app.key("\x03")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertIn("\x1b[?1049l", "".join(captured))
        self.assertNotIn("draft-never-sent", json.dumps(self.live_requests, ensure_ascii=False))
        self.assertNotIn("private-partial-728", json.dumps(self.live_requests[-1], ensure_ascii=False))

    def test_markdown_reflows_without_changing_the_saved_message(self):
        source = ("# Heading-731\n\n**Strong-732** and [label-733](https://hidden.invalid/734)\n\n"
                  "```c\nint sample = 42;\n```")
        stream = self.stream()
        app = self.start()
        app.key("show a code sample\r")
        self.completed_answer(stream, source)
        for width in [None, 55, 91]:
            if width:
                app.resize(width, 22)
            self.expect(app, lambda s: "int sample = 42;" in s and "label-733" in s and "›" in s)
            screen = app.screen()
            self.assertIn("Heading-731", screen)
            self.assertIn("Strong-732", screen)
            for raw in ["# Heading-731", "**Strong", "hidden.invalid", "```"]:
                self.assertNotIn(raw, screen)
        self.finish(app)
        self.assertEqual(len(self.live_requests), 1)
        path, = self.files()
        self.assertEqual(fixture.messages(path)[-1]["content"], source)

    def test_untrusted_answer_cannot_inject_terminal_sequences(self):
        stream = self.stream()
        hostile = "safe-before-731\x1b]0;INJECTED_TITLE_732\x07safe-after-733\x1b[38;2;1;2;3m"
        with frames_from_terminal() as captured:
            app = self.start("--no-session")
            app.key("render data\r")
            self.completed_answer(stream, hostile)
            self.expect(app, "safe-after-733")
            self.finish(app)
        raw = "".join(captured)
        self.assertNotIn("\x1b]0;INJECTED_TITLE_732\x07", raw)
        self.assertNotIn("\x1b[38;2;1;2;3m", raw)

    def test_reader_theme_resize_and_draft_survive_redraw(self):
        (self.work / "screen.md").write_text("# Document 1102\n\nReader text here", encoding="utf8")
        first, second = self.stream(), self.stream()
        app = self.start("--no-session")
        app.key("initial-1101\r")
        self.completed_answer(first, "kept-on-resize-1102")
        self.expect(app, "kept-on-resize-1102")
        app.key("/reader screen.md\r")
        self.expect(app, "Markdown  /  screen.md")
        app.key("q")
        self.expect(app, lambda s: "kept-on-resize-1102" in s and "›" in s)
        app.key("/theme dawn\r")
        self.expect(app, "Theme dawn")
        app.key("editing-1103")
        self.expect(app, "editing-1103")
        app.resize(60, 15)
        self.expect(app, lambda s: "editing-1103" in s and "kept-on-resize-1102" in s)
        app.resize(130, 40)
        self.expect(app, lambda s: "editing-1103" in s and "kept-on-resize-1102" in s)
        app.key("\r")
        self.completed_answer(second, "received-1104")
        self.expect(app, "received-1104")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "editing-1103")
        self.finish(app)

    @staticmethod
    def capture_title_colors():
        import console
        inks = set()
        feed = console.Grid.feed

        def record(grid, data):
            feed(grid, data)
            for ch, fg, bg, _ in grid.g[0]:
                if ch == "Z" and fg:
                    inks.add((fg, bg))
                    break

        return inks, patch.object(console.Grid, "feed", record)

    def test_theme_wave_shows_intermediate_colors_and_keeps_the_first_key(self):
        self.env.update(ZARYA_THEME="green", ZARYA_MOTION="1")
        inks, capture = self.capture_title_colors()
        stream = self.stream()
        with capture:
            app = self.start("--no-session")
            app.key("/theme amber\r")
            self.expect(app, "Theme amber")
            self.assertTrue(app.until(lambda s: len(inks) >= 3, 3), (inks, app.screen()))
            app.key("Живой ввод 🐾\r")
            self.completed_answer(stream, "answer-after-wave-1137")
            self.expect(app, "answer-after-wave-1137")
            self.assertEqual(len(self.live_requests), 1)
            self.assertEqual(self.live_requests[0]["messages"][-1]["content"], "Живой ввод 🐾")
            self.finish(app)

    def test_motion_disabled_switches_the_title_directly(self):
        self.env.update(ZARYA_THEME="green", ZARYA_MOTION="0")
        inks, capture = self.capture_title_colors()
        with capture:
            app = self.start("--no-session")
            app.key("/theme amber\r")
            self.expect(app, "Theme amber")
            app.key("saved-draft-1138")
            self.expect(app, "saved-draft-1138")
            self.assertEqual(len(inks), 2, inks)
            app.key("\x03")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertEqual(self.requests, [])

    def test_private_wave_does_not_swallow_ctrl_c(self):
        self.env["ZARYA_MOTION"] = "1"
        app = self.start("--private")
        app.key("/theme amber\r")
        self.expect(app, "Theme amber")
        app.key("\x03")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_visible_tool_status_never_replays_the_arguments_or_result(self):
        (self.work / "hidden-name-1105.txt").write_text("hidden-result-1106", encoding="utf8")
        first, second = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("inspect one file\r")
        self.opened(first)
        first.send(agent.call("read-1107", "read", {"path": "hidden-name-1105.txt"}))
        first.finish()
        self.completed_answer(second, "tool-finished-1108")
        self.expect(app, "tool-finished-1108")
        self.expect(app, "[1] read  done")
        self.assertNotIn("hidden-name-1105", app.screen())
        self.assertNotIn("hidden-result-1106", app.screen())
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "hidden-result-1106")
        self.finish(app)

    def test_intent_cannot_commit_a_write_before_approval(self):
        proposal, update, answer = self.stream(), self.stream(), self.stream()
        target = self.work / "handshake.txt"
        app = self.start()
        app.key("/intent Create one file\r")
        self.completed_answer(proposal, "I will create one file")
        self.expect(app, "Intent   /approve")
        self.assertFalse(target.exists())
        self.assertEqual(len(self.live_requests), 1)
        app.key("/approve\r")
        self.opened(update)
        update.send(agent.call("write-1109", "write", {"path": target.name, "content": "verified"}))
        update.finish()
        self.completed_answer(answer, "approved-result-1110")
        self.expect(app, "approved-result-1110")
        self.assertEqual(target.read_text(), "verified")
        self.assertIn("I will create one file", app.screen())
        self.finish(app)

    def test_redirected_modes_do_not_enter_full_screen(self):
        first, second, third = self.stream(), self.stream(), self.stream()
        # The loopback fixture waits for explicit stream release, so release
        # complete answers before starting the synchronous pipe clients.
        for stream, text in ((first, "pipe-one"), (second, "pipe-two"), (third, "pipe-three")):
            stream.queue.put((wire.answer(text), threading.Event()))
            stream.finish()
        out, err = wire.Chat.client(self, "--read-only", "--no-session", "-p", "-", stdin="one")
        self.assertEqual(out.splitlines(), ["pipe-one"])
        self.assertNotIn("\x1b[?1049", out + err)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="two\nthree\n/exit\n")
        self.assertEqual(out.splitlines(), ["pipe-two", "pipe-three"])
        self.assertNotIn("\x1b[?1049", out + err)
        self.assertEqual([body["messages"][-1]["content"] for body in self.live_requests], ["one", "two", "three"])


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeTui.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
