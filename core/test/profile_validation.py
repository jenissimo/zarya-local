# SPDX-License-Identifier: Apache-2.0
"""In-memory checks for public profile evidence. No clients or servers."""
import json
import unittest
from pathlib import Path

from blood_profile import SPEC, summary_status, outer_completed, replay_calls, terminal_status, tool_checks
from model_meter import summarize


def check(*events, spec=False):
    return tool_checks(events, "C:/work", "C:/tools", {"api": 1}, spec=spec)


def call(name, args, **extra):
    return dict(type="call", name=name, args=args, **extra)


def result(**fields):
    return dict(type="result", bad=False, running=None, exit=None, text='{"api":1}\n') | fields


def sequence():
    return [call("bash", {"argv": ["C:/tools/bjq.exe", "-s", ".", "events.jsonl"]}), result(exit=0),
            call("write", {"path": "summary.json", "content": '{"api":1}\n'}), result(text="written"),
            call("read", {"path": "./summary.json"}), result()]


class Validation(unittest.TestCase):
    def test_report_diagnostics_do_not_relax_order_or_keep_supplied_text(self):
        events = sequence()
        events[1]["text"] = '{"api":123456}'
        status = {}
        verdict = tool_checks(events, "C:/work", "C:/tools", {"api": 1}, diagnostics=status)
        self.assertEqual(status, {"bjq": ["wrong-counts"], "write": "ok", "read_back": "ok"})
        self.assertFalse(any(verdict.values()))
        events.extend([call("write", {"path": "summary.json", "content": '{"private-key":"private-value"}'}),
                       result(text="private reply")])
        status = {}
        tool_checks(events, "C:/work", "C:/tools", {"api": 1}, diagnostics=status)
        self.assertEqual(status, {"bjq": ["wrong-counts"], "write": "wrong-keys"})

    def test_report_categories(self):
        for text, status in ((None, "missing"), ("x" * 16384, "oversize"), ("{", "invalid-json"),
                             ('{"api":1,"api":1}', "invalid-json"), ("[]", "not-object"),
                             ('{"api":true}', "not-integer"), ('{"api":1.0}', "not-integer"),
                             ('{"api":1}', "ok")):
            self.assertEqual(summary_status(text, {"api": 1}), status)

    def test_complete_and_aliases(self):
        events = sequence()
        self.assertEqual(check(*events), dict(bjq=True, write=True, read_back=True))
        events[4] = call("read", {"path": "/c/work/summary.json"})
        self.assertTrue(check(*events)["read_back"])
        events[4] = call("read", {"path": r"C:\work\x\..\summary.json"})
        self.assertTrue(check(*events)["read_back"])

    def test_spec_must_precede_computation(self):
        spec = [call("read", {"path": "SPEC.md"}), result(text=SPEC.decode())]
        self.assertTrue(all(check(*(spec + sequence()), spec=True).values()))
        self.assertFalse(check(*(sequence() + spec), spec=True)["bjq"])
        self.assertFalse(check(*(spec[:-1] + [result(text="Service incident report create no additional files")] + sequence()), spec=True)["spec_read"])

    def test_argv_and_stdout_are_required(self):
        events = sequence()
        for args in ({"command": "bjq events.jsonl"}, {"argv": ["bjq", "."]},
                     {"argv": ["C:/other/bjq.exe", "events.jsonl"]},
                     {"argv": ["bjq", "events.jsonl"], "command": "bjq"}):
            self.assertFalse(check(call("bash", args), result(exit=0))["bjq"])
        for reply in (result(), result(exit=1), result(bad=True, exit=0),
                      result(running=5, exit=0), result(exit=0, text="{}")):
            self.assertFalse(check(events[0], reply)["bjq"])

    def test_write_and_read_must_follow_computation(self):
        events = sequence()
        self.assertFalse(check(*(events[2:] + events[:2]))["read_back"])
        self.assertFalse(check(*(events[:2] + events[4:]))["read_back"])
        wrong = call("write", {"path": "summary.json", "content": "{}"})
        self.assertFalse(check(*(events[:2] + [wrong, result()] + events[4:]))["write"])
        self.assertFalse(check(*(events + [wrong, result()]))["read_back"])
        self.assertFalse(check(*(events + [call("edit", {"path": "summary.json"}), result()]))["read_back"])
        for text in (None, "partial", "{}", '{"api":2}', '{"api":1.0}', '{"api":true}', '{"api":2,"api":1}'):
            self.assertFalse(check(*(events[:-1] + [result(text=text)]))["read_back"])

    def test_read_requires_success_at_expected_path(self):
        prior = sequence()[:4]
        for args in (None, [], {}, {"path": None}, {"path": "../summary.json"}, {"path": "other/summary.json"}):
            self.assertFalse(check(*prior, call("read", args), result())["read_back"])
        read = call("read", {"path": r"C:\work\summary.json"})
        for reply in (result(bad=True), result(running=5)):
            self.assertFalse(check(*prior, read, reply)["read_back"])
        self.assertTrue(check(*prior, read, result(text='\ufeff{\r\n "api": 1\r\n}\n'))["read_back"])

    def test_failure_categories_are_fixed(self):
        end = dict(type="end", trouble="Local model request failed or returned an incomplete response.")
        for fields, status in ((dict(finish="length", error="link"), "generation-limit"),
                               (dict(error="link"), "inference-link"),
                               (dict(error="unread"), "inference-unread"),
                               (dict(error="private"), "incomplete-response")):
            self.assertEqual(terminal_status([dict(type="inference", **fields), end], 1), status)
        self.assertEqual(terminal_status([dict(type="end", trouble="private")], 1), "other-error")

    def test_inference_failure_kinds_are_allowlisted(self):
        end = dict(type="end", trouble="Local model request failed or returned an incomplete response.")
        for kind in ("server-error", "missing-finish", "incomplete-call", "invalid-json",
                     "invalid-arguments", "invalid-call", "invalid-event", "invalid-finish",
                     "event-limit", "incomplete-stream", "partial-draft", "stream-limit",
                     "repetition", "thought-limit"):
            with self.subTest(kind=kind):
                inference = dict(type="inference", error="unread", failure_kind=kind)
                self.assertEqual(terminal_status([inference, end], 1), "inference-" + kind)
                self.assertEqual(terminal_status([inference | dict(finish="length"), end], 1), "generation-limit")
                self.assertEqual(terminal_status([inference | dict(error="link"), end], 1), "inference-link")
        for kind in (None, "private/path", "Server-error", "", [], {}):
            with self.subTest(kind=kind):
                inference = dict(type="inference", error="unread", failure_kind=kind)
                self.assertEqual(terminal_status([inference, end], 1), "inference-unread")

    def test_replay_sequence_is_accepted(self):
        events = []
        for name, args in replay_calls(Path("C:/tools"), {"api": 1}):
            events.extend([call(name, args), result(exit=0 if name == "bash" else None)])
        self.assertTrue(all(check(*events).values()))

    def test_invalid_or_incomplete_event_pairing_fails_closed(self):
        events = sequence()
        self.assertFalse(any(check(*events, call("read", {"path": "summary.json"})).values()))
        self.assertFalse(any(check(*events, result()).values()))
        self.assertFalse(any(check(call("bash", {}), call("read", {})).values()))

    def test_inner_events_and_outer_end(self):
        events = sequence()
        events[0]["inner"] = True
        events[1]["inner"] = True
        self.assertFalse(check(*events)["bjq"])
        self.assertFalse(outer_completed([dict(type="end", inner=True, trouble=None)]))
        self.assertFalse(outer_completed([dict(type="end", trouble="error")]))
        self.assertFalse(outer_completed([dict(type="end")]))
        self.assertTrue(outer_completed([dict(type="end", trouble=None), dict(type="end", inner=True, trouble="error")]))
        self.assertEqual(terminal_status([dict(type="end", trouble=None), dict(type="end", inner=True, trouble="error")], 0), "ok")
        for name in ("private.tool", ["private"], None):
            metrics = summarize([call(name, {}), result(seconds=.2)])
            self.assertEqual(metrics["tools"], {"unknown": 200})
            self.assertNotIn("private", json.dumps(metrics))


if __name__ == "__main__":
    unittest.main()
