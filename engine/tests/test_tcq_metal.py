# SPDX-License-Identifier: Apache-2.0
"""TCQ2 admission and an opt-in numerical check on small synthetic tiles."""
from contextlib import nullcontext
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ze import metal, plan, tcq_files, tcq_metal


class TCQTests(unittest.TestCase):
    def test_config_is_opt_in(self):
        for attrs in (dict(backend="tcq"), dict(target="TCQ2"), dict(backend="metal", target="TCQ2"),
                      dict(backend="tcq", target="TCQ2", context=8192),
                      dict(backend="tcq", target="TCQ2", target_path="other"),
                      dict(backend="tcq", target="TCQ2", draft_block=3),
                      dict(backend="tcq", target="TCQ2", tcq_cache=53),
                      dict(backend="tcq", target="TCQ2", draft_block=4, vision=True),
                      dict(backend="tcq", target="TCQ2", tcq_cache=1, vision=True),
                      dict(draft_block=2), dict(tcq_cache=1),
                      dict(backend="tcq", target="TCQ2", gpu_layers=4)):
            with self.subTest(attrs=attrs), self.assertRaises(ValueError):
                metal.Config(**attrs)
        cfg = metal.Config(backend="tcq", target="TCQ2")
        self.assertTrue(cfg.mixed)
        with patch.object(metal, "_check_platform"), patch.object(tcq_files, "prepare") as prepare, \
             patch.object(plan, "detect", return_value=plan.Device("M1", 16384, 3723, unified=True)), \
             patch.object(metal, "_runtime") as runtime, self.assertRaisesRegex(ValueError, "3724"):
            with metal.open_apple(cfg, report=lambda _: None):
                self.fail("Recheck memory before loading MLX")
        prepare.assert_called_once()
        runtime.assert_not_called()

    def test_tcq_prepares_only_the_requested_cpu_projector(self):
        for vision in (False, True):
            cfg = metal.Config(backend="tcq", target="TCQ2", vision=vision)
            with self.subTest(vision=vision), patch.object(tcq_files, "prepare") as prepare, \
                 patch.object(metal.apple_vision, "prepare") as projector, \
                 patch.object(metal.gguf, "verify") as gguf_verify:
                self.assertIs(metal.prepare(cfg, report=print), prepare.return_value)
                gguf_verify.assert_not_called()
                if vision:
                    projector.assert_called_once_with(cfg.cache, download=False, report=print)
                else:
                    projector.assert_not_called()

    def test_static_and_streamed_weight_budget(self):
        # Shapes only. Each synthetic layer contains eight equal projections.
        size = 14 * plan.MIB
        fixed = 612 * plan.MIB
        tensors = {f"language_model.model.layers.{i}.proj{j}.trellis": SimpleNamespace(nbytes=size)
                   for i in range(52) for j in range(8)}
        tensors["head"] = SimpleNamespace(nbytes=fixed)
        remainder = plan.TCQ_TENSOR_BYTES - 52 * 8 * size - fixed
        tensors["language_model.model.embed_tokens.weight"] = SimpleNamespace(nbytes=remainder)
        self.assertEqual(tcq_metal.check_budget(tensors), fixed + 8 * size * tcq_metal.GROUP)
        with patch.object(plan, "TCQ_GPU_WEIGHTS_MIB", 712), self.assertRaisesRegex(ValueError, "plan"):
            tcq_metal.check_budget(tensors)
        key = "language_model.model.layers.0.proj0.trellis"
        tensors["unexpected"] = tensors.pop(key)
        with self.assertRaisesRegex(ValueError, "projection"):
            tcq_metal.check_budget(tensors)
        del tensors["unexpected"]
        with self.assertRaisesRegex(ValueError, "inventory"):
            tcq_metal.check_budget(tensors)

    def test_invalid_geometry_rejected_before_dispatch(self):
        mx = SimpleNamespace(uint32="u32")
        scales = SimpleNamespace(shape=(256,))
        x = SimpleNamespace(shape=(1, 256))
        for shape in ((8, 16, 2, 20), (8, 16, 3, 16), (8, 15, 2, 16), (7, 16, 2, 16)):
            packed = SimpleNamespace(shape=shape, dtype=mx.uint32)
            with self.subTest(shape=shape), self.assertRaisesRegex(ValueError, "layout"):
                tcq_metal.project(mx, x, packed, scales, scales)

    def test_residency_cap_is_independent_of_available_file_pages(self):
        mx = Mock(cpu="cpu", gpu="gpu")
        mx.default_device.return_value = mx.cpu
        mx.get_active_memory.return_value = 0
        mx.get_cache_memory.return_value = 0
        mx.stream.return_value = nullcontext()
        mx.device_info.return_value = dict(memory_size=16384 * plan.MIB,
                                           max_recommended_working_set_size=12000 * plan.MIB)
        tensors = {f"language_model.model.layers.{i}.p{j}.trellis": SimpleNamespace(nbytes=15122432)
                   for i in range(52) for j in range(8)}
        for draft, free, expected in ((False, 9000, 21), (True, 9000, 4), (False, 2300, 0)):
            with self.subTest(draft=draft, free=free), patch.object(plan, "output"), \
                    patch.object(plan, "_apple_available", return_value=free), \
                    patch.object(tcq_metal, "check_budget", return_value=704 * plan.MIB):
                held = {}
                mx.reset_mock()
                selected = plan.choose(plan.Device("M1", 16384, 9000, unified=True),
                                       backend="tcq", draft="MLX4" if draft else None)
                n = tcq_metal.cache_layers(mx, tensors, held, 52, Mock(), selected)
                self.assertEqual((n, len(held), mx.array.call_count), (expected, expected*8, expected*8))

    @unittest.skipUnless(os.environ.get("ZE_TEST_TCQ_METAL") == "1", "requires Apple Metal")
    def test_packed_projection_against_dense_reference(self):
        import mlx.core as mx
        import numpy as np

        rng = np.random.default_rng(907)
        codes = rng.integers(0, 2**32, (4, 16, 2, 16), dtype=np.uint32)
        # Construct the 65536-state PAIR1 dictionary independently on the host.
        state = np.arange(65536, dtype=np.uint32) * np.uint32(0x3B22BE15)

        def values(bits, mask):
            parts = (bits & np.uint32(mask)).view(np.float16).reshape(-1, 2)
            return (parts[:, 0] + parts[:, 1]).astype(np.float32) * 4096

        lut = np.stack((values(state, 0x8ED78C13),
                        values((state << 3) | (state >> 29), 0x8ECE8C03)), axis=1)
        words = codes.transpose(0, 2, 1, 3).reshape(-1, 16, 16)
        dense = np.empty((8, 16, 16, 16), np.float32)
        for j in range(8):
            window = ((np.roll(words, 1, axis=-1) << (4 * (j + 1))) | (words >> (28 - 4 * j)))
            for i in range(16):
                col = i // 2 + (j % 4 // 2) * 8
                row = 4 * (i % 2) + 2 * (j // 4) + 8 * (j % 2)
                dense[:, col, :, row:row+2] = lut[window[:, :, i] & 65535]
        weights = dense.reshape(128, 256).T
        x = rng.standard_normal((128, 256), dtype=np.float32)
        suh = rng.standard_normal(256, dtype=np.float32)
        svh = rng.standard_normal(128, dtype=np.float32)
        h = np.ones((1, 1), dtype=np.float32)
        for _ in range(7):
            h = np.block([[h, h], [h, -h]])
        h *= 128 ** -0.5
        rotated = ((x * suh).reshape(-1, 128) @ h).reshape(x.shape)
        expected = ((rotated @ weights) @ h) * svh
        with mx.stream(mx.gpu):
            for n in (1, 4, 5, 8, 9, 17, 128):
                y = tcq_metal.project(mx, mx.array(x[:n]), mx.array(codes), mx.array(suh), mx.array(svh))
                error = np.linalg.norm(np.asarray(y) - expected[:n]) / np.linalg.norm(expected[:n])
                self.assertLess(error, 1e-5, f"{n} rows")
            # A wide projection with >8 rows switches from 16 to 4
            # partitions. Tile the small reference, vary output scales,
            # and use an unaligned read-only source like the second shard.
            wide = np.tile(codes, (32, 1, 1, 1))
            unaligned = np.frombuffer(b"\0" + wide.tobytes(), np.uint32, offset=1).reshape(wide.shape)
            gain = np.arange(1, 33, dtype=np.float32)
            scales = (gain[:, None] * svh).reshape(-1)
            ref = (expected[:17, None, :] * gain[None, :, None]).reshape(17, -1)
            y = tcq_metal.project(mx, mx.array(x[:17]), mx.array(unaligned), mx.array(suh), mx.array(scales))
            self.assertLess(np.linalg.norm(np.asarray(y) - ref) / np.linalg.norm(ref), 1e-5)
