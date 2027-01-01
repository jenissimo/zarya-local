# SPDX-License-Identifier: Apache-2.0
"""Exercise native project search through the loopback model.

    python -B -X utf8 core/test/native_search.py path/to/zarya.exe
"""
import json
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent


class NativeSearch(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        src = self.work / "src"
        (src / "deep").mkdir(parents=True)
        (src / "a1.py").write_bytes(
            "before\r\nКот 12\r\nmid\r\nкот 34\r\nafter\r\n".encode("utf8"))
        (src / "deep" / "b2.PY").write_text("кот 56\n", encoding="utf8")
        (src / "deep" / "c3.ts").write_text("needle.[x]\n", encoding="utf8")
        (src / "deep" / "d4.toml").write_text("needleZx\n", encoding="utf8")
        (src / "mixed").mkdir()
        (src / "lower").mkdir()
        (src / "mixed" / "Makefile").write_text("other\n", encoding="utf8")
        (src / "lower" / "makefile").write_text("other\n", encoding="utf8")
        (src / "binary.txt").write_bytes(b"first\x00needleZx\n")

    tearDown = wire.Chat.tearDown

    def search(self, *calls):
        start = len(self.requests)
        self.responses.extend(wire.http(agent.call(f"search-{i}", name, args))
                              for i, (name, args) in enumerate(calls))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, "--read-only", "--no-session", "-p", "-",
                                    stdin=agent.QUESTION, code=0)
        self.assertFalse(self.responses)
        self.assertEqual(out.splitlines(), [agent.FINAL])
        self.assertNotIn(agent.SECRET, out + err)
        bodies = [request[2] for request in self.requests[start:]]
        self.assertEqual(len(bodies), len(calls) + 1)
        results = []
        for i in range(len(calls)):
            row = bodies[i + 1]["messages"][-1]
            self.assertEqual(row["role"], "tool")
            self.assertEqual(row["tool_call_id"], f"search-{i}")
            self.assertNotIn(agent.SECRET, json.dumps(bodies[i + 1], ensure_ascii=False))
            results.append(row["content"])
        return results

    def test_regex_default_literal_and_unicode_case(self):
        regex, literal, sensitive, folded = self.search(
            ("grep", {"path": "src/deep", "pattern": r"needle.[x]"}),
            ("grep", {"path": "src/deep", "pattern": "needle.[x]", "literal": True}),
            ("grep", {"path": "src", "pattern": r"кот [0-9]+"}),
            ("grep", {"path": "src", "pattern": r"кот [0-9]+", "ignoreCase": True}))
        self.assertIn("d4.toml:1: needleZx", regex)
        self.assertNotIn("c3.ts", regex)
        self.assertIn("c3.ts:1: needle.[x]", literal)
        self.assertNotIn("d4.toml", literal)
        self.assertIn("a1.py:4: кот 34", sensitive)
        self.assertNotIn("Кот 12", sensitive)
        for text in ("Кот 12", "кот 34", "кот 56"):
            self.assertIn(text, folded)

    def test_context_crlf_direct_file_and_basename(self):
        (value,) = self.search(("grep", {"path": "src/a1.py", "pattern": r"кот [0-9]+",
                                         "ignoreCase": True, "context": 1}))
        self.assertEqual(value.splitlines(), ["a1.py-1- before", "a1.py:2: Кот 12",
                                             "a1.py-3- mid", "a1.py:4: кот 34",
                                             "a1.py-5- after"])
        self.assertNotIn("\r", value)
        self.assertNotIn("src/", value)

    def test_find_glob_and_smart_case(self):
        q, nested, braces, classes, lower, upper = self.search(
            ("find", {"path": "src", "pattern": "a?.py"}),
            ("find", {"path": "src", "pattern": "**/*.py"}),
            ("find", {"path": "src", "pattern": "*.{ts,toml}"}),
            ("find", {"path": "src", "pattern": "[b-c]?.*"}),
            ("find", {"path": "src", "pattern": "make*"}),
            ("find", {"path": "src", "pattern": "Make*"}))
        self.assertIn("a1.py", q)
        self.assertIn("a1.py", nested)
        self.assertIn("deep/b2.PY", nested)
        self.assertIn("deep/c3.ts", braces)
        self.assertIn("deep/d4.toml", braces)
        self.assertIn("deep/b2.PY", classes)
        self.assertIn("deep/c3.ts", classes)
        self.assertNotIn("d4.toml", classes)
        self.assertIn("mixed/Makefile", lower)
        self.assertIn("lower/makefile", lower)
        self.assertIn("mixed/Makefile", upper)
        self.assertNotIn("lower/makefile", upper)

    def test_grep_glob_is_case_sensitive_and_binary_is_skipped(self):
        py, all_text = self.search(
            ("grep", {"path": "src", "pattern": "кот", "glob": "**/*.py"}),
            ("grep", {"path": "src", "pattern": "needleZx", "literal": True}))
        self.assertIn("a1.py", py)
        self.assertNotIn("b2.PY", py)
        self.assertIn("d4.toml", all_text)
        self.assertNotIn("binary.txt", all_text)

    def test_limits_context_bounds_and_path_protection(self):
        one, zero, too_many, negative, huge, parent, protected = self.search(
            ("grep", {"path": "src/a1.py", "pattern": "кот", "ignoreCase": True, "limit": 1}),
            ("grep", {"pattern": "кот", "limit": 0}),
            ("find", {"pattern": "*", "limit": 2001}),
            ("grep", {"pattern": "кот", "context": -1}),
            ("grep", {"pattern": "кот", "context": 101}),
            ("grep", {"pattern": "needle", "path": "../outside"}),
            ("find", {"pattern": "*", "path": ".git"}))
        self.assertIn("Кот 12", one)
        self.assertNotIn("кот 34", one)
        self.assertIn("limit", one.lower())
        for result in (zero, too_many, negative, huge, parent, protected):
            self.assertTrue(result.startswith("error:"), result)
        (max_context,) = self.search(("grep", {"path": "src/a1.py", "pattern": "mid", "context": 100}))
        self.assertIn("a1.py-1- before", max_context)
        self.assertIn("a1.py-5- after", max_context)

    def test_invalid_patterns_are_rejected_before_missing_path_access(self):
        bad_regex, bad_glob = self.search(
            ("grep", {"path": "missing", "pattern": "("}),
            ("find", {"path": "missing", "pattern": "[z-a]"}))
        for value in (bad_regex, bad_glob):
            self.assertTrue(value.startswith("error:"), value)
            self.assertNotIn("missing", value.lower())

    def test_output_and_scan_budget(self):
        long_lines = self.work / "src" / "many.txt"
        long_lines.write_text("".join(f"MATCH {i:04d} " + "x" * 440 + "\n" for i in range(180)),
                              encoding="utf8")
        # Never put the oversized fixture into the SSE payload.
        large = self.work / "src" / "oversized.bin"
        with large.open("wb") as f:
            f.seek(64 * 1024 * 1024)
            f.write(b"MATCH outside scan budget\n")
        text, skipped = self.search(
            ("grep", {"path": "src/many.txt", "pattern": "MATCH", "limit": 2000}),
            ("grep", {"path": "src/oversized.bin", "pattern": "MATCH"}))
        self.assertIn("MATCH 0000", text)
        self.assertNotIn("MATCH 0179", text)
        self.assertLessEqual(len(text.encode("utf8")), 51200 + 1024)
        self.assertTrue(any(word in text.lower() for word in ("limit", "truncat", "narrow")), text[-300:])
        self.assertNotIn("outside scan budget", skipped)
        self.assertTrue(any(word in skipped.lower() for word in ("limit", "large", "oversiz", "incomplete", "narrow")), skipped)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeSearch.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
