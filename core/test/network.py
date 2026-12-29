# SPDX-License-Identifier: Apache-2.0
"""Offline Windows permission tests. The host rejects .invalid before DNS."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import console


ONCE, SESSION, PROJECT = "2", "3", "4"
DENIED = "Network access denied"
# Only an authorized request can reach this local check. No test connects
# to a remote host, installs a certificate, or changes system proxy settings.
AUTHORIZED = "Reserved .invalid domain"


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class NetworkPermissions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="zarya-network-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "Documents").mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
        self.env.update({k: str(self.root) for k in ("USERPROFILE", "HOME", "TMP", "TEMP", "TMPDIR")})
        self.env.update(ZARYA_HOME=str(self.root / "state"), ZARYA_LANG="en", ZARYA_FX="calm")
        self.turns = {}
        factory = console.ThreadingHTTPServer

        def server(*args):
            instance = factory(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(console, "ThreadingHTTPServer", server):
            def answer(n, _):
                turn = self.turns.get(n, ("content", "Unexpected turn."))
                return turn if isinstance(turn, list) else [turn]
            self.env["ZARYA_URL"], self.requests = console.serve(answer)
        self.app = None
        self.addCleanup(self.close)

    def launch(self, project="project", *flags):
        if self.app is not None:
            self.app.key("/exit\r")
            self.assertTrue(self.app.ended(10000), self.app.screen())
            self.close()
        self.cwd = self.root / project
        self.cwd.mkdir(exist_ok=True)
        with patch.dict(os.environ, self.env, clear=True):
            self.app = console.Zarya(cols=140, rows=36, cwd=self.cwd, args=flags)
        self.app.ready()

    def close(self):
        if self.app is not None:
            if self.app.alive():
                self.app.close()
                self.app.ended()
            self.app.shut()
            self.app = None

    def see(self, *words):
        self.assertTrue(self.app.until(lambda s: all(w in s for w in words), 10), self.app.screen())

    def request(self, host, choice=None, *, path=None, check_enter=False):
        number = len(self.requests) + 1
        reason = f"Read fixture {number}"
        done = f"Finished fixture {number}."
        url = f"https://{host}/docs/{number}"
        args = {"url": url, "why": reason}
        if path:
            args["path"] = path
        self.turns[number] = ("tool", "fetch", args)
        self.turns[number + 1] = ("content", done)
        mode = "/build " if path else ""
        self.app.key(f"{mode}Check fixture {number}.\r")
        if choice is not None:
            self.see(f"Allow HTTPS downloads from {host}?", f"GET {url}", reason, "Deny", "Allow once",
                     "Allow for this session", "Always allow for this project")
            if path:
                self.see(f"Save new file: {path}")
            self.assertEqual(len(self.requests), number)
            # The UI intentionally ignores keys typed before the complete
            # permission prompt has been on screen for a short time.
            time.sleep(.65)
            if check_enter:
                self.app.key("\r")
                self.assertFalse(self.app.until(lambda s: "Allow once" not in s, .65), self.app.screen())
                self.assertEqual(len(self.requests), number)
            self.app.key(choice)
        if choice == "\x1b":
            self.assertTrue(self.app.until(lambda s: "STOPPED" in s or done in s), self.app.screen())
            if "STOPPED" in self.app.screen():
                self.assertEqual(len(self.requests), number)
                return
        self.see("DONE", done)
        self.assertEqual(len(self.requests), number + 1)
        result = next(m["content"] for m in reversed(self.requests[-1]["messages"]) if m["role"] == "tool")
        expected = DENIED if choice in ("1", "\x1b") else AUTHORIZED
        self.assertIn(expected, result)
        if path:
            self.assertFalse((self.cwd / path).exists())

    def test_no_default_and_only_one_request(self):
        self.launch("project", "--protect")
        self.request("foo.invalid", ONCE, path="demo archive.zip", check_enter=True)
        self.request("foo.invalid", "1", path="demo archive.zip")
        self.request("bar.invalid", "\x1b")

    def test_session_is_exact_host_and_ends_on_new(self):
        self.launch()
        self.request("foo.invalid", SESSION)
        self.request("foo.invalid")
        self.request("sub.foo.invalid", "1")
        self.app.key("/new\r")
        self.assertTrue(self.app.until(lambda s: "Finished fixture" not in s), self.app.screen())
        self.request("foo.invalid", "1")

    def test_one_task_group_across_calls_then_expires(self):
        self.launch()
        self.turns[1] = ("tool", "fetch", dict(url="https://one.invalid/a", why="Read docs",
                                              related_hosts=["two.invalid", "cdn.invalid"]))
        for i, host in enumerate(("one.invalid", "two.invalid", "cdn.invalid"), 2):
            self.turns[i] = ("tool", "fetch", dict(url=f"https://{host}/{i}", why="Read the next page"))
        self.turns[5] = ("content", "Finished the group.")
        self.app.key("Read a set of documents.\r")
        self.see("Allow this host for this task", "Allow all 3 hosts for this task",
                 "cdn.invalid, one.invalid, two.invalid")
        self.assertEqual(len(self.requests), 1)
        self.app.resize(28, 9)
        self.see("Resize window")
        time.sleep(.65)
        self.app.key("6")
        self.assertFalse(self.app.until(lambda s: "Resize window" not in s, .25), self.app.screen())
        self.app.resize(140, 36)
        self.see("cdn.invalid, one.invalid, two.invalid")
        self.assertEqual(len(self.requests), 1)
        time.sleep(.7)
        self.app.key("6")
        self.see("Finished the group.", "DONE")
        self.assertEqual(len(self.requests), 5)
        results = [m["content"] for m in self.requests[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(results), 4)
        self.assertTrue(all(AUTHORIZED in r for r in results))
        self.assertFalse(list((self.root / "state/network").glob("*.json")))
        self.request("two.invalid", "1")

    def test_operator_host_list_and_selective_revocation(self):
        self.launch()
        self.request("one.invalid", PROJECT)
        self.request("keep.invalid", PROJECT)
        self.app.key("/network session TWO.invalid three.invalid\r")
        self.see("HTTPS GET · session three.invalid, two.invalid", "Project keep.invalid, one.invalid")
        self.app.key("/network revoke one.invalid two.invalid\r")
        self.see("HTTPS GET · session three.invalid\n Project keep.invalid\n")
        self.app.key("/network session four.invalid *.invalid\r")
        self.see("Use exact HTTPS hostnames only")
        self.request("three.invalid")
        self.request("four.invalid", "1")
        self.request("two.invalid", "1")
        self.launch()
        self.request("keep.invalid")
        self.request("one.invalid", "1")

    def test_unreadable_permissions_cannot_grant_or_be_silently_replaced(self):
        self.launch()
        self.request("one.invalid", PROJECT)
        path, = (self.root / "state/network").glob("*.json")
        path.write_text("broken", encoding="utf8")
        self.app.key("/network revoke one.invalid\r")
        self.see("Cannot read project permissions")
        self.assertEqual(path.read_text(encoding="utf8"), "broken")
        self.request("one.invalid", "1")
        self.app.key("/network clear\r")
        self.see("Network permissions cleared")
        self.assertFalse(path.exists())

    def test_permission_diagnostic_is_host_feedback_not_output(self):
        self.env["ZARYA_REQUIRE_SANDBOX"] = "1"
        self.launch()
        self.turns[1] = ("tool", "bash", {"command": "echo 'stage fixture_tag (errno 13)'; exit 2"})
        self.turns[2] = ("content", "Reported the failure.")
        self.app.key("/build Check the fixture.\r")
        self.see("DONE", "Reported the failure.")
        messages = self.requests[-1]["messages"]
        i = max(i for i, m in enumerate(messages) if m["role"] == "tool")
        raw = messages[i]["content"]
        if "requires Windows PSEC" in raw:
            self.skipTest("This installation has no PSEC")
        self.assertIn("fixture_tag", raw)
        self.assertNotIn("sandbox", raw)
        hint = messages[i+1]
        self.assertEqual(hint["role"], "user")
        self.assertIn("[Zarya host feedback]", hint["content"])
        self.assertIn("Windows PSEC sandbox", hint["content"])
        self.assertIn("A tool bug is unproven", hint["content"])
        self.assertNotIn("fixture_tag", hint["content"])
        self.see("Sandbox · access error")
        self.turns[3] = ("tool", "bash", {"command": "echo 'syntax error on line 3'; exit 2"})
        self.turns[4] = ("content", "Reported a syntax error.")
        self.app.key("/build Check syntax.\r")
        self.see("DONE", "Reported a syntax error.")
        messages = self.requests[-1]["messages"]
        i = max(i for i, m in enumerate(messages) if m["role"] == "tool")
        self.assertIn("syntax error on line 3", messages[i]["content"])
        self.assertFalse(any("Windows PSEC sandbox" in m["content"] for m in messages[i+1:]))

        self.turns[5] = [
            ("tool", "bash", {"command": "echo 'syntax error on line 7'; exit 2"}),
            ("tool", "bash", {"command": "echo 'cannot stage file (errno 13)'; exit 2"}),
        ]
        self.turns[6] = ("content", "Reported both results.")
        self.app.key("/build Check both commands.\r")
        self.see("DONE", "Reported both results.")
        messages = self.requests[-1]["messages"]
        i = max(i for i, m in enumerate(messages) if m["role"] == "tool")
        self.assertIn("syntax error on line 7", messages[i-1]["content"])
        self.assertIn("errno 13", messages[i]["content"])
        feedback = messages[i+1]["content"]
        self.assertIn("Result #2 · bash · ", feedback)
        self.assertNotIn("Result #1 · bash · ", feedback)

    def test_project_grant_survives_restart_and_clear_removes_both_scopes(self):
        self.launch()
        self.request("foo.invalid", PROJECT)
        self.launch("other")
        self.request("foo.invalid", "1")
        self.launch()
        self.request("foo.invalid")
        self.request("bar.invalid", SESSION)
        self.app.key("/network\r")
        self.see("HTTPS GET · session bar.invalid", "Project foo.invalid", "/network clear")
        self.app.key("/network clear\r")
        self.see("Network permissions cleared")
        self.request("bar.invalid", "1")
        self.launch()
        self.request("foo.invalid", "1")

    def test_private_chat_does_not_offer_fetch(self):
        self.launch("project", "--chat", "--private")
        self.turns[1] = ("content", "Private fixture.")
        self.app.key("List your tools.\r")
        self.see("DONE", "Private fixture.")
        self.assertNotIn("fetch", [t["function"]["name"] for t in self.requests[0].get("tools", [])])


if __name__ == "__main__":
    unittest.main()
