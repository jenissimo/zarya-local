# SPDX-License-Identifier: Apache-2.0
"""Run the same session contract against installed clients with either entry point."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import console


class Sessions(unittest.TestCase):
    def setUp(self):
        self.exe = Path(os.environ["ZARYA_EXE"]).resolve(strict=True)
        tmp = tempfile.TemporaryDirectory(prefix="zarya cli ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work, self.home = self.root / "test project", self.root / "state"
        self.work.mkdir()
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.upper().startswith("ZARYA_") or k.upper() == "ZARYA_BASH"}
        self.env.update(ZARYA_HOME=str(self.home), ZARYA_LANG="en",
                        TEMP=tmp.name, TMP=tmp.name, TMPDIR=tmp.name)

    def serve(self, answer):
        cls = console.ThreadingHTTPServer

        def server(*args):
            instance = cls(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(console, "ThreadingHTTPServer", server):
            self.env["ZARYA_URL"], self.requests = console.serve(answer)

    def client(self, *args, code=0, text=""):
        p = subprocess.run([self.exe, *args], cwd=self.work, env=self.env, timeout=30,
                           input=text.encode(), capture_output=True)
        self.assertEqual(p.returncode, code, (args, p.stderr[-500:], p.stdout[-500:]))
        return p.stdout.decode().strip(), p.stderr.decode().strip()

    def test_custom_help_and_conflict_follow_option_order(self):
        help_text, _ = self.client("--help")
        key = help_text.replace("\r\n", "\n")
        (self.home / "lang").mkdir()
        (self.home / "lang" / "test.json").write_text(json.dumps({
            key: "Справка из словаря",
            "A private chat cannot resume a saved conversation": "Нельзя продолжить",
        }), encoding="utf8")
        self.env["ZARYA_LANG"] = "test"
        self.assertEqual(self.client("--private", "-c", "-h"), ("Справка из словаря", ""))
        self.assertEqual(self.client("--unknown", code=1), ("Справка из словаря", ""))
        self.assertEqual(self.client("--incognito", "--resume", code=1), ("", "Нельзя продолжить"))
        self.assertTrue(self.client("--private", "-r", "--version")[0].startswith("zarya "))

    def test_private_stdin_then_continue_the_public_task(self):
        self.serve(lambda n, body: [("content", f"Готово {n} 🐈")])
        public = "public-" + secrets.token_hex(10)
        private = "личное-" + secrets.token_hex(10)
        self.assertEqual(self.client("-p", public)[0], "Готово 1 🐈")
        self.assertEqual(self.client("--incognito", "--protect", "-p", "-", text=private)[0], "Готово 2 🐈")
        self.assertIn(private, self.requests[1]["messages"][-1]["content"])
        self.assertNotIn(public, json.dumps(self.requests[1]))
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(private.encode(), path.read_bytes(), path.name)
        self.assertFalse(list(self.root.glob("zarya-private-*")))
        output, _ = self.client("-c", "--json", "-p", "--version")
        events = [json.loads(line) for line in output.splitlines()]
        self.assertIn("restored", [e["type"] for e in events])
        self.assertEqual(events[-1], {"type": "end", "trouble": None})
        history = json.dumps(self.requests[-1]["messages"], ensure_ascii=False)
        self.assertIn(public, history)
        self.assertIn("--version", history)
        self.assertNotIn(private, history)

    def test_private_journal_removed_when_model_setup_fails(self):
        # Protection prepares storage before model selection. Neither an
        # absent model nor a rejected endpoint should leave that tree behind.
        for url in (None, "https://invalid.invalid/v1"):
            if url is not None:
                self.env["ZARYA_URL"] = url
            for args in ((), ("-p", "offline")):
                with self.subTest(url=url, args=args):
                    out, err = self.client("--private", "--protect", *args, code=1)
                    self.assertEqual(out, "")
                    self.assertIn("ZARYA_URL", err)
                    self.assertFalse(list(self.root.glob("zarya-private-*")))

    def test_intent_cannot_be_approved_headlessly(self):
        self.serve(lambda n, body: [("content", "unexpected")])
        _, err = self.client("--private", "-p", "  /intent modify the project", code=2)
        self.assertIn("/intent", err)
        self.assertEqual(self.requests, [])
        self.assertFalse(list(self.root.glob("zarya-private-*")))

    def test_failing_lua_policy_refuses_write_and_keeps_session_alive(self):
        plugins = self.home / "lua"
        plugins.mkdir()
        (plugins / "fixture.lua").write_text("""
zarya.on("call", function(call)
  if call.name == "write" then error("fixture rejected") end
end)
""", encoding="utf8")
        # The broken plugin is disabled. A separate observer must survive.
        (plugins / "observer.lua").write_text("""
zarya.on("result", function(r)
  if r.name == "read" and r.text:find("ok", 1, true) then zarya.say("alive-✓") end
end)
""", encoding="utf8")
        (self.work / "source.txt").write_text("ok", encoding="utf8")
        steps = [("tool", "write", {"path": "denied", "content": "blocked"}),
                 ("tool", "read", {"path": "source.txt"})]
        self.serve(lambda n, body: [steps[n - 1] if n <= len(steps) else ("content", "Done.")])
        output, _ = self.client("--json", "-p", "Exercise the local extension.")
        events = [json.loads(line) for line in output.splitlines()]
        self.assertFalse((self.work / "denied").exists())
        denied, read = [e for e in events if e["type"] == "result"]
        self.assertTrue(denied["bad"])
        self.assertIn("policy failed in fixture.lua", denied["text"])
        self.assertFalse(read["bad"])
        self.assertEqual(read["text"], "ok")
        notes = [e["text"] for e in events if e["type"] == "note"]
        self.assertTrue(any("fixture rejected" in note for note in notes))
        self.assertIn("alive-✓", notes)
        self.assertEqual(events[-1], {"type": "end", "trouble": None})

    def test_token_limit_suppresses_a_partly_emitted_write(self):
        self.serve(lambda n, body: [("tool", "write", {"path": "must-not-exist", "content": "no"}),
                                    ("finish", "length")] if n == 1 else [("content", "Stopped.")])
        output, _ = self.client("--private", "--json", "-p", "Inspect the project.")
        events = [json.loads(line) for line in output.splitlines()]
        self.assertFalse((self.work / "must-not-exist").exists())
        self.assertFalse(any(e["type"] in {"call", "result"} for e in events))
        self.assertEqual(events[-1], {"type": "end", "trouble": None})


if __name__ == "__main__":
    unittest.main()
