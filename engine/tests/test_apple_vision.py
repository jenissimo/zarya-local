# SPDX-License-Identifier: Apache-2.0
"""CPU image planning and projector verification without MLX, weights or network."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ze import apple_vision as av, vision


def image(width, height, pixels=b""):
    # Grid planning must only need the dimensions, even for a very wide image.
    return vision.Image(width, height, pixels, b"image-key")


class ImageGridTests(unittest.TestCase):
    def test_dynamic_budget_and_skipping_cached_rows(self):
        tokenizer = SimpleNamespace(get_vocab=lambda: {
            "<|patch|>": 8, "<|image_start|>": 9, "<|image_end|>": 10,
        })
        pictures = [image(896, 896), image(112, 56)]
        ids, batch = av.expand(tokenizer, [1, 8, 2, 8, 3], pictures, 49, 10)
        self.assertEqual(batch.cap, 16)
        self.assertEqual(batch.counts, [16, 8])
        self.assertEqual(ids, [1, 9] + [8]*16 + [10, 2, 9] + [8]*8 + [10, 3])
        self.assertEqual(batch.positions, [2, 21])
        with patch.object(av, "encode", return_value=["rows"]) as encode:
            self.assertEqual(av.embeddings("path", batch, 30), [])
            encode.assert_not_called()
            self.assertEqual(av.embeddings("path", batch, 23), [(-2, "rows")])
            encode.assert_called_once_with("path", [pictures[1]], max_tokens=16)
        with self.assertRaisesRegex(ValueError, "placeholder"):
            av.expand(tokenizer, [1, 8, 3], pictures, 49, 10)
        with self.assertRaisesRegex(ValueError, "exhausted"):
            av.expand(tokenizer, [1, 8, 2, 8, 3], pictures, 9, 1)

    def test_visual_rows_cross_chunk_boundaries(self):
        writes = []
        class Features:
            shape = (4, 6656)
            def __getitem__(self, region):
                return SimpleNamespace(astype=lambda dtype: (region, dtype))
        class Table:
            dtype = "half"
            def __setitem__(self, region, values):
                writes.append((region, values))
        table = Table()
        model = SimpleNamespace(embed_tokens=lambda tokens: table)
        tokens = SimpleNamespace(shape=(1, 3))
        features = [(2, Features())]
        for start in (0, 3):
            self.assertEqual(av.inject(model, tokens, start, features), {"inputs_embeds": table})
        self.assertEqual(av.inject(model, tokens, 6, features), {})
        self.assertEqual(writes, [
            ((0, slice(2, 3)), (slice(0, 1), "half")),
            ((0, slice(0, 3)), (slice(1, 4), "half")),
        ])

    def test_square_and_small_images(self):
        self.assertEqual(av._grid(image(896, 896), 256), (16, 16))
        self.assertEqual(av.sizes([image(896, 896)], max_tokens=1024), [1024])
        self.assertEqual(av.sizes([image(28, 28), image(1, 1), image(56, 56)]), [1, 1, 4])
        # Equally good square aspect ratios choose the larger fitting grid.
        self.assertEqual(av._grid(image(42, 42), 4), (2, 2))

    def test_grid_uses_28_pixel_cells_and_preserves_orientation(self):
        self.assertEqual(av._grid(image(112, 56), 256), (2, 4))
        self.assertEqual(av._grid(image(56, 112), 256), (4, 2))
        self.assertEqual(av._grid(image(896, 448), 128), (8, 16))

    def test_panorama_never_exceeds_per_image_budget(self):
        for limit in (1, 7, 64, 256):
            with self.subTest(limit=limit):
                self.assertEqual(av._grid(image(100_000, 1), limit), (1, limit))
                self.assertEqual(av._grid(image(1, 100_000), limit), (limit, 1))

    def test_independent_limits_and_no_boundary_tokens(self):
        images = [image(896, 896), image(28, 56), image(1, 100_000), image(84, 28)]
        self.assertEqual(av.sizes(images, max_tokens=64), [64, 2, 64, 3])
        self.assertEqual(av.sizes([image(56, 56)] * 8, max_tokens=1), [1] * 8)
        self.assertEqual(av.sizes([]), [])
        self.assertEqual(av.encode(Path("unused.gguf"), []), [])

    def test_invalid_limits_dimensions_and_pixel_data(self):
        for value in (0, -1, 1025, 1.5, True):
            with self.subTest(limit=value), self.assertRaisesRegex(ValueError, "tokens"):
                av.sizes([image(28, 28)], max_tokens=value)
        for width, height in ((0, 12), (2, -1), (8_000_001, 1), (True, 5), (5, 1.5)):
            with self.subTest(size=(width, height)), self.assertRaisesRegex(ValueError, "dimensions"):
                av.sizes([image(width, height)])
        with self.assertRaisesRegex(ValueError, "eight images"):
            av.sizes([image(28, 28)] * 9)
        with self.assertRaisesRegex(ValueError, "RGB"):
            av.encode(Path("unused.gguf"), [image(1, 1, b"ab")])


class ProjectorTests(unittest.TestCase):
    def setUp(self):
        cache = self.enterContext(tempfile.TemporaryDirectory())
        self.cache = Path(cache)
        self.data = b"GGUF fixture"
        self.profile = replace(av.PROFILE, size=len(self.data),
                               sha256=hashlib.sha256(self.data).hexdigest())
        self.path = self.cache / "gguf" / self.profile.filename
        self.path.parent.mkdir()
        self.path.write_bytes(self.data)
        self.enterContext(patch.object(av, "PROFILE", self.profile))
        self.enterContext(patch.object(av, "_verified", None))
        self.acquire = self.enterContext(patch.object(av.models, "acquire", return_value=self.path))
        self.messages = []

    def test_prepare_is_offline_by_default_and_download_is_capped(self):
        for download in (False, True):
            with self.subTest(download=download):
                options = {"download": True} if download else {}
                path = av.prepare(self.cache, report=self.messages.append, **options)
                self.assertEqual(path, self.path)
                self.acquire.assert_called_with(self.cache / "gguf", self.profile,
                                                download=download, report=self.messages.append,
                                                rate_limit=8_000_000)
                self.assertIn("SHA-256", self.messages[-1])

    def test_prepare_checks_exact_size_and_full_digest(self):
        for content, error in ((self.data[:-1], "size"), (self.data + b"x", "size"),
                               (self.data[:-1] + b"x", "SHA-256")):
            with self.subTest(content=content), self.assertRaisesRegex(ValueError, error):
                self.path.write_bytes(content)
                av.prepare(self.cache, report=self.messages.append)

    def test_encode_detects_replacement_after_prepare_before_import(self):
        av.prepare(self.cache, report=self.messages.append)
        replacement = self.path.with_suffix(".replacement")
        replacement.write_bytes(b"x" * len(self.data))
        replacement.replace(self.path)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            av.encode(self.path, [image(1, 1, b"rgb")])
        self.acquire.assert_called_once()


if __name__ == "__main__":
    unittest.main()
