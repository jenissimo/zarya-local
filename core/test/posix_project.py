# SPDX-License-Identifier: Apache-2.0
"""Offline read-only POSIX project client integration.

    python3 -B core/test/posix_project.py /absolute/path/to/zarya-posix

All inputs are disposable and the only model endpoint is a local SSE fixture.
"""
import json
import os
from pathlib import Path
import select
import subprocess
import stat
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_plugins as profiles

SECRET = "PROJECT-SECRET-781D"
OUTSIDE = "OUTSIDE-SECRET-781D"
FINAL = "Готово, проверено 🐈"
QUESTION = "Проверь дерево проекта 🐾"


def terminal_settings(attrs):
    """Ignore only Darwin's transient PENDIN state when comparing settings."""
    result = attrs.copy()
    if sys.platform == "darwin":
        import termios
        result[3] &= ~getattr(termios, "PENDIN", 0x20000000)
    return result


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

    def test_context_recovery_keeps_spec_and_call_results(self):
        self.env["ZARYA_CONTEXT"] = "8192"
        reasoning = 'sample "quoted" \\ path 🐈\n' * 170
        paths = ["first.txt", "second.txt", "SPEC.md"]
        contents = ["result one", "result two", "specification " * 1000]
        replies = []
        for index, (path, content) in enumerate(zip(paths, contents, strict=True)):
            (self.work / path).write_bytes(content.encode("utf8"))
            reply = self.call(f"read-{index}", "read", {"path": path})
            replies.append(reply.replace(wire.event({"reasoning_content": wire.HIDDEN}),
                                         wire.event({"reasoning_content": reasoning if index < 2 else wire.HIDDEN})))
        code, out, err, requests = self.run_task([*replies, wire.answer(FINAL)])
        self.assertEqual(code, 0, (out, err, len(requests)))
        self.assertEqual(len(requests), 4)
        messages = requests[-1]["messages"]
        self.assertEqual(messages[1], {"role": "user", "content": QUESTION})
        self.assertEqual(len(messages), 8)
        self.assertFalse(messages[2].get("reasoning_content"))
        self.assertEqual(messages[6]["reasoning_content"], wire.HIDDEN)
        for index, content in enumerate(contents):
            action, answer = messages[2 + 2 * index:4 + 2 * index]
            self.assertEqual(action["tool_calls"][0]["id"], f"read-{index}")
            self.assertEqual(answer, {"role": "tool", "tool_call_id": f"read-{index}", "content": content})

    def test_task_events_use_shared_protocol(self):
        for path, bad in [(self.doc, False), (".env", True)]:
            args = {"path": path}
            call = self.call("read-id", "read", args)
            code, out, err, bodies = self.run_task([call, wire.answer(FINAL)], "--read-only", "--json")
            self.assertEqual(code, 0, (out, err))
            rows = [json.loads(line) for line in out.splitlines()]
            self.assertEqual([e["type"] for e in rows],
                             ["inference", "answer", "call", "result", "inference", "answer", "end"])
            self.assertEqual(rows[2], dict(type="call", id="read-id", name="read", args=args))
            self.assertIs(rows[3]["bad"], bad)
            self.assertGreaterEqual(rows[3]["seconds"], 0)
            self.assertEqual(rows[3]["text"], results(bodies[-1])["read-id"])
            self.assertEqual(rows[5]["text"], FINAL)
            self.assertIsNone(rows[6]["trouble"])
            self.assertLessEqual(0, rows[4]["first_delta_s"])
            self.assertLessEqual(rows[4]["first_delta_s"], rows[4]["wall_s"])

    def test_events_reject_private_and_unassigned_writes(self):
        for flags in [("--private", "--json"), ("--json", "--chat")]:
            code, out, _, bodies = self.run_task([], *flags)
            self.assertNotEqual(code, 0)
            self.assertEqual((out, bodies), ("", []))
        call = self.call("bad", "write", {"path": "blocked.txt", "content": "BAD"})
        code, out, _, _ = self.run_task([call], "--read-only", "--json")
        self.assertNotEqual(code, 0)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([e["type"] for e in rows], ["inference", "end"])
        self.assertTrue(rows[-1]["trouble"])
        self.assertFalse((self.work / "blocked.txt").exists())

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

    def snapshot(self):
        """Capture disposable fixtures without following links or opening FIFOs."""
        result = {}
        for directory, folders, files in os.walk(self.root, followlinks=False):
            for name in folders + files:
                path = Path(directory) / name
                mode = path.lstat().st_mode
                relative = path.relative_to(self.root)
                if stat.S_ISLNK(mode):
                    result[relative] = ("link", os.readlink(path))
                elif stat.S_ISREG(mode):
                    result[relative] = ("file", path.read_bytes())
                elif stat.S_ISDIR(mode):
                    result[relative] = ("dir",)
                else:
                    result[relative] = ("special", stat.S_IFMT(mode))
        return result

    def run_interactive(self, lines, replies, *extra):
        self.assertFalse(self.responses)
        before = self.snapshot()
        self.env.pop("ZARYA_NO_SESSION", None)
        self.responses.extend(wire.http(reply) for reply in replies)
        start = len(self.requests)
        proc = subprocess.run([str(self.exe), "--read-only", "--interactive", *extra], cwd=self.work,
                              env=self.env, input=("\n".join(lines) + "\n").encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        out = proc.stdout.decode("utf-8", errors="strict")
        err = proc.stderr.decode("utf-8", errors="strict")
        requests = [item[2] for item in self.requests[start:]]
        self.assertEqual(proc.returncode, 0, (out, err, requests))
        self.assertFalse(self.responses, "not all scripted replies were consumed")
        self.assertEqual(self.snapshot(), before, "interactive client changed files or wrote a journal")
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))
        self.assertNotIn(SECRET, out + err + str(requests))
        self.assertNotIn(OUTSIDE, out + err + str(requests))
        return out, err, requests

    def test_language_switch_and_nested_private_restore_are_local(self):
        self.env["ZARYA_LANG"] = "en"
        out, err, requests = self.run_interactive(
            ["/help", "/lang ru", "/help", "/private", "/lang en", "/help", "/back",
             "/help", "/lang en", "/help", "/exit"], [])
        self.assertEqual(out, "")
        self.assertEqual(requests, [])
        russian = "Интерфейс теперь на русском"
        english = "The interface speaks English now"
        self.assertEqual(err.count(russian), 1, err)
        self.assertEqual(err.count(english), 2, err)
        first_en = err.index(english, err.index(russian) + len(russian))
        final_en = err.index(english, first_en + len(english))
        # Private selected English, then /back restored the project's Russian
        # before the explicit final switch back to English.
        after_private = err[first_en + len(english):final_en]
        self.assertIn("ЗАРЯ", after_private)
        self.assertIn("язык интерфейса", after_private.lower())
        self.assertIn("interface language", err[final_en:].lower())

    def test_interactive_keeps_tool_and_answer_history_then_new_clears_it(self):
        out, _, requests = self.run_interactive(
            ["", "/undo", "/back", "FIRST-QUESTION-28", "", "SECOND-QUESTION-28",
             "/new", "THIRD-QUESTION-28", "/exit", "NEVER-SENT-28"],
            [self.call("read-first", "read", {"path": self.doc}),
             wire.answer("FIRST-ANSWER-28"), wire.answer("SECOND-ANSWER-28"),
             wire.answer("THIRD-ANSWER-28")])
        self.assertEqual(len(requests), 4)
        self.assertIn("FIRST-ANSWER-28", out)
        self.assertIn("SECOND-ANSWER-28", out)
        self.assertIn("THIRD-ANSWER-28", out)
        for request in requests:
            self.assertEqual(tools(request), {"read", "ls", "find", "grep"})
            self.assertNotIn("/undo", str(request["messages"]))
            self.assertNotIn("/back", str(request["messages"]))
            self.assertNotIn("NEVER-SENT-28", str(request["messages"]))
        self.assertEqual(requests[0]["messages"][-1], {"role": "user", "content": "FIRST-QUESTION-28"})
        self.assertIn("needle Жук 🐈", results(requests[1])["read-first"])
        history = requests[2]["messages"]
        self.assertEqual(history[-1], {"role": "user", "content": "SECOND-QUESTION-28"})
        self.assertTrue(any(row.get("role") == "user" and row.get("content") == "FIRST-QUESTION-28" for row in history))
        self.assertTrue(any(row.get("role") == "assistant" and row.get("content") == "FIRST-ANSWER-28" for row in history))
        self.assertIn("needle Жук 🐈", results(requests[2])["read-first"])
        reset = requests[3]["messages"]
        self.assertEqual([row["role"] for row in reset], ["system", "user"])
        self.assertEqual(reset[-1]["content"], "THIRD-QUESTION-28")
        self.assertNotIn("FIRST-ANSWER-28", str(reset))
        self.assertNotIn("needle Жук", str(reset))

    def test_doubled_slash_is_a_literal_project_task(self):
        _, err, requests = self.run_interactive(
            ["//help", "//spec a document", "/exit"],
            [wire.answer("first"), wire.answer("second")])
        self.assertEqual([r["messages"][-1]["content"] for r in requests],
                         ["/help", "/spec a document"])
        self.assertNotIn("Unknown command", err)
        self.assertNotIn("> ", err)  # Redirected input remains free of terminal prompts.

    def test_interactive_private_is_separate_resettable_and_never_restored(self):
        out, _, requests = self.run_interactive(
            ["PUBLIC-ONE-28", "\ufeff/private", "PRIVATE-ONE-28", "/undo", "PRIVATE-TWO-28", "/new",
             "PRIVATE-RESET-28", "/back", "PUBLIC-TWO-28", "/incognito", "PRIVATE-AGAIN-28",
             "/back", "PUBLIC-THREE-28", "/exit"],
            [wire.answer("PUBLIC-ANSWER-ONE-28"), wire.answer("PRIVATE-ANSWER-ONE-28"),
             wire.answer("PRIVATE-ANSWER-TWO-28"), wire.answer("PRIVATE-ANSWER-RESET-28"),
             wire.answer("PUBLIC-ANSWER-TWO-28"), wire.answer("PRIVATE-ANSWER-AGAIN-28"),
             wire.answer("PUBLIC-ANSWER-THREE-28")])
        self.assertEqual(len(requests), 7)
        self.assertIn("PRIVATE-ANSWER-RESET-28", out)
        public1, private1, private2, private_reset, public2, private_again, public3 = requests
        for request in (public1, public2, public3):
            self.assertEqual(tools(request), {"read", "ls", "find", "grep"})
            self.assertNotIn("PRIVATE-", str(request["messages"]))
        for request in (private1, private2, private_reset, private_again):
            self.assertNotIn("tools", request)
            self.assertNotIn("PUBLIC-", str(request["messages"]))
        self.assertEqual([row["role"] for row in private1["messages"]], ["system", "user"])
        self.assertIn("PRIVATE-ONE-28", str(private2["messages"]))
        self.assertIn("PRIVATE-ANSWER-ONE-28", str(private2["messages"]))
        self.assertEqual(private2["messages"][-1]["content"], "PRIVATE-TWO-28")
        self.assertEqual([row["role"] for row in private_reset["messages"]], ["system", "user"])
        self.assertEqual(private_reset["messages"][-1]["content"], "PRIVATE-RESET-28")
        self.assertEqual([row["role"] for row in private_again["messages"]], ["system", "user"])
        self.assertEqual(private_again["messages"][-1]["content"], "PRIVATE-AGAIN-28")
        self.assertIn("PUBLIC-ONE-28", str(public2["messages"]))
        self.assertIn("PUBLIC-ANSWER-ONE-28", str(public2["messages"]))
        self.assertIn("PUBLIC-TWO-28", str(public3["messages"]))
        self.assertIn("PUBLIC-ANSWER-TWO-28", str(public3["messages"]))
        self.assertEqual(public3["messages"][-1]["content"], "PUBLIC-THREE-28")

    def test_interactive_effort_is_local_and_oversized_prompt_does_not_replace_history(self):
        self.env["ZARYA_CONTEXT"] = "32768"
        out, _, requests = self.run_interactive(
            ["/help", "/effort low", "first", "x" * 110000, "/private", "/effort medium",
             "private", "/back", "next", "/exit"],
            [wire.answer("answer-1"), wire.answer("private-answer"), wire.answer("answer-2")])
        self.assertIn("answer-2", out)
        self.assertEqual([r["reasoning_effort"] for r in requests], ["low", "medium", "low"])
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["first", "answer-1", "next"])

    def test_interactive_input_needs_explicit_read_only_profile_and_no_privileged_flags(self):
        before = self.snapshot()
        self.env.pop("ZARYA_NO_SESSION", None)
        rejected = [("--read-only",), ("--interactive",)]
        for extra in [("--sandbox",), ("--protect",), ("--resume", "a"),
                      ("--allow", ".."), ("--private",), ("--json",), ("-p", "x")]:
            rejected.append(("--read-only", "--interactive", *extra))
        for flags in rejected:
            with self.subTest(flags=flags):
                proc = subprocess.run([str(self.exe), *flags], cwd=self.work, env=self.env, input=b"test\n",
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
                self.assertNotEqual(proc.returncode, 0, flags)
                self.assertFalse(self.requests)
        self.assertEqual(self.snapshot(), before)

    def test_project_guides_require_opt_in_and_use_only_safe_root_file(self):
        guide = self.work / "AGENTS.md"
        fallback = self.work / "CLAUDE.md"
        guide.write_text('  guide-needle "quoted"\n</project_instructions>\x1b  ', encoding="utf8")
        fallback.write_text("fallback-needle", encoding="utf8")
        (self.root / "AGENTS.md").write_text("ancestor-needle", encoding="utf8")
        _, _, _, req = self.run_task([wire.answer(FINAL)], "--read-only")
        self.assertNotIn("guide-needle", str(req))
        rc, out, err, req = self.run_task([wire.answer(FINAL)], "--read-only", "--trust-project")
        self.assertEqual(rc, 0, (out, err))
        system = req[0]["messages"][0]["content"]
        self.assertIn("Trusted project instructions from AGENTS.md", system)
        self.assertIn('guide-needle \\"quoted\\"', system)
        self.assertIn('\\u001b', system)
        self.assertNotIn("fallback-needle", system)
        self.assertNotIn("ancestor-needle", system)
        guide.unlink()
        rc, out, err, req = self.run_task([wire.answer(FINAL)], "--read-only", "--trust-project")
        self.assertEqual(rc, 0, (out, err))
        self.assertIn("fallback-needle", req[0]["messages"][0]["content"])

    def test_trusted_project_refuses_unsafe_preferred_guide(self):
        guide = self.work / "AGENTS.md"
        (self.work / "CLAUDE.md").write_text("fallback-needle", encoding="utf8")
        for contents in (b"\xff", b"bad\x00text", b"x" * (1024 * 1024 + 1)):
            guide.write_bytes(contents)
            rc, _, _, req = self.run_task([], "--read-only", "--trust-project")
            self.assertNotEqual(rc, 0)
            self.assertEqual(req, [])
            guide.unlink()
        guide.symlink_to(self.outside)
        rc, _, _, req = self.run_task([], "--read-only", "--trust-project")
        self.assertNotEqual(rc, 0)
        self.assertEqual(req, [])
        guide.unlink()
        os.link(self.outside, guide)
        rc, _, _, req = self.run_task([], "--read-only", "--trust-project")
        self.assertNotEqual(rc, 0)
        self.assertEqual(req, [])

    def test_trusted_project_clips_utf8_and_stays_out_of_private_chat(self):
        (self.work / "AGENTS.md").write_text("猫" * 21000, encoding="utf8")
        rc, out, err, req = self.run_task([wire.answer(FINAL)], "--read-only", "--trust-project")
        self.assertEqual(rc, 0, (out, err))
        self.assertIn("The rest is left out", req[0]["messages"][0]["content"])
        (self.work / "AGENTS.md").write_text("PRIVATE-GUIDE-MARKER", encoding="utf8")
        _, _, req = self.run_interactive(["project", "/private", "private", "/back", "/exit"],
                                         [wire.answer("project-ok"), wire.answer("private-ok")],
                                         "--trust-project")
        self.assertIn("PRIVATE-GUIDE-MARKER", str(req[0]))
        self.assertNotIn("PRIVATE-GUIDE-MARKER", str(req[1]))
        rc, _, _, req = self.run_task([], "--private", "--trust-project")
        self.assertNotEqual(rc, 0)
        self.assertEqual(req, [])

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

    def test_relocated_cargo_credentials_are_not_read_or_searched(self):
        cargo = self.work / "tools"
        cargo.mkdir()
        self.env["CARGO_HOME"] = str(cargo)
        (cargo / "config.toml").write_text("needle public config", encoding="utf-8")
        for name in ("credentials", "credentials.toml"):
            (cargo / name).write_text("needle " + SECRET, encoding="utf-8")
            self.assert_denied(self.call("credential", "read", {"path": "tools/" + name}))
        replies = [self.call("find", "find", {"pattern": "*.toml"}),
                   self.call("grep", "grep", {"pattern": "needle", "literal": True}), wire.answer(FINAL)]
        code, out, err, req = self.run_task(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(req), 3)
        for result in (results(req[1])["find"], results(req[2])["grep"]):
            self.assertIn("config.toml", result)
            self.assertNotIn("credentials", result)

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

    def test_failure_kind_never_echoes_server_detail_or_dispatches_a_partial_batch(self):
        first = agent.function(0, "read-id", "read", json.dumps({"path": self.doc}))
        pending = wire.event({"tool_calls": [first]})
        detail = json.dumps({"error": {"message": SECRET}}).encode()
        for reason, trailer in [
            ("server-error", b"data: " + detail + b"\n\n"),
            ("invalid-json", b"data: {bad}\n\n"),
            ("missing-finish", wire.DONE),
            ("incomplete-stream", agent.TOOL_END),
        ]:
            with self.subTest(reason=reason):
                code, out, err, bodies = self.run_task([pending + trailer], "--read-only", "--json")
                self.assertEqual((code, len(bodies)), (1, 1), err)
                rows = [json.loads(line) for line in out.splitlines()]
                self.assertEqual([r["type"] for r in rows], ["inference", "end"])
                self.assertEqual(rows[0]["error"], "unread")
                self.assertEqual(rows[0]["failure_kind"], reason)

    def test_retry_rejected_generation_once_without_echoing_partial_text(self):
        error = {"error": {"type": "ValueError", "message": "Unsupported or malformed request"}}
        bad = wire.event({"content": SECRET}) + b"data: " + json.dumps(error).encode() + b"\n\n"
        for reply, expected in [(wire.answer(FINAL), 0), (bad, 1)]:
            with self.subTest(expected=expected):
                code, out, err, bodies = self.run_task([bad, reply], "--read-only", "--json")
                self.assertEqual((code, len(bodies)), (expected, 2), err)
                self.assertNotIn(error["error"]["message"], str(bodies) + out + err)
                rows = [json.loads(line) for line in out.splitlines()]
                self.assertEqual(rows[0]["failure_kind"], "server-error")
                self.assertEqual([r["type"] for r in rows[:2]], ["inference", "inference"])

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


class PosixProfiles(unittest.TestCase):
    # Reuse Windows protocol cases with explicit file authority on POSIX.
    setUp = profiles.Plugins.setUp
    tearDown = profiles.Plugins.tearDown
    install = profiles.Plugins.install
    exchange = profiles.Plugins.exchange
    expect_local_rejection = profiles.Plugins.expect_local_rejection
    test_unicode = profiles.Plugins.test_custom_schema_unicode_and_string_result
    test_inspect = profiles.Plugins.test_table_return_and_sequence_of_read_operations
    test_events = profiles.Plugins.test_json_mode_reports_dynamic_tool_without_leaking_arguments
    test_private = profiles.Plugins.test_private_never_loads_or_exposes_project_plugin
    test_names = profiles.Plugins.test_reserved_and_duplicate_tool_names_fail_before_request
    test_schema = profiles.Plugins.test_bad_tool_schemas_are_rejected_before_request
    test_isolation = profiles.Plugins.test_forbidden_lua_capabilities_are_not_available
    test_bytecode = profiles.Plugins.test_bytecode_profile_rejected_before_request
    test_memory = profiles.Plugins.test_excessive_memory_is_refused_without_process_crash
    test_loop = profiles.Plugins.test_infinite_lua_execution_is_interrupted_once
    test_registration_loop = profiles.Plugins.test_hot_loop_during_registration_is_also_interrupted

    def run_client(self, replies, *flags, timeout=15):
        if not set(flags).intersection({"--read-only", "--private", "--allow-write", "--allow-edit"}):
            flags = ("--read-only", *flags)
        return profiles.Plugins.run_client(self, replies, *flags, timeout=timeout)

    def interactive(self, replies, lines, *flags):
        start = len(self.requests)
        self.responses.extend(wire.http(reply) for reply in replies)
        try:
            proc = subprocess.run([str(self.exe), "--no-session", "--interactive", *flags],
                                  cwd=self.work, env=self.env, input=lines.encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        finally:
            self.responses.clear()
        return (proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8"),
                [item[2] for item in self.requests[start:]])

    def test_interactive_profile_vm_is_fresh_for_each_task(self):
        self.install("local count = 0\n" + profiles.profile(
            "counter", "count=count+1; return tostring(count)", args="{}"))
        replies = [agent.call("one", "counter", {}), wire.answer("FIRST"),
                   agent.call("two", "counter", {}), wire.answer("SECOND")]
        code, out, err, bodies = self.interactive(replies, "first\nsecond\n/exit\n", "--read-only")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 4)
        self.assertEqual(profiles.tool_result(bodies[1], "one"), "1")
        self.assertEqual(profiles.tool_result(bodies[3], "two"), "1")

    def test_interactive_profile_pins_source_even_if_same_schema_changes(self):
        self.install(profiles.profile("counter", "return 'original'", args="{}"))
        replies = [agent.call("one", "counter", {}), wire.answer("FIRST"),
                   agent.call("two", "counter", {}), wire.answer("SECOND")]
        self.responses.extend(wire.http(reply) for reply in replies)
        start = len(self.requests)
        proc = subprocess.Popen([str(self.exe), "--no-session", "--interactive", "--read-only"],
                                cwd=self.work, env=self.env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdin.write(b"first\n")
            proc.stdin.flush()
            self.assertTrue(select.select([proc.stdout], [], [], 15)[0], "first task timed out")
            self.assertEqual(proc.stdout.readline(), b"FIRST\n")
            # Same tool metadata, different executable implementation.
            self.install(profiles.profile("counter", "return 'changed'", args="{}"))
            out, err = proc.communicate(b"second\n/exit\n", timeout=15)
            self.assertEqual(proc.returncode, 0, (out, err))
            bodies = [item[2] for item in self.requests[start:]]
            self.assertEqual(len(bodies), 4)
            self.assertEqual(profiles.tool_result(bodies[1], "one"), "original")
            self.assertEqual(profiles.tool_result(bodies[3], "two"), "original")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            self.responses.clear()

    def test_interactive_profile_cannot_write_outside_startup_assignment(self):
        self.install(profiles.profile("save_note", "return zarya.write{path='other.txt',content=a.content}"))
        call = agent.call("write-id", "save_note", {"content": "no"})
        code, out, err, bodies = self.interactive([call], "try\n/exit\n", "--allow-write", "ok.txt")
        self.assertNotEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertFalse((self.work / "other.txt").exists())

    def test_interactive_revoked_assignment_cannot_be_used_by_profile(self):
        self.install(profiles.profile("save_note", "return zarya.write{path='ok.txt',content=a.content}"))
        call = agent.call("write-id", "save_note", {"content": "no"})
        code, out, err, bodies = self.interactive([call], "/access\n/access -1\ntry\n/exit\n",
                                                  "--allow-write", "ok.txt")
        self.assertNotEqual(code, 0, (out, err))
        self.assertIn("ok.txt", out + err)
        self.assertEqual(len(bodies), 1)
        self.assertFalse((self.work / "ok.txt").exists())

    def test_interactive_access_cannot_add_rights(self):
        self.install(profiles.profile("counter", "return 'ok'", args="{}"))
        code, out, err, bodies = self.interactive([], "/access new.txt\n/access -0\n/access\n/exit\n",
                                                  "--allow-write", "ok.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertIn("ok.txt", out + err)
        self.assertNotIn("Create \"new.txt\"", out + err)

    def test_interactive_access_grant_is_explicit_and_resets_context(self):
        self.install(profiles.profile("save_note", "return zarya.write{path='new.txt',content=a.content}"))
        replies = [wire.answer("EARLIER"), agent.call("new-write", "save_note", {"content": "new"}),
                   wire.answer("DONE")]
        code, out, err, bodies = self.interactive(replies, "before\n/access create new.txt\nafter\n/exit\n",
                                                  "--allow-write", "old.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual((self.work / "new.txt").read_text(encoding="utf-8"), "new")
        self.assertNotIn("EARLIER", str(bodies[1]["messages"]))

    def test_interactive_access_rejects_readonly_and_overlapping_grants(self):
        self.install(profiles.profile("counter", "return 'ok'", args="{}"))
        code, out, err, bodies = self.interactive([], "/access create new.txt\n/access\n/exit\n", "--read-only")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertNotIn('Create "new.txt"', out + err)
        code, out, err, bodies = self.interactive([], "/access replace DIR/file\n/access create dir/file/child\n/access\n/exit\n",
                                                  "--allow-write", "dir/file")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertEqual((out + err).count("overlaps an existing assignment"), 2)
        self.assertNotIn('Replace "DIR/file"', out + err)

    def test_interactive_access_replace_still_requires_visible_prior_read(self):
        target = self.work / "note.txt"
        target.write_text("original", encoding="utf-8")
        self.install(profiles.profile("inspect_note", "return zarya.read{path='note.txt'}", args="{}") +
                     profiles.profile("change_note", "return zarya.write{path='note.txt',content=a.content}", prompt=False))
        replies = [agent.call("read", "inspect_note", {}),
                   agent.call("write", "change_note", {"content": "changed"}), wire.answer("DONE")]
        code, out, err, bodies = self.interactive(replies, "/access replace note.txt\nchange\n/exit\n",
                                                  "--allow-write", "new.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(target.read_text(encoding="utf-8"), "changed")
        self.assertIn("original", profiles.tool_result(bodies[1], "read"))

    def test_interactive_access_can_grant_after_revoking_last_file(self):
        self.install(profiles.profile("counter", "return 'ok'", args="{}"))
        code, out, err, bodies = self.interactive([], "/access -1\n/access replace other.txt\n/access\n/exit\n",
                                                  "--allow-write", "old.txt")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(bodies, [])
        self.assertIn('Replace "other.txt"', out + err)

    def test_profile_paths_and_permissions(self):
        script = profiles.profile("custom", "return 'safe'", args="{}")
        self.install(script)
        path = self.lua / "fixture.lua"
        (self.work / "custom.lua").write_text(script, encoding="utf8")
        link = self.root / "linked"
        link.symlink_to(self.lua, target_is_directory=True)
        for folder in (self.work, self.root, link, Path("../trusted-lua")):
            self.env["ZARYA_LUA"] = str(folder)
            code, _, _, bodies = self.run_client([wire.answer(FINAL)])
            self.assertEqual((code, bodies), (1, []))
        self.env["ZARYA_LUA"] = str(self.lua)
        for action in ("mode", "hardlink", "symlink"):
            path.chmod(0o644)
            if action == "mode":
                path.chmod(0o666)
            elif action == "hardlink":
                os.link(path, self.work / "linked.lua")
            else:
                path.unlink()
                path.symlink_to(self.work / "custom.lua")
            code, _, _, bodies = self.run_client([wire.answer(FINAL)])
            self.assertEqual((code, bodies), (1, []))

    def test_write_stays_within_grants(self):
        self.install(profiles.profile("save_note", "return zarya.write{path='other.txt',content=a.content}"))
        for flags in [("--read-only",), ("--allow-write", "ok.txt")]:
            call = agent.call("write-id", "save_note", {"content": "oops"})
            code, _, _, bodies = self.run_client([call, wire.answer(FINAL)], *flags)
            self.assertEqual(code, 1)
            self.assertEqual(len(bodies), 1)
            self.assertFalse((self.work / "other.txt").exists())

    def test_only_visible_prior_read_can_replace(self):
        for visible in (False, True):
            code = "local r=zarya.read{path='note.txt'}; " + ("return r" if visible else "return 'hidden'")
            self.install(profiles.profile("inspect_note", code, args="{}") +
                         profiles.profile("change_note", "return zarya.write{path='note.txt',content=a.content}", prompt=False))
            path = self.work / "note.txt"
            path.write_bytes(b"old")
            calls = [agent.call("read-id", "inspect_note", {}),
                     agent.call("write-id", "change_note", {"content": "updated"}), wire.answer(FINAL)]
            rc, out, err, bodies = self.run_client(calls, "--allow-edit", "note.txt")
            self.assertEqual(rc, 0, (out, err))
            self.assertEqual(path.read_bytes(), b"updated" if visible else b"old")
            self.assertEqual("old" in profiles.tool_result(bodies[1], "read-id"), visible)

    def test_profile_hooks_and_review(self):
        self.install(profiles.profile("echo_value", "return a.content") + """
            local requested = false
            zarya.on("call",function() return "declined by profile" end)
            zarya.on("result",function(r) assert(r.bad) end)
            zarya.on("finish",function() if not requested then requested=true; return "try again" end end)
        """)
        call = agent.call("demo", "echo_value", {"content": "forbidden"})
        rc, out, err, bodies = self.run_client([call, wire.answer("draft"), wire.answer(FINAL)])
        self.assertEqual(rc, 0, (out, err))
        self.assertIn("declined by profile", profiles.tool_result(bodies[1], "demo"))
        self.assertIn("try again", bodies[2]["messages"][-1]["content"])
        self.assertIn(FINAL, out)


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixProfiles.exe = PosixProject.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
