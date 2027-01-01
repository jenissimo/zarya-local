# SPDX-License-Identifier: Apache-2.0
"""Exercise project context compaction against a scripted loopback model.

    python -B -X utf8 core/test/native_fold.py path/to/zarya.exe
"""
import json
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


QUESTION = "Сравни оба файла и сохрани смысл 🐈"
FOLLOWUP = "Продолжи с теми же фактами 🐾"


def fixture(label):
    return "\n".join(f"{label}-{i:04d} " + "кот🙂ABC" * 20 for i in range(110))


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


class NativeFold(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_TRACE", None)
        self.env["ZARYA_CONTEXT"] = "8192"
        self.contents = [fixture("FIRST"), fixture("SECOND")]
        self.paths = ["fold-a.txt", "fold-b.txt"]
        for name, content in zip(self.paths, self.contents):
            self.assertLess(len(content.encode("utf8")), 51200)
            (self.work / name).write_bytes(content.encode("utf8"))

    tearDown = wire.Chat.tearDown

    def run_model(self, responses, question, *flags, code=0):
        at = len(self.requests)
        self.responses.extend(responses)
        out, err = wire.Chat.client(self, "--read-only", *flags, "-p", "-", stdin=question, code=code)
        self.assertFalse(self.responses, "scripted replies were not consumed")
        self.assertNotIn(agent.SECRET, out + err)
        bodies = [item[2] for item in self.requests[at:]]
        for body in bodies:
            self.assertNotIn(agent.SECRET, json.dumps(body, ensure_ascii=False))
        if code == 0:
            self.assertEqual(out.splitlines(), [agent.FINAL])
        else:
            self.assertEqual(out, "")
        return bodies, err

    def scripts(self):
        return [wire.http(agent.call("read-first", "read", {"path": self.paths[0]})),
                wire.http(agent.call("read-second", "read", {"path": self.paths[1]})),
                wire.http(wire.answer(agent.FINAL))]

    def assert_exchange(self, bodies):
        self.assertEqual(len(bodies), 3)
        self.assertEqual(bodies[0]["messages"][-1], {"role": "user", "content": QUESTION})
        messages = bodies[-1]["messages"]
        self.assertEqual([row["role"] for row in messages],
                         ["system", "user", "assistant", "tool", "assistant", "tool"])
        self.assertEqual(messages[1]["content"], QUESTION)
        for i, key in enumerate(("read-first", "read-second")):
            call, = messages[2 + 2 * i]["tool_calls"]
            result = messages[3 + 2 * i]
            self.assertEqual(call["id"], key)
            self.assertEqual(json.loads(call["function"]["arguments"]), {"path": self.paths[i]})
            self.assertEqual(result["tool_call_id"], key)
        shortened = [row for row in messages if row["role"] == "tool" and
                     "shortened" in row["content"].lower()]
        self.assertTrue(shortened, "large tool rows should be shortened in the model view")
        self.assertTrue(any(len(row["content"].encode("utf8")) < len(self.contents[i].encode("utf8"))
                            for i, row in enumerate((messages[3], messages[5]))))

    def test_no_session_only_model_view_is_shortened(self):
        bodies, _ = self.run_model(self.scripts(), QUESTION, "--no-session")
        self.assert_exchange(bodies)
        self.assertFalse((self.home / "sessions").exists())
        for path, content in zip(self.paths, self.contents):
            self.assertEqual((self.work / path).read_bytes(), content.encode("utf8"))

    def test_session_keeps_original_results_and_resume_folds_again(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        bodies, _ = self.run_model(self.scripts(), QUESTION)
        self.assert_exchange(bodies)
        journal, = (self.home / "sessions").glob("*/*.jsonl")
        saved = rows(journal)
        originals = [item["m"] for item in saved if item.get("m", {}).get("role") == "tool"]
        self.assertEqual([row["tool_call_id"] for row in originals], ["read-first", "read-second"])
        for row, content in zip(originals, self.contents):
            self.assertEqual(row["content"], content)
            self.assertNotIn("Output shortened", row["content"])
        prefix = journal.read_bytes()
        resumed, _ = self.run_model([wire.http(wire.answer(agent.FINAL))], FOLLOWUP, "--resume", journal.name)
        self.assertEqual(len(resumed), 1)
        visible = resumed[0]["messages"]
        self.assertEqual([m["role"] for m in visible],
                         ["system", "user", "assistant", "tool", "assistant", "tool", "assistant", "user"])
        self.assertEqual(visible[1]["content"], QUESTION)
        self.assertEqual(visible[-1], {"role": "user", "content": FOLLOWUP})
        self.assertEqual([m["tool_call_id"] for m in visible if m["role"] == "tool"],
                         ["read-first", "read-second"])
        self.assertTrue(any("shortened" in m["content"].lower() for m in visible if m["role"] == "tool"))
        self.assertTrue(journal.read_bytes().startswith(prefix))
        self.assertEqual([item["m"] for item in rows(journal) if item.get("m", {}).get("role") == "tool"], originals)
        self.assertEqual([item["asked"] for item in rows(journal) if "asked" in item], [QUESTION, FOLLOWUP])

        # The same journal on a larger context should supply the full bytes again.
        self.env["ZARYA_CONTEXT"] = "65536"
        restored, _ = self.run_model([wire.http(wire.answer(agent.FINAL))], "Read again", "--resume", journal.name)
        self.assertEqual([m for m in restored[0]["messages"] if m["role"] == "tool"], originals)

    def test_small_result_is_never_changed(self):
        self.env["ZARYA_CONTEXT"] = "65536"
        small = "small first line\nСтрока 🐾"
        (self.work / "small.txt").write_bytes(small.encode("utf8"))
        scripts = [wire.http(agent.call("small", "read", {"path": "small.txt"})),
                   wire.http(wire.answer(agent.FINAL))]
        bodies, _ = self.run_model(scripts, QUESTION, "--no-session")
        result = bodies[-1]["messages"][-1]
        self.assertEqual(result, {"role": "tool", "tool_call_id": "small", "content": small})

    def test_exhausted_context_keeps_tool_exchange_and_original_session(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        prior = 'sample "quoted" \\ path 🐈\n' * 170
        calls = []
        results = ["result 0", "result 1", "specification " * 850]
        for index in range(3):
            name = "SPEC.md" if index == 2 else f"item-{index}.txt"
            (self.work / name).write_text(results[index], encoding="utf8")
            payload = agent.call(f"call-{index}", "read", {"path": name})
            calls.append(wire.http(payload.replace(wire.event({"reasoning_content": wire.HIDDEN}),
                                                   wire.event({"reasoning_content": prior if index < 2 else wire.HIDDEN}))))
        bodies, _ = self.run_model(calls + [wire.http(wire.answer(agent.FINAL))], QUESTION)
        self.assertEqual(len(bodies), 4)
        final = bodies[-1]["messages"]
        self.assertEqual(final[1], {"role": "user", "content": QUESTION})
        self.assertEqual(len(final), 8)
        self.assertFalse(final[2].get("reasoning_content"))
        self.assertEqual(final[6]["reasoning_content"], wire.HIDDEN)
        for index in range(3):
            action, answer = final[2+2*index:4+2*index]
            self.assertEqual(action["tool_calls"][0]["id"], f"call-{index}")
            self.assertEqual(answer, {"role": "tool", "tool_call_id": f"call-{index}", "content": results[index]})
        journal, = (self.home / "sessions").glob("*/*.jsonl")
        # A compatible writer may put role after the message content.
        # Keep the raw row order during replay and only shorten the request.
        saved = rows(journal)
        for item in saved:
            message = item.get("m", {})
            if message.get("role") == "assistant":
                message["role"] = message.pop("role")
        journal.write_bytes(b"".join((json.dumps(item, ensure_ascii=False) + "\n").encode() for item in saved))
        prefix = journal.read_bytes()
        compact, _ = self.run_model([wire.http(wire.answer(agent.FINAL))], "Review", "--resume", journal.name)
        self.assertTrue(journal.read_bytes().startswith(prefix))
        prior_calls = [m for m in compact[0]["messages"] if m.get("tool_calls")]
        self.assertEqual(len(prior_calls), 3)
        self.assertFalse(prior_calls[0].get("reasoning_content"))
        self.env["ZARYA_CONTEXT"] = "65536"
        restored, _ = self.run_model([wire.http(wire.answer(agent.FINAL))], FOLLOWUP, "--resume", journal.name)
        self.assertEqual([row["reasoning_content"] for row in restored[0]["messages"] if row.get("tool_calls")],
                         [prior, prior, wire.HIDDEN])

    def test_unfit_user_request_fails_without_model_or_session_append(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.run_model([wire.http(wire.answer(agent.FINAL))], "Keep this conversation")
        journal, = (self.home / "sessions").glob("*/*.jsonl")
        before = journal.read_bytes()
        question = "Пользовательское требование " * 2500
        bodies, err = self.run_model([], question, "--resume", journal.name, code=1)
        self.assertEqual(bodies, [])
        self.assertTrue("context" in err.lower() or "configured" in err.lower(), err)
        self.assertEqual(journal.read_bytes(), before)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeFold.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
