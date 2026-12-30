# SPDX-License-Identifier: Apache-2.0
"""Managed QEngine lease across an in-process subagent, using a local fixture.

    python -B -X utf8 core/test/native_crew_engine.py path/to/zarya.exe

The fixture is a temporary, narrowly instrumented copy of native_engine.py.
No actual model, GPU, external service or user installation is used.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import native_engine as engine


ORIGINAL = '''            choice = {"index": 0, "delta": {"content": "fixture-answer"}, "finish_reason": "stop"}
            event = json.dumps({"choices": [choice]})
            self.reply("text/event-stream", f"data: {event}\\n\\ndata: [DONE]\\n\\n".encode())'''

# This code executes only in the disposable mock server. Sampling is additional
# evidence: it cannot establish that no shorter unobserved release happened.
SCRIPT = '''            count = len([r for r in Path("observations").read_bytes().splitlines()
                         if b'"full_request"' in r])
            record(full_request=data, sequence=count, leased_at_post=leased)
            if count == 0:
                import threading
                monitor_done = threading.Event()
                self.server.monitor_done = monitor_done
                self.server.unleased_samples = []
                def sample_lease():
                    while not monitor_done.is_set():
                        try:
                            with args.launcher_pid_file.with_suffix(".lock").open("r+b"):
                                self.server.unleased_samples.append(True)
                        except PermissionError:
                            pass
                        monitor_done.wait(0.001)
                self.server.monitor = threading.Thread(target=sample_lease, daemon=True)
                self.server.monitor.start()
                delta = {"tool_calls": [{"index": 0, "id": "hire-1", "type": "function",
                         "function": {"name": "subagent", "arguments":
                                      json.dumps({"agent": "scout", "task": "inspect SCOUT-ONLY-52"})}}]}
                finish = "tool_calls"
            elif count == 1:
                Path("scout.waiting").touch()
                deadline = time.monotonic() + 10
                while not Path("scout.release").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not Path("scout.release").exists():
                    raise RuntimeError("test did not release the scout")
                delta, finish = {"content": "SCOUT-REPORT-52"}, "stop"
            elif count == 2:
                self.server.monitor_done.set()
                self.server.monitor.join(timeout=3)
                record(monitor_unleased=len(self.server.unleased_samples))
                delta, finish = {"content": "PARENT-DONE-52"}, "stop"
            else:
                raise RuntimeError("unexpected model request")
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            event = json.dumps({"choices": [choice]})
            self.reply("text/event-stream", f"data: {event}\\n\\ndata: [DONE]\\n\\n".encode())'''


def tool_names(request):
    return {tool["function"]["name"] for tool in request.get("tools", [])}


class ManagedCrew(engine.Managed):
    # Inherit only the setup and helpers, not the other suite's test methods.
    def setUp(self):
        super().setUp()
        script = self.engine / "tools/zarya_glimmer.py"
        original = script.read_text(encoding="utf-8")
        self.assertEqual(original.count(ORIGINAL), 1, "fixture layout changed; refusing to run")
        script.write_text(original.replace(ORIGINAL, SCRIPT), encoding="utf-8")

    def test_same_managed_server_and_lease_for_scout(self):
        command = [str(self.exe), "--interactive", "--no-session", "--effort", "low"]
        with subprocess.Popen(command, cwd=self.work, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                process.stdin.write(b"/build PARENT-TASK-52\n/exit\n")
                process.stdin.close()
                process.stdin = None
                engine.wait_for(lambda: (self.engine / "scout.waiting").exists() or process.poll() is not None)
                self.assertIsNone(process.poll(), "client exited before scout request")
                started, = self.starts()
                self.assertTrue(engine.running(started["pid"]))
                # Independent Windows write-open must fail while the scout is active.
                with self.assertRaises(PermissionError):
                    with self.pid.with_suffix(".lock").open("r+b"):
                        pass
                (self.engine / "scout.release").touch()
                out, err = process.communicate(timeout=18)
            finally:
                (self.engine / "scout.release").touch()
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, (out, err))
        self.assertIn(b"PARENT-DONE-52", out)
        calls = self.records("full_request")
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual([r["sequence"] for r in calls], [0, 1, 2])
        self.assertEqual(len(self.starts()), 1)
        posts = self.records("post")
        self.assertEqual(len(posts), 3)
        self.assertTrue(all(r["pid"] == started["pid"] and r["leased"] for r in posts))
        self.assertTrue(all(r["post"].get("reasoning_effort") == "low" for r in posts))
        self.assertEqual([r["monitor_unleased"] for r in self.records("monitor_unleased")], [0])
        parent, child, continued = [r["full_request"] for r in calls]
        self.assertIn("subagent", tool_names(parent))
        self.assertEqual(tool_names(child), {"read", "ls", "find", "grep"})
        self.assertEqual([m["role"] for m in child["messages"]], ["system", "user"])
        self.assertIn("SCOUT-ONLY-52", child["messages"][-1]["content"])
        self.assertNotIn("PARENT-TASK-52", str(child["messages"]))
        reports = [m for m in continued["messages"] if m.get("role") == "tool"]
        self.assertTrue(any(m.get("tool_call_id") == "hire-1" and
                            "SCOUT-REPORT-52" in m.get("content", "") for m in reports))
        self.assertFalse(list(self.home.rglob("*.jsonl")))
        self.client("--stop")
        self.gone(started)


# Avoid running the inherited native_engine test suite again.
for name in tuple(vars(engine.Managed)):
    if name.startswith("test_"):
        setattr(ManagedCrew, name, None)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    ManagedCrew.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
