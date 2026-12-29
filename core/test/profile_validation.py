# SPDX-License-Identifier: Apache-2.0
"""In-memory checks for public profile evidence. No clients or servers."""
import json
import unittest

from blood_profile import tool_checks
from model_meter import summarize


def check(*events):
    return tool_checks(events, "C:/work", "C:/tools", {"api": 1})


def call(name, args, **extra):
    return dict(type="call", name=name, args=args, **extra)


def result(**fields):
    return dict(type="result", bad=False, running=None, exit=None, text='{"api":1}\n') | fields


class Validation(unittest.TestCase):
    def test_complete(self):
        events = [call("bash", {"command": "bjq -r '.service' events.jsonl | bsort"}), result(exit=0),
                  call("read", {"path": "./summary.json"}), result(text='\ufeff{\r\n "api": 1\r\n}\n')]
        self.assertEqual(check(*events), dict(bjq=True, read_back=True))
        self.assertTrue(check(call("bash", {"argv": ["C:/tools/bjq.exe", "."]}), result(exit=0))["bjq"])
        self.assertTrue(check(call("read", {"path": r"C:\work\summary.json"}), result())["read_back"])

    def test_read_requires_success_at_expected_path(self):
        read = call("read", {"path": "summary.json"})
        for args in (None, [], {}, {"path": None}, {"path": "../summary.json"}, {"path": "other/summary.json"}):
            self.assertFalse(check(call("read", args), result())["read_back"])
        for text in (None, "partial", "{}", '{"api":2}', '{"api":1.0}', '{"api":true}', '{"api":2,"api":1}'):
            self.assertFalse(check(read, result(text=text))["read_back"])
        self.assertFalse(check(read, result(bad=True))["read_back"])
        self.assertFalse(check(read, result(running=5))["read_back"])
        self.assertFalse(check(read)["read_back"])

    def test_bjq_must_be_a_program(self):
        for args in (None, {"command": "echo bjq"}, {"command": "bjq-other events.jsonl"},
                     {"command": "bjq:other"}, {"command": "'bjq"}, {"command": "# bjq"},
                     {"argv": ["echo", "bjq"], "command": "bjq"}, {"argv": ["C:/other/bjq.exe"]}):
            self.assertFalse(check(call("bash", args), result(exit=0))["bjq"])
        bash = call("bash", {"argv": ["bjq"]})
        for event in (result(), result(exit=1), result(bad=True, exit=0), result(running=5, exit=0)):
            self.assertFalse(check(bash, event)["bjq"])

    def test_nested_and_untrusted_names(self):
        events = [call("subagent", {}), call("read", {"path": "summary.json"}, inner=True),
                  result(inner=True, bad=True), result()]
        self.assertFalse(check(*events)["read_back"])
        for name in ("private.tool", ["private"], None):
            metrics = summarize([call(name, {}), result(seconds=.2)])
            self.assertEqual(metrics["tools"], {"unknown": 200})
            self.assertNotIn("private", json.dumps(metrics))


if __name__ == "__main__":
    unittest.main()
