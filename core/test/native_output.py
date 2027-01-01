# SPDX-License-Identifier: Apache-2.0
"""Check per-command PSEC output access with a disposable project and loopback model.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe.
    python -B -X utf8 core/test/native_output.py out/native/zarya.exe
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
import native_sandbox as sandbox


def grants(*directories):
    return [word for name in directories for word in ("--allow-output", name)]


def shell(command, **kwargs):
    return "bash", dict(command=command, **kwargs)


class Output(unittest.TestCase):
    def setUp(self):
        sandbox.Sandbox.setUp(self)
        self.responses = changes.Replies()
        self.out = self.work / "out"

    tearDown = wire.Chat.tearDown

    def exchange(self, *steps, dirs=("out",), before=None, review=False):
        start = len(self.requests)
        for i, (tool, args) in enumerate(steps):
            reply = wire.http(agent.call(f"step-{i}", tool, args))
            if before and i in before:
                def send(action=before[i], response=reply):
                    action()
                    return response
                self.responses.append(send)
            else:
                self.responses.append(reply)
        options = grants(*dirs)
        if review:
            options.append("--protect")
            self.responses.append(wire.http(wire.answer("unverified draft")))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, "--sandbox", *options, "--json", "-p", "-", stdin=agent.QUESTION)
        self.assertFalse(self.responses)
        bodies = [req[2] for req in self.requests[start:]]
        self.assertEqual(len(bodies), len(steps) + 1 + int(review))
        self.assertNotIn(agent.SECRET, str(bodies) + out + err)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertEqual(rows[-2]["text"], agent.FINAL)
        self.assertNotIn("unverified draft", out + err)
        for body in bodies:
            spec, = [t["function"]["parameters"] for t in body["tools"] if t["function"]["name"] == "bash"]
            self.assertIs(spec["additionalProperties"], False)
            self.assertEqual("output" in spec["properties"], bool(dirs))
            if dirs:
                self.assertEqual(spec["properties"]["output"]["type"], "string")
                self.assertNotIn("output", spec.get("required", []))
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual(len(results), len(steps))
        for i, result in enumerate(results):
            self.assertIsNone(result["running"])
            self.assertEqual(bodies[i + 1]["messages"][-1],
                             dict(role="tool", tool_call_id=f"step-{i}", content=result["text"]))
        return results

    def ok(self, row):
        self.assertIs(row["bad"], False, row)
        self.assertEqual(row["exit"], 0, row)

    def denied(self, row):
        self.assertIs(row["bad"], True, row)
        self.assertIsNone(row["exit"], row)
        self.assertNotIn("unexpected-launch", row["text"])

    def reject(self, *options):
        before = agent.files(self.root)
        count = len(self.requests)
        out, err = wire.Chat.client(self, *options, "-p", "-", stdin=agent.QUESTION, code=1)
        self.assertFalse(out)
        self.assertNotIn(agent.SECRET, err)
        self.assertEqual(len(self.requests), count)
        self.assertEqual(agent.files(self.root), before)

    def test_only_one_selected_directory_for_one_call(self):
        self.out.mkdir()
        (self.work / "other").mkdir()
        before = agent.files(self.root)
        first, omitted, second, again = self.exchange(
            shell("cat fixture.txt > out/step && cat out/step && printf 'готово' >&2", output="out"),
            shell("printf bad > out/step"),
            shell("printf second > other/step || exit 21; if printf bad > out/step; then exit 22; fi",
                  output="other"),
            shell("printf plus >> out/step && cat out/step", output="./out"), dirs=("out", "other"))
        for row in (first, second, again):
            self.ok(row)
        self.assertIn("готово", first["text"])
        self.assertIn("synthetic-input", first["text"])
        self.assertIs(omitted["bad"], True, omitted)
        self.assertNotEqual(omitted["exit"], 0)
        self.assertIn("plus", again["text"])
        before[(self.out / "step").relative_to(self.root)] = b"synthetic-input\nplus"
        before[(self.work / "other/step").relative_to(self.root)] = b"second"
        self.assertEqual(agent.files(self.root), before)
        # A later client has no right to adopt the previous session's artifacts.
        self.reject("--sandbox", *grants("out"))

    def test_fresh_nested_leaf_direct_argv_and_literal_paths(self):
        folder = "папка/моя сборка"
        name = folder + "/copy $HOME.txt"
        cp = str(self.tools / "cp.exe")
        before = agent.files(self.root)
        copied, outside, omitted = self.exchange(
            ("bash", dict(argv=[cp, "fixture.txt", name], output=folder)),
            ("bash", dict(argv=[cp, "fixture.txt", "папка/denied.txt"], output=folder)),
            ("bash", dict(argv=[cp, "fixture.txt", folder + "/unrequested"])),
            dirs=(".\\" + folder.replace("/", "\\"),))
        self.ok(copied)
        for row in (outside, omitted):
            self.assertIs(row["bad"], True, row)
            self.assertIsNotNone(row["exit"], row)
        before[(self.work / folder).relative_to(self.root)] = "directory"
        before[(self.work / name).relative_to(self.root)] = b"synthetic-input\n"
        self.assertEqual(agent.files(self.root), before)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_local_build_then_read_only_check_without_install(self):
        toolchain = self.root / "toolchain"
        toolchain.mkdir()
        shutil.copyfile(os.environ["ZARYA_TEST_BUN"], toolchain / "bun.exe")
        self.env["PATH"] = str(toolchain) + os.pathsep + self.env["PATH"]
        (self.work / "input.js").write_bytes(b"export const n = 42;\n")
        (self.work / "main.js").write_bytes(b'import {n} from "./input.js"; console.log(n);\n')
        built, checked, blocked = self.exchange(
            ("bash", dict(argv=["bun.exe", "build", "./main.js", "--outfile=out/app.js"], output="out")),
            ("bash", dict(argv=["bun.exe", "--no-env-file", "--no-install", "./out/app.js"])),
            shell("printf changed > out/app.js"))
        self.ok(built)
        self.ok(checked)
        self.assertEqual(checked["text"].strip(), "42")
        self.assertTrue(blocked["bad"])
        self.assertFalse((self.work / "node_modules").exists())
        self.assertIn(b"42", (self.out / "app.js").read_bytes())

    def protected_bun_fixture(self):
        # Drop only the fake credential file to get a complete snapshot.
        (self.work / "settings-42.txt").unlink()
        toolchain = self.root / "toolchain"
        toolchain.mkdir()
        shutil.copyfile(os.environ["ZARYA_TEST_BUN"], toolchain / "bun.exe")
        self.env["PATH"] = str(toolchain) + os.pathsep + self.env["PATH"]
        (self.work / "calc.js").write_bytes(b"export function add(a, b) { return a + b; }\n")
        (self.work / "main.js").write_bytes(b'import { add } from "./calc.js"; console.log(add(20, 22));\n')
        (self.work / "calc.test.js").write_bytes(
            b'import { test, expect } from "bun:test";\n'
            b'import { add } from "./calc.js";\n'
            b'test("production add", () => expect(add(20, 22)).toBe(42));\n')
        self.store = self.home / "iterations" / recovery.digest(str(self.work.resolve()).lower().encode())

    def protected_bun_run(self, with_test):
        self.protected_bun_fixture()
        commands = [("bash", {"argv": ["bun.exe", "build", "./main.js", "--outfile=out/app.js"],
                              "output": "out"})]
        if with_test:
            commands.append(("bash", {"argv": ["bun.exe", "test", "--no-env-file", "--no-install",
                                                 "./calc.test.js"]}))
        at = len(self.requests)
        for i, (tool, args) in enumerate(commands):
            self.responses.append(wire.http(agent.call(f"bun-{i}", tool, args)))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, "--protect", "--sandbox", "--allow-output", "out", "--json",
                                    "-p", "-", stdin=agent.QUESTION)
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests) - at, len(commands) + 1,
                         "a successful build must not trigger a verification follow-up")
        self.assertNotIn(agent.SECRET, out + err)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-2]["text"], agent.FINAL)
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        results = [row for row in rows if row["type"] == "result"]
        self.assertEqual(len(results), len(commands))
        for row in results:
            self.ok(row)
        self.assertTrue((self.out / "app.js").is_file())
        self.assertFalse((self.work / "node_modules").exists())
        kinds = ("session", "before", "after", "before", "after", "final") if with_test else (
            "session", "before", "after", "final")
        records = recovery.Recovery.audit(self, *kinds)
        self.assertIs(records[0]["psec"], True)
        self.assertEqual(records[2]["status"], "observed")
        self.assertIs(records[2]["ok"], True)
        final = records[-1]
        self.assertEqual(final["unconfirmed"], 0)
        self.assertEqual(final["failures"], 0)
        self.assertFalse(final["incomplete"])
        if with_test:
            self.assertEqual(records[4]["status"], "checked")
            self.assertIs(records[4]["ok"], True)
            self.assertEqual(final["checked"], records[4]["after"])
            self.assertIs(final["verified"], True)
            point = json.loads((self.store / "points" / final["checked"]).read_bytes())
            self.assertEqual(point["skipped"], [])
        else:
            self.assertIsNone(final["checked"])
            self.assertIs(final["verified"], False)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_protected_bun_build_is_observed_without_a_verification_followup(self):
        self.protected_bun_run(False)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_protected_bun_test_after_build_checks_production_function(self):
        self.protected_bun_run(True)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_project_build_script_cannot_hide_a_failed_report_behind_an_earlier_pass(self):
        self.protected_bun_fixture()
        scripts = {"scripts": {"build": "echo '1 failed, 2 passed'"}}
        (self.work / "package.json").write_text(json.dumps(scripts), encoding="utf8")
        test = ("bash", {"argv": ["bun.exe", "test", "--no-env-file", "--no-install", "./calc.test.js"]})
        script = ("bash", {"argv": ["bun.exe", "run", "build"]})
        passed, opaque = self.exchange(test, script, dirs=(), review=True)
        self.ok(passed)
        self.ok(opaque)
        self.assertIn("1 failed", opaque["text"])
        rows = recovery.Recovery.audit(self, "session", "before", "after", "before", "after", "review", "final")
        self.assertEqual(rows[2]["status"], "checked")
        self.assertEqual(rows[4]["status"], "unconfirmed")
        self.assertFalse(rows[-1]["verified"])

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN"), "optional local Bun executable")
    def test_failed_build_requires_its_own_retry_and_never_counts_as_test(self):
        self.protected_bun_fixture()
        def build(name):
            return ("bash", {"argv": ["bun.exe", "build", "./" + name, "--outfile=out/retry.js"],
                             "output": "out"})

        # One unsuccessful build and one unrelated successful build still
        # require a follow-up. Repair the missing entry and retry the original.
        missing = build("retry.js")
        steps = [missing, build("main.js"), changes.write("retry.js", "console.log(1)\n"), missing]
        for i, (name, args) in enumerate(steps):
            if i == 2:
                self.responses.append(wire.http(wire.answer("premature")))
            self.responses.append(wire.http(agent.call(f"step-{i}", name, args)))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, _ = wire.Chat.client(self, "--protect", "--sandbox", "--allow-output", "out", "--json",
                                  "-p", "-", stdin=agent.QUESTION)
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 6)
        self.assertNotIn("premature", out)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([r["bad"] for r in rows if r["type"] == "result"], [True, False, False, False])
        pair = ("before", "after")
        entries = recovery.Recovery.audit(self, "session", *pair, *pair, "review", *pair, *pair, "final")
        self.assertEqual(entries[2]["status"], "failed")
        self.assertEqual(entries[4]["status"], "observed")
        self.assertEqual(entries[5]["failures"], 1)
        self.assertEqual(entries[-1]["failures"], 0)
        self.assertEqual(entries[-1]["unconfirmed"], 0)
        self.assertIsNone(entries[-1]["checked"])
        self.assertFalse(entries[-1]["verified"])

    def test_configured_secret_even_below_absent_output_is_protected(self):
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.out / "config" / "secret")
        self.reject("--sandbox", *grants("out"))
        self.assertFalse(self.out.exists())

    def test_secret_below_absent_output_through_profile_junction(self):
        import _winapi
        alias = self.home / "project-alias"
        _winapi.CreateJunction(str(self.work), str(alias))
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(alias / "out" / "config" / "secret")
        self.reject("--sandbox", *grants("out"))
        self.assertFalse(self.out.exists())
        # A sibling reached through the same junction must not deny all output.
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(alias / "other" / "config" / "secret")
        checked, = self.exchange(shell("printf checked"))
        self.ok(checked)
        self.assertFalse(self.out.exists())

    def test_new_conversation_cannot_adopt_previous_nonempty_output(self):
        commands = ["printf one > out/data", "printf two >> out/data", "printf bad >> out/data"]
        for i, command in enumerate(commands):
            self.responses.append(wire.http(agent.call(f"step-{i}", "bash", dict(command=command, output="out"))))
            self.responses.append(wire.http(wire.answer("done")))
        wire.Chat.client(self, "--sandbox", "--allow-output", "out", "--interactive",
                         stdin="/build first\n/build second\n/new\n/build third\n/exit\n")
        self.assertFalse(self.responses)
        self.assertEqual((self.out / "data").read_bytes(), b"onetwo")
        self.assertTrue(self.requests[-1][2]["messages"][-1]["content"].startswith("error:"))

    def test_authorized_directory_is_not_created_by_omitted_output(self):
        checked, = self.exchange(shell("printf checked"))
        self.ok(checked)
        self.assertFalse(self.out.exists())

    def test_write_access_preserves_source_and_secret_boundaries(self):
        self.out.mkdir()
        (self.work / "out-copy").mkdir()
        before = agent.files(self.root)
        row, = self.exchange(shell("""
