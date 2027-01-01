# SPDX-License-Identifier: Apache-2.0
"""Observe POSIX generation status as a loopback model releases SSE events.

    python3 -B core/test/posix_progress.py /absolute/path/to/zarya-posix
"""
import fcntl
from http.client import parse_headers
import json
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import unittest

import blood_chat as wire
import native_agent as agent
import posix_interrupt as interrupt


FINAL = b"COMPLETED-ANSWER-49"
ARGUMENT = "UNPUBLISHED-PATH-49"
HIDDEN = wire.HIDDEN + "\x1b[6n"
CLEAR = b"\r\x1b[2K"


class PosixProgress(unittest.TestCase):
    setUp = interrupt.PosixInterrupt.setUp
    stop_client = interrupt.PosixInterrupt.stop_client

    def terminal(self, *args):
        self.env["TERM"] = "xterm-256color"
        self.master, slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 120, 0, 0))
        self.original_mode = termios.tcgetattr(slave)
        self.output = b""
        self.client = subprocess.Popen([self.exe, *args], cwd=self.work, env=self.env,
                                       stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(self.client.wait, timeout=5)
        self.addCleanup(self.client.kill)

    def read_until(self, pattern):
        deadline = time.monotonic() + 5
        while not re.search(pattern, self.output):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                self.fail(f"missing {pattern!r}, exit={self.client.poll()}, tail={self.output[-400:]!r}")
            self.output += os.read(self.master, 65536)

    def finish(self, interactive=True):
        if interactive:
            os.write(self.master, b"/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)
        while select.select([self.master], [], [], 0)[0]:
            self.output += os.read(self.master, 65536)
        self.assertEqual(self.output.count(FINAL), 1)
        self.assert_private(self.output)

    def assert_private(self, output):
        for marker in (wire.HIDDEN.encode(), b"\x1b[6n", ARGUMENT.encode(), b"UNTRUSTED-49", b"call-49"):
            self.assertNotIn(marker, output)

    def assert_terminal_restored(self):
        after = termios.tcgetattr(self.master)
        before = self.original_mode.copy()
        if sys.platform == "darwin":
            # XNU reports PENDIN as transient input-queue state, not a user
            # terminal setting. All configurable flags remain exact checks.
            pendin = getattr(termios, "PENDIN", 0x20000000)
            after[3] &= ~pendin
            before[3] &= ~pendin
        self.assertEqual(after, before)

    def request(self, question):
        conn, _ = self.server.accept()
        self.addCleanup(conn.close)
        conn.settimeout(5)
        with conn.makefile("rb") as stream:
            self.assertTrue(stream.readline().startswith(b"POST "))
            headers = parse_headers(stream)
            body = json.loads(stream.read(int(headers["Content-Length"])))
        self.assertEqual(body["messages"][-1]["content"], question)
        return conn, body

    def test_project_prompt_is_visible_in_a_terminal(self):
        self.terminal("--read-only", "--interactive")
        self.read_until(rb"> ")
        os.write(self.master, b"/stats\n")
        self.read_until(rb"History: \d+ messages, \d+ bytes\. This is not a token count\.")
        os.write(self.master, b"/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)

    def test_editor_navigation_history_and_private_isolation(self):
        self.terminal("--read-only", "--interactive")
        self.read_until(rb"> ")
        # Insert in the middle, then Home/Delete/End and Backspace.
        os.write(self.master, b"xac\x1b[Db\x1b[H\x1b[3~\x1b[Fz\x7f\n")
        conn, _ = self.request("abc")
        with conn:
            conn.sendall(wire.http(wire.answer("ONE")))
        self.read_until(rb"ONE")
        # Up recalls the last project question; Down restores the draft.
        os.write(self.master, b"draft\x1b[A\x1b[B\n")
        conn, _ = self.request("draft")
        with conn:
            conn.sendall(wire.http(wire.answer("TWO")))
        self.read_until(rb"TWO")
        os.write(self.master, b"/private\n\x1b[Asecret\n")
        conn, body = self.request("secret")
        self.assertFalse(body.get("tools"))
        with conn:
            conn.sendall(wire.http(wire.answer("THREE")))
        self.read_until(rb"THREE")
        # Project history remains available and does not contain private input.
        os.write(self.master, b"/back\n\x1b[A\x1b[A\n")
        conn, body = self.request("draft")
        self.assertNotIn("secret", str(body))
        with conn:
            conn.sendall(wire.http(wire.answer("FOUR")))
        self.read_until(rb"FOUR")
        os.write(self.master, b"/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)

    def test_editor_restores_terminal_after_sigterm(self):
        self.terminal("--read-only", "--interactive")
        self.read_until(rb"> ")
        before = termios.tcgetattr(self.master)
        self.assertFalse(before[3] & termios.ICANON)
        os.kill(self.client.pid, signal.SIGTERM)
        self.assertEqual(self.client.wait(timeout=5), -signal.SIGTERM)
        self.assert_terminal_restored()

    def test_editor_interrupt_discards_draft_and_queued_input(self):
        self.terminal("--read-only", "--interactive")
        self.read_until(rb"> ")
        os.write(self.master, b"discard\x03/exit\n")
        self.read_until(rb"\^C")
        self.assertIsNone(self.client.poll())
        os.write(self.master, "кот 🐈\n".encode())
        conn, _ = self.request("кот 🐈")
        with conn:
            conn.sendall(wire.http(wire.answer("AFTER-CANCEL")))
        self.read_until(rb"AFTER-CANCEL")
        os.write(self.master, b"/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)

    def test_editor_discards_overflow_without_polluting_history(self):
        self.terminal("--read-only", "--interactive")
        self.read_until(rb"> ")

        def send_long(data):
            # Drain redraws on the main thread while the PTY accepts the paste.
            writer = threading.Thread(target=os.write, args=(self.master, data), daemon=True)
            writer.start()
            return writer

        def drain_to_request():
            deadline = time.monotonic() + 15
            while True:
                remaining = deadline - time.monotonic()
                self.assertGreater(remaining, 0, "editor did not finish processing input")
                ready, _, _ = select.select([self.master, self.server], [], [], remaining)
                if self.server in ready:
                    return
                if self.master in ready:
                    self.output += os.read(self.master, 65536)

        # Editing at capacity is fine if no character was lost.
        exact = "x" * 4095 + "y"
        writer = send_long(b"x" * 4096 + b"\x7fy\n")
        drain_to_request()
        conn, _ = self.request(exact)
        with conn:
            conn.sendall(wire.http(wire.answer("EXACT-LIMIT-OK")))
        self.read_until(rb"EXACT-LIMIT-OK")
        writer.join(timeout=5)
        self.assertFalse(writer.is_alive())

        # Removing a character after loss cannot reconstruct the original.
        writer = send_long(b"z" * 4097 + b"\x7f\n")
        self.read_until(rb"Input too long; line discarded\.")
        writer.join(timeout=5)
        self.assertFalse(writer.is_alive())
        self.assertFalse(select.select([self.server], [], [], 0.1)[0], "truncated input reached the model")

        # Up recalls the previous complete input, not the discarded paste.
        os.write(self.master, b"\x1b[A\n")
        conn, _ = self.request(exact)
        with conn:
            conn.sendall(wire.http(wire.answer("HISTORY-OK")))
        self.read_until(rb"HISTORY-OK")
        os.write(self.master, b"/exit\n")
        self.assertEqual(self.client.wait(timeout=5), 0)
        self.assert_terminal_restored()

    def test_project_silent_timer_token_rate_and_interrupt_during_tool_call(self):
        self.terminal("--read-only", "--interactive")
        os.write(self.master, b"cancel-49\n")
        conn, _ = self.request("cancel-49")
        with conn:
            # No HTTP response yet. The clock must advance without new events.
            self.read_until(rb"Waiting 0s[^\r\n]*Ctrl\+C stop")
            self.read_until(rb"Waiting [1-9]\d*s[^\r\n]*Ctrl\+C stop")
            first = wire.event({"reasoning_content": HIDDEN, "zarya_tokens": 11,
                                "untrusted_metadata": "UNTRUSTED-49"})
            conn.sendall(wire.http(first, "Content-Length: 8192"))
            self.read_until(rb"Thinking [^\r\n]*11 tok\b")
            time.sleep(0.4)  # Rate samples must be at least 300 ms apart.
            conn.sendall(wire.event({"reasoning_content": HIDDEN, "zarya_tokens": 37}))
            self.read_until(rb"37 tok [1-9]\d*(?:\.\d+)? tok/s")
            call = agent.function(0, "call-49", "read", json.dumps({"path": ARGUMENT}))
            conn.sendall(wire.event({"tool_calls": [call]}))
            self.read_until(rb"Writing [^\r\n]*Ctrl\+C stop")
            self.client.send_signal(signal.SIGINT)
            self.assertEqual(conn.recv(1), b"")
        self.read_until(rb"Request cancelled\.")
        os.write(self.master, b"next-49\n")
        conn, body = self.request("next-49")
        with conn:
            self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
            conn.sendall(wire.http(wire.answer(FINAL.decode())))
        self.read_until(FINAL)
        self.finish()
        self.assertIn(CLEAR + b"Request cancelled.", self.output)

    def test_preview_is_bounded_sanitized_and_thoughts_are_opt_in(self):
        self.terminal("--read-only", "--interactive")
        os.write(self.master, b"/thoughts open\nshow-49\n")
        conn, _ = self.request("show-49")
        with conn:
            thought = wire.event({"reasoning_content": "думать\x1b[6n\nтеперь"})
            partial = wire.event({"content": "prefix-49 " + "猫" * 3000 + "\nживой 🐈"})
            end = wire.event({"content": FINAL.decode()}) + wire.STOP + wire.DONE
            conn.sendall(wire.http(thought, f"Content-Length: {len(thought+partial+end)}"))
            self.read_until(re.escape("думать\\u001b[6n теперь".encode()))
            self.assertNotIn(b"\x1b[6n", self.output)
            conn.sendall(partial)
            self.read_until(re.escape("живой 🐈".encode()))
            self.assertNotIn(b"prefix-49", self.output)
            line = self.output.rsplit(CLEAR, 1)[-1].decode("utf-8")
            self.assertIn("Ctrl+C stop", line)
            self.assertLessEqual(len(line) + line.count("猫") + line.count("🐈"), 119)
            conn.sendall(end)
        self.read_until(FINAL)
        os.write(self.master, b"/thoughts fold\nhide-49\n")
        conn, _ = self.request("hide-49")
        with conn:
            first = wire.event({"reasoning_content": HIDDEN, "zarya_tokens": 89})
            end = wire.event({"content": "finished-49"}) + wire.STOP + wire.DONE
            conn.sendall(wire.http(first, f"Content-Length: {len(first+end)}"))
            self.read_until(rb"Thinking [^\r\n]*89 tok")
            conn.sendall(end)
        self.read_until(b"finished-49")
        self.finish()

    def test_private_chunks_do_not_become_tokens_or_rate(self):
        self.terminal("--private")
        os.write(self.master, b"private-49\n")
        conn, body = self.request("private-49")
        with conn:
            self.assertNotIn("tools", body)
            # Two SSE deltas in one HTTP write, no cumulative token counter.
            first = wire.event({"reasoning_content": HIDDEN}) * 2
            answer = wire.event({"content": FINAL.decode()})
            end = wire.STOP + wire.DONE
            total = len(first + answer + end)
            conn.sendall(wire.http(first, f"Content-Length: {total}"))
            self.read_until(rb"Thinking [^\r\n]*2 chunks")
            conn.sendall(answer)
            self.read_until(rb"Answering [^\r\n]*3 chunks")
            self.assertNotIn(FINAL, self.output)
            conn.sendall(end)
        self.read_until(FINAL)
        self.finish()
        self.assertNotRegex(self.output, rb"\d+ tok\b|tok/s")
        self.assertIn(CLEAR + FINAL, self.output)

    def test_redirected_interactive_has_no_status(self):
        self.env["TERM"] = "xterm-256color"
        interrupt.PosixInterrupt.start(self, "--read-only", "--interactive")
        interrupt.PosixInterrupt.send(self, "plain-49", "/exit")
        conn, _ = self.request("plain-49")
        with conn:
            time.sleep(0.35)
            conn.sendall(wire.http(wire.answer(FINAL.decode())))
        out, err = self.client.communicate(timeout=5)
        self.assertEqual(self.client.returncode, 0, err)
        self.assertEqual(out.splitlines(), [FINAL])
        self.assert_private(out + err)
        self.assertNotRegex(out + err, rb"\x1b|Ctrl\+C stop|Waiting \d+s")

    def test_private_language_switch_changes_live_hint(self):
        self.terminal("--private")
        os.write(self.master, b"/lang ru\nask-49\n")
        conn, _ = self.request("ask-49")
        with conn:
            self.read_until("Жду".encode())
            self.read_until(re.escape("Ctrl+C остановить".encode()))
            conn.sendall(wire.http(wire.answer(FINAL.decode())))
        self.read_until(FINAL)
        self.finish()
        self.assertNotIn(b"Esc stop", self.output)

    def test_one_shot_in_terminal_has_no_status(self):
        self.terminal("--read-only", "-p", "once-49")
        conn, _ = self.request("once-49")
        with conn:
            time.sleep(0.35)
            conn.sendall(wire.http(wire.answer(FINAL.decode())))
        self.finish(interactive=False)
        self.assertNotRegex(self.output, rb"\x1b|Ctrl\+C stop|Waiting \d+s")


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixProgress.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
