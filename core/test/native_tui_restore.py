# SPDX-License-Identifier: Apache-2.0
"""Exercise restored full-screen histories in a real hidden Windows ConPTY.

    python -B -X utf8 core/test/native_tui_restore.py path/to/zarya.exe

All journals and the loopback model fixture are disposable; no model request is
needed for opening or switching conversations.
"""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import native_console as fixture
import native_terminal as tty

PGUP = "\x1b[5~"
PGDN = "\x1b[6~"
SECRET = ("SERVICE_SECRET_801", "CALL_SECRET_802", "ARG_SECRET_803",
          "VIEW_SECRET_804", "TOOL_SECRET_805", "REASON_SECRET_806",
          "WRAPPER_SECRET_807")


def encode(records):
    return b"".join(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n" for row in records)


def session_label(folder):
    # Same FNV-1a over UTF-8 lowercased canonical project path as session_label.
    value = 0xcbf29ce484222325
    for byte in str(folder).lower().encode("utf-8"):
        value = ((value ^ byte) * 0x100000001b3) & 0xffffffffffffffff
    prefix = "".join(c for c in folder.name if c.isalnum())[:24]
    return f"{prefix}-{value:016x}"


class Restore(unittest.TestCase):
    setUp_base = fixture.Console.setUp
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def setUp(self):
        self.setUp_base()
        self.env.pop("ZARYA_TUI", None)
        self.directory = self.sessions / session_label(self.work)
        self.directory.mkdir(parents=True)
        self.a = self.directory / "2025-01-02 03-04-05.jsonl"
        self.b = self.directory / "2025-01-02 03-04-06.jsonl"
        self.bad = self.directory / "2025-01-02 03-04-07.jsonl"
        long_answer = "\n".join(["ALPHA_FIRST_901"] +
                                [f"alpha row {i:03} for paging" for i in range(100)] +
                                ["ALPHA_LAST_902"])
        self.a.write_bytes(self.journal("ALPHA_QUESTION_900", long_answer))
        self.b.write_bytes(self.journal("BETA_QUESTION_910", "BETA_ANSWER_911"))
        self.bad.write_bytes(self.journal("BAD_QUESTION_920", "BAD_ANSWER_921") + b'{"m":\n')
        # Last is deterministic and is not the malformed candidate.
        for path, stamp in ((self.a, 946684800), (self.bad, 946684860), (self.b, 946684920)):
            os.utime(path, (stamp, stamp))
        self.original = {p: p.read_bytes() for p in (self.a, self.b, self.bad)}
        import console
        p = patch.object(console, "EXE", self.exe)
        p.start()
        self.addCleanup(p.stop)

    def journal(self, question, answer):
        call = {"id": "call-1", "type": "function", "function": {
            "name": "read", "arguments": json.dumps({"path": "ARG_SECRET_803"})}}
        return encode([
            {"folder": str(self.work)},
            {"asked": question, "m": {"role": "user", "content": "WRAPPER_SECRET_807"}},
            {"m": {"role": "user", "content": "SERVICE_SECRET_801"}},
            {"m": {"role": "assistant", "content": "CALL_SECRET_802",
                   "reasoning_content": "REASON_SECRET_806", "tool_calls": [call]}},
            {"m": {"role": "tool", "tool_call_id": "call-1", "content": "TOOL_SECRET_805"},
             "seen": {"name": "read", "args": {"path": "ARG_SECRET_803"},
                      "view": "VIEW_SECRET_804", "bad": False, "seconds": 0.1}},
            {"m": {"role": "assistant", "content": answer, "reasoning_content": "REASON_SECRET_806"}},
        ])

    def safe_screen(self, app):
        screen = app.screen()
        for hidden in SECRET:
            self.assertNotIn(hidden, screen, screen)
        return screen

    def start(self, *flags):
        app = self.terminal(*flags)
        self.expect(app, lambda screen: "ZARYA" in screen and "›" in screen)
        self.safe_screen(app)
        return app

    def command(self, app, text, predicate):
        # Observe the actual draft before submitting; wait for new output after
        # Enter and a screen condition, so an old frame cannot satisfy the wait.
        app.key(text)
        self.expect(app, text)
        with app.heard:
            previous = app.bytes
        app.key("\r")
        self.expect(app, lambda screen: app.bytes > previous and "ZARYA" in screen and
                    "›" in screen and text not in screen and predicate(screen))
        self.safe_screen(app)

    def page_until(self, app, key, marker):
        for _ in range(20):
            screen = self.safe_screen(app)
            if marker in screen:
                return
            app.key(key)
            self.assertTrue(app.until(lambda now: now != screen, 2), app.screen())
        self.fail(f"{marker!r} not reached by paging:\n{app.screen()}")

    def assert_untouched(self):
        self.assertEqual(self.requests, [])
        self.assertEqual({p: p.read_bytes() for p in self.original}, self.original)

    def test_initial_continue_and_explicit_resume(self):
        app = self.start("-c")
        self.expect(app, lambda s: "BETA_ANSWER_911" in s and "BETA_QUESTION_910" in s and "›" in s)
        self.assertIn("Tool read", self.safe_screen(app))
        self.assertNotIn("ALPHA_LAST_902", app.screen())
        self.finish(app)
        app = self.start("--resume", self.a.name)
        self.expect(app, lambda s: "ALPHA_LAST_902" in s and "›" in s)
        self.page_until(app, PGUP, "ALPHA_FIRST_901")
        self.page_until(app, PGUP, "ALPHA_QUESTION_900")
        self.assertIn("Tool read", self.safe_screen(app))
        self.page_until(app, PGDN, "ALPHA_LAST_902")
        self.finish(app)
        self.assert_untouched()

    def test_switch_failure_preserves_active_and_new_clears_history(self):
        app = self.start("-c")
        self.expect(app, "BETA_ANSWER_911")
        self.command(app, f"/resume {self.a.name}",
                     lambda s: "ALPHA_LAST_902" in s and "BETA_ANSWER_911" not in s)
        self.page_until(app, PGUP, "ALPHA_QUESTION_900")
        self.page_until(app, PGDN, "ALPHA_LAST_902")
        self.command(app, f"/resume {self.bad.name}",
                     lambda s: "Invalid, incomplete or incompatible" in s)
        self.page_until(app, PGUP, "ALPHA_QUESTION_900")
        self.assertNotIn("BAD_QUESTION_920", self.safe_screen(app))
        self.page_until(app, PGDN, "ALPHA_LAST_902")
        self.command(app, f"/resume {self.b.name}",
                     lambda s: "BETA_ANSWER_911" in s and "ALPHA_LAST_902" not in s)
        self.command(app, "/new", lambda s: "BETA_ANSWER_911" not in s and "BETA_QUESTION_910" not in s)
        # A scroll attempt after /new must not bring the previous session back.
        app.key(PGUP + "sync-new-940")
        self.expect(app, "sync-new-940")
        screen = self.safe_screen(app)
        self.assertNotIn("ALPHA_QUESTION_900", screen)
        self.assertNotIn("BETA_QUESTION_910", screen)
        app.key("\x1b")
        self.expect(app, lambda s: "sync-new-940" not in s and "›" in s)
        self.finish(app)
        self.assert_untouched()


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Restore.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
