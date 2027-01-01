# SPDX-License-Identifier: Apache-2.0
"""Interrupt a POSIX client while a loopback model holds an HTTP response open.

    python3 -B core/test/posix_interrupt.py /absolute/path/to/zarya-posix
"""
from http.client import parse_headers
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import unittest

import blood_chat as wire
import native_agent as agent
import posix_project as project


PARTIAL = "DISCARD-THIS-FRAGMENT-27"
CANCEL = "CANCEL-QUESTION-27"
SAVE = ("--read-only", "--save-session", "fixture")


class PosixInterrupt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="zarya interrupt ")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.home, self.work = root / "home", root / "project"
        self.home.mkdir(mode=0o700)
        self.work.mkdir()
        self.server = socket.socket()
        self.addCleanup(self.server.close)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.server.settimeout(5)
        port = self.server.getsockname()[1]
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ZARYA_", "LUA_"))}
        self.env.update(HOME=str(self.home), ZARYA_HOME=str(self.home), TMPDIR=tmp.name,
                        ZARYA_URL=f"http://127.0.0.1:{port}/v1")

    def start(self, *args):
        self.client = subprocess.Popen([self.exe, *args], cwd=self.work, env=self.env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop_client)

    def stop_client(self):
        if self.client.poll() is None:
            self.client.kill()
        self.client.communicate(timeout=5)

    def send(self, *lines):
        self.client.stdin.write(("\n".join(lines) + "\n").encode())
        self.client.stdin.flush()

    def exchange(self, question, response=None, *, before_headers=False, after_write=False):
        conn, _ = self.server.accept()
        with conn, conn.makefile("rb") as stream:
            conn.settimeout(5)
            self.assertTrue(stream.readline().startswith(b"POST "))
            headers = parse_headers(stream)
            request = json.loads(stream.read(int(headers["Content-Length"])))
            if after_write:
                self.assertEqual(request["messages"][-1]["tool_call_id"], "completed-write")
            elif question is None:
                self.assertIn("TOOL-RESULT-27", project.results(request)["cancel-read"])
            else:
                self.assertEqual(request["messages"][-1], {"role": "user", "content": question})
            if response is not None:
                conn.sendall(wire.http(response))
            else:
                if not before_headers:
                    body = wire.event({"content": PARTIAL})
                    conn.sendall(wire.http(body, f"Content-Length: {len(body) + 100}"))
                # Leave the server end open. A premature disconnect must not
                # count as cancellation, nor may the client wait for EOF.
                self.assertFalse(select.select([conn], [], [], 0.1)[0])
                self.client.send_signal(signal.SIGINT)
                try:
                    self.assertEqual(conn.recv(1), b"")
                except ConnectionResetError:
                    pass
            return request

    def finish(self, code=0):
        out, err = self.client.communicate(timeout=5)
        self.assertEqual(self.client.returncode, code, err)
        self.assertNotIn(PARTIAL.encode(), out + err)
        self.assertNotIn(wire.HIDDEN.encode(), out + err)
        self.assertFalse(select.select([self.server], [], [], 0)[0], "unexpected retry")
        return out.decode()

    def check_journal(self, expected):
        path, = (self.home / "sessions").glob("*/fixture.jsonl")
        data = path.read_bytes()
        for marker in (CANCEL, PARTIAL, "cancel-read", "PRIVATE-"):
            self.assertNotIn(marker.encode(), data)
        header, *rows = [json.loads(line) for line in data.splitlines()]
        self.assertEqual(header["folder"], str(self.work))
        self.assertEqual([(r["m"]["role"], r["m"]["content"]) for r in rows], expected)

    def test_project_after_read(self):
        (self.work / "note.txt").write_text("TOOL-RESULT-27", encoding="utf-8")
        self.start(*SAVE, "--interactive")
        self.send("FIRST", CANCEL)
        self.exchange("FIRST", wire.answer("ONE"))
        history = self.exchange(CANCEL, agent.call("cancel-read", "read", {"path": "note.txt"}))
        self.exchange(None)
        self.send("NEXT", "/exit")
        next_turn = self.exchange("NEXT", wire.answer("TWO"))
        self.assertEqual(next_turn["messages"][:-1], history["messages"][:-1])
        self.assertIn("ONE", str(next_turn["messages"]))
        self.assertIn("TWO", self.finish())
        self.check_journal([("user", "FIRST"), ("assistant", "ONE"), ("user", "NEXT"), ("assistant", "TWO")])

    def test_project_before_headers(self):
        self.start("--read-only", "--interactive")
        self.send(CANCEL)
        self.exchange(CANCEL, before_headers=True)
        self.send("NEXT", "/exit")
        request = self.exchange("NEXT", wire.answer("DONE-27"))
        self.assertEqual([m["role"] for m in request["messages"]], ["system", "user"])
        self.assertIn("DONE-27", self.finish())
        self.assertFalse((self.home / "sessions").exists())

    def test_completed_write_is_retained_and_reported(self):
        self.start("--allow-write", "new.txt", "--interactive")
        self.send("/build " + CANCEL)
        self.exchange(CANCEL, agent.call("completed-write", "write", {"path": "new.txt", "content": "saved"}))
        self.exchange(None, after_write=True)
        self.send("NEXT", "/exit")
        follow = self.exchange("NEXT", wire.answer("DONE-27"))
        self.assertEqual((self.work / "new.txt").read_bytes(), b"saved")
        self.assertIn("completed-write", str(follow["messages"]))
        self.assertNotIn(PARTIAL, str(follow["messages"]))
        self.assertIn("cancelled", follow["messages"][-2]["content"])
        out, err = self.client.communicate(timeout=5)
        self.assertEqual(self.client.returncode, 0, err)
        self.assertIn(b"not undone", err)
        self.assertIn(b"DONE-27", out)
        self.assertFalse((self.home / "sessions").exists())

    def test_compact_does_not_use_unjournalled_cancelled_write_indexes(self):
        self.env["ZARYA_CONTEXT"] = "8192"
        self.start("--allow-write", "new.txt", "--save-session", "fixture", "--interactive")
        self.send("FIRST")
        self.exchange("FIRST", wire.answer("OLD " + "a" * 7000))
        self.send("/build " + CANCEL)
        self.exchange(CANCEL, agent.call("completed-write", "write", {"path": "new.txt", "content": "saved"}))
        self.exchange(None, after_write=True)
        # The cancelled turn remains in memory but was not appended. Neither
        # the first nor a later successful turn may compact against its indexes.
        self.send("/compact", "NEXT")
        follow = self.exchange("NEXT", wire.answer("DONE-27"))
        self.assertIn("completed-write", str(follow["messages"]))
        self.send("/compact", "/exit")
        out, err = self.client.communicate(timeout=5)
        self.assertEqual(self.client.returncode, 0, err)
        self.assertEqual(err.count(b"Context unchanged"), 2, err)
        self.assertFalse(select.select([self.server], [], [], 0)[0], "compact sent a request")
        path, = (self.home / "sessions").glob("*/fixture.jsonl")
        data = path.read_bytes()
        self.assertNotIn(CANCEL.encode(), data)
        self.assertNotIn(b'"fold"', data)
        self.assertEqual((self.work / "new.txt").read_bytes(), b"saved")

    def test_foreground_interrupt_with_unified_launcher(self):
        # A separate session keeps the test runner out of the foreground
        # group. Simulate the terminal delivering Ctrl+C to both processes.
        root = Path(__file__).resolve().parents[2]
        code = """
import os, signal, sys, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import zarya
seen = []
def run(body):
    question = body['messages'][-1]['content']
    seen.append(question)
    if len(seen) == 1:
        assert os.getpgrp() == os.getpid()
        os.killpg(os.getpid(), signal.SIGINT)
        for _ in range(100):
            time.sleep(.02)
            yield {'choices':[{'index':0,'delta':{'content':'DISCARD-FRAGMENT'},'finish_reason':None}]}
        raise AssertionError('stream was never closed')
    assert len(body['messages']) == 2
    yield {'choices':[{'index':0,'delta':{'content':'AFTER-INTERRUPT'},'finish_reason':None}]}
    yield {'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}
session = SimpleNamespace(plan=SimpleNamespace(context=8192), run=run, reset=lambda:None)
status = zarya.run_client(session, Path(sys.argv[2]), ['--read-only','--interactive'], preview=True)
assert status == 0 and seen == ['FIRST', 'SECOND'], (status, seen)
"""
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(root), str(self.exe.parent)],
                              start_new_session=True, cwd=self.work, env=self.env, input=b"FIRST\nSECOND\n/exit\n",
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(b"AFTER-INTERRUPT", proc.stdout)
        self.assertNotIn(b"DISCARD-FRAGMENT", proc.stdout + proc.stderr)

    def test_one_shot(self):
        self.start(*SAVE, "-p", CANCEL)
        self.exchange(CANCEL)
        self.assertEqual(self.finish(130), "")
        self.check_journal([])

    def test_private_one_shot(self):
        self.start("--private", "-p", CANCEL)
        self.exchange(CANCEL, before_headers=True)
        self.assertEqual(self.finish(130), "")

    def private_turns(self):
        self.send("PRIVATE-FIRST", CANCEL)
        self.exchange("PRIVATE-FIRST", wire.answer("PRIVATE-ONE"))
        old = self.exchange(CANCEL)
        self.send("PRIVATE-NEXT")
        new = self.exchange("PRIVATE-NEXT", wire.answer("PRIVATE-TWO"))
        self.assertNotIn("tools", new)
        self.assertEqual(new["messages"][:-1], old["messages"][:-1])
        self.assertIn("PRIVATE-ONE", str(new["messages"]))

    def test_private(self):
        self.start("--private")
        self.private_turns()
        self.send("/exit")
        self.assertIn("PRIVATE-TWO", self.finish())
        self.assertFalse((self.home / "sessions").exists())

    def test_nested_private(self):
        self.start(*SAVE, "--interactive")
        self.send("FIRST", "/private")
        self.exchange("FIRST", wire.answer("ONE"))
        self.private_turns()
        self.send("/back", "NEXT", "/exit")
        restored = self.exchange("NEXT", wire.answer("TWO"))
        self.assertIn("tools", restored)
        self.assertEqual([m["content"] for m in restored["messages"][1:]], ["FIRST", "ONE", "NEXT"])
        self.assertIn("PRIVATE-TWO", self.finish())
        self.check_journal([("user", "FIRST"), ("assistant", "ONE"), ("user", "NEXT"), ("assistant", "TWO")])


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixInterrupt.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
