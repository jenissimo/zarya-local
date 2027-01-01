# SPDX-License-Identifier: Apache-2.0
"""Native build orchestration without invoking a compiler or model."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import native_setup as native


class NativeSetup(unittest.TestCase):
    def test_two_offline_build_steps_and_optional_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            compiler = root / "blood.exe"
            source = root / "pinned.crate"
            prefix = root / "result"
            compiler.touch()
            source.touch()
            commands = []

            def run(command, **options):
                commands.append((command, options))
                if "--luajit" in command:
                    prefix.mkdir()
                    (prefix / "zarya.exe").touch()
                    (prefix / "native-blood.txt").write_bytes(native.MARKER)
                return subprocess.CompletedProcess(command, 0)

            with patch.object(native.subprocess, "run", side_effect=run):
                self.assertEqual(native.build_client(native.ROOT, compiler, source, prefix, tests=True), prefix)
            self.assertEqual(len(commands), 2)
            first, second = (item[0] for item in commands)
            self.assertEqual(first[:3], [native.sys.executable, "-B", "-S"])
            self.assertTrue(first[3].endswith("tools\\build_luajit.py") or first[3].endswith("tools/build_luajit.py"))
            self.assertIn("--source", first)
            self.assertEqual(Path(first[first.index("--source") + 1]), source)
            self.assertTrue(second[3].endswith("tools\\blood_chat.py") or second[3].endswith("tools/blood_chat.py"))
            for flag in ("--agent", "--compiler", "--luajit", "--prefix", "--test"):
                self.assertIn(flag, second)
            self.assertEqual(first[first.index("--output") + 1], second[second.index("--luajit") + 1])
            self.assertTrue(all(opts["cwd"] == native.ROOT and opts["stdin"] == subprocess.DEVNULL and opts["check"]
                                for _, opts in commands))
            with self.assertRaisesRegex(ValueError, "new installation prefix"):
                native.build_client(native.ROOT, compiler, source, prefix)

    def test_failure_stops_pipeline_and_bad_marker_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiler, source, prefix = root / "blood", root / "source", root / "result"
            compiler.touch()
            source.touch()
            with patch.object(native.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "build")) as run:
                with self.assertRaises(subprocess.CalledProcessError):
                    native.build_client(native.ROOT, compiler, source, prefix)
                self.assertEqual(run.call_count, 1)
            def fake(command, **kwargs):
                if "--agent" in command:
                    prefix.mkdir()
                    (prefix / "zarya.exe").touch()
                    (prefix / "native-blood.txt").write_bytes(b"bad")
            with patch.object(native.subprocess, "run", side_effect=fake), self.assertRaisesRegex(ValueError, "marker"):
                native.build_client(native.ROOT, compiler, source, prefix)

    def test_smoke_serves_one_loopback_request_in_isolated_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "zarya.exe").touch()
            (root / "native-blood.txt").write_bytes(native.MARKER)
            def fake(command, **options):
                env = options["env"]
                self.assertNotIn("ZARYA_INSTALL", env)
                self.assertNotIn("HTTP_PROXY", env)
                self.assertEqual(command[1:], ["--chat", "-p", "-"])
                self.assertTrue(Path(env["ZARYA_HOME"]).is_dir())
                address = env["ZARYA_URL"]
                self.assertTrue(address.startswith("http://127.0.0.1:"))
                port = int(address.split(":")[2].split("/")[0])
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                conn.request("POST", "/v1/chat/completions", json.dumps({"stream": True}),
                             {"Content-Type": "application/json"})
                response = conn.getresponse()
                payload = response.read()
                conn.close()
                self.assertEqual(response.status, 200)
                self.assertIn(native.ANSWER.encode(), payload)
                self.assertIn(b"data: [DONE]", payload)
                return subprocess.CompletedProcess(command, 0, native.ANSWER.encode() + b"\n", b"")
            with patch.dict(os.environ, {"ZARYA_INSTALL": "foreign", "HTTP_PROXY": "http://bad"}), \
                 patch.object(native.subprocess, "run", side_effect=fake):
                native.smoke(root)

    def test_environment_compiler_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first", root / "second"
            first.touch()
            second.touch()
            with patch.dict(os.environ, {"ZARYA_BLOOD_COMPILER": str(first)}):
                self.assertEqual(native.compiler_path(), first.resolve())
                self.assertEqual(native.compiler_path(second), second.resolve())
