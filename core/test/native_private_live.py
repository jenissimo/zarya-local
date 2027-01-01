# SPDX-License-Identifier: Apache-2.0
"""Private live-stream cancellation in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_private_live.py path/to/zarya.exe

Reuses the held-open loopback SSE fixture. No external model or internet
service is used. Each test owns an isolated temporary project and home.
"""
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_live as live
import native_terminal as tty


PRIVATE_QUESTION = "private-cancelled-question-401"
PRIVATE_PARTIAL = "private-partial-answer-402"
PRIVATE_REASON = "private-hidden-reasoning-403"
QUEUED = "private-queued-input-404"
NEXT_PRIVATE = "private-fresh-question-405"
PRIVATE_ANSWER = "private-fresh-answer-406"
PROJECT_BEFORE = "project-before-private-407"
PROJECT_AFTER = "project-after-private-408"
PROJECT_ANSWER = "project-answer-409"
CANCELLED_ROW = live.CANCELLED_ROW


class PrivateLive(unittest.TestCase):
    setUp = live.Live.setUp
    tearDown = live.Live.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    stream = live.Live.stream
    opened = live.Live.opened
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams
    session_bytes = live.Live.session_bytes

    def start_mode(self, nested):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*(() if nested else ("--private",)))
        self.expect(app, "local history" if nested else "Private chat keeps no local history")
        if not nested:
            self.expect(app, "ZARYA")
        return app

    def test_local_recall_only_keeps_completed_questions_and_clear_empties_it(self):
        first, second, last = self.stream(), self.stream(), self.stream()
        app = self.start_mode(False)
        app.key("recall-this-private-question\r")
        self.completed_answer(first, "stored-in-ram")
        self.expect(app, "stored-in-ram")
        app.key("\x1b[A!\r")
        self.completed_answer(second, "recalled-in-ram")
        self.expect(app, "recalled-in-ram")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "recall-this-private-question!")
        app.key("/clear\r")
        self.expect(app, lambda screen: "/clear" in screen.rsplit("recalled-in-ram", 1)[-1]
                    and "›" in screen.rsplit("/clear", 1)[-1])
        app.key("\x1b[Afresh\r")
        self.completed_answer(last, "empty-again")
        self.expect(app, "empty-again")
        messages = self.live_requests[-1]["messages"]
        self.assertEqual(messages[-1]["content"], "fresh")
        self.assertNotIn("recall-this-private-question", str(messages))
        self.finish(app)
        self.assertFalse(self.files())

    def exercise(self, nested, key, partial):
        before = self.stream() if nested else None
        first = self.stream()
        interrupted = self.stream()
        following = self.stream()
        after = self.stream() if nested else None
        app = self.start_mode(nested)

        if nested:
            app.key("/build " + PROJECT_BEFORE + "\r")
            self.completed_answer(before, "public-before-answer")
            self.expect(app, "public-before-answer")
            paths = self.files()
            self.assertEqual(len(paths), 1)
            session = paths[0]
            prior = session.read_bytes()
            app.key("/private\r")
            self.expect(app, "ZARYA PRIVATE")
        else:
            session = None
            prior = b""
            self.assertFalse(self.files())

        app.key("earlier-private-question\r")
        self.completed_answer(first, "earlier-private-answer")
        self.expect(app, "earlier-private-answer")
        app.key(PRIVATE_QUESTION + "\r")
        self.opened(interrupted)
        private_request = self.live_requests[-1]
        self.assertEqual(private_request["messages"][-1]["content"], PRIVATE_QUESTION)
        self.assertNotIn("tools", private_request)
        self.assertNotIn(PROJECT_BEFORE, str(private_request["messages"]))
        if partial:
            interrupted.send(wire.event({"reasoning_content": PRIVATE_REASON,
                                         "content": PRIVATE_PARTIAL, "zarya_tokens": 3}))
            self.expect(app, lambda screen: "Answering" in screen.rsplit("earlier-private-answer", 1)[-1])
        self.expect(app, "Esc stop")

        # This text is entered while the socket remains open. It must not be
        # submitted now or replayed into the next private prompt after cancel.
        requests_before = len(self.live_requests)
        app.key(QUEUED + "\r")
        threading.Event().wait(0.2)
        self.assertEqual(len(self.live_requests), requests_before)
        app.key(key)
        self.expect(app, "Generation cancelled")
        self.assertTrue(app.alive(), app.screen())
        interrupted.finish()
        if session is not None:
            self.assertEqual(session.read_bytes(), prior, "private cancellation changed the project journal")
        else:
            self.assertFalse(self.files())

        app.key(NEXT_PRIVATE + "\r")
        self.completed_answer(following, PRIVATE_ANSWER)
        self.expect(app, PRIVATE_ANSWER)
        next_request = self.live_requests[-1]
        self.assertNotIn("tools", next_request)
        self.assertEqual(next_request["messages"][-1]["content"], NEXT_PRIVATE)
        visible_history = str(next_request["messages"])
        self.assertIn("earlier-private-question", visible_history)
        self.assertIn("earlier-private-answer", visible_history)
        for forbidden in (PRIVATE_QUESTION, PRIVATE_PARTIAL, PRIVATE_REASON, QUEUED, CANCELLED_ROW):
            self.assertNotIn(forbidden, visible_history)
        self.assertEqual(len(self.live_requests), requests_before + 1,
                         "queued input or cancellation caused an extra model request")

        if nested:
            self.assertEqual(session.read_bytes(), prior, "private follow-up changed the project journal")
            app.key("/back\r")
            # The private warning contains "no local history". Wait for
            # the actual project prompt after the private reply.
            self.expect(app, lambda screen: "ZARYA   project edits" in screen.rsplit(PRIVATE_ANSWER, 1)[-1]
                        and "›" in screen.rsplit("ZARYA   project edits", 1)[-1])
            app.key("/build " + PROJECT_AFTER + "\r")
            self.completed_answer(after, PROJECT_ANSWER)
            self.expect(app, PROJECT_ANSWER)
            project = self.live_requests[-1]
            self.assertEqual(project["messages"][-1]["content"], PROJECT_AFTER)
            self.assertIn("tools", project)
            self.assertIn(PROJECT_BEFORE, str(project["messages"]))
            for forbidden in (PRIVATE_QUESTION, PRIVATE_PARTIAL, PRIVATE_REASON, QUEUED,
                              "earlier-private-", NEXT_PRIVATE, PRIVATE_ANSWER, CANCELLED_ROW):
                self.assertNotIn(forbidden, str(project["messages"]))
        self.finish(app)
        self.assertEqual(len(self.live_requests), 5 if nested else 3)
        if nested:
            self.assertEqual(self.files(), [session])
            journal = session.read_bytes()
            self.assertIn(PROJECT_BEFORE.encode(), journal)
            self.assertIn(PROJECT_AFTER.encode(), journal)
            for forbidden in (PRIVATE_QUESTION, PRIVATE_PARTIAL, PRIVATE_REASON, QUEUED,
                              "earlier-private-", NEXT_PRIVATE, PRIVATE_ANSWER, CANCELLED_ROW, "Generation cancelled"):
                self.assertNotIn(forbidden.encode(), journal)
        else:
            self.assertFalse(self.files(), "--private must not create a project session")


def private_case(nested, key, partial):
    def test(self):
        self.exercise(nested, key, partial)
    return test


# Exercise both cancellation keys on both silent and partially generated SSE
# in each entry mode. Each generated method gets a fresh fixture via setUp.
for _nested in (True, False):
    for _key, _key_name in (("\x1b", "escape"), ("\x03", "ctrl_c")):
        for _partial in (False, True):
            _entry = "nested" if _nested else "flag"
            _stream = "partial" if _partial else "silent"
            setattr(PrivateLive, f"test_{_entry}_{_key_name}_{_stream}", private_case(_nested, _key, _partial))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    PrivateLive.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
