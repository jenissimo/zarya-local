# SPDX-License-Identifier: Apache-2.0
"""Project subagent streams and cancellation in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_crew_live.py path/to/zarya.exe

The model is a controlled loopback SSE fixture. All projects and journals are
in a temporary directory; no real model, external service, GPU or shell is used.
"""
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_live as live

CHILD_THOUGHT = "CREW_SECRET_REASONING_76123"
CHILD_PARTIAL = "CREW_SECRET_PARTIAL_76124"
CHILD_REPORT = "CREW_PRIVATE_REPORT_76125"
PRIVATE_QUESTION = "CREW_PRIVATE_QUESTION_76126"


class CrewLive(unittest.TestCase):
    tearDown = live.Live.tearDown
    terminal = live.Live.terminal
    expect = live.Live.expect
    finish = live.Live.finish
    files = live.Live.files
    stream = live.Live.stream
    opened = live.Live.opened
    start = live.Live.start
    completed_answer = live.Live.completed_answer
    session_bytes = live.Live.session_bytes
    release_streams = live.Live.release_streams

    def setUp(self):
        live.Live.setUp(self)
        self.raw = []
        import console
        old = console.Grid.feed
        captured = self.raw
        def capture(grid, data):
            captured.append(data)
            return old(grid, data)
        patcher = patch.object(console.Grid, "feed", capture)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, plan, key, name, args):
        part = agent.function(0, key, name, json.dumps(args, ensure_ascii=False))
        plan.send(wire.event({"tool_calls": [part]}) + agent.TOOL_END + wire.DONE)
        plan.finish()

    def child_schema(self, request):
        tools = request.get("tools", [])
        names = {item["function"]["name"] for item in tools}
        self.assertEqual(names, {"read", "ls", "find", "grep"}, names)
        self.assertNotIn("subagent", names)
        self.assertNotIn("write", names)
        self.assertNotIn("bash", names)

    def wait_prompt(self, app, marker):
        self.expect(app, lambda screen: marker in screen and "›" in screen.rsplit(marker, 1)[-1])

    def cancel_child(self, key, *, before_headers=False):
        parent = self.stream()
        child = self.stream(hold_headers=before_headers)
        follow = self.stream()
        app = self.start()
        app.key("/build Inspect with scout\r")
        self.opened(parent)
        self.call(parent, "parent-scout", "subagent", {"agent": "scout", "task": "Inspect the fixture."})
        self.assertTrue(child.arrived.wait(5), "child never sent its own request")
        if before_headers:
            self.assertFalse(child.opened.is_set())
        else:
            self.opened(child)
            child.send(wire.event({"reasoning_content": CHILD_THOUGHT, "content": CHILD_PARTIAL, "zarya_tokens": 5}))
        self.child_schema(self.live_requests[1])
        self.expect(app, "Esc stop")
        app.key(key)
        self.wait_prompt(app, "Generation cancelled")
        self.assertTrue(app.alive())
        self.assertEqual(len(self.live_requests), 2)
        # A late well-formed child completion cannot commit partial output or
        # resume the parent model after cancellation.
        child.queue.put((wire.event({"content": "late child response"}) + wire.STOP + wire.DONE, threading.Event()))
        child.finish()
        app.key("Next independent task\r")
        self.completed_answer(follow, "Independent task complete")
        self.expect(app, "Independent task complete")
        self.assertEqual(len(self.live_requests), 3)
        messages = self.live_requests[-1]["messages"]
        self.assertEqual([m["content"] for m in messages if m.get("role") == "user"][-1], "Next independent task")
        self.assertNotIn(CHILD_PARTIAL, str(messages))
        self.assertNotIn(CHILD_THOUGHT, str(messages))
        self.finish(app)
        self.assertEqual(len(self.files()), 1, "child must not create its own session")
        self.assertNotIn(CHILD_PARTIAL.encode(), self.session_bytes())
        self.assertNotIn(CHILD_THOUGHT.encode(), self.session_bytes())
        self.assertNotIn(CHILD_PARTIAL, "".join(self.raw))
        self.assertNotIn(CHILD_THOUGHT, "".join(self.raw))

    def test_escape_cancels_child_with_partial_response(self):
        self.cancel_child("\x1b")

    def test_ctrl_c_cancels_child_before_headers(self):
        self.cancel_child("\x03", before_headers=True)

    def test_child_refuses_forged_write_then_reports_to_parent(self):
        parent, child, retry, answer = (self.stream() for _ in range(4))
        app = self.start()
        app.key("/build Delegate a read-only inspection\r")
        self.opened(parent)
        self.call(parent, "parent-scout", "subagent", {"agent": "scout", "task": "Inspect the fixture."})
        self.opened(child)
        self.child_schema(self.live_requests[1])
        child.send(wire.event({"reasoning_content": CHILD_THOUGHT, "zarya_tokens": 2}))
        self.call(child, "forged-write", "write", {"path": "crew-forbidden.txt", "content": "MUST_NOT_WRITE"})
        self.opened(retry)
        self.child_schema(self.live_requests[2])
        result = [m.get("content", "") for m in self.live_requests[2]["messages"] if m.get("role") == "tool"]
        self.assertTrue(result and any("error" in str(text).lower() for text in result), result)
        self.assertFalse((self.work / "crew-forbidden.txt").exists())
        retry.send(wire.answer(CHILD_REPORT))
        retry.finish()
        self.opened(answer)
        parent_results = [m.get("content", "") for m in self.live_requests[3]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any(CHILD_REPORT in str(text) for text in parent_results), parent_results)
        answer.send(wire.answer("Parent inspection finished"))
        answer.finish()
        self.expect(app, "Parent inspection finished")
        self.assertEqual(len(self.live_requests), 4)
        self.finish(app)
        self.assertEqual(len(self.files()), 1)
        self.assertNotIn(CHILD_THOUGHT, "".join(self.raw))
        self.assertNotIn(CHILD_THOUGHT.encode(), self.session_bytes())
        self.assertNotIn(CHILD_REPORT, "".join(self.raw), "child's raw report belongs to the parent tool result")

    def test_private_after_cancel_is_independent_and_return_to_project(self):
        self.env["ZARYA_TUI"] = "1"
        parent, child, private, follow = (self.stream() for _ in range(4))
        app = self.start()
        app.key("/build Run scout before private\r")
        self.opened(parent)
        self.call(parent, "private-scout", "subagent", {"agent": "scout", "task": "Inspect."})
        self.opened(child)
        child.send(wire.event({"reasoning_content": CHILD_THOUGHT, "content": CHILD_PARTIAL}))
        self.expect(app, "Esc stop")
        app.key("\x1b")
        # The full-screen prompt redraws the persistent cancellation row.
        self.wait_prompt(app, "Task cancelled")
        child.finish()
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key(PRIVATE_QUESTION + "\r")
        self.completed_answer(private, "Private reply")
        self.expect(app, "Private reply")
        private_body = self.live_requests[2]
        self.assertNotIn("tools", private_body)
        self.assertNotIn(CHILD_PARTIAL, str(private_body))
        app.key("/back\r")
        self.expect(app, lambda screen: "ZARYA   " in screen and "PRIVATE" not in screen and "›" in screen)
        app.key("Project after private\r")
        self.completed_answer(follow, "Project reply")
        self.expect(app, "Project reply")
        self.assertNotIn(PRIVATE_QUESTION, str(self.live_requests[-1]))
        self.finish(app)
        self.assertEqual(len(self.files()), 1)
        self.assertNotIn(PRIVATE_QUESTION.encode(), self.session_bytes())
        self.assertNotIn(CHILD_PARTIAL.encode(), self.session_bytes())

    def test_failed_child_does_not_replace_last_successful_previous_report(self):
        root, first, after_first, failed, after_failed, final_child, final_parent = (
            self.stream() for _ in range(7))
        app = self.start()
        app.key("/build Inspect successive reports\r")
        self.opened(root)
        self.call(root, "scout-one", "subagent", {"agent": "scout", "task": "First inspection"})
        self.opened(first)
        first.send(wire.answer("PREVIOUS_REPORT_76127"))
        first.finish()
        self.opened(after_first)
        self.call(after_first, "scout-two", "subagent", {"agent": "scout", "task": "Inspection that fails"})
        self.opened(failed)
        # An invalid child answer is a child failure, not a successful report.
        failed.send(b'data: {"error":{"message":"CHILD_FAILURE_76128"}}\r\n\r\n')
        failed.finish()
        self.opened(after_failed)
        self.call(after_failed, "scout-three", "subagent", {"agent": "scout", "task": "Continue: {previous}"})
        self.opened(final_child)
        child_messages = str(self.live_requests[5]["messages"])
        self.assertIn("PREVIOUS_REPORT_76127", child_messages)
        self.assertNotIn("CHILD_FAILURE_76128", child_messages)
        final_child.send(wire.answer("Final child complete"))
        final_child.finish()
        self.opened(final_parent)
        final_parent.send(wire.answer("Reports complete"))
        final_parent.finish()
        self.expect(app, "Reports complete")
        self.finish(app)
        self.assertEqual(len(self.files()), 1)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    CrewLive.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
