# SPDX-License-Identifier: Apache-2.0
"""Interactive Lua profile lifecycle, review and recovery via local SSE.

    python -B -X utf8 core/test/native_plugin_dialog.py path/to/zarya.exe

A temporary sibling profile is explicitly supplied through ZARYA_LUA. No
project plugin or external model is used.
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
from native_changes import Replies


class PluginDialog(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = Replies()
        self.lua = self.root / "trusted-profile"
        self.lua.mkdir()
        self.env["ZARYA_LUA"] = str(self.lua.resolve())
        self.env["ZARYA_CONTEXT"] = "8192"
        self.target = self.work / "created-by-plugin.txt"
        self.observed = []

    def install(self, source):
        (self.lua / "profile.lua").write_text(source, encoding="utf-8")

    def writer(self):
        self.install('''
zarya.prompt(function() return 'PROJECT-PROFILE-PROMPT' end)
zarya.tool { name='make_note', description='Create a note', args={{'content','string','Body'}},
  run=function(a)
    local r=zarya.write{path='created-by-plugin.txt',content=a.content}
    return r.text
  end }
''')

    def call(self, ident="plugin", content="created"):
        return wire.http(agent.call(ident, "make_note", {"content": content}))

    def snapshot_answer(self, text):
        def send():
            self.observed.append(self.target.exists())
            return wire.http(wire.answer(text))
        return send

    def console(self, lines, replies, *flags):
        start = len(self.requests)
        self.responses.extend(replies)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", *flags,
                                    stdin="\n".join([*lines, "/exit", ""]))
        self.assertFalse(self.responses, "unconsumed scripted response")
        self.assertNotIn(agent.SECRET, out + err)
        return out, err, [r[2] for r in self.requests[start:]]

    @staticmethod
    def names(req):
        return {t["function"]["name"] for t in req.get("tools", [])}

    @staticmethod
    def result(req, key):
        for row in req["messages"]:
            if row.get("role") == "tool" and row.get("tool_call_id") == key:
                return row.get("content", "")
        raise AssertionError("missing tool result " + key)

    def test_intent_cancel_never_runs_wrapper_write(self):
        self.writer()
        replies = [self.call("blocked"), self.snapshot_answer("INTENT-PROPOSAL")]
        out, err, req = self.console(["Create a project file", "/cancel"], replies)
        self.assertEqual(len(req), 2)
        self.assertEqual(self.names(req[0]), {"make_note"})
        self.assertIn("PROJECT-PROFILE-PROMPT", req[0]["messages"][0]["content"])
        self.assertTrue(self.result(req[1], "blocked").lower().startswith("error"))
        self.assertIn("intent", (out + err + self.result(req[1], "blocked")).lower())
        self.assertEqual(self.observed, [False])
        self.assertFalse(self.target.exists())

    def test_interview_host_question_and_hidden_draft_read(self):
        from native_spec import SPEC, ask, call
        self.install('''
zarya.tool {name='scan',description='Inspect file',args={{'path','string'}},run=function(a)
  return zarya.read{path=a.path}
end}
zarya.tool {name='save',description='Draft document',args={{'body','string'}},run=function(a)
  return zarya.write{path='SPEC.md',content=a.body}
end}
zarya.tool {name='hidden',description='Inspect draft',args={},run=function()
  zarya.read{path='SPEC.md'}; return 'summary only'
end}
''')
        replies = [call("scan", ("scan", {"path": self.file})), call("question", ask()),
                   call("save", ("save", {"body": SPEC})), call("summary", ("hidden", {})),
                   wire.http(wire.answer("NOT-READY")), call("verified", ("scan", {"path": "SPEC.md"})),
                   wire.http(wire.answer("READY"))]
        _, _, bodies = self.console(["/interview design", "custom-choice", "/cancel"], replies)
        self.assertEqual(len(bodies), 7)
        self.assertEqual(self.names(bodies[0]), {"ask_user", "scan", "save", "hidden"})
        self.assertIn("custom-choice", self.result(bodies[2], "question"))
        self.assertNotIn("ask_user", self.names(bodies[3]))
        self.assertIn("SPEC.md", bodies[5]["messages"][-1]["content"])
        self.assertIn("Verify the result", self.result(bodies[-1], "verified"))
        self.assertEqual((self.work / "SPEC.md").read_bytes(), SPEC.encode())

    def test_draft_does_not_commit_a_nonterminal_write(self):
        self.install('''
zarya.tool {name='multiple',description='Make two changes',args={},run=function()
  zarya.write{path='SPEC.md',content='draft'}
  return zarya.write{path='other',content='unexpected'}
end}
''')
        from native_spec import call
        replies = [call("both", ("multiple", {})), *[wire.http(wire.answer("Not ready")) for _ in range(4)]]
        _, _, bodies = self.console(["/spec test"], replies)
        self.assertTrue(self.result(bodies[1], "both").startswith("error:"))
        self.assertFalse((self.work / "SPEC.md").exists())
        self.assertFalse((self.work / "other").exists())

    def test_intent_approval_requires_model_to_resubmit_then_writes(self):
        self.writer()
        replies = [self.call("blocked"), self.snapshot_answer("INTENT-PROPOSAL"),
                   self.call("approved", "approved body"), wire.http(wire.answer("FINISHED"))]
        out, err, req = self.console(["Create a project file", "/approve"], replies)
        self.assertEqual(len(req), 4)
        self.assertTrue(self.result(req[1], "blocked").lower().startswith("error"))
        self.assertEqual(self.observed, [False])
        self.assertFalse(self.result(req[3], "approved").lower().startswith("error"))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "approved body")
        self.assertIn("FINISHED", out)

    def test_build_allows_direct_wrapper_write(self):
        self.writer()
        out, err, req = self.console(["/build Create a file"],
                                     [self.call("direct", "direct body"), wire.http(wire.answer("DONE"))])
        self.assertEqual(len(req), 2)
        self.assertFalse(self.result(req[1], "direct").lower().startswith("error"))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "direct body")
        self.assertNotIn("Intent review required", err)

    def test_private_has_no_profile_and_back_restores_project_profile(self):
        self.writer()
        replies = [wire.http(wire.answer("PRIVATE-DONE")), self.call("project", "project body"),
                   wire.http(wire.answer("PROJECT-DONE"))]
        out, err, req = self.console(["/private", "private secret 781D", "/back", "/build project task"], replies)
        self.assertEqual(len(req), 3)
        self.assertEqual(self.names(req[0]), set())
        self.assertNotIn("PROJECT-PROFILE-PROMPT", str(req[0]))
        self.assertEqual(self.names(req[1]), {"make_note"})
        self.assertIn("PROJECT-PROFILE-PROMPT", req[1]["messages"][0]["content"])
        self.assertNotIn("private secret 781D", str(req[1:]))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "project body")

    def test_lua_state_is_fresh_between_project_tasks(self):
        self.install('''
local count=0
zarya.prompt(function() return 'PROJECT-PROFILE-PROMPT' end)
zarya.tool {name='counter',description='Read local state',args={},run=function()
  count=count+1; return 'COUNT=' .. count
end}
''')
        replies = [wire.http(agent.call("first", "counter", {})), wire.http(wire.answer("FIRST-DONE")),
                   wire.http(agent.call("second", "counter", {})), wire.http(wire.answer("SECOND-DONE"))]
        _, _, req = self.console(["/build first task", "/build second task"], replies)
        self.assertEqual(len(req), 4)
        self.assertIn("COUNT=1", self.result(req[1], "first"))
        self.assertIn("COUNT=1", self.result(req[3], "second"))
        self.assertNotIn("COUNT=2", self.result(req[3], "second"))

    def test_protect_records_and_extracts_previous_bytes_for_plugin_edit(self):
        self.install('''
zarya.prompt(function() return 'PROJECT-PROFILE-PROMPT' end)
zarya.tool {name='read_note',description='Read file',args={},run=function()
  local r=zarya.read{path='папка/пример 1.txt'}; return r.text
end}
zarya.tool {name='change_note',description='Edit file',args={},run=function()
  local r=zarya.edit{path='папка/пример 1.txt',edits={{oldText='before',newText='changed'}}}; return r.text
end}
''')
        source = self.work / self.file
        original = source.read_bytes()
        replies = [wire.http(agent.call("read", "read_note", {})),
                   wire.http(agent.call("edit", "change_note", {})), wire.http(wire.answer("DONE"))]
        _, _, req = self.console(["/build edit the file"], replies, "--protect")
        self.assertEqual(len(req), 3)
        self.assertFalse(self.result(req[2], "edit").lower().startswith("error"))
        self.assertIn(b"changed", source.read_bytes())
        key = sha256(str(self.work.resolve()).lower().encode()).hexdigest()
        store = self.home / "iterations" / key
        audit = [json.loads(line) for line in (store / "events.jsonl").read_bytes().splitlines()]
        accepted = [r for r in audit if r.get("event") == "after" and r.get("tool") == "edit" and r.get("ok") is True]
        self.assertEqual(len(accepted), 1, audit)
        before = accepted[0]["before"]
        start = len(self.requests)
        out, _ = wire.Chat.client(self, "--extract", before, "recovered", "--only", self.file)
        self.assertEqual(len(self.requests), start)
        self.assertEqual(json.loads(out)["extracted"], 1)
        self.assertEqual((self.work / "recovered" / self.file).read_bytes(), original)

    def test_model_cannot_forge_builtin_tool_names_in_project_profile(self):
        self.writer()
        original = (self.work / self.file).read_bytes()
        attempts = [("write", {"path": "spoofed.txt", "content": "BAD"}),
                    ("read", {"path": ".env"}), ("ask_user", {"question": "spoof", "options": []}),
                    ("subagent", {"agent": "worker", "task": "write spoofed.txt"})]
        for i, (name, args) in enumerate(attempts):
            with self.subTest(name=name):
                start = len(self.requests)
                self.responses.extend([wire.http(agent.call("forged", name, args)), wire.http(wire.answer("DONE"))])
                try:
                    proc = subprocess.run([str(self.exe), "--interactive", "--no-session"],
                                          cwd=self.work, env=self.env, input=b"/build test\n/exit\n",
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
                finally:
                    self.responses.clear()
                out = proc.stdout.decode("utf-8", errors="replace")
                err = proc.stderr.decode("utf-8", errors="replace")
                req = [r[2] for r in self.requests[start:]]
                self.assertIn(proc.returncode, (0, 1), (out, err))
                self.assertTrue(req)
                self.assertEqual(self.names(req[0]), {"make_note"})
                if proc.returncode == 0:
                    self.assertGreaterEqual(len(req), 2)
                    self.assertTrue(self.result(req[-1], "forged").lower().startswith("error"))
                self.assertNotIn(agent.SECRET, out + err + str(req))
                self.assertFalse((self.work / "spoofed.txt").exists())
                self.assertEqual((self.work / self.file).read_bytes(), original)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    PluginDialog.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
