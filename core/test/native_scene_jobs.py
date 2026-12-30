# SPDX-License-Identifier: Apache-2.0
"""Scene focus during sandbox commands and background-job waits on Windows.

Set ZARYA_BASH to a PSEC-capable Git for Windows bash.exe, then run:
    python -B -X utf8 core/test/native_scene_jobs.py path/to/zarya.exe

The model is a loopback fixture and the project is disposable. Shell commands
run under the real sandbox; no external service or model is contacted.
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_interrupt as interrupt
import native_scenes as scenes


class SceneJobs(unittest.TestCase):
    setUp = interrupt.Interrupt.setUp
    tearDown = interrupt.Interrupt.tearDown
    terminal = interrupt.Interrupt.terminal
    expect = interrupt.Interrupt.expect
    finish = interrupt.Interrupt.finish
    files = interrupt.Interrupt.files
    assert_ready = interrupt.Interrupt.assert_ready

    def command(self, delay=20):
        return ("(/usr/bin/printf ready > build/ready; /usr/bin/sleep " + str(delay) +
                "; /usr/bin/printf late > build/descendant-late) < witness.txt & wait")

    def start_task(self):
        app = self.terminal("--sandbox", "--allow-output", "build")
        self.expect(app, "local history")
        self.expect(app, "›")
        app.key("/build run scene fixture\r")
        return app

    def wait_prompt_after(self, app, marker):
        self.assertTrue(app.until(lambda s: marker in s and "›" in s.rsplit(marker, 1)[-1], 8), app.screen())

    def test_lead_update_survives_scene_and_blocks_later_command(self):
        command = ("(/usr/bin/printf ready > build/ready; /usr/bin/sleep 3; "
                   "/usr/bin/printf completed > build/finished) < witness.txt & wait")
        calls = [agent.function(0, "running", "bash", json.dumps({
                    "command": command, "output": "build", "timeout": 15})),
                 agent.function(1, "obsolete", "bash", json.dumps({
                    "command": "/usr/bin/printf stale > build/second-ran", "output": "build", "timeout": 5}))]
        self.responses.append(wire.http(wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE))
        self.responses.append(wire.http(wire.answer("Finished after operator correction")))
        app = self.start_task()
        self.assert_ready(app)
        self.expect(app, "Running bash")
        app.key("Run one")
        self.expect(app, "Steer")
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("gallery text" + scenes.ESC)
        self.expect(app, "Run one")
        app.key(" only\r")
        self.expect(app, "Queued 1 for lead")
        self.assertTrue(app.until(lambda s: "Finished after operator correction" in s, 10), app.screen())
        self.assertEqual((self.work / "build/finished").read_bytes(), b"completed")
        self.assertFalse(self.second.exists())
        self.assertEqual(len(self.requests), 2)
        first, second, update = self.requests[-1][2]["messages"][-3:]
        self.assertEqual((first["tool_call_id"], second["tool_call_id"]), ("running", "obsolete"))
        self.assertIn("operator supplied a correction", second["content"])
        self.assertEqual(update, {"role": "user", "content": "Run one only"})
        self.finish(app)

    def test_update_during_job_wait_keeps_job_result_before_the_update(self):
        self.env.update(ZARYA_QUIET="0.15", ZARYA_PATIENCE="0.25")
        self.responses = changes.Replies()
        self.responses.append(wire.http(agent.call("start", "bash", {
            "command": self.command(3), "output": "build", "timeout": 15})))
        self.responses.append(wire.http(agent.call("wait", "job", {
            "action": "wait", "id": 1, "seconds": 10})))
        self.responses.append(wire.http(wire.answer("Continued after job")))
        app = self.start_task()
        self.assert_ready(app)
        self.assertTrue(app.until(lambda s: "Job 1" in s and "Esc stop" in s, 8), app.screen())
        app.key("Use the result\r")
        self.expect(app, "Queued 1 for lead")
        self.assertTrue(app.until(lambda s: "Continued after job" in s, 10), app.screen())
        self.assertEqual(len(self.requests), 3)
        result, update = self.requests[-1][2]["messages"][-2:]
        self.assertEqual(result["tool_call_id"], "wait")
        self.assertEqual(update, {"role": "user", "content": "Use the result"})
        self.assertEqual(self.late.read_bytes(), b"late")
        self.finish(app)

    def test_escape_closes_scene_before_cancelling_foreground_command(self):
        calls = [agent.function(0, "scene-bash", "bash", json.dumps({
            "command": self.command(), "output": "build", "timeout": 30})),
            agent.function(1, "scene-later", "bash", json.dumps({
                "command": "/usr/bin/printf ran > build/second-ran", "output": "build", "timeout": 10}))]
        self.responses.append(wire.http(wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE))
        app = self.start_task()
        self.assertTrue(app.until(lambda s: "Running bash" in s and "Esc stop" in s, 10), app.screen())
        self.assert_ready(app)
        self.assertFalse(interrupt.exclusive_read(self.witness))
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\t")
        self.expect(app, scenes.HIGHWAY)
        app.key(scenes.ESC)
        self.assertTrue(app.until(lambda s: "zarya ·" not in s and "Esc stop" in s, 8), app.screen())
        self.assertFalse(interrupt.exclusive_read(self.witness), "closing the scene cancelled the command")
        self.assertEqual(len(self.requests), 1)
        app.key(scenes.ESC)
        self.wait_prompt_after(app, "Command cancelled")
        self.assertTrue(interrupt.exclusive_read(self.witness), "sandbox descendant survived cancellation")
        self.assertFalse(self.late.exists())
        self.assertFalse(self.second.exists())
        self.assertEqual(len(self.requests), 1)
        self.finish(app)

    def test_ctrl_c_inside_scene_cancels_background_job_wait(self):
        self.env.update(ZARYA_QUIET="0.15", ZARYA_PATIENCE="0.25")
        self.responses = changes.Replies()
        self.responses.append(wire.http(agent.call("scene-bg", "bash", {
            "command": self.command(), "output": "build", "timeout": 30})))
        self.responses.append(wire.http(agent.call("scene-wait", "job", {
            "action": "wait", "id": 1, "seconds": 20})))
        app = self.start_task()
        self.assert_ready(app)
        self.assertTrue(app.until(lambda s: "Job 1" in s and "Esc stop" in s, 12), app.screen())
        self.assertFalse(interrupt.exclusive_read(self.witness))
        self.assertEqual(len(self.requests), 2)
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\x03")
        self.wait_prompt_after(app, "Command cancelled")
        self.assertNotIn("zarya ·", app.screen())
        self.assertTrue(interrupt.exclusive_read(self.witness), "job descendant survived Ctrl+C")
        self.assertFalse(self.late.exists())
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_natural_completion_restores_keyboard_focus(self):
        command = ("(/usr/bin/printf ready > build/ready; /usr/bin/sleep 3; "
                   "/usr/bin/printf SCENE_JOB_DONE) < witness.txt & wait")
        self.responses.append(wire.http(agent.call("scene-natural", "bash", {
            "command": command, "output": "build", "timeout": 15})))
        self.responses.append(wire.http(wire.answer("Scene task completed normally")))
        self.responses.append(wire.http(wire.answer("Keyboard focus restored")))
        app = self.start_task()
        self.assert_ready(app)
        self.assertFalse(interrupt.exclusive_read(self.witness))
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        self.assertTrue(app.until(lambda s: "Scene task completed normally" in s and
                                  "zarya ·" not in s and "›" in s, 12), app.screen())
        self.assertTrue(interrupt.exclusive_read(self.witness))
        app.key("A fresh task after the scene\r")
        self.expect(app, "Keyboard focus restored")
        self.assertEqual(len(self.requests), 3)
        users = [m.get("content") for m in self.requests[-1][2]["messages"] if m.get("role") == "user"]
        self.assertIn("A fresh task after the scene", users)
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    SceneJobs.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
