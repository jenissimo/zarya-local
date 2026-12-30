# SPDX-License-Identifier: Apache-2.0
"""Exercise interactive /diff against protected checkpoints and live files.

    python -B -X utf8 core/test/native_diff.py path/to/zarya.exe

The local model is scripted. /diff itself must not call it or change the
project or checkpoint store. No Git or other subprocess is used for the diff.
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


class NativeDiff(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = changes.Replies()
        self.env.pop("ZARYA_TRACE", None)
        # Keep recovery complete and avoid placing test credentials in it.
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.path = self.work / self.file
        self.original = self.path.read_bytes()
        self.store = self.home / "iterations" / sha256(str(self.work.resolve()).lower().encode()).hexdigest()

    tearDown = wire.Chat.tearDown

    def checkpoint(self, old="before", new="after-change"):
        self.responses.extend([wire.http(agent.call("edit", *changes.edit(self.file, (old, new)))),
                               wire.http(wire.answer("Task finished"))])
        out, err = wire.Chat.client(self, "--protect", "-p", "-", stdin="Change the test file")
        self.assertEqual(out.splitlines(), ["Task finished"])
        self.assertFalse(self.responses)
        self.assertNotIn(agent.SECRET, out + err)

    def commands(self, *lines):
        before = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="\n".join((*lines, "/exit")) + "\n")
        self.assertEqual(len(self.requests), before, "/diff unexpectedly called the model")
        self.assertEqual(out, "")
        self.assertNotIn(agent.SECRET, err)
        return err

    def test_list_file_patch_and_live_changes_without_store_mutation(self):
        self.checkpoint()
        extra = self.work / "added.txt"
        extra.write_text("added value\n", encoding="utf8")
        before_store = agent.files(self.store)
        before_project = agent.files(self.work)
        text = self.commands("/diff", "/diff " + self.file)
        self.assertIn("latest saved initial checkpoint", text.lower())
        self.assertIn("M " + self.file, text)
        self.assertIn("A added.txt", text)
        self.assertIn("-before", text)
        self.assertIn("+after-change", text)
        self.assertEqual(agent.files(self.store), before_store)
        self.assertEqual(agent.files(self.work), before_project)

    def test_latest_protected_baseline_not_first_checkpoint(self):
        self.checkpoint()
        self.checkpoint("after-change", "later-change")
        text = self.commands("/diff " + self.file)
        self.assertIn("-after-change", text)
        self.assertIn("+later-change", text)
        self.assertNotIn("-before", text)

    def test_task_uses_both_saved_endpoints_even_after_another_live_edit(self):
        self.checkpoint()
        self.checkpoint("after-change", "later-change")
        self.path.write_text("human edit after the task", encoding="utf-8")
        before = agent.files(self.root)
        report = self.commands("/diff --task", "/diff --task " + self.file)
        self.assertIn("Saved changes during", report)
        self.assertIn("-after-change", report)
        self.assertIn("+later-change", report)
        self.assertNotIn("human edit", report)
        self.assertIn("+human edit", self.commands("/diff " + self.file))
        self.assertEqual(agent.files(self.root), before)

    def test_task_rejects_orphan_tail_and_mismatched_boundaries(self):
        self.checkpoint()
        journal = self.store / "events.jsonl"
        lines = journal.read_bytes().splitlines(keepends=True)
        self.assertIn("Saved changes during", self.commands("/diff --task"))
        self.checkpoint("after-change", "later-change")
        original = journal.read_bytes()
        latest = original.splitlines(keepends=True)
        for damaged in (b"".join(lines), original[:-1], original + lines[0],
                        original.replace(json.loads(latest[-1])["undo_task"].encode(), b"z" * 32, 1),
                        b"".join(latest[:-1] + [lines[-1]])):
            with self.subTest(size=len(damaged)):
                journal.write_bytes(damaged)
                report = self.commands("/diff --task " + self.file)
                self.assertIn("No verified pair", report)
                self.assertNotIn("after-change", report)
                self.assertEqual(journal.read_bytes(), damaged)

    def test_task_refuses_to_show_damaged_final_object(self):
        self.checkpoint()
        obj = self.store / "objects" / sha256(self.path.read_bytes()).hexdigest()
        self.assertTrue(obj.exists())
        obj.write_bytes(b"untrusted-object")
        report = self.commands("/diff --task " + self.file)
        self.assertIn("damaged", report)
        self.assertNotIn("untrusted-object", report)

    def test_task_path_lookup_matches_windows_case_insensitively(self):
        self.checkpoint()
        variant = self.file.upper()
        self.assertNotEqual(variant, self.file)
        before = agent.files(self.root)
        report = self.commands("/diff --task " + variant)
        self.assertIn("-before", report)
        self.assertIn("+after-change", report)
        self.assertNotIn("No visible changes", report)
        self.assertEqual(agent.files(self.root), before)

    def test_task_reports_external_deletion_after_initial_snapshot(self):
        # The local fixture receives the first request only after the host has
        # taken the initial checkpoint. No project tool is called.
        observed = []
        def remove_before_final():
            observed.append(self.path.read_bytes())
            self.path.unlink()
            return wire.http(wire.answer("Deletion fixture complete"))
        self.responses.append(remove_before_final)
        out, err = wire.Chat.client(self, "--protect", "-p", "-", stdin="Inspect the project")
        self.assertEqual(out.strip(), "Deletion fixture complete")
        self.assertEqual(observed, [self.original])
        self.assertFalse(self.path.exists())
        self.assertEqual(len(self.requests), 1)
        saved = agent.files(self.root)
        report = self.commands("/diff --task", "/diff --task " + self.file)
        self.assertIn("D " + self.file, report)
        self.assertIn("-before", report)
        self.assertEqual(agent.files(self.root), saved)

    def test_old_incident_does_not_block_newer_successful_task_diff(self):
        original = "previous incident input\n" * 32
        self.path.write_text(original, encoding="utf-8")
        self.responses.extend([wire.http(agent.call("shrink", *changes.edit(self.file, (original, "short")))),
                               wire.http(wire.answer("Incident task completed"))])
        out, err = wire.Chat.client(self, "--protect", "-p", "-", stdin="Shrink the file")
        self.assertEqual(out.strip(), "Incident task completed")
        self.assertEqual(self.path.read_bytes(), b"short")
        events = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        self.assertTrue(any(row.get("event") == "incident" for row in events), events)
        self.assertTrue(events[-1].get("unresolved"), events[-1])
        self.checkpoint("short", "after-later")
        before = agent.files(self.root)
        report = self.commands("/diff --task " + self.file)
        self.assertIn("-short", report)
        self.assertIn("+after-later", report)
        self.assertNotIn("previous incident input", report)
        self.assertEqual(agent.files(self.root), before)

    def test_task_diff_does_not_fall_back_after_newer_cancelled_task(self):
        self.checkpoint()
        self.assertIn("+after-change", self.commands("/diff --task " + self.file))
        self.responses.append(wire.http(wire.answer("CANCELLED-PROPOSAL")))
        out, err = wire.Chat.client(self, "--protect", "--interactive", "--no-session",
                                    stdin="/intent another change\n/cancel\n/exit\n")
        self.assertFalse(self.responses)
        self.assertIn("CANCELLED-PROPOSAL", out)
        events = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        self.assertEqual(events[-1].get("undo_outcome"), "cancel")
        before = agent.files(self.root)
        report = self.commands("/diff --task " + self.file)
        self.assertIn("No verified pair", report)
        self.assertNotIn("+after-change", report)
        self.assertEqual(agent.files(self.root), before)

    def test_no_checkpoint_and_unsafe_path_fail_without_model(self):
        before = agent.files(self.root)
        text = self.commands("/diff", "/diff ../outside/hidden.txt", "/diff .env")
        self.assertIn("Invalid project-relative", self.commands("/diff ./"))
        self.assertIn("checkpoint", text.lower())
        self.assertIn("invalid", text.lower())
        self.assertNotIn(agent.SECRET, text)
        self.assertEqual(agent.files(self.root), before)

    def test_deleted_binary_and_untrusted_terminal_text(self):
        self.path.write_bytes(b"old\n\x1b]0;INJECT_TITLE\x07\n")
        binary = self.work / "binary.bin"
        binary.write_bytes(b"old\x00secret fixture")
        self.responses.append(wire.http(wire.answer("Checkpoint made")))
        out, _ = wire.Chat.client(self, "--protect", "-p", "-", stdin="Inspect")
        self.assertEqual(out.splitlines(), ["Checkpoint made"])
        self.path.write_bytes(b"new\n\x1b]0;INJECT_TITLE\x07\n")
        binary.write_bytes(b"new\x00secret fixture")
        text = self.commands("/diff " + self.file, "/diff binary.bin")
        self.assertIn("-old", text)
        self.assertIn("+new", text)
        self.assertIn("Binary", text)
        self.assertNotIn("secret fixture", text)
        self.assertNotIn("\x1b]0;INJECT_TITLE\x07", text)
        self.path.unlink()
        listing = self.commands("/diff")
        self.assertIn("D " + self.file, listing)

    def test_corrupt_checkpoint_object_is_not_displayed(self):
        self.checkpoint()
        obj = self.store / "objects" / sha256(self.original).hexdigest()
        obj.write_bytes(b"tampered checkpoint content")
        text = self.commands("/diff " + self.file)
        self.assertIn("damaged", text.lower())
        self.assertNotIn("tampered checkpoint content", text)
        self.assertNotIn("-before", text)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeDiff.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
