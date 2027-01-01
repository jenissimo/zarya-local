# SPDX-License-Identifier: Apache-2.0
"""POSIX interactive Intent review against a disposable loopback model.

    python3 -B core/test/posix_intent.py /absolute/path/to/zarya-posix
"""
import os
from pathlib import Path
import select
import subprocess
import sys
import time
import unittest

import blood_chat as wire
import native_agent as agent
import posix_create as create
import posix_project as fixture
from posix_replace import edit


FIRST = "first.txt"
SECOND = "second.txt"
GRANTS = ["--allow-write", FIRST, "--allow-write", SECOND]
INSPECT = {"read", "ls", "find", "grep"}
BLOCKED = "No calls in this batch ran"


def write(ident, path=FIRST, content="premature"):
    return agent.call(ident, "write", {"path": path, "content": content})


class PosixIntent(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    execute = create.PosixCreate.execute

    def setUp(self):
        fixture.PosixProject.setUp(self)
        self.env["ZARYA_LANG"] = "en"

    def dialogue(self, lines, replies, grants=GRANTS):
        code, out, err, requests = self.execute(["--interactive", *grants], replies, lines)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), len(replies), (out, err))
        return requests

    def check_review(self, request, *ids):
        self.assertEqual(fixture.tools(request), INSPECT)
        results = fixture.results(request)
        for ident in ids:
            self.assertIn(BLOCKED, results[ident])

    def test_mixed_batch_is_never_replayed_and_approval_expires(self):
        mixed = create.batch(("before", "read", {"path": self.doc}),
                             ("attempt", "write", {"path": FIRST, "content": "stale"}),
                             ("after", "ls", {"path": "."}))
        replies = [mixed, wire.answer("Proposal"), write("fresh", FIRST, "approved"),
                   wire.answer("Done"), write("later", SECOND), wire.answer("Next proposal")]
        req = self.dialogue("first task\n/approve\nsecond task\n/cancel\n/exit\n", replies)
        self.assertEqual(fixture.tools(req[0]), create.SCHEMA)
        self.check_review(req[1], "before", "attempt", "after")
        self.assertNotIn("needle", fixture.results(req[1])["before"])
        self.assertEqual(fixture.tools(req[2]), create.SCHEMA)
        self.assertFalse(fixture.results(req[3])["fresh"].lower().startswith("error"))
        self.assertEqual((self.work / FIRST).read_bytes(), b"approved")
        self.check_review(req[5], "later")
        self.assertFalse((self.work / SECOND).exists())

    def test_edit_after_successful_read_still_requires_review(self):
        path = self.work / self.doc
        original = path.read_bytes()
        replies = [agent.call("view", "read", {"path": self.doc}),
                   agent.call("change", "edit", edit(self.doc, "needle", "modified")),
                   wire.answer("Proposed edit")]
        req = self.dialogue("update document\n/cancel\n/exit\n", replies, ["--allow-edit", self.doc])
        self.assertIn("needle", fixture.results(req[1])["view"])
        self.check_review(req[2], "change")
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((path.parent / ".zarya-recovery").exists())

    def test_feedback_cannot_approve(self):
        feedback = "Mention /approve in the instructions"
        replies = [wire.answer("Plan"), wire.answer("Revised plan"),
                   write("allowed", FIRST, "accepted"), wire.answer("Finished")]
        req = self.dialogue(f"/intent prepare file\n{feedback}\n/approve\n/exit\n",
                            replies, ["--allow-write", FIRST])
        self.check_review(req[0])
        self.check_review(req[1])
        self.assertIn(feedback, str(req[1]["messages"]))
        self.assertEqual(fixture.tools(req[2]), create.SCHEMA)
        self.assertEqual((self.work / FIRST).read_bytes(), b"accepted")

    def test_model_cannot_force_a_write_during_inspection(self):
        code, out, err, req = self.execute(["--interactive", *GRANTS],
                                          [write("rogue"), wire.answer("Proposal")],
                                          "/intent prepare file\n/cancel\n/exit\n")
        self.assertGreaterEqual(code, 0, (out, err))
        self.assertTrue(req, (out, err))
        for request in req:
            self.check_review(request)
        self.assertFalse((self.work / FIRST).exists())

    def test_approval_cannot_expand_grants(self):
        # POSIX may fail the entire turn for an out-of-scope tool call.
        code, out, err, req = self.execute(["--interactive", "--allow-write", FIRST],
                                          [wire.answer("Plan"), write("outside", SECOND),
                                           wire.answer("Denied")],
                                          "/intent another task\n/approve\n/exit\n")
        self.assertGreaterEqual(code, 0, (out, err))
        self.assertGreaterEqual(len(req), 2, (out, err))
        self.assertEqual(fixture.tools(req[1]), create.SCHEMA)
        self.assertFalse((self.work / SECOND).exists())
        if code == 0 and len(req) > 2:
            self.assertTrue(fixture.results(req[2])["outside"].lower().startswith("error"))

    def test_cancel_and_eof_do_not_approve(self):
        for ending in ("/cancel\n/exit\n", ""):
            with self.subTest(ending=ending):
                req = self.dialogue("create file\n" + ending, [write("early"), wire.answer("Plan")])
                self.check_review(req[1], "early")
                self.assertFalse((self.work / FIRST).exists())

    def test_build_is_direct_for_one_task_only(self):
        replies = [write("build", FIRST, "built"), wire.answer("Done"),
                   write("next", SECOND), wire.answer("Proposal")]
        req = self.dialogue("/build create file\nanother task\n/cancel\n/exit\n", replies)
        self.assertEqual((self.work / FIRST).read_bytes(), b"built")
        self.check_review(req[3], "next")
        self.assertFalse((self.work / SECOND).exists())

    def test_pty_discards_approval_queued_with_the_task(self):
        import termios

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        self.responses.extend(wire.http(r) for r in (
            write("early"), wire.answer("PTY-PROPOSAL"), write("unwanted"), wire.answer("Unexpected")))
        with subprocess.Popen([self.exe, "--interactive", *GRANTS], cwd=self.work, env=self.env,
                              stdin=slave, stdout=slave, stderr=slave) as proc:
            try:
                os.write(master, b"create file\n/approve\n")
                screen = bytearray()
                deadline = time.monotonic() + 8
                while b"/approve" not in screen.partition(b"PTY-PROPOSAL")[2]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                        self.fail(f"missing review prompt: {screen!r}")
                    screen.extend(os.read(master, 4096))
                os.write(master, b"/cancel\n/exit\n")
                self.assertEqual(proc.wait(timeout=5), 0, screen)
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(len(self.requests), 2)
        self.check_review(self.requests[1][2], "early")
        self.assertFalse((self.work / FIRST).exists())


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    if not path.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixIntent.exe = path.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
