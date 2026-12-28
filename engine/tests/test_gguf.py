# SPDX-License-Identifier: Apache-2.0
"""No CUDA, network, third-party packages or actual weights required."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into
import tempfile
import unittest
from unittest.mock import patch

from ze import gguf


def text(value):
    raw = value.encode()
    return pack("<Q", len(raw)) + raw


class CatalogTests(unittest.TestCase):
    def test_release(self):
        self.assertEqual(set(gguf.PROFILES), {"IQ3_S", "IQ3_XXS", "IQ2_XS", "L3", "Q4_K"})
        for key, spec in gguf.PROFILES.items():
            with self.subTest(key=key):
                self.assertIs(gguf.profile(key.lower()), spec)
                self.assertEqual(len(spec.tensors), 731 if spec.role == "target" else 81)
                self.assertTrue(spec.url.endswith("/" + spec.filename))
                self.assertRegex(spec.url, r"^https://huggingface\.co/.+/resolve/[0-9a-f]{40}/")
                self.assertEqual(len(bytes.fromhex(spec.sha256)), 32)
                self.assertEqual(len(bytes.fromhex(spec.header_sha256)), 32)
                self.assertEqual(spec.tensor_bytes + spec.data_offset, spec.size)
                pos = spec.data_offset
                for tensor in spec.tensors:
                    self.assertEqual(tensor.offset, pos)
                    pos += tensor.nbytes
        with self.assertRaises(gguf.GGUFError):
            gguf.profile("random")
        with self.assertRaises(TypeError):
            gguf.PROFILES["X"] = None

    def test_known_storage(self):
        head = gguf.profile("IQ2_XS").tensor("output.weight")
        self.assertEqual((head.shape, head.type, head.nbytes), ((6656, 202048), 11, 577857280))
        for key in ("IQ2_XS", "IQ3_S", "IQ3_XXS"):
            spec = gguf.profile(key)
            self.assertEqual(spec.tensor("token_embd.weight").nbytes, 2689662976)
        self.assertEqual(gguf.profile("Q4_K").tensor("fc.weight").shape, (33280, 6656, 1, 1))
        self.assertEqual(gguf.profile("L3").tensor("fc.weight").shape, (33280, 6656))
        self.assertEqual(gguf.profile("Q4_K").size, 1645665280)
        self.assertEqual(gguf.profile("L3").size, 903473312)


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "example.gguf"
        self.meta = (b"GGUF" + pack("<IQQ", 3, 2, 3)
                     + text("general.architecture") + pack("<I", 8) + text("muse-glimmer")
                     + text("general.alignment") + pack("<II", 4, 32)
                     + text("tokens") + pack("<IIQ", 9, 8, 2) + text("abc") + text("def"))
        desc = text("first") + pack("<IQIQ", 1, 8, 0, 0)
        header = self.meta + desc + text("other") + pack("<IQIQ", 1, 8, 0, 32)
        self.header = header + bytes(-len(header) % 32)
        self.body = bytes(range(64))
        self.path.write_bytes(self.header + self.body)
        offset = len(self.header)
        self.spec = gguf.Profile("TEST", "target", self.path.name, offset + 64,
                                 sha256(self.header + self.body).hexdigest(), "", offset,
                                 sha256(self.header).hexdigest(), (
                                     gguf.Tensor("first", (8,), 0, offset, 32),
                                     gguf.Tensor("other", (8,), 0, offset + 32, 32),
                                 ))
        self.enterContext(patch.object(gguf, "PROFILES", {"TEST": self.spec}))

    def test_open_verified(self):
        self.assertEqual(gguf.verify(self.path), self.spec)
        self.assertEqual(gguf.inspect_header(self.header, "test"), self.spec)
        with gguf.open_verified(self.path, "test") as stream:
            self.assertEqual(stream.read("other", 9, 12), self.body[41:53])
            for start, count in ((-1, 1), (0, -1), (30, 3), (33, 0)):
                with self.assertRaises(gguf.GGUFError):
                    stream.read("first", start, count)
            with self.assertRaises(KeyError):
                stream.read("missing", 0, 1)
        with self.assertRaises(ValueError):
            stream.read("first", 0, 1)

    def test_digest_required_even_when_directory_is_good(self):
        self.path.write_bytes(self.header + bytes(64))
        self.assertEqual(gguf.inspect(self.path), self.spec)
        with self.assertRaisesRegex(gguf.GGUFError, "SHA-256"):
            gguf.verify(self.path)
        with self.assertRaisesRegex(gguf.GGUFError, "SHA-256"):
            with gguf.open_verified(self.path):
                self.fail("opened damaged weights")

    def test_truncated_extra_unknown_and_header_only(self):
        for size in (0, len(self.header), self.spec.size - 1, self.spec.size + 1):
            self.path.write_bytes(bytes(size))
            for key in ("TEST", None):
                with self.assertRaises(gguf.GGUFError):
                    gguf.verify(self.path, key)
        with self.assertRaises(gguf.GGUFError):
            gguf.inspect_header(self.header + b"x", "TEST")

    def test_malformed_even_with_matching_header_digest(self):
        desc = len(self.meta) + len(text("first"))
        for location, fmt, value in (
            (4, "I", 2), (8, "Q", 731), (16, "Q", 900), (24, "Q", 2**64 - 1),
            (self.header.index(b"tokens") + 6, "I", 60),
            (self.header.index(b"tokens") + 14, "Q", 2**64 - 1),
            (self.header.index(b"muse-glimmer"), "B", 0),
            (self.header.index(b"other"), "5s", b"first"),
            (desc, "I", 0), (desc, "I", 5), (desc + 4, "Q", 0),
            (desc + 4, "Q", 2**64 - 1), (desc + 12, "I", 999),
            (desc + 12, "I", 17), (desc + 16, "Q", 3), (desc + 16, "Q", 32),
            (desc + 16, "Q", 2**64 - 1),
        ):
            with self.subTest(location=location, value=value):
                bad = bytearray(self.header)
                pack_into("<" + fmt, bad, location, value)
                altered = replace(self.spec, header_sha256=sha256(bad).hexdigest())
                with patch.object(gguf, "PROFILES", {"TEST": altered}):
                    with self.assertRaises(gguf.GGUFError):
                        gguf.inspect_header(bad, "TEST")

    def test_opaque_metadata_is_pinned(self):
        changed = self.header.replace(b"abc", b"ABC")
        with self.assertRaisesRegex(gguf.GGUFError, "revision"):
            gguf.inspect_header(changed, "TEST")

    def test_changed_file_rejected(self):
        with patch("os.path.samestat", return_value=False):
            with self.assertRaisesRegex(gguf.GGUFError, "changed"):
                gguf.verify(self.path, "TEST")


if __name__ == "__main__":
    unittest.main()
