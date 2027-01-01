# SPDX-License-Identifier: Apache-2.0
"""Protected background checks, evidence and write exclusion under real PSEC.

Set ZARYA_BASH to compatible Git for Windows, then run:
    python -B -X utf8 core/test/native_job_checks.py path/to/zarya.exe
Optionally set ZARYA_TEST_BUN to a trusted Bun executable for real Bun checks.
All projects, state, toolchains and the loopback model are disposable.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_evidence as evidence


class JobChecks(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    audit = evidence.Evidence.audit

    def setUp(self):
        evidence.Evidence.setUp(self)
        self.responses = changes.Replies()
        self.env.update(ZARYA_QUIET="0.15", ZARYA_PATIENCE="0.25")

    def script(self, text, name="tests.sh"):
        (self.work / name).write_bytes(text.encode("utf-8"))

    def execute(self, steps, *, callbacks=None, flags=()):
        callbacks = callbacks or {}
        self.assertFalse(self.responses)
        for i, (tool, args) in enumerate(steps):
            reply = wire.http(agent.call(f"step-{i}", tool, args))
            if i in callbacks:
                def delayed(action=callbacks[i], body=reply):
                    action()
                    return body
                self.responses.append(delayed)
            else:
                self.responses.append(reply)
        def answer():
            if len(steps) in callbacks:
                callbacks[len(steps)]()
            return wire.http(wire.answer("FIRST_DRAFT"))
        self.responses.append(answer)
        # If recovery requests one follow-up, provide it independently. A clean
        # verified run is allowed to leave this spare response unused.
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, "--protect", "--sandbox", *flags, "--json", "-p", "-", stdin=agent.QUESTION)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertNotIn(agent.SECRET, out + err + str(self.requests))
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual(len(results), len(steps), rows)
        self.assertIn(len(self.requests), (len(steps) + 1, len(steps) + 2))
        for i, result in enumerate(results):
            self.assertEqual(self.requests[i + 1][2]["messages"][-1],
                             {"role": "tool", "tool_call_id": f"step-{i}", "content": result["text"]})
        records = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        return results, records

    def assert_one_after(self, records):
        before = [r for r in records if r["event"] == "before"]
        after = [r for r in records if r["event"] == "after"]
        self.assertEqual(len(before), 1, records)
        self.assertEqual(len(after), 1, records)
        self.assertEqual(after[0]["before"], before[0]["id"])
        self.assertEqual(after[0]["tool"], "bash")
        final = [r for r in records if r["event"] == "final"]
        self.assertEqual(len(final), 1, records)
        return after[0], final[0]

    def test_overlapping_read_only_checks_finish_in_reverse_without_false_verification(self):
        self.script("/usr/bin/sleep 3\necho '2 tests passed'\n")
        self.script("/usr/bin/sleep 1\necho '3 tests passed'\n", "test.sh")
        rows, records = self.execute([
            ("bash", {"command": "bash tests.sh", "timeout": 8}),
            ("bash", {"command": "bash test.sh", "timeout": 8}),
            ("job", {"action": "wait", "id": 2}),
            ("job", {"action": "wait", "id": 1}),
        ])
        self.assertEqual([r["running"] for r in rows], [1, 2, None, None], rows)
        self.assertEqual([r["exit"] for r in rows], [None, None, 0, 0], rows)
        self.assertIn("3 tests passed", rows[2]["text"])
        self.assertIn("2 tests passed", rows[3]["text"])
        before = [r["id"] for r in records if r["event"] == "before"]
        after = [r for r in records if r["event"] == "after"]
        self.assertEqual(len(before), 2, records)
        self.assertCountEqual([r["before"] for r in after], before)
        self.assertTrue(all(r["overlap"] and r["status"] != "checked" for r in after), records)
        self.assertFalse(records[-1]["verified"], records)

    def test_finished_background_check_creates_one_checked_after(self):
        self.script("/usr/bin/sleep 1.2\necho '2 tests passed'\n")
        steps = [("bash", {"command": "bash tests.sh", "timeout": 8}),
                 ("job", {"action": "wait", "id": 1, "seconds": 5}),
                 ("job", {"action": "wait", "id": 1, "seconds": 1})]
        results, records = self.execute(steps)
        self.assertEqual(results[0]["running"], 1)
        self.assertFalse(results[1]["bad"], results[1])
        self.assertEqual(results[1]["exit"], 0)
        self.assertIn("2 tests passed", results[1]["text"])
        self.assertTrue(results[2]["bad"], results[2])
        after, final = self.assert_one_after(records)
        self.assertIs(after["ok"], True)
        self.assertEqual(after["status"], "checked")
        self.assertIs(after["evidence"], True)
        self.assertIs(final["verified"], True)
        self.assertEqual(final["checked"], after["after"])
        point = json.loads((self.store / "points" / after["after"]).read_bytes())
        self.assertEqual(point["kind"], "checked")

    def test_nonzero_background_check_cannot_be_verified(self):
        self.script("/usr/bin/sleep 1.2\necho '2 tests passed'\nexit 17\n")
        results, records = self.execute([("bash", {"command": "bash tests.sh", "timeout": 8}),
                                         ("job", {"action": "wait", "id": 1, "seconds": 5})])
        self.assertEqual(results[0]["running"], 1)
        self.assertTrue(results[1]["bad"], results[1])
        self.assertEqual(results[1]["exit"], 17)
        after, final = self.assert_one_after(records)
        self.assertIs(after["ok"], False)
        self.assertNotEqual(after["status"], "checked")
        self.assertIs(final["verified"], False)
        self.assertIsNone(final["checked"])

    def test_positive_output_then_stop_never_certifies(self):
        self.script("echo '2 tests passed'\n/usr/bin/sleep 20\n")
        results, records = self.execute([("bash", {"command": "bash tests.sh", "timeout": 15}),
                                         ("job", {"action": "wait", "id": 1, "seconds": 2}),
                                         ("job", {"action": "stop", "id": 1})])
        self.assertEqual(results[0]["running"], 1)
        self.assertEqual(results[1]["running"], 1)
        self.assertIn("2 tests passed", results[0]["text"] + results[1]["text"])
        self.assertIn("stop", results[2]["text"].lower())
        after, final = self.assert_one_after(records)
        self.assertIs(after["ok"], False)
        self.assertNotEqual(after["status"], "checked")
        self.assertIs(final["verified"], False)
        self.assertIsNone(final["checked"])

    def test_change_after_background_check_invalidates_final_snapshot(self):
        self.script("/usr/bin/sleep 1.2\necho '2 tests passed'\n")
        changed = self.original.replace(b"before", b"manual")
        results, records = self.execute([("bash", {"command": "bash tests.sh", "timeout": 8}),
                                         ("job", {"action": "wait", "seconds": 5})],
                                        callbacks={2: lambda: self.doc.write_bytes(changed)})
        self.assertEqual(results[0]["running"], 1)
        self.assertEqual(results[1]["exit"], 0)
        after, final = self.assert_one_after(records)
        self.assertEqual(after["status"], "checked")
        self.assertIs(final["verified"], False)
        self.assertIs(final["changed"], True)
        self.assertEqual(self.doc.read_bytes(), changed)

    def test_protected_live_job_blocks_file_edits_and_competing_output_grants(self):
        self.script("echo JOB_STARTED\n/usr/bin/sleep 20\n")
        other = self.work / "other.txt"
        steps = [("bash", {"command": "bash tests.sh", "timeout": 15}),
                 ("write", {"path": "other.txt", "content": "must not appear"}),
                 ("edit", {"path": self.file, "edits": [{"oldText": "before", "newText": "changed"}]}),
                 ("bash", {"command": "printf unexpected > build/one", "output": "build"}),
                 ("bash", {"command": "printf unexpected > other/two", "output": "other"}),
                 ("job", {"action": "stop", "id": 1})]
        results, records = self.execute(steps, flags=("--allow-output", "build", "--allow-output", "other"))
        self.assertEqual(results[0]["running"], 1)
        for result in results[1:5]:
            self.assertTrue(result["bad"], result)
            self.assertIn("running job", result["text"].lower())
        self.assertFalse(other.exists())
        self.assertEqual(self.doc.read_bytes(), self.original)
        self.assertFalse((self.work / "build" / "one").exists())
        self.assertFalse((self.work / "other" / "two").exists())
        after, final = self.assert_one_after(records)
        self.assertNotEqual(after["status"], "checked")
        self.assertIs(final["verified"], False)

    def bun_check(self, expected, value):
        toolchain = self.root / "toolchain"
        toolchain.mkdir()
        shutil.copyfile(os.environ["ZARYA_TEST_BUN"], toolchain / "bun.exe")
        self.env["PATH"] = str(toolchain) + os.pathsep + self.env["PATH"]
        self.script('import {test, expect} from "bun:test";\n'
                    f'test("case", async () => {{ await Bun.sleep(1200); expect(42).toBe({value}); }});\n',
                    "sample.test.js")
        command = {"argv": ["bun.exe", "test", "--no-env-file", "--no-install", "./sample.test.js"], "timeout": 10}
        results, records = self.execute([("bash", command), ("job", {"action": "wait", "id": 1, "seconds": 7})])
        self.assertEqual(results[0]["running"], 1)
        self.assertEqual(results[1]["exit"], 0 if expected else 1, results[1])
        after, final = self.assert_one_after(records)
        self.assertEqual(after["status"], "checked" if expected else "failed")
        self.assertIs(final["verified"], expected)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "set ZARYA_TEST_BUN for the optional real runner")
    def test_real_bun_background_passing(self):
        self.bun_check(True, 42)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "set ZARYA_TEST_BUN for the optional real runner")
    def test_real_bun_background_failing(self):
        self.bun_check(False, 99)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    JobChecks.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
