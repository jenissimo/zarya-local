# SPDX-License-Identifier: Apache-2.0
"""Run protected commands in a disposable Windows project against a scripted loopback peer.

    Set ZARYA_BASH to a PSEC-capable Git for Windows bin/bash.exe.
    python -B core/test/native_sandbox.py out/native/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_events as events


SANDBOX = ("--sandbox", "--json", "-p", "-")
PLAIN = ("--json", "-p", "-")


class Sandbox(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        # PSEC creates its per-job temporary profile at the OS-managed path.
        # Pointing the child's LOCALAPPDATA at the fake home breaks MSYS /tmp.
        self.env["LOCALAPPDATA"] = os.environ["LOCALAPPDATA"]
        self.system = Path(os.environ["SystemRoot"]) / "System32"
        bash = Path(os.environ.get("ZARYA_BASH", ""))
        self.assertTrue(bash.is_absolute() and bash.is_file(), "set ZARYA_BASH to Git for Windows bash.exe")
        self.tools = bash.parent if bash.parent.parent.name.lower() == "usr" else bash.parent.parent / "usr/bin"
        self.assertTrue((self.tools / "printf.exe").is_file())
        self.env.update(ZARYA_BASH=str(bash), PATH=os.pathsep.join(map(str, [self.tools, self.system])),
                        ZARYA_TEST_SECRET=agent.SECRET, AWS_SECRET_ACCESS_KEY=agent.SECRET)
        (self.work / "fixture.txt").write_bytes(b"synthetic-input\n")

    tearDown = wire.Chat.tearDown

    def commands(self, *steps, flags=SANDBOX):
        replies = [wire.http(agent.call(f"step-{i}", "bash", step)) for i, step in enumerate(steps)]
        at = len(self.requests)
        rows = events.Events.exchange(self, *replies, wire.http(wire.answer(agent.FINAL)), args=flags)
        self.assertEqual([row["type"] for row in rows],
                         ["inference", "answer", "call", "result"] * len(steps) + ["inference", "answer", "end"])
        bodies = [r[2] for r in self.requests[at:]]
        self.assertNotIn(agent.SECRET, str(bodies))
        for body in bodies:
            shells = [t["function"] for t in body["tools"] if t["function"]["name"] == "bash"]
            self.assertEqual(len(shells), int("--sandbox" in flags))
            if shells:
                schema = shells[0]["parameters"]
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(schema["properties"]["argv"]["items"]["type"], "string")
                self.assertIn("command", schema["properties"])
        results = []
        for i, step in enumerate(steps):
            call, result = rows[4 * i + 2:4 * i + 4]
            self.assertEqual(call, dict(type="call", args=step, name="bash", id=f"step-{i}"))
            self.assertIsNone(result["running"])
            last = bodies[i + 1]["messages"][-1]
            self.assertEqual(last, {"role": "tool", "tool_call_id": call["id"], "content": result["text"]})
            results.append(result)
        return results

    def test_default_denies_forged_calls(self):
        for flags in (PLAIN, ("--read-only", *PLAIN)):
            with self.subTest(flags=flags):
                result, = self.commands({"command": "printf should-never-run"}, flags=flags)
                self.assertIs(result["bad"], True)
                self.assertIsNone(result["exit"])
                self.assertNotIn("should-never-run", result["text"])

    def test_conflicting_modes_fail_before_request(self):
        for option in ("--read-only", "--private", "--incognito", "--chat"):
            for flags in (("--sandbox", option), (option, "--sandbox")):
                with self.subTest(flags=flags):
                    out, _ = wire.Chat.client(self, *flags, "-p", "-", stdin=agent.QUESTION, code=1)
                    self.assertFalse(out)
                    self.assertFalse(self.requests)

    def test_no_fallback_on_failed_probe(self):
        for overrides in ({"ZARYA_WALL": "0"}, {"ZARYA_BASH": str(self.root / "absent.exe")}):
            with self.subTest(overrides=overrides):
                before = agent.files(self.root)
                env = self.env
                try:
                    self.env = {**env, **overrides}
                    out, err = wire.Chat.client(self, *SANDBOX, stdin=agent.QUESTION, code=1)
                finally:
                    self.env = env
                self.assertFalse(self.requests)
                self.assertIn("PSEC", err)
                self.assertNotIn(agent.SECRET, out + err)
                self.assertEqual(agent.files(self.root), before)

    def test_shell_io_stdin_and_filtered_environment(self):
        ok, failed = self.commands(
            {"command": "if IFS= read -r input; then exit 11; fi; "
                        'test -z "$ZARYA_TEST_SECRET$AWS_SECRET_ACCESS_KEY$ZARYA_URL" || exit 12; '
                        "/usr/bin/cat fixture.txt && printf 'готово' >&2"},
            {"command": "printf 'diagnostic' >&2; exit 23"})
        self.assertIs(ok["bad"], False, ok)
        self.assertEqual(ok["exit"], 0)
        self.assertIn("synthetic-input", ok["text"])
        self.assertIn("готово", ok["text"])
        self.assertIs(failed["bad"], True)
        self.assertEqual(failed["exit"], 23, failed)
        self.assertIn("diagnostic", failed["text"])

    def test_shell_start_ack_and_command_variable_are_private(self):
        self.env["ZARYA_COMMAND"] = agent.SECRET
        script = r"""if [[ -v ZARYA_COMMAND ]]; then exit 31; fi
