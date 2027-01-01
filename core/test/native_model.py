# SPDX-License-Identifier: Apache-2.0
"""Exercise local /model controls with the disposable managed-engine fixture.

    python -B -X utf8 core/test/native_model.py path/to/zarya.exe

All inference responses are scripted loopback SSE. The copied fixture launches
no model, CUDA code or GPU workload.
"""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import native_engine as engine
import native_terminal as tty


class ModelControls(unittest.TestCase):
    setUp = engine.Managed.setUp
    records = engine.Managed.records
    starts = engine.Managed.starts
    finish = engine.Managed.finish
    gone = engine.Managed.gone
    client = engine.Managed.client
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect

    def scripted(self, lines, *flags, extra_env=None):
        done = subprocess.run([str(self.exe), *flags], cwd=self.work,
                              env={**self.env, **(extra_env or {})},
                              input=("\n".join(lines) + "\n").encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        out = done.stdout.decode("utf-8", "strict")
        err = done.stderr.decode("utf-8", "strict")
        self.assertEqual(done.returncode, 0, (flags, out, err))
        return out, err

    def test_list_and_unknown_name_do_not_launch_a_model(self):
        out, err = self.scripted(["/model", "/model no-such-model", "/exit"],
                                 "--interactive", "--no-session")
        text = out + err
        self.assertIn("Managed model: muse-sm86", text)
        self.assertIn("/model off", text)
        self.assertIn("Unknown managed model", text)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records("post"), [])
        self.assertFalse(self.pid.exists())

    def test_console_menu_cancel_does_not_launch_or_unload(self):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.requests = []  # Diagnostic hook used by the ConPTY fixture.
        app = self.terminal("--no-session")
        self.expect(app, "in memory")
        app.key("/model\r")
        def menu(screen):
            text = screen.lower()
            return "muse" in text and "unload" in text and all(x in text for x in ("1", "2", "0"))
        self.assertTrue(app.until(menu, 6), app.screen())
        self.assertEqual(self.starts(), [])
        app.key("0\r")
        self.assertTrue(app.until(lambda s: s.rfind("›") > s.rfind("Model unchanged.") >= 0, 6), app.screen())
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records("post"), [])
        tty.ConPTY.finish(self, app)

    def test_aliases_select_canonical_model_for_subsequent_requests(self):
        out, err = self.scripted(["/model glimmer", "first question", "/model muse", "second question", "/exit"],
                                 "--interactive", "--no-session")
        self.assertEqual(out.count("fixture-answer"), 2, (out, err))
        self.assertEqual((out + err).count("Selected model: muse-sm86"), 2)
        posts = self.records("post")
        self.assertEqual(len(posts), 2)
        self.assertEqual([row["post"]["model"] for row in posts], ["muse-sm86", "muse-sm86"])
        self.assertEqual(len(self.starts()), 1, "aliases of the same model must reuse the managed process")
        self.assertTrue(all(row["tools"] for row in posts))

    def test_off_stops_managed_server_then_later_question_can_restart(self):
        self.client("--no-session", "-p", "warm up")
        first, = self.starts()
        self.assertTrue(engine.running(first["pid"]))
        out, err = self.scripted(["/model off", "/model glimmer", "next question", "/exit"],
                                 "--interactive", "--no-session")
        self.assertIn("fixture-answer", out)
        self.assertIn("Managed QEngine unloaded", out + err)
        self.assertIn("Selected model: muse-sm86", out + err)
        self.gone(first)
        starts = self.starts()
        self.assertEqual(len(starts), 2)
        self.assertNotEqual(starts[0]["pid"], starts[1]["pid"])
        posts = self.records("post")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[1]["post"]["model"], "muse-sm86")
        self.assertEqual(posts[1]["pid"], starts[1]["pid"])

    def test_external_endpoint_does_not_switch_or_stop_running_server(self):
        # Connect to the same local fixture explicitly: the server exists, but
        # ZARYA_URL makes it externally managed from this client's viewpoint.
        self.client("--no-session", "-p", "warm up")
        first, = self.starts()
        address = f"http://127.0.0.1:{self.port}/v1"
        out, err = self.scripted(["/model", "/model off", "/model glimmer", "external question", "/exit"],
                                 "--interactive", "--no-session", extra_env={"ZARYA_URL": address})
        self.assertIn("fixture-answer", out)
        self.assertEqual((out + err).count("External model from ZARYA_URL"), 3, out + err)
        self.assertTrue(engine.running(first["pid"]), "an external endpoint must not be stopped")
        self.assertEqual(self.starts(), [first])
        self.assertEqual(len(self.records("post")), 2)

    def test_private_model_command_cannot_stop_project_server(self):
        self.client("--no-session", "-p", "warm up")
        first, = self.starts()
        _, err = self.scripted(["/model off", "/exit"], "--private")
        self.assertIn("only at the project prompt", err.lower())
        self.assertTrue(engine.running(first["pid"]), "private chat stopped the project model")
        self.assertEqual(self.starts(), [first])
        self.assertEqual(len(self.records("post")), 1)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    ModelControls.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
