# SPDX-License-Identifier: Apache-2.0
"""Correlate --protect task boundaries using only a scripted local model.

    python -B -X utf8 core/test/native_undo_history.py path/to/zarya.exe

The recovery store and all projects are temporary. No model or GPU is used.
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


class UndoHistory(unittest.TestCase):
    setUp = recovery.Recovery.setUp
    tearDown = recovery.Recovery.tearDown

    def boundaries(self, outcomes):
        journal = self.store / "events.jsonl"
        raw = journal.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        rows = [json.loads(line) for line in raw.splitlines()]
        active = None
        pairs = []
        point_ids = set()
        for row in rows:
            if row["event"] == "session":
                self.assertIsNone(active, "overlapping protected tasks")
                token = row["undo_task"]
                initial = row["undo_initial"]
                self.assertRegex(token, r"^[0-9a-f]{32}$")
                self.assertRegex(initial, r"^[0-9a-f]{32}-[0-9a-f]{64}$")
                self.assertIs(row["undo_coverage"], False)
                self.assertIs(row["private"], False)
                self.assertEqual(row["scope"], "project")
                self.assertNotIn(initial, point_ids)
                point_ids.add(initial)
                active = row
            elif row["event"] == "final":
                self.assertIsNotNone(active, "final without session")
                self.assertEqual(row["undo_task"], active["undo_task"])
                self.assertEqual(row["undo_initial"], active["undo_initial"])
                self.assertIs(row["undo_coverage"], active["undo_coverage"])
                final = row["id"]
                self.assertRegex(final, r"^[0-9a-f]{32}-[0-9a-f]{64}$")
                self.assertNotIn(final, point_ids)
                point_ids.add(final)
                for ident, kind in ((active["undo_initial"], "initial"), (final, "final")):
                    point = json.loads((self.store / "points" / ident).read_bytes())
                    self.assertEqual(point["kind"], kind)
                pairs.append((active, row))
                active = None
        self.assertIsNone(active, "missing final task boundary")
        self.assertEqual([end["undo_outcome"] for _, end in pairs], outcomes)
        self.assertEqual(len({start["undo_task"] for start, _ in pairs}), len(pairs))
        return rows, pairs

    def test_consecutive_success_and_intent_cancellation_are_distinct_tasks(self):
        self.responses.extend([
            wire.http(agent.call("first", *changes.write("first.txt", "one"))),
            wire.http(wire.answer("FIRST-DONE")),
            wire.http(agent.call("second", *changes.write("second.txt", "two"))),
            wire.http(wire.answer("SECOND-DONE")),
            wire.http(wire.answer("PROPOSAL-ONLY")),
        ])
        out, err = wire.Chat.client(
            self, "--protect", "--no-session", "--interactive",
            stdin="/build first task\n/build second task\n/intent proposal\n/cancel\n/exit\n")
        self.assertFalse(self.responses)
        self.assertIn("FIRST-DONE", out)
        self.assertIn("SECOND-DONE", out)
        self.assertIn("PROPOSAL-ONLY", out)
        self.assertIn("Intent", err)
        self.assertEqual((self.work / "first.txt").read_bytes(), b"one")
        self.assertEqual((self.work / "second.txt").read_bytes(), b"two")
        records, pairs = self.boundaries(["success", "success", "cancel"])
        self.assertEqual(len(pairs), 3)
        self.assertFalse(list((self.home / "sessions").rglob("*.jsonl")))
        self.assertNotIn("PROPOSAL-ONLY", json.dumps(records))

    def test_incomplete_response_after_committed_write_is_error(self):
        target = self.work / "persisted.txt"
        self.responses.extend([
            wire.http(agent.call("write", *changes.write(target.name, "committed"))),
            wire.http(wire.event({"content": "incomplete answer"}) + wire.event({}, "length") + wire.DONE),
        ])
        wire.Chat.client(self, "--protect", "--no-session", "-p", "-", stdin="write then fail", code=1)
        self.assertFalse(self.responses)
        self.assertEqual(target.read_bytes(), b"committed")
        records, pairs = self.boundaries(["error"])
        self.assertTrue(any(row["event"] == "after" and row.get("ok") is True for row in records))
        self.assertEqual(len(pairs), 1)
        self.assertFalse(list((self.home / "sessions").rglob("*.jsonl")))

    def test_rust_legacy_events_before_new_task_and_mixed_format_rejection(self):
        # Generate real point objects first, then encode their audit events in
        # the exact legacy Rust shape without relying on a Rust executable.
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.env.pop("ZARYA_TRACE", None)
        self.responses.extend([
            wire.http(agent.call("old-edit", *changes.edit(self.file, ("before", "legacy")))),
            wire.http(wire.answer("LEGACY-DONE")),
        ])
        wire.Chat.client(self, "--protect", "--no-session", "-p", "-", stdin="old task")
        self.assertFalse(self.responses)
        journal = self.store / "events.jsonl"
        old = [json.loads(line) for line in journal.read_bytes().splitlines()]
        self.assertEqual([r["event"] for r in old], ["session", "before", "after", "final"])
        for row in old:
            if row["event"] in ("session", "final"):
                for key in ("undo_task", "undo_initial", "undo_coverage", "undo_base", "undo_outcome", "confirmed_writes"):
                    row.pop(key, None)
            elif row["event"] == "before":
                row.pop("target_hash", None)
                row["capture_us"] = 31
            elif row["event"] == "after":
                row.pop("publication", None)
                row.pop("captured", None)
                row.update(reason=None, job=None, code=None, stopped=None, timed_out=None, elapsed_ms=7)

        def encode(rows):
            return b"".join(json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)

        legacy = encode(old)
        journal.write_bytes(legacy)
        self.responses.extend([
            wire.http(agent.call("new-edit", *changes.edit(self.file, ("legacy", "blood")))),
            wire.http(wire.answer("BLOOD-DONE")),
        ])
        wire.Chat.client(self, "--protect", "--no-session", "-p", "-", stdin="new task")
        self.assertFalse(self.responses)
        self.assertTrue(journal.read_bytes().startswith(legacy))
        complete = journal.read_bytes()
        all_rows = [json.loads(line) for line in complete.splitlines()]
        recent = all_rows[len(old):]
        self.assertEqual([r["event"] for r in recent], ["session", "before", "after", "final"])

        def diff_text():
            count = len(self.requests)
            _, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="/diff --task\n/exit\n")
            self.assertEqual(len(self.requests), count)
            return err

        report = diff_text()
        self.assertIn("M " + self.file, report)
        self.assertNotIn("No verified pair", report)
        self.assertEqual(journal.read_bytes(), complete)
        # A legacy segment without its final boundary cannot nominate a new
        # task, even though its earlier before/after records are well-formed.
        journal.write_bytes(encode(old[:-1] + recent))
        self.assertIn("No verified pair", diff_text())
        # Rust-only fields remain invalid in the correlated Blood segment.
        altered = [dict(row) for row in recent]
        altered[1] = dict(altered[1], capture_us=31)
        journal.write_bytes(encode(old + altered))
        self.assertIn("No verified pair", diff_text())
        journal.write_bytes(complete)

    def test_private_chat_does_not_create_or_contaminate_correlated_records(self):
        question = "PRIVATE-QUESTION-671c"
        answer = "PRIVATE-ANSWER-671c"
        self.responses.extend([
            wire.http(wire.answer("PUBLIC-BEFORE")),
            wire.http(wire.answer(answer)),
            wire.http(wire.answer("PUBLIC-AFTER")),
        ])
        out, err = wire.Chat.client(
            self, "--protect", "--no-session", "--interactive",
            stdin="/build before private\n/private\n" + question + "\n/back\n/build after private\n/exit\n")
        self.assertFalse(self.responses)
        self.assertIn(answer, out)
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn("tools", self.requests[1][2])
        self.assertNotIn(question, str(self.requests[2][2]))
        self.assertNotIn(answer, str(self.requests[2][2]))
        records, pairs = self.boundaries(["success", "success"])
        audit = json.dumps(records, ensure_ascii=False)
        self.assertNotIn(question, audit)
        self.assertNotIn(answer, audit)
        self.assertNotIn(question, err)
        self.assertEqual(len(pairs), 2)
        for file in self.home.rglob("*"):
            if file.is_file():
                data = file.read_bytes()
                self.assertNotIn(question.encode(), data)
                self.assertNotIn(answer.encode(), data)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    UndoHistory.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
