# SPDX-License-Identifier: Apache-2.0
"""Test TUI selection and copy without touching the system clipboard.

    python -B -X utf8 core/test/native_tui_copy.py --compiler C:/.../blood.exe --luajit C:/.../luajit.lib

A disposable source copy replaces only tui_copy with an exact-string predicate.
The real TUI and ConPTY mouse input run unchanged. No real clipboard is opened.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_console as fixture
import native_terminal as tty


ROOT = Path(__file__).resolve().parents[2]
MARKER = "COPY_TARGET_83B274"


def make_test_source(destination):
    # Keep only inputs staged by the official builder, without a .git tree,
    # caches or a previously built executable.
    for name in ("blood", "windows", "standalone", "native", "lua", "prompts", "vendor"):
        shutil.copytree(ROOT / "core" / name, destination / "core" / name)
    (destination / "reader").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "reader" / "blood", destination / "reader" / "blood")
    (destination / "tools").mkdir()
    for script in (ROOT / "tools").glob("*.py"):
        shutil.copy2(script, destination / "tools" / script.name)
    shutil.copy2(ROOT / "core" / "Cargo.toml", destination / "core" / "Cargo.toml")
    for name in ("LICENSE", "THIRD_PARTY.md", "SECURITY.md"):
        shutil.copy2(ROOT / name, destination / name)
    shutil.copytree(ROOT / "LICENSES", destination / "LICENSES")

    path = destination / "core" / "native" / "tui_clipboard.blood"
    text = path.read_text(encoding="utf-8-sig")
    pattern = (r"(?ms)^priv fn tui_copy\(text: str\) -> bool needs "
               r"\{ ClipboardOS, std\.Unsafe \} \{\s*\n.*?^\}")
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1:
        raise RuntimeError("Cannot isolate exactly one tui_copy function; refusing test build")
    match = matches[0]
    original = match.group()
    if not all(name in original for name in ("ClipboardOS.open", "ClipboardOS.empty", "ClipboardOS.set")):
        raise RuntimeError("Unexpected clipboard implementation; refusing test build")
    replacement = ('priv fn tui_copy(text: str) -> bool needs { ClipboardOS, std.Unsafe } {\n'
                   f'    text == "{MARKER}"\n'
                   '}')
    changed = text[:match.start()] + replacement + text[match.end():]
    # Fail closed before compiling if any operational clipboard call remains
    # in this module. Declarations are inert; there are no production hooks.
    if re.search(r"\bClipboardOS\s*\.", changed) or changed.count(replacement) != 1:
        raise RuntimeError("Clipboard substitution is incomplete; refusing test build")
    path.write_text(changed, encoding="utf8")
    return destination


class TuiCopy(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    tearDown = wire.Chat.tearDown

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="zarya tui copy ")
        try:
            root = Path(cls.tmp.name).resolve()
            source = make_test_source(root / "src")
            prefix = root / "test-client"
            build = [sys.executable, "-S", str(source / "tools" / "blood_chat.py"),
                     "--agent", "--dev", "--compiler", str(cls.compiler), "--luajit", str(cls.luajit),
                     "--prefix", str(prefix)]
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}}
            env["PYTHONNOUSERSITE"] = "1"
            subprocess.run(build, cwd=source, env=env, check=True, timeout=900)
            cls.exe = prefix / "zarya.exe"
            if not cls.exe.is_file():
                raise RuntimeError("Isolated TUI test executable was not built")
        except BaseException:
            cls.tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        fixture.Console.setUp(self)
        self.env["ZARYA_TUI"] = "1"
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self):
        app = self.terminal("--no-session")
        self.expect(app, "ZARYA")
        self.expect(app, "›")
        return app

    def coordinates(self, app, text):
        # VT SGR coordinates are one-based terminal cells, not UTF-8 bytes.
        # The marker is ASCII and must appear exactly once in a single row.
        with app.heard:
            hits = []
            for y, row in enumerate(app.grid.g):
                line = "".join(cell[0] if cell[0] else " " for cell in row)
                x = line.find(text)
                if x >= 0:
                    hits.append((x + 1, y + 1))
                    self.assertEqual(line.count(text), 1)
        self.assertEqual(len(hits), 1, app.screen())
        return hits[0]

    def select(self, app, text):
        x, y = self.coordinates(app, text)
        end = x + len(text) - 1  # Both endpoints are inclusive.
        app.key(f"\x1b[<0;{x};{y}M")
        app.key(f"\x1b[<32;{end};{y}M")
        app.key(f"\x1b[<0;{end};{y}m")
        self.expect(app, "Ctrl+C copy")

    def test_mouse_select_copy_escape_and_ctrl_c(self):
        self.responses.append(wire.http(wire.answer("before " + MARKER + " after")))
        app = self.start()
        app.key("Show a selectable answer\r")
        self.expect(app, MARKER)
        self.assertEqual(len(self.requests), 1)
        self.select(app, MARKER)
        self.assertEqual(len(self.requests), 1)
        app.key("\x03")
        # The isolated predicate returns true only for the exact selected text.
        self.expect(app, "Copied")
        self.assertTrue(app.alive(), app.screen())
        self.assertEqual(len(self.requests), 1, "copying contacted the model")
        self.select(app, MARKER)
        app.key("\x1b")
        self.expect(app, "Selection cleared")
        self.assertTrue(app.alive(), app.screen())
        app.key("\x03")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(len(self.requests), 1, "selection or exit contacted the model")
        self.assertFalse(self.responses)

    def test_ctrl_c_without_selection_exits_without_request(self):
        app = self.start()
        app.key("\x03")
        self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "nt":
        sys.exit("Windows ConPTY is required")
    TuiCopy.compiler = args.compiler.resolve(strict=True)
    TuiCopy.luajit = args.luajit.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
