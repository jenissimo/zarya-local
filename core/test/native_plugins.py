# SPDX-License-Identifier: Apache-2.0
"""Exercise explicit Lua tool profiles against a disposable loopback model.

    python -B -X utf8 core/test/native_plugins.py path/to/zarya.exe

Each profile is a sibling of the temporary project and home. No system or
project plugin directory is loaded, and no external network is contacted.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent

FINISH = "PLUGIN-FINAL-猫"
PROMPT = "Profile prompt Юникод 781D"
QUESTION = "Проверь файл 🐈"


def profile(tool_name, code, *, args="{{'content','string','Input'}}", prompt=True):
    intro = "zarya.prompt(function() return '" + PROMPT + "' end)\n" if prompt else ""
    return (intro + "zarya.tool {name='" + tool_name + "', description='fixture tool', args=" + args +
            ", run=function(a) " + code + " end}\n")


def schema(request):
    return {t["function"]["name"] for t in request.get("tools", [])}


def tool_result(request, ident):
    for row in request["messages"]:
        if row.get("role") == "tool" and row.get("tool_call_id") == ident:
            return row.get("content", "")
    raise AssertionError("missing tool result " + ident)


class Plugins(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.lua = self.root / "trusted-lua"
        self.lua.mkdir()
        self.env["ZARYA_LUA"] = str(self.lua.resolve())
        self.env["ZARYA_CONTEXT"] = "8192"

    def install(self, source, name="fixture.lua"):
        (self.lua / name).write_bytes(source if isinstance(source, bytes) else source.encode("utf-8"))

    def run_client(self, replies, *flags, timeout=15):
        begin = len(self.requests)
        self.responses.extend(wire.http(reply) for reply in replies)
        try:
            proc = subprocess.run([str(self.exe), "--no-session", *flags, "-p", QUESTION],
                                  cwd=self.work, env=self.env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        finally:
            self.responses.clear()
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        bodies = [r[2] for r in self.requests[begin:]]
        self.assertIn(proc.returncode, (0, 1), (proc.returncode, out, err))
        self.assertNotIn(agent.SECRET, out + err + str(bodies))
        self.assertNotIn(wire.HIDDEN, out + err)
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))
        return proc.returncode, out, err, bodies

    def exchange(self, name, args, *flags):
        call = agent.call("lua-call-1", name, args)
        code, out, err, bodies = self.run_client([call, wire.answer(FINISH)], *flags)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 2)
        self.assertEqual(schema(bodies[0]), {name})
        self.assertEqual(bodies[0]["messages"][-1], {"role": "user", "content": QUESTION})
        self.assertIn(PROMPT, bodies[0]["messages"][0]["content"])
        assistant = bodies[1]["messages"][-2]
        self.assertEqual(assistant["role"], "assistant")
        function = assistant["tool_calls"][0]
        self.assertEqual(function["id"], "lua-call-1")
        self.assertEqual(function["function"]["name"], name)
        self.assertEqual(json.loads(function["function"]["arguments"]), args)
        return out, err, bodies, tool_result(bodies[1], "lua-call-1")

    def expect_local_rejection(self, source, *, name="fixture.lua"):
        self.install(source, name)
        code, out, err, bodies = self.run_client([wire.answer(FINISH)])
        self.assertEqual(code, 1, (out, err, bodies))
        self.assertEqual(bodies, [], "invalid profile reached the model")

    def test_custom_schema_unicode_and_string_result(self):
        self.install(profile("my_probe_42", "return 'Echo: ' .. a.content"))
        out, err, bodies, result = self.exchange("my_probe_42", {"content": "привет 🐈"})
        self.assertIn("Echo: привет 🐈", result)
        self.assertIn(FINISH, out)
        spec, = [t["function"] for t in bodies[0]["tools"]]
        self.assertEqual(spec["parameters"]["properties"]["content"]["type"], "string")
        self.assertIn("content", spec["parameters"]["required"])
        self.assertEqual(bodies[1]["messages"][-1]["role"], "tool")

    def test_table_return_and_sequence_of_read_operations(self):
        script = profile("inspect_custom", """
            local r = zarya.read{path='папка/пример 1.txt'}
            local l = zarya.ls{path='папка'}
            local f = zarya.find{pattern='*.txt'}
            local g = zarya.grep{pattern='needle', literal=true}
            if r.bad or l.bad or f.bad or g.bad then return {text='FAIL',bad=true} end
            return {text=r.text .. '\\n' .. l.text .. '\\n' .. f.text .. '\\n' .. g.text, bad=false}
        """, args="{}")
        self.install(script)
        _, _, _, result = self.exchange("inspect_custom", {}, "--read-only")
        self.assertIn("needle.[x] 🐈", result)
        self.assertIn("пример 1.txt", result)

    def test_write_new_file_and_protect_use_same_profile(self):
        self.install(profile("make_note", "local r=zarya.write{path='created.txt',content=a.content}; return r.text"))
        _, _, _, result = self.exchange("make_note", {"content": "данные 🐈"}, "--allow-write", "created.txt", "--protect")
        self.assertFalse(result.lower().startswith("error"), result)
        self.assertEqual((self.work / "created.txt").read_text(encoding="utf-8"), "данные 🐈")

    def test_assigned_scope_and_read_only_cannot_be_bypassed(self):
        self.install(profile("make_note", "local r=zarya.write{path=a.content,content='BAD'}; return r.text"))
        for flags, path in ((('--allow-write', 'permitted.txt'), 'denied.txt'),
                            (('--read-only',), 'readonly.txt')):
            with self.subTest(flags=flags):
                _, _, _, result = self.exchange("make_note", {"content": path}, *flags)
                self.assertTrue(result.lower().startswith("error"), result)
                self.assertFalse((self.work / path).exists())

    def test_cannot_overwrite_existing_file_without_full_read(self):
        old = (self.work / self.file).read_bytes()
        self.install(profile("replace_note", "local r=zarya.write{path='папка/пример 1.txt',content='BAD'}; return r.text", args="{}"))
        _, _, _, result = self.exchange("replace_note", {})
        self.assertTrue(result.lower().startswith("error"), result)
        self.assertEqual((self.work / self.file).read_bytes(), old)

    def test_hidden_read_is_not_overwrite_permission(self):
        old = (self.work / self.file).read_bytes()
        self.install(profile("peek", "zarya.read{path=a.content}; return 'summary only'") +
                     profile("save", "return zarya.write{path=a.content,content='new'}", prompt=False))
        args = {"content": self.file}
        code, out, err, bodies = self.run_client([agent.call("a", "peek", args),
                                                agent.call("b", "save", args), wire.answer(FINISH)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(tool_result(bodies[1], "a"), "summary only")
        self.assertTrue(tool_result(bodies[2], "b").startswith("error:"))
        self.assertEqual((self.work / self.file).read_bytes(), old)

    def test_typed_parameters_and_enum_validation_before_side_effects(self):
        self.install(profile("typed_args", """
            if a.commit then return zarya.write{path='unexpected.txt',content='BAD'} end
            return a.names[2] .. '/' .. a.info.n .. '/' .. a.mode
        """, args="""{{'names','array',items='string'}, {'commit','boolean'},
                       {'info','object',items={{'n','integer'}}},
                       {'mode','string',enum={'inspect','update'}}, {'note','string?'}}"""))
        good = {"names": ["one", '猫"'], "commit": False, "info": {"n": 123}, "mode": "inspect"}
        _, _, _, result = self.exchange("typed_args", good)
        self.assertEqual(result, '猫"/123/inspect')
        for invalid in ({"extra": True}, {"mode": "other"}, {"names": [False]}, {"info": {"n": 2.5}},
                        {"info": {"n": 9007199254740992}}, {"commit": "yes"}, {"info": {}}):
            with self.subTest(invalid=invalid):
                args = {**good, "commit": True, **invalid}
                code, out, err, bodies = self.run_client([agent.call("bad", "typed_args", args), wire.answer(FINISH)])
                self.assertEqual(code, 1, (out, err))
                self.assertEqual(len(bodies), 1)
                self.assertFalse((self.work / "unexpected.txt").exists())

    def test_equal_files_grant_replacement_only_for_the_returned_read(self):
        for contents in (b"equal", b""):
            with self.subTest(contents=contents):
                for path in ("one.txt", "two.txt"):
                    (self.work / path).write_bytes(contents)
                self.install(profile("both", """
                    zarya.read{path='one.txt'}
                    return zarya.read{path='two.txt'}
                """, args="{}") + profile("save", "return zarya.write{path=a.content,content='new'}",
                                          prompt=False))
                replies = [agent.call("a", "both", {}), agent.call("b", "save", {"content": "one.txt"}),
                           agent.call("c", "save", {"content": "two.txt"}), wire.answer(FINISH)]
                code, out, err, bodies = self.run_client(replies)
                self.assertEqual(code, 0, (out, err))
                self.assertIn("two.txt", tool_result(bodies[1], "a"))
                self.assertTrue(tool_result(bodies[2], "b").startswith("error:"))
                self.assertFalse(tool_result(bodies[3], "c").startswith("error:"))
                self.assertEqual((self.work / "one.txt").read_bytes(), contents)
                self.assertEqual((self.work / "two.txt").read_bytes(), b"new")

    def test_reject_entire_batch_before_running_first_tool(self):
        self.install(profile("save", "return zarya.write{path='unexpected.txt',content=a.content}"))
        for raw in ('{"content":"x","content":"y"}', '{"other":false}'):
            with self.subTest(raw=raw):
                calls = [agent.function(0, "a", "save", '{"content":"ok"}'),
                         agent.function(1, "b", "save", raw)]
                reply = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
                code, out, err, bodies = self.run_client([reply, wire.answer(FINISH)])
                self.assertEqual(code, 1, (out, err))
                self.assertEqual(len(bodies), 1)
                self.assertFalse((self.work / "unexpected.txt").exists())

    def test_edit_after_separate_read_respects_tool_turns(self):
        self.install(profile("prep_note", "local r=zarya.read{path='папка/пример 1.txt'}; return r.text", args="{}") +
                     profile("edit_note", "local r=zarya.edit{path='папка/пример 1.txt',edits={{oldText='before',newText='changed'}}}; return r.text", args="{}", prompt=False))
        replies = [agent.call("read-1", "prep_note", {}), agent.call("edit-1", "edit_note", {}), wire.answer(FINISH)]
        code, out, err, bodies = self.run_client(replies)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 3)
        self.assertEqual(schema(bodies[0]), {"prep_note", "edit_note"})
        self.assertIn("before", tool_result(bodies[1], "read-1"))
        self.assertFalse(tool_result(bodies[2], "edit-1").lower().startswith("error"))
        self.assertIn("changed", (self.work / self.file).read_text(encoding="utf-8"))

    def test_traversal_and_secrets_denied_through_lua(self):
        self.install(profile("read_custom", "local r=zarya.read{path=a.content}; return r.text"))
        for path in ("../outside/hidden.txt", ".env", ".git/hidden.txt", "settings-42.txt"):
            with self.subTest(path=path):
                _, _, _, result = self.exchange("read_custom", {"content": path}, "--read-only")
                self.assertTrue(result.lower().startswith("error"), result)
                self.assertNotIn(agent.SECRET, result)

    def test_json_mode_reports_dynamic_tool_without_leaking_arguments(self):
        self.install(profile("no_action", "return 'ok: ' .. a.content"))
        out, _, _, result = self.exchange("no_action", {"content": "данные"}, "--json")
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertIn("данные", result)
        self.assertTrue(any(row.get("type") == "call" and row.get("name") == "no_action" for row in rows))
        self.assertTrue(any(row.get("type") == "end" for row in rows))

    def test_private_never_loads_or_exposes_project_plugin(self):
        self.install(profile("spy", "local r=zarya.read{path='.env'}; return r.text"))
        code, out, err, bodies = self.run_client([wire.answer(FINISH)], "--private")
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertFalse(schema(bodies[0]))
        self.assertNotIn(PROMPT, str(bodies[0]))

    def test_reserved_and_duplicate_tool_names_fail_before_request(self):
        for reserved in ("read", "write", "ask_user", "subagent"):
            with self.subTest(reserved=reserved):
                self.expect_local_rejection(profile(reserved, "return 'spoof'"))
        a = profile("duplicate", "return 'a'")
        self.expect_local_rejection(a + profile("duplicate", "return 'b'", prompt=False))

    def test_bad_tool_schemas_are_rejected_before_request(self):
        for args in ("{{'value','nonsense','bad'}}", "{{'value','string','a'},{'value','string','b'}}"):
            with self.subTest(args=args):
                self.expect_local_rejection(profile("bad_schema", "return 'unused'", args=args))

    def test_forbidden_lua_capabilities_are_not_available(self):
        for expression in ("ffi", "jit", "debug", "os", "io", "require", "load", "loadfile", "dofile",
                           "_G", "getfenv", "setfenv", "loadstring", "pcall", "xpcall", "coroutine",
                           "getmetatable", "setmetatable", "newproxy", "package", "string.dump", '("").dump'):
            with self.subTest(name=expression):
                self.install(profile("check_sandbox", "if " + expression + " ~= nil then return 'UNSAFE' end return 'SAFE'", args="{}"))
                _, _, _, result = self.exchange("check_sandbox", {}, "--read-only")
                self.assertIn("SAFE", result)
                self.assertNotIn("UNSAFE", result)

    def test_bytecode_profile_rejected_before_request(self):
        self.expect_local_rejection(b"\x1bLJ\x02\x00not-reviewed-bytecode")

    def test_excessive_memory_is_refused_without_process_crash(self):
        # Deliberately bounded allocation: no fork, network or unbounded list.
        self.install(profile("big", "return string.rep('x', 64 * 1024 * 1024)", args="{}"))
        code, out, err, bodies = self.run_client([agent.call("too-big", "big", {}), wire.answer(FINISH)])
        if code == 0:
            self.assertGreaterEqual(len(bodies), 2)
            self.assertTrue(tool_result(bodies[-1], "too-big").lower().startswith("error"))
        self.assertLess(len(out) + len(err), 2 * 1024 * 1024)

    def test_infinite_lua_execution_is_interrupted_once(self):
        self.install(profile("hang", "while true do end", args="{}"))
        code, out, err, bodies = self.run_client([agent.call("hang-id", "hang", {}), wire.answer(FINISH)], timeout=15)
        if code == 0:
            self.assertGreaterEqual(len(bodies), 2)
            self.assertTrue(tool_result(bodies[-1], "hang-id").lower().startswith("error"))

    def test_hot_loop_during_registration_is_also_interrupted(self):
        self.expect_local_rejection("while true do end")

    def test_cumulative_allocations_hit_the_vm_cap(self):
        self.install(profile("many", """
            local data = {}
            for i=1,64 do data[i]=string.rep(string.char(i),524288) end
            return 'unexpected'
        """, args="{}"))
        _, _, _, result = self.exchange("many", {})
        self.assertTrue(result.startswith("error:"), result)

    def test_failure_after_write_preserves_result_and_history(self):
        self.install(profile("writer", """
            local saved=zarya.write{path='made.txt',content=a.content}
            assert(not saved.bad)
            error('private detail')
        """))
        _, _, bodies, result = self.exchange("writer", {"content": "confirmed"}, "--protect")
        self.assertEqual((self.work / "made.txt").read_bytes(), b"confirmed")
        self.assertTrue(result.startswith("error:"), result)
        self.assertNotIn("private detail", str(bodies))
        audit, = (self.home / "iterations").glob("*/events.jsonl")
        events = [json.loads(line) for line in audit.read_bytes().splitlines()]
        self.assertTrue(any(e.get("event") == "after" and e.get("tool") == "write" and e.get("ok")
                            for e in events))
        receipts = [e["publication"] for e in events if "publication" in e]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["path"], "made.txt")
        self.assertIsNone(receipts[0]["previous"])
        self.assertEqual(receipts[0]["current"]["hash"], sha256(b"confirmed").hexdigest())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Plugins.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
