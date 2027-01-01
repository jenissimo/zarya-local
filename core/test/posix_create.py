# SPDX-License-Identifier: Apache-2.0
"""POSIX create-only project integration with a disposable loopback model.

    python3 -B core/test/posix_create.py /absolute/path/to/zarya-posix
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import posix_project as fixture


QUESTION = "Create the fixture files"
FINAL = "CREATE-FIXTURE-COMPLETE"
SCHEMA = {"read", "ls", "find", "grep", "write"}


def batch(*calls):
    items = [agent.function(i, ident, name, json.dumps(args, ensure_ascii=False))
             for i, (ident, name, args) in enumerate(calls)]
    return wire.event({"tool_calls": items}) + agent.TOOL_END + wire.DONE


class PosixCreate(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    snapshot = fixture.PosixProject.snapshot

    def setUp(self):
        fixture.PosixProject.setUp(self)
        # The profile itself must avoid durable history without relying on an
        # opt-out environment variable supplied by the fixture.
        self.env.pop("ZARYA_NO_SESSION", None)

    def execute(self, flags, replies=(), stdin=QUESTION + "\n"):
        start = len(self.requests)
        # Callbacks can change a destination after the request reaches the
        # local model but before it sends the corresponding tool call.
        self.responses = changes.Replies()
        self.responses.extend(reply if callable(reply) else wire.http(reply) for reply in replies)
        try:
            proc = subprocess.run([str(self.exe), *flags], cwd=self.work, env=self.env,
                                  input=stdin.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        finally:
            self.responses.clear()
        out = proc.stdout.decode("utf-8", "strict")
        err = proc.stderr.decode("utf-8", "strict")
        requests = [item[2] for item in self.requests[start:]]
        self.assertNotIn(fixture.SECRET, out + err + str(requests))
        self.assertNotIn(fixture.OUTSIDE, out + err + str(requests))
        self.assertNotIn(wire.HIDDEN, out + err)
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))
        return proc.returncode, out, err, requests

    def test_unicode_create_two_allowed_files_and_schema(self):
        first, second = "папка/новый 🐈.txt", "second.txt"
        a, b = "кириллица 🐾\r\nlast\n", "two\n"
        replies = [agent.call("a", "write", {"path": first, "content": a}),
                   agent.call("b", "write", {"path": second, "content": b, "preserve": "existing files"}),
                   wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-write", first, "--allow-write", second, "-p", "-"], replies)
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 3)
        for request in req:
            self.assertEqual(fixture.tools(request), SCHEMA)
            system = request["messages"][0]["content"]
            self.assertIn(first, system)
            self.assertIn(second, system)
            self.assertNotIn("You cannot change files", system)
        for ident, response in (("a", req[1]), ("b", req[2])):
            self.assertFalse(fixture.results(response)[ident].lower().startswith("error"))
        for name, expected in ((first, a.encode()), (second, b.encode())):
            path = self.work / name
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_grants_rejected_before_contacting_the_model(self):
        for names in ((".env",), ("a\\b.txt",), ("node_modules/b.txt",),
                      ("./one", "one"), ("one", "ONE"), ("src/a", "src")):
            with self.subTest(names=names):
                flags = [arg for name in names for arg in ("--allow-write", name)]
                code, out, err, req = self.execute([*flags, "-p", "-"])
                self.assertNotEqual(code, 0, (out, err))
                self.assertFalse(req)

    def test_empty_create_readback_and_refusal_to_replace(self):
        path = "empty-file"
        calls = [agent.call("first", "write", {"path": "./" + path, "content": ""}),
                 agent.call("replace", "write", {"path": path, "content": "wrong"}),
                 agent.call("read", "read", {"path": path}), wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-write", "./" + path, "-p", "-"], calls)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual((self.work / path).read_bytes(), b"")
        self.assertEqual(len(req), 4)
        self.assertTrue(fixture.results(req[2])["replace"].lower().startswith("error"))
        self.assertFalse(fixture.results(req[3])["read"].lower().startswith("error"))

    def test_occupied_and_late_arriving_target_return_errors_and_continue(self):
        occupied, late = self.work / "occupied.txt", self.work / "late.txt"
        occupied.write_bytes(b"original\n")
        def arrive():
            late.write_bytes(b"human appeared\n")
            return wire.http(agent.call("late", "write", {"path": late.name, "content": "wrong"}))
        replies = [agent.call("occupied", "write", {"path": occupied.name, "content": "wrong"}),
                   arrive, wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-write", occupied.name, "--allow-write", late.name, "-p", "-"], replies)
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 3)
        for ident, response in (("occupied", req[1]), ("late", req[2])):
            self.assertTrue(fixture.results(response)[ident].lower().startswith("error"))
        self.assertEqual(occupied.read_bytes(), b"original\n")
        self.assertEqual(late.read_bytes(), b"human appeared\n")

    def test_missing_parent_is_not_created_and_returns_tool_error(self):
        name = "absent/created.txt"
        call = agent.call("missing", "write", {"path": name, "content": "wrong"})
        code, out, err, req = self.execute(["--allow-write", name, "-p", "-"], [call, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertTrue(fixture.results(req[1])["missing"].lower().startswith("error"))
        self.assertFalse((self.work / "absent").exists())

    def test_unwritable_directory_returns_tool_error(self):
        if os.geteuid() == 0:
            self.skipTest("root can bypass the fixture directory permissions")
        folder = self.work / "locked"
        folder.mkdir(mode=0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        name = "locked/created.txt"
        call = agent.call("locked", "write", {"path": name, "content": "wrong"})
        code, out, err, req = self.execute(["--allow-write", name, "-p", "-"], [call, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertTrue(fixture.results(req[1])["locked"].lower().startswith("error"))
        self.assertFalse((self.work / name).exists())

    def test_bad_batch_rejected_before_first_write(self):
        good = "good.txt"
        valid = ("ok", "write", {"path": good, "content": "must not be written"})
        bads = [("range", "write", {"path": "not-allowed.txt", "content": "bad"}),
                ("duplicate", "write", {"path": "./" + good, "content": "bad"}),
                ("zero", "write", {"path": good, "content": "bad\x00data"}),
                ("unknown", "write", {"path": good, "content": "bad", "extra": True}),
                ("type", "write", {"path": good, "content": 7}),
                ("edit", "edit", {"path": good, "edits": []}),
                ("bash", "bash", {"command": "true"})]
        before = self.snapshot()
        for bad in bads:
            with self.subTest(case=bad[0]):
                code, out, err, req = self.execute(["--allow-write", good, "-p", "-"],
                                                    [batch(valid, bad), wire.answer(FINAL)])
                self.assertNotEqual(code, 0, (out, err))
                self.assertEqual(len(req), 1)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse((self.work / good).exists())

    def test_secret_symlink_and_traversal_never_write(self):
        # Invalid grants may be rejected during startup or on batch validation;
        # neither case may execute a write or alter the surrounding fixtures.
        self.env["CARGO_HOME"] = str(self.work / "папка")
        for name in (".env", "escape-link.txt", "../outside.txt", "папка/../bad.txt",
                     "папка/credentials", "папка/credentials.toml"):
            with self.subTest(path=name):
                before = self.snapshot()
                call = agent.call("deny", "write", {"path": name, "content": "bad"})
                code, out, err, req = self.execute(["--allow-write", name, "-p", "-"], [call, wire.answer(FINAL)])
                if code == 0:
                    self.assertGreaterEqual(len(req), 2, (out, err))
                    self.assertTrue(fixture.results(req[-1])["deny"].lower().startswith("error"))
                self.assertEqual(self.snapshot(), before)

    def test_read_only_and_incompatible_modes_never_gain_write(self):
        name = "denied.txt"
        before = self.snapshot()
        modes = [("--read-only", "--allow-write", name), ("--private", "--allow-write", name),
                 ("--allow-write", name, "--sandbox", "--allow-output", "build"), ("--allow-write", name, "--protect", "--read-only"),
                 ("--allow-write", name, "--allow", "."), ("--allow-write", name, "--trust-project")]
        for flags in modes:
            with self.subTest(flags=flags):
                code, _, _, req = self.execute([*flags, "-p", "-"], [])
                self.assertNotEqual(code, 0)
                self.assertFalse(req)
                self.assertEqual(self.snapshot(), before)
        code, out, err, req = self.execute(["--read-only", "-p", "-"],
            [agent.call("fake", "write", {"path": name, "content": "bad"}), wire.answer(FINAL)])
        self.assertTrue(req)
        self.assertNotIn("write", fixture.tools(req[0]))
        self.assertFalse((self.work / name).exists())
        self.assertEqual(self.snapshot(), before)

    def test_spec_only_publishes_the_approved_revision(self):
        path = self.work / "SPEC.md"
        accepted = "# Revision 2\n\nПроверка 🐾\n"

        def revise():
            self.assertFalse(path.exists())
            return wire.http(wire.answer(accepted))

        replies = [wire.answer("# Revision 1"), revise, wire.answer(FINAL)]
        code, out, err, req = self.execute(["--allow-write", "./SPEC.md", "--interactive"], replies,
                                           "/spec draft it\nadd tests\n/approve\n/exit\n")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 3)
        self.assertEqual(path.read_bytes(), accepted.encode())
        self.assertIn("add tests", str(req[1]["messages"]))

    def test_interactive_private_is_separate_and_has_no_tools(self):
        name = "interactive-created.txt"
        lines = "/build public question\n/private\nprivate question\n/back\nsecond public\n/exit\n"
        replies = [agent.call("create", "write", {"path": name, "content": "saved\n"}),
                   wire.answer("PUBLIC-FIRST"), wire.answer("PRIVATE-ANSWER"), wire.answer("PUBLIC-SECOND")]
        code, out, err, req = self.execute(["--allow-write", name, "--interactive"], replies, lines)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 4)
        self.assertEqual(fixture.tools(req[0]), SCHEMA)
        self.assertNotIn("tools", req[2])
        self.assertEqual(fixture.tools(req[3]), SCHEMA)
        self.assertNotIn("public question", str(req[2]["messages"]))
        self.assertNotIn("private question", str(req[3]["messages"]))
        self.assertNotIn("PRIVATE-ANSWER", str(req[3]["messages"]))
        self.assertEqual((self.work / name).read_bytes(), b"saved\n")
        self.assertEqual(stat.S_IMODE((self.work / name).stat().st_mode), 0o600)


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    if not path.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixCreate.exe = path.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
