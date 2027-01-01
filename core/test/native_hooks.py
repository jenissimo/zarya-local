# SPDX-License-Identifier: Apache-2.0
"""Exercise trusted Lua lifecycle hooks against the loopback model.

    python -B -X utf8 core/test/native_hooks.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_plugins as plugins


class Hooks(unittest.TestCase):
    setUp = plugins.Plugins.setUp
    tearDown = plugins.Plugins.tearDown
    install = plugins.Plugins.install
    run_client = plugins.Plugins.run_client

    def test_ordered_veto_and_result_notes_preserve_original_arguments(self):
        self.install("""
            local task, runs = nil, 0
            zarya.on('task', function(text) task = text end)
            zarya.on('call', function(c)
                assert(c.name == 'echo_hook')
                local value = c.args.content
                c.args.content = 'mutated'
                if value == 'deny' then return 'blocked by fixture' end
            end)
            zarya.on('result', function(r)
                assert(r.name == 'echo_hook' and type(r.seconds) == 'number' and r.seconds >= 0)
                assert(type(r.text) == 'string' and r.bad == (r.args.content == 'deny'))
                r.text = 'mutated'
                return 'note-' .. r.args.content
            end)
        """ + plugins.profile("echo_hook", """
            runs = runs + 1
            return task .. '/' .. a.content .. '/' .. runs
        """))
        calls = [agent.function(i, key, "echo_hook", json.dumps({"content": key}))
                 for i, key in enumerate(("deny", "allow"))]
        batch = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
        code, out, err, bodies = self.run_client([batch, wire.answer(plugins.FINISH)])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 2)
        rows = bodies[1]["messages"][-3:]
        self.assertEqual([r["tool_call_id"] for r in rows[1:]], ["deny", "allow"])
        self.assertEqual([json.loads(c["function"]["arguments"]) for c in rows[0]["tool_calls"]],
                         [{"content": "deny"}, {"content": "allow"}])
        self.assertIn("blocked by fixture", rows[1]["content"])
        self.assertIn("note-deny", rows[1]["content"])
        self.assertIn(plugins.QUESTION + "/allow/1", rows[2]["content"])
        self.assertIn("note-allow", rows[2]["content"])
        self.assertNotIn("mutated", str(rows))

    def test_finish_continues_once_before_settling(self):
        self.install(plugins.profile("unused", "return 'ok'") + """
            local finishes = 0
            zarya.on('finish', function(f)
                finishes = finishes + 1
                assert(f.finish == 'stop')
                if finishes == 1 then
                    assert(f.text == 'draft')
                    f.text = 'mutated'
                    return 'review the draft'
                end
                assert(f.text == 'revised')
            end)
            zarya.on('settled', function(reason)
                assert(reason == 'done' and finishes == 2)
            end)
        """)
        code, out, err, bodies = self.run_client([wire.answer("draft"), wire.answer("revised")])
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(len(bodies), 2)
        draft, followup = bodies[1]["messages"][-2:]
        self.assertEqual(draft["role"], "assistant")
        self.assertEqual(draft["content"], "draft")
        self.assertIn("review the draft", followup["content"])
        self.assertIn("revised", out)

    def test_failed_result_preserves_first_write_and_disables_second(self):
        self.install(plugins.profile("writer", """
            return zarya.write{path=a.content, content="saved"}
        """) + """
            zarya.on('result', function() error('hidden detail') end)
        """)
        calls = [agent.function(i, key, "writer", json.dumps({"content": key}))
                 for i, key in enumerate(("first.txt", "second.txt"))]
        batch = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
        code, out, err, bodies = self.run_client([batch], "--protect")
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("hidden detail", out + err)
        self.assertEqual((self.work / "first.txt").read_bytes(), b"saved")
        self.assertFalse((self.work / "second.txt").exists())
        audit, = (self.home / "iterations").glob("*/events.jsonl")
        events = [json.loads(line) for line in audit.read_bytes().splitlines()]
        self.assertTrue(any(e.get("event") == "after" and e.get("tool") == "write"
                            and e.get("ok") for e in events))

    def test_finish_cannot_force_an_unbounded_loop(self):
        self.install(plugins.profile("unused", "return 'ok'") +
                     "zarya.on('finish', function() return 'again' end)")
        code, out, err, bodies = self.run_client([wire.answer("draft")] * 5)
        self.assertEqual(code, 1, (out, err))
        self.assertEqual(len(bodies), 4)
        self.assertIn("review limit", out + err)

    def test_handler_errors_fail_the_task(self):
        call = agent.call("id", "probe", {"content": "hello"})
        answer = wire.answer(plugins.FINISH)
        for event in ("task", "call", "result", "finish", "settled"):
            with self.subTest(event=event):
                self.install(plugins.profile("probe", "return a.content") +
                             f"zarya.on('{event}', function() error('hook failure') end)")
                replies = [call, answer] if event in ("call", "result") else [answer]
                code, out, err, bodies = self.run_client(replies)
                self.assertEqual(code, 1, (out, err))
                self.assertEqual(len(bodies), 0 if event == "task" else 1)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Hooks.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
