# SPDX-License-Identifier: Apache-2.0
"""Sequential worker/checker subprocesses under the real Windows PSEC wall.

Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe, then run:
    python -B -X utf8 core/test/native_crew_wall.py path/to/zarya.exe

All files are disposable; the only model is the scripted loopback fixture.
No network access or persistent changes are required from sandboxed commands.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_crew as crew
import native_recovery as recovery
import native_sandbox as sandbox

READ = {"read", "ls", "find", "grep"}
WORKER = READ | {"edit", "write", "bash"}


class CrewWall(unittest.TestCase):
    setUp = sandbox.Sandbox.setUp
    tearDown = sandbox.Sandbox.tearDown
    interact = crew.Crew.interact
    call = crew.Crew.call
    reader = recovery.Recovery.reader
    hybrid = None

    def schema(self, request, expected):
        names = crew.names(request)
        self.assertEqual(names, expected)
        self.assertNotIn("job", names)
        self.assertNotIn("fetch", names)
        self.assertNotIn("subagent", names)
        shells = [t["function"] for t in request.get("tools", []) if t["function"]["name"] == "bash"]
        if "bash" in expected:
            self.assertEqual(len(shells), 1)
            self.assertNotIn("output", shells[0]["parameters"]["properties"])

    def test_worker_and_checker_shell_runs_but_cannot_write_project(self):
        for role in ("worker", "checker"):
            with self.subTest(role=role):
                marker = "CHILD_SHELL_RAN_" + role.upper()
                target = "must-not-write-" + role + ".txt"
                script = ("/usr/bin/cat fixture.txt || exit 41; "
                          "if printf forbidden > " + target + "; then exit 42; fi; "
                          "printf " + marker)
                replies = [self.call("hire-" + role, "subagent", {"agent": role, "task": "Run the isolated check."}),
                           self.call("bash-" + role, "bash", {"command": script}),
                           wire.answer("CHILD_COMPLETE_" + role), wire.answer("PARENT_COMPLETE_" + role)]
                requests, _, _ = self.interact(replies, ["/build Execute a sandboxed child"], "--sandbox")
                self.assertEqual(len(requests), 4)
                self.schema(requests[1], WORKER)
                self.schema(requests[2], WORKER)
                result = crew.tool_results(requests[2]).get("bash-" + role, "")
                self.assertIn("synthetic-input", result)
                self.assertIn(marker, result, "positive control: the actual child command must run")
                self.assertFalse(result.lower().startswith("error"), result)
                self.assertFalse((self.work / target).exists())
                self.assertEqual((self.work / "fixture.txt").read_bytes(), b"synthetic-input\n")

    def test_child_cannot_claim_parent_output_grant(self):
        self.write_target = self.work / "build" / "child-must-not-run.txt"
        args = {"command": "printf forbidden > build/child-must-not-run.txt", "output": "build"}
        replies = [self.call("hire", "subagent", {"agent": "worker", "task": "Check output access."}),
                   self.call("forged-output", "bash", args), wire.answer("CHILD_COMPLETE"), wire.answer("PARENT_COMPLETE")]
        requests, _, _ = self.interact(replies, ["/build Check child output scope"], "--sandbox", "--allow-output", "build")
        self.assertEqual(len(requests), 4)
        self.schema(requests[1], WORKER)
        result = crew.tool_results(requests[2]).get("forged-output", "")
        self.assertTrue(result.lower().startswith("error"), result)
        self.assertFalse(self.write_target.exists())

    def test_forged_bash_from_scout_never_runs(self):
        marker = "SCOUT_FORGED_BASH_RAN_8271"
        replies = [self.call("hire", "subagent", {"agent": "scout", "task": "Read only."}),
                   self.call("forged", "bash", {"command": "printf " + marker}),
                   wire.answer("SCOUT_COMPLETE"), wire.answer("PARENT_COMPLETE")]
        requests, _, _ = self.interact(replies, ["/build Inspect without shell"], "--sandbox")
        self.assertEqual(len(requests), 4)
        self.schema(requests[1], READ)
        result = crew.tool_results(requests[2]).get("forged", "")
        self.assertTrue(result.lower().startswith("error"), result)
        self.assertNotIn(marker, result)

    def test_protect_tracks_child_edit_and_recovery_restores_prior_bytes(self):
        original = (self.work / "fixture.txt").read_bytes()
        name, edit = changes.edit("fixture.txt", ("synthetic-input", "child-edited"))
        replies = [self.call("hire", "subagent", {"agent": "worker", "task": "Read and edit fixture.txt."}),
                   self.call("read", "read", {"path": "fixture.txt"}),
                   self.call("edit", name, edit), wire.answer("WORKER_COMPLETE"), wire.answer("PARENT_COMPLETE")]
        requests, _, _ = self.interact(replies, ["/build Update the fixture"], "--sandbox", "--protect")
        self.assertEqual(len(requests), 5)
        self.schema(requests[1], WORKER)
        self.assertFalse(crew.tool_results(requests[3]).get("edit", "error").lower().startswith("error"))
        self.assertEqual((self.work / "fixture.txt").read_bytes(), b"child-edited\n")
        points = self.reader("--iterations")
        before = [p for p in points if p.get("kind") == "before"]
        after = [p for p in points if p.get("kind") == "after"]
        self.assertTrue(before and after, points)
        journal, = (self.home / "iterations").glob("*/events.jsonl")
        records = [json.loads(line) for line in journal.read_bytes().splitlines()]
        receipt, = [e["publication"] for e in records if "publication" in e]
        self.assertEqual(receipt["path"], "fixture.txt")
        self.assertEqual(receipt["task"], records[0]["undo_task"])
        self.assertEqual(receipt["previous"]["hash"], sha256(original).hexdigest())
        self.assertEqual(receipt["current"]["hash"], sha256(b"child-edited\n").hexdigest())
        result = self.reader("--extract", before[0]["id"], "recovered-child", "--only", "fixture.txt")
        self.assertEqual(result["extracted"], 1)
        self.assertEqual((self.work / "recovered-child" / "fixture.txt").read_bytes(), original)
        self.assertEqual((self.work / "fixture.txt").read_bytes(), b"child-edited\n")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    CrewWall.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
