# SPDX-License-Identifier: Apache-2.0
"""TCQ2 catalog and read-only views using tiny local fixtures."""
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import os

from contextlib import nullcontext
from ze import plan, tcq_files as tcq


def digest(data):
    return hashlib.sha256(data).hexdigest()


def shard(path, tensors, payload):
    header = json.dumps({"__metadata__": {"format": "mlx"}, **tensors}).encode()
    prefix = struct.pack("<Q", len(header)) + header
    data = prefix + payload
    path.write_bytes(data)
    return tcq._file(path.name, len(data), digest(data), len(header), digest(prefix))


class TCQFilesTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.cache / "tcq2"
        self.directory.mkdir()
        self.paths = [self.directory / p.filename for p in tcq.FILES]
        first = shard(self.paths[0], {
            "language_model.lm_head.weight": {"dtype": "U32", "shape": [1, 2], "data_offsets": [0, 8]},
            "scale": {"dtype": "F32", "shape": [1], "data_offsets": [8, 12]},
        }, struct.pack("<IIf", 1, 0xFFFFFFFF, 1.25))
        second = shard(self.paths[1], {
            "norm": {"dtype": "BF16", "shape": [2], "data_offsets": [0, 4]},
        }, struct.pack("<HH", 0x3F80, 0xBF80))
        for path in self.paths[2:]:
            path.write_bytes(b"{}")
        files = (first, second, *(tcq._file(p.name, 2, digest(b"{}")) for p in self.paths[2:]))
        self.enterContext(patch.object(tcq, "FILES", files))

    def test_prepare_pins_five_files_and_caps_sequential_downloads(self):
        self.assertEqual([p.name for p in self.paths], [
            "model-00001.safetensors", "model-00002.safetensors", "tokenizer.json",
            "chat_template.jinja", "tokenizer_config.json",
        ])
        for download in (False, True):
            with self.subTest(download=download), patch.object(tcq.models, "acquire", side_effect=self.paths) as get:
                report = [].append
                options = {"download": True} if download else {}
                self.assertEqual(tcq.prepare(self.cache, report=report, **options), self.directory)
                self.assertEqual(get.call_args_list, [
                    call(self.directory, item, download=download, report=report, rate_limit=8_000_000)
                    for item in tcq.FILES
                ])

    def test_offline_prepare_rejects_payload_and_tokenizer_changes(self):
        self.assertEqual(tcq.prepare(self.cache, report=[].append), self.directory)
        for path in (self.paths[0], self.paths[-1]):
            data = path.read_bytes()
            path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, "SHA-256"):
                tcq.prepare(self.cache, report=[].append)
            path.write_bytes(data)

    @unittest.skipUnless(find_spec("numpy"), "NumPy required for TCQ2 tensor views")
    def test_views_keep_names_shapes_and_bits_and_outlive_context(self):
        import numpy as np

        for path in self.paths[2:]:
            path.unlink()
        with tcq.open_tensors(self.directory) as tensors:
            self.assertEqual(set(tensors), {"language_model.lm_head.weight", "scale", "norm"})
            weight = tensors["language_model.lm_head.weight"]
            self.assertEqual(weight.dtype, np.uint32)
            self.assertEqual(weight.tolist(), [[1, 0xFFFFFFFF]])
            self.assertEqual(tensors["scale"].dtype, np.float32)
            self.assertEqual(tensors["scale"].tolist(), [1.25])
            self.assertEqual(tensors["norm"].dtype, np.uint16)
            retained = tensors["norm"][1:]
            for array in tensors.values():
                self.assertFalse(array.flags.writeable)
                self.assertFalse(array.flags.owndata)
        self.assertEqual(tensors, {})
        self.assertEqual(retained.tolist(), [0xBF80])

    def test_changed_shard_between_hash_and_mapping(self):
        verified = {}
        tcq.prepare(self.cache, report=[].append, verified=verified)
        other = self.directory / "changed"
        original = self.paths[0].read_bytes()
        other.write_bytes(original[:-1] + b"x")
        other.replace(self.paths[0])
        with self.assertRaisesRegex(ValueError, "changed after verification"), \
                tcq.open_tensors(self.directory, verified):
            self.fail("accepted an unverified replacement shard")

    @unittest.skipUnless(find_spec("numpy") and hasattr(os, "preadv"), "requires NumPy and preadv")
    def test_resident_owns_weights_after_files_close(self):
        import numpy as np
        self.paths[1].unlink()
        second = shard(self.paths[1], {
            "sample.trellis": {"dtype": "U32", "shape": [1], "data_offsets": [0, 4]},
            "input": {"dtype": "BF16", "shape": [2], "data_offsets": [4, 8]},
        }, struct.pack("<IHH", 123, 1, 2))
        self.enterContext(patch.object(tcq, "FILES", (tcq.FILES[0], second, *tcq.FILES[2:])))
        self.enterContext(patch.object(plan, "TCQ_TENSOR_BYTES", 20))
        self.enterContext(patch.object(plan, "resident_available", return_value=12000))
        self.enterContext(patch.object(tcq, "_uncached"))
        verified = {}
        tcq.prepare(self.cache, report=[].append, verified=verified, uncached=True)
        mx = Mock(cpu="cpu")
        mx.default_device.return_value = mx.cpu
        mx.stream.return_value = nullcontext()
        mx.device_info.return_value = {"max_recommended_working_set_size": 12 << 30}
        mx.array.side_effect = np.copy
        with patch.object(np, "memmap", side_effect=AssertionError("unexpected file mapping")), \
                tcq.resident_tensors(self.directory, verified, mx, Mock(), [].append) as tensors:
            self.assertEqual(mx.array.call_count, 2)
            for path in self.paths:
                path.unlink()
            self.assertEqual(tensors["sample.trellis"].tolist(), [123])
            self.assertEqual(tensors["input"].tolist(), [1, 2])
            self.assertEqual(tensors["language_model.lm_head.weight"].tolist(), [[1, 4294967295]])
        self.assertEqual(tensors, {})

    @unittest.skipUnless(find_spec("numpy") and hasattr(os, "preadv"), "requires NumPy and preadv")
    def test_resident_reads_use_owned_arrays_and_reject_short_reads(self):
        verified = {}
        tcq.prepare(self.cache, report=[].append, verified=verified)
        profile = tcq.FILES[0]
        with self.paths[0].open("rb") as f:
            tensors = dict(tcq._read_ordered(f, profile, verified, Mock()))
        self.assertEqual(tensors["language_model.lm_head.weight"].tolist(), [[1, 4294967295]])
        self.assertEqual(tensors["scale"].tolist(), [1.25])
        self.assertTrue(all(v.flags.owndata and not v.flags.writeable for v in tensors.values()))
        with self.paths[0].open("rb") as f, patch.object(os, "preadv", return_value=1), \
                self.assertRaisesRegex(OSError, "Short uncached"):
            dict(tcq._read_ordered(f, profile, verified, Mock()))

    def test_reject_size_length_or_digest_before_parsing(self):
        path = self.paths[0]
        data = path.read_bytes()
        for bad in (data[:-1], b"\xff" * 8 + data[8:], data[:8] + b"!" + data[9:]):
            path.write_bytes(bad)
            with patch.object(tcq.json, "loads") as parse:
                with self.assertRaisesRegex(ValueError, "size|header"), tcq.open_tensors(self.directory):
                    self.fail("unverified tensor metadata accepted")
                parse.assert_not_called()


class DraftFileTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.cache / "dflash2-mlx4"
        self.directory.mkdir()
        self.path = self.directory / "model.safetensors"
        self.profile = shard(self.path, {
            "candidate_selector.predecessor_codebook.weight": {
                "dtype": "BF16", "shape": [1, 2], "data_offsets": [0, 4]},
            "fc.weight": {"dtype": "U32", "shape": [1, 1], "data_offsets": [4, 8]},
        }, struct.pack("<HHI", 0x3F80, 0xBF80, 0xABCD1234))
        self.enterContext(patch.object(tcq, "DRAFT", self.profile))

    def test_draft_prepares_only_the_assistant_at_the_same_rate_limit(self):
        for download in (False, True):
            verified, messages = {}, []
            report = messages.append
            with self.subTest(download=download), patch.object(tcq.models, "acquire", return_value=self.path) as get:
                directory = tcq.prepare(self.cache, draft=True, download=download, report=report, verified=verified)
                self.assertEqual(directory, self.directory)
                get.assert_called_once_with(self.directory, self.profile, download=download,
                                            report=report, rate_limit=8_000_000)
                self.assertEqual(set(verified), {"model.safetensors"})
                self.assertIn("DFlash2", messages[0])

    def test_draft_bad_digest_is_never_verified(self):
        verified = {}
        original = self.path.read_bytes()
        self.path.write_bytes(original[:-1] + b"x")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            tcq.prepare(self.cache, draft=True, verified=verified, report=[].append)
        self.assertEqual(verified, {})

    def test_draft_rejects_identical_replacement_before_mapping(self):
        verified = {}
        tcq.prepare(self.cache, draft=True, verified=verified, report=[].append)
        replacement = self.directory / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        with patch.object(tcq.json, "loads") as parse, \
                self.assertRaisesRegex(ValueError, "changed after verification"), \
                tcq.open_tensors(self.directory, verified, draft=True):
            self.fail("accepted a new assistant inode")
        parse.assert_not_called()

    @unittest.skipUnless(find_spec("numpy"), "NumPy required for mapped assistant weights")
    def test_draft_maps_packed_weights_and_keeps_sparse_codebook_view(self):
        verified = {}
        tcq.prepare(self.cache, draft=True, verified=verified, report=[].append)
        with tcq.open_tensors(self.directory, verified, draft=True) as tensors:
            self.assertEqual(len(tensors), 2)
            self.assertEqual(tensors["fc.weight"].tolist(), [[0xABCD1234]])
            table = tensors["candidate_selector.predecessor_codebook.weight"]
            self.assertFalse(table.flags.writeable)
            self.assertFalse(table.flags.owndata)
        self.assertEqual(tensors, {})
        self.assertEqual(table.tolist(), [[0x3F80, 0xBF80]])
