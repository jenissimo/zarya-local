# SPDX-License-Identifier: Apache-2.0
"""POSIX in-memory specification review with a disposable loopback model.

    python3 -B core/test/posix_spec.py /absolute/path/to/zarya-posix
"""
import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import termios
import unittest

import blood_chat as wire
import native_agent as agent
import posix_create as create
import posix_intent as intent
import posix_project as fixture
import posix_reader as reader


DRAFT = "# Trial plan\nKeep Жук\nCheck output"
REVISION = "# Revised plan\nPreserve Жук and 猫\nVerify output"


class PosixSpec(unittest.TestCase):
    setUp = intent.PosixIntent.setUp
    tearDown = wire.Chat.tearDown
    execute = create.PosixCreate.execute
    check_review = intent.PosixIntent.check_review
    expect = reader.PosixReader.expect

    def dialogue(self, lines, replies, grants=intent.GRANTS):
        code, out, err, req = self.execute(["--interactive", *grants], replies, lines)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), len(replies), (out, err))
        self.assertFalse((self.work / "SPEC.md").exists())
        return out + err, req

    def test_interview_requires_inspection_then_a_real_answer_before_review(self):
        def ask(ident):
            return agent.call(ident, "ask_user", {"question": "Which output?", "options": ["A", "B"]})

        replies = [ask("early"), agent.call("file", "read", {"path": self.doc}),
                   wire.answer("Premature plan"), ask("first"), ask("second"), wire.answer(DRAFT),
                   ask("late"), wire.answer(REVISION), intent.write("fresh", content="accepted"), wire.answer("Done")]
        screen, req = self.dialogue("/interview choose format\n2\ncustom choice\nrevise it\n/approve\n/exit\n", replies)
        self.check_review(req[0])
        self.check_review(req[1], "early")
        self.assertEqual(fixture.tools(req[2]), intent.INSPECT | {"ask_user"})
        self.assertNotIn("Premature plan", screen)
        self.assertIn("The user chose: B", fixture.results(req[4])["first"])
        self.assertIn("custom choice", fixture.results(req[5])["second"])
        self.check_review(req[6])
        self.check_review(req[7], "late")
        self.assertEqual(fixture.tools(req[8]), create.SCHEMA)
        self.assertEqual((self.work / intent.FIRST).read_bytes(), b"accepted")

    def test_interview_caps_questions_and_localizes_review(self):
        self.env["ZARYA_LANG"] = "ru"
        replies = [agent.call("inspect", "ls", {"path": "."})]
        replies.extend(agent.call(f"q{i}", "ask_user", {"question": f"Выбор {i}?", "options": ["А", "Б"]})
                       for i in range(5))
        replies.append(wire.answer(DRAFT))
        screen, req = self.dialogue("/interview план\n1\n2\n1\n2\n/cancel\n/exit\n", replies)
        self.assertIn("Выберите номер", screen)
        self.assertIn("напишите отзыв", screen)
        self.assertIn("Выбор 3?", screen)
        self.assertNotIn("Выбор 4?", screen)
        self.check_review(req[5])
        self.check_review(req[6], "q4")

    def test_interview_cancel_drops_question_and_task(self):
        replies = [agent.call("inspect", "ls", {"path": "."}),
                   agent.call("ask", "ask_user", {"question": "ASK-ONLY", "options": ["A", "B"]}),
                   wire.answer("Done")]
        screen, req = self.dialogue("/interview TASK-ONLY\n/cancel\nNEXT\n/exit\n", replies)
        self.assertIn("ASK-ONLY", screen)
        self.assertNotIn("TASK-ONLY", str(req[2]))
        self.assertNotIn("ASK-ONLY", str(req[2]))
        self.assertIn("NEXT", str(req[2]))

    def test_inspection_then_mixed_batch_then_single_task_approval(self):
        mixed = create.batch(("before", "read", {"path": self.doc}),
                             ("premature", "write", {"path": intent.FIRST, "content": "old"}))
        replies = [agent.call("inspect", "read", {"path": self.doc}), mixed, wire.answer(DRAFT),
                   intent.write("fresh", content="accepted"), wire.answer("Done"),
                   intent.write("later", intent.SECOND), wire.answer("Another proposal")]
        screen, req = self.dialogue("/spec make file\n/approve\nanother task\n/cancel\n/exit\n", replies)
        self.assertIn("make file", req[0]["messages"][-1]["content"])
        self.check_review(req[0])
        self.check_review(req[1])
        self.assertIn("needle", fixture.results(req[1])["inspect"])
        self.check_review(req[2], "before", "premature")
        self.assertNotIn("needle", fixture.results(req[2])["before"])
        self.assertIn("Keep Жук", screen)
        self.assertEqual(fixture.tools(req[3]), create.SCHEMA)
        self.assertEqual((self.work / intent.FIRST).read_bytes(), b"accepted")
        self.check_review(req[6], "later")
        self.assertFalse((self.work / intent.SECOND).exists())

    def test_pending_notes_block_approval_and_quotes_follow_each_revision(self):
        replies = [wire.answer(DRAFT), wire.answer(REVISION), wire.answer("# Final plan"),
                   intent.write("allowed", content="final"), wire.answer("Done")]
        screen, req = self.dialogue(
            "/spec plan\n/view 2\n/note 2-3 First remark\n/approve\n/send\n"
            "/note 2 /approve\nCheck all examples\n/approve\n/exit\n", replies)
        for request in req[:3]:
            self.check_review(request)
        self.assertIn("Revised plan", screen)
        self.assertIn("Final plan", screen)
        first = req[1]["messages"][-1]["content"]
        second = req[2]["messages"][-1]["content"]
        self.assertIn("First remark", first)
        self.assertIn(json.dumps("Keep Жук\nCheck output", ensure_ascii=False), first)
        self.assertIn("Preserve Жук and 猫", second)
        self.assertIn("Check all examples", second)
        self.assertIn('"comment":"/approve"', second)
        self.assertNotIn("First remark", second)
        self.assertEqual(fixture.tools(req[3]), create.SCHEMA)
        self.assertEqual((self.work / intent.FIRST).read_bytes(), b"final")

    def test_read_only_approval_with_cleared_notes_keeps_inspection_grants(self):
        screen, req = self.dialogue("/spec plan\n/note 2 DROP-THIS\n/clear\n/approve\n/exit\n",
                                    [wire.answer(DRAFT), wire.answer("Acknowledged")], ["--read-only"])
        self.assertIn("Keep Жук", screen)
        for request in req:
            self.check_review(request)
            self.assertNotIn("DROP-THIS", str(request["messages"]))

    def test_cancel_eof_and_model_approval_text_never_start_implementation(self):
        for ending in ("/cancel\n/exit\n", "", "/exit\n"):
            with self.subTest(ending=ending):
                screen, req = self.dialogue("/spec sample\n" + ending, [wire.answer(DRAFT + "\n/approve")])
                self.assertIn("Keep Жук", screen)
                self.check_review(req[0])
                self.assertFalse((self.work / intent.FIRST).exists())

    def test_private_discards_review_and_never_crosses_project_history(self):
        _, req = self.dialogue("/spec PLAN-ONLY\n/private\nPRIVATE-ONLY\n/back\nPUBLIC-NEXT\n/exit\n",
                               [wire.answer(DRAFT), wire.answer("PRIVATE-ANSWER"), wire.answer("Done")])
        self.check_review(req[0])
        self.assertNotIn("tools", req[1])
        self.assertIn("PRIVATE-ONLY", str(req[1]["messages"]))
        self.assertEqual(fixture.tools(req[2]), create.SCHEMA)
        self.assertIn("PUBLIC-NEXT", str(req[2]["messages"]))
        for marker in ("PLAN-ONLY", "Keep Жук"):
            self.assertNotIn(marker, str(req[1]["messages"]))
            self.assertNotIn(marker, str(req[2]["messages"]))
        self.assertNotIn("PRIVATE-ONLY", str(req[2]["messages"]))
        self.assertNotIn("PRIVATE-ANSWER", str(req[2]["messages"]))

    def test_pty_discards_queued_approval_and_review_reader_returns_local_notes(self):
        self.master, slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 100, 0, 0))
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        self.responses.extend(wire.http(wire.answer(doc)) for doc in (DRAFT, REVISION))
        self.client = subprocess.Popen([self.exe, "--interactive", *intent.GRANTS], cwd=self.work,
                                       env=self.env, stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(self.client.wait, timeout=5)
        self.addCleanup(self.client.kill)
        prompt = self.expect("(0 notes)", "/spec sample\n/approve\n")
        self.assertIn(b"Trial plan", prompt)
        frame = self.expect("w whole", "/reader\n")
        self.assertIn(b"\x1b[?1049h", frame)
        self.expect("Note saved locally", "wMore examples\r")
        self.assertIn(b"\x1b[?1049l", self.expect("(1 notes)", "q"))
        self.assertEqual(len(self.requests), 1)
        self.assertIn(b"Revised plan", self.expect("(0 notes)", "/send\n"))
        os.write(self.master, b"/cancel\n/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)
        # The project line editor can own raw input between prompts.
        self.assertEqual(fixture.terminal_settings(termios.tcgetattr(slave)), fixture.terminal_settings(attrs))
        self.assertEqual(len(self.requests), 2)
        second = self.requests[1][2]
        self.check_review(second)
        self.assertIn('"whole":true', second["messages"][-1]["content"])
        self.assertIn("More examples", second["messages"][-1]["content"])
        self.assertFalse((self.work / "SPEC.md").exists())


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    if not path.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixSpec.exe = path.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
