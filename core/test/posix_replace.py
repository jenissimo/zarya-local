# SPDX-License-Identifier: Apache-2.0
"""Offline POSIX scoped edits through a disposable scripted loopback model.

    python3 -B core/test/posix_replace.py /absolute/path/to/zarya-posix
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time
import unittest

import blood_chat as wire
import native_agent as agent
from native_changes import Replies
import posix_create as create
import posix_project as fixture


FINAL = "REPLACE-FIXTURE-COMPLETE"


def call(ident, name, args):
    return agent.call(ident, name, args)


def edit(path, old, new):
    return {"path": path, "edits": [{"oldText": old, "newText": new}]}


class PosixReplace(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    snapshot = fixture.PosixProject.snapshot
    execute = create.PosixCreate.execute

    def setUp(self):
        fixture.PosixProject.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.home.chmod(0o700)
        self.path = self.work / self.doc

    def run_calls(self, replies, *flags):
        return self.execute(["--allow-edit", self.doc, *flags, "-p", "-"], replies)

    def recovery(self):
        folder = self.path.parent / ".zarya-recovery"
        self.assertTrue(folder.is_dir())
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        return [p.read_bytes() for p in folder.iterdir() if p.name != ".gitignore"]

    def protected_command(self, verb, marker, confirm=False, paths=None, before_confirm=None, limit=None, writes=()):
        master, slave = os.openpty()
        try:
            grants = [part for path in (paths if paths is not None else [self.doc]) for part in ("--allow-edit", path)]
            grants += [part for path in writes for part in ("--allow-write", path)]
            command = [str(self.exe), *grants, "--protect", "--interactive"]
            if limit is not None:
                # Limit only this child. Make a staging write fail with EFBIG
                # instead of signalling the test runner or the client.
                wrapper = ("import os,resource,signal,sys; n=int(sys.argv[1]); "
                           "signal.signal(signal.SIGXFSZ,signal.SIG_IGN); "
                           "resource.setrlimit(resource.RLIMIT_FSIZE,(n,n)); "
                           "os.execv(sys.argv[2],sys.argv[2:])")
                command = [sys.executable, "-B", "-c", wrapper, str(limit), *command]
            with subprocess.Popen(command,
                                  cwd=self.work, env=dict(self.env, TERM="xterm-256color"),
                                  stdin=slave, stdout=slave, stderr=slave) as proc:
                output = bytearray()
                def wait_for(expected):
                    deadline = time.monotonic() + 10
                    while expected not in output:
                        left = deadline - time.monotonic()
                        self.assertGreater(left, 0, bytes(output[-1000:]))
                        self.assertTrue(select.select([master], [], [], left)[0], bytes(output[-1000:]))
                        data = os.read(master, 65536)
                        self.assertTrue(data, bytes(output[-1000:]))
                        output.extend(data)
                    del output[:output.index(expected) + len(expected)]

                try:
                    wait_for(b"ZARYA")
                    os.write(master, verb + b"\n")
                    if confirm:
                        wait_for(b"Type yes to confirm:")
                        if before_confirm is not None:
                            before_confirm()
                        os.write(master, b"yes\n")
                    wait_for(marker)
                    os.write(master, b"/exit\n")
                    self.assertEqual(proc.wait(timeout=5), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            os.close(master)
            os.close(slave)

    def install_recovery_profile(self, after_write="return result"):
        profile = self.root / "lua"
        profile.mkdir(mode=0o700)
        path = json.dumps(self.doc, ensure_ascii=False)
        (profile / "tools.lua").write_text(f"""
