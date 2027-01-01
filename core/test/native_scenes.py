# SPDX-License-Identifier: Apache-2.0
"""Exercise native scene focus and cancellation in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_scenes.py path/to/zarya.exe

A loopback SSE fixture holds the model response. No model or external network
is used, and all projects and session files are temporary.
"""
import json
import os
from pathlib import Path
import sys
import threading
import unittest

import blood_chat as wire
import native_agent as agent
import native_live as live

F7 = "\x1b[18~"
F8 = "\x1b[19~"
RAIN = "WAITING FOR A TASK"
ESC = "\x1b"
DOWN = "\x1b[B"
BACKTAB = "\x1b[Z"
ORBIT = "zarya · orbit"
HIGHWAY = "zarya · highway"
TRAIN = "zarya · train"


class Scenes(unittest.TestCase):
    setUp = live.Live.setUp
    tearDown = live.Live.tearDown
    terminal = live.Live.terminal
    expect = live.Live.expect
    finish = live.Live.finish
    files = live.Live.files
    stream = live.Live.stream
    opened = live.Live.opened
    start = live.Live.start
    completed_answer = live.Live.completed_answer
    session_bytes = live.Live.session_bytes
    release_streams = live.Live.release_streams

    def test_idle_draft_gallery_navigation_and_orbit_command(self):
        self.env["ZARYA_TUI"] = "1"
        plan = self.stream()
        app = self.start()
        self.expect(app, "›")
        draft = "Scene draft 猫 741"
        app.key(draft)
        self.expect(app, draft)
        app.key(F8)
        self.expect(app, ORBIT)
        self.assertEqual(len(self.live_requests), 0)
        app.key("\t")
        self.expect(app, HIGHWAY)
        app.key("\t")
        self.expect(app, TRAIN)
        app.key(BACKTAB)
        self.expect(app, HIGHWAY)
        app.key("\r")
        self.expect(app, "SCENES")
        self.expect(app, "Neon highway")
        app.key(DOWN)
        self.expect(app, "Window seat")
        app.key(ESC)
        self.expect(app, HIGHWAY)  # Escape leaves the gallery, not the scene.
        app.key(ESC)
        self.expect(app, lambda screen: draft in screen and "zarya ·" not in screen)
        self.assertEqual(len(self.live_requests), 0)
        app.key("!\r")
        self.completed_answer(plan, "Scene draft received")
        self.expect(app, "Scene draft received")
        users = [m["content"] for m in self.live_requests[-1]["messages"] if m["role"] == "user"]
        self.assertEqual(users[-1], draft + "!")
        app.key("/orbit\r")
        self.expect(app, ORBIT)
        self.assertEqual(len(self.live_requests), 1, "/orbit must be local")
        app.key(ESC)
        self.expect(app, lambda screen: "zarya ·" not in screen and "›" in screen)
        self.finish(app)

    def test_matrix_command_and_f7_keep_unsent_editor_input(self):
        self.env["ZARYA_TUI"] = "1"
        pending = self.stream()
        app = self.start()
        app.key("/matrix\r")
        self.expect(app, RAIN)
        app.key("x")
        self.expect(app, lambda screen: RAIN not in screen and "›" in screen)
        app.key("Draft before rain")
        self.expect(app, "Draft before rain")
        app.key(F7)
        self.expect(app, RAIN)
        app.key(ESC)
        self.expect(app, lambda screen: RAIN not in screen and "Draft before rain" in screen)
        self.assertFalse(self.live_requests)
        app.key("!\r")
        self.completed_answer(pending, "Draft sent")
        self.expect(app, "Draft sent")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "Draft before rain!")
        self.finish(app)

    def test_scene_escape_then_generation_escape_never_runs_pending_tool(self):
        pending, follow = self.stream(), self.stream()
        app = self.start()
        app.key("Cancel a pending scene tool\r")
        self.opened(pending)
        self.expect(app, "Esc stop")
        pending.send(wire.event({"reasoning_content": "hidden scene reasoning", "zarya_tokens": 4}))
        self.expect(app, "Thinking")
        app.key(F8)
        self.expect(app, ORBIT)
        app.key("\t")
        self.expect(app, HIGHWAY)
        app.key(ESC)
        self.expect(app, lambda screen: "zarya ·" not in screen and "Esc stop" in screen)
        self.assertEqual(len(self.live_requests), 1)
        self.assertTrue(app.alive())
        tool = agent.function(0, "scene-late-write", "write", json.dumps({
            "path": "scene-must-not-exist.txt", "content": "scene-private-argument"}))
        pending.send(wire.event({"tool_calls": [tool]}))
        self.expect(app, "Writing")
        app.key(ESC)
        self.expect(app, "Generation cancelled")
        # A late end-of-stream cannot commit the buffered tool call.
        pending.queue.put((agent.TOOL_END + wire.DONE, threading.Event()))
        pending.finish()
        app.key("Follow after scenes\r")
        self.completed_answer(follow, "Scene cancellation followed")
        self.expect(app, "Scene cancellation followed")
        self.assertEqual(len(self.live_requests), 2)
        self.assertFalse((self.work / "scene-must-not-exist.txt").exists())
        self.assertNotIn("scene-private-argument", str(self.live_requests[-1]["messages"]))
        self.finish(app)
        self.assertNotIn(b"scene-private-argument", self.session_bytes())

    def test_scene_closes_on_response_without_cancelling(self):
        plan = self.stream()
        app = self.start()
        app.key("Finish while scene is open\r")
        self.opened(plan)
        self.expect(app, "Esc stop")
        app.key(F8)
        self.expect(app, ORBIT)
        plan.send(wire.answer("Scene response completed"))
        plan.finish()
        self.expect(app, lambda screen: "Scene response completed" in screen and "zarya ·" not in screen)
        self.assertNotIn("Generation cancelled", app.screen())
        self.assertEqual(len(self.live_requests), 1)
        self.finish(app)

    def test_live_burst_and_resize_keep_focus_until_the_last_escape(self):
        self.env["ZARYA_TUI"] = "1"
        plan = self.stream()
        app = self.start()
        app.key("Burst input test\r")
        self.opened(plan)
        self.expect(app, "Esc stop")
        # ConPTY consumes a raw Esc immediately before the next CSI sequence
        # in one write. The Blood key test also covers a single Win32 batch.
        app.key(F8)
        self.expect(app, ORBIT)
        app.key(ESC)
        self.expect(app, lambda screen: "Esc stop" in screen and "zarya ·" not in screen)
        app.key(F8 + "\t")
        self.expect(app, HIGHWAY)
        app.resize(100, 28)
        app.key("\r")
        self.expect(app, "SCENES")
        app.key(ESC)
        self.expect(app, lambda screen: HIGHWAY in screen and "SCENES" not in screen)
        app.key(ESC)
        self.expect(app, lambda screen: "Esc stop" in screen and "zarya ·" not in screen)
        plan.send(wire.answer("Burst input done"))
        plan.finish()
        self.expect(app, "Burst input done")
        self.assertNotIn("Generation cancelled", app.screen())
        self.finish(app)

    def test_question_closes_scene_and_receives_the_next_key(self):
        self.ask_over_scene(F8, ORBIT)

    def test_question_closes_rain_and_receives_the_next_key(self):
        self.ask_over_scene(F7, "THINKING")

    def ask_over_scene(self, shortcut, title):
        pending, follow = self.stream(), self.stream()
        app = self.start()
        app.key("Ask an operator question\r")
        self.opened(pending)
        self.expect(app, "Esc stop")
        pending.send(wire.event({"reasoning_content": "working", "zarya_tokens": 4}))
        self.expect(app, "Thinking")
        app.key(shortcut)
        self.expect(app, title)
        question = agent.function(0, "scene-question", "ask_user", json.dumps({
            "question": "Which color should be used?", "options": ["red", "green"]}))
        pending.send(wire.event({"tool_calls": [question]}) + agent.TOOL_END + wire.DONE)
        pending.finish()
        self.expect(app, lambda screen: "Which color should be used?" in screen and title not in screen)
        app.key("2\r")
        self.completed_answer(follow, "Question received")
        self.expect(app, "Question received")
        tool_results = [m.get("content", "") for m in self.live_requests[-1]["messages"] if m["role"] == "tool"]
        self.assertTrue(any("The user chose: green" in text for text in tool_results), tool_results)
        self.finish(app)

    def test_calm_keeps_live_token_rate_and_stop_control(self):
        pending = self.stream()
        app = self.start()
        app.key("/fx calm\r")
        self.expect(app, "Effects: calm")
        app.key("Measure quiet progress\r")
        self.opened(pending)
        pending.send(wire.event({"reasoning_content": "hidden", "zarya_tokens": 7}))
        self.expect(app, "Thinking")
        threading.Event().wait(0.4)
        pending.send(wire.event({"reasoning_content": "more", "zarya_tokens": 37}))
        self.expect(app, "tok/s")
        app.key(F7)
        self.assertFalse(app.until("READING THE CONTEXT", 0.3), app.screen())
        self.expect(app, "Esc stop")
        app.key(ESC)
        self.expect(app, "Generation cancelled")
        pending.finish()
        self.finish(app)

    def test_motion_disabled_refuses_scene_and_preserves_draft(self):
        self.env["ZARYA_MOTION"] = "0"
        plan = self.stream()
        app = self.start()
        app.key("/orbit\r")
        self.expect(app, "Scenes disabled by ZARYA_MOTION=0.")
        app.key("Motion off draft")
        self.expect(app, "Motion off draft")
        app.key(F7)
        self.assertFalse(app.until(RAIN, 0.4), app.screen())
        app.key(F8)
        self.assertFalse(app.until(ORBIT, 0.4), app.screen())
        app.key("!\r")
        self.completed_answer(plan, "Motion off accepted")
        self.expect(app, "Motion off accepted")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "Motion off draft!")
        self.finish(app)

    def test_private_f8_cannot_open_project_scene_or_consume_draft(self):
        self.env["ZARYA_TUI"] = "1"
        plan = self.stream()
        app = self.start()
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key("Private scene draft")
        self.expect(app, "Private scene draft")
        app.key(F7)
        self.assertFalse(app.until(RAIN, 0.4), app.screen())
        app.key(F8)
        self.assertFalse(app.until(ORBIT, 0.4), app.screen())
        app.key("!\r")
        self.completed_answer(plan, "Private answer accepted")
        self.expect(app, "Private answer accepted")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "Private scene draft!")
        app.key("/back\r")
        self.expect(app, lambda screen: "ZARYA   " in screen and "PRIVATE" not in screen and "›" in screen)
        self.finish(app)
        self.assertNotIn(b"Private scene draft", self.session_bytes())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Scenes.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
