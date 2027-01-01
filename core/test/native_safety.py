# SPDX-License-Identifier: Apache-2.0
"""Exercise standalone recovery failures with disposable files and a scripted loopback peer.

    python -B -X utf8 core/test/native_safety.py path/to/standalone.exe

Set ZARYA_BASH to a PSEC-capable Git for Windows bash.exe to enable the command test.
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_recovery as recovery


class Safety(unittest.TestCase):
    # Reuse the isolated HOME, project and model without importing the hybrid tests.
    setUp = recovery.Recovery.setUp
    tearDown = recovery.Recovery.tearDown
    run_client = recovery.Recovery.run_client
    audit = recovery.Recovery.audit

    def seed_store(self):
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--protect")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(json.loads(self.usage.read_bytes())[1], 2)
        self.audit("session", "final")

    def test_missing_input_at_handoff_is_visible_without_its_contents(self):
        def final_reply():
            # An outside change after the initial snapshot, before the final one.
            self.doc.unlink()
            return wire.http(wire.answer(agent.FINAL))

        self.responses.append(final_reply)
        out, err = self.run_client("--protect", "--json")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.doc.exists())
        rows = [json.loads(line) for line in out.splitlines()]
        notes = [row for row in rows if row["type"] == "note"]
        self.assertIn("missing", (err + json.dumps(notes)).lower())
        self.assertNotIn("needle.[x]", out + err)
        self.assertNotIn(agent.SECRET, out + err)
        _, final = self.audit("session", "final")
        self.assertEqual(final["missing"], [self.file])
        self.assertIs(final["verified"], False)
        obj = self.store / "objects" / recovery.digest(self.original)
        self.assertEqual(obj.read_bytes(), self.original)

    def reject_reset_usage(self):
        before = agent.files(self.root)
        self.run_client("--protect", code=1)
        self.assertEqual(self.connections, 1, "the failed task contacted the model")
        self.assertEqual(agent.files(self.root), before, "the failed task changed the project or journal")

    def test_missing_usage_in_nonempty_store(self):
        self.seed_store()
        self.usage.unlink()
        self.reject_reset_usage()

    def test_zero_usage_in_nonempty_store(self):
        self.seed_store()
        self.usage.write_bytes(b"[0,0]")
        self.reject_reset_usage()

    def test_unterminated_audit_record_is_not_joined_to_next_session(self):
        self.seed_store()
        log = self.store / "events.jsonl"
        original = log.read_bytes()
        self.assertTrue(original.endswith(b"\n"))
        damaged = original[:-1]
        log.write_bytes(damaged)
        before = agent.files(self.work)
        self.run_client("--protect", code=1)
        self.assertEqual(self.connections, 1, "the failed task contacted the model")
        self.assertEqual(log.read_bytes(), damaged)
        self.assertEqual(agent.files(self.work), before)

    def test_write_beyond_snapshot_depth_leaves_no_directories(self):
        before = agent.files(self.work)
        path = "/".join(["d"] * 49 + ["x.txt"])
        self.responses.extend([wire.http(agent.call("deep", *changes.write(path, "untracked"))),
                               wire.http(wire.answer(agent.FINAL))])
        out, _ = self.run_client("--protect", "--json")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 2)
        rows = [json.loads(line) for line in out.splitlines()]
        result, = [row for row in rows if row["type"] == "result"]
        self.assertIs(result["bad"], True, result)
        self.assertTrue(result["text"].startswith("error: "), result)
        self.assertEqual(agent.files(self.work), before)

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC startup test")
    def test_sandbox_checkpoint_failure_precedes_inference_and_allows_restart(self):
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])
        self.seed_store()
        original = self.usage.read_bytes()
        self.usage.write_bytes(b"[0,0]")
        before = agent.files(self.root)
        out, err = self.run_client("--sandbox", "--protect", code=1)
        self.assertIn("initial recovery point", out + err)
        self.assertEqual(self.connections, 1)
        self.assertEqual(agent.files(self.root), before)
        self.usage.write_bytes(original)
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--sandbox", "--protect")
        self.assertFalse(self.responses)
        self.assertEqual(self.connections, 2)
        self.assertEqual(self.doc.read_bytes(), self.original)

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command test")
    def test_failed_before_checkpoint_stops_read_only_command(self):
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])
        (self.work / "settings-42.txt").unlink()
        before = agent.files(self.work)

        def damage_after_start():
            self.usage.write_bytes(b"[0,0]")
            return wire.http(agent.call("blocked", "bash", {"command": "printf 'blocked-%s' 9876"}))

        self.responses.append(damage_after_start)
        out, err = self.run_client("--sandbox", "--protect", "--json", code=1)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.responses)
        self.assertIn("recovery point", out + err)
        self.assertNotIn("blocked-9876", out + err)
        self.assertFalse(any(json.loads(line)["type"] == "result" for line in out.splitlines()))
        self.audit("session")
        self.assertEqual(agent.files(self.work), before)

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command test")
    def test_protected_command_after_project_grows(self):
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])
        (self.work / "settings-42.txt").unlink()

        def grow_after_start():
            for index in range(70):
                (self.work / f"input-{index}.txt").write_bytes(b"present")
            return wire.http(agent.call("read", "bash", {"command": "cat input-69.txt"}))

        self.responses.extend([grow_after_start, wire.http(wire.answer(agent.FINAL))])
        out, _ = self.run_client("--sandbox", "--protect", "--json")
        self.assertFalse(self.responses)
        rows = [json.loads(line) for line in out.splitlines()]
        result, = [row for row in rows if row["type"] == "result"]
        self.assertIs(result["bad"], False, result)
        self.assertEqual(result["text"], "present")

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command test")
    def test_sandbox_exit_zero_alone_does_not_verify_the_project(self):
        # The PSEC temporary profile uses the OS-managed LOCALAPPDATA for MSYS.
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])
        (self.work / "settings-42.txt").unlink()  # Make the snapshot complete.
        before = agent.files(self.work)
        # Exercise check classification without depending on an installed test runner.
        command = "pytest() { printf 'simulated passing result'; }; pytest"
        self.responses.extend([wire.http(agent.call("check", "bash", {"command": command})),
                               wire.http(wire.answer("draft")),
                               wire.http(wire.answer(agent.FINAL))])
        out, err = self.run_client("--sandbox", "--protect", "--json")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 3)
        rows = [json.loads(line) for line in out.splitlines()]
        result, = [row for row in rows if row["type"] == "result"]
        self.assertIs(result["bad"], False, result)
        self.assertEqual(result["exit"], 0)
        self.assertIn("simulated passing result", result["text"])
        self.assertNotIn(agent.SECRET, out + err + str(self.requests))
        self.assertEqual(agent.files(self.work), before)
        session, ticket, after, review, final = self.audit("session", "before", "after", "review", "final")
        self.assertIs(review["verified"], False)
        self.assertIs(session["psec"], True)
        self.assertEqual(ticket["risk"], "Check")
        self.assertEqual(after["status"], "unconfirmed")
        self.assertIs(after["ok"], True)
        self.assertIs(final["incomplete"], False)
        self.assertEqual(final["unconfirmed"], 1)
        self.assertIs(final["verified"], False)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Safety.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
