# SPDX-License-Identifier: Apache-2.0
"""Cancel managed QEngine initialization in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_engine_stop.py path/to/zarya.exe

Reuses native_engine's temporary fake installation, venv and ephemeral loopback
port. Its copied fixture alone is changed to hold /health open behind a local
file gate. No production installation, model weights or external network is used.
"""
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

import native_engine as engine
import native_terminal as tty


class EngineStop(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    # Managed.setUp registers self.finish as fixture cleanup, not terminal quit.
    finish = engine.Managed.finish
    records = engine.Managed.records
    starts = engine.Managed.starts
    gone = engine.Managed.gone
    client = engine.Managed.client

    def setUp(self):
        engine.Managed.setUp(self)
        self.requests = []  # tty.ConPTY.expect uses this in failure diagnostics.
        self.slow = self.engine / "hold-health"
        self.waiting = self.engine / "health-waiting"
        self.addCleanup(self.release_health)
        script = self.engine / "tools" / "zarya_glimmer.py"
        text = script.read_text(encoding="utf8")
        marker = '            changed = Path("override.json")\n'
        if text.count(marker) != 1:
            raise RuntimeError("The native_engine fixture changed; refusing to patch its health handler")
        replacement = '''            if Path("hold-health").exists():
                Path("health-waiting").touch()
                deadline = time.monotonic() + 35
                while Path("hold-health").exists() and time.monotonic() < deadline:
                    time.sleep(0.025)
            changed = Path("override.json")
'''
        script.write_text(text.replace(marker, replacement), encoding="utf8")
        import console
        exe_patch = patch.object(console, "EXE", self.exe)
        exe_patch.start()
        self.addCleanup(exe_patch.stop)

    def release_health(self):
        self.slow.unlink(missing_ok=True)

    def start(self, private=False):
        app = self.terminal(*(["--private"] if private else []))
        self.expect(app, "ZARYA PRIVATE" if private else "local history")
        return app

    def wait_file(self, path, app, timeout=12):
        limit = time.monotonic() + timeout
        while time.monotonic() < limit and app.alive():
            if path.exists():
                return
            threading.Event().wait(0.025)
        self.fail(f"local fake health was not reached: {path}\n{app.screen()}")

    def cancelled(self, app):
        text = "QEngine loading cancelled"
        def prompt(screen):
            return text in screen and "›" in screen.rsplit(text, 1)[-1]
        # The synthetic health endpoint will stay silent for 35 s. An
        # implementation that merely waits for its 5 s HTTP timeout fails.
        self.assertTrue(app.until(prompt, 3), app.screen())
        self.assertTrue(app.alive(), app.screen())

    def exit_app(self, app):
        tty.ConPTY.finish(self, app)

    def exercise_cold_start(self, private, key):
        self.slow.touch()
        app = self.start(private)
        app.key("прервать загрузку\r")
        self.expect(app, "Loading QEngine")
        self.expect(app, "Esc stop")
        self.wait_file(self.waiting, app)
        self.assertEqual(len(self.starts()), 1)
        child = self.starts()[0]
        self.assertEqual(bool(child["private_owner"]), private)
        self.assertEqual(self.records("post"), [])
        app.key(key)
        self.cancelled(app)
        engine.wait_for(lambda: not engine.running(child["pid"]) and not engine.running(child["launcher_pid"]))
        self.assertEqual(self.records("post"), [], "cancelled query reached the model")
        self.release_health()
        self.waiting.unlink(missing_ok=True)
        app.key("новая отдельная задача\r")
        self.assertTrue(app.until("fixture-answer", 15), app.screen())
        self.assertEqual(len(self.records("post")), 1)
        self.assertEqual(self.records("post")[0]["messages"], 2, "unsent task leaked into new turn")
        self.assertEqual(len(self.starts()), 2, "next task did not start a fresh fake model")
        self.exit_app(app)
        if private:
            self.gone(self.starts()[-1])
            self.assertFalse(list(self.home.rglob("*.jsonl")), "private chat wrote a session")

    def test_project_escape_during_initialization(self):
        self.exercise_cold_start(False, "\x1b")

    def test_project_ctrl_c_during_initialization(self):
        self.exercise_cold_start(False, "\x03")

    def test_private_escape_during_initialization(self):
        self.exercise_cold_start(True, "\x1b")

    def test_private_ctrl_c_during_initialization(self):
        self.exercise_cold_start(True, "\x03")

    def test_private_wait_for_exclusive_lease_can_be_cancelled(self):
        self.client("--no-session", "-p", "public")
        shared, = self.starts()
        with self.pid.with_suffix(".lock").open("rb"):
            app = self.start(private=True)
            app.key("wait for private mode\r")
            self.expect(app, "Loading QEngine")
            app.key("\x1b")
            self.cancelled(app)
            self.assertEqual(len(self.starts()), 1)
            self.assertEqual(len(self.records("post")), 1)
            self.assertTrue(engine.running(shared["pid"]))
            self.exit_app(app)
        self.assertTrue(engine.running(shared["pid"]))

    def test_cancelling_join_does_not_kill_an_existing_shared_server(self):
        # This first client is finished, but its verified public model remains.
        self.client("-p", "baseline")
        # A saved assistant call without its tool result must still be
        # closed exactly once after cancelling a resumed cold request.
        session, = (self.home / "sessions").rglob("*.jsonl")
        rows = [json.loads(line) for line in session.read_bytes().splitlines()]
        self.assertEqual(rows[-1]["m"]["role"], "assistant")
        rows[-1]["m"] = {"role": "assistant", "content": "", "tool_calls": [
            {"type": "function", "id": "pending", "function": {"name": "write", "arguments":
                json.dumps({"path": "unexpected.txt", "content": "never"})}}]}
        original = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        session.write_bytes(original)
        existing, = self.starts()
        self.assertTrue(engine.running(existing["pid"]))
        self.slow.touch()
        self.waiting.unlink(missing_ok=True)
        # An independent held lease represents another live project client.
        with self.pid.with_suffix(".lock").open("rb"):
            app = self.terminal("-c")
            self.expect(app, "local history")
            app.key("ожидание общей модели\r")
            self.expect(app, "Loading QEngine")
            self.expect(app, "Esc stop")
            self.wait_file(self.waiting, app)
            app.key("\x1b")
            self.cancelled(app)
            self.assertEqual(session.read_bytes(), original)
            self.assertTrue(engine.running(existing["pid"]), "cancel killed the shared server")
            self.assertTrue(engine.running(existing["launcher_pid"]), "cancel killed the shared launcher")
            self.assertEqual(len(self.starts()), 1)
            self.assertEqual(len(self.records("post")), 1, "cancelled join posted a task")
            self.release_health()
            app.key("независимый запрос\r")
            self.assertTrue(app.until("fixture-answer", 15), app.screen())
            self.assertEqual(len(self.starts()), 1, "shared server was replaced")
            self.assertEqual(len(self.records("post")), 2)
            self.assertEqual(self.records("post")[-1]["messages"], 5)
            rows = [json.loads(line) for line in session.read_bytes().splitlines()]
            aborted = {"role": "tool", "tool_call_id": "pending", "content": "Operation aborted"}
            self.assertEqual(sum(row.get("m") == aborted for row in rows), 1)
            self.assertFalse((self.work / "unexpected.txt").exists())
            self.assertTrue(engine.running(existing["pid"]))
            self.exit_app(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    EngineStop.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
