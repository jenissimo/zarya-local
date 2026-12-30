# SPDX-License-Identifier: Apache-2.0
"""Output revocation with disposable projects, Git Bash, and the real PSEC sandbox.

    python -B -X utf8 core/test/native_access.py path/to/zarya.exe
"""
import json
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_sandbox as sandbox
import native_terminal as tty


class Access(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def setUp(self):
        sandbox.Sandbox.setUp(self)
        self.env.pop("ZARYA_TRACE", None)

    def test_listing_and_invalid_requests_do_not_expand_access(self):
        out, err = wire.Chat.client(
            self, "--sandbox", "--allow-output", "out", "--allow-output", "dist",
            "--interactive", stdin="/access\n/access ../outside\n/access -0\n/access -99\n/access -1x\n/access\n/exit\n")
        self.assertEqual(out, "")
        self.assertEqual(self.requests, [])
        self.assertGreaterEqual(err.count('Sandbox output "out"'), 2)
        self.assertGreaterEqual(err.count('Sandbox output "dist"'), 2)
        self.assertFalse((self.work / "out").exists())
        self.assertFalse((self.work / "dist").exists())

    def test_revocation_blocks_old_output_without_running_command(self):
        self.responses.extend([
            wire.http(agent.call("blocked", "bash", {"command": "printf unexpected", "output": "out"})),
            wire.http(wire.answer("finished")),
        ])
        out, err = wire.Chat.client(
            self, "--sandbox", "--allow-output", "out", "--allow-output", "dist", "--interactive",
            stdin="/access -1\n/access\n/build inspect\n/exit\n")
        self.assertIn("finished", out)
        self.assertIn('Sandbox output "dist"', err)
        self.assertFalse((self.work / "out").exists())
        self.assertEqual(len(self.requests), 2)
        first, second = [r[2] for r in self.requests]
        self.assertNotIn('"out"', first["messages"][0]["content"])
        self.assertIn('"dist"', first["messages"][0]["content"])
        result = second["messages"][-1]
        self.assertEqual(result["role"], "tool")
        self.assertIn("error", result["content"].lower())
        self.assertNotIn("unexpected", result["content"])

    def test_last_output_never_turns_into_all_outputs(self):
        self.responses.extend([
            wire.http(agent.call("blocked", "bash", {"command": "printf unexpected", "output": "out"})),
            wire.http(wire.answer("finished")),
        ])
        wire.Chat.client(self, "--sandbox", "--allow-output", "out", "--interactive",
                         stdin="/access -1\n/build inspect\n/exit\n")
        self.assertEqual(len(self.requests), 2)
        body = self.requests[1][2]
        bash = next(t["function"] for t in body["tools"] if t["function"]["name"] == "bash")
        self.assertNotIn("output", bash["parameters"]["properties"])
        self.assertNotIn('"out"', body["messages"][0]["content"])
        self.assertIn("error", body["messages"][-1]["content"].lower())
        self.assertFalse((self.work / "out").exists())

    def test_revoking_one_used_directory_preserves_the_other_and_the_guide(self):
        (self.work / "AGENTS.md").write_text("original-guide-743", encoding="utf-8")
        for i, folder in enumerate(["out", "dist", "out", "dist"]):
            self.responses.append(wire.http(agent.call(f"cmd-{i}", "bash", {
                "command": f"printf fixture-{i} > {folder}/result", "output": folder})))
            self.responses.append(wire.http(wire.answer("done")))
        out, err = wire.Chat.client(
            self, "--trust-project", "--sandbox", "--allow-output", "out", "--allow-output", "dist",
            "--interactive", stdin="/build first\n/build second\n/access -1\n/build third\n/build fourth\n/exit\n")
        self.assertEqual(len(self.requests), 8, (out, err))
        self.assertEqual((self.work / "out/result").read_text(), "fixture-0")
        self.assertEqual((self.work / "dist/result").read_text(), "fixture-3")
        for i, (_, _, body) in enumerate(self.requests):
            system = body["messages"][0]["content"]
            self.assertEqual(system.count("original-guide-743"), 1)
            self.assertIn('"dist"', system)
            self.assertEqual('"out"' in system, i < 4)
            self.assertNotIn("/access -1", str(body["messages"]))

    def test_revoked_approval_cannot_return_on_new(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.responses.append(wire.http(wire.answer("checked new grants")))
        app = self.terminal("--sandbox", "--ask-output")
        self.expect(app, "local history")
        app.key("/access\r")
        self.expect(app, "Ask for one-command output approval")
        app.key("/access -1\r")
        self.expect(app, lambda screen: screen.count("Sandbox commands:") == 2)
        app.key("/new\r")
        self.expect(app, lambda screen: screen.count("local history") >= 2)
        app.key("/build inspect\r")
        self.expect(app, "checked new grants")
        self.finish(app)
        self.assertEqual(len(self.requests), 1)
        body = self.requests[0][2]
        self.assertNotIn("fresh operator approval", body["messages"][0]["content"])
        bash = next(t["function"] for t in body["tools"] if t["function"]["name"] == "bash")
        self.assertNotIn("output", bash["parameters"]["properties"])

    def test_assigned_file_rights_are_view_only(self):
        out, err = wire.Chat.client(self, "--allow-write", self.file, "--interactive",
                                    stdin="/access\n/access -1\n/access\n/exit\n")
        self.assertEqual(out, "")
        self.assertGreaterEqual(err.count(json.dumps(self.file, ensure_ascii=False)), 2)
        self.assertIn("No such revocable", err)
        self.assertEqual(self.requests, [])

    def test_granted_file_tools_do_not_expand_psec_or_reuse_output_numbers(self):
        cat = str(self.tools / "cat.exe")
        public, private = sandbox.Sandbox.commands(
            self, {"argv": [cat, "fixture.txt"]}, {"argv": [cat, str(self.outside / "hidden.txt")]},
            flags=("--allow", str(self.outside), *sandbox.SANDBOX))
        self.assertFalse(public["bad"])
        self.assertIn("synthetic-input", public["text"])
        self.assertTrue(private["bad"], private)
        self.assertNotIn(agent.SECRET, str(private))
        _, err = wire.Chat.client(self, "--sandbox", "--allow-output", "out", "--allow", str(self.outside),
                                  "--interactive", stdin="/access\n/access -101\n/access -1\n/exit\n")
        self.assertEqual(err.count('1  Sandbox output "out"'), 2, err)
        self.assertEqual(err.count("101  " + str(self.outside)), 1, err)


if __name__ == "__main__":
    Access.exe = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()
