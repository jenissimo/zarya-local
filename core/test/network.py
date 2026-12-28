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
            self.env["ZARYA_URL"], self.requests = console.serve(
                lambda n, _: [self.turns.get(n, ("content", "Unexpected turn."))])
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
        self.app.key(f"Check fixture {number}.\r")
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
