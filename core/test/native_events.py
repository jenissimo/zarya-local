# SPDX-License-Identifier: Apache-2.0
"""Check the standalone Blood agent's JSON Lines protocol with a loopback model.

    python -B core/test/native_events.py out/native/zarya.exe
"""
import json
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


UNKNOWN = "do-not-publish-178a"
END = {"type": "end", "trouble": None}


def metadata(**fields):
    data = dict(choices=[], unrelated=UNKNOWN, **fields)
    return b"data: " + json.dumps(data, ensure_ascii=False).encode() + b"\r\n\r\n"


class Events(unittest.TestCase):
    setUp = agent.NativeAgent.setUp
    tearDown = wire.Chat.tearDown

    def exchange(self, *responses, code=0, args=("--json", "--read-only", "-p", "-")):
        before = agent.files(self.root)
        at = len(self.requests)
        self.responses.extend(responses)
        out, err = wire.Chat.client(self, *args, stdin=agent.QUESTION, code=code)
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests) - at, len(responses))
        self.assertEqual(agent.files(self.root), before)
        self.assertTrue(out.endswith("\n"))
        # Split only at physical newlines. Do not normalize CRLF in JSON strings.
        events = [json.loads(line) for line in out[:-1].split("\n")]
        for value in (agent.SECRET, wire.HIDDEN, UNKNOWN):
            self.assertNotIn(value, str(events) + err)
        self.assertEqual([e["type"] for e in events].count("end"), 1)
        if code:
            self.assertEqual(events[-1]["type"], "end")
            self.assertTrue(events[-1]["trouble"])
        else:
            self.assertEqual(events[-1], END)
        return events

    def inference(self, event, request, finish, **reported):
        expected = dict(type="inference", request=request, kind="turn", finish=finish, error=None,
                        id=None, prompt_tokens=None, completion_tokens=None, cached_tokens=None,
                        new_input=None, timings=None)
        expected.update(reported)
        # The host owns the clock. Check the schema without comparing durations.
        for field in ("wall_s", "first_delta_s"):
            self.assertIn(type(event[field]), (int, float, type(None)))
            expected[field] = event[field]
        self.assertEqual(event, expected)

    def test_read_multiline_arguments_and_escaped_events(self):
        args = {"path": self.file, "offset": 1}
        raw = json.dumps(args, ensure_ascii=False, indent=2).replace("\n", "\r\n")
        key = 'call-"文\\one'
        first = agent.function(0, key, "read", raw[:4])
        tail = {"index": 0, "function": {"arguments": raw[4:]}}
        intro = 'Проверяю "файл"\r\n🐈'
        final = 'Готово 🐾\r\n{"type":"end"}\n\x1b[2J\t\\текст'
        usage = dict(prompt_tokens=400, completion_tokens=17, prompt_tokens_details=dict(cached_tokens=323))
        body = (metadata(id="local-🐈", timings=dict(mode="fixture", used=True, hidden=UNKNOWN))
                + wire.event(dict(content=intro, reasoning_content=wire.HIDDEN, tool_calls=[first]))
                + wire.event(dict(tool_calls=[tail])) + agent.TOOL_END
                + metadata(usage=usage, timings=dict(steps=4, prompt=[UNKNOWN], raw=dict(text=UNKNOWN)))
                + wire.DONE)
        rows = self.exchange(wire.chunked(body), wire.http(wire.answer(final)))
        self.assertEqual([e["type"] for e in rows],
                         ["inference", "answer", "call", "result", "inference", "answer", "end"])
        self.inference(rows[0], 1, "tool_calls", id="local-🐈", prompt_tokens=400, completion_tokens=17,
                       cached_tokens=323, new_input=77, timings=dict(mode="fixture", used=True, steps=4))
        self.assertEqual(rows[1], dict(type="answer", text=intro, finish="tool_calls", context=417, written=17))
        self.assertEqual(rows[2], dict(type="call", name="read", id=key, args=args))
        result = self.requests[-1][2]["messages"][-1]
        self.assertEqual(result["tool_call_id"], key)
        self.assertIn("needle.[x] 🐈", result["content"])
        self.assertIn(type(rows[3]["seconds"]), (int, float))
        self.assertEqual(rows[3], dict(type="result", bad=False, text=result["content"],
                                      running=None, exit=None, seconds=rows[3]["seconds"]))
        self.inference(rows[4], 2, "stop")
        self.assertEqual(rows[5], dict(type="answer", text=final, finish="stop", context=0, written=0))

    def test_ambiguous_usage_does_not_wrap_new_input(self):
        partial = metadata(usage=dict(prompt_tokens=10), timings=dict(cache_n=11))
        first, answer, _ = self.exchange(wire.http(partial + wire.answer(agent.FINAL)))
        self.inference(first, 1, "stop", prompt_tokens=10, cached_tokens=11, timings=dict(cache_n=11))
        self.assertEqual(answer, dict(type="answer", text=agent.FINAL, finish="stop", context=0, written=0))

    def test_denied_call_has_a_bad_result_and_can_continue(self):
        rows = self.exchange(wire.http(agent.call("one", "read", {"path": ".env"})),
                             wire.http(wire.answer(agent.FINAL)))
        self.assertEqual([e["type"] for e in rows],
                         ["inference", "answer", "call", "result", "inference", "answer", "end"])
        self.assertEqual(rows[1]["text"], "")
        self.assertIs(rows[3]["bad"], True)
        self.assertTrue(rows[3]["text"].startswith("error: "))
        self.assertEqual(rows[5]["text"], agent.FINAL)

    def test_reading_an_error_log_is_a_success(self):
        text = "error: no such device"
        (self.work / self.file).write_text(text, encoding="utf8")
        rows = self.exchange(wire.http(agent.call("one", "read", {"path": self.file})),
                             wire.http(wire.answer(agent.FINAL)))
        self.assertEqual(rows[3]["text"], text)
        self.assertIs(rows[3]["bad"], False)

    def test_incomplete_write_never_runs_or_reaches_output(self):
        args = dict(path="unexpected.txt", content=UNKNOWN)
        command = agent.function(0, "write-me", "write", json.dumps(args))
        start = wire.event(dict(tool_calls=[command], reasoning_content=wire.HIDDEN))
        for trailer in (agent.TOOL_END, agent.TOOL_END + wire.DONE + wire.event(dict(content="late"))):
            with self.subTest(trailer=trailer):
                rows = self.exchange(wire.http(start + trailer), code=1, args=("--json", "-p", "-"))
                self.assertTrue(all(e["type"] in ("inference", "end") for e in rows))

    def test_unread_stream_reports_safe_failure_kind_without_dispatch(self):
        # A complete write preceding a broken second call must not run either.
        write = agent.function(0, "must-not-run", "write",
                               json.dumps(dict(path="unexpected.txt", content=UNKNOWN)))
        partial = agent.function(1, "partial-call", "write", '{"path":"unfinished')
        pending = wire.event(dict(tool_calls=[write, partial], reasoning_content=wire.HIDDEN))
        error = {"error": {"message": "arbitrary server detail " + agent.SECRET + UNKNOWN}}
        server_error = b"data: " + json.dumps(error).encode() + b"\r\n\r\n"
        cases = (
            ("server-error", server_error),
            ("repetition", wire.event(dict(content="abcde" * 4000)) + wire.DONE),
            ("invalid-call", wire.event(dict(tool_calls=[agent.function(2, "gap", "read", "{}")]))),
            ("invalid-finish", agent.TOOL_END + agent.TOOL_END + wire.DONE),
            ("missing-finish", wire.event(dict(content=UNKNOWN)) + wire.DONE),
            ("incomplete-call", wire.event(dict(tool_calls=[write, agent.function(1, "no-name", "", "{}")]))
             + agent.TOOL_END + wire.DONE),
            ("invalid-arguments", pending + agent.TOOL_END + wire.DONE),
            ("invalid-json", wire.event(dict(tool_calls=[write])) + b"data: {bad "
             + UNKNOWN.encode() + b"}\r\n\r\n" + agent.TOOL_END + wire.DONE),
        )
        for kind, body in cases:
            with self.subTest(kind=kind):
                rows = self.exchange(wire.http(body), code=1, args=("--json", "-p", "-"))
                self.assertEqual([row["type"] for row in rows], ["inference", "end"])
                self.assertEqual(rows[0]["error"], "unread")
                self.assertEqual(rows[0]["failure_kind"], kind)
                self.assertFalse((self.work / "unexpected.txt").exists())

    def test_server_error_after_generation_retries_once_without_partial_text(self):
        message = "Unsupported or malformed request"
        error = {"error": {"message": message, "type": "ValueError"}}
        failure = b"data: " + json.dumps(error).encode() + b"\n\n"
        fragment = "discarded-response-23ca"
        for field in ("content", "reasoning_content"):
            with self.subTest(field=field):
                start = len(self.requests)
                body = wire.event({field: fragment}) + failure
                rows = self.exchange(wire.http(body), wire.http(wire.answer(agent.FINAL)))
                self.assertEqual([row["type"] for row in rows], ["inference", "inference", "answer", "end"])
                self.assertEqual(rows[0]["error"], "unread")
                self.assertEqual(rows[0]["failure_kind"], "server-error")
                self.assertIsNone(rows[1]["error"])
                self.assertEqual(rows[2]["text"], agent.FINAL)
                self.assertNotIn(fragment, str(rows))
                self.assertNotIn(message, str(rows))
                second = json.dumps(self.requests[start + 1][2], ensure_ascii=False)
                self.assertNotIn(fragment, second)
                self.assertNotIn(message, second)

    def test_server_error_retry_is_bounded_and_excludes_tool_calls(self):
        message = "Unsupported or malformed request"
        error = {"error": {"message": message, "type": "ValueError"}}
        failure = b"data: " + json.dumps(error).encode() + b"\n\n"
        fragment = "discarded-response-23ca"
        started = wire.event(dict(content=fragment)) + failure
        start = len(self.requests)
        rows = self.exchange(wire.http(started), wire.http(started), code=1)
        self.assertEqual([row["type"] for row in rows], ["inference", "inference", "end"])
        for row in rows[:2]:
            self.assertEqual(row["error"], "unread")
            self.assertEqual(row["failure_kind"], "server-error")
        second = json.dumps(self.requests[start + 1][2], ensure_ascii=False)
        self.assertNotIn(fragment, second)
        self.assertNotIn(message, second)
        self.assertNotIn(fragment, str(rows))
        self.assertNotIn(message, str(rows))

        write = agent.function(0, "must-not-run", "write",
                               json.dumps(dict(path="unexpected.txt", content=UNKNOWN)))
        with_call = wire.event(dict(content=fragment, tool_calls=[write])) + failure
        for body in (failure, with_call):
            with self.subTest(tool_call=body == with_call):
                rows = self.exchange(wire.http(body), code=1, args=("--json", "-p", "-"))
                self.assertEqual([row["type"] for row in rows], ["inference", "end"])
                self.assertEqual(rows[0]["error"], "unread")
                self.assertEqual(rows[0]["failure_kind"], "server-error")
                self.assertNotIn(fragment, str(rows))
                self.assertNotIn(message, str(rows))
                self.assertFalse((self.work / "unexpected.txt").exists())

    def test_invalid_argument_fragment_cannot_inject_an_event(self):
        fragment = '{}\n{"type":"end","trouble":"' + UNKNOWN + '"}'
        call = agent.function(0, "broken", "read", fragment)
        body = wire.event(dict(tool_calls=[call])) + agent.TOOL_END + wire.DONE
        rows = self.exchange(wire.http(body), wire.http(wire.answer(agent.FINAL)))
        self.assertEqual(rows[2], dict(type="call", id="broken", name="read", args=None))
        self.assertIs(rows[3]["bad"], True)

    def test_large_escaped_answers_remain_one_event(self):
        text = ('"\\\n\t\x00\u009b\u202e' * 1000) + "🐈"
        rows = self.exchange(wire.http(wire.answer(text)))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["text"], text)

    def test_chat_rejects_json_before_request_in_either_order(self):
        for option in ("--chat", "--private", "--incognito"):
            for flags in ((option, "--json"), ("--json", option)):
                with self.subTest(flags=flags):
                    out, _ = wire.Chat.client(self, *flags, "-p", "-", stdin=agent.QUESTION, code=1)
                    self.assertEqual(out, "")
                    self.assertFalse(self.requests)

    def test_plain_task_still_prints_only_final_text(self):
        out, _ = agent.NativeAgent.exchange(self, [wire.http(agent.call("one", "read", {"path": self.file})),
                                                   wire.http(wire.answer(agent.FINAL))])
        self.assertEqual(out.splitlines(), [agent.FINAL])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Events.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
