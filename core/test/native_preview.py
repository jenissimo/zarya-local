# SPDX-License-Identifier: Apache-2.0
"""Check full-screen previews while loopback SSE responses are still open.

    python -B -X utf8 core/test/native_preview.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_live as live
import native_scenes as scenes
import native_tui as tui


class Preview(unittest.TestCase):
    terminal = tui.NativeTui.terminal
    expect = tui.NativeTui.expect
    finish = tui.NativeTui.finish
    files = tui.NativeTui.files
    stream = tui.NativeTui.stream
    opened = tui.NativeTui.opened
    completed_answer = tui.NativeTui.completed_answer
    release_streams = tui.NativeTui.release_streams
    start = tui.NativeTui.start
    tearDown = tui.NativeTui.tearDown
    session_bytes = live.Live.session_bytes

    def setUp(self):
        live.Live.setUp(self)
        self.env.update(ZARYA_TUI="1", ZARYA_MOTION="0")

    def test_held_answer_survives_scene_then_commits_once(self):
        self.env.pop("ZARYA_MOTION", None)
        stream = self.stream()
        prefix = "Ответ-8101"
        middle = " уже виден"
        final = prefix + middle + " целиком"
        with tui.frames_from_terminal() as frames:
            app = self.start()
            app.key("Show the answer in stages\r")
            self.opened(stream)
            stream.send(wire.event({"reasoning_content": live.SECRET}))
            self.expect(app, "Thinking")
            stream.send(wire.event({"content": prefix}))
            self.expect(app, lambda s: prefix in s and "Esc stop" in s)
            app.key(scenes.F8)
            self.expect(app, scenes.ORBIT)
            stream.send(wire.event({"content": middle}))
            app.key(scenes.ESC)
            self.expect(app, lambda s: prefix + middle in s and scenes.ORBIT not in s)
            self.assertNotIn(prefix.encode(), self.session_bytes())
            stream.send(wire.event({"content": " целиком"}) + wire.STOP + wire.DONE)
            stream.finish()
            self.expect(app, lambda s: final in s and "Esc stop" not in s and "›" in s)
            self.assertEqual(app.screen().count(prefix), 1)
            self.finish(app)
        self.assertNotIn(live.SECRET, "".join(frames))
        path, = self.files()
        answers = [m["content"] for m in fixture.messages(path) if m["role"] == "assistant"]
        self.assertEqual(answers, [final])

    def test_open_thoughts_and_answer_are_safe_and_discarded_on_escape(self):
        pending, follow = self.stream(), self.stream()
        title = "\x1b]0;UNTRUSTED-8102\x07"
        color = "\x1b[38;2;1;2;3m"
        with tui.frames_from_terminal() as frames:
            app = self.start()
            app.key("/thoughts open\r")
            self.expect(app, "Thoughts stay open")
            app.key("Cancel the draft\r")
            self.opened(pending)
            pending.send(wire.event({"reasoning_content": title + live.SECRET}))
            self.expect(app, live.SECRET)
            pending.send(wire.event({"content": color + live.PARTIAL}))
            self.expect(app, live.PARTIAL)
            app.key(scenes.ESC)
            self.expect(app, "cancelled")
            pending.finish()
            for marker in (live.SECRET, live.PARTIAL):
                self.assertNotIn(marker, app.screen())
            app.key("Start fresh\r")
            self.completed_answer(follow, "fresh-answer-8103")
            self.expect(app, "fresh-answer-8103")
            self.finish(app)
        raw = "".join(frames)
        self.assertNotIn(title, raw)
        self.assertNotIn(color, raw)
        self.assertEqual(len(self.live_requests), 2)
        for marker in (live.SECRET, live.PARTIAL):
            self.assertNotIn(marker, str(self.live_requests[-1]["messages"]))
            self.assertNotIn(marker.encode(), self.session_bytes())

    def test_open_thoughts_never_show_tool_arguments(self):
        pending = self.stream()
        with tui.frames_from_terminal() as frames:
            app = self.start()
            app.key("/thoughts open\r")
            self.expect(app, "Thoughts stay open")
            app.key("Inspect a file\r")
            self.opened(pending)
            call = agent.function(0, "read-8104", "read", json.dumps({"path": live.ARGUMENT}))
            pending.send(wire.event({"tool_calls": [call]}))
            self.expect(app, "Writing")
            app.key(scenes.ESC)
            self.expect(app, "cancelled")
            pending.finish()
            self.finish(app)
        self.assertNotIn(live.ARGUMENT, "".join(frames))
        self.assertNotIn(live.ARGUMENT.encode(), self.session_bytes())

    def test_preview_keeps_unsent_edit_and_recovers_on_resize(self):
        stream = self.stream()
        app = self.start("--no-session")
        app.key("Answer while I type\r")
        self.opened(stream)
        stream.send(wire.event({"content": "first-8105"}))
        self.expect(app, "first-8105")
        draft = "unsent-8106"
        app.key(draft)
        self.expect(app, draft)
        app.resize(83, 26)
        self.expect(app, lambda s: draft in s and "first-8105" not in s)
        stream.send(wire.event({"content": " and 猫-8107"}))
        app.resize(120, 44)
        self.expect(app, lambda s: "first-8105 and 猫-8107" in s and draft in s)
        stream.send(wire.STOP + wire.DONE)
        stream.finish()
        self.expect(app, lambda s: "first-8105 and 猫-8107" in s and draft in s and "›" in s)
        app.key("\x1b")
        self.expect(app, lambda s: draft not in s)
        self.finish(app)
        self.assertFalse(self.files())

    def test_disconnected_preview_does_not_enter_journal(self):
        stream = self.stream()
        app = self.start()
        app.key("Disconnect before done\r")
        self.opened(stream)
        stream.send(wire.event({"content": live.PARTIAL}))
        self.expect(app, live.PARTIAL)
        stream.finish()
        self.assertTrue(app.ended(5000), app.screen())
        self.assertNotIn(live.PARTIAL.encode(), self.session_bytes())

    def test_private_partial_text_never_enters_terminal(self):
        pending = self.stream()
        with tui.frames_from_terminal() as frames:
            app = self.start("--private")
            app.key("Private test\r")
            self.opened(pending)
            pending.send(wire.event({"content": live.PARTIAL, "reasoning_content": live.SECRET}))
            self.expect(app, "Answering")
            app.key(scenes.ESC)
            self.expect(app, "cancelled")
            pending.finish()
            self.finish(app)
        for marker in (live.PARTIAL, live.SECRET):
            self.assertNotIn(marker, "".join(frames))
        self.assertFalse(self.files())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Preview.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
