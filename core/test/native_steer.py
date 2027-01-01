# SPDX-License-Identifier: Apache-2.0
"""Exercise interactive steering over loopback SSE in a real Windows ConPTY.

    python -B -X utf8 core/test/native_steer.py /path/to/zarya.exe
"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_live as live
import native_plugin_dialog as plugin
import native_terminal as tty


UP = "\x1b[A"
FIRST = "STEER-FIRST-410"
SECOND = "STEER-SECOND-411"
ANSWER = "STEER-ANSWER-412"
PARTIAL = "STEER-PARTIAL-413"
FINAL = "STEER-FINAL-414"


def tool_batch(*calls):
    items = [agent.function(i, ident, name, json.dumps(args, ensure_ascii=False))
             for i, (ident, name, args) in enumerate(calls)]
    return wire.event({"tool_calls": items}) + agent.TOOL_END + wire.DONE


class NativeSteer(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    stream = live.Live.stream
    opened = live.Live.opened
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams
    tearDown = live.Live.tearDown

    def setUp(self):
        live.Live.setUp(self)
        self.env["ZARYA_TUI"] = "1"

    def start(self, *flags):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*flags)
        if self.env["ZARYA_TUI"] == "0":
            self.expect(app, "local history")
        else:
            self.expect(app, "ZARYA")
            self.expect(app, "›")
        return app

    def send_queued(self, app, text, count):
        app.key(text)
        self.expect(app, "Steer")
        self.expect(app, text)
        app.key("\r")
        self.expect(app, f"Queued {count}")

    def messages(self):
        return [m for path in self.files() for m in fixture.messages(path)]

    def test_completed_answer_then_fifo_queued_user_messages(self):
        initial, follow = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("main question\r")
        self.opened(initial)
        self.send_queued(app, FIRST, 1)
        self.send_queued(app, SECOND, 2)
        self.assertEqual(len(self.live_requests), 1)
        initial.send(wire.answer(ANSWER))
        initial.finish()
        self.opened(follow)
        rows = self.live_requests[1]["messages"]
        tail = [(row["role"], row.get("content")) for row in rows[-3:]]
        self.assertEqual(tail, [("assistant", ANSWER), ("user", FIRST), ("user", SECOND)])
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)
        saved = [(row["role"], row.get("content")) for row in self.messages()]
        self.assertEqual(saved[-4:], [("assistant", ANSWER), ("user", FIRST),
                                      ("user", SECOND), ("assistant", FINAL)])

    def test_fifo_after_all_results_in_tool_batch(self):
        initial, follow = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("inspect fixtures\r")
        self.opened(initial)
        self.send_queued(app, FIRST, 1)
        initial.send(tool_batch(("read-steer", "read", {"path": self.file}),
                                ("ls-steer", "ls", {"path": "."})))
        initial.finish()
        self.opened(follow)
        rows = self.live_requests[1]["messages"]
        assistant, first, second, queued = rows[-4:]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual([c["id"] for c in assistant["tool_calls"]], ["read-steer", "ls-steer"])
        self.assertEqual([(first["role"], first["tool_call_id"]),
                          (second["role"], second["tool_call_id"])],
                         [("tool", "read-steer"), ("tool", "ls-steer")])
        self.assertEqual((queued["role"], queued["content"]), ("user", FIRST))
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)

    def test_empty_enter_hurries_without_partial_reply(self):
        initial, follow = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("interrupt generation\r")
        self.opened(initial)
        initial.send(wire.event({"content": PARTIAL}))
        self.send_queued(app, FIRST, 1)
        # The visible queue confirms the first Enter has been processed.
        app.key("\r")
        self.opened(follow)
        initial.finish()
        rows = self.live_requests[-1]["messages"]
        self.assertEqual(rows[-1]["content"], FIRST)
        self.assertNotIn(PARTIAL, str(rows))
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)
        self.assertNotIn(PARTIAL, str(self.messages()))

    def test_broken_stream_recovers_updates_only_on_the_operators_console(self):
        initial = self.stream()
        app = self.start("--read-only")
        app.key("connection test\r")
        self.opened(initial)
        self.send_queued(app, FIRST, 1)
        app.key(SECOND)
        self.expect(app, SECOND)
        initial.send(wire.event({"content": PARTIAL}))
        initial.finish()
        self.expect(app, "Undelivered update: " + FIRST)
        self.expect(app, "Unsubmitted draft: " + SECOND)
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(len(self.live_requests), 1)
        for text in [FIRST, SECOND, PARTIAL]:
            self.assertNotIn(text, str(self.messages()))

    def test_queued_correction_blocks_stale_write_in_build_mode(self):
        initial, follow = self.stream(), self.stream()
        target = self.work / "stale-steer-write.txt"
        app = self.start()
        app.key("/build make a file\r")
        self.opened(initial)
        self.send_queued(app, FIRST, 1)
        initial.send(agent.call("stale-write", "write", {"path": target.name, "content": "wrong"}))
        initial.finish()
        self.opened(follow)
        rows = self.live_requests[-1]["messages"]
        assistant, result, correction = rows[-3:]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["tool_calls"][0]["id"], "stale-write")
        self.assertEqual((result["role"], result["tool_call_id"]), ("tool", "stale-write"))
        self.assertIn("operator supplied a correction", result["content"].lower())
        self.assertEqual((correction["role"], correction["content"]), ("user", FIRST))
        self.assertFalse(target.exists())
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)
        self.assertFalse(target.exists())

    def test_unicode_queue_with_motion_disabled(self):
        self.env["ZARYA_MOTION"] = "0"
        initial, follow = self.stream(), self.stream()
        correction = "Проверь кириллицу и эмодзи 🐈🐾"
        app = self.start("--read-only")
        app.key("unicode question\r")
        self.opened(initial)
        self.send_queued(app, correction, 1)
        initial.send(wire.answer(ANSWER))
        initial.finish()
        self.opened(follow)
        self.assertEqual(self.live_requests[-1]["messages"][-1],
                         {"role": "user", "content": correction})
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)
        self.assertIn(correction, [m.get("content") for m in self.messages()])

    def test_up_recalls_last_queued_message_and_unsent_draft_survives(self):
        initial = self.stream()
        app = self.start("--read-only")
        app.key("recall queue\r")
        self.opened(initial)
        self.send_queued(app, FIRST, 1)
        app.key(UP)
        self.expect(app, FIRST)
        initial.send(wire.answer(ANSWER))
        initial.finish()
        self.expect(app, ANSWER)
        self.expect(app, FIRST)
        self.assertEqual(len(self.live_requests), 1)
        # Escape clears the restored, unsubmitted draft before exiting.
        app.key("\x1b")
        self.expect(app, lambda screen: FIRST not in screen and "›" in screen)
        self.finish(app)
        self.assertNotIn(FIRST, str(self.messages()))

    def test_line_mode_unsent_draft_returns_after_answer(self):
        self.env["ZARYA_TUI"] = "0"
        initial = self.stream()
        app = self.start("--read-only")
        app.key("plain prompt\r")
        self.opened(initial)
        app.key(FIRST)
        self.expect(app, "Steer")
        self.expect(app, FIRST)
        initial.send(wire.answer(ANSWER))
        initial.finish()
        self.expect(app, ANSWER)
        self.expect(app, FIRST)
        self.assertEqual(len(self.live_requests), 1)
        app.key("\x1b")
        self.finish(app)
        self.assertNotIn(FIRST, str(self.messages()))

    def test_escape_and_ctrl_c_cancel_and_discard_queued_message(self):
        for cancel in ("\x1b", "\x03"):
            with self.subTest(cancel=repr(cancel)):
                initial, follow = self.stream(), self.stream()
                app = self.start("--read-only", "--no-session")
                app.key("cancel this task\r")
                self.opened(initial)
                self.send_queued(app, FIRST, 1)
                app.key(cancel)
                self.expect(app, "Task cancelled")
                initial.finish()
                app.key("fresh task\r")
                self.completed_answer(follow, FINAL)
                self.expect(app, FINAL)
                self.assertNotIn(FIRST, str(self.live_requests[-1]["messages"]))
                self.finish(app)

    def test_slash_commands_cannot_switch_or_approve_during_generation(self):
        initial, follow = self.stream(), self.stream()
        app = self.start("--read-only")
        app.key("ordinary task\r")
        self.opened(initial)
        for command in ("/private", "/approve"):
            app.key(command + "\r")
            self.expect(app, "Wait for prompt")
        self.assertEqual(len(self.live_requests), 1)
        self.assertNotIn("PRIVATE", app.screen())
        initial.send(wire.answer(ANSWER))
        initial.finish()
        self.expect(app, ANSWER)
        app.key("fresh task\r")
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        rows = self.live_requests[-1]["messages"]
        self.assertNotIn("/private", str(rows))
        self.assertNotIn("/approve", str(rows))
        self.finish(app)

    def test_correction_waits_for_scout_result_and_reaches_lead(self):
        parent, child, follow = self.stream(), self.stream(), self.stream()
        report = "SCOUT-STEER-REPORT-416"
        app = self.start()
        app.key("/build Inspect with scout\r")
        self.opened(parent)
        parent.send(agent.call("scout-call-416", "subagent",
                               {"agent": "scout", "task": "Inspect the project."}))
        parent.finish()
        self.opened(child)
        self.send_queued(app, FIRST, 1)
        self.assertNotIn(FIRST, str(self.live_requests[1]["messages"]))
        child.send(wire.answer(report))
        child.finish()
        self.opened(follow)
        assistant, result, correction = self.live_requests[2]["messages"][-3:]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["tool_calls"][0]["id"], "scout-call-416")
        self.assertEqual((result["role"], result["tool_call_id"]), ("tool", "scout-call-416"))
        self.assertIn(report, result["content"])
        self.assertEqual((correction["role"], correction["content"]), ("user", FIRST))
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)

    def test_cancelled_lua_call_cannot_reuse_old_arguments(self):
        self.lua = self.root / "trusted-profile"
        self.lua.mkdir()
        self.env["ZARYA_LUA"] = str(self.lua.resolve())
        self.target = self.work / "created-by-plugin.txt"
        # Use the same trusted profile and writer as native_plugin_dialog.
        self.install = lambda source: plugin.PluginDialog.install(self, source)
        plugin.PluginDialog.writer(self)
        parent, retry, follow = self.stream(), self.stream(), self.stream()
        app = self.start()
        app.key("/build Create a note\r")
        self.opened(parent)
        self.send_queued(app, FIRST, 1)
        parent.send(agent.call("old-plugin", "make_note", {"content": "OLD-CONTENT-417"}))
        parent.finish()
        self.opened(retry)
        rows = self.live_requests[1]["messages"]
        assistant, result, correction = rows[-3:]
        self.assertEqual(assistant["tool_calls"][0]["id"], "old-plugin")
        self.assertEqual((result["role"], result["tool_call_id"]), ("tool", "old-plugin"))
        self.assertIn("operator supplied a correction", result["content"].lower())
        self.assertEqual((correction["role"], correction["content"]), ("user", FIRST))
        self.assertFalse(self.target.exists())
        retry.send(agent.call("new-plugin", "make_note", {"content": "NEW-CONTENT-418"}))
        retry.finish()
        self.opened(follow)
        result = plugin.PluginDialog.result(self.live_requests[2], "new-plugin")
        self.assertFalse(result.lower().startswith("error"), result)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "NEW-CONTENT-418")
        self.completed_answer(follow, FINAL)
        self.expect(app, FINAL)
        self.finish(app)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "NEW-CONTENT-418")

    def test_typed_approval_never_approves_intent(self):
        initial = self.stream()
        app = self.start()
        app.key("/intent propose a file\r")
        self.opened(initial)
        app.key("/approve\r")
        self.expect(app, "Wait for prompt")
        initial.send(wire.answer("PROPOSAL-STEER-415"))
        initial.finish()
        self.expect(app, "Intent")
        self.assertEqual(len(self.live_requests), 1)
        self.assertFalse((self.work / "unapproved-steer.txt").exists())
        app.key("/cancel\r")
        self.expect(app, "›")
        self.finish(app)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeSteer.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
