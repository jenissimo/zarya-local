# SPDX-License-Identifier: Apache-2.0
"""Exercise POSIX filter capability boundaries with a disposable loopback model.

    python3 -B core/test/posix_filter.py /absolute/path/to/zarya-posix

No model, network access beyond the local fixture, or real project is used.
Positive filter cases require Linux x86-64, an unprivileged user and Landlock
ABI >= 3. They are skipped when that kernel facility is unavailable; the
failure and no-grant cases still run.
"""
import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import posix_project as fixture


FINAL = "FILTER-FIXTURE-COMPLETE-817"
QUESTION = "Inspect the disposable project"


def landlock_abi():
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        return -1
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return int(libc.syscall(444, ctypes.c_void_p(), ctypes.c_size_t(0), ctypes.c_uint(1)))


def batch(*calls):
    items = [agent.function(i, ident, name, json.dumps(args, ensure_ascii=False))
             for i, (ident, name, args) in enumerate(calls)]
    return wire.event({"tool_calls": items}) + agent.TOOL_END + wire.DONE


class PosixFilter(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    def setUp(self):
        fixture.PosixProject.setUp(self)
        self.file = self.work / "lines.txt"
        self.file.write_bytes(b"one\ntwo\nthree\n")
        self.home.chmod(0o700)

    def execute(self, flags, replies=(), stdin=b""):
        self.assertFalse(self.responses)
        start = len(self.requests)
        self.responses.extend(wire.http(reply) for reply in replies)
        try:
            proc = subprocess.run([str(self.exe), *flags], cwd=self.work, env=self.env,
                                  input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        finally:
            self.responses.clear()
        out = proc.stdout.decode("utf-8", "strict")
        err = proc.stderr.decode("utf-8", "strict")
        bodies = [row[2] for row in self.requests[start:]]
        self.assertNotIn(fixture.SECRET, out + err + str(bodies))
        self.assertNotIn(fixture.OUTSIDE, out + err + str(bodies))
        self.assertNotIn(wire.HIDDEN, out + err)
        return proc.returncode, out, err, bodies

    def require_filter(self):
        if landlock_abi() < 3 or os.geteuid() == 0:
            self.skipTest("requires unprivileged Linux x86-64 with Landlock ABI >= 3")
        for name in ("/usr/bin/wc", "/usr/lib/x86_64-linux-gnu/libc.so.6",
                     "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"):
            if not Path(name).is_file():
                self.skipTest("trusted filter fixture is unavailable: " + name)

    def test_private_schema_has_no_tools_and_forged_filter_is_rejected(self):
        code, out, err, bodies = self.execute(["--private", "-p", QUESTION], [wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("tools", bodies[0])
        forged = agent.call("private-filter", "filter", {"program": "wc", "path": self.file.name})
        code, out, err, bodies = self.execute(["--private", "-p", QUESTION], [forged])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("tools", bodies[0])
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_default_has_no_project_access_or_model_request(self):
        code, out, err, bodies = self.execute(["-p", QUESTION])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))

    def test_read_only_has_no_filter_and_forged_call_stops(self):
        forged = agent.call("no-grant", "filter", {"program": "wc", "path": self.file.name})
        code, out, err, bodies = self.execute(["--read-only", "-p", QUESTION], [forged])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertEqual(fixture.tools(bodies[0]), {"read", "ls", "find", "grep"})
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_unapproved_filter_and_write_batch_is_atomic(self):
        target = self.work / "must-not-exist.txt"
        reply = batch(("write-first", "write", {"path": target.name, "content": "wrong"}),
                      ("filter-second", "filter", {"program": "wc", "path": self.file.name}))
        code, out, err, bodies = self.execute(["--allow-write", target.name, "-p", QUESTION], [reply])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("filter", fixture.tools(bodies[0]))
        self.assertFalse(target.exists())
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_invalid_operator_flags_are_refused_before_model(self):
        cases = [
            ["--read-only", "--allow-filter", "/bin/wc"],
            ["--read-only", "--allow-filter", "/usr/bin/../wc"],
            ["--read-only", "--allow-filter", "/usr/bin/"],
            ["--read-only", "--allow-filter", "/usr/bin/wc/child"],
            ["--read-only", "--filter-arg", "-l"],
            ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg"],
            ["--read-only", "--allow-filter", "/usr/bin/wc"] + ["--filter-arg", "-l"] * 32,
            ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg", "x" * 4097],
            ["--private", "--allow-filter", "/usr/bin/wc"],
            ["--chat", "--allow-filter", "/usr/bin/wc"],
        ]
        for flags in cases:
            with self.subTest(flags=flags[:6]):
                code, out, err, bodies = self.execute([*flags, "-p", QUESTION])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(bodies, [], "invalid operator selection contacted the model")
                self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_no_sandbox_never_falls_back_or_contacts_model(self):
        if landlock_abi() >= 3 and os.geteuid() != 0:
            self.skipTest("fixture checks the unsupported Landlock path")
        flags = ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg", "-l", "-p", QUESTION]
        code, out, err, bodies = self.execute(flags)
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertIn("filter", err.lower())

    def test_filter_events_report_child_status(self):
        self.require_filter()
        for opt, expected in [("-l", 0), ("--invalid-option", 1)]:
            flags = ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg", opt,
                     "--json", "-p", QUESTION]
            reply = agent.call("count", "filter", {"program": "wc", "path": self.file.name})
            code, out, err, _ = self.execute(flags, [reply, wire.answer(FINAL)])
            self.assertEqual(code, 0, (out, err))
            row = json.loads(out.splitlines()[3])
            self.assertEqual(row["type"], "result")
            self.assertEqual(row["exit"], expected)
            self.assertIs(row["bad"], expected != 0)

    def test_approved_wc_receives_only_file_bytes(self):
        self.require_filter()
        flags = ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg", "-l", "-p", QUESTION]
        reply = agent.call("count", "filter", {"program": "wc", "path": self.file.name})
        code, out, err, bodies = self.execute(flags, [reply, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertIn(FINAL, out)
        self.assertEqual(len(bodies), 2)
        self.assertIn("filter", fixture.tools(bodies[0]))
        schema = next(t["function"] for t in bodies[0]["tools"] if t["function"]["name"] == "filter")
        self.assertEqual(set(schema["parameters"]["properties"]), {"program", "path"})
        self.assertIs(schema["parameters"]["additionalProperties"], False)
        self.assertEqual(fixture.results(bodies[1])["count"], "exit=0\nstdout:\n3\n\nstderr:\n")
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_unapproved_program_extra_model_argv_and_paths_are_rejected(self):
        self.require_filter()
        flags = ["--read-only", "--allow-filter", "/usr/bin/wc", "--filter-arg", "-l", "-p", QUESTION]
        for args in ({"program": "cat", "path": self.file.name},
                     {"program": "/usr/bin/wc", "path": self.file.name},
                     {"program": "wc", "path": self.file.name, "argv": ["-c"]},
                     {"program": "wc", "path": "../outside.txt"}):
            with self.subTest(args=args):
                reply = agent.call("forged", "filter", args)
                code, out, err, bodies = self.execute(flags, [reply])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(len(bodies), 1)
                self.assertIn("filter", fixture.tools(bodies[0]))
                self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")

    def test_granted_filter_cannot_share_a_batch_with_a_write(self):
        self.require_filter()
        target = self.work / "must-stay-absent.txt"
        flags = ["--allow-write", target.name, "--allow-filter", "/usr/bin/wc", "--filter-arg", "-l", "-p", QUESTION]
        reply = batch(("write-first", "write", {"path": target.name, "content": "wrong"}),
                      ("filter-second", "filter", {"program": "wc", "path": self.file.name}))
        code, out, err, bodies = self.execute(flags, [reply])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertIn("filter", fixture.tools(bodies[0]))
        self.assertFalse(target.exists())

    def test_saved_session_does_not_restore_filter_permission(self):
        self.require_filter()
        self.env.pop("ZARYA_NO_SESSION", None)
        flags = ["--read-only", "--save-session", "filterfixture", "--allow-filter", "/usr/bin/wc",
                 "--filter-arg", "-l", "-p", "save original"]
        reply = agent.call("old-filter", "filter", {"program": "wc", "path": self.file.name})
        code, out, err, bodies = self.execute(flags, [reply, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertEqual(fixture.results(bodies[1])["old-filter"], "exit=0\nstdout:\n3\n\nstderr:\n")
        logs = list((self.home / "sessions").glob("*/filterfixture.jsonl"))
        self.assertEqual(len(logs), 1)
        before = logs[0].read_bytes()
        forged = agent.call("new-filter", "filter", {"program": "wc", "path": self.file.name})
        code, out, err, bodies = self.execute(["--read-only", "--resume", "filterfixture", "-p", "try again"], [forged])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("filter", fixture.tools(bodies[0]))
        self.assertEqual(logs[0].read_bytes(), before)
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\nthree\n")


if __name__ == "__main__":
    if sys.platform != "linux" or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixFilter.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
