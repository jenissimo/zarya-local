"""Offline checks of the public source manifest. No repository writes."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_sources as inventory


class SourceChecks(unittest.TestCase):
    def test_manifest_paths(self):
        for name in ("engine/native/src/models/glimmer/format.h", "core/.cargo/config.toml",
                     ".github/workflows/check.yml", "engine/licenses/QEngine.txt", "core/blood/flow.blood"):
            inventory.review_path(name)
        for name in ("../other.txt", "/absolute.txt", "core/.git/config.txt",
                     "worker/.env.py", "out/file.py", "core/target/report.txt",
                     "engine/cache/state.json", "model.safetensors",
                     "model.onnx", "model.gguf", "test.wav", "unreviewed.png", "aux.txt",
                     "core/blood/zarya_blood.dll", "core/blood/zarya_blood.lib"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                inventory.review_path(name)

    def test_protected_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "example.txt"
            path.write_bytes(b"line\r\n")
            self.assertEqual(inventory.source(root, path.name), b"line\n")
            for raw in (b"\xff", b"binary\0data", b"GGUFfake", b"hf_" + b"X" * 30):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    inventory.source(root, path.name)
            (root / "LICENSE").write_bytes(b"replacement")
            with self.assertRaisesRegex(ValueError, "Pinned"):
                inventory.source(root, "LICENSE")

    def test_git_index(self):
        files = {"example.txt": b"reviewed\n"}
        # Known Git blob ID for the exact fixture, independent of local Git settings.
        oid = b"8f1188e8bde9a1f689e8575eea578c4ed46e7f8e"
        row = b"100644 " + oid + b" 0\texample.txt\0"
        with patch.object(inventory.subprocess, "check_output", return_value=row) as listing:
            inventory.check_index(Path.cwd(), files)
            with self.assertRaisesRegex(ValueError, "Staged content"):
                inventory.check_index(Path.cwd(), {"example.txt": b"changed\n"})
            listing.return_value = row + row.replace(b"example.txt", b"extra.txt")
            with self.assertRaisesRegex(ValueError, "inventory differ"):
                inventory.check_index(Path.cwd(), files)
            listing.return_value = row.replace(b"100644", b"120000")
            with self.assertRaisesRegex(ValueError, "Unexpected Git"):
                inventory.check_index(Path.cwd(), files)

    def test_required_notices_and_collisions(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / inventory.MANIFEST
            for text, message in (("README.md\n", "Required"), ("A.py\na.py\n", "duplicate")):
                manifest.write_text(text, encoding="ascii")
                with self.assertRaisesRegex(ValueError, message):
                    inventory.check(manifest.parent)
