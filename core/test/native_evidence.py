# SPDX-License-Identifier: Apache-2.0
"""Check verification decisions with PSEC, local fixture scripts and a loopback model.

    Set ZARYA_BASH to the PSEC-capable Git for Windows bash.exe.
    python -B -X utf8 core/test/native_evidence.py path/to/standalone.exe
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
import native_recovery as recovery


PASS = "echo '2 tests passed'\n"


def check(command="bash tests.sh", status="checked", code=0):
    args = {"command": command} if isinstance(command, str) else {"argv": command}
    return "bash", args, status, code


def edit(path, old, new):
    return *changes.edit(path, (old, new)), "observed", None


class Evidence(unittest.TestCase):
    tearDown = recovery.Recovery.tearDown
    run_client = recovery.Recovery.run_client
    audit = recovery.Recovery.audit

    def setUp(self):
        recovery.Recovery.setUp(self)
        bash = Path(os.environ.get("ZARYA_BASH", ""))
        self.assertTrue(bash.is_absolute() and bash.is_file(), "set ZARYA_BASH to Git for Windows bash.exe")
        system = Path(os.environ["SystemRoot"]) / "System32"
        self.env.update(ZARYA_BASH=str(bash), LOCALAPPDATA=os.environ["LOCALAPPDATA"],
                        PATH=os.pathsep.join(map(str, (bash.parent, system))))
        self.credential = self.work / "settings-42.txt"
        self.credential.unlink()  # An ordinary run should have a complete tree.
        self.script(PASS)

    def script(self, body, name="tests.sh"):
        (self.work / name).write_bytes(body.encode())

    def exercise(self, *steps, failures=0, unconfirmed=0, incomplete=False, changed=False, before_reply=None):
        for i, (tool, args, _, _) in enumerate(steps):
            self.responses.append(wire.http(agent.call(f"step-{i}", tool, args)))

        review = bool(failures or unconfirmed or changed)

        def finish():
            if before_reply:
                before_reply()
            return wire.http(wire.answer("draft" if review else agent.FINAL))

        self.responses.append(finish)
        if review:
            self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = self.run_client("--protect", "--sandbox", "--json")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), len(steps) + 1 + int(review))
        self.assertNotIn(agent.SECRET, out + err + str(self.requests))
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertEqual(rows[-2]["text"], agent.FINAL)
        if review:
            self.assertNotIn("draft", out + err)
            history = self.requests[-1][2]["messages"]
            self.assertEqual(history[-2], {"role": "assistant", "content": "draft"})
            self.assertEqual(history[-1]["role"], "user")
            self.assertIn("report the limitation and finish", history[-1]["content"])
            self.assertEqual(self.requests[0][2]["tools"], self.requests[-1][2]["tools"])
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual(len(results), len(steps))
        end = ("review", "final") if review else ("final",)
        records = self.audit("session", *(("before", "after") * len(steps)), *end)
        self.assertIs(records[0]["psec"], True)
        self.assertNotIn("2 tests passed", str(records))
        points = {p.name: json.loads(p.read_bytes()) for p in (self.store / "points").iterdir()}
        checked = []
        for i, (tool, _, status, code) in enumerate(steps):
            result = results[i]
            self.assertEqual(result["exit"], code, result)
            self.assertIs(result["bad"], bool(code), result)
            before, after = records[1 + 2*i:3 + 2*i]
            self.assertEqual(after["tool"], tool)
            self.assertEqual(after["before"], before["id"])
            self.assertIs(after["ok"], not bool(code))
            self.assertEqual(after["status"], status, after)
            if status == "checked":
                checked.append(after["after"])
                point = points[checked[-1]]
                self.assertEqual(point["kind"], "checked")
                self.assertEqual(point["tree"], points[before["id"]]["tree"])
                self.assertEqual(point["skipped"], [])
        self.assertCountEqual(checked, [key for key, p in points.items() if p["kind"] == "checked"])
        final = records[-1]
        self.assertEqual(final["checked"], checked[-1] if checked else None)
        self.assertEqual(final["failures"], failures)
        self.assertEqual(final["unconfirmed"], unconfirmed)
        self.assertIs(final["incomplete"], incomplete)
        self.assertIs(final["changed"], changed)
        if checked:
            same = points[final["id"]]["tree"] == points[checked[-1]]["tree"]
            self.assertIs(same, not changed)
        verified = bool(checked) and not (failures or unconfirmed or incomplete or changed)
        self.assertIs(final["verified"], verified)
        return results

    def test_direct_script_checks_complete_snapshot(self):
        result, = self.exercise(check())
        self.assertIn("2 tests passed", result["text"])

    def test_one_review_can_recover_before_delivery(self):
        self.responses.extend([
            wire.http(agent.call("masked", "bash", {"command": "bash tests.sh | /usr/bin/cat"})),
            wire.http(wire.answer("unverified draft")),
            wire.http(agent.call("direct", "bash", {"command": "bash tests.sh"})),
            wire.http(wire.answer("confirmed")),
        ])
        out, err = self.run_client("--protect", "--sandbox", "--json")
        self.assertEqual(len(self.requests), 4)
        self.assertNotIn("unverified draft", out + err)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-2]["text"], "confirmed")
        self.assertEqual(len([r for r in rows if r["type"] == "note"]), 1)
        events = self.audit("session", "before", "after", "review", "before", "after", "final")
        self.assertIs(events[3]["verified"], False)
        self.assertIs(events[-1]["verified"], True)
        self.assertEqual(events[-1]["unconfirmed"], 0)
        self.assertEqual(events[-1]["checked"], events[-2]["after"])

    def test_direct_bash_argv(self):
        self.exercise(check(["bash.exe", "tests.sh"]))

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_compact_runner_output_in_real_sandbox(self):
        # Windows package managers can alias an executable with hard links.
        # Keep a single trusted tool in the host fixture, outside the project.
        toolchain = self.root / "toolchain"
        toolchain.mkdir()
        shutil.copyfile(os.environ["ZARYA_TEST_BUN"], toolchain / "bun.exe")
        self.env["PATH"] = str(toolchain) + os.pathsep + self.env["PATH"]
        steps = []
        for name, fn, value, status, code in (("good", "test", 42, "checked", 0),
                                              ("skip", "test.skip", 42, "unconfirmed", 0),
                                              ("bad", "test", 99, "failed", 1)):
            self.script('import {test, expect} from "bun:test";\n'
                        f'{fn}("answer", () => expect(42).toBe({value}));\n', name + ".test.js")
            steps.append(check(["bun.exe", "test", "--no-env-file", "--no-install", f"./{name}.test.js"],
                               status, code))
        before = agent.files(self.work)
        self.exercise(*steps, failures=1, unconfirmed=1)
        self.assertEqual(agent.files(self.work), before)

    def test_exit_zero_without_test_output(self):
        self.script("echo finished\n")
        self.exercise(check(status="unconfirmed"), unconfirmed=1)

    def test_pipeline_masks_failing_status(self):
        self.script(PASS + "exit 13\n")
        result, = self.exercise(check("bash tests.sh | /usr/bin/cat", "unconfirmed"), unconfirmed=1)
        self.assertIn("2 tests passed", result["text"])

    def test_direct_rerun_clears_masked_result(self):
        self.exercise(check("bash tests.sh | /usr/bin/cat", "unconfirmed"), check())

    def test_negative_summary_despite_zero_exit(self):
        self.script("echo '1 failed, 2 passed'\n")
        self.exercise(check(status="unconfirmed"), unconfirmed=1)

    def test_mixed_summary_despite_zero_exit(self):
        self.script("echo '2 tests passed, 1 test failed'\n")
        self.exercise(check(status="unconfirmed"), unconfirmed=1)

    def test_second_fraction_overrides_first_success(self):
        self.script("echo '2/2 tests passed; 1/2 checks passed'\n")
        self.exercise(check(status="unconfirmed"), unconfirmed=1)

    def test_build_and_test_chain_cannot_leave_previous_green(self):
        self.script("exit 0\n", "build.sh")
        self.script(PASS, "smoke.sh")
        self.script("echo '1 failed'\nexit 3\n")
        self.exercise(check("bash smoke.sh"), check("bash build.sh && bash tests.sh", "unconfirmed", 3),
                      unconfirmed=1)

    def test_failure_before_visible_tail_survives_late_pass(self):
        # Use only Bash builtins to put the failure beyond the retained 50 KiB.
        self.script("echo '1 failed: early-marker'\n"
                    "for ((i=0; i<600; ++i)); do printf '%0100d\\n' 0; done\n" + PASS)
        result, = self.exercise(check(status="unconfirmed"), unconfirmed=1)
        self.assertIn("truncated", result["text"].lower())
        self.assertNotIn("early-marker", result["text"])
        self.assertIn("2 tests passed", result["text"])

    def test_nonzero_exit_overrides_positive_output(self):
        self.script(PASS + "exit 17\n")
        self.exercise(check(status="failed", code=17), failures=1)

    def test_all_skipped_is_not_evidence(self):
        self.script("echo 'Ran 2 tests in 0s'\necho 'OK (skipped=2)'\n")
        self.exercise(check(status="unconfirmed"), unconfirmed=1)

    def test_incomplete_snapshot_blocks_verification(self):
        self.credential.write_bytes(agent.SECRET.encode())
        result, = self.exercise(check(status="unconfirmed"), incomplete=True, unconfirmed=1)
        self.assertIn("2 tests passed", result["text"])

    def test_different_suite_does_not_clear_failure(self):
        self.script("echo '1 failed'\nexit 4\n")
        self.script(PASS, "other-tests.sh")
        self.exercise(check(status="failed", code=4), check("bash other-tests.sh"), failures=1)

    def test_fix_and_repeat_same_suite(self):
        (self.work / "input.txt").write_bytes(b"old\n")
        self.script("read -r input < input.txt\n"
                    "if [[ $input != new ]]; then echo '1 failed'; exit 9; fi\n" + PASS)
        self.exercise(check(status="failed", code=9), edit("input.txt", "old", "new"), check())
        self.assertEqual((self.work / "input.txt").read_bytes(), b"new\n")

    def test_edit_after_check_needs_a_new_check(self):
        self.exercise(check(), edit(self.file, "before", "edited"), changed=True)

    def test_repeat_after_edit_verifies_the_latest_tree(self):
        self.exercise(check(), edit(self.file, "before", "edited"), check())

    def test_task_diff_after_two_checked_psec_runs_uses_captured_endpoints(self):
        # The script verifies the actual edited production fixture and prints
        # the normal runner summary only on success. Both calls run under PSEC.
        self.script("IFS= read -r line < '" + self.file + "'\n"
                    "if [[ $line != edited* ]]; then echo '1 failed'; exit 9; fi\n" + PASS)
        self.exercise(edit(self.file, "before", "edited"), check(), check())
        self.assertEqual(self.doc.read_bytes(), self.original.replace(b"before", b"edited"))
        records = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        checked = [row for row in records if row["event"] == "after" and row["status"] == "checked"]
        self.assertEqual(len(checked), 2)
        for row in checked:
            # A checked point is evidence, while captured identifies the real
            # after snapshot even when both contain the same tree.
            captured = row["captured"]
            self.assertRegex(captured, r"^[0-9a-f]{32}-[0-9a-f]{64}$")
            self.assertNotEqual(captured, row["after"])
            after = json.loads((self.store / "points" / captured).read_bytes())
            evidence = json.loads((self.store / "points" / row["after"]).read_bytes())
            self.assertEqual(after["kind"], "after")
            self.assertEqual(evidence["kind"], "checked")
            self.assertEqual(after["tree"], evidence["tree"])

        # A later outside edit distinguishes the two stored task endpoints
        # from an accidental comparison with the current project.
        self.doc.write_bytes(self.original.replace(b"before", b"human-later"))
        before_store = agent.files(self.store)
        before_project = agent.files(self.work)
        requests = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session",
                                    stdin="/diff --task " + self.file + "\n/exit\n")
        self.assertEqual(len(self.requests), requests, "/diff must not request a model")
        self.assertEqual(out, "")
        self.assertIn("Saved changes during", err)
        self.assertIn("-before", err)
        self.assertIn("+edited", err)
        self.assertNotIn("human-later", err)
        self.assertNotIn(agent.SECRET, err)
        self.assertEqual(agent.files(self.store), before_store)
        self.assertEqual(agent.files(self.work), before_project)

    def test_outside_change_at_handoff_invalidates_checked_tree(self):
        external = self.original.replace(b"before", b"manual")
        self.exercise(check(), before_reply=lambda: self.doc.write_bytes(external), changed=True)
        self.assertEqual(self.doc.read_bytes(), external)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Evidence.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
