# SPDX-License-Identifier: Apache-2.0
"""Exercise the standalone project console with piped UTF-8 input and a loopback peer.

    python -B -X utf8 core/test/native_console.py path/to/standalone.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


def messages(path):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    return [row["m"] for row in rows if "m" in row]


class Console(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.sessions = self.home / "sessions"

    tearDown = wire.Chat.tearDown

    def console(self, lines, replies, *flags):
        start = len(self.requests)
        for reply in replies:
            self.responses.append(wire.http(wire.answer(reply) if isinstance(reply, str) else reply))
        out, err = wire.Chat.client(self, "--interactive", *flags, stdin="\n".join(lines) + "\n")
        self.assertEqual(out.splitlines(), [r for r in replies if isinstance(r, str)])
        self.assertFalse(self.responses)
        bodies = [request[2] for request in self.requests[start:]]
        self.assertEqual(len(bodies), len(replies))
        self.assertNotIn(agent.SECRET, str(bodies) + out + err)
        for body in bodies:
            self.assertEqual(body["messages"][0]["role"], "system")
        return bodies, err

    def history(self, body, *expected):
        turns = [(r["role"], r["content"]) for r in body["messages"][1:]]
        self.assertEqual(turns, [("user" if i % 2 == 0 else "assistant", s) for i, s in enumerate(expected)])

    def files(self):
        return list(self.sessions.glob("*/*.jsonl"))

    def test_tool_turn_then_followup_and_continue(self):
        first = 'Прочти "пример" 🐾'
        read = agent.call("tool-1", "read", {"path": self.file})
        turns, status = self.console([first, "А дальше?", "/exit", "ignored"], [read, "Прочитано", "Конец"])
        self.assertIn("[1] read ...", status)
        self.assertIn("[1] read  done", status)
        self.assertNotIn(self.file, status)
        self.assertNotIn("needle.[x]", status)
        self.history(turns[0], first)
        call, result = turns[1]["messages"][-2:]
        self.assertEqual(call["tool_calls"][0]["id"], "tool-1")
        self.assertEqual(result["tool_call_id"], "tool-1")
        self.assertIn("needle.[x] 🐈", result["content"])
        path, = self.files()
        old = messages(path)
        self.assertEqual([r["role"] for r in old], ["user", "assistant", "tool", "assistant", "user", "assistant"])
        self.assertEqual(turns[2]["messages"][1:], old[:-1])
        self.assertEqual([r["content"] for r in old[-3:]], ["Прочитано", "А дальше?", "Конец"])
        prefix = path.read_bytes()
        (continued,), _ = self.console(["Дальше", "/quit", "ignored"], ["Хорошо"], "-c")
        self.assertEqual(continued["messages"][1:-1], old)
        self.assertEqual(self.files(), [path])
        self.assertTrue(path.read_bytes().startswith(prefix))
        self.assertEqual([m["content"] for m in messages(path)[-2:]], ["Дальше", "Хорошо"])

    def seed(self):
        bodies, _ = self.console(["first", "/clear", "second", "/new", "third", "/exit"], ["A", "B", "C"])
        paths = self.files()
        self.assertEqual(len(paths), 3)
        by_question = {messages(p)[0]["content"]: p for p in paths}
        ordered = []
        for i, (question, reply) in enumerate(zip(("first", "second", "third"), ("A", "B", "C"))):
            self.history(bodies[i], question)
            path = by_question[question]
            self.assertEqual([m["content"] for m in messages(path)], [question, reply])
            # Use deterministic modification order even on coarse clocks.
            stamp = 946684800 + 60*i
            os.utime(path, (stamp, stamp))
            ordered.append(path)
        return ordered

    def test_resume_by_name_can_switch_back_to_a_previous_log(self):
        a, b, c = self.seed()
        saved = c.read_bytes()
        lines = [f"/resume {a.name}", "a1", f"/resume {b.name}", "b1", f"/resume {a.name}", "a2", "/quit"]
        bodies, _ = self.console(lines, ["A1", "B1", "A2"])
        self.history(bodies[0], "first", "A", "a1")
        self.history(bodies[1], "second", "B", "b1")
        self.history(bodies[2], "first", "A", "a1", "A1", "a2")
        self.assertCountEqual(self.files(), [a, b, c])
        self.assertEqual([m["content"] for m in messages(a)], ["first", "A", "a1", "A1", "a2", "A2"])
        self.assertEqual([m["content"] for m in messages(b)], ["second", "B", "b1", "B1"])
        self.assertEqual(c.read_bytes(), saved)

    def test_numbered_resume_excludes_current_and_zero_cancels(self):
        a, b, c = self.seed()
        saved = a.read_bytes()
        bodies, menu = self.console(["/resume", "0", "still here", "/resume", "1", "switched", "/exit"],
                                    ["C1", "B1"], "-c")
        self.assertRegex(menu, r"(?<!\d)1(?!\d)")
        self.history(bodies[0], "third", "C", "still here")
        self.history(bodies[1], "second", "B", "switched")
        self.assertCountEqual(self.files(), [a, b, c])
        self.assertEqual(a.read_bytes(), saved)
        self.assertEqual(messages(c)[-1]["content"], "C1")
        self.assertEqual(messages(b)[-1]["content"], "B1")

    def test_private_cycles_are_isolated_and_back_restores_project(self):
        lines = ["project-1", "/private", "secret-1", "secret-2", "/back", "project-2",
                 "/incognito", "secret-3", "/back", "project-3", "/exit"]
        turns, err = self.console(lines, ["public-A", "hidden-A", "hidden-B", "public-B", "hidden-C", "public-C"])
        for i in (1, 2, 4):
            self.assertNotIn("tools", turns[i])
            self.assertNotIn("project-", str(turns[i]["messages"][1:]))
        self.history(turns[1], "secret-1")
        self.history(turns[2], "secret-1", "hidden-A", "secret-2")
        self.history(turns[4], "secret-3")
        project = ["project-1", "public-A", "project-2", "public-B", "project-3", "public-C"]
        for count, i in enumerate((0, 3, 5)):
            self.assertTrue(turns[i]["tools"])
            self.history(turns[i], *project[:2*count + 1])
        path, = self.files()
        self.assertEqual([m["content"] for m in messages(path)], project)
        persisted = str(agent.files(self.home))
        for marker in ("secret-1", "secret-2", "secret-3", "hidden-A", "hidden-B", "hidden-C"):
            self.assertNotIn(marker, err)
            self.assertNotIn(marker, persisted)
            self.assertNotIn(marker, str([turns[i] for i in (0, 3, 5)]))

    def test_back_keeps_selected_session_even_when_another_is_newer(self):
        a, b, c = self.seed()
        untouched = [p.read_bytes() for p in (b, c)]
        turns, _ = self.console([f"/resume {a.name}", "/private", "private-only", "/back", "continued", "/exit"],
                                ["temporary", "A1"])
        self.history(turns[0], "private-only")
        self.history(turns[1], "first", "A", "continued")
        self.assertCountEqual(self.files(), [a, b, c])
        self.assertEqual([m["content"] for m in messages(a)], ["first", "A", "continued", "A1"])
        self.assertEqual([p.read_bytes() for p in (b, c)], untouched)

    def test_no_session_preserves_history_only_until_exit(self):
        before = agent.files(self.root)
        turns, _ = self.console(["one", "two", "/clear", "three", "/quit"], ["A", "B", "C"], "--no-session")
        self.assertTrue(turns[0]["tools"])
        self.history(turns[1], "one", "A", "two")
        self.history(turns[2], "three")
        (next_turn,), _ = self.console(["four", "/exit"], ["D"], "--no-session")
        self.history(next_turn, "four")
        self.assertEqual(agent.files(self.root), before)

    def test_pasted_private_commands_with_unicode_space_and_bom(self):
        for edge, command in [("\ufeff", "/private"), ("\u00a0", "/incognito"),
                              ("\u200b", "/private"), ("\u3000", "/PRIVATE")]:
            with self.subTest(edge=edge, command=command):
                before = agent.files(self.root)
                lines = [edge + command + edge, "private-only", edge + "/clear" + edge,
                         "next secret", edge + "/back" + edge, "/exit"]
                turns, _ = self.console(lines, ["One", "Two"])
                self.history(turns[0], "private-only")
                self.history(turns[1], "next secret")
                self.assertTrue(all("tools" not in turn for turn in turns))
                self.assertEqual(agent.files(self.root), before)

    def test_command_parsing_preserves_the_original_question(self):
        text = "  Пример\u00a0с пробелами  "
        (turn,), _ = self.console([text, "/exit"], ["A"])
        self.history(turn, text)
        self.assertEqual(messages(self.files()[0])[0]["content"], text)

    def test_overfull_input_does_not_discard_a_live_dialog(self):
        self.env["ZARYA_CONTEXT"] = "32768"
        for options in [("--no-session",), ()]:
            with self.subTest(options=options):
                turns, status = self.console(["one", "x" * 110000, "two", "/exit"], ["A", "B"], *options)
                self.assertIn("Context full", status)
                self.history(turns[1], "one", "A", "two")
        self.assertEqual([m["content"] for m in messages(self.files()[0])], ["one", "A", "two", "B"])

    def test_menu_uses_a_short_unicode_preview(self):
        question = "🐈" * 70 + "DO-NOT-PREVIEW"
        self.console([question, "/quit"], ["A"])
        _, menu = self.console(["/resume", "0", "/quit"], [])
        self.assertIn("🐈" * 70 + "…", menu)
        self.assertNotIn("DO-NOT-PREVIEW", menu)
        self.assertEqual(messages(self.files()[0])[0]["content"], question)

    def test_json_requires_headless_task(self):
        before = agent.files(self.root)
        for flags in (("--json",), ("--interactive", "--json"), ("--interactive", "-p", "-"),
                      ("--interactive", "--private"), ("--interactive", "--chat"), ("--read-only",), ("-c",)):
            with self.subTest(flags=flags):
                out, _ = wire.Chat.client(self, *flags, stdin="must not reach peer\n/exit\n", code=1)
                self.assertEqual(out, "")
        self.assertFalse(self.requests)
        self.assertEqual(agent.files(self.root), before)

    def test_console_can_start_in_picker_and_reject_a_bad_switch(self):
        a, b, c = self.seed()
        saved = [p.read_bytes() for p in (a, c)]
        lines = ["2", "follow", "/resume ../bad", "still here", "/exit"]
        turns, status = self.console(lines, ["A1", "A2"], "-r")
        self.history(turns[0], "second", "B", "follow")
        self.history(turns[1], "second", "B", "follow", "A1", "still here")
        self.assertIn("Cannot open", status)
        self.assertEqual([p.read_bytes() for p in (a, c)], saved)
        self.assertEqual(messages(b)[-1]["content"], "A2")

    def test_no_project_log_for_private_only_or_empty_console(self):
        before = agent.files(self.root)
        self.console(["", "  ", "/new", "/clear", "/exit"], [])
        turns, _ = self.console(["/private", "secret", "/clear", "second", "/new", "/undo", "third",
                                 "/back", "/exit"], ["A", "B", "C"])
        self.history(turns[0], "secret")
        self.history(turns[1], "second")
        self.history(turns[2], "third")
        self.assertTrue(all("tools" not in turn for turn in turns))
        self.assertEqual(agent.files(self.root), before)

    def test_protected_console_restores_tools_without_restoring_old_read_permission(self):
        read = agent.call("view", "read", {"path": self.file})
        write = agent.call("replace", "write", {"path": self.file, "content": "unexpected"})
        original = (self.work / self.file).read_bytes()
        turns, status = self.console(["inspect", "/private", "hi", "/back", "/build next", "/exit"],
                                     [read, "A", "B", write, "C"], "--protect")
        self.assertNotIn("tools", turns[2])
        self.assertTrue(turns[3]["tools"])
        self.assertIn("[1] write  failed", status)
        self.assertTrue(turns[-1]["messages"][-1]["content"].startswith("error: "))
        self.assertEqual((self.work / self.file).read_bytes(), original)
        audit, = (self.home / "iterations").glob("*/events.jsonl")
        events = [json.loads(line)["event"] for line in audit.read_bytes().splitlines()]
        self.assertEqual(events.count("session"), 2)
        self.assertEqual(events.count("final"), 2)

    def test_unknown_slash_commands_are_local_and_double_slash_is_literal(self):
        (turn,), _ = self.console(["/unrecognized", "//hello", "/exit"], ["A"])
        self.history(turn, "/hello")
        self.assertNotIn(b"unrecognized", self.files()[0].read_bytes())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Console.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
