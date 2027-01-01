# SPDX-License-Identifier: Apache-2.0
"""Contract tests for Windows external project access parity.

    python -B -X utf8 core/test/native_access_parity.py path/to/zarya.exe

Tests use temporary sibling directories and a scripted loopback model.
Existing assignments, worker isolation and recovery apply independently.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_terminal as tty


class AccessParity(unittest.TestCase):
    setUp = agent.NativeAgent.setUp
    tearDown = agent.NativeAgent.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def start(self, *flags):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*flags)
        self.expect(app, "in memory")
        self.expect(app, "›")
        return app

    def reply_tool(self, key, name, args, answer):
        self.responses.extend([wire.http(agent.call(key, name, args)), wire.http(wire.answer(answer))])

    def tool_result(self, request, key):
        rows = [m.get("content", "") for m in request["messages"]
                if m.get("role") == "tool" and m.get("tool_call_id") == key]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def extra_number(self, screen, folder):
        # Number is read from the actual menu, because output-grant numbers
        # already exist and must not silently change meaning.
        for line in screen.splitlines():
            if str(folder).casefold() in line.casefold():
                match = re.match(r"\s*(\d+)\s", line)
                if match:
                    return int(match.group(1))
        return None

    def test_cli_allow_grants_one_existing_external_root_to_native_write(self):
        target = self.outside / "allowed-new.txt"
        name, args = changes.write(str(target), "allowed fixture")
        self.reply_tool("allowed", name, args, "Allowed task finished")
        out, _ = wire.Chat.client(self, "--allow", str(self.outside), "--no-session", "-p", "-", stdin="create fixture")
        self.assertIn("Allowed task finished", out)
        self.assertEqual(len(self.requests), 2)
        self.assertFalse(self.tool_result(self.requests[1][2], "allowed").lower().startswith("error"))
        self.assertEqual(target.read_text(encoding="utf-8"), "allowed fixture")
        self.assertFalse(self.responses)

    def test_external_write_without_grant_stays_denied(self):
        target = self.outside / "without-grant.txt"
        self.reply_tool("no-grant", *changes.write(str(target), "must not appear"), "Denied task finished")
        wire.Chat.client(self, "--no-session", "-p", "-", stdin="attempt external write")
        self.assertEqual(len(self.requests), 2)
        result = self.tool_result(self.requests[1][2], "no-grant")
        self.assertTrue(result.lower().startswith("error"), result)
        self.assertFalse(target.exists())

    def test_operator_grant_and_revoke_apply_to_later_tools_without_model_grant(self):
        first = self.outside / "granted.txt"
        second = self.outside / "after-revoke.txt"
        self.reply_tool("first", *changes.write(str(first), "first"), "First access task done")
        self.reply_tool("second", *changes.write(str(second), "second"), "Second access task done")
        app = self.start()
        app.key('/access "' + str(self.outside) + '"\r')
        self.expect(app, lambda screen: self.extra_number(screen, self.outside) is not None)
        number = self.extra_number(app.screen(), self.outside)
        self.assertGreaterEqual(number, 101, "folder numbers must not collide with output grants")
        self.assertEqual(self.requests, [], "/access is local operator input")
        app.key("/build Make one external fixture\r")
        self.expect(app, "First access task done")
        self.assertEqual(first.read_text(encoding="utf-8"), "first")
        revoke = "/access -" + str(number)
        app.key(revoke + "\r")
        self.expect(app, lambda screen: revoke in screen and "›" in screen.rsplit(revoke, 1)[-1])
        self.assertIsNone(self.extra_number(app.screen().rsplit(revoke, 1)[-1], self.outside))
        app.key("/build Try the revoked directory\r")
        self.expect(app, "Second access task done")
        self.assertTrue(self.tool_result(self.requests[-1][2], "second").lower().startswith("error"))
        self.assertFalse(second.exists())
        self.finish(app)
        self.assertIn(json.dumps(str(self.outside), ensure_ascii=False),
                      self.requests[0][2]["messages"][0]["content"])
        self.assertNotIn(str(self.outside).replace("\\", "\\\\"), self.requests[-1][2]["messages"][0]["content"])

    def test_a_resumed_session_cannot_recreate_grants_from_history(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        target = self.outside / "resume.txt"
        self.reply_tool("first", *changes.write(str(target), "external fixture"), "Wrote it")
        wire.Chat.client(self, "--allow", "../outside", "-p", "first task")
        self.assertEqual(target.read_bytes(), b"external fixture")
        self.reply_tool("second", "read", {"path": str(target)}, "No permission")
        wire.Chat.client(self, "--continue", "-p", "second task")
        self.assertEqual(len(self.requests), 4)
        self.assertNotIn("additional folders", self.requests[2][2]["messages"][0]["content"])
        self.assertTrue(self.tool_result(self.requests[-1][2], "second").startswith("error:"))

    def test_private_chat_and_subagent_do_not_inherit_the_leads_grant(self):
        target = self.outside / "lead-only.txt"
        replies = [wire.answer("PRIVATE-DONE"),
                   agent.call("delegate", "subagent", {"agent": "worker", "task": "Make the fixture"}),
                   agent.call("child", *changes.write(str(target), "worker")),
                   wire.answer("WORKER-REPORT"),
                   agent.call("lead", *changes.write(str(target), "lead")),
                   wire.answer("LEAD-DONE")]
        self.responses.extend(wire.http(reply) for reply in replies)
        out, err = wire.Chat.client(self, "--interactive", "--allow", str(self.outside),
                                    stdin="/private\nprivate input\n/back\n/build test\n/exit\n")
        self.assertEqual(len(self.requests), 6, (out, err))
        req = [r[2] for r in self.requests]
        self.assertFalse(req[0].get("tools"))
        folder = json.dumps(str(self.outside), ensure_ascii=False)
        self.assertNotIn(folder, req[0]["messages"][0]["content"])
        self.assertIn(folder, req[1]["messages"][0]["content"])
        self.assertNotIn(folder, req[2]["messages"][0]["content"])
        self.assertTrue(self.tool_result(req[3], "child").startswith("error:"))
        self.assertNotIn("private input", str(req[1:]))
        self.assertEqual(target.read_bytes(), b"lead")

    def test_external_files_do_not_accept_a_trailing_separator(self):
        target = self.outside / "leaf.txt"
        target.write_bytes(b"once")
        results = self.run_sequence([
            ("read", {"path": str(target) + "\\"}),
            changes.edit(str(target) + "/", ("once", "twice")),
            changes.write(str(target), "hidden read"),
        ], "--allow", str(self.outside) + "\\")
        self.assertTrue(all(text.startswith("error:") for text in results), results)
        self.assertEqual(target.read_bytes(), b"once")

    def test_folder_grants_cannot_be_loaded_from_redirected_chat_input(self):
        path = self.outside / "input-only.txt"
        self.reply_tool("unauthorized", *changes.write(str(path), "unexpected"), "Denied")
        wire.Chat.client(self, "--interactive", stdin='/access "' + str(self.outside) + '"\n/build try\n/exit\n')
        self.assertTrue(self.tool_result(self.requests[-1][2], "unauthorized").startswith("error:"))
        self.assertFalse(path.exists())

    def test_root_junction_and_duplicate_or_overlapping_grants_are_refused(self):
        import _winapi
        alias = self.root / "alias"
        _winapi.CreateJunction(str(self.outside), str(alias))
        sub = self.outside / "child"
        sub.mkdir()
        for flags in [(alias,), (self.outside, self.outside), (sub, self.outside), (self.outside, sub)]:
            with self.subTest(flags=flags):
                args = [item for folder in flags for item in ("--allow", str(folder))]
                wire.Chat.client(self, *args, "--no-session", "-p", "invalid", code=1)
                self.assertEqual(self.requests, [])

    def test_grant_pins_root_until_revoked_and_releases_it_immediately(self):
        app = self.start()
        app.key("/access ../outside\r")
        self.expect(app, "101  " + str(self.outside))
        renamed = self.root / "relocated"
        with self.assertRaises(OSError):
            self.outside.rename(renamed)
        app.key("/access -101\r")
        self.expect(app, lambda screen: "/access -101" in screen and "›" in screen.rsplit("/access -101", 1)[-1])
        self.outside.rename(renamed)
        self.assertTrue((renamed / "hidden.txt").exists())
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_grants_cannot_include_state_project_parent_or_missing_directory(self):
        for directory in (self.home, self.work.parent, self.root / "does-not-exist"):
            with self.subTest(path=str(directory)):
                before = len(self.requests)
                wire.Chat.client(self, "--allow", str(directory), "--no-session", "-p", "-",
                                 stdin="fixture task", code=1)
                self.assertEqual(len(self.requests), before)

    def test_granted_root_cannot_follow_junction_or_hardlink_into_state(self):
        import _winapi
        target = self.home / "protected-credential.txt"
        target.write_text("original secret", encoding="utf-8")
        alias = self.outside / "state-link"
        _winapi.CreateJunction(str(self.home), str(alias))
        hard = self.outside / "hardlink.txt"
        os.link(target, hard)
        for i, path in enumerate((alias / target.name, hard)):
            with self.subTest(path=str(path)):
                key = "blocked-" + str(i)
                before = len(self.requests)
                self.reply_tool(key, "read", {"path": str(path)}, "Protected input rejected " + str(i))
                wire.Chat.client(self, "--allow", str(self.outside), "--no-session", "-p", "-", stdin="inspect fixture")
                self.assertEqual(len(self.requests), before + 2)
                result = self.tool_result(self.requests[-1][2], key)
                self.assertTrue(result.lower().startswith("error"), result)
                self.assertNotIn("original secret", result)
                self.assertEqual(target.read_text(encoding="utf-8"), "original secret")

    def test_read_only_or_file_assignment_cannot_be_widened_by_allow(self):
        # Rejecting conflicting flags at startup is also acceptable. If the
        # request is accepted, it must not gain an external write capability.
        for i, restrictive in enumerate((("--read-only",), ("--allow-write", self.file))):
            with self.subTest(restrictive=restrictive):
                target = self.outside / f"forbidden-{i}.txt"
                key = "restricted-" + str(i)
                self.reply_tool(key, *changes.write(str(target), "must not appear"), "Restricted task finished")
                before = len(self.requests)
                done = subprocess.run([str(self.exe), "--no-session", "--allow", str(self.outside),
                                       *restrictive, "-p", "-"], cwd=self.work, env=self.env,
                                      input=b"fixture task", capture_output=True, timeout=15)
                self.assertIn(done.returncode, (0, 1), done.stderr)
                self.assertFalse(target.exists())
                observed = self.requests[before:]
                if observed:
                    first = observed[0][2]
                    names = {t["function"]["name"] for t in first.get("tools", [])}
                    if "--read-only" in restrictive:
                        self.assertNotIn("write", names)
                    if len(observed) > 1:
                        self.assertTrue(self.tool_result(observed[-1][2], key).lower().startswith("error"))
                self.responses.clear()

    def run_sequence(self, calls, *flags, before=None):
        """Every call receives a separate model turn; callbacks run after prior results."""
        self.assertFalse(self.responses)
        self.responses = changes.Replies()
        start = len(self.requests)
        for index, (name, args) in enumerate(calls):
            response = wire.http(agent.call("step-" + str(index), name, args))
            if before and index in before:
                def send(action=before[index], body=response):
                    action()
                    return body
                self.responses.append(send)
            else:
                self.responses.append(response)
        self.responses.append(wire.http(wire.answer("EXTERNAL-SEQUENCE-DONE")))
        out, err = wire.Chat.client(self, *flags, "--no-session", "-p", "-", stdin="inspect external fixture")
        self.assertIn("EXTERNAL-SEQUENCE-DONE", out, err)
        self.assertFalse(self.responses)
        requests = [item[2] for item in self.requests[start:]]
        self.assertEqual(len(requests), len(calls) + 1)
        return [self.tool_result(requests[i + 1], "step-" + str(i)) for i in range(len(calls))]

    def test_absolute_external_inspection_search_and_edit(self):
        folder = self.outside / "docs"
        folder.mkdir()
        target = folder / "report.txt"
        target.write_bytes(b"alpha\nneedle external\nlast\n")
        (folder / "other.md").write_bytes(b"other content\n")
        calls = [
            ("read", {"path": str(target)}),
            ("ls", {"path": str(folder)}),
            ("find", {"path": str(self.outside), "pattern": "*.txt"}),
            ("grep", {"path": str(self.outside), "pattern": "needle"}),
            changes.edit(str(target), ("needle external", "needle revised")),
            ("read", {"path": str(target)}),
        ]
        read, listing, found, grep, edit, reread = self.run_sequence(calls, "--allow", str(self.outside))
        for text in (read, listing, found, grep, edit, reread):
            self.assertFalse(text.lower().startswith("error"), text)
        self.assertIn("needle external", read)
        self.assertIn("report.txt", listing)
        self.assertIn("report.txt", found)
        self.assertIn("needle external", grep)
        self.assertIn("needle revised", reread)
        self.assertEqual(target.read_bytes(), b"alpha\nneedle revised\nlast\n")
        self.assertEqual((folder / "other.md").read_bytes(), b"other content\n")

    def test_interactive_grant_enables_absolute_read_and_edit(self):
        target = self.outside / "interactive.txt"
        target.write_text("before external", encoding="utf-8")
        self.responses.extend([
            wire.http(agent.call("interactive-read", "read", {"path": str(target)})),
            wire.http(agent.call("interactive-edit", *changes.edit(str(target), ("before", "after")))),
            wire.http(wire.answer("INTERACTIVE-EXTERNAL-DONE")),
        ])
        app = self.start()
        app.key('/access "' + str(self.outside) + '"\r')
        self.expect(app, lambda screen: self.extra_number(screen, self.outside) is not None)
        self.assertEqual(self.requests, [])
        app.key("/build inspect and edit the granted fixture\r")
        self.expect(app, "INTERACTIVE-EXTERNAL-DONE")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 3)
        self.assertIn("before external", self.tool_result(self.requests[1][2], "interactive-read"))
        edit = self.tool_result(self.requests[2][2], "interactive-edit")
        self.assertFalse(edit.lower().startswith("error"), edit)
        self.assertEqual(target.read_text(encoding="utf-8"), "after external")
        self.finish(app)

    def test_full_read_is_bound_to_exact_external_root(self):
        second = self.root / "second-external"
        second.mkdir()
        first_file, second_file = self.outside / "same.txt", second / "same.txt"
        first_file.write_bytes(b"same original")
        second_file.write_bytes(b"same original")
        results = self.run_sequence([
            ("read", {"path": str(first_file)}),
            changes.write(str(second_file), "must not replace unread second"),
            changes.write(str(first_file), "first updated"),
            ("read", {"path": str(second_file)}),
            changes.write(str(second_file), "second updated"),
        ], "--allow", str(self.outside), "--allow", str(second))
        self.assertEqual(results[0], "same original")
        self.assertTrue(results[1].lower().startswith("error"), results[1])
        self.assertFalse(results[2].lower().startswith("error"), results[2])
        self.assertEqual(results[3], "same original")
        self.assertFalse(results[4].lower().startswith("error"), results[4])
        self.assertEqual(first_file.read_bytes(), b"first updated")
        self.assertEqual(second_file.read_bytes(), b"second updated")

    def test_external_edit_refuses_stale_read_after_concurrent_change(self):
        target = self.outside / "stale.txt"
        target.write_bytes(b"original line\n")
        newer = b"original line\nconcurrent change\n"
        results = self.run_sequence([
            ("read", {"path": str(target)}),
            changes.edit(str(target), ("original", "discarded")),
        ], "--allow", str(self.outside), before={1: lambda: target.write_bytes(newer)})
        self.assertIn("original line", results[0])
        self.assertTrue(results[1].lower().startswith("error"), results[1])
        self.assertEqual(target.read_bytes(), newer)

    def test_lua_profile_and_ancestor_cannot_be_granted(self):
        parent = self.root / "lua-profiles"
        profile = parent / "profile"
        profile.mkdir(parents=True)
        source = profile / "profile.lua"
        source.write_text("zarya.tool {name='fixture', description='fixture', args={}, run=function() return 'ok' end}\n",
                          encoding="utf-8")
        self.env["ZARYA_LUA"] = str(profile)
        self.responses.append(wire.http(wire.answer("PROFILE-CONTROL-OK")))
        out, _ = wire.Chat.client(self, "--allow", str(self.outside), "--no-session", "-p", "-",
                                  stdin="safe unrelated grant")
        self.assertIn("PROFILE-CONTROL-OK", out)
        self.assertFalse(self.responses)
        for forbidden in (profile, parent):
            with self.subTest(path=str(forbidden)):
                before = len(self.requests)
                wire.Chat.client(self, "--allow", str(forbidden), "--no-session", "-p", "-",
                                 stdin="do not disclose the profile", code=1)
                self.assertEqual(len(self.requests), before)
                self.assertTrue(source.exists())

    def test_allow_root_prefix_does_not_grant_its_sibling(self):
        sibling = self.root / (self.outside.name + "-other")
        sibling.mkdir()
        target = sibling / "visible.txt"
        target.write_bytes(b"outside granted boundary")
        missing = sibling / "new.txt"
        results = self.run_sequence([
            ("read", {"path": str(target)}),
            changes.write(str(missing), "must not appear"),
        ], "--allow", str(self.outside))
        self.assertTrue(all(item.lower().startswith("error") for item in results), results)
        self.assertNotIn("outside granted boundary", str(results))
        self.assertFalse(missing.exists())
        self.assertEqual(target.read_bytes(), b"outside granted boundary")

    def test_protect_allows_external_read_but_denies_unsnapshotted_write(self):
        target = self.outside / "untracked.txt"
        target.write_bytes(b"external original\n")
        results = self.run_sequence([
            ("read", {"path": str(target)}),
            changes.write(str(target), "must not be published"),
            changes.edit(str(target), ("external", "changed")),
        ], "--protect", "--allow", str(self.outside))
        self.assertEqual(results[0], "external original\n")
        self.assertTrue(results[1].lower().startswith("error"), results[1])
        self.assertTrue(results[2].lower().startswith("error"), results[2])
        self.assertEqual(target.read_bytes(), b"external original\n")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    AccessParity.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
