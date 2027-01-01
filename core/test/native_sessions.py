# SPDX-License-Identifier: Apache-2.0
"""Exercise Windows session persistence across standalone Blood and the Rust host.

    python -B -X utf8 core/test/native_sessions.py path/to/standalone.exe [path/to/full-hybrid.exe]

With a second executable the interoperability tests also run.
"""
import _winapi
import filecmp
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_recovery as recovery
from native_changes import Replies


def encoded(rows):
    return b"".join(json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


class Sessions(unittest.TestCase):
    hybrid = None
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.sessions = self.home / "sessions"

    tearDown = wire.Chat.tearDown

    def ask(self, question, *flags, hybrid=False, read=False):
        start = len(self.requests)
        if read:
            call = agent.call("read-1", "read", {"path": self.file})
            self.responses.append(wire.http(call))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        if hybrid:
            out = recovery.Recovery.run_hybrid(self, *flags, "-p", question)
        else:
            out, _ = wire.Chat.client(self, *flags, "-p", "-", stdin=question)
        self.assertEqual(out.splitlines(), [agent.FINAL])
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests) - start, 2 if read else 1)
        messages = self.requests[start][2]["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[-1], {"role": "user", "content": question})
        return messages[1:-1]

    def listing(self):
        start = len(self.requests)
        url = self.env.pop("ZARYA_URL")
        try:
            out, err = wire.Chat.client(self, "--sessions")
        finally:
            self.env["ZARYA_URL"] = url
        self.assertEqual(len(self.requests), start)
        self.assertNotIn(agent.SECRET, out + err)
        return json.loads(out)

    def reject(self, *flags):
        start = len(self.requests)
        before = agent.files(self.root)
        out, err = wire.Chat.client(self, *flags, "-p", "-", stdin="should not be sent", code=1)
        self.assertEqual(out, "")
        self.assertNotIn(agent.SECRET, err)
        self.assertEqual(len(self.requests), start)
        self.assertEqual(agent.files(self.root), before)

    def one_file(self):
        path, = self.sessions.glob("*/*.jsonl")
        self.assertRegex(path.name, r"^\d{4}-\d\d-\d\d \d\d-\d\d-\d\d(?:-[0-9a-f]+-[0-9a-f]+)?\.jsonl$")
        self.assertTrue(path.read_bytes().endswith(b"\n"))
        return path

    def roundtrip(self, hybrid_first):
        self.assertEqual(self.ask(agent.QUESTION, hybrid=hybrid_first, read=True), [])
        path = self.one_file()
        prefix = path.read_bytes()
        header, user, action, result, answer = rows(path)
        self.assertEqual(Path(header["folder"]), self.work)
        self.assertEqual(user["asked"], agent.QUESTION)
        self.assertEqual(user["m"], {"role": "user", "content": agent.QUESTION})
        self.assertEqual(action["m"]["role"], "assistant")
        self.assertEqual(action["m"]["reasoning_content"], wire.HIDDEN)
        call, = action["m"]["tool_calls"]
        self.assertEqual(call["function"]["name"], "read")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": self.file})
        self.assertEqual(result["m"]["role"], "tool")
        self.assertEqual(result["m"]["tool_call_id"], call["id"])
        self.assertIn("needle.[x] 🐈", result["m"]["content"])
        self.assertEqual(result["seen"]["name"], "read")
        self.assertEqual(result["seen"]["args"]["path"], self.file)
        self.assertIs(result["seen"]["bad"], False)
        self.assertEqual(answer["m"]["content"], agent.FINAL)
        self.assertEqual(self.listing(), [{"name": path.name, "asked": agent.QUESTION}])
        # The hybrid CLI chooses its last session with -c. Explicit basenames
        # belong to the standalone CLI, not the hybrid's interactive picker.
        flags = ("--resume", path.name) if hybrid_first else ("-c",)
        question = 'Ещё один "шаг" 🐾'
        history = self.ask(question, *flags, hybrid=not hybrid_first)
        self.assertEqual(history, [item["m"] for item in (user, action, result, answer)])
        self.assertEqual(self.one_file(), path)
        self.assertTrue(path.read_bytes().startswith(prefix))
        self.assertEqual([r["asked"] for r in rows(path) if "asked" in r], [agent.QUESTION, question])
        self.assertEqual(rows(path)[-1]["m"]["content"], agent.FINAL)
        # Return to the originating executable, preserving the complete
        # transcript including tool IDs and the other client's new turn.
        prefix = path.read_bytes()
        expected = [r["m"] for r in rows(path) if "m" in r]
        third = "Вернись к первому клиенту"
        self.assertEqual(self.ask(third, "-c", hybrid=hybrid_first), expected)
        self.assertEqual(self.one_file(), path)
        self.assertTrue(path.read_bytes().startswith(prefix))
        self.assertEqual([r["asked"] for r in rows(path) if "asked" in r], [agent.QUESTION, question, third])

    def test_native_to_hybrid_with_tool_history(self):
        if self.hybrid is None:
            self.skipTest("A separate hybrid executable is required for this interoperability test")
        self.roundtrip(hybrid_first=False)

    def test_hybrid_to_native_with_tool_history(self):
        if self.hybrid is None:
            self.skipTest("A separate hybrid executable is required for this interoperability test")
        self.roundtrip(hybrid_first=True)

    def test_compact_then_resume_in_hybrid_and_back_in_native(self):
        if self.hybrid is None:
            self.skipTest("A separate hybrid executable is required for this interoperability test")
        self.env["ZARYA_CONTEXT"] = "8192"
        self.responses.extend([wire.http(wire.answer("old " + "z" * 7000)),
                               wire.http(wire.answer("The tests passed."))])
        wire.Chat.client(self, "--interactive", stdin="original request\n/compact\n/exit\n")
        self.assertFalse(self.responses)
        path = self.one_file()
        before = path.read_bytes()
        summary, = [row["fold"] for row in rows(path) if "fold" in row]
        self.assertIn("original request", summary)
        history = self.ask("after fold", "-c", hybrid=True)
        self.assertIn({"role": "user", "content": summary}, history)
        self.assertTrue(path.read_bytes().startswith(before))
        history = self.ask("back in Blood", "-c")
        self.assertIn({"role": "user", "content": summary}, history)
        self.assertIn({"role": "user", "content": "after fold"}, history)
        self.assertEqual(path, self.one_file())

    def test_last_and_explicit_session_append_to_the_selected_file(self):
        self.assertEqual(self.listing(), [])
        self.reject("-c")
        self.reject("--continue")
        self.ask("Первый")
        first = self.one_file()
        os.utime(first, (946684800, 946684800))  # Order by mtime without sleeps.
        self.ask("Второй", "--read-only")
        reminder = "Read current files before relying on saved tool results"
        self.assertNotIn(reminder, self.requests[-1][2]["messages"][0]["content"])
        second, = set(self.sessions.glob("*/*.jsonl")) - {first}
        self.assertEqual(self.listing(), [{"name": second.name, "asked": "Второй"},
                                          {"name": first.name, "asked": "Первый"}])
        for flag, chosen, untouched, original in ((("-c",), second, first, "Второй"),
                                                   (("-r", first.name), first, second, "Первый")):
            before = untouched.read_bytes()
            prefix = chosen.read_bytes()
            history = self.ask("Продолжение", *flag)
            self.assertIn(reminder, self.requests[-1][2]["messages"][0]["content"])
            self.assertNotIn(reminder.encode(), chosen.read_bytes())
            self.assertEqual(history[0]["content"], original)
            self.assertEqual(len(history), 2)
            self.assertTrue(chosen.read_bytes().startswith(prefix))
            self.assertEqual(rows(chosen)[-2]["asked"], "Продолжение")
            self.assertEqual(untouched.read_bytes(), before)
            self.assertCountEqual(self.sessions.glob("*/*.jsonl"), [first, second])

    def test_private_and_unjournaled_modes_neither_record_nor_resume(self):
        self.ask("Saved session")
        path = self.one_file()
        before = agent.files(self.root)
        for mode in (("--private",), ("--incognito",), ("--chat",), ("--allow-write", self.file),
                     ("--no-session",), ()):
            with self.subTest(mode=mode or "ZARYA_NO_SESSION"):
                if not mode:
                    self.env["ZARYA_NO_SESSION"] = "1"
                self.assertEqual(self.ask("Unsaved question", *mode), [])
                self.assertEqual(agent.files(self.root), before)
                self.reject(*mode, "--continue")
                self.reject("--resume", path.name, *mode)

    def test_interrupted_batch_is_closed_once_without_replaying_tools(self):
        self.ask("Прочитай", read=True)
        path = self.one_file()
        journal = rows(path)[:-1]  # The first tool has replied, the second has not.
        pending = {"id": "pending", "type": "function", "function": {
            "name": "write", "arguments": json.dumps({"path": "unexpected", "content": "never"})}}
        journal[2]["m"]["tool_calls"].append(pending)
        path.write_bytes(encoded(journal))
        aborted = {"role": "tool", "tool_call_id": "pending", "content": "Operation aborted"}
        history = self.ask("Теперь?", "--continue")
        self.assertEqual(history, [r["m"] for r in journal[1:]] + [aborted])
        self.assertEqual(rows(path)[len(journal)]["m"], aborted)
        self.assertEqual(self.ask("Ещё", "-c").count(aborted), 1)
        self.assertEqual(sum(r.get("m") == aborted for r in rows(path)), 1)
        self.assertFalse((self.work / "unexpected").exists())

    def test_historical_read_does_not_authorize_a_new_overwrite(self):
        self.ask("Read once", read=True)
        path = self.one_file()
        doc = self.work / self.file
        doc.write_bytes(b"updated outside the session")
        overwrite = agent.call("write-2", "write", {"path": self.file, "content": "lost"})
        self.responses.extend([wire.http(overwrite), wire.http(wire.answer(agent.FINAL))])
        wire.Chat.client(self, "-c", "-p", "-", stdin="Continue")
        self.assertFalse(self.responses)
        self.assertTrue(self.requests[-1][2]["messages"][-1]["content"].startswith("error: "))
        self.assertIs(rows(path)[-2]["seen"]["bad"], True)
        self.assertEqual(doc.read_bytes(), b"updated outside the session")

    def test_same_folder_name_in_another_project_has_no_access(self):
        self.ask("Исходная папка")
        path = self.one_file()
        self.work = self.outside / self.work.name
        self.work.mkdir()
        self.assertEqual(self.listing(), [])
        self.reject("-c")
        self.reject("--resume", path.name)
        self.reject("-r", str(path))

    def test_busy_last_session_remains_visible_without_fallback_or_fork(self):
        self.ask("Earlier task")
        old = self.one_file()
        os.utime(old, (946684800, 946684800))
        previous = old.read_bytes()
        self.responses = Replies()
        observed = []

        def when_active():
            # Run a second client before sending the first one's answer.
            # A client denied the writer handle must not contact the model.
            current, = set(self.sessions.glob("*/*.jsonl")) - {old}
            observed.append(current)
            self.assertEqual(self.listing()[0], {"name": current.name, "asked": "Active task"})
            self.reject("--continue")
            self.reject("--resume", current.name)
            return wire.http(wire.answer(agent.FINAL))

        self.responses.append(when_active)
        wire.Chat.client(self, "-p", "Active task")
        self.assertFalse(self.responses)
        self.assertEqual(len(observed), 1)
        self.assertEqual(old.read_bytes(), previous)
        self.assertEqual(self.ask("New turn", "-c")[0]["content"], "Active task")
        self.assertEqual(rows(observed[0])[-2]["asked"], "New turn")

    def test_no_session_hardlinks_or_junctions(self):
        self.ask("Original")
        path = self.one_file()
        original = path.read_bytes()
        peer = self.outside / "original.jsonl"
        os.link(path, peer)
        self.assertEqual(self.listing(), [])
        self.reject("-r", path.name)
        self.reject("-c")
        self.assertEqual(peer.read_bytes(), original)
        # Move only the synthetic, known child of the temporary home.
        alternate = self.home / "detached"
        self.sessions.rename(alternate)
        _winapi.CreateJunction(str(self.outside), str(self.sessions))
        self.reject("-c")
        self.reject("-r", path.name)
        self.reject("--read-only")
        wire.Chat.client(self, "--sessions", code=1)
        self.assertEqual(list(self.outside.glob("*.jsonl")), [peer])
        self.assertEqual(peer.read_bytes(), original)

    def test_torn_tail_or_too_little_context_does_not_append(self):
        self.ask("Do not change")
        path = self.one_file()
        self.env["ZARYA_CONTEXT"] = "1"
        self.reject("-c")
        del self.env["ZARYA_CONTEXT"]
        path.write_bytes(path.read_bytes()[:-1])
        self.reject("-c")
        self.reject("-r", path.name)

    def test_normal_and_protected_session_lifetimes_are_independent(self):
        self.ask("Normal", "--protect", read=True)
        transcript = self.one_file()
        initial = transcript.read_bytes()
        self.assertEqual(self.ask("Transient", "--protect", "--no-session"), [])
        self.assertEqual(self.one_file().read_bytes(), initial)
        self.assertTrue(list((self.home / "iterations").glob("*/events.jsonl")))
        self.assertEqual(self.ask("Restored", "--protect", "-c")[0]["content"], "Normal")
        self.assertNotIn(b"Transient", transcript.read_bytes())

    def test_offline_preview_does_not_clip_history_for_the_model(self):
        task = "я" * 255 + "🐈" * 700 + "tail"
        self.ask(task)
        preview, = self.listing()
        self.assertEqual(preview["asked"], "я" * 255 + "…")
        self.assertEqual(self.ask("Next", "-c")[0]["content"], task)

    def test_resume_refuses_unsafe_names_and_records_before_contact(self):
        self.ask("Keep this")
        path = self.one_file()
        for name in ("../" + path.name, ".\\" + path.name, str(path), path.name + ":stream", path.stem,
                     "1999-12-31 23-59-59.jsonl"):
            with self.subTest(name=name):
                self.reject("--resume", name)
        journal = rows(path)
        invalid = {
            "wrong folder": encoded([{"folder": str(self.outside)}, *journal[1:]]),
            "system": encoded([*journal, {"m": {"role": "system", "content": agent.SECRET}}]),
            "orphan": encoded([*journal, {"m": {"role": "tool", "tool_call_id": "lost", "content": "bad"}}]),
            "malformed": encoded(journal) + b'{"m":\n',
        }
        for kind, payload in invalid.items():
            with self.subTest(kind=kind):
                path.write_bytes(payload)
                self.reject("-r", path.name)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    Sessions.exe = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) == 3:
        Sessions.hybrid = Path(sys.argv[2]).resolve(strict=True)
        if Sessions.hybrid == Sessions.exe or filecmp.cmp(Sessions.hybrid, Sessions.exe, shallow=False):
            sys.exit("The hybrid executable must be a distinct reference build")
    unittest.main(argv=sys.argv[:1])
