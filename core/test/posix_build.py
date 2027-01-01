# SPDX-License-Identifier: Apache-2.0
"""Integration checks for the POSIX isolated build profile.

    python3 -B core/test/posix_build.py /absolute/path/to/zarya-posix [--bwrap /absolute/path/to/bwrap]

The project, home and scripted loopback model are disposable. The optional
bwrap is an operator-supplied trusted executable. Without it the tests that
actually start the isolated build backend are skipped; refusal and schema
checks still run. No external network, model, or real project is used.
"""
import argparse
import json
import os
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import time
import unittest

import blood_chat as wire
import native_agent as agent
import posix_project as fixture


FINAL = "BUILD-FIXTURE-COMPLETE-921"
QUESTION = "Inspect and build this disposable project"
SOURCE = b'#include <stdio.h>\nint main(void) { puts("BUILD-OK-921"); return 0; }\n'
EDITED = SOURCE.replace(b"BUILD-OK-921", b"BUILD-EDITED-922")


def batch(*calls):
    parts = [agent.function(i, ident, name, json.dumps(args, ensure_ascii=False))
             for i, (ident, name, args) in enumerate(calls)]
    return wire.event({"tool_calls": parts}) + agent.TOOL_END + wire.DONE


class PosixBuild(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    bwrap = None

    def setUp(self):
        fixture.PosixProject.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.home.chmod(0o700)
        (self.work / "src").mkdir()
        self.source = self.work / "src" / "main.c"
        self.source.write_bytes(SOURCE)
        self.neighbor = self.work / "src" / "unlisted.c"
        self.neighbor.write_text("UNLISTED-NEIGHBOR-SECRET-921\n", encoding="utf-8")
        self.host_secret = self.root / "host-only-secret.txt"
        self.host_secret.write_text("HOST-ONLY-SECRET-921\n", encoding="utf-8")
        (self.home / "home-secret.txt").write_text("HOME-SECRET-921\n", encoding="utf-8")

    def execute(self, flags, replies=(), timeout=20):
        self.assertFalse(self.responses)
        start = len(self.requests)
        self.responses.extend(wire.http(reply) for reply in replies)
        try:
            proc = subprocess.run([str(self.exe), *flags], cwd=self.work, env=self.env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=timeout)
        finally:
            self.responses.clear()
        out = proc.stdout.decode("utf-8", "strict")
        err = proc.stderr.decode("utf-8", "strict")
        bodies = [row[2] for row in self.requests[start:]]
        # The protocol preserves the model's own reasoning between tool
        # calls, but the terminal must never print it.
        self.assertNotIn(wire.HIDDEN, out + err)
        for secret in (fixture.SECRET, fixture.OUTSIDE,
                       "UNLISTED-NEIGHBOR-SECRET-921", "HOST-ONLY-SECRET-921", "HOME-SECRET-921"):
            self.assertNotIn(secret, out + err + str(bodies))
        for body in bodies:
            for row in body["messages"]:
                if row["role"] == "tool":
                    self.assertNotIn(wire.HIDDEN, row["content"])
        return proc.returncode, out, err, bodies

    def sandbox(self, *additional):
        if self.bwrap is None:
            self.skipTest("pass --bwrap with an explicitly trusted binary for isolated execution")
        return ["--sandbox", "--bwrap", str(self.bwrap), *additional, "-p", QUESTION]

    def assert_response(self, bodies, index, name, contains):
        self.assertGreater(len(bodies), index)
        actual = fixture.results(bodies[index])[name]
        self.assertIn(contains, actual)
        return actual

    def test_read_only_project_inspection_has_no_bash(self):
        request = agent.call("inspect", "read", {"path": "src/main.c"})
        code, out, err, bodies = self.execute(["--read-only", "-p", QUESTION],
                                               [request, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 2)
        self.assertNotIn("bash", fixture.tools(bodies[0]))
        self.assertIn("BUILD-OK-921", fixture.results(bodies[1])["inspect"])
        self.assertEqual(self.source.read_bytes(), SOURCE)

    def test_private_has_no_tools_or_bash(self):
        code, out, err, bodies = self.execute(["--private", "-p", QUESTION], [wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("tools", bodies[0])
        forged = agent.call("private-bash", "bash", {"command": "echo forbidden"})
        code, out, err, bodies = self.execute(["--private", "-p", QUESTION], [forged])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("tools", bodies[0])

    def test_forged_bash_without_sandbox_cannot_run(self):
        marker = self.work / "must-not-exist.txt"
        call = agent.call("forged-bash", "bash", {"command": "touch must-not-exist.txt"})
        code, out, err, bodies = self.execute(["--read-only", "-p", QUESTION], [call])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("bash", fixture.tools(bodies[0]))
        self.assertFalse(marker.exists())

    def test_incompatible_or_unscoped_flags_are_rejected_before_model(self):
        for flags in (["--sandbox", "--read-only"], ["--sandbox", "--private"],
                      ["--sandbox", "--chat"], ["--build-input", "src/main.c"],
                      ["--bwrap", "/not-a-real-bwrap"], ["--sandbox", "--bwrap", "/missing/bwrap"], []):
            with self.subTest(flags=flags):
                code, out, err, bodies = self.execute([*flags, "-p", QUESTION])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(bodies, [], "invalid profile reached the model")
        self.assertEqual(self.source.read_bytes(), SOURCE)

    def test_sandbox_without_inputs_has_only_build_profile_tools(self):
        flags = self.sandbox()
        code, out, err, bodies = self.execute(flags, [wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertIn("bash", fixture.tools(bodies[0]))
        self.assertIn(FINAL, out)

    def test_sensitive_toolchain_overlap_refused_before_model(self):
        alias = self.home / "tool-alias"
        alias.symlink_to("/usr/bin", target_is_directory=True)
        for path in ("/usr/bin/bash", str(alias / "bash")):
            self.env["AWS_SHARED_CREDENTIALS_FILE"] = path
            code, out, err, bodies = self.execute(self.sandbox())
            self.assertNotEqual(code, 0)
            self.assertEqual(bodies, [])

    def test_relocated_cargo_profile_overlapping_toolchain_refused_before_model(self):
        self.env["CARGO_HOME"] = "/usr/bin"
        code, out, err, bodies = self.execute(self.sandbox())
        self.assertNotEqual(code, 0)
        self.assertEqual(bodies, [])

    def test_missing_or_invalid_group_refuses_build_before_model(self):
        for group in ("", str(self.work), "/sys/fs/cgroup/../tmp", "/sys/fs/cgroup/absent-zarya-fixture"):
            with self.subTest(group=group):
                self.env["ZARYA_BUILD_CGROUP"] = group
                code, out, err, bodies = self.execute(self.sandbox())
                self.assertNotEqual(code, 0)
                self.assertIn("ZARYA_BUILD_CGROUP", err)
                self.assertEqual(bodies, [])

    def test_link_inputs_refused_before_command(self):
        alias = self.work / "alias.txt"
        alias.symlink_to(self.host_secret)
        call = agent.call("bad", "bash", {"command": "echo SHOULD-NOT-RUN"})
        code, out, err, bodies = self.execute(self.sandbox("--build-input", alias.name), [call, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assert_response(bodies, 1, "bad", "error: build input missing or inaccessible")

    def test_exit_status_output_limits_and_control_bytes(self):
        cases = [
            ("printf 'failed' >&2; exit 7", "exit=7\nstdout:\n\nstderr:\nfailed"),
            ("python3 -c \"print('x'*70000)\"", "error: sandbox command output limit exceeded"),
            ("printf '\\033[31mno'", "error: unsafe or non-text sandbox output"),
        ]
        for command, expected in cases:
            with self.subTest(command=command):
                call = agent.call("check", "bash", {"command": command})
                code, out, err, bodies = self.execute(self.sandbox(), [call, wire.answer(FINAL)])
                self.assertEqual(code, 0, (out, err))
                self.assert_response(bodies, 1, "check", expected)

    def test_real_gcc_build_runs_only_assigned_input(self):
        flags = self.sandbox("--build-input", "src/main.c")
        compile_run = agent.call("compile", "bash", {
            "command": "gcc -o app src/main.c && ./app", "timeout": 30})
        code, out, err, bodies = self.execute(flags, [compile_run, wire.answer(FINAL)], timeout=40)
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertEqual(len(bodies), 2)
        self.assertIn("bash", fixture.tools(bodies[0]))
        result = self.assert_response(bodies, 1, "compile", "exit=0\nstdout:\n")
        self.assertIn("BUILD-OK-921", result)
        self.assertIn("\nstderr:\n", result)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertFalse((self.work / "app").exists(), "sandbox output escaped into the project")

    def test_edit_then_build_uses_current_explicit_input(self):
        flags = self.sandbox("--allow-edit", "src/main.c", "--build-input", "src/main.c")
        replies = [
            agent.call("read", "read", {"path": "src/main.c"}),
            agent.call("edit", "edit", {"path": "src/main.c", "oldText": "BUILD-OK-921", "newText": "BUILD-EDITED-922"}),
            agent.call("compile", "bash", {"command": "gcc -o app src/main.c && ./app", "timeout": 30}),
            wire.answer(FINAL),
        ]
        code, out, err, bodies = self.execute(flags, replies, timeout=45)
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertEqual(len(bodies), 4)
        self.assertNotIn("error", fixture.results(bodies[2])["edit"].lower())
        result = self.assert_response(bodies, 3, "compile", "exit=0\nstdout:\n")
        self.assertIn("BUILD-EDITED-922", result)
        self.assertEqual(self.source.read_bytes(), EDITED)
        self.assertFalse((self.work / "app").exists())

    def test_unassigned_secret_home_host_and_network_are_inaccessible(self):
        flags = self.sandbox("--build-input", "src/main.c")
        host = shlex.quote(str(self.host_secret))
        # The only possible network attempt targets the disposable scripted
        # loopback server; it never sends an external packet.
        command = (
            "test -r src/main.c || exit 31; "
            "if test -r src/unlisted.c; then echo BAD-NEIGHBOR; exit 32; fi; "
            "if test -r .env; then echo BAD-ENV; exit 33; fi; "
            "if test -r \"$HOME/home-secret.txt\"; then echo BAD-HOME; exit 34; fi; "
            f"if test -r {host}; then echo BAD-HOST; exit 35; fi; "
            f"if (printf 'GET / HTTP/1.0\\r\\n\\r\\n' > /dev/tcp/127.0.0.1/{self.port}) 2>/dev/null; "
            "then echo BAD-NETWORK; exit 36; fi; "
            "printf 'ISOLATED-923\\n'"
        )
        call = agent.call("isolation", "bash", {"command": command, "timeout": 10})
        code, out, err, bodies = self.execute(flags, [call, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err, bodies))
        result = self.assert_response(bodies, 1, "isolation", "exit=0\nstdout:\n")
        self.assertIn("ISOLATED-923", result)
        self.assertNotIn("BAD-", result)
        self.assertEqual(self.source.read_bytes(), SOURCE)

    def test_temporary_artifacts_do_not_persist_between_calls(self):
        flags = self.sandbox()
        first = agent.call("first", "bash", {"command": "printf sentinel > local.tmp; test -f local.tmp", "timeout": 10})
        second = agent.call("second", "bash", {"command": "test ! -e local.tmp && printf 'FRESH-924\\n'", "timeout": 10})
        code, out, err, bodies = self.execute(flags, [first, second, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertEqual(len(bodies), 3)
        self.assert_response(bodies, 1, "first", "exit=0\n")
        self.assert_response(bodies, 2, "second", "exit=0\nstdout:\nFRESH-924")
        self.assertFalse((self.work / "local.tmp").exists())

    def test_timeout_and_invalid_model_arguments_fail_safely(self):
        flags = self.sandbox()
        timeout = agent.call("timeout", "bash", {"command": "while :; do :; done", "timeout": 1})
        code, out, err, bodies = self.execute(flags, [timeout, wire.answer(FINAL)], timeout=15)
        self.assertEqual(code, 0, (out, err, bodies))
        self.assertTrue(fixture.results(bodies[1])["timeout"].lower().startswith("error:"))
        for args in ({"command": "echo no", "timeout": 0}, {"command": "echo no", "timeout": 121},
                     {"command": "echo no", "timeout": "1"}, {"command": "echo no", "argv": ["-c"]}):
            with self.subTest(args=args):
                forged = agent.call("invalid", "bash", args)
                code, out, err, bodies = self.execute(flags, [forged])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(len(bodies), 1)

    def wait_for_sleep(self, client):
        # Observe only descendants of our disposable client. Sending SIGINT
        # on the model request alone would race with namespace creation.
        deadline = time.monotonic() + 6
        while client.poll() is None and time.monotonic() < deadline:
            pending = [client.pid]
            for pid in pending:
                root = Path("/proc") / str(pid)
                try:
                    if (root / "comm").read_text().strip() == "sleep":
                        fd = os.pidfd_open(pid)
                        self.addCleanup(os.close, fd)
                        return fd
                    children = (root / "task" / str(pid) / "children").read_text()
                    pending.extend(map(int, children.split()))
                except (FileNotFoundError, ProcessLookupError):
                    continue
            time.sleep(.02)
        self.fail("sandbox descendant did not start")

    def interrupt_build(self, interactive):
        args = self.sandbox()
        if interactive:
            args = [*args[:-2], "--interactive"]
        call = agent.call("slow", "bash", {"command": "sleep 45 & wait", "timeout": 30})
        self.responses.extend([wire.http(call), wire.http(wire.answer(FINAL))])
        with subprocess.Popen([str(self.exe), *args], cwd=self.work, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True) as client:
            try:
                if interactive:
                    client.stdin.write(("/lang ru\n/build " + QUESTION + "\n").encode())
                    client.stdin.flush()
                child = self.wait_for_sleep(client)
                os.killpg(client.pid, signal.SIGINT)
                later = b"Next task\n/exit\n" if interactive else None
                out, err = client.communicate(later, timeout=5)
            finally:
                if client.poll() is None:
                    client.kill()
                    client.wait()
        self.assertEqual(client.returncode, 0 if interactive else 130, (out, err))
        self.assertIn("Сборка отменена".encode() if interactive else b"Build cancelled", out + err)
        if interactive:
            self.assertIn("Ctrl+C для отмены".encode(), out + err)
        poller = select.poll()
        poller.register(child, select.POLLIN)
        self.assertTrue(poller.poll(2000), "sandbox descendant survived cancellation")
        self.assertEqual(len(self.requests), 2 if interactive else 1)
        if interactive:
            body = self.requests[1][2]
            self.assertEqual(body["messages"][-1]["content"], "Next task")
            self.assertIn("operator cancelled", fixture.results(body)["slow"])
            self.assertIn(FINAL.encode(), out)

    def test_interrupted_task_exits_130_without_retry(self):
        self.interrupt_build(False)

    def test_interrupted_interactive_build_returns_to_prompt(self):
        self.interrupt_build(True)

    def test_bash_and_write_cannot_share_a_batch(self):
        target = self.work / "must-not-exist.txt"
        flags = self.sandbox("--allow-write", target.name)
        reply = batch(("write-first", "write", {"path": target.name, "content": "wrong"}),
                      ("bash-second", "bash", {"command": "echo wrong"}))
        code, out, err, bodies = self.execute(flags, [reply])
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    if sys.platform != "linux":
        sys.exit("These checks require Linux.")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--bwrap", type=Path)
    args = parser.parse_args()
    if not args.executable.is_absolute() or (args.bwrap is not None and not args.bwrap.is_absolute()):
        parser.error("executable and --bwrap must be absolute paths")
    PosixBuild.exe = args.executable.resolve(strict=True)
    PosixBuild.bwrap = args.bwrap
    unittest.main(argv=sys.argv[:1], verbosity=2)
