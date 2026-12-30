# SPDX-License-Identifier: Apache-2.0
"""Check resumable undo after an injected failure in a disposable client.

    python -B -X utf8 core/test/native_undo_interrupt.py --compiler path/to/blood.exe \
        --luajit path/to/lua51.lib --client path/to/normal-zarya.exe

Only the copied source is patched. The fixture uses a temporary project and
loopback model. The normal client must be built from the same source revision.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import blood_chat as wire
import native_agent as agent
from native_build import copy_sources
import native_terminal as tty


FIRST = "undo-interrupt-a.txt"
SECOND = "undo-interrupt-z.txt"
FIRST_CONTENT = b"first fixture\n"
SECOND_CONTENT = b"second fixture\n"
SEAM = "    let result = PublishProof {}\n    if !undo_publish(project, path, item.identity, original.view_of(), item.action == .Delete,"
INJECTION = '''    // TEST-ONLY: leave the second operation pending before publication.
    if !redo && path == "undo-interrupt-z.txt" { return "Injected test failure." }
'''


def make_source(destination):
    copy_sources(destination)
    path = destination / "core" / "native" / "undo_control.blood"
    source = path.read_text(encoding="utf-8-sig")
    if source.count(SEAM) != 1:
        raise RuntimeError("Undo publication seam is not unique; refusing test build")
    path.write_text(source.replace(SEAM, INJECTION + SEAM), encoding="utf-8")
    return destination


class UndoInterrupt(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    tearDown = wire.Chat.tearDown

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="zarya undo fault build ")
        try:
            root = Path(cls.tmp.name).resolve()
            source = make_source(root / "src")
            prefix = root / "client"
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}}
            env["PYTHONNOUSERSITE"] = "1"
            subprocess.run([sys.executable, "-S", str(source / "tools" / "blood_chat.py"),
                            "--agent", "--compiler", str(cls.compiler), "--luajit", str(cls.luajit),
                            "--prefix", str(prefix)], cwd=source, env=env, check=True, timeout=900)
            cls.injected = prefix / "zarya.exe"
            if not cls.injected.is_file():
                raise RuntimeError("test-only client was not built")
        except BaseException:
            cls.tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.store = self.home / "iterations" / sha256(str(self.work.resolve()).lower().encode()).hexdigest()
        self.exe = self.injected

    def no_private_paths(self, app):
        text = app.screen().casefold()
        for path in (self.root, self.home, self.work):
            self.assertNotIn(str(path).casefold(), text)
        self.assertNotIn(agent.SECRET.casefold(), text)

    def confirm(self, app, command, names):
        app.key("/" + command + "\r")
        def offered(screen):
            text = screen.lower().rsplit("›", 1)[-1]
            return ("confirm " + command in text and all(name in text for name in names)
                    and "esc cancels" in text)
        self.assertTrue(app.until(offered, 6), app.screen())
        self.no_private_paths(app)
        self.assertEqual(len(self.requests), 3)
        app.key("1\r")

    def test_pending_second_file_recovers_and_redo_restores_both(self):
        self.responses.extend([
            wire.http(agent.call("first", "write", {"path": FIRST, "content": FIRST_CONTENT.decode(), "preserve": "existing files"})),
            wire.http(agent.call("second", "write", {"path": SECOND, "content": SECOND_CONTENT.decode(), "preserve": "existing files"})),
            wire.http(wire.answer("TWO-WRITES-COMPLETE-781D")),
        ])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        app.key("/build create the two test files\r")
        self.expect(app, "TWO-WRITES-COMPLETE-781D")
        self.assertFalse(self.responses)
        first, second = self.work / FIRST, self.work / SECOND
        self.assertEqual(first.read_bytes(), FIRST_CONTENT)
        self.assertEqual(second.read_bytes(), SECOND_CONTENT)
        self.assertEqual(len(self.requests), 3)
        self.confirm(app, "undo", [FIRST, SECOND])
        self.assertTrue(app.until(lambda s: "Completed 1" in s and "›" in s, 6), app.screen())
        self.no_private_paths(app)
        self.assertFalse(first.exists())
        self.assertEqual(second.read_bytes(), SECOND_CONTENT)
        self.assertEqual(len(self.requests), 3)

        events = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        task = next(row["undo_task"] for row in events if row.get("event") == "session")
        ledger = self.store / ("undo-" + task + ".jsonl")
        rows = [json.loads(line) for line in ledger.read_bytes().splitlines()]
        self.assertEqual([(r["file"], r["redo"], r["done"]) for r in rows], [
            (sha256(FIRST.encode()).hexdigest(), False, False),
            (sha256(FIRST.encode()).hexdigest(), False, True),
            (sha256(SECOND.encode()).hexdigest(), False, False),
        ])
        self.finish(app)

        # The second process is the unmodified client using the same store.
        self.exe = self.client
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "in memory")
        self.confirm(app, "undo", [SECOND])
        self.assertTrue(app.until(lambda s: "Undo complete" in s and "›" in s and not second.exists(), 6), app.screen())
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.no_private_paths(app)
        self.confirm(app, "redo", [FIRST, SECOND])
        self.assertTrue(app.until(lambda s: "Redo complete" in s and "›" in s and first.exists() and second.exists(), 6), app.screen())
        self.assertEqual(first.read_bytes(), FIRST_CONTENT)
        self.assertEqual(second.read_bytes(), SECOND_CONTENT)
        self.assertEqual(len(self.requests), 3)
        self.no_private_paths(app)
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This test requires Windows and the Windows SDK.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    options = parser.parse_args()
    UndoInterrupt.compiler = options.compiler.resolve(strict=True)
    UndoInterrupt.luajit = options.luajit.resolve(strict=True)
    UndoInterrupt.client = options.client.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
