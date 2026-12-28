# SPDX-License-Identifier: Apache-2.0
"""Exercise the real Windows terminal and a disposable loopback model."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import console


def recorded(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.jsonl")}


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class PrivateSwitch(unittest.TestCase):
    def test_private_from_saved_chat(self):
        self.exercise("/private", "--chat")

    def test_incognito_from_protected_project(self):
        self.exercise("/incognito", "--protect")

    def exercise(self, command, initial):
        # Keep the chat workspace, state, trace and any private scratch in the fixture.
        with tempfile.TemporaryDirectory(prefix="zarya-private-test-") as folder:
            base = Path(folder).resolve()
            home, work, trace = base/"state", base/"work", base/"trace.txt"
            work.mkdir()
            (base/"Documents").mkdir()
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
            env.update({k:str(base) for k in ("USERPROFILE","HOME","TMP","TEMP","TMPDIR")})
            env.update(ZARYA_HOME=str(home), ZARYA_TRACE=str(trace), ZARYA_LANG="en",
                       ZARYA_THEME="dawn", ZARYA_FX="calm",
                       ZARYA_PROTECT="1" if initial == "--protect" else "0")
            server_type = console.ThreadingHTTPServer

            def server(*args):
                instance = server_type(*args)
                self.addCleanup(instance.server_close)
                self.addCleanup(instance.shutdown)
                return instance

            with patch.object(console,"ThreadingHTTPServer",server):
                env["ZARYA_URL"], requests = console.serve(
                    lambda i, body: [("content", f"fixture_reply_{i}")])
            with patch.dict(os.environ, env, clear=True):
                app = console.Zarya(cols=130, rows=40, cwd=work, args=(initial,))

            def turn(prompt, number):
                app.key(prompt + "\r")
                self.assertTrue(app.until(lambda s: f"fixture_reply_{number}" in s
                                          and "DONE" in s, 12), app.screen())
                self.assertEqual(len(requests), number)
                return json.dumps(requests[-1]["messages"])

            def no_private_text():
                for path in base.rglob("*"):
                    if path.is_file():
                        data = path.read_bytes()
                        self.assertNotIn(b"_private_canary", data, str(path))
                        self.assertNotIn(b"fixture_reply_2", data, str(path))

            try:
                app.ready()
                self.assertNotIn(" PRIVATE ",app.screen().splitlines()[-1])
                self.assertIn("old_marker", turn("old_marker", 1))
                app.key(command + "\r")
                self.assertTrue(app.until(lambda s: "Private chat" in s or
                                          "local chat log off" in s, 15), app.screen())
                self.assertTrue(app.until("PRIVATE CHAT"),app.screen())
                self.assertIn(" PRIVATE ",app.screen().splitlines()[-1])
                # The label comes first, with a bright background separate from the footer.
                badge = app.grid.g[-1][2]
                self.assertNotEqual(badge[2],app.grid.g[-1][0][2])
                footer = app.screen().splitlines()[-1]
                if "no sandbox" in footer:
                    self.assertEqual(app.grid.g[-1][footer.index("no sandbox")][1],"#ff3b4f")
                before = recorded(base)
                self.assertTrue(any(b"old_marker" in data for path,data in before.items()
                                    if "sessions" in path.parts), before.keys())
                timing = trace.read_bytes()
                # Send the first prompt in one write to catch a stale console reader.
                first = turn("A_private_canary", 2)
                self.assertIn("A_private_canary", first)
                self.assertNotIn("old_marker", first)
                self.assertNotIn("fixture_reply_1", first)
                # Separate Enter records so ConPTY cannot coalesce two commands into a paste.
                app.key("/private")
                self.assertTrue(app.until("/private"), app.screen())
                app.key("\r")
                self.assertTrue(app.until(lambda s: "/private" not in s), app.screen())
                app.key("/resume\r")
                self.assertTrue(app.until("There are no earlier conversations here"), app.screen())
                second = turn("B_private_canary", 3)
                for fragment in ("A_private_canary", "fixture_reply_2", "B_private_canary"):
                    self.assertIn(fragment, second)
                self.assertNotIn("old_marker", second)
                app.key("/theme amber\r")
                self.assertTrue(app.until("Theme: amber"),app.screen())
                self.assertIn(" PRIVATE ",app.screen().splitlines()[-1])
                self.assertNotEqual(badge[2],app.grid.g[-1][2][2])
                self.assertEqual(before, recorded(base))
                no_private_text()
                app.key("/exit\r")
                self.assertTrue(app.ended(10000), app.screen())
            finally:
                if app.alive():
                    app.close()
                    app.ended()
                app.shut()

            self.assertEqual(before, recorded(base))
            self.assertEqual(timing, trace.read_bytes())
            if (home/"settings.json").exists():
                self.assertNotIn("private_theme",json.loads((home/"settings.json").read_bytes()))
            self.assertFalse(list(base.glob("zarya-private-*")))
            no_private_text()


if __name__ == "__main__":
    unittest.main()
