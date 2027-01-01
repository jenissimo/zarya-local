# SPDX-License-Identifier: Apache-2.0
"""Test real Windows changes against disposable files and a scripted local model.

    python -B core/test/native_changes.py out/native/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


def write(path, content):
    return "write", dict(path=path, content=content, preserve="keep concurrent edits")


def edit(path, *pairs):
    return "edit", dict(path=path, edits=[dict(oldText=a, newText=b) for a, b in pairs])


class Replies(list):
    """Allow a test to change a fixture only after the client has sent the prior tool result."""
    def pop(self, index):
        response = super().pop(index)
        if callable(response):
            return response()
        return response


class Changes(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = Replies()
        self.doc = self.work / self.file

    tearDown = wire.Chat.tearDown

    def exchange(self, *calls, before=None, argv=("-p", "-")):
        self.assertFalse(self.responses)
        at = len(self.requests)
        for i, (name, args) in enumerate(calls):
            response = wire.http(agent.call(f"call-{i}", name, args))
            if before and i in before:
                def send(action=before[i], body=response):
                    action()
                    return body
                self.responses.append(send)
            else:
                self.responses.append(response)
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, *argv, stdin=agent.QUESTION)
        self.assertEqual(out.splitlines(), [agent.FINAL])
        self.assertFalse(self.responses)
        bodies = [item[2] for item in self.requests[at:]]
        self.assertNotIn(agent.SECRET, str(bodies) + out + err)
        self.assertEqual(len(bodies), len(calls) + 1)
        expected = ["read", "ls", "find", "grep"]
        if "--read-only" not in argv:
            expected.extend(("edit", "write"))
        results = []
        for i, body in enumerate(bodies):
            self.assertCountEqual([t["function"]["name"] for t in body["tools"]], expected)
            if i:
                row = body["messages"][-1]
                self.assertEqual(row["role"], "tool")
                self.assertEqual(row["tool_call_id"], f"call-{i-1}")
                results.append(row["content"])
        self.assertFalse(list(self.work.rglob(".zarya-*.tmp")))
        return results

    def require_failure(self, *calls, **kwargs):
        before = agent.files(self.root)
        for result in self.exchange(*calls, **kwargs):
            self.assertTrue(result.startswith("error: "), result[:180])
        self.assertEqual(agent.files(self.root), before)

    def test_protected_directory_pins_expire_between_calls(self):
        import _winapi
        alias = self.home / "shared"
        alias.mkdir()
        target = self.work / "relocated"
        target.mkdir()
        (target / "credentials").write_text(agent.SECRET, encoding="utf8")
        self.env.update(NETRC=str(alias / "credentials"),
                        AWS_SHARED_CREDENTIALS_FILE=str(alias / "other"))

        def relocate():
            # The first scan must have released the shared directory. Its
            # missing leaves must be resolved anew through the new junction.
            alias.rename(self.home / "previous")
            _winapi.CreateJunction(str(target), str(alias))

        visible, denied = self.exchange(("read", {"path": self.file}),
                                        ("read", {"path": "relocated/credentials"}),
                                        before={1: relocate}, argv=("--read-only", "-p", "-"))
        self.assertIn("needle", visible)
        self.assertTrue(denied.startswith("error: "), denied)

    def test_folded_read_cannot_authorize_overwrite_or_forget_stale_version(self):
        self.env["ZARYA_CONTEXT"] = "8192"
        data = ("first\n" + "middle\n" * 900 + "last " + "x" * 32000).encode()
        self.doc.write_bytes(data)
        small = self.work / "small.txt"
        small.write_bytes(b"visible")
        big_read = ("read", {"path": self.file})
        results = self.exchange(big_read, ("read", {"path": "small.txt"}),
                                write(self.file, "lost"), write("small.txt", "updated"),
                                edit(self.file, ("first", "changed")))
        self.assertIn("Output shortened", results[0])
        self.assertIn("Read the whole file", results[2])
        self.assertFalse(results[3].startswith("error: "), results[3])
        self.assertEqual(small.read_bytes(), b"updated")
        self.assertFalse(results[4].startswith("error: "), results[4])
        self.assertEqual(self.doc.read_bytes(), data.replace(b"first", b"changed"))
        self.doc.write_bytes(data)
        external = data + b" modified"
        results = self.exchange(big_read, edit(self.file, ("first", "bad")),
                                before={1: lambda: self.doc.write_bytes(external)})
        self.assertIn("Output shortened", results[0])
        self.assertIn("changed", results[1])
        self.assertEqual(self.doc.read_bytes(), external)

    def test_new_then_overwrite_and_read(self):
        path = "код/ещё/текст.txt"
        calls = [write(path, "Заря"), write(path, "кошку зовут Заря 🐈"), ("read", {"path": path})]
        results = self.exchange(*calls)
        for r in results[:2]:
            self.assertFalse(r.startswith("error: "), r)
        self.assertEqual(results[2], calls[1][1]["content"])
        self.assertEqual((self.work / path).read_bytes(), results[2].encode())

    def test_allow_write_matches_exact_files_but_keeps_shared_reads(self):
        shared = self.work / "shared.txt"
        shared.write_bytes(b"reference")
        original = self.doc.read_bytes()
        nested = "код/ещё/новый.txt"
        argv = ("--allow-write", ".\\" + self.file.replace("/", "\\"), "--allow-write", "./" + nested, "-p", "-")
        results = self.exchange(
            ("read", {"path": shared.name}), write(shared.name, "lost"), edit(shared.name, ("reference", "lost")),
            edit(self.file.upper(), ("before", "wrong case")), write(nested + ".bak", "wrong suffix"),
            edit("./" + self.file, ("before", "updated")), write(nested.replace("/", "\\"), "новый"), argv=argv)
        self.assertEqual(results[0], "reference")
        for result in results[1:5]:
            self.assertTrue(result.startswith("error: file outside assigned write scope"), result)
        for result in results[5:]:
            self.assertFalse(result.startswith("error: "), result)
        self.assertEqual(shared.read_bytes(), b"reference")
        self.assertEqual(self.doc.read_bytes(), original.replace(b"before", b"updated"))
        self.assertEqual((self.work / nested).read_bytes(), "новый".encode())
        self.assertFalse((self.work / (nested + ".bak")).exists())
        rule = self.requests[0][2]["messages"][0]["content"].splitlines()[-1]
        self.assertEqual(json.loads(rule[rule.index("["):]), [self.file, nested])

    def test_allow_write_cannot_grant_a_case_alias_or_create_under_one(self):
        before = agent.files(self.root)
        existing = self.file.upper()
        new = "ПАПКА/new/child"
        results = self.exchange(edit(existing, ("before", "lost")), write(new, "lost"),
                                argv=("--allow-write", existing, "--allow-write", new, "-p", "-"))
        self.assertTrue(all(text.startswith("error: ") for text in results), results)
        self.assertEqual(agent.files(self.root), before)
        self.assertFalse((self.doc.parent / "new").exists())

    def test_allow_write_rejects_entire_batch_before_first_call(self):
        before = agent.files(self.root)
        for denied in (edit(self.file, ("before", "lost")), write("other.txt", "lost")):
            with self.subTest(tool=denied[0]):
                calls = [agent.function(i, f"step-{i}", name, json.dumps(args))
                         for i, (name, args) in enumerate((write("new/file", "must not run"), denied))]
                self.responses.append(wire.http(wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE))
                out, _ = wire.Chat.client(self, "--allow-write", "new/file", "--json", "-p", "-",
                                          stdin=agent.QUESTION, code=1)
                self.assertFalse(self.responses)
                self.assertFalse(any(json.loads(line)["type"] in ("call", "result") for line in out.splitlines()))
                self.assertEqual(agent.files(self.root), before)

    def test_allow_write_invalid_scope_and_incompatible_modes_fail_before_request(self):
        before = agent.files(self.root)
        grant = ("--allow-write", self.file)
        wire.Chat.client(self, "--allow-write", code=1)
        for path in ("", ".", "../outside", "a/../b", "folder/", "a//b", ".git/config", ".env",
                     "file:stream", "aux.txt", "src/*", str(self.doc), self.file.upper(),
                     self.file + "/more", "--private", "--allow-write"):
            with self.subTest(path=path):
                wire.Chat.client(self, *grant, "--allow-write", path, "-p", "-", stdin=agent.QUESTION, code=1)
        for mode in ("--read-only", "--private", "--incognito", "--chat"):
            for flags in ((mode, *grant), (*grant, mode)):
                with self.subTest(flags=flags):
                    wire.Chat.client(self, *flags, "-p", "-", stdin=agent.QUESTION, code=1)
        self.assertFalse(self.requests)
        self.assertEqual(agent.files(self.root), before)

    def test_existing_safety_requests_are_not_silently_ignored(self):
        for key, value in [("USERPROFILE", str(self.work)),
                           ("ZARYA_HOME", str(self.work / "state")), ("PROGRAMDATA", str(self.work))]:
            with self.subTest(key=key):
                env = self.env.copy()
                self.env[key] = value
                wire.Chat.client(self, "-p", "-", stdin="do nothing", code=1)
                self.assertFalse(self.requests)
                self.env = env

    def test_replace_preserves_alternate_stream(self):
        stream = Path(str(self.doc) + ":fixture")
        stream.write_bytes(b"alternate stream")
        result, = self.exchange(edit(self.file, ("before", "changed")))
        self.assertFalse(result.startswith("error: "), result)
        self.assertEqual(stream.read_bytes(), b"alternate stream")
        self.assertTrue(self.doc.read_bytes().startswith(b"changed"))

    def test_large_fragmented_write_and_correction(self):
        text = "".join(f"line {i} + text\n" for i in range(5000))
        result = self.exchange(write("many.txt", text), edit("many.txt", ("line 999 +", "changed +")))
        for reply in result:
            self.assertFalse(reply.startswith("error: "), reply)
        self.assertEqual((self.work / "many.txt").read_bytes(), text.replace("line 999 +", "changed +").encode())

    def test_write_requires_a_complete_read(self):
        old = self.doc.read_bytes()
        self.require_failure(write(self.file, "blind"))
        for read in [{"limit": 1}, {"offset": 2}]:
            result = self.exchange(("read", {"path": self.file, **read}), write(self.file, "bad"))
            self.assertTrue(result[1].startswith("error: "), result)
            self.assertEqual(self.doc.read_bytes(), old)
        results = self.exchange(("read", dict(path=self.file)), write(self.file, ""), write(self.file, "new"))
        self.assertTrue(results[1].startswith("error: "), results)
        self.assertFalse(results[2].startswith("error: "), results)
        self.assertEqual(self.doc.read_bytes(), b"new")

    def test_read_clipped_by_bytes_never_grants_overwrite(self):
        before = b"abc\n" + b"x" * 51200
        self.doc.write_bytes(before)
        results = self.exchange(("read", dict(path=self.file)), write(self.file, "short"))
        self.assertTrue(results[-1].startswith("error: "))
        self.assertEqual(self.doc.read_bytes(), before)

    def test_edit_mixed_line_endings_bom_and_unicode(self):
        self.doc.write_bytes("\ufefffirst\r\nsecond\r\nhello\nlast 🐈".encode())
        result, = self.exchange(edit(self.file, ("last 🐈", "конец"), ("first\nsecond", "one\ntwo")))
        self.assertFalse(result.startswith("error: "), result)
        self.assertEqual(self.doc.read_bytes(), "\ufeffone\r\ntwo\r\nhello\nконец".encode())

    def test_edit_rejects_ambiguous_overlapping_and_invalid_matches(self):
        self.doc.write_bytes(b"abc abc xyz")
        self.require_failure(edit(self.file, ("abc", "x")), edit(self.file, ("abc xyz", "A"), ("xy", "B")),
                             edit(self.file, ("xyz", "123"), ("123", "456")),
                             edit(self.file, ("missing", "")), edit(self.file, ("xyz", "xyz")),
                             edit(self.file, ("", "x")))

    def test_edit_without_whole_read_cannot_grant_overwrite(self):
        results = self.exchange(edit(self.file, ("before", "afterwards")), write(self.file, "overwrite"))
        self.assertFalse(results[0].startswith("error: "), results)
        self.assertTrue(results[1].startswith("error: "), results)
        self.assertTrue(self.doc.read_bytes().startswith(b"afterwards"))

    def test_stale_versions_and_case_aliases(self):
        alias = "./" + self.file.upper().replace("/", "\\")
        original = self.doc.read_bytes()
        external = original.replace(b"after", b"other")
        for change in [write(alias, "lost"), edit(alias, ("before", "bad"))]:
            self.doc.write_bytes(original)
            result = self.exchange(("read", dict(path=self.file)), change,
                                   before={1: lambda: self.doc.write_bytes(external)})
            self.assertIn("changed", result[-1])
            self.assertEqual(self.doc.read_bytes(), external)
        result = self.exchange(("read", dict(path=self.file)), write(alias, "bad"), before={1: self.doc.unlink})
        self.assertIn("changed", result[-1])
        self.assertFalse(self.doc.exists())

    def test_fresh_read_after_conflict_allows_retry(self):
        result = self.exchange(("read", dict(path=self.file)), write(self.file, "lost"),
                               ("read", dict(path=self.file)), edit(self.file, ("abc", "new")),
                               before={1: lambda: self.doc.write_bytes(b"abc by another user")})
        self.assertIn("changed", result[1])
        self.assertEqual(self.doc.read_bytes(), b"new by another user")

    def test_protected_paths_and_binary(self):
        import _winapi
        _winapi.CreateJunction(str(self.outside), str(self.work / "junction"))
        os.link(self.outside / "hidden.txt", self.work / "alias.txt")
        (self.work / "image").write_bytes(b"binary\0data")
        (self.work / "bad").write_bytes(b"bad\xff")
        self.require_failure(*[write(p, "bad") for p in [
            "settings-42.txt", ".git/NEW", ".env", "../outside/new", "C:bad", "aux.txt",
            str(self.outside / "abs"), "junction/new", "alias.txt", self.file + ":stream"]],
            edit("image", ("binary", "text")), edit("bad", ("bad", "no")),
            edit("settings-42.txt", ("private", "public")))
        self.assertFalse(Path(str(self.doc) + ":stream").exists())

    def test_read_only_and_private(self):
        self.require_failure(write("new", "bad"), edit(self.file, ("before", "new")),
                             argv=("--read-only", "-p", "-"))
        for flag in ["--private", "--incognito", "--chat"]:
            self.responses.append(wire.http(agent.call("one", *write("new", "bad"))))
            wire.Chat.client(self, flag, "-p", "-", stdin="hi", code=1)
            self.assertFalse(self.responses)
            self.assertNotIn("tools", self.requests[-1][2])
            self.assertFalse((self.work / "new").exists())

    def test_invalid_search_cannot_publish_earlier_write(self):
        before = agent.files(self.root)
        first = agent.function(0, "first", "write", '{"path":"new","content":"bad"}')
        for tool, invalid in [("grep", {"pattern": "("}), ("find", {"pattern": "[z-a]"}),
                              ("grep", {"pattern": "ok", "glob": "[z-a]"})]:
            with self.subTest(tool=tool, invalid=invalid):
                second = agent.function(1, "second", tool, json.dumps(invalid))
                parts = wire.event({"tool_calls": [first, second]}) + agent.TOOL_END + wire.DONE
                self.responses.append(wire.http(parts))
                wire.Chat.client(self, "-p", "-", stdin=agent.QUESTION, code=1)
                self.assertFalse(self.responses)
                self.assertEqual(agent.files(self.root), before)

    def test_bad_batch_or_truncation_cannot_publish(self):
        before = agent.files(self.root)
        first = agent.function(0, "first", "write", '{"path":"new","content":"bad"}')
        for bad in ['{"path":"missing","edits":[]}', '{"path":"x","edits":[{"oldText":7}]}',
                    '{"path":"a","path":"b","oldText":"y","newText":"x"}', '{"path":']:
            second = agent.function(1, "second", "edit", bad)
            parts = wire.event({"tool_calls": [first, second]}) + agent.TOOL_END + wire.DONE
            self.responses.append(wire.http(parts))
            wire.Chat.client(self, "-p", "-", stdin=agent.QUESTION, code=1)
            self.assertEqual(agent.files(self.root), before)
        for end in [agent.TOOL_END, wire.event({}, "length") + wire.DONE, wire.DONE]:
            self.responses.append(wire.http(wire.event({"tool_calls": [first]}) + end))
            wire.Chat.client(self, "-p", "-", stdin=agent.QUESTION, code=1)
            self.assertEqual(agent.files(self.root), before)

    def test_read_and_write_in_same_response_cannot_overwrite(self):
        before = agent.files(self.root)
        both = [agent.function(0, "r", "read", json.dumps({"path": self.file})),
                agent.function(1, "w", "write", json.dumps({"path": "./" + self.file, "content": "lost"}))]
        self.responses.extend([wire.http(wire.event({"tool_calls": both}) + agent.TOOL_END + wire.DONE),
                               wire.http(wire.answer(agent.FINAL))])
        wire.Chat.client(self, "-p", "-", stdin=agent.QUESTION)
        self.assertEqual(agent.files(self.root), before)
        self.assertFalse(self.responses)
        self.assertTrue(self.requests[-1][-1]["messages"][-1]["content"].startswith("error: "))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Changes.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
