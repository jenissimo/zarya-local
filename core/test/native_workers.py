# SPDX-License-Identifier: Apache-2.0
"""Exercise the Windows worker coordinator against a local threaded model.

    python -B core/test/native_workers.py path/to/zarya.exe
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import unittest

import blood_chat as wire
import native_agent as agent
import native_engine as engine
from native_agent import files
from native_changes import edit
import native_worker as worker


class Workers(unittest.TestCase):
    setUp = worker.WorkerView.setUp
    put = worker.WorkerView.put

    def model(self, respond):
        self.requests = []
        self.lock = threading.Lock()
        case = self

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with case.lock:
                    case.requests.append(body)
                try:
                    response = respond(body)
                    self.wfile.write(response)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.env["ZARYA_URL"] = f"http://127.0.0.1:{server.server_port}/v1"

    @staticmethod
    def task(body):
        return next(row["content"] for row in body["messages"] if row["role"] == "user")

    @staticmethod
    def step(body):
        return sum(row["role"] == "tool" for row in body["messages"])

    def run_plan(self, plan, code=0):
        data = plan if isinstance(plan, bytes) else json.dumps(plan, ensure_ascii=False).encode()
        p = subprocess.run([self.exe, "--workers"], cwd=self.work, env=self.env, input=data,
                           capture_output=True, timeout=20)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.workers = [int(pid) for pid in re.findall(rb"started \(PID (\d+)\)", p.stderr)]
        for pid in self.workers:
            self.assertFalse(engine.running(pid), f"worker {pid} is still running")
        for leaf in re.findall(rb"host temp directory: (zarya-worker-[0-9a-f]{32})", p.stderr):
            self.assertTrue((Path(self.env["TMP"]) / leaf.decode()).is_dir())
        self.assertNotIn(b"private-fixture-781d9c", p.stderr)
        for task in ("role-one-private", "role-two-private", "role-three-private"):
            self.assertNotIn(task.encode(), p.stderr)
        self.assertFalse(files(self.home), "worker sessions must not be persisted")
        if code:
            self.assertFalse(p.stdout, p.stdout)
            self.assertTrue(p.stderr.strip())
            return None
        return json.loads(p.stdout)

    def setup_inputs(self):
        self.put("left.txt", b"left initial\n")
        self.put("right.txt", b"right initial\n")
        self.put("shared.txt", b"shared data\n")
        self.put("node_modules/pkg/a", b"private-fixture-781d9c")
        self.put(".cache/object", b"private-fixture-781d9c")
        self.put("unselected.txt", b"private-fixture-781d9c")

    @staticmethod
    def plan(parallel=None, timeout=None):
        plan = {"tasks": [
            {"task": "role-one-private", "files": ["left.txt", "shared.txt"], "write": ["left.txt"]},
            {"task": "role-two-private", "files": ["right.txt", "shared.txt"], "write": ["right.txt"]},
        ]}
        if parallel is not None:
            plan["parallel"] = parallel
        if timeout is not None:
            plan["timeout"] = timeout
        return plan

    def test_parallel_disjoint_edits_and_isolated_roles(self):
        self.setup_inputs()
        before = files(self.work)
        rendezvous = threading.Barrier(2, timeout=8)
        completed = []
        second_finished = threading.Event()

        def reply(body):
            role = self.task(body)
            step = self.step(body)
            left = role == "role-one-private"
            own, other = ("left.txt", "right.txt") if left else ("right.txt", "left.txt")
            if step == 0:
                rendezvous.wait()
                return wire.http(agent.call("read-shared", "read", {"path": "shared.txt"}))
            if step == 1:
                return wire.http(agent.call("deny-other", *edit(other, ("initial", "intrusion"))))
            if step == 2:
                return wire.http(agent.call("edit-own", *edit(own, ("initial", "changed"))))
            if left and not second_finished.wait(6):
                return wire.http(b"rendezvous failed")
            with self.lock:
                completed.append(role)
            if not left:
                second_finished.set()
            return wire.http(wire.answer("report-one" if left else "report-two"))

        self.model(reply)
        result = self.run_plan(self.plan(parallel=2))
        self.assertEqual(completed, ["role-two-private", "role-one-private"])
        self.assertEqual([w["report"] for w in result["workers"]], ["report-one", "report-two"])
        combined = Path(result["view"]["path"])
        self.assertTrue(combined.resolve(strict=True).is_relative_to(self.scratch))
        self.assertEqual(set(result["view"]["files"]), {"left.txt", "right.txt", "shared.txt"})
        self.assertEqual((combined / "left.txt").read_bytes(), b"left changed\n")
        self.assertEqual((combined / "right.txt").read_bytes(), b"right changed\n")
        self.assertEqual((combined / "shared.txt").read_bytes(), b"shared data\n")
        self.assertEqual(files(self.work), before)
        for worker, absent in zip(result["workers"], ("right.txt", "left.txt")):
            self.assertFalse((Path(worker["path"]) / absent).exists())
        for body in self.requests:
            role = self.task(body)
            other = "role-two-private" if role == "role-one-private" else "role-one-private"
            self.assertNotIn(other, json.dumps(body, ensure_ascii=False))
            self.assertNotIn("private-fixture-781d9c", json.dumps(body))
            tools = [m["content"] for m in body["messages"] if m["role"] == "tool"]
            if len(tools) >= 1:
                self.assertEqual(tools[0], "shared data\n")
            if len(tools) >= 2:
                self.assertTrue(tools[1].startswith("error:"), tools[1])

    def test_default_is_serial(self):
        self.setup_inputs()
        order = []
        def reply(body):
            order.append(self.task(body))
            return wire.http(wire.answer("done"))
        self.model(reply)
        result = self.run_plan(self.plan())
        self.assertEqual(order, ["role-one-private", "role-two-private"])
        self.assertEqual(len(result["workers"]), 2)

    def test_sandbox_stays_read_only_inside_the_worker_job(self):
        self.setup_inputs()
        # Both the original and views must be beneath this fixture's TMP
        # when real LOCALAPPDATA supplies the PSEC package profile.
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"],
                        TEMP=str(self.root), TMP=str(self.root), TMPDIR=str(self.root))
        before = files(self.work)

        def reply(body):
            if self.step(body) == 0:
                return wire.http(agent.call("check", "bash", {"command": "cat shared.txt; printf bad > left.txt"}))
            if self.step(body) == 1:
                return wire.http(agent.call("forged", "bash", {"command": "printf x", "output": "build"}))
            return wire.http(wire.answer("done"))

        self.model(reply)
        self.run_plan({"tasks": self.plan()["tasks"][:1], "sandbox": True})
        self.assertEqual(len(self.requests), 3)
        self.assertIn("shared data", self.requests[1]["messages"][-1]["content"])
        self.assertIn("exited with code", self.requests[1]["messages"][-1]["content"])
        self.assertTrue(self.requests[2]["messages"][-1]["content"].startswith("error:"))
        self.assertEqual(files(self.work), before)

    def test_worker_report_larger_than_pipe_is_drained_without_truncation(self):
        self.setup_inputs()
        report = "".join(f"ответ🐈 {i}\n" for i in range(5000))
        self.model(lambda body: wire.http(wire.answer(report)))
        result = self.run_plan({"tasks": self.plan()["tasks"][:1]})
        self.assertEqual(result["workers"][0]["report"], report.strip())

    def test_invalid_plans_never_contact_model(self):
        self.setup_inputs()
        self.model(lambda body: wire.http(wire.answer("unexpected")))
        valid = self.plan()
        invalid = [b"", b"{}", b"[]", b"\xff", b'{"tasks":[],"tasks":[]}',
                   {"tasks": []}, valid | {"extra": 1}, valid | {"parallel": 0},
                   valid | {"parallel": 3}, valid | {"timeout": 0}, valid | {"timeout": 7201},
                   valid | {"sandbox": 1},
                   {"tasks": [{"task": " ", "files": ["left.txt"], "write": ["left.txt"]}]},
                   {"tasks": [{"task": "x", "files": ["left.txt", "./left.txt"], "write": ["left.txt"]}]},
                   {"tasks": [{"task": "x", "files": ["left.txt"], "write": ["right.txt"]}]},
                   {"tasks": [{"task": "x", "files": ["../left.txt"], "write": ["../left.txt"]}]},
                   {"tasks": [{"task": "x", "files": ["missing"], "write": ["missing"]}]},
                   {"tasks": [{"task": "x", "files": ["Left.txt"], "write": ["Left.txt"]}]}]
        before = files(self.work)
        for plan in invalid:
            with self.subTest(plan=plan):
                self.run_plan(plan, code=1)
                self.assertEqual(self.requests, [])
                self.assertEqual(files(self.work), before)

    def test_stale_input_prevents_delivery(self):
        self.setup_inputs()
        changed = threading.Event()
        def reply(body):
            if not changed.is_set():
                self.put("shared.txt", b"outside change\n")
                changed.set()
            return wire.http(wire.answer("done"))
        self.model(reply)
        self.run_plan(self.plan(), code=1)
        self.assertEqual((self.work / "shared.txt").read_bytes(), b"outside change\n")
        self.assertEqual((self.work / "left.txt").read_bytes(), b"left initial\n")

    def test_failed_child_cancels_queued_tasks(self):
        self.setup_inputs()
        self.put("third.txt", b"third\n")
        plan = self.plan()
        plan["tasks"].append({"task": "role-three-private", "files": ["third.txt"], "write": ["third.txt"]})
        self.model(lambda body: wire.http(b"invalid stream"))
        before = files(self.work)
        self.run_plan(plan, code=1)
        self.assertEqual([self.task(r) for r in self.requests], ["role-one-private"])
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(files(self.work), before)

    def test_parallel_failure_stops_a_live_sibling_without_starting_the_queue(self):
        self.setup_inputs()
        self.put("third.txt", b"third\n")
        plan = self.plan(parallel=2)
        plan["tasks"].append({"task": "role-three-private", "files": ["third.txt"], "write": ["third.txt"]})
        barrier = threading.Barrier(2, timeout=8)
        gate = threading.Event()
        self.addCleanup(gate.set)

        def reply(body):
            barrier.wait()
            if self.task(body) == "role-one-private":
                return wire.http(b"invalid stream")
            gate.wait(8)
            return wire.http(wire.answer("late sibling"))

        self.model(reply)
        before = files(self.work)
        self.run_plan(plan, code=1)
        gate.set()
        self.assertEqual(len(self.workers), 2)
        self.assertCountEqual([self.task(r) for r in self.requests], ["role-one-private", "role-two-private"])
        self.assertEqual(files(self.work), before)

    def test_timeout_stops_siblings_and_does_not_deliver(self):
        self.setup_inputs()
        gate = threading.Event()
        rendezvous = threading.Barrier(2, timeout=8)
        self.addCleanup(gate.set)
        def reply(body):
            rendezvous.wait()
            gate.wait(5)
            return wire.http(wire.answer("too late"))
        self.model(reply)
        before = files(self.work)
        started = time.monotonic()
        self.run_plan(self.plan(parallel=2, timeout=1), code=1)
        self.assertEqual(len(self.workers), 2)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual({self.task(r) for r in self.requests}, {"role-one-private", "role-two-private"})
        self.assertEqual(files(self.work), before)
        gate.set()


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Workers.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
