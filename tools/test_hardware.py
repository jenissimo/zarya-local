"""Offline contract tests. No NVIDIA driver or model files required."""

import io
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import unittest
from unittest.mock import patch

if __package__:
    from . import hardware
else:
    import hardware


class Inventory(unittest.TestCase):
    def probe(self, system="Linux", arch="AMD64", smi=None, sysctl=None):
        def read(exe, *args):
            if exe == "/usr/sbin/sysctl":
                self.assertEqual(system, "Darwin")
                return (sysctl or {}).get(args[-1])
            self.assertEqual(args, hardware.GPU_QUERY)
            self.assertIn(system, ("Windows", "Linux"))
            return smi

        with (patch.object(hardware.platform, "system", return_value=system),
              patch.object(hardware.platform, "machine", return_value=arch),
              patch.object(hardware, "_windows_ram", return_value=(32000, 12000)),
              patch.object(hardware, "_linux_ram", return_value=(16000, 7000)),
              patch.object(hardware, "_smi_path", return_value="nvidia-smi"),
              patch.object(hardware, "_read", side_effect=read),
              patch.object(hardware, "_disk_free", return_value=1024)):
            return hardware.detect(Path("private-test-directory"))

    def test_busy_reference_gpu(self):
        data = self.probe("Windows", smi="0, NVIDIA GeForce RTX 3090, 24576, 0")
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["arch"], "x86_64")
        self.assertEqual(data["ram"]["available_mib"], 12000)
        self.assertEqual(data["gpus"][0]["free_mib"], 0)
        self.assertEqual(data["profile"]["id"], "nvidia-24gb")
        self.assertEqual(data["profile"]["status"], "candidate")
        text = hardware.format_report(data)
        self.assertIn("0 MiB free", text)
        self.assertIn("unverified", text)
        self.assertNotIn("private-test-directory", text + json.dumps(data))

    def test_never_pool_boards(self):
        data = self.probe(smi="0, One, 8192, 8192\n1, Two, 8192, 8192")
        self.assertEqual(len(data["gpus"]), 2)
        self.assertEqual(data["profile"]["id"], "external")
        self.assertIsNone(data["profile"]["gpu_index"])

    def test_laptop_class_prefers_free_card(self):
        data = self.probe(smi='2, "Laptop, A", 16384, 4096\n4, Laptop B, 16000, 15000')
        self.assertEqual(data["profile"]["id"], "nvidia-16gb")
        self.assertEqual(data["profile"]["status"], "experimental")
        self.assertEqual(data["profile"]["gpu_index"], 4)
        self.assertEqual(data["gpus"][0]["name"], "Laptop, A")

    def test_partial_gpu_data(self):
        data = self.probe(smi="bad\n1, A, N/A, 0\n2, B, 16384, 20000\n2, C, 24576, 500\n3, D, 1, -1")
        self.assertEqual([g["index"] for g in data["gpus"]], [1, 2, 3])
        self.assertIsNone(data["gpus"][0]["total_mib"])
        self.assertIsNone(data["gpus"][1]["free_mib"])
        self.assertIsNone(data["gpus"][2]["free_mib"])
        self.assertEqual(data["profile"]["status"], "experimental")
        self.assertTrue(data["warnings"])

    def test_no_metrics(self):
        for system in ("Windows", "Linux", "Other"):
            with self.subTest(system=system):
                data = self.probe(system)
                self.assertEqual(data["gpus"], [])
                self.assertEqual(data["profile"]["status"], "external")

    def test_apple_silicon_native_and_translated(self):
        for arch, arm in (("arm64", None), ("x86_64", "1")):
            with self.subTest(arch=arch):
                data = self.probe("Darwin", arch, sysctl={
                    "hw.memsize": str(16 * 1024 * hardware.MIB), "hw.optional.arm64": arm})
                self.assertEqual(data["ram"], {"total_mib": 16384, "available_mib": None, "unified": True})
                self.assertEqual(data["gpus"], [])
                self.assertEqual(data["profile"]["id"], "apple-silicon-16gb")
                self.assertEqual(data["profile"]["status"], "experimental")
                self.assertIn("Unified memory", hardware.format_report(data))

    def test_mac_unknown_or_intel(self):
        for sysctl in ({}, {"hw.memsize": str(32 * 1024 * hardware.MIB), "hw.optional.arm64": "0"}):
            data = self.probe("Darwin", "x86_64", sysctl=sysctl)
            self.assertEqual(data["profile"]["id"], "external")

    def test_linux_memavailable_is_distinct_from_memfree(self):
        info = "MemTotal: 8192 kB\nMemAvailable: 3072 kB\nMemFree: 1024 kB\n"
        with patch.object(Path, "read_text", return_value=info):
            self.assertEqual(hardware._linux_ram(), (8, 3))
        with patch.object(Path, "read_text", return_value="MemFree: 1024 kB"):
            self.assertEqual(hardware._linux_ram(), (None, None))

    def test_disk_of_nearest_parent(self):
        path = Path("destination") / "missing"
        with patch.object(hardware.shutil, "disk_usage",
                          side_effect=[FileNotFoundError(), SimpleNamespace(free=3 * hardware.MIB)]) as usage:
            self.assertEqual(hardware._disk_free(path), 3)
            self.assertEqual(usage.call_args.args[0], path.absolute().parent)
        with patch.object(hardware.shutil, "disk_usage", side_effect=PermissionError("private")):
            self.assertIsNone(hardware._disk_free(path))

    def test_timeout_and_absent_utility(self):
        for error in (subprocess.TimeoutExpired("private", 3), FileNotFoundError("private")):
            with patch.object(hardware.subprocess, "run", side_effect=error) as run:
                self.assertIsNone(hardware._read("unused"))
                self.assertEqual(run.call_args.kwargs["timeout"], 3)

    def test_cli_json(self):
        data = self.probe()
        with (patch.object(hardware, "detect", return_value=data) as detect,
              patch("sys.argv", ["hardware.py", "--json", "--path", "private-dir"]),
              patch("sys.stdout", new_callable=io.StringIO) as out):
            hardware.main()
            self.assertEqual(json.loads(out.getvalue()), data)
            detect.assert_called_once_with(Path("private-dir"))


if __name__ == "__main__":
    unittest.main()
