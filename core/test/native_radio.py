# SPDX-License-Identifier: Apache-2.0
"""Offline radio controls, privacy and Orbit in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_radio.py path/to/zarya.exe

Every child is given ZARYA_VIBE_OFFLINE=1; never use this fixture to test
live audio. The server is a disposable loopback SSE peer with no model.
"""
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_live as live

F8 = "\x1b[19~"
ESC = "\x1b"
STYLES = ("synthwave", "techno", "house", "trance", "dnb", "dubstep",
          "lofi", "ambient", "chiptune", "phonk", "jazz", "funk", "disco",
          "dub", "cinematic", "metal")


class Radio(unittest.TestCase):
    tearDown = live.Live.tearDown
    terminal = live.Live.terminal
    expect = live.Live.expect
    finish = live.Live.finish
    files = live.Live.files
    stream = live.Live.stream
    opened = live.Live.opened
    start = live.Live.start
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams

    def setUp(self):
        live.Live.setUp(self)
        # The native radio looks beside the executable. Never let a bank next
        # to the caller's installation alter these tests or open its files.
        binary = self.root / "bin"
        binary.mkdir()
        isolated = binary / "zarya.exe"
        shutil.copyfile(self.exe, isolated)
        self.exe = isolated
        # Mandatory for every child, including redirected-input cases. The
        # test must never request a real device, even if the caller's env has
        # another value or a project contains extension-shaped files.
        self.env["ZARYA_VIBE_OFFLINE"] = "1"
        self.raw = []
        import console
        original = console.Grid.feed
        captured = self.raw
        def record(grid, data):
            captured.append(data)
            return original(grid, data)
        patcher = patch.object(console.Grid, "feed", record)
        patcher.start()
        self.addCleanup(patcher.stop)

    def classic_bank(self):
        # Minimal valid VB02: 92 mono one-frame silent patches. This checks
        # the binary contract without shipping recordings or synthesizing audio.
        return (struct.pack("<4sII", b"VB02", 48000, 92)
                + struct.pack("<IIf", 1, 1, 1.0) * 92 + b"\0\0" * 92)

    def command(self, app, text, marker):
        with app.heard:
            start = len("".join(self.raw))
        app.key(text + "\r")
        def ready(_screen):
            fresh = "".join(self.raw)[start:]
            return marker in fresh and "›" in fresh.split(marker, 1)[-1]
        self.expect(app, ready)
        with app.heard:
            return "".join(self.raw)[start:]

    def test_controls_list_styles_volume_auto_next_and_off_are_local(self):
        app = self.start()
        listing = self.command(app, "/radio list", "Radio styles")
        for style in ("night", "press", *STYLES):
            self.assertRegex(listing, rf"\b{re.escape(style)}\b")
        self.command(app, "/radio", "Radio synthwave 20%  offline  waiting for task")
        self.command(app, "/radio jazz", "Radio jazz 20%  offline")
        self.command(app, "/radio status", "Radio jazz 20%  offline")
        self.command(app, "/radio 12", "Radio jazz 12%  offline")
        self.command(app, "/radio auto", "Radio auto 12%  offline")
        self.command(app, "/radio next", "Radio auto 12%  offline")
        self.command(app, "/radio off", "Radio off")
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_all_procedural_styles_work_without_classic_bank(self):
        app = self.start()
        for style in STYLES:
            with self.subTest(style=style):
                self.command(app, "/radio " + style, "Radio " + style + " 20%  offline")
        for style in ("night", "press"):
            with self.subTest(style=style):
                self.command(app, "/radio " + style, "Classic bank.bin unavailable")
        self.command(app, "/radio off", "Radio off")
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_classic_styles_with_synthetic_bank(self):
        (self.exe.parent / "bank.bin").write_bytes(self.classic_bank())
        app = self.start()
        for style in ("night", "press"):
            with self.subTest(style=style):
                self.command(app, "/radio " + style, "Radio " + style + " 20%  offline")
        self.command(app, "/radio off", "Radio off")
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_damaged_classic_bank_does_not_break_procedural_styles(self):
        (self.exe.parent / "bank.bin").write_bytes(self.classic_bank()[:-1])
        app = self.start()
        for style in ("night", "press"):
            with self.subTest(style=style):
                self.command(app, "/radio " + style, "Classic bank.bin unavailable")
        self.command(app, "/radio synthwave", "Radio synthwave 20%  offline")
        self.command(app, "/radio off", "Radio off")
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_project_extension_decoys_are_never_loaded(self):
        (self.work / "vibe.lua").write_text("error('USER_VIBE_LUA_LOADED')", encoding="utf-8")
        (self.work / "vibe.dll").write_bytes(b"fake-project-dll-not-a-library")
        app = self.start()
        output = self.command(app, "/radio", "Radio synthwave 20%  offline")
        output += self.command(app, "/radio status", "Radio synthwave 20%  offline")
        output += self.command(app, "/radio off", "Radio off")
        self.assertNotIn("USER_VIBE_LUA_LOADED", output)
        self.assertNotIn("fake-project-dll-not-a-library", output)
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_private_stops_radio_and_back_does_not_restart_it(self):
        self.env["ZARYA_TUI"] = "1"
        app = self.start()
        self.command(app, "/radio", "Radio synthwave 20%  offline")
        app.key("/private\r")
        self.expect(app, "ZARYA PRIVATE")
        app.key("/back\r")
        self.expect(app, lambda screen: "ZARYA   " in screen and "PRIVATE" not in screen and "›" in screen)
        self.command(app, "/radio status", "Radio off")
        self.assertEqual(self.live_requests, [])
        self.finish(app)

    def test_redirected_interactive_does_not_enable_radio(self):
        out, err = wire.Chat.client(self, "--interactive", stdin="/radio\n/exit\n")
        self.assertIn("Radio requires an interactive project terminal.", err)
        self.assertNotIn("Radio synthwave", out + err)
        self.assertEqual(self.live_requests, [])

    def test_orbit_receives_radio_spectrum_while_response_is_held(self):
        plan = self.stream()
        app = self.start()
        self.command(app, "/radio synthwave", "Radio synthwave 20%  offline")
        app.key("Watch offline radio\r")
        self.opened(plan)
        self.expect(app, "Esc stop")
        plan.send(wire.event({"reasoning_content": "hidden model content", "zarya_tokens": 20}))
        self.expect(app, "Thinking")
        app.key(F8)
        self.expect(app, "zarya · orbit")
        # At 120x44 the radio signal selects the original 03 radio panel;
        # without orbit_radio the same panel is labelled 03 ramp.
        self.expect(app, "03 radio")
        def animated_bands(screen):
            lines = screen.splitlines()
            for i, line in enumerate(lines):
                col = line.find("03 radio")
                if col >= 0:
                    panel = "\n".join(row[max(0, col - 3):] for row in lines[i + 1:i + 7])
                    return bool(re.search("[▂▃▄▅▆▇█]", panel))
            return False
        self.expect(app, animated_bands)
        self.assertNotIn("hidden model content", app.screen())
        app.key(ESC)
        self.expect(app, lambda screen: "zarya ·" not in screen and "Esc stop" in screen)
        plan.send(wire.answer("Radio orbit complete"))
        plan.finish()
        self.expect(app, "Radio orbit complete")
        self.assertEqual(len(self.live_requests), 1)
        self.assertNotIn("/radio", str(self.live_requests[0]["messages"]))
        self.command(app, "/radio off", "Radio off")
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Radio.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
