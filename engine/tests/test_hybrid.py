# SPDX-License-Identifier: Apache-2.0
"""Tiny fixtures exercise the package verifier without model files or CUDA."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ze import hybrid


class HybridTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.manifest = self.folder / "rank26.json"
        self.files = {name: name.encode("ascii") for name in hybrid._SIZES if name != self.manifest.name}
        for name, data in self.files.items():
            (self.folder / name).write_bytes(data)
        self.recipe = {
            "calibration": "weighted",
            "layers": list(hybrid.LAYERS),
            "fit": {f"{i}.{op}": {} for i in hybrid.LAYERS for op in ("gate", "up")},
            "files": {name: sha256(data).hexdigest() for name, data in self.files.items()},
        }
        self.pin()

    def pin(self):
        raw = json.dumps(self.recipe).encode("ascii")
        self.manifest.write_bytes(raw)
        sizes = {k: len(v) for k, v in self.files.items()}
        sizes[self.manifest.name] = len(raw)
        self.enterContext(patch.object(hybrid, "_SIZES", sizes))
        self.enterContext(patch.object(hybrid, "MANIFEST_SHA256", sha256(raw).hexdigest()))

    def test_identity(self):
        self.assertEqual(hybrid.verify_hybrid(self.folder),
                         {"mask": 3275445139668991, "sha256": sha256(self.manifest.read_bytes()).hexdigest()})
        self.assertEqual(hybrid.MASK.bit_count(), 26)

    def test_corrupt_weight_and_forged_manifest(self):
        name = "model-00002-of-00004.safetensors"
        payload = b"x" * len(self.files[name])
        (self.folder / name).write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            hybrid.verify_hybrid(self.folder)
        self.recipe["files"][name] = sha256(payload).hexdigest()
        self.manifest.write_bytes(json.dumps(self.recipe).encode("ascii"))
        with self.assertRaisesRegex(ValueError, "manifest SHA-256"):
            hybrid.verify_hybrid(self.folder)

    def test_foreign_layer_mask_and_calibration(self):
        self.recipe["layers"][-1] = 50
        self.pin()
        with self.assertRaisesRegex(ValueError, "recipe"):
            hybrid.verify_hybrid(self.folder)
        self.recipe["layers"] = list(hybrid.LAYERS)
        self.recipe["calibration"] = "ordinary"
        self.pin()
        with self.assertRaisesRegex(ValueError, "recipe"):
            hybrid.verify_hybrid(self.folder)

    def test_no_extra_shard(self):
        (self.folder / "model-00004-of-00004.safetensors").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "file set"):
            hybrid.verify_hybrid(self.folder)

    def test_missing_shard(self):
        (self.folder / "model-00003-of-00004.safetensors").unlink()
        with self.assertRaisesRegex(ValueError, "file set"):
            hybrid.verify_hybrid(self.folder)

    def test_directory_instead_of_regular_file(self):
        token = self.folder / "tokenizer.json"
        token.unlink()
        token.mkdir()
        with self.assertRaisesRegex(ValueError, "ordinary"):
            hybrid.verify_hybrid(self.folder)

    def test_truncated_metadata(self):
        (self.folder / "config.json").write_bytes(b"{")
        with self.assertRaisesRegex(ValueError, "size"):
            hybrid.verify_hybrid(self.folder)

    def test_session_snapshot(self):
        observed = hybrid._inventory(self.folder)
        with patch.object(hybrid, "_inventory", side_effect=[observed, {}]):
            with self.assertRaisesRegex(ValueError, "changed"):
                hybrid.verify_hybrid(self.folder)


if __name__ == "__main__":
    unittest.main()
