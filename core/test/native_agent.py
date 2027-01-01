# SPDX-License-Identifier: Apache-2.0
"""Exercise the native Windows client with disposable project files and a loopback model.

    python -B core/test/native_agent.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import stat
import sys
import unittest

import blood_chat as wire


QUESTION = 'Проверь "пример" 🐾\nВторая строка'
FINAL = "Готово 🐈"
SECRET = "private-fixture-781d9c"
TOOL_END = wire.event({}, "tool_calls")


def function(index, key, name, arguments):
    return {"index": index, "id": key, "type": "function",
            "function": {"name": name, "arguments": arguments}}


def call(key, name, args):
    raw = json.dumps(args, ensure_ascii=False)
    mid = len(raw) // 2
    first = function(0, key, name, raw[:mid])
    tail = {"index": 0, "function": {"arguments": raw[mid:]}}
    return (wire.event({"reasoning_content": wire.HIDDEN}) + wire.event({"tool_calls": [first]})
            + wire.event({"tool_calls": [tail]}) + TOOL_END + wire.DONE)


def files(root):
    # Compare contents as well as names. Never descend into a junction.
    found = {}

    def visit(folder):
        for p in folder.iterdir():
            name = p.relative_to(root)
            info = p.lstat()
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                found[name] = "link"
            elif stat.S_ISDIR(info.st_mode):
                found[name] = "directory"
                visit(p)
            else:
                found[name] = p.read_bytes()
    visit(root)
    return found


class NativeAgent(unittest.TestCase):
    def setUp(self):
        # Reuse the same HTTP/1.1 fixture and isolated HOME as the chat tests.
        wire.Chat.setUp(self)
        # The line-mode suites assert terminal scrollback. NativeTui and
        # Restore remove this override to exercise real console defaults.
        self.env["ZARYA_TUI"] = "0"
        # These isolated tool fixtures assert that *nothing* is persisted.
        # native_sessions.py exercises the normal, durable project mode.
        self.env.update(APPDATA=str(self.home), LOCALAPPDATA=str(self.home), ZARYA_NO_SESSION="1",
                        ZARYA_TRACE=str(self.root / "trace"))
        self.file = "папка/пример 1.txt"
        (self.work / "папка").mkdir()
        (self.work / self.file).write_bytes('before\r\nneedle.[x] 🐈\r\nafter'.encode())
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.work / ".git").mkdir()
        for folder in (self.outside, self.work / ".git"):
            (folder / "hidden.txt").write_text("needle.[x] " + SECRET, encoding="utf8")
        (self.work / ".env").write_text(SECRET, encoding="utf8")
        (self.work / "settings-42.txt").write_text(SECRET, encoding="utf8")
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.work / "settings-42.txt")

    tearDown = wire.Chat.tearDown

    def exchange(self, responses, *, args=("--read-only", "-p", "-"), stdin=QUESTION, code=0):
        before = files(self.root)
        at = len(self.requests)
        self.responses.extend(responses)
        out, err = wire.Chat.client(self, *args, stdin=stdin, code=code)
        self.assertFalse(self.responses, "the client did not complete the scripted exchange")
        self.assertEqual(files(self.root), before, "project, journal or temporary files changed")
        self.assertNotIn(SECRET, out + err)
        bodies = []
        for path, headers, body in self.requests[at:]:
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(headers.get_content_type(), "application/json")
            self.assertIs(body["stream"], True)
            self.assertNotIn(SECRET, json.dumps(body, ensure_ascii=False))
            bodies.append(body)
        if code:
            self.assertEqual(out, "")
        return out, bodies

    def tools(self, *calls):
        replies = [wire.chunked(call(f"call-{i}", name, args)) for i, (name, args) in enumerate(calls)]
        replies.append(wire.http(wire.answer(FINAL)))
        out, bodies = self.exchange(replies)
        self.assertEqual(out.splitlines(), [FINAL])
        self.assertEqual(len(bodies), len(replies))
        first = bodies[0]
        history = first["messages"]
        self.assertEqual([m["role"] for m in history], ["system", "user"])
        self.assertEqual(history[-1]["content"], QUESTION)
        self.assertNotIn("needle.[x]", json.dumps(first, ensure_ascii=False))
        schemas = first["tools"]
        self.assertCountEqual([t["function"]["name"] for t in schemas], ["read", "ls", "find", "grep"])
        for t in schemas:
            self.assertEqual(t["type"], "function")
            spec = t["function"]
            schema = spec["parameters"]
            self.assertEqual(schema["type"], "object")
            self.assertEqual(schema["properties"]["path"]["type"], "string")
            required = {"read": ["path"], "find": ["pattern"], "grep": ["pattern"]}.get(spec["name"], [])
            self.assertCountEqual(schema.get("required", []), required)
        results = []
        for i, (name, args) in enumerate(calls):
            next_body = bodies[i + 1]
            self.assertEqual(next_body["tools"], schemas)
            rows = next_body["messages"]
            self.assertEqual(rows[:-2], history)
            assistant, result = rows[-2:]
            self.assertEqual(assistant["role"], "assistant")
            one, = assistant["tool_calls"]
            self.assertEqual(one["id"], f"call-{i}")
            self.assertEqual(one["type"], "function")
            self.assertEqual(one["function"]["name"], name)
            self.assertEqual(json.loads(one["function"]["arguments"]), args)
            self.assertEqual(result["role"], "tool")
            self.assertEqual(result["tool_call_id"], one["id"])
            self.assertIsInstance(result["content"], str)
            results.append(result["content"])
            history = rows
        return results

    def denied(self, *calls):
        for result in self.tools(*calls):
            self.assertTrue(result.startswith("error: "), result)

    def test_read_and_continue(self):
        full, part = self.tools(("read", {"path": self.file}),
                                ("read", {"path": self.file, "offset": 2, "limit": 1}))
        self.assertEqual(full.splitlines(), ["before", "needle.[x] 🐈", "after"])
        self.assertIn("needle.[x] 🐈", part)
        self.assertNotIn("before", part)
        self.assertNotIn("after", part)

    def test_listing_find_and_literal_grep(self):
        listing, matches, lines = self.tools(("ls", {"path": "."}),
                                            ("find", {"pattern": "*.txt"}),
                                            ("grep", {"pattern": "needle.[x]", "glob": "*.txt", "literal": True}))
        self.assertIn("папка", listing)
        self.assertIn(self.file, matches)
        self.assertIn(self.file, lines)
        self.assertIn("needle.[x] 🐈", lines)
        for name in (".env", ".git", "hidden.txt", "settings-42.txt"):
            self.assertNotIn(name, listing + matches + lines)

    def test_no_traversal_or_secret_reads(self):
        for paths in (("../outside/hidden.txt", r"..\outside\hidden.txt", str(self.outside / "hidden.txt")),
                      (".env", ".git/hidden.txt", "settings-42.txt")):
            with self.subTest(paths=paths):
                self.denied(*( ("read", {"path": p}) for p in paths))
        self.denied(("ls", {"path": ".."}), ("find", {"pattern": "*", "path": ".git"}),
                    ("grep", {"pattern": "needle", "path": "../outside"}))

    def test_default_appdata_alias_still_protects_project_files(self):
        import _winapi
        appdata = self.home / "AppData"
        appdata.mkdir()
        for key, leaf, private in (("APPDATA", "Roaming", "gh"), ("LOCALAPPDATA", "Local", "Microsoft/Credentials")):
            profile = appdata / leaf
            _winapi.CreateJunction(str(self.work), str(profile))
            self.env[key] = str(profile)
            folder = self.work / private
            folder.mkdir(parents=True)
            (folder / "blocked.txt").write_text(SECRET, encoding="utf8")
            self.denied(("read", {"path": private + "/blocked.txt"}))
        found, = self.tools(("find", {"pattern": "*.txt"}))
        self.assertIn(self.file, found)
        self.assertNotIn("blocked.txt", found)

    def test_relocated_profile_alias(self):
        import _winapi
        folder = self.work / "config"
        folder.mkdir()
        (folder / "data.txt").write_text("needle.[x] " + SECRET, encoding="utf8")
        link = self.home / "alias"
        _winapi.CreateJunction(str(folder), str(link))
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(link / "data.txt")
        self.denied(("read", {"path": "config/data.txt"}))
        found, lines = self.tools(("find", {"pattern": "*.txt"}), ("grep", {"pattern": "needle"}))
        self.assertIn(self.file, found)
        self.assertIn(self.file, lines)
        self.assertNotIn("data.txt", found + lines)
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = "\\\\?\\" + str(folder / "data.txt")
        self.denied(("read", {"path": "config/data.txt"}))
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = "config/data.txt"
        self.denied(("read", {"path": "config/data.txt"}))

    def test_long_profile_path_still_excludes_only_the_secret(self):
        import tempfile
        # Use extended names for Python's fixture traversal and cleanup even
        # if the host has disabled long paths for ordinary Win32 callers.
        self.root = Path("\\\\?\\" + str(self.root))
        work = self.root / self.work.name
        tmp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        while len(str(folder)) < 540:
            folder /= "segment-" + "x" * 72
        folder.mkdir(parents=True)
        secret = folder / "protected.txt"
        secret.write_text(SECRET, encoding="utf8")
        public = folder / "visible.txt"
        public.write_text("visible sibling", encoding="utf8")
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(secret)
        denied, visible = self.tools(
            ("read", {"path": secret.relative_to(work).as_posix()}),
            ("read", {"path": public.relative_to(work).as_posix()}))
        self.assertTrue(denied.startswith("error: "), denied)
        self.assertEqual(visible, "visible sibling")

    def test_oversized_event_never_enters_history(self):
        large = wire.event({"content": "x" * (256 * 1024)})
        _, bodies = self.exchange([wire.http(large + wire.STOP + wire.DONE)], code=1)
        self.assertEqual(len(bodies), 1)

    def test_junction_and_hard_link(self):
        import _winapi
        _winapi.CreateJunction(str(self.outside), str(self.work / "linked"))
        os.link(self.outside / "hidden.txt", self.work / "alias.txt")
        self.denied(("read", {"path": "alias.txt"}), ("read", {"path": "linked/hidden.txt"}),
                    ("ls", {"path": "linked"}))
        found, lines = self.tools(("find", {"pattern": "*.txt"}), ("grep", {"pattern": "needle"}))
        self.assertIn(self.file, found)
        self.assertIn(self.file, lines)
        for name in ("alias.txt", "hidden.txt"):
            self.assertNotIn(name, found + lines)

    def test_unadvertised_tools_cannot_have_effects(self):
        self.denied(("write", {"path": "unexpected", "content": "changed"}),
                    ("bash", {"command": "printf unexpected > unexpected"}),
                    ("unregistered", {}))

    def test_batch_keeps_call_order_and_role_boundaries(self):
        one = function(0, 'a"文', "read", json.dumps({"path": self.file}))
        two = function(1, "other", "ls", "{}")
        parts = wire.event({"reasoning_content": wire.HIDDEN, "content": "Looking",
                            "tool_calls": [one, two]})
        out, bodies = self.exchange([wire.chunked(parts + TOOL_END + wire.DONE), wire.http(wire.answer(FINAL))])
        self.assertEqual(out.splitlines(), [FINAL])
        self.assertEqual(len(bodies), 2)
        assistant, read, listing = bodies[1]["messages"][2:]
        self.assertEqual(assistant["content"], "Looking")
        self.assertEqual(assistant["reasoning_content"], wire.HIDDEN)
        self.assertEqual([m["id"] for m in assistant["tool_calls"]], [one["id"], two["id"]])
        self.assertEqual([read["tool_call_id"], listing["tool_call_id"]], [one["id"], two["id"]])
        self.assertEqual([read["role"], listing["role"]], ["tool", "tool"])
        self.assertIn("needle.[x]", read["content"])
        self.assertIn("папка/", listing["content"])

    def test_bad_single_arguments_allow_correction_but_never_run(self):
        for raw in ('{"path":', '[]', 'null', '{"path":".","path":"."}', '{"unknown":true}'):
            with self.subTest(args=raw):
                part = wire.event({"tool_calls": [function(0, "test", "ls", raw)]})
                _, bodies = self.exchange([wire.http(part + TOOL_END + wire.DONE), wire.http(wire.answer(FINAL))])
                rows = bodies[-1]["messages"]
                self.assertTrue(rows[-1]["content"].startswith("error: "))
                saved = rows[-2]["tool_calls"][0]["function"]["arguments"]
                self.assertIsInstance(json.loads(saved), dict)

    def test_incomplete_tool_turn_is_never_dispatched(self):
        first = function(0, "one", "read", json.dumps({"path": self.file}))
        start = wire.event({"tool_calls": [first]})
        conflict = wire.event({"tool_calls": [{"index": 0, "id": "different"}]})
        duplicate = wire.event({"tool_calls": [function(1, "one", "ls", "{}")]})
        partial = wire.event({"tool_calls": [function(1, "two", "ls", '{"path":')]})
        wrong = wire.event({"tool_calls": [function(1, "two", "ls", {})]})
        bad_kind = wire.event({"tool_calls": [{**function(1, "two", "ls", "{}"), "type": "other"}]})
        invalid = wire.event({"tool_calls": [function(1, "two", "read", '{"path":7}')]})
        unknown = wire.event({"tool_calls": [function(1, "two", "unknown", "{}")]})
        excessive = wire.event({"tool_calls": [function(i, f"id{i}", "ls", "{}") for i in range(1, 33)]})
        oversized = wire.event({"tool_calls": [function(1, "two", "ls", " " * 65536 + "{}")]})
        for name, end in (("no done", TOOL_END),
                          ("bad schema", invalid + TOOL_END + wire.DONE),
                          ("unknown tool", unknown + TOOL_END + wire.DONE),
                          ("too many calls", excessive + TOOL_END + wire.DONE),
                          ("oversized arguments", oversized + TOOL_END + wire.DONE),
                          ("argument type", wrong + TOOL_END + wire.DONE),
                          ("unknown type", bad_kind + TOOL_END + wire.DONE), ("no finish", wire.DONE),
                          ("length", wire.event({}, "length") + wire.DONE),
                          ("conflict", conflict + TOOL_END + wire.DONE),
                          ("duplicate", duplicate + TOOL_END + wire.DONE),
                          ("partial batch", partial + TOOL_END + wire.DONE),
                          ("invalid SSE", b"data: {bad}\r\n\r\n" + TOOL_END + wire.DONE),
                          ("after done", TOOL_END + wire.DONE + wire.event({"content": "late"}))):
            with self.subTest(case=name):
                _, bodies = self.exchange([wire.http(start + end)], code=1)
                self.assertEqual(len(bodies), 1)

    def test_bounded_repetition_even_with_fresh_ids(self):
        responses = [wire.http(call(f"again-{n}", "read", {"path": self.file})) for n in range(13)]
        # The model can keep asking, so the client must end the conversation.
        self.responses.extend(responses)
        before = files(self.root)
        out, err = wire.Chat.client(self, "--read-only", "-p", "-", stdin=QUESTION, code=1)
        self.assertEqual(out, "")
        self.assertNotIn(SECRET, err)
        self.assertEqual(files(self.root), before)
        self.assertTrue(2 <= len(self.requests) <= 12)
        self.responses.clear()

    def test_private_chat_never_dispatches(self):
        for args in (("--private", "-p", "-"), ("--chat",), ("--private",)):
            with self.subTest(args=args):
                _, bodies = self.exchange([wire.http(call("one", "read", {"path": self.file}))],
                                          args=args, stdin="hello\n", code=1)
                self.assertEqual(len(bodies), 1)
                self.assertNotIn("tools", bodies[0])
        out, bodies = self.exchange([wire.http(wire.answer("Один")), wire.http(wire.answer("Два"))],
                                    args=("--private",), stdin="first\n/clear\nsecond\n/exit\n")
        self.assertEqual(out.splitlines(), ["Один", "Два"])
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[-1]["messages"][1:], [{"role": "user", "content": "second"}])
        for body in bodies:
            self.assertNotIn("tools", body)

    def test_agent_needs_task(self):
        _, bodies = self.exchange([], args=(), stdin="must not be sent\n", code=1)
        self.assertEqual(bodies, [])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeAgent.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
