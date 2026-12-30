# SPDX-License-Identifier: Apache-2.0
"""Fault-inject journal append in a disposable Windows client build.

    python -B -X utf8 core/test/native_append.py --compiler C:/.../blood.exe --luajit C:/.../luajit.lib

Only a temporary source copy changes. The test client performs a real partial
or complete WriteFile on its exclusively held session handle, then returns a
simulated failure to the production rollback path. No real model, GPU or
external network is used; the fixture serves model replies on loopback.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import blood_chat as wire
import native_agent as agent
import native_console as fixture
from native_build import copy_sources

PARTIAL = "APPEND_FIXTURE_PARTIAL_32819"
COMPLETE = "APPEND_FIXTURE_COMPLETE_32820"


def make_test_source(destination):
    copy_sources(destination)
    path = destination / "core" / "native" / "session.blood"
    text = path.read_text(encoding="utf-8-sig")
    needle = "    if !store_write_record(log.handle, data) {"
    if text.count(needle) != 1:
        raise RuntimeError("Unexpected session append implementation; refusing test build")
    text = text.replace(needle, "    if !append_fixture_write(log.handle, data) {", 1)
    # If the fixture write itself fails, return true so the subsequent test's
    # expected fatal exit cannot pass without actually reaching the injected
    # failure after a successful write.
    injection = f'''
// TEST ONLY: never copied into production. A unique task marker limits the
// injected failures to the append under test after a successful -c replay.
priv fn append_fixture_write(h: u64, data: [u8]) -> bool needs {{ ProjectWrite }} {{
    if std.bytes.find(data, 0, data.len, "{PARTIAL}") < data.len {{
        let n = std.num.max(1u64, data.len / 2)
        let done = 0u32
        if ProjectWrite.write(h, data[..n], n.to_u32(), mut done, 0) == 0 || done.to_u64() != n {{ return true }}
        return false
    }}
    if std.bytes.find(data, 0, data.len, "{COMPLETE}") < data.len {{
        if !store_write_record(h, data) {{ return true }}
        return false
    }}
    store_write_record(h, data)
}}
'''
    text += injection
    path.write_text(text, encoding="utf-8")
    return destination


class AppendFailure(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    client = wire.Chat.client
    files = fixture.Console.files

    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.TemporaryDirectory(prefix="zarya append injection ")
        try:
            root = Path(cls.build_dir.name).resolve()
            source = make_test_source(root / "src")
            prefix = root / "test-client"
            command = [sys.executable, "-S", str(source / "tools" / "blood_chat.py"),
                       "--agent", "--compiler", str(cls.compiler), "--luajit", str(cls.luajit),
                       "--prefix", str(prefix)]
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}}
            env["PYTHONNOUSERSITE"] = "1"
            subprocess.run(command, cwd=source, env=env, check=True, timeout=900)
            cls.exe = prefix / "zarya.exe"
            if not cls.exe.is_file():
                raise RuntimeError("test-only client was not built")
        except BaseException:
            cls.build_dir.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.build_dir.cleanup()

    def setUp(self):
        fixture.Console.setUp(self)

    def exercise(self, marker):
        self.responses.append(wire.http(wire.answer("Seed reply")))
        self.client("--interactive", stdin="Seed question\n/exit\n")
        paths = self.files()
        self.assertEqual(len(paths), 1)
        session = paths[0]
        original = session.read_bytes()
        self.assertIn(b"Seed question", original)
        self.assertIn(b"Seed reply", original)
        requests_before = len(self.requests)

        # The only injected call is the new user row in an already validated
        # continuation. No model request should run after the failed append.
        _out, err = self.client("--interactive", "-c", stdin=marker + "\n", code=1)
        self.assertIn("Cannot record this session", err)
        self.assertEqual(len(self.requests), requests_before)
        self.assertEqual(session.read_bytes(), original, "failed append changed the original session")

        # A fresh process must validate and resume the exact same session,
        # then receive the original model-visible conversation and new task.
        self.responses.append(wire.http(wire.answer("Recovered reply")))
        self.client("--interactive", "-c", stdin="Recovery question\n/exit\n")
        self.assertEqual(len(self.requests), requests_before + 1)
        messages = self.requests[-1][2]["messages"]
        contents = [m.get("content") for m in messages]
        self.assertIn("Seed question", contents)
        self.assertIn("Seed reply", contents)
        self.assertEqual(contents[-1], "Recovery question")
        self.assertNotIn(marker, str(messages))
        self.assertTrue(session.read_bytes().startswith(original))
        self.assertNotIn(marker.encode(), session.read_bytes())
        self.assertEqual(self.files(), [session])

    def test_partial_write_is_rolled_back_before_resume(self):
        self.exercise(PARTIAL)

    def test_completed_write_followed_by_failure_is_rolled_back_before_resume(self):
        self.exercise(COMPLETE)


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This test requires Windows.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    options = parser.parse_args()
    AppendFailure.compiler = options.compiler.resolve(strict=True)
    AppendFailure.luajit = options.luajit.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
