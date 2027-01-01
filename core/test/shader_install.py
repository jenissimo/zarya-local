# SPDX-License-Identifier: Apache-2.0
"""Exercise the Windows Terminal fragment installer in a temporary profile."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "shader" / "install.ps1"


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class Installer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="zarya-install-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.exe = self.root / "Заря test.exe"
        self.exe.touch()
        self.dest = self.root / "profile [1]"
        self.dest.mkdir()
        self.file = self.dest / "zarya-blood.json"

    def install(self, *args, success=True):
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", SCRIPT, "-To", self.dest.name, *args], cwd=self.root,
            env=dict(os.environ, LOCALAPPDATA=str(self.root)), capture_output=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stderr)

    def test_install_update_remove(self):
        other = self.dest / "zarya.json"
        other.write_bytes(b"unrelated")
        self.install("-Exe", self.exe.name, "-Folder", ".")
        profile, = json.loads(self.file.read_text(encoding="utf-8"))["profiles"]
        self.assertEqual(profile["name"], "Zarya Blood")
        self.assertEqual(profile["commandline"].casefold(), f'"{self.exe}"'.casefold())
        self.assertEqual(Path(profile["startingDirectory"]), self.root)
        self.assertEqual(profile["environment"], {"ZARYA_CRT": "1"})
        self.assertEqual(Path(profile["experimental.pixelShaderPath"]), SCRIPT.with_name("zarya.hlsl"))
        self.assertEqual(profile["padding"], "0")
        self.install("-Exe", self.exe, "-Size", "14")
        updated, = json.loads(self.file.read_bytes())["profiles"]
        self.assertEqual(updated["guid"], profile["guid"])
        self.assertEqual(updated["font"]["size"], 14)
        self.assertEqual(Path(updated["startingDirectory"]), SCRIPT.parents[2])
        self.exe.unlink()
        self.install("-Remove")
        self.install("-Remove")
        self.assertEqual(list(self.dest.iterdir()), [other])
        self.assertEqual(other.read_bytes(), b"unrelated")

    def test_refuse_invalid_paths_and_unrelated_fragment(self):
        self.install("-Exe", self.root, success=False)
        self.install("-Exe", self.exe, "-Folder", self.exe, success=False)
        self.assertFalse(self.file.exists())
        self.file.write_bytes(b'{"profiles":[{"name":"Other"}]}')
        before = self.file.read_bytes()
        self.install("-Exe", self.exe, success=False)
        self.install("-Remove", success=False)
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
