# SPDX-License-Identifier: Apache-2.0
"""Contract regressions for safe interactive undo and redo.

    python -B -X utf8 core/test/native_undo_parity.py path/to/zarya.exe

The operator UI is expected to show the affected path and an explicit numbered
confirmation, with 1 meaning accept and Esc meaning cancel. The project and
loopback model are disposable; no system or user project is touched.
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
import native_console as fixture
import native_terminal as tty


class UndoParity(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    tearDown = wire.Chat.tearDown

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = changes.Replies()
        self.env.pop("ZARYA_TRACE", None)
        # A protected checkpoint must be complete for an undo candidate.
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.store = self.home / "iterations" / sha256(str(self.work.resolve()).lower().encode()).hexdigest()
        self.target = self.work / "undo-created.txt"

    def start_created_file(self, *, save=False):
        self.responses.extend([wire.http(agent.call("create", "write", {
            "path": self.target.name, "content": "AGENT-CONTENT\n"})),
            wire.http(wire.answer("TASK-COMPLETE-781D"))])
        app = self.terminal("--protect") if save else self.terminal("--protect", "--no-session")
        self.expect(app, "local history" if save else "in memory")
        app.key("/build create the test file\r")
        self.expect(app, "TASK-COMPLETE-781D")
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)
        return app

    def undo_confirmation(self, app, path):
        self.confirmation(app, "undo", path)

    def confirmation(self, app, command, path):
        seen = len(self.requests)
        app.key("/" + command + "\r")
        def showing(screen):
            # An older prompt is still in scrollback. Wait until the latest
            # command's own review is fully visible before supplying input.
            lower = screen.lower().rsplit("›", 1)[-1]
            return ("confirm " + command in lower and path.lower() in lower and "esc cancels" in lower)
        self.assertTrue(app.until(showing, 6), command + " did not offer explicit confirmation:\n" + app.screen())
        self.assertEqual(len(self.requests), seen, command + " may not contact the model")

    def apply(self, app, command, path, outcome):
        seen = len(self.requests)
        self.confirmation(app, command, path)
        app.key("1\r")
        marker = command.capitalize() + " complete"
        def finished(screen):
            return (screen.rfind("›") > screen.rfind(marker) > screen.lower().rfind("confirm " + command)
                    and outcome())
        self.assertTrue(app.until(finished, 6), app.screen())
        self.assertEqual(len(self.requests), seen, command + " may not contact the model")

    def replace_identity(self, path):
        # Preserve bytes while replacing the inode, rather than modifying in place.
        data = path.read_bytes()
        prior = path.stat().st_ino
        replacement = path.with_name("undo-substitution.tmp")
        replacement.write_bytes(data)
        os.replace(replacement, path)
        self.assertEqual(path.read_bytes(), data)
        self.assertNotEqual(path.stat().st_ino, prior, "fixture did not replace the file identity")

    def rejected(self, app):
        def refused(screen):
            lower = screen.lower()
            return "›" in screen and any(word in lower for word in ("changed", "conflict", "stale", "unavailable"))
        self.assertTrue(app.until(refused, 6), "Unsafe operation was not rejected:\n" + app.screen())

    def test_create_undo_redo_undo(self):
        app = self.start_created_file()
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.assertFalse(self.target.exists())
        self.apply(app, "redo", self.target.name, lambda: self.target.exists())
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_redo_survives_restart_without_model(self):
        app = self.start_created_file()
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.finish(app)
        self.assertFalse(self.target.exists())
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        self.apply(app, "redo", self.target.name, lambda: self.target.exists())
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_resume_after_undo_warns_without_rewriting_history(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.sessions = self.home / "sessions"
        marker = "Read current files before relying on saved tool results"
        app = self.start_created_file(save=True)
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.finish(app)
        saved, = self.files()
        previous = saved.read_bytes()
        self.assertNotIn(marker, self.requests[0][2]["messages"][0]["content"])
        self.responses.extend(wire.http(wire.answer(key)) for key in
                              ("CONTINUED-781D", "FRESH-781D", "REOPENED-781D"))
        app = self.terminal("-c")
        self.expect(app, "TASK-COMPLETE-781D")
        for command, result, resumed in (("", "CONTINUED-781D", True),
                                         ("/new", "FRESH-781D", False),
                                         ("/resume " + saved.name, "REOPENED-781D", True)):
            if command:
                app.key(command + "\r")
                # The banner already lists /new. Wait for the submitted
                # command and the *following* prompt, or a fast second
                # submit can correctly trigger the pasted-input guard.
                self.expect(app, lambda s: s.rfind("›") > s.rfind("› " + command) >= 0)
                self.assertNotIn("Queued input discarded", app.screen())
            app.key("/build check project\r")
            self.expect(app, result)
            messages = self.requests[-1][2]["messages"]
            self.assertEqual(marker in messages[0]["content"], resumed)
            self.assertNotIn(marker, messages[-1]["content"])
        self.finish(app)
        self.assertEqual(len(self.requests), 5)
        self.assertFalse(self.target.exists())
        self.assertTrue(saved.read_bytes().startswith(previous))
        self.assertNotIn(marker.encode(), saved.read_bytes())

    def test_next_project_request_rechecks_files_after_undo(self):
        app = self.start_created_file()
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.assertEqual(len(self.requests), 2)
        self.responses.append(wire.http(wire.answer("ADVISED-781D")))
        app.key("/build inspect again\r")
        self.expect(app, "ADVISED-781D")
        self.assertEqual(len(self.requests), 3)
        row = self.requests[-1][2]["messages"][-1]
        self.assertEqual(row["role"], "user")
        self.assertIn("Read current files", row["content"])
        self.assertIn("inspect again", row["content"])
        self.assertNotIn(self.target.name, row["content"])
        self.responses.append(wire.http(wire.answer("ONCE-781D")))
        app.key("/build another turn\r")
        self.expect(app, "ONCE-781D")
        self.assertNotIn("Read current files", self.requests[-1][2]["messages"][-1]["content"])
        self.finish(app)

    def test_private_commands_do_not_touch_project_or_reach_model(self):
        app = self.start_created_file()
        before = {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        for i, command in enumerate(("/undo", "/redo", "/diff --task"), start=1):
            app.key(command + "\r")
            self.expect(app, lambda screen: screen.count("only at the project prompt") >= i)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(before, {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()})
        self.finish(app)

    def test_full_screen_review_returns_to_chat(self):
        self.env["ZARYA_TUI"] = "1"
        self.responses.extend([
            wire.http(agent.call("write-tui", *changes.write(self.target.name, "tui"))),
            wire.http(wire.answer("FULLSCREEN-781D")),
        ])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "›")
        app.key("/build create from full screen\r")
        self.expect(app, "FULLSCREEN-781D")
        self.confirmation(app, "undo", self.target.name)
        app.key("1\r")
        self.expect(app, lambda screen: "Undo complete" in screen and "›" in screen)
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_new_task_replaces_old_redo_even_when_no_files_change(self):
        app = self.start_created_file()
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.responses.append(wire.http(wire.answer("NEXT-781D")))
        app.key("/build different task\r")
        self.expect(app, "NEXT-781D")
        app.key("/redo\r")
        self.expect(app, "Redo unavailable")
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.requests), 3)
        self.finish(app)

    def test_advancing_pages_is_not_consent_to_undo(self):
        paths = [self.work / f"project-{i:02}.txt" for i in range(11)]
        for i, path in enumerate(paths):
            self.responses.append(wire.http(agent.call(f"w-{i}", *changes.write(path.name, "test"))))
        self.responses.append(wire.http(wire.answer("PAGES-781D")))
        app = self.terminal("--protect", "--no-session", cols=100, rows=14)
        self.expect(app, "in memory")
        app.key("/build create test files\r")
        self.assertTrue(app.until("PAGES-781D", 12), app.screen())
        for cancel in (True, False):
            app.key("/undo\r")
            self.expect(app, lambda s: "Confirm undo (page 1)" in s and "Undo cancelled" not in s
                        and "next page" in s.rsplit("(page 1)", 1)[-1])
            first = app.screen()
            self.assertFalse(all(p.name in first for p in paths))
            app.key("1\r")
            self.expect(app, lambda s: "(page 2)" in s and "to confirm" in s.rsplit("(page 2)", 1)[-1])
            shown = first + app.screen()
            for path in paths:
                self.assertIn(path.name, shown)
                self.assertEqual(path.read_bytes(), b"test")
            if cancel:
                app.key("\x1b")
                self.expect(app, lambda s: s.rfind("›") > s.rfind("Undo cancelled") >= 0)
                self.assertTrue(all(p.read_bytes() == b"test" for p in paths))
                self.assertFalse(list(self.store.glob("undo-*.jsonl")))
            else:
                app.key("1\r")
                self.expect(app, "Undo complete")
                self.assertTrue(all(not p.exists() for p in paths))
            self.assertEqual(len(self.requests), len(paths) + 1)
        self.finish(app)

    def test_multiple_files_preflight_rejects_change_after_review(self):
        other = self.work / "other.txt"
        self.responses.extend([
            wire.http(agent.call("one", *changes.write(self.target.name, "one"))),
            wire.http(agent.call("two", *changes.write(other.name, "two"))),
            wire.http(wire.answer("TWO-781D")),
        ])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        app.key("/build two files\r")
        self.expect(app, "TWO-781D")
        self.confirmation(app, "undo", self.target.name)
        self.assertIn(other.name, app.screen())
        self.target.write_bytes(b"changed since approval")
        app.key("1\r")
        self.rejected(app)
        self.assertEqual(other.read_bytes(), b"two")
        self.assertEqual(self.target.read_bytes(), b"changed since approval")
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(list(self.store.glob("undo-*.jsonl")))
        self.finish(app)

    def test_corrupt_undo_state_refuses_redo_without_writing(self):
        app = self.start_created_file()
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        rows = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        session = next(row for row in rows if row.get("event") == "session")
        state = self.store / ("undo-" + session["undo_task"] + ".jsonl")
        self.assertTrue(state.is_file(), state)
        state.write_bytes(b"invalid undo-state fixture\n")
        damaged = state.read_bytes()
        app.key("/redo\r")
        def refused(screen):
            lower = screen.lower()
            return "›" in screen and any(word in lower for word in ("unavailable", "invalid", "damaged"))
        self.assertTrue(app.until(refused, 6), app.screen())
        self.assertFalse(self.target.exists())
        self.assertEqual(state.read_bytes(), damaged)
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_redirected_input_cannot_confirm_undo(self):
        app = self.start_created_file()
        self.finish(app)
        out, err = wire.Chat.client(self, "--protect", "--interactive", "--no-session",
                                    stdin="/undo\n/quit\n")
        self.assertTrue(any(word in (out + err).lower() for word in
                            ("interactive", "terminal", "unavailable", "cannot", "requires")), out + err)
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)

    def test_new_write_assignment_cannot_undo_or_redo_other_files(self):
        app = self.start_created_file()
        self.finish(app)
        app = self.terminal("--no-session", "--allow-write", "different.txt")
        self.expect(app, "in memory")
        app.key("/undo\r")
        self.expect(app, "Undo unavailable")
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.finish(app)
        app = self.terminal("--no-session", "--allow-write", self.target.name)
        self.expect(app, "in memory")
        self.apply(app, "undo", self.target.name, lambda: not self.target.exists())
        self.finish(app)
        app = self.terminal("--no-session", "--allow-write", "different.txt")
        self.expect(app, "in memory")
        app.key("/redo\r")
        self.expect(app, "Redo unavailable")
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_read_only_refuses_undo_and_redo(self):
        app = self.start_created_file()
        self.finish(app)
        app = self.terminal("--read-only", "--no-session")
        self.expect(app, "in memory")
        for command in ("undo", "redo"):
            app.key("/" + command + "\r")
            def refused(screen):
                lines = screen.lower().splitlines()
                return "›" in screen and any(command in line and any(word in line for word in
                    ("read-only", "read only", "unavailable", "requires", "disabled", "not available"))
                    for line in lines)
            self.assertTrue(app.until(refused, 6), app.screen())
            self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
            self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_replace_undo_redo_preserves_exact_bytes_and_neighbour(self):
        source = self.work / self.file
        original = source.read_bytes()
        neighbour = self.work / "human-neighbour.txt"
        neighbour.write_bytes(b"human before\r\n")
        def human_change():
            neighbour.write_bytes(b"human after\r\n")
            return wire.http(wire.answer("REPLACE-COMPLETE-781D"))
        self.responses.extend([wire.http(agent.call("edit", *changes.edit(self.file, ("before", "edited")))),
                               human_change])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        app.key("/build edit the fixture\r")
        self.expect(app, "REPLACE-COMPLETE-781D")
        edited = source.read_bytes()
        self.assertEqual(edited, original.replace(b"before", b"edited"))
        self.assertEqual(neighbour.read_bytes(), b"human after\r\n")
        self.apply(app, "undo", self.file, lambda: source.read_bytes() == original)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(neighbour.read_bytes(), b"human after\r\n")
        self.apply(app, "redo", self.file, lambda: source.read_bytes() == edited)
        self.assertEqual(source.read_bytes(), edited)
        self.assertEqual(neighbour.read_bytes(), b"human after\r\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_same_bytes_replacement_before_confirmation_is_rejected(self):
        app = self.start_created_file()
        self.replace_identity(self.target)
        app.key("/undo\r")
        self.rejected(app)
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_same_bytes_replacement_after_confirmation_is_rejected(self):
        app = self.start_created_file()
        self.undo_confirmation(app, self.target.name)
        self.replace_identity(self.target)
        app.key("1\r")
        self.rejected(app)
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_cancelled_undo_never_changes_files_or_calls_model(self):
        app = self.start_created_file()
        self.undo_confirmation(app, self.target.name)
        app.key("\x1b")
        # The active confirmation itself says "Esc cancels" and the old
        # /undo prompt is still visible. Sending /quit at that point races
        # the confirmation's mandatory flush of pre-existing keystrokes.
        self.assertTrue(app.until(lambda s: s.rfind("›") > s.rfind("Undo cancelled.") >= 0, 6), app.screen())
        self.assertEqual(self.target.read_bytes(), b"AGENT-CONTENT\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_external_edit_after_confirmation_prompt_is_not_deleted(self):
        app = self.start_created_file()
        self.undo_confirmation(app, self.target.name)
        # This edit arrives after the operator has been shown the plan. An
        # implementation that checks only during planning would delete it.
        self.target.write_bytes(b"HUMAN-EDIT-AFTER-REVIEW\n")
        app.key("1\r")
        def refused(screen):
            lower = screen.lower()
            return "›" in screen and any(word in lower for word in ("changed", "conflict", "stale"))
        self.assertTrue(app.until(refused, 6), "Stale plan was not rejected:\n" + app.screen())
        self.assertEqual(self.target.read_bytes(), b"HUMAN-EDIT-AFTER-REVIEW\n")
        self.assertEqual(len(self.requests), 2)
        self.finish(app)

    def test_corrupt_saved_object_never_overwrites_live_file(self):
        source = self.work / self.file
        original = source.read_bytes()
        self.responses.extend([wire.http(agent.call("edit", *changes.edit(self.file, ("before", "after-change")))),
                               wire.http(wire.answer("EDIT-COMPLETE-781D"))])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        app.key("/build change the file\r")
        self.expect(app, "EDIT-COMPLETE-781D")
        live = source.read_bytes()
        self.assertNotEqual(live, original)
        obj = self.store / "objects" / sha256(original).hexdigest()
        self.assertTrue(obj.is_file())
        obj.write_bytes(b"TAMPERED-SNAPSHOT-781D")
        app.key("/undo\r")
        def rejected(screen):
            lower = screen.lower()
            return "›" in screen and any(word in lower for word in ("damaged", "corrupt", "invalid", "unavailable"))
        self.assertTrue(app.until(rejected, 6), "Damaged checkpoint was not rejected:\n" + app.screen())
        self.assertEqual(source.read_bytes(), live)
        self.assertNotIn(b"TAMPERED-SNAPSHOT-781D", source.read_bytes())
        self.assertEqual(len(self.requests), 2)
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    UndoParity.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