zarya.prompt(function() return "Use the tools to update the project." end)
zarya.tool {{
  name = "open_note", description = "Read the note",
  run = function() return zarya.read{{path={path}}} end,
}}
zarya.tool {{
  name = "update", description = "Update the note and create a report",
  run = function()
    local result = zarya.write{{path={path}, content="replacement"}}
    if result.bad then return result end
    result = zarya.write{{path="report.txt", content="created"}}
    {after_write}
  end,
}}
""", encoding="utf-8")
        self.env["ZARYA_LUA"] = str(profile)
        return [
            call("read", "open_note", {}),
            call("write", "update", {}),
            wire.answer(FINAL),
        ]

    def test_protected_profile_creation_and_replacement_survive_restart(self):
        original = self.path.read_bytes()
        replies = self.install_recovery_profile()
        code, out, err, requests = self.run_calls(replies, "--protect", "--allow-write", "report.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), 3)
        report = self.work / "report.txt"
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.assertEqual(report.read_bytes(), b"created")
        self.protected_command(b"/undo", b"Undo completed.", confirm=True, writes=["report.txt"])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(report.exists())
        self.protected_command(b"/redo", b"Redo completed.", confirm=True, writes=["report.txt"])
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.assertEqual(report.read_bytes(), b"created")

    def test_protected_profile_failed_outcome_disables_replay(self):
        replies = self.install_recovery_profile('return {bad=true, text="error: callback rejected result"}')
        code, out, err, requests = self.run_calls(replies, "--protect", "--allow-write", "report.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), 3)
        self.assertIn("callback rejected result", str(requests[-1]))
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.assertEqual((self.work / "report.txt").read_bytes(), b"created")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.", writes=["report.txt"])

    def test_protected_profile_failed_second_write_disables_replay(self):
        report = self.work / "report.txt"
        report.write_bytes(b"existing")
        replies = self.install_recovery_profile()
        code, out, err, requests = self.run_calls(replies, "--protect", "--allow-write", "report.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), 3)
        self.assertIn("cannot create file", str(requests[-1]))
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.assertEqual(report.read_bytes(), b"existing")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.", writes=["report.txt"])

    def test_protected_profile_exception_leaves_no_replay_record(self):
        replies = self.install_recovery_profile('error("profile failed after writes")')
        code, out, err, requests = self.run_calls(replies[:-1], "--protect", "--allow-write", "report.txt")
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(len(requests), 2)
        self.assertIn("Lua tool failed", err)
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.assertEqual((self.work / "report.txt").read_bytes(), b"created")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.", writes=["report.txt"])

    def test_failed_conversation_append_preserves_completed_edit_for_undo(self):
        before = self.path.read_bytes()
        self.responses = Replies()
        journals = []

        def replace_journal_after_write():
            self.assertEqual(self.path.read_bytes(), b"replacement")
            journal, = (self.home / "sessions").glob("*/interrupted.jsonl")
            with (journal.parent / "recovery.slot").open("r+b") as competing:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
            preserved = journal.with_suffix(".preserved")
            journal.rename(preserved)
            journal.write_bytes(b"concurrent journal")
            journal.chmod(0o600)
            journals.extend([journal, preserved, preserved.read_bytes()])
            return wire.http(wire.answer(FINAL))

        self.responses.extend([
            wire.http(call("read", "read", {"path": self.doc})),
            wire.http(call("write", "write", {"path": self.doc, "content": "replacement"})),
            replace_journal_after_write,
        ])
        out, err = wire.Chat.client(
            self, "--allow-edit", self.doc, "--protect", "--save-session", "interrupted",
            "-p", "Change the note", code=1)
        self.assertEqual(len(self.requests), 3)
        self.assertIn("Cannot save the completed turn", err)
        self.assertNotIn(FINAL, out)
        journal, preserved, header = journals
        self.assertEqual(journal.read_bytes(), b"concurrent journal")
        self.assertEqual(preserved.read_bytes(), header)
        self.assertEqual(len(header.splitlines()), 1)
        self.protected_command(b"/undo", b"Undo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.protected_command(b"/redo", b"Redo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_failed_undo_save_does_not_commit_conversation(self):
        self.responses = Replies()
        journals = []

        def replace_slot_after_write():
            self.assertEqual(self.path.read_bytes(), b"replacement")
            journal, = (self.home / "sessions").glob("*/interrupted.jsonl")
            slot = journal.parent / "recovery.slot"
            slot.rename(slot.with_suffix(".preserved"))
            slot.write_bytes(b"other recovery state")
            slot.chmod(0o600)
            journals.extend([journal, journal.read_bytes(), slot])
            return wire.http(wire.answer(FINAL))

        self.responses.extend([
            wire.http(call("read", "read", {"path": self.doc})),
            wire.http(call("write", "write", {"path": self.doc, "content": "replacement"})),
            replace_slot_after_write,
        ])
        out, err = wire.Chat.client(
            self, "--allow-edit", self.doc, "--protect", "--save-session", "interrupted",
            "-p", "Change the note", code=1)
        self.assertEqual(len(self.requests), 3)
        self.assertIn("Cannot save private recovery state", err)
        self.assertNotIn(FINAL, out)
        journal, header, slot = journals
        self.assertEqual(journal.read_bytes(), header)
        self.assertEqual(slot.read_bytes(), b"other recovery state")

    def test_diff_compares_saved_and_live_bytes_without_changing_recovery(self):
        self.path.write_text("common\nbefore\nlast\n", encoding="utf8")
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "common\nafter\nlast\n"}),
                   wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        slot, = (self.home / "sessions").glob("*/recovery.slot")
        original = slot.read_bytes(), slot.stat().st_mtime_ns
        flags = ["--allow-edit", self.doc, "--protect", "--interactive"]
        self.path.write_bytes(b"common\nlater\x1b]0;unsafe\x07\nlast\n")
        code, out, err, req = self.execute(flags, [], f"/diff ./{self.doc}\n/diff --task\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertEqual(err.count("@@ -2,1 +2,1 @@"), 2, err)
        self.assertIn("-before\n+later\\u001b]0;unsafe\\u0007", err)
        self.assertIn("-before\n+after", err)
        self.assertNotIn("\x1b]", err)
        self.assertNotIn("common", err)
        self.assertEqual(original, (slot.read_bytes(), slot.stat().st_mtime_ns))
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"common\nlater\x1b]0;unsafe\x07\nlast\n")
        for args, command in [(flags, "/diff --task missing.txt"), (flags, "/diff ../other"),
                              (["--allow-edit", "other.txt", "--protect", "--interactive"], "/diff --task")]:
            code, out, err, req = self.execute(args, [], command + "\n/exit\n")
            self.assertEqual((code, out, req), (0, "", []), err)
            self.assertNotIn("-before", err)
            self.assertNotIn("+after", err)
        self.assertEqual(original, (slot.read_bytes(), slot.stat().st_mtime_ns))

    def test_saved_diff_obeys_current_credential_exclusions(self):
        self.path.write_bytes(b"prior-data")
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "saved-data"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        self.env["NETRC"] = str(self.path)
        flags = ["--allow-edit", self.doc, "--protect", "--interactive"]
        code, out, err, req = self.execute(flags, [], "/diff --task\n/diff\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertEqual(err.count("Cannot safely read"), 2, err)
        self.assertNotIn("prior-data", err)
        self.assertNotIn("saved-data", err)

    def test_diff_rejects_redirected_live_file_and_omits_binary_data(self):
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "new text"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        flags = ["--allow-edit", self.doc, "--protect", "--interactive"]
        self.path.write_bytes(b"\x00BINARY-HIDDEN")
        code, out, err, req = self.execute(flags, [], "/diff\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertIn("Binary", err)
        self.assertNotIn("BINARY-HIDDEN", err)
        self.path.unlink()
        target = self.work.parent / "outside-diff"
        target.write_bytes(b"EXTERNAL-HIDDEN")
        self.path.symlink_to(target)
        code, out, err, req = self.execute(flags, [], "/diff\n/diff --task\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertEqual(err.count("Cannot safely read"), 2, err)
        self.assertNotIn("EXTERNAL-HIDDEN", err)

    def test_diff_without_a_record_does_not_create_state(self):
        code, out, err, req = self.execute(["--allow-edit", self.doc, "--protect", "--interactive"],
                                           [], "/diff\n/diff --task\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertIn("missing, busy or inaccessible", err)
        self.assertFalse((self.home / "sessions").exists())

    def test_diff_in_memory_does_not_add_a_model_turn(self):
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "in-memory edit\n"}),
                   wire.answer(FINAL), wire.answer("follow-up")]
        code, out, err, req = self.execute(["--allow-edit", self.doc, "--interactive"], replies,
                                           "/build change\n/diff\n/build follow-up\n/exit\n")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 4)
        self.assertIn("+in-memory edit", err)
        self.assertNotIn("/diff", str(req[-1]["messages"]))
        self.assertNotIn("original to current file", str(req[-1]))
        self.assertFalse((self.home / "sessions").exists())

    def make_two_file_task(self):
        second = "second-multi.txt"
        other = self.work / second
        self.path.write_bytes(b"first-before\n")
        other.write_bytes(b"second-before\n")
        calls = [call("r1", "read", {"path": self.doc}),
                 call("w1", "write", {"path": self.doc, "content": "first-after\n"}),
                 call("r2", "read", {"path": second}),
                 call("w2", "write", {"path": second, "content": "second-after\n"}), wire.answer(FINAL)]
        code, out, err, requests = self.execute(
            ["--allow-edit", self.doc, "--allow-edit", second, "--protect", "-p", "-"], calls)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), len(calls))
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")
        return second, other

    def make_created_task(self, text="created text\n"):
        name = "created-undo.txt"
        calls = [call("create", "write", {"path": name, "content": text}), wire.answer(FINAL)]
        code, out, err, requests = self.execute(["--allow-write", name, "--protect", "-p", "-"], calls)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), len(calls))
        path = self.work / name
        self.assertEqual(path.read_bytes(), text.encode())
        slot, = (self.home / "sessions").glob("*/recovery.slot")
        record = slot.read_bytes()
        self.assertEqual(record[:32], hashlib.sha256(record[32:]).digest())
        self.assertEqual(json.loads(record[32:])[0], 3)
        return name, path

    def parked_creation(self, path, content):
        folder = path.parent / ".zarya-recovery"
        self.assertTrue(folder.is_dir())
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        candidates = [p for p in folder.iterdir() if p.name != ".gitignore" and p.is_file() and p.read_bytes() == content]
        self.assertEqual(len(candidates), 1)
        return candidates[0]

    def test_protected_creation_undo_redo_survives_restart(self):
        name, path = self.make_created_task()
        flags = ["--allow-write", name, "--protect", "--interactive"]
        code, out, err, requests = self.execute(flags, [], "/diff --task\n/exit\n")
        self.assertEqual((code, out, requests), (0, "", []), err)
        self.assertIn("created text", err)
        self.protected_command(b"/undo", b"Undo completed.", True, paths=[], writes=[name])
        self.assertFalse(path.exists())
        self.parked_creation(path, b"created text\n")
        self.protected_command(b"/redo", b"Redo completed.", True, paths=[], writes=[name])
        self.assertEqual(path.read_bytes(), b"created text\n")

    def test_protected_empty_creation_undo_redo(self):
        name, path = self.make_created_task("")
        self.protected_command(b"/diff --task", b"[Empty file]", paths=[], writes=[name])
        self.protected_command(b"/undo", b"Undo completed.", True, paths=[], writes=[name])
        self.assertFalse(path.exists())
        self.parked_creation(path, b"")
        self.protected_command(b"/redo", b"Redo completed.", True, paths=[], writes=[name])
        self.assertEqual(path.read_bytes(), b"")

    def test_parked_creation_diff_and_credential_exclusion(self):
        name, path = self.make_created_task()
        self.protected_command(b"/undo", b"Undo completed.", True, paths=[], writes=[name])
        self.protected_command(b"/diff", b"No visible changes.", paths=[], writes=[name])
        self.protected_command(b"/diff --task", b"+created text", paths=[], writes=[name])
        parked = self.parked_creation(path, b"created text\n")
        self.env["NETRC"] = str(parked)
        flags = ["--allow-write", name, "--protect", "--interactive"]
        code, out, err, req = self.execute(flags, [], "/diff --task\n/exit\n")
        self.assertEqual((code, out, req), (0, "", []), err)
        self.assertIn("Cannot verify the retained creation", err)
        self.assertNotIn("created text", err)
        self.protected_command(b"/redo", b"Undo or redo is unavailable", paths=[], writes=[name])
        self.assertFalse(path.exists())

    def test_protected_mixed_creation_and_replacement(self):
        name = "mixed-created.txt"
        path = self.work / name
        self.path.write_bytes(b"original\n")
        calls = [call("read", "read", {"path": self.doc}),
                 call("edit", "write", {"path": self.doc, "content": "edited\n"}),
                 call("create", "write", {"path": name, "content": "new file\n"}), wire.answer(FINAL)]
        flags = ["--allow-edit", self.doc, "--allow-write", name, "--protect"]
        code, out, err, requests = self.execute([*flags, "-p", "-"], calls)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), len(calls))
        slot, = (self.home / "sessions").glob("*/recovery.slot")
        self.assertEqual(json.loads(slot.read_bytes()[32:])[0], 3)
        code, out, err, requests = self.execute([*flags, "--interactive"], [], "/diff --task\n/exit\n")
        self.assertEqual((code, out, requests), (0, "", []), err)
        self.assertIn("-original", err)
        self.assertIn("+edited", err)
        self.assertIn("new file", err)
        self.protected_command(b"/undo", b"Undo completed.", True, paths=[self.doc], writes=[name])
        self.assertEqual(self.path.read_bytes(), b"original\n")
        self.assertFalse(path.exists())
        self.parked_creation(path, b"new file\n")
        self.protected_command(b"/redo", b"Redo completed.", True, paths=[self.doc], writes=[name])
        self.assertEqual(self.path.read_bytes(), b"edited\n")
        self.assertEqual(path.read_bytes(), b"new file\n")

    def test_protected_creation_refuses_wrong_grant_and_confirmation_race(self):
        name, path = self.make_created_task()
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.", paths=[name])
        self.assertEqual(path.read_bytes(), b"created text\n")
        def substitute():
            other = self.work / "other-version.tmp"
            other.write_bytes(b"created text\n")
            os.replace(other, path)
        self.protected_command(b"/undo", b"File changed or is unavailable.", True,
                               paths=[], writes=[name], before_confirm=substitute)
        self.assertEqual(path.read_bytes(), b"created text\n")

    def test_protected_creation_refuses_modified_file_before_confirmation(self):
        name, path = self.make_created_task()
        path.write_bytes(b"external edit\n")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.",
                               paths=[], writes=[name])
        self.assertEqual(path.read_bytes(), b"external edit\n")

    def test_protected_creation_redo_refuses_late_arrival_and_parked_tampering(self):
        name, path = self.make_created_task()
        self.protected_command(b"/undo", b"Undo completed.", True, paths=[], writes=[name])
        parked = self.parked_creation(path, b"created text\n")
        self.protected_command(b"/redo", b"File changed or is unavailable.", True, paths=[], writes=[name],
                               before_confirm=lambda: path.write_bytes(b"external arrival"))
        self.assertEqual(path.read_bytes(), b"external arrival")
        self.assertEqual(parked.read_bytes(), b"created text\n")
        path.unlink()
        self.protected_command(b"/redo", b"File changed or is unavailable.", True, paths=[], writes=[name],
                               before_confirm=lambda: parked.write_bytes(b"tampered"))
        self.assertFalse(path.exists())
        self.assertEqual(parked.read_bytes(), b"tampered")

    def test_protected_multi_file_diff_undo_and_redo_after_restart(self):
        second, other = self.make_two_file_task()
        flags = ["--allow-edit", self.doc, "--allow-edit", second, "--protect", "--interactive"]
        code, out, err, requests = self.execute(
            flags, [], f"/diff --task\n/diff {self.doc}\n/diff {second}\n/exit\n")
        self.assertEqual((code, out, requests), (0, "", []), err)
        self.assertEqual(err.count("-first-before"), 2, err)
        self.assertEqual(err.count("+first-after"), 2, err)
        self.assertEqual(err.count("-second-before"), 2, err)
        self.assertEqual(err.count("+second-after"), 2, err)
        self.protected_command(b"/undo", b"Undo completed.", confirm=True, paths=[self.doc, second])
        self.assertEqual(self.path.read_bytes(), b"first-before\n")
        self.assertEqual(other.read_bytes(), b"second-before\n")
        self.protected_command(b"/redo", b"Redo completed.", confirm=True, paths=[self.doc, second])
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")

    def test_protected_multi_file_refuses_missing_grant_and_confirmation_race(self):
        second, other = self.make_two_file_task()
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")

        def substitute():
            replacement = self.work / "concurrent-substitute.tmp"
            replacement.write_bytes(b"second-after\n")
            os.replace(replacement, other)

        self.protected_command(b"/undo", b"File changed or is unavailable.", confirm=True,
                               paths=[self.doc, second], before_confirm=substitute)
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")

    def test_recovery_directory_damage_stops_whole_group_before_exchange(self):
        second, other = self.make_two_file_task()
        marker = other.parent / ".zarya-recovery" / ".gitignore"
        self.protected_command(b"/undo", b"File changed or is unavailable.", confirm=True,
                               paths=[self.doc, second], before_confirm=lambda: marker.write_bytes(b"damaged"))
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")
        marker.write_bytes(b"*\n")
        self.protected_command(b"/undo", b"Undo completed.", confirm=True, paths=[self.doc, second])

    def test_second_staging_failure_reports_partial_group_and_disables_replay(self):
        second, other = self.make_two_file_task()
        paths = [self.doc, second]
        # "first-before\n" fits in 13 bytes, "second-before\n" needs 14.
        self.protected_command(b"/undo", b"Stopped at second-multi.txt. Completed 1.",
                               confirm=True, paths=paths, limit=13)
        self.assertEqual(self.path.read_bytes(), b"first-before\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")
        self.assertIn(b"first-after\n", self.recovery())
        for command in (b"/undo", b"/redo"):
            self.protected_command(command, b"Undo or redo is unavailable for this task.", paths=paths)

    def test_duplicate_record_path_rejected_before_approval(self):
        second, other = self.make_two_file_task()
        slot, = (self.home / "sessions").glob("*/recovery.slot")
        record = json.loads(slot.read_bytes()[32:])
        record[3][1] = record[3][0]
        payload = json.dumps(record, separators=(",", ":")).encode()
        slot.write_bytes(hashlib.sha256(payload).digest() + payload)
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.", paths=[self.doc, second])
        self.assertEqual(self.path.read_bytes(), b"first-after\n")
        self.assertEqual(other.read_bytes(), b"second-after\n")

    def test_replacement_chain_does_not_undo_an_intervening_external_edit(self):
        def substitute():
            rival = self.path.with_name("intervening.txt")
            rival.write_bytes(b"middle")
            os.replace(rival, self.path)
            return wire.http(call("r2", "read", {"path": self.doc}))

        replies = [call("r1", "read", {"path": self.doc}),
                   call("w1", "write", {"path": self.doc, "content": "middle"}), substitute,
                   call("w2", "write", {"path": self.doc, "content": "second"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(self.path.read_bytes(), b"second")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")

    def test_legacy_single_replacement_record_remains_readable(self):
        original = self.path.read_bytes()
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "legacy-after\n"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        slot, = (self.home / "sessions").glob("*/recovery.slot")
        record = slot.read_bytes()
        self.assertEqual(record[:32], hashlib.sha256(record[32:]).digest())
        schema, cwd, mode, entries = json.loads(record[32:])
        self.assertEqual(schema, 2)
        self.assertEqual(mode, 0)
        self.assertEqual(len(entries), 1)
        path, before, after, token = entries[0]
        self.assertEqual(path, self.doc)
        self.assertEqual(before.encode(), original)
        self.assertEqual(after, "legacy-after\n")
        legacy = json.dumps([cwd, path, before, after, token, mode], ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
        slot.write_bytes(hashlib.sha256(legacy).digest() + legacy)
        self.protected_command(b"/diff --task", b"+legacy-after")
        self.protected_command(b"/undo", b"Undo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.protected_command(b"/redo", b"Redo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), b"legacy-after\n")

    def test_protected_undo_and_redo_survive_restart(self):
        original = self.path.read_bytes()
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.protected_command(b"/undo", b"Undo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.protected_command(b"/diff", b"No visible changes.")
        self.protected_command(b"/diff --task", b"+replacement")
        self.protected_command(b"/redo", b"Redo completed.", confirm=True)
        self.assertEqual(self.path.read_bytes(), b"replacement")
        renamed = self.work / "identical.txt"
        renamed.write_bytes(b"replacement")
        os.replace(renamed, self.path)
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_protected_recovery_rejects_torn_record(self):
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        slots = list((self.home / "sessions").glob("*/recovery.slot"))
        self.assertEqual(len(slots), 1)
        with slots[0].open("r+b") as file:
            file.truncate(slots[0].stat().st_size - 1)
        self.protected_command(b"/diff --task", b"No saved file changes")
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_new_protected_task_clears_previous_recovery(self):
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertEqual(code, 0, (out, err))
        code, out, err, _ = self.run_calls([wire.answer("Second task")], "--protect")
        self.assertEqual(code, 0, (out, err))
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_same_inode_rewritten_between_publication_and_answer_stays_unavailable(self):
        def rewrite():
            self.assertEqual(self.path.read_bytes(), b"replacement")
            # Require an observable change even on coarse filesystem clocks.
            before = self.path.stat()
            deadline = time.monotonic() + 2
            while True:
                self.path.write_bytes(b"intervening write")
                self.path.write_bytes(b"replacement")
                after = self.path.stat()
                self.assertEqual(before.st_ino, after.st_ino)
                if before.st_ctime_ns != after.st_ctime_ns:
                    break
                self.assertLess(time.monotonic(), deadline, "filesystem ctime did not advance")
                time.sleep(.01)
            return wire.http(wire.answer(FINAL))

        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), rewrite]
        code, out, err, _ = self.run_calls(replies, "--protect")
        self.assertNotEqual(code, 0, (out, err))
        self.assertIn("Cannot save private recovery state.", err)
        self.protected_command(b"/undo", b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_spec_replacement_requires_a_complete_read_and_preserves_the_original(self):
        self.path = self.work / "SPEC.md"
        self.path.write_bytes(b"# Existing\n")
        approved = "# Accepted\n\nПроверка данных\n"
        replies = [wire.answer("Uninformed draft"), call("read", "read", {"path": "SPEC.md"}),
                   wire.answer(approved), call("again", "read", {"path": "SPEC.md"}),
                   call("rewrite", "write", {"path": "SPEC.md", "content": "different"}), wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-edit", "SPEC.md", "--interactive"], replies,
                                           "/spec draft it\n/approve\n/exit\n")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), len(replies))
        self.assertNotIn("Uninformed draft", out)
        self.assertIn("Existing", fixture.results(req[2])["read"])
        self.assertIn("No calls in this batch ran", fixture.results(req[-1])["rewrite"])
        self.assertEqual(self.path.read_bytes(), approved.encode())
        self.assertEqual(self.recovery(), [b"# Existing\n"])

    def test_spec_approval_stops_on_concurrent_replacement(self):
        path = self.work / "SPEC.md"
        path.write_bytes(b"# Existing\n")

        def mutate():
            path.write_bytes(b"changed by another editor\n")
            return wire.http(wire.answer("# Proposed"))

        replies = [call("r", "read", {"path": "SPEC.md"}), mutate, wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-edit", "SPEC.md", "--interactive"], replies,
                                           "/spec draft it\n/approve\n/exit\n")
        self.assertGreater(code, 0, (out, err))
        self.assertEqual(len(req), 2)
        self.assertIn("Implementation stopped", err)
        self.assertEqual(path.read_bytes(), b"changed by another editor\n")

    def test_read_then_write_and_edit_retain_original_versions(self):
        original = self.path.read_bytes()
        updated = "новое содержимое\nneedle 🐾\n"
        final = "новое содержимое\nchanged 🐾\n"
        calls = [call("r1", "read", {"path": self.doc}),
                 call("w", "write", {"path": self.doc, "content": updated}),
                 call("r2", "read", {"path": self.doc}),
                 call("e", "edit", edit(self.doc, "needle", "changed")), wire.answer(FINAL)]
        code, out, err, req = self.run_calls(calls)
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 5)
        self.assertTrue({"read", "write", "edit"} <= fixture.tools(req[0]))
        for ident, index in (("r1", 1), ("w", 2), ("r2", 3), ("e", 4)):
            self.assertFalse(fixture.results(req[index])[ident].lower().startswith("error"))
        self.assertEqual(self.path.read_text(encoding="utf-8"), final)
        backups = self.recovery()
        self.assertIn(original, backups)
        self.assertIn(updated.encode(), backups)
        folder = self.path.parent / ".zarya-recovery"
        for backup in folder.iterdir():
            if backup.name != ".gitignore":
                self.assertIn(str(backup.relative_to(self.work)), err)

    def test_create_and_edit_grants_coexist(self):
        name = "created-allow-write.txt"
        calls = [call("r", "read", {"path": self.doc}),
                 call("w", "write", {"path": self.doc, "content": "replaced"}),
                 call("new", "write", {"path": name, "content": "created"}), wire.answer(FINAL)]
        code, out, err, req = self.run_calls(calls, "--allow-write", name)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(self.path.read_bytes(), b"replaced")
        self.assertEqual((self.work / name).read_bytes(), b"created")
        self.assertFalse(fixture.results(req[-1])["new"].lower().startswith("error"))

    def test_operator_can_compare_explicit_backup_without_model_or_writes(self):
        original = self.path.read_bytes()
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(replies)
        self.assertEqual(code, 0, (out, err))
        backup, = [p for p in (self.path.parent / ".zarya-recovery").iterdir() if p.name != ".gitignore"]
        before = self.snapshot()
        command = f"/recovery {self.doc} {backup.name}\n/exit\n"
        code, out, err, requests = self.execute(["--read-only", "--interactive"], [], command)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(requests, [])
        self.assertIn("different contents", out + err)
        self.assertIn("origin", out + err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(backup.read_bytes(), original)

    def test_foreground_undo_redo_checks_confirmation_and_current_bytes(self):
        original = self.path.read_bytes()
        self.responses.extend(wire.http(x) for x in [call("r", "read", {"path": self.doc}),
            call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)])
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        env = dict(self.env, TERM="xterm-256color")
        proc = subprocess.Popen([str(self.exe), "--allow-edit", self.doc, "--interactive"], cwd=self.work,
                                env=env, stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        output = b""
        def wait_for(token):
            nonlocal output
            end = time.monotonic() + 15
            while token not in output:
                remaining = end - time.monotonic()
                self.assertGreater(remaining, 0, output[-1000:])
                self.assertTrue(select.select([master], [], [], remaining)[0], output[-1000:])
                output += os.read(master, 65536)
            output = output.split(token, 1)[1]
        os.write(master, b"/build replace\n")
        wait_for(FINAL.encode())
        # A confirmation queued with the command is discarded, not accepted.
        os.write(master, b"/undo\nyes\n")
        wait_for(b"Type yes to confirm:")
        os.write(master, b"no\n")
        wait_for(b"Cancelled.")
        self.assertEqual(self.path.read_bytes(), b"replacement")
        os.write(master, b"/undo\n")
        wait_for(b"Type yes to confirm:")
        os.write(master, b"yes\n")
        wait_for(b"Undo completed.")
        self.assertEqual(self.path.read_bytes(), original)
        os.write(master, b"/redo\n")
        wait_for(b"Type yes to confirm:")
        os.write(master, b"yes\n")
        wait_for(b"Redo completed.")
        self.assertEqual(self.path.read_bytes(), b"replacement")
        # Approval applies to the inode inspected before the prompt, not a
        # same-content replacement installed while the operator is deciding.
        os.write(master, b"/undo\n")
        wait_for(b"Type yes to confirm:")
        substitute = self.path.with_name("substitute.tmp")
        substitute.write_bytes(b"replacement")
        os.replace(substitute, self.path)
        os.write(master, b"yes\n")
        wait_for(b"File changed or is unavailable.")
        self.assertEqual(self.path.read_bytes(), b"replacement")
        # Retrying cannot bless the substituted inode, even with equal bytes.
        os.write(master, b"/undo\n")
        wait_for(b"File changed or is unavailable.")
        self.assertEqual(self.path.read_bytes(), b"replacement")
        self.path.write_bytes(b"external change")
        os.write(master, b"/undo\n")
        wait_for(b"File changed or is unavailable.")
        self.assertEqual(self.path.read_bytes(), b"external change")
        self.responses.extend(wire.http(x) for x in [call("r2", "read", {"path": self.doc}),
            call("w2", "write", {"path": self.doc, "content": "first"}),
            call("r3", "read", {"path": self.doc}),
            call("w3", "write", {"path": self.doc, "content": "second"}), wire.answer("MULTI-DONE")])
        os.write(master, b"/build two changes\n")
        wait_for(b"MULTI-DONE")
        self.assertEqual(self.path.read_bytes(), b"second")
        os.write(master, b"/undo\n")
        wait_for(b"Type yes to confirm:")
        os.write(master, b"yes\n")
        wait_for(b"Undo completed.")
        self.assertEqual(self.path.read_bytes(), b"external change")
        os.write(master, b"/redo\n")
        wait_for(b"Type yes to confirm:")
        os.write(master, b"yes\n")
        wait_for(b"Redo completed.")
        self.assertEqual(self.path.read_bytes(), b"second")
        self.responses.extend(wire.http(x) for x in [call("r4", "read", {"path": self.doc}),
            call("w4", "write", {"path": self.doc, "content": "third"}), wire.answer("SINGLE-DONE")])
        os.write(master, b"/build one change\n")
        wait_for(b"SINGLE-DONE")
        substitute.write_bytes(b"third")
        os.replace(substitute, self.path)
        os.write(master, b"/undo\n")
        wait_for(b"File changed or is unavailable.")
        self.assertEqual(self.path.read_bytes(), b"third")
        os.write(master, b"/access -1\n")
        wait_for(b"File access changed.")
        os.write(master, b"/undo\n")
        wait_for(b"Undo or redo is unavailable for this task.")
        self.assertEqual(self.path.read_bytes(), b"third")
        os.write(master, b"/exit\n")
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_undo_refuses_redirected_confirmation(self):
        replies = [call("r", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.execute(["--allow-edit", self.doc, "--interactive"], replies,
                                         "/build change\n/undo\n/exit\n")
        self.assertEqual(code, 0, (out, err))
        self.assertIn("require a foreground terminal", out + err)
        self.assertEqual(self.path.read_bytes(), b"replacement")

    def test_refused_undo_preserves_project_conversation(self):
        self.responses.extend(wire.http(x) for x in [call("r", "read", {"path": self.doc}),
            call("w", "write", {"path": self.doc, "content": "replacement"}),
            wire.answer(FINAL), wire.answer("NEXT-DONE")])
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        proc = subprocess.Popen([str(self.exe), "--allow-edit", self.doc, "--interactive"], cwd=self.work,
                                env=dict(self.env, TERM="xterm-256color"), stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        output = b""
        def wait_for(token):
            nonlocal output
            end = time.monotonic() + 15
            while token not in output:
                left = end - time.monotonic()
                self.assertGreater(left, 0, output[-1000:])
                self.assertTrue(select.select([master], [], [], left)[0], output[-1000:])
                output += os.read(master, 65536)
            output = output.split(token, 1)[1]
        os.write(master, b"/build change\n")
        wait_for(FINAL.encode())
        self.path.write_bytes(b"changed externally")
        os.write(master, b"/undo\n")
        wait_for(b"File changed or is unavailable.")
        os.write(master, b"next\n")
        wait_for(b"NEXT-DONE")
        self.assertIn(FINAL, str(self.requests[-1][2]["messages"]))
        self.assertEqual(self.path.read_bytes(), b"changed externally")
        os.write(master, b"/exit\n")
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_missing_or_partial_read_denies_replacement_and_edit(self):
        for reading in (None, {"path": self.doc, "limit": 1}, {"path": self.doc, "offset": 2}):
            for kind in ("write", "edit"):
                with self.subTest(reading=reading, kind=kind):
                    before = self.path.read_bytes()
                    args = ({"path": self.doc, "content": "bad"} if kind == "write"
                            else edit(self.doc, "needle", "bad"))
                    replies = ([] if reading is None else [call("r", "read", reading)])
                    replies += [call("change", kind, args), wire.answer(FINAL)]
                    code, out, err, req = self.run_calls(replies)
                    self.assertEqual(code, 0, (out, err))
                    self.assertTrue(fixture.results(req[-1])["change"].lower().startswith("error"))
                    self.assertEqual(self.path.read_bytes(), before)

    def test_read_and_change_same_batch_does_not_authorize_replacement(self):
        before = self.path.read_bytes()
        for kind in ("write", "edit"):
            with self.subTest(kind=kind):
                args = ({"path": self.doc, "content": "bad"} if kind == "write"
                        else edit(self.doc, "needle", "bad"))
                batch = create.batch(("r", "read", {"path": self.doc}),
                                     ("change", kind, args))
                code, out, err, req = self.run_calls([batch, wire.answer(FINAL)])
                self.assertEqual(code, 0, (out, err))
                self.assertTrue(fixture.results(req[-1])["change"].lower().startswith("error"))
                self.assertEqual(self.path.read_bytes(), before, (out, err))

    def test_second_write_without_fresh_read_is_rejected(self):
        original = self.path.read_bytes()
        calls = [call("r", "read", {"path": self.doc}),
                 call("first", "write", {"path": self.doc, "content": "first version"}),
                 call("second", "write", {"path": self.doc, "content": "bad"}), wire.answer(FINAL)]
        code, out, err, req = self.run_calls(calls)
        self.assertEqual(code, 0, (out, err))
        self.assertFalse(fixture.results(req[-1])["first"].lower().startswith("error"))
        self.assertTrue(fixture.results(req[-1])["second"].lower().startswith("error"))
        self.assertEqual(self.path.read_bytes(), b"first version")
        self.assertIn(original, self.recovery())

    def test_folded_read_revokes_only_its_own_grant(self):
        self.env["ZARYA_CONTEXT"] = "8192"
        original = ("first\n" + "middle\n" * 900 + "last " + "x" * 32000).encode()
        self.path.write_bytes(original)
        small = self.work / "small.txt"
        small.write_bytes(b"visible")
        replies = [call("big", "read", {"path": self.doc}),
                   call("small", "read", {"path": small.name}),
                   call("deny", "write", {"path": self.doc, "content": "lost"}),
                   call("ok", "edit", edit(small.name, "visible", "updated")), wire.answer(FINAL)]
        code, out, err, req = self.run_calls(replies, "--allow-edit", small.name)
        self.assertEqual(code, 0, (out, err))
        self.assertIn("Output shortened", fixture.results(req[1])["big"])
        self.assertTrue(fixture.results(req[-1])["deny"].startswith("error:"))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(small.read_bytes(), b"updated")

    def test_conflicting_edits_and_unintended_erasure_keep_original(self):
        self.path.write_bytes(b"needle\nneedle\n")
        for name, args in (("edit", edit(self.doc, "needle", "changed")),
                           ("write", {"path": self.doc, "content": ""})):
            with self.subTest(tool=name):
                code, out, err, req = self.run_calls(
                    [call("r", "read", {"path": self.doc}), call("w", name, args), wire.answer(FINAL)])
                self.assertEqual(code, 0, (out, err))
                self.assertTrue(fixture.results(req[-1])["w"].startswith("error:"))
                self.assertEqual(self.path.read_bytes(), b"needle\nneedle\n")
                self.assertFalse((self.path.parent / ".zarya-recovery").exists())

    def test_empty_existing_file_and_bom_crlf_roundtrip(self):
        self.path.write_bytes(b"")
        text = "\ufeffone\r\ntwo\r\nthree\r\n"
        replies = [call("r1", "read", {"path": self.doc}),
                   call("w", "write", {"path": self.doc, "content": text}),
                   call("r2", "read", {"path": self.doc}),
                   call("e", "edit", edit(self.doc, "one\ntwo", "alpha\nbeta")), wire.answer(FINAL)]
        code, out, err, req = self.run_calls(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(self.path.read_bytes(), "\ufeffalpha\r\nbeta\r\nthree\r\n".encode())
        self.assertCountEqual(self.recovery(), [b"", text.encode()])

    def test_allow_edit_does_not_create_missing_file(self):
        name = "missing-edit-target.txt"
        code, out, err, req = self.execute(["--allow-edit", name, "-p", "-"],
            [call("w", "write", {"path": name, "content": "bad"}), wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertTrue(fixture.results(req[-1])["w"].lower().startswith("error"))
        self.assertFalse((self.work / name).exists(), (out, err))

    def test_overlapping_create_and_edit_grants_are_rejected(self):
        pairs = [(self.doc, self.doc), ("./" + self.doc, self.doc),
                 ("папка", self.doc), (self.doc + "/child", self.doc)]
        before = self.snapshot()
        for create_name, edit_name in pairs:
            with self.subTest(create=create_name, edit=edit_name):
                code, out, err, req = self.execute(["--allow-write", create_name,
                                                    "--allow-edit", edit_name, "-p", "-"], [])
                self.assertNotEqual(code, 0, (out, err))
                self.assertFalse(req)
                self.assertEqual(self.snapshot(), before)

    def test_recovery_data_is_not_exposed_to_tools(self):
        secret = "RECOVERY-CONTENT-MARKER-7295"
        self.path.write_text(secret, encoding="utf-8")
        calls = [call("r", "read", {"path": self.doc}),
                 call("w", "write", {"path": self.doc, "content": "replacement"}), wire.answer(FINAL)]
        code, out, err, _ = self.run_calls(calls)
        self.assertEqual(code, 0, (out, err))
        folder = self.path.parent / ".zarya-recovery"
        backup, = [p for p in folder.iterdir() if p.name != ".gitignore"]
        self.assertEqual(backup.read_text(encoding="utf-8"), secret)
        relative = str(backup.relative_to(self.work))
        self.assertIn(relative, err)
        checks = [("read", {"path": relative}),
                  ("ls", {"path": str(folder.relative_to(self.work))}),
                  ("find", {"path": "папка", "pattern": "*"}),
                  ("grep", {"path": "папка", "pattern": "RECOVERY-CONTENT", "literal": True})]
        for tool, args in checks:
            with self.subTest(tool=tool):
                code, out, err, req = self.run_calls([call("probe", tool, args), wire.answer(FINAL)])
                self.assertNotIn(secret, out + err + str(req))
                if code == 0:
                    text = fixture.results(req[-1])["probe"]
                    if not text.lower().startswith("error"):
                        self.assertNotIn(backup.name, text)
                        self.assertNotIn(".zarya-recovery", text)
                self.assertEqual(backup.read_text(encoding="utf-8"), secret)

    def test_changed_inode_or_content_after_read_is_rejected(self):
        for change in ("inode", "content"):
            for kind in ("write", "edit"):
                with self.subTest(change=change, kind=kind):
                    original = self.path.read_bytes()
                    external = original if change == "inode" else b"external edit\n"
                    def mutate():
                        if change == "inode":
                            other = self.path.with_name("external-copy.txt")
                            other.write_bytes(external)
                            os.replace(other, self.path)
                        else:
                            self.path.write_bytes(external)
                        args = ({"path": self.doc, "content": "bad"} if kind == "write"
                                else edit(self.doc, "needle", "bad"))
                        return wire.http(call("change", kind, args))
                    code, out, err, req = self.run_calls(
                        [call("r", "read", {"path": self.doc}), mutate, wire.answer(FINAL)])
                    self.assertEqual(code, 0, (out, err))
                    self.assertTrue(fixture.results(req[-1])["change"].lower().startswith("error"))
                    self.assertEqual(self.path.read_bytes(), external)
                    self.path.write_bytes(original)

    def test_read_does_not_authorize_later_interactive_task(self):
        before = self.path.read_bytes()
        replies = [call("r", "read", {"path": self.doc}), wire.answer("FIRST-DONE"),
                   call("w", "write", {"path": self.doc, "content": "bad"}), wire.answer("SECOND-DONE")]
        code, out, err, req = self.execute(["--allow-edit", self.doc, "--interactive"], replies,
                                           "first task\n/build second task\n/exit\n")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 4)
        self.assertTrue(fixture.results(req[-1])["w"].lower().startswith("error"))
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_batch_is_rejected_without_any_effect(self):
        allowed = ("good", "write", {"path": self.doc, "content": "bad"})
        bad = [("outside", "edit", edit("outside-scope.txt", "a", "b")),
               ("bad-schema", "write", {"path": self.doc, "content": "bad", "extra": 1}),
               ("bad-edit", "edit", {"path": self.doc, "edits": [{"oldText": 2}]}),
               ("bash", "bash", {"command": "true"})]
        before = self.snapshot()
        for item in bad:
            with self.subTest(item=item[0]):
                code, out, err, req = self.run_calls([
                    call("ready", "read", {"path": self.doc}),
                    create.batch(allowed, item), wire.answer(FINAL)])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(len(req), 2)
                self.assertFalse(fixture.results(req[-1])["ready"].startswith("error"))
                self.assertEqual(self.snapshot(), before)

    def test_incompatible_modes_rejected_before_model_contact(self):
        modes = [("--read-only",), ("--private",), ("--no-session", "--save-session", "saved"),
                 ("--resume", "saved")]
        before = self.snapshot()
        for mode in modes:
            with self.subTest(mode=mode):
                code, out, err, req = self.run_calls([], *mode)
                self.assertNotEqual(code, 0, (out, err))
                self.assertFalse(req)
                self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    if not path.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixReplace.exe = path.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