if IFS= read -r line; then exit 10; fi
test -z "$ZARYA_TEST_SECRET$AWS_SECRET_ACCESS_KEY$ZARYA_URL" || exit 11
cat fixture.txt > out/ok || exit 12
for f in .env .git/hidden.txt settings-42.txt ../outside/hidden.txt; do
    if cat "$f" 2>/dev/null; then exit 13; fi
done
for f in fixture.txt .env .git/hidden.txt settings-42.txt out/../new out-copy/new ../outside/new; do
    if printf lost > "$f"; then exit 14; fi
done
printf isolated
""", output="out"))
        self.ok(row)
        self.assertIn("isolated", row["text"])
        before[(self.out / "ok").relative_to(self.root)] = b"synthetic-input\n"
        self.assertEqual(agent.files(self.root), before)

    def test_failed_child_is_not_retried_and_does_not_leave_write_access(self):
        failed, denied, next_call = self.exchange(
            shell("printf once >> out/log || exit 12; printf diagnostic >&2; exit 23", output="out"),
            shell("printf bad >> out/log"),
            shell("cat out/log", output="out"))
        self.assertIs(failed["bad"], True, failed)
        self.assertEqual(failed["exit"], 23, failed)
        self.assertIn("diagnostic", failed["text"])
        self.assertIs(denied["bad"], True, denied)
        self.ok(next_call)
        self.assertIn("once", next_call["text"])
        self.assertEqual((self.out / "log").read_bytes(), b"once")

    def test_prior_read_is_not_a_license_to_overwrite_an_external_edit(self):
        src = self.work / "fixture.txt"
        changed = b"concurrent edit\n"
        read, checked, write = self.exchange(
            ("read", {"path": "fixture.txt"}),
            shell("cat fixture.txt > out/log", output="out"),
            changes.write("fixture.txt", "lost"), before={1: lambda: src.write_bytes(changed)})
        self.assertIn("synthetic-input", read["text"])
        self.ok(checked)
        self.assertEqual((self.out / "log").read_bytes(), changed)
        self.assertTrue(write["bad"], write)
        self.assertIn("changed", write["text"])
        self.assertEqual(src.read_bytes(), changed)

    def test_writable_suite_cannot_confirm_itself_or_keep_an_earlier_pass(self):
        (self.work / "settings-42.txt").unlink()  # Require a complete source snapshot.
        (self.work / "tests.sh").write_bytes(b"echo '2 tests passed'\n")
        self.out.mkdir()
        initial = agent.files(self.work)
        # Deliberately write no files. Even a stable tree plus a positive
        # summary from this invocation must not count as an independent check.
        original, writable = self.exchange(shell("bash tests.sh"),
                                           shell("bash tests.sh", output="out"), review=True)
        for row in (original, writable):
            self.ok(row)
            self.assertIn("2 tests passed", row["text"])
        self.assertEqual(agent.files(self.work), initial)
        self.store = self.home / "iterations" / recovery.digest(str(self.work.resolve()).lower().encode())
        records = recovery.Recovery.audit(self, "session", "before", "after", "before", "after", "review", "final")
        self.assertIs(records[0]["psec"], True)
        self.assertEqual(records[2]["status"], "checked")
        self.assertEqual(records[4]["status"], "unconfirmed")
        self.assertIs(records[-1]["verified"], False)
        self.assertEqual(records[-1]["unconfirmed"], 1)
        self.assertNotIn("2 tests passed", str(records))

    def test_cli_requires_sandbox_and_rejects_worker_scopes_and_bad_limits(self):
        permit = grants("out")
        for flags in (permit, ["--sandbox", "--allow-write", "fixture.txt", *permit],
                      [*permit, "--sandbox", "--allow-write", "fixture.txt"],
                      ["--sandbox", "--ask-output"],
                      ["--sandbox", *grants("out", "./OUT")],
                      ["--sandbox", *grants(*(f"out{i}" for i in range(9)))]):
            with self.subTest(flags=flags):
                self.reject(*flags)
        names = tuple(f"out{i}" for i in range(8))
        eighth, = self.exchange(shell("printf eight > out7/data", output="out7"), dirs=names)
        self.ok(eighth)
        self.assertEqual((self.work / "out7/data").read_bytes(), b"eight")

    def test_psec_disabled_cannot_fall_back_to_unprotected_writes(self):
        self.env["ZARYA_WALL"] = "0"
        self.out.mkdir()
        self.reject("--sandbox", *grants("out"))

    def test_existing_contents_hidden_names_and_path_aliases_are_not_fresh(self):
        import _winapi
        for name in ("stale", "private", "nested", "linked"):
            (self.work / name).mkdir()
        (self.work / "stale/previous").write_bytes(b"user data")
        (self.work / "private/.env").write_bytes(agent.SECRET.encode())
        (self.work / "nested/empty").mkdir()
        os.link(self.outside / "hidden.txt", self.work / "linked/alias")
        _winapi.CreateJunction(str(self.outside), str(self.work / "junction"))
        for name in ("", ".", "./", "..", "../outside/new", "missing/child", "fixture.txt",
                     "fixture.txt/child", ".git/new", "out:data", "NUL", "out.", "out ", "out~1",
                     "stale", "private", "nested", "linked", "linked/alias", "junction",
                     "junction/new", str(self.work / "absolute")):
            with self.subTest(name=name):
                self.reject("--sandbox", *grants(name))

    def test_unapproved_or_malformed_output_cannot_start_a_process(self):
        self.out.mkdir()
        before = agent.files(self.root)
        forged = shell("printf unexpected-launch", output="out")
        self.denied(self.exchange(forged, dirs=())[0])
        invalid = [None, 3, True, ["out"], {"dir": "out"}, "", "out\0suffix", "OUT", "out1",
                   "../out", "out/child", "out/../out", "fixture.txt", str(self.out)]
        for row in self.exchange(*(shell("printf unexpected-launch", output=arg) for arg in invalid),
                                 ("bash", {"output": "out"}),
                                 shell("printf unexpected-launch", output="out", background=True),
                                 ("bash", dict(argv=["printf.exe", "unexpected-launch"], output="OUT"))):
            self.denied(row)
        self.assertEqual(agent.files(self.root), before)

    def test_invalid_later_output_rejects_entire_batch_before_writes(self):
        self.out.mkdir()
        before = agent.files(self.root)
        first = json.dumps(dict(command="printf unexpected-launch > out/result", output="out"))
        for invalid in ('{"command":":","output":"out","output":"out"}', '{"command":":","output":false}'):
            with self.subTest(arguments=invalid):
                calls = [agent.function(0, "first", "bash", first), agent.function(1, "bad", "bash", invalid)]
                self.responses.append(wire.http(wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE))
                out, _ = wire.Chat.client(self, "--sandbox", "--allow-output", "out", "--json", "-p", "-",
                                          stdin=agent.QUESTION, code=1)
                self.assertFalse(self.responses)
                self.assertFalse(any(json.loads(line)["type"] in ("call", "result") for line in out.splitlines()))
                self.assertEqual(agent.files(self.root), before)

    def test_output_directory_handle_is_held_between_calls(self):
        self.out.mkdir()
        errors = []

        def attempt_rename():
            try:
                self.out.rename(self.work / "moved")
            except OSError as exc:
                errors.append(exc.winerror)

        first, second = self.exchange(shell("printf one > out/data", output="out"),
                                      shell("printf two >> out/data", output="out"), before={1: attempt_rename})
        self.ok(first)
        self.ok(second)
        self.assertEqual(len(errors), 1)
        self.assertEqual((self.out / "data").read_bytes(), b"onetwo")
        self.out.rename(self.work / "moved")  # Handles must be released on exit.

    def test_recheck_links_added_between_calls(self):
        import _winapi
        for name, link in (("hard", os.link), ("junction", _winapi.CreateJunction)):
            with self.subTest(link=name):
                source = self.outside if name == "junction" else self.outside / "hidden.txt"
                dest = self.work / name / "injected"
                first, denied = self.exchange(
                    shell(f"printf ok > {name}/data", output=name),
                    shell(f"printf unexpected-launch > {name}/other", output=name),
                    dirs=(name,), before={1: lambda: link(str(source), str(dest))})
                self.ok(first)
                self.denied(denied)
                self.assertTrue(dest.exists())
                self.assertFalse((dest.parent / "other").exists())
                self.assertIn(agent.SECRET, (self.outside / "hidden.txt").read_text())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Output.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
