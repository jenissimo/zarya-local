# SPDX-License-Identifier: Apache-2.0
"""Live rhythm and project statistics in a real hidden Windows ConPTY.

    python -B -X utf8 core/test/native_rhythm.py path/to/zarya.exe

The controlled SSE peer binds only loopback, holds each response until released
and never loads a model. All projects and sessions are disposable.
"""
import json
import os
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_live as live


ACTIVITY = re.compile(r"Activity: think (\d+), code (\d+), answer (\d+), tool (\d+), hold (\d+)")
PEAK = re.compile(r"Peak pulse: (\d+)/1000")
RATE = re.compile(r"\b(?:[1-9]\d*)(?:\.\d+)?\s+tok/s\b")
METER = re.compile(r"\[[=.]{8}\]")
SECRET = "RHYTHM_REASONING_SECRET_7419"
ARGUMENT = "RHYTHM_ARG_SECRET_7420"
PARTIAL = "RHYTHM_CANCELLED_PARTIAL_7421"
DOCUMENT = "RHYTHM_READER_DOCUMENT_7422"
ANSWER = "RHYTHM_COMPLETE_7423"


class Rhythm(unittest.TestCase):
    terminal = live.Live.terminal
    expect = live.Live.expect
    finish = live.Live.finish
    files = live.Live.files
    stream = live.Live.stream
    opened = live.Live.opened
    release_streams = live.Live.release_streams
    tearDown = live.Live.tearDown

    def setUp(self):
        live.Live.setUp(self)
        # The line console lets us assert the complete /stats response as a
        # new output segment. Private/TUI isolation is covered in native_stats.
        self.env.pop("ZARYA_TUI", None)
        self.raw = []
        import console
        old = console.Grid.feed
        captured = self.raw
        def record(grid, data):
            captured.append(data)
            return old(grid, data)
        for patcher in (patch.object(console, "EXE", self.exe), patch.object(console.Grid, "feed", record)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self):
        app = self.terminal()
        self.expect(app, "local history")
        self.expect(app, "›")
        return app

    def mark(self, app):
        with app.heard:
            return len("".join(self.raw))

    def fresh(self, start):
        # Evaluated under app.heard by app.until.
        return "".join(self.raw)[start:]

    def command(self, app, text, marker):
        start = self.mark(app)
        app.key(text + "\r")
        self.expect(app, lambda screen: marker in self.fresh(start) and
                    "›" in self.fresh(start).split(marker, 1)[-1])

    def stats(self, app):
        start = self.mark(app)
        app.key("/stats\r")
        def ready(_screen):
            new = self.fresh(start)
            peak = PEAK.search(new)
            return bool(ACTIVITY.search(new) and peak and "›" in new[peak.end():])
        self.expect(app, ready)
        with app.heard:
            chunk = self.fresh(start)
        counts = tuple(map(int, ACTIVITY.search(chunk).groups()))
        peak = int(PEAK.search(chunk).group(1))
        self.assertLessEqual(peak, 1000)
        self.assertNotIn(SECRET, chunk)
        self.assertNotIn(ARGUMENT, chunk)
        return counts, peak, chunk

    def tool_call(self, stream, key, name, args):
        call = agent.function(0, key, name, json.dumps(args, ensure_ascii=False))
        stream.send(wire.event({"tool_calls": [call]}))
        stream.send(agent.TOOL_END + wire.DONE)
        stream.finish()

    def test_live_transitions_rate_tool_and_reader_hold_reset_on_new_and_resume(self):
        write, read, answer = self.stream(), self.stream(), self.stream()
        (self.work / "notes.md").write_text("# " + DOCUMENT + "\n\nReference.\n", encoding="utf-8")
        app = self.start()
        app.key("/build Exercise rhythm without exposing arguments\r")
        self.opened(write)
        self.expect(app, "Esc stop")
        write.send(wire.event({"reasoning_content": SECRET, "zarya_tokens": 10}))
        self.expect(app, "Thinking")
        self.expect(app, lambda screen: bool(METER.search(screen)))
        threading.Event().wait(0.4)  # Two rate samples must be at least 300 ms apart.
        write.send(wire.event({"reasoning_content": "more reasoning", "zarya_tokens": 40}))
        self.expect(app, lambda screen: bool(RATE.search(screen)))
        write.send(wire.event({"tool_progress": {"name": "write", "index": 0,
                                                  "tokens": 75, "draft_tokens": 20}}))
        self.expect(app, "Writing")
        threading.Event().wait(0.3)  # Leave a full host tick to observe code.
        write.send(wire.event({"tool_progress": {"name": "write", "index": 0,
                                                  "tokens": 100, "draft_tokens": 45}}))
        self.tool_call(write, "write-one", "write", {"path": "rhythm.txt", "content": ARGUMENT})

        self.opened(read)
        read.send(wire.event({"tool_progress": {"name": "read", "index": 0,
                                                 "tokens": 8, "draft_tokens": 4}}))
        self.expect(app, "Writing")
        self.tool_call(read, "read-one", "read", {"path": "rhythm.txt"})

        self.opened(answer)
        answer.send(wire.event({"content": "Response ", "zarya_tokens": 5}))
        self.expect(app, "Answering")
        threading.Event().wait(0.4)
        answer.send(wire.event({"content": ANSWER, "zarya_tokens": 40}))
        self.expect(app, lambda screen: "Answering" in screen and bool(RATE.search(screen)))
        answer.send(wire.STOP + wire.DONE)
        answer.finish()
        self.expect(app, ANSWER)
        self.assertEqual(len(self.live_requests), 3)
        session, = self.files()

        start = self.mark(app)
        app.key("/reader notes.md\r")
        self.expect(app, DOCUMENT)
        app.key("q")
        self.expect(app, lambda screen: "local history" in self.fresh(start) and
                    "›" in self.fresh(start).split("local history")[-1])
        before = len(self.live_requests)
        counts, peak, report = self.stats(app)
        self.assertEqual(len(self.live_requests), before, "/stats must be local")
        think, code, answers, tools, hold = counts
        self.assertGreaterEqual(think, 1, report)
        self.assertGreaterEqual(code, 1, report)
        self.assertGreaterEqual(answers, 1, report)
        self.assertGreaterEqual(tools, 1, report)
        self.assertGreaterEqual(hold, 1, report)
        self.assertGreater(peak, 0, report)
        self.assertIn("Tool calls: 2", report)

        self.command(app, "/new", "local history")
        self.assertEqual(self.stats(app)[:2], ((0, 0, 0, 0, 0), 0))
        self.command(app, "/resume " + session.name, "local history")
        self.assertEqual(self.stats(app)[:2], ((0, 0, 0, 0, 0), 0))
        self.assertEqual(len(self.live_requests), before)
        self.finish(app)
        raw = "".join(self.raw)
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(ARGUMENT, raw)
        self.assertNotIn("/stats", self.stats_text_from_logs())
        self.assertNotIn("Peak pulse:", self.stats_text_from_logs())

    def stats_text_from_logs(self):
        return "\n".join(path.read_text(encoding="utf-8") for path in self.files())

    def test_private_stream_never_updates_project_activity(self):
        private = self.stream()
        app = self.start()
        self.command(app, "/private", "ZARYA PRIVATE")
        app.key("Privately count this\r")
        self.opened(private)
        private.send(wire.event({"reasoning_content": SECRET, "zarya_tokens": 4}))
        self.expect(app, "Thinking")
        threading.Event().wait(0.4)
        private.send(wire.event({"content": "local", "zarya_tokens": 40}))
        self.expect(app, "Answering")
        self.expect(app, lambda screen: bool(RATE.search(screen)))
        private.send(wire.event({"content": " reply"}) + wire.STOP + wire.DONE)
        private.finish()
        self.expect(app, "local reply")
        self.command(app, "/back", "local history")
        self.assertEqual(self.stats(app)[:2], ((0, 0, 0, 0, 0), 0))
        self.assertNotRegex("".join(self.raw), METER)
        self.assertNotIn(SECRET, "".join(self.raw))
        self.assertEqual(len(self.live_requests), 1)
        self.assertFalse(self.files())
        self.finish(app)

    def test_cancelled_stream_records_phase_without_saving_fragments(self):
        self.env["ZARYA_MOTION"] = "0"
        pending = self.stream()
        app = self.start()
        app.key("Cancel a rhythm sample\r")
        self.opened(pending)
        pending.send(wire.event({"reasoning_content": SECRET, "zarya_tokens": 10}))
        self.expect(app, "Thinking")
        threading.Event().wait(0.4)
        pending.send(wire.event({"reasoning_content": "more", "zarya_tokens": 35}))
        self.expect(app, lambda screen: bool(RATE.search(screen)))
        pending.send(wire.event({"content": PARTIAL, "zarya_tokens": 40}))
        self.expect(app, "Answering")
        threading.Event().wait(0.15)  # Ensure the answer phase reaches a live tick.
        app.key("\x1b")
        self.expect(app, "Generation cancelled")
        pending.finish()
        counts, peak, report = self.stats(app)
        self.assertGreaterEqual(counts[0], 1, report)
        self.assertGreaterEqual(counts[2], 1, report)
        self.assertGreater(peak, 0, report)
        self.assertIn("Cancelled: 1", report)
        self.assertNotRegex("".join(self.raw), METER)
        self.assertNotIn(PARTIAL, "".join(self.raw))
        self.assertNotIn(SECRET, "".join(self.raw))
        self.assertNotIn(PARTIAL, self.stats_text_from_logs())
        self.assertNotIn(SECRET, self.stats_text_from_logs())
        self.assertEqual(len(self.live_requests), 1)
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Rhythm.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