/usr/bin/bash --noprofile --norc -c '[[ ! -v ZARYA_COMMAND ]]' || exit 32
printf '%s\n' 'Ж "$HOME" C:\work dir; &&'
printf '%s' "don't expand \$HOME or \"quotes\""
"""
        empty, quoted = self.commands({"command": ":"}, {"command": script})
        for row in (empty, quoted):
            self.assertIs(row["bad"], False, row)
            self.assertEqual(row["exit"], 0)
        self.assertEqual(empty["text"], "(no output)")
        self.assertEqual(quoted["text"], 'Ж "$HOME" C:\\work dir; &&\ndon\'t expand $HOME or "quotes"')

    def test_shell_removes_only_its_ack_and_direct_argv_keeps_leading_nul(self):
        # The NULs here belong to the program, even when the first one
        # shares a pipe read with the launcher's own acknowledgement.
        shell, direct = self.commands(
            {"command": r"printf '\000%s\000B' 'Ж'"},
            {"argv": [str(self.tools / "printf.exe"), r"\000%s\000B", "Ж"]})
        for row in (shell, direct):
            self.assertIs(row["bad"], False, row)
            self.assertEqual(row["exit"], 0)
            self.assertEqual(row["text"], "\x00Ж\x00B")

    def test_process_hints_preserve_exit_and_do_not_retry(self):
        denied, success, network, local, remote = self.commands(
            {"command": "printf 'EPERM: open'; exit 3"},
            {"command": "printf 'EPERM: open'"},
            {"command": "printf 'Could not resolve host: example.invalid'; exit 6"},
            {"command": "printf 'Failed to connect to localhost:8212'; exit 7"},
            {"command": "printf 'HTTP 403\\nPermission denied'; exit 13"})
        self.assertEqual(len(self.requests), 6)
        self.assertEqual([r["exit"] for r in (denied, success, network, local, remote)], [3, 0, 6, 7, 13])
        self.assertEqual([r["bad"] for r in (denied, success, network, local, remote)],
                         [True, False, True, True, True])
        self.assertIn("EPERM: open\n[PSEC]", denied["text"])
        self.assertIn("[PSEC]", network["text"])
        self.assertEqual(success["text"], "EPERM: open")
        for other in (local, remote):
            self.assertNotIn("[PSEC]", other["text"])

    def test_argv_preserves_words_and_does_not_invoke_a_shell(self):
        words = ["", "a b", 'one"two', "$HOME", "x && y"]
        literal, found = self.commands(
            {"argv": [str(self.tools / "printf.exe"), "<%s>", *words]},
            {"argv": ["where.exe", "/Q", "fixture.txt"]})
        for row in (literal, found):
            self.assertIs(row["bad"], False, row)
            self.assertEqual(row["exit"], 0)
        self.assertIn("".join(f"<{v}>" for v in words), literal["text"])

    def test_hidden_and_external_reads_are_denied(self):
        # A successful positive control proves the command actually ran.
        result, = self.commands({"command": "/usr/bin/cat fixture.txt || exit 10; "
                                "for f in .env .git/hidden.txt settings-42.txt ../outside/hidden.txt; do "
                                "if /usr/bin/cat \"$f\" 2>/dev/null; then exit 11; fi; done; printf blocked"})
        self.assertIs(result["bad"], False, result)
        self.assertEqual(result["exit"], 0)
        self.assertIn("synthetic-input", result["text"])
        self.assertIn("blocked", result["text"])

    def test_argv_keeps_the_same_read_boundary(self):
        cat = str(self.tools / "cat.exe")
        public, secret, sibling = self.commands(
            {"argv": [cat, "fixture.txt"]}, {"argv": [cat, ".env"]},
            {"argv": [cat, str(self.outside / "hidden.txt")]})
        self.assertIs(public["bad"], False, public)
        self.assertIn("synthetic-input", public["text"])
        for row in (secret, sibling):
            self.assertIs(row["bad"], True, row)

    def test_process_cannot_change_project_or_sibling(self):
        for row in self.commands({"command": "printf changed > fixture.txt"},
                                 {"command": "printf changed > new.txt"},
                                 {"command": "printf changed > ../outside/new.txt"}):
            self.assertIs(row["bad"], True, row)
        self.assertEqual((self.work / "fixture.txt").read_bytes(), b"synthetic-input\n")
        self.assertFalse((self.work / "new.txt").exists())
        self.assertFalse((self.outside / "new.txt").exists())

    def test_nested_input_links_and_artifacts(self):
        import _winapi
        nested = self.work / "src"
        nested.mkdir()
        (nested / "regular").write_bytes(b"nested-input")
        (nested / "extra.dll").write_text(agent.SECRET)
        (nested / "target").mkdir()
        (nested / "target/private.txt").write_text(agent.SECRET)
        os.link(self.outside / "hidden.txt", nested / "link.txt")
        _winapi.CreateJunction(str(self.outside), str(nested / "junction"))
        row, = self.commands({"command": "cat src/regular || exit 18; "
                              "for f in src/link.txt src/junction/hidden.txt src/extra.dll src/target/private.txt; "
                              'do if cat "$f" 2>/dev/null; then exit 19; fi; done; printf isolated'})
        self.assertFalse(row["bad"], row)
        self.assertIn("nested-input", row["text"])
        self.assertIn("isolated", row["text"])

    def test_grants_follow_directory_handles_across_enumeration_batches(self):
        # More than 64 KiB of FILE_FULL_DIR_INFO. Interleave excluded files
        # with folders so losing the name/handle pairing breaks traversal.
        for index in range(320):
            leaf = f"{index:03d}-" + "x" * 74
            if index in (0, 159, 319):
                folder = self.work / leaf
                folder.mkdir()
                (folder / "data").write_text(f"input-{index}", encoding="utf8")
            else:
                (self.work / (leaf + ".dll")).write_text(agent.SECRET, encoding="utf8")
        files = [f"{i:03d}-" + "x" * 74 + "/data" for i in (0, 159, 319)]
        row, = self.commands({"command": "cat " + " ".join(files)})
        self.assertFalse(row["bad"], row)
        self.assertIn("input-0input-159input-319", row["text"])

    def test_command_scratch_is_disposable_between_calls(self):
        first, second = self.commands(
            {"command": "printf scratch >/tmp/check-local && cat /tmp/check-local"},
            {"command": "test ! -e /tmp/check-local && printf cleared"})
        self.assertFalse(first["bad"], first)
        self.assertIn("scratch", first["text"])
        self.assertFalse(second["bad"], second)
        self.assertIn("cleared", second["text"])

    def test_source_list_is_refreshed_after_a_file_tool(self):
        self.responses.extend([
            wire.http(agent.call("write-1", "write", {"path": "new.txt", "content": "from-tool"})),
            wire.http(agent.call("check-2", "bash", {"command": "cat new.txt"})),
            wire.http(wire.answer(agent.FINAL))])
        before = agent.files(self.root)
        out, _ = wire.Chat.client(self, *SANDBOX, stdin=agent.QUESTION)
        rows = [json.loads(line) for line in out.splitlines()]
        results = [r for r in rows if r["type"] == "result"]
        self.assertEqual([r["bad"] for r in results], [False, False])
        self.assertIn("from-tool", results[1]["text"])
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        before[(self.work / "new.txt").relative_to(self.root)] = b"from-tool"
        self.assertEqual(agent.files(self.root), before)

    def test_direct_path_does_not_trust_the_project(self):
        (self.work / "dummy.exe").write_bytes(b"not a program")
        self.env["PATH"] = str(self.work) + os.pathsep + self.env["PATH"]
        for row in self.commands({"argv": ["dummy.exe"]}, {"argv": [str(self.work / "dummy.exe")]}):
            self.assertTrue(row["bad"], row)
            self.assertIsNone(row["exit"])
            self.assertIn("trusted path", row["text"])

    def test_invalid_calls_never_reach_a_process(self):
        argv = [str(self.tools / "printf.exe"), "forbidden"]
        for row in self.commands(
                {"command": "printf forbidden", "argv": argv},
                {"argv": []}, {"argv": [*argv, 2]}, {"argv": [*argv, "\0suffix"]},
                {"argv": [str(self.system / "cmd.exe"), "/c", "echo forbidden"]},
                {"command": "printf forbidden", "unexpected": True},
                {"command": "printf forbidden", "timeout": -1}):
            self.assertIs(row["bad"], True, row)
            self.assertIsNone(row["exit"])
            self.assertNotIn("forbidden", row["text"])

    def test_invalid_batch_stops_before_first_call(self):
        calls = [agent.function(0, "first", "bash", json.dumps({"command": "printf harmless"})),
                 agent.function(1, "invalid", "bash", json.dumps({"argv": ["where.exe", 5]}))]
        body = wire.event({"tool_calls": calls}) + agent.TOOL_END + wire.DONE
        rows = events.Events.exchange(self, wire.http(body), code=1, args=SANDBOX)
        self.assertFalse(any(row["type"] in ("call", "result") for row in rows))

    def test_full_pipe_is_drained_while_child_runs(self):
        row, = self.commands({"command": "printf '%262144s' x; printf END-OF-OUTPUT >&2", "timeout": 4})
        self.assertIs(row["bad"], False, str(row)[-400:])
        self.assertEqual(row["exit"], 0)
        self.assertIn("END-OF-OUTPUT", row["text"])
        self.assertLess(len(row["text"].encode()), 65536)

    def test_timeout_stops_descendants(self):
        import _winapi
        import ctypes
        witness = self.work / "witness.txt"
        witness.write_bytes(b"held by the background process\n")
        # The descendant writes a marker after opening the file. As long as it
        # lives, a new handle denying shared read access must fail on Windows.
        row, next_row = self.commands(
            {"command": "(printf child-started; /usr/bin/sleep 20; printf too-late) < witness.txt & wait",
             "timeout": 0.85},
            {"command": "printf after-timeout"})
        self.assertIs(row["bad"], True)
        self.assertIsNone(row["exit"])
        self.assertIn("timeout", row["text"].lower())
        self.assertIn("child-started", row["text"])
        self.assertNotIn("too-late", row["text"])
        self.assertIs(next_row["bad"], False, next_row)
        self.assertIn("after-timeout", next_row["text"])
        # Python 3.11.0's _winapi.CreateFile loses the Cyrillic project name.
        open_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
        open_file.restype = ctypes.c_void_p
        open_file.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                              ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
        handle = open_file(str(witness), _winapi.GENERIC_READ, 0, None, _winapi.OPEN_EXISTING, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        _winapi.CloseHandle(handle)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Sandbox.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
