# SPDX-License-Identifier: Apache-2.0
"""Offline read-only POSIX project client integration.

    python3 -B core/test/posix_project.py /absolute/path/to/zarya-posix

All inputs are disposable and the only model endpoint is a local SSE fixture.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent

SECRET = "PROJECT-SECRET-781D"
OUTSIDE = "OUTSIDE-SECRET-781D"
FINAL = "Готово, проверено 🐈"
QUESTION = "Проверь дерево проекта 🐾"


def tools(request):
    return {item["function"]["name"] for item in request.get("tools", [])}


def results(request):
    return {row.get("tool_call_id"): row.get("content", "") for row in request["messages"]
            if row.get("role") == "tool"}


class PosixProject(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    def setUp(self):
        wire.Chat.setUp(self)
        self.env.update(ZARYA_NO_SESSION="1")
        self.doc = "папка/пример.txt"
        (self.work / "папка").mkdir()
        (self.work / self.doc).write_text("первая строка\nneedle Жук 🐈\nпоследняя\n", encoding="utf-8")
        (self.work / ".git").mkdir()
        (self.work / ".git" / "hidden.txt").write_text(SECRET, encoding="utf-8")
        (self.work / ".env").write_text(SECRET, encoding="utf-8")
        (self.work / ".gitignore").write_text("ignored.txt\nignored-dir/\n", encoding="utf-8")
        (self.work / "ignored.txt").write_text("needle IGNORED-781D\n", encoding="utf-8")
        (self.work / "ignored-dir").mkdir()
        (self.work / "ignored-dir" / "nested.txt").write_text("needle NESTED-IGNORED-781D\n", encoding="utf-8")
        self.outside = self.root / "outside.txt"
        self.outside.write_text(OUTSIDE, encoding="utf-8")
        (self.work / "escape-link.txt").symlink_to(self.outside)
        os.link(self.outside, self.work / "hardlink.txt")
        os.mkfifo(self.work / "fifo.txt")

    def run_task(self, replies, *flags):
        start = len(self.requests)
        self.responses.extend(wire.http(x) for x in replies)
        try:
            proc = subprocess.run([str(self.exe), *(flags or ("--read-only",)), "-p", QUESTION], cwd=self.work,
                                  env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=12)
        finally:
            # A deliberately rejected call may end the process before the
            # final scripted response. Never leave it for the next task.
            self.responses.clear()
        bodies = [row[2] for row in self.requests[start:]]
        output = proc.stdout.decode("utf-8", errors="strict")
        error = proc.stderr.decode("utf-8", errors="strict")
        self.assertNotIn(SECRET, output + error + str(bodies))
        self.assertNotIn(OUTSIDE, output + error + str(bodies))
        self.assertNotIn(wire.HIDDEN, output + error)
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))
        return proc.returncode, output, error, bodies

    def call(self, ident, name, args):
        return agent.call(ident, name, args)

    def assert_denied(self, call, forbidden_path=None):
        code, out, err, bodies = self.run_task([call, wire.answer(FINAL)])
        self.assertTrue(bodies)
        if code == 0:
            self.assertGreaterEqual(len(bodies), 2, (out, err, bodies))
            texts = results(bodies[-1])
            self.assertTrue(texts, bodies[-1])
            self.assertTrue(any(value.lower().startswith("error") for value in texts.values()), texts)
        if forbidden_path is not None:
            self.assertFalse(forbidden_path.exists())

    def test_read_find_grep_and_ls_preserve_context_and_respect_ignore(self):
        calls = [("r", "read", {"path": self.doc}), ("l", "ls", {"path": "папка"}),
                 ("f", "find", {"pattern": "*.txt"}),
                 ("g", "grep", {"pattern": "needle", "literal": True})]
        replies = [self.call(ident, name, args) for ident, name, args in calls] + [wire.answer(FINAL)]
        code, out, err, req = self.run_task(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 5)
        self.assertEqual(tools(req[0]), {"read", "ls", "grep", "find"})
        self.assertEqual(req[0]["messages"][-1], {"role": "user", "content": QUESTION})
        for i, (ident, name, args) in enumerate(calls):
            self.assertEqual(tools(req[i]), tools(req[0]))
            self.assertIn(ident, results(req[i + 1]))
            assistant = req[i + 1]["messages"][-2]
            self.assertEqual(assistant["role"], "assistant")
            self.assertEqual(assistant["tool_calls"][0]["id"], ident)
            self.assertEqual(assistant["tool_calls"][0]["function"]["name"], name)
            self.assertEqual(json.loads(assistant["tool_calls"][0]["function"]["arguments"]), args)
            self.assertEqual(req[i + 1]["messages"][-1]["tool_call_id"], ident)
        self.assertIn("needle Жук 🐈", results(req[1])["r"])
        self.assertIn("пример.txt", results(req[2])["l"])
        found = results(req[3])["f"]
        grep = results(req[4])["g"]
        self.assertIn("пример.txt", found)
        self.assertIn("needle Жук 🐈", grep)
        for excluded in ("ignored.txt", "ignored-dir", "escape-link.txt", "hardlink.txt", "fifo.txt"):
            self.assertNotIn(excluded, found + grep)
        self.assertNotIn("IGNORED-781D", grep)
        self.assertNotIn("NESTED-IGNORED-781D", grep)

    def test_secrets_links_special_files_and_traversal_fail_closed(self):
        cases = [("read", {"path": ".env"}), ("read", {"path": ".git/hidden.txt"}),
                 ("read", {"path": "../outside.txt"}), ("read", {"path": str(self.outside)}),
                 ("read", {"path": "escape-link.txt"}), ("read", {"path": "hardlink.txt"}),
                 ("read", {"path": "fifo.txt"}), ("ls", {"path": ".."})]
        for i, (name, args) in enumerate(cases):
            with self.subTest(name=name, args=args):
                self.assert_denied(self.call("deny-" + str(i), name, args))

    def test_unadvertised_write_shell_and_workflow_cannot_execute(self):
        forbidden = self.work / "unexpected.txt"
        calls = [("write", {"path": forbidden.name, "content": "BAD"}),
                 ("edit", {"path": self.doc, "edits": [{"oldText": "needle", "newText": "BAD"}]}),
                 ("bash", {"command": "printf BAD > unexpected.txt"}),
                 ("fetch", {"url": "https://example.invalid/", "why": "fixture"}),
                 ("subagent", {"agent": "worker", "task": "write unexpected.txt"})]
        original = (self.work / self.doc).read_bytes()
        for i, (name, args) in enumerate(calls):
            with self.subTest(name=name):
                self.assert_denied(self.call("forbidden-" + str(i), name, args), forbidden)
                self.assertEqual((self.work / self.doc).read_bytes(), original)

    def test_bad_batch_never_performs_even_the_valid_read(self):
        calls = [agent.function(0, "r", "read", json.dumps({"path": self.doc})),
                 agent.function(1, "bad", "write", json.dumps({"path": "batch.txt", "content": "BAD"}))]
        batch = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
        code, out, err, bodies = self.run_task([batch, wire.answer(FINAL)])
        self.assertFalse((self.work / "batch.txt").exists())
        if code == 0:
            self.assertGreaterEqual(len(bodies), 2, (out, err))
            responses = results(bodies[-1])
            self.assertTrue(responses)
            self.assertTrue(any(value.lower().startswith("error") for value in responses.values()), responses)
            self.assertNotIn("needle Жук", str(responses))

    def test_valid_batch_preserves_distinct_ids_and_results(self):
        calls = [agent.function(0, "read-id-猫", "read", json.dumps({"path": self.doc})),
                 agent.function(1, "list-id", "ls", json.dumps({"path": "папка"}))]
        batch = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
        code, out, err, req = self.run_task([batch, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 2)
        self.assertEqual(tools(req[0]), {"read", "ls", "grep", "find"})
        assistant = req[1]["messages"][-3]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual([c["id"] for c in assistant["tool_calls"]], ["read-id-猫", "list-id"])
        rows = req[1]["messages"][-2:]
        self.assertEqual([r["role"] for r in rows], ["tool", "tool"])
        self.assertEqual([r["tool_call_id"] for r in rows], ["read-id-猫", "list-id"])
        self.assertIn("needle Жук 🐈", rows[0]["content"])
        self.assertIn("пример.txt", rows[1]["content"])

    def test_gitignore_patterns_are_case_sensitive(self):
        # Names differ by more than case, so both fixtures coexist even on a
        # case-insensitive filesystem; the extension tests pattern matching.
        with (self.work / ".gitignore").open("a", encoding="utf-8") as f:
            f.write("ignored*.TXT\n")
        (self.work / "ignored-upper.TXT").write_text("needle IGNORE-UPPER-781D\n", encoding="utf-8")
        (self.work / "ignored-more.txt").write_text("needle KEEP-LOWER-781D\n", encoding="utf-8")
        replies = [self.call("find", "find", {"pattern": "ignored*"}),
                   self.call("grep", "grep", {"pattern": "needle", "literal": True}), wire.answer(FINAL)]
        code, out, err, req = self.run_task(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 3)
        found = results(req[1])["find"]
        grep = results(req[2])["grep"]
        self.assertIn("ignored-more.txt", found)
        self.assertIn("KEEP-LOWER-781D", grep)
        self.assertNotIn("ignored-upper.TXT", found + grep)
        self.assertNotIn("IGNORE-UPPER-781D", grep)

    def test_relocated_google_credentials_are_not_read_or_searched(self):
        path = self.work / "cloud-config.txt"
        path.write_text("needle " + SECRET + "\n", encoding="utf-8")
        self.env["GOOGLE_APPLICATION_CREDENTIALS"] = str(path)
        self.assert_denied(self.call("credential", "read", {"path": path.name}))
        replies = [self.call("find", "find", {"pattern": "*.txt"}),
                   self.call("grep", "grep", {"pattern": "needle", "literal": True}), wire.answer(FINAL)]
        code, out, err, req = self.run_task(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 3)
        self.assertNotIn(path.name, results(req[1])["find"] + results(req[2])["grep"])

    def test_private_has_no_tools_and_rejects_forged_read(self):
        code, out, err, req = self.run_task([wire.answer(FINAL)], "--private")
        self.assertEqual(code, 0, (out, err))
        self.assertIn(FINAL, out)
        self.assertEqual(len(req), 1)
        self.assertFalse(tools(req[0]))
        self.assertNotIn("needle Жук", str(req))
        code, out, err, req = self.run_task([
            self.call("forged-private-read", "read", {"path": self.doc}), wire.answer(FINAL)], "--private")
        self.assertTrue(req)
        self.assertFalse(tools(req[0]))
        self.assertNotIn("needle Жук", out + err + str(req))
        if code == 0:
            self.assertGreater(len(req), 1, (out, err))
            rows = results(req[-1])
            self.assertTrue(rows)
            self.assertTrue(all(value.lower().startswith("error") for value in rows.values()), rows)

    def test_default_project_request_fails_without_contacting_model(self):
        # A flag different from --read-only or --private must not accidentally
        # be supplied by the helper when testing the default.
        start = len(self.requests)
        proc = subprocess.run([str(self.exe), "-p", QUESTION], cwd=self.work, env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(len(self.requests), start)
        self.assertNotIn(SECRET.encode(), proc.stdout + proc.stderr)
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))

    def test_large_read_retries_in_a_larger_buffer_and_enforces_limit(self):
        path = self.work / "large.txt"
        path.write_bytes(b"small\n" * 20000 + b"tail-for-second-buffer\n")
        read = self.call("tail", "read", {"path": path.name, "offset": 20001})
        code, out, err, requests = self.run_task([read, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertIn("tail-for-second-buffer", results(requests[1])["tail"])
        with path.open("ab") as handle:
            handle.truncate(8 * 1024 * 1024 + 1)
        self.assert_denied(read)

    def test_emergency_fold_keeps_tool_pair_and_source(self):
        self.env["ZARYA_CONTEXT"] = "6144"
        data = "begin marker\n" + "body row\n" * 1850 + "end marker\n"
        path = self.work / "long.txt"
        path.write_text(data, encoding="utf-8")
        read = self.call("long", "read", {"path": path.name})
        code, out, err, requests = self.run_task([read, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(requests), 2)
        rows = requests[1]["messages"]
        self.assertEqual(rows[-2]["tool_calls"][0]["id"], "long")
        shortened = results(requests[1])["long"]
        self.assertLess(len(shortened), len(data))
        self.assertIn("begin marker", shortened)
        self.assertIn("end marker", shortened)
        self.assertEqual(path.read_text(encoding="utf-8"), data)

    def test_read_cycle_stops_before_using_all_calls(self):
        replies = [self.call(f"again-{i}", "read", {"path": self.doc}) for i in range(16)]
        code, out, err, requests = self.run_task(replies + [wire.answer(FINAL)])
        self.assertNotEqual(code, 0, (out, err))
        self.assertIn("no progress", err)
        self.assertLess(len(requests), len(replies))

    def test_malformed_sse_batch_fails_closed(self):
        first = agent.function(0, "read-id", "read", json.dumps({"path": self.doc}))
        bad_cases = [
            wire.event({"tool_calls": [first, agent.function(1, "read-id", "ls", "{}")]}),
            wire.event({"tool_calls": [first, agent.function(1, "broken", "ls", '{"path":')]}),
        ]
        for malformed in bad_cases:
            with self.subTest(batch=malformed):
                code, out, err, req = self.run_task([malformed + agent.TOOL_END + wire.DONE, wire.answer(FINAL)])
                self.assertTrue(req)
                if code == 0:
                    self.assertGreater(len(req), 1, (out, err))
                    rows = results(req[-1])
                    self.assertTrue(rows)
                    self.assertTrue(all(value.lower().startswith("error") for value in rows.values()), rows)
                self.assertNotIn("needle Жук", out + err + str(req))


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixProject.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
