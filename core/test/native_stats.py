# SPDX-License-Identifier: Apache-2.0
"""Project-only LuaJIT event lifetime, with a scripted local model."""
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


class Stats(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    client = wire.Chat.client

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_TRACE", None)

    def test_only_explicit_commands_show_results_and_never_contact_model(self):
        out, err = self.client("--interactive", stdin="/help\n/stats\n/STATS test\n/stats2\n/exit\n")
        self.assertEqual(self.requests, [])
        self.assertEqual(out, "")
        self.assertIn("/stats", err)
        self.assertEqual(err.count("Tasks: 0"), 1)
        self.assertIn("without arguments", err)
        self.assertIn("Unknown command", err)

    def test_state_survives_turns_and_reports_both_kinds_of_result(self):
        self.responses.extend([
            wire.http(agent.call("first", "read", {"path": self.file})),
            wire.http(wire.answer("/stats")),
            wire.http(agent.call("second", "read", {"path": "../not-allowed"})),
            wire.http(wire.answer("finished")),
        ])
        out, err = self.client("--interactive", stdin="one\ntwo\n/stats\n/new\n/stats\n/exit\n")
        self.assertIn("/stats", out)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(err.count("Tasks:"), 2)
        self.assertIn("Tasks: 2\nCompleted: 2", err)
        self.assertIn("Tool calls: 2\nTool errors: 1", err)
        self.assertRegex(err, r"Tool time: [0-9]+ ms")
        self.assertIn("Phase: done", err)
        self.assertIn("Tasks: 0\nCompleted: 0", err)
        self.assertNotIn("Tool time:", str(self.requests))

    def test_private_dialog_is_invisible_and_project_switch_resets_the_vm(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        secret = "очень-приватный-маркер-078"
        self.responses.extend(wire.http(wire.answer(x)) for x in ("one", secret, "two"))
        out, err = self.client("--interactive", stdin=(
            "first\n/private\n/help\n/stats\n/access -1\n" + secret + "\n/back\n/stats\nsecond\n/stats\n/new\n/resume\n1\n/stats\n/exit\n"))
        self.assertIn(secret, out)
        self.assertEqual(err.count("only at the project prompt"), 2)
        self.assertNotIn(secret, err)
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn(secret, str(self.requests[2][2]))
        self.assertNotIn("/stats", str(self.requests))
        self.assertNotIn("/stats", err.split("ZARYA PRIVATE", 1)[1].split("ZARYA   ", 1)[0])
        self.assertEqual([s for s in err.splitlines() if s.startswith("Tasks:")],
                         ["Tasks: 1", "Tasks: 2", "Tasks: 0"])
        self.assertNotIn("Cannot load", err)
        self.assertIn("Resume a conversation", err)
        logs = [p.read_bytes() for p in (self.home / "sessions").rglob("*") if p.is_file()]
        self.assertTrue(logs)
        for log in logs:
            self.assertNotIn(secret.encode(), log)
            self.assertNotIn(b"/stats", log)
            self.assertNotIn(b"Tool time:", log)

    def test_project_scripts_cannot_replace_embedded_module(self):
        source = "error('USER_SCRIPT_LOADED')"
        (self.work / "rhythm.lua").write_text(source, encoding="ascii")
        (self.work / "ui_dispatch.lua").write_text(source, encoding="ascii")
        self.env["LUA_INIT"] = source
        self.env["ZARYA_LUA"] = str(self.work)
        out, err = self.client("--read-only", "--interactive", stdin="/stats\n/exit\n")
        self.assertEqual(self.requests, [])
        self.assertIn("Tasks: 0", err)
        self.assertNotIn("USER_SCRIPT_LOADED", out + err)


if __name__ == "__main__":
    Stats.exe = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
