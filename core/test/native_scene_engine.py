# SPDX-License-Identifier: Apache-2.0
"""Exercise F8 while a disposable managed QEngine fixture is starting.

    python -B -X utf8 core/test/native_scene_engine.py path/to/zarya.exe

Uses a hidden Windows ConPTY and the local fake engine; no model or GPU.
"""
import os
from pathlib import Path
import sys
import unittest

import native_engine as engine
import native_engine_stop as loading
import native_scenes as scenes
import native_terminal as tty


class SceneEngine(unittest.TestCase):
    setUp = loading.EngineStop.setUp
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = engine.Managed.finish
    records = engine.Managed.records
    starts = engine.Managed.starts
    gone = engine.Managed.gone
    client = engine.Managed.client
    release_health = loading.EngineStop.release_health
    wait_file = loading.EngineStop.wait_file
    cancelled = loading.EngineStop.cancelled
    start = loading.EngineStop.start
    exit_app = loading.EngineStop.exit_app

    def wait_loading(self, app, question):
        self.slow.touch()
        app.key(question + "\r")
        self.expect(app, "Loading QEngine")
        self.expect(app, "Esc stop")
        self.wait_file(self.waiting, app)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(self.records("post"))

    def test_scene_switch_escape_and_finish_loading(self):
        self.env["ZARYA_TUI"] = "1"
        app = self.start()
        self.wait_loading(app, "Load the fixture with scene open")
        child, = self.starts()
        self.assertIsNone(child["private_owner"])
        app.key(scenes.F7)
        self.expect(app, "LOADING THE MODEL")
        app.key(scenes.ESC)
        self.expect(app, lambda screen: "Esc stop" in screen and "LOADING THE MODEL" not in screen)
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\t")
        self.expect(app, scenes.HIGHWAY)
        app.key("\r")
        self.expect(app, "SCENES")
        app.key(scenes.ESC)
        self.expect(app, scenes.HIGHWAY)
        app.key(scenes.ESC)
        self.expect(app, lambda screen: "Esc stop" in screen and "zarya ·" not in screen)
        self.assertTrue(engine.running(child["pid"]))
        self.assertFalse(self.records("post"))
        self.release_health()
        self.assertTrue(app.until("fixture-answer", 15), app.screen())
        self.assertEqual(len(self.records("post")), 1)
        self.assertTrue(engine.running(child["pid"]))
        self.exit_app(app)

    def test_ctrl_c_in_scene_cancels_loading_without_dispatch(self):
        app = self.start()
        self.wait_loading(app, "Cancel while viewing the startup scene")
        child, = self.starts()
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\x03")
        self.cancelled(app)
        self.gone(child)
        self.assertFalse(self.records("post"))
        self.release_health()
        self.waiting.unlink(missing_ok=True)
        app.key("New independent question\r")
        self.assertTrue(app.until("fixture-answer", 15), app.screen())
        self.assertEqual(len(self.starts()), 2)
        posts = self.records("post")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["messages"], 2)
        self.exit_app(app)

    def test_overlay_is_closed_when_engine_becomes_ready(self):
        app = self.start()
        self.wait_loading(app, "Finish loading while viewing scene")
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        self.release_health()
        self.assertTrue(app.until(lambda s: "fixture-answer" in s and "zarya ·" not in s, 15), app.screen())
        self.assertNotIn("QEngine loading cancelled", app.screen())
        self.assertEqual(len(self.records("post")), 1)
        self.exit_app(app)

    def test_private_startup_never_opens_project_scene(self):
        app = self.start(private=True)
        self.wait_loading(app, "private startup fixture")
        child, = self.starts()
        self.assertIsNotNone(child["private_owner"])
        app.key(scenes.F8)
        self.assertFalse(app.until(scenes.ORBIT, 0.4), app.screen())
        self.assertTrue(engine.running(child["pid"]))
        self.assertFalse(self.records("post"))
        app.key(scenes.ESC)
        self.cancelled(app)
        self.gone(child)
        self.assertFalse(self.records("post"))
        self.release_health()
        self.exit_app(app)
        self.assertFalse(list(self.home.rglob("*.jsonl")))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    SceneEngine.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
