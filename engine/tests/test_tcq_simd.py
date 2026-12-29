# SPDX-License-Identifier: Apache-2.0
"""Short-row Metal projection checks. The optional GPU comparison uses small tiles."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ze import tcq_simd


class ShortRowsTests(unittest.TestCase):
    def test_geometry_and_row_limits(self):
        mx = SimpleNamespace(uint32="uint", float32="float")
        code = SimpleNamespace(dtype="uint", shape=(8, 32, 2, 16))
        left = SimpleNamespace(shape=(512,))
        right = SimpleNamespace(shape=(256,))
        calls = []

        def kernel(**kwargs):
            calls.append(kwargs)
            return [kwargs["output_shapes"][0]]

        with patch.object(tcq_simd, "_kernels", return_value=(kernel, kernel, kernel)):
            for n in (0, 5):
                x = SimpleNamespace(dtype="half", shape=(1, n, 512), size=n * 512)
                with self.assertRaisesRegex(ValueError, "1 to 4"):
                    tcq_simd.project(mx, x, code, left, right)
            with self.assertRaisesRegex(ValueError, "layout"):
                tcq_simd.project(mx, x, code, right, left)
            self.assertEqual(calls, [])
            self._check_shapes(mx, left, calls, 256)
            self._check_shapes(mx, left, calls, 4096)

    def _check_shapes(self, mx, left, calls, out):
        code = SimpleNamespace(dtype="uint", shape=(out // 32, 32, 2, 16))
        right = SimpleNamespace(shape=(out,))
        for n in (1, 2, 3, 4):
            calls.clear()
            x = SimpleNamespace(dtype="half", shape=(1, n, 512), size=n * 512)
            self.assertEqual(tcq_simd.project(mx, x, code, left, right), (1, n, out))
            self.assertEqual([c["grid"] for c in calls], [(128, n, 1), (out, 16, 1), (out // 4, n, 1)])
            self.assertEqual([c["output_dtypes"][0] for c in calls], ["float", "float", "half"])
            _, gemv, finish = calls
            planes = 16 if n == 1 or out == 256 else 1
            self.assertEqual(gemv["threadgroup"], (32, 16 // planes, 1))
            self.assertEqual(dict(gemv["template"])["PARTS"], 16)
            self.assertEqual(dict(gemv["template"])["LOCAL"], 16 // planes)
            self.assertEqual(gemv["output_shapes"], [(planes, n, out)])
            self.assertEqual(dict(finish["template"])["PARTS"], planes)

    @unittest.skipUnless(os.environ.get("ZE_TEST_TCQ_METAL") == "1", "requires Apple Metal")
    def test_packed_projection_matches_reference(self):
        for out in (256, 4096):
            with self.subTest(out=out):
                self._check_projection(out)

    def _check_projection(self, out):
        import mlx.core as mx
        import numpy as np
        from ze import tcq_metal

        rng = np.random.default_rng(151)
        codes = rng.integers(0, 2**32, size=(out // 32, 32, 2, 16), dtype=np.uint32)
        x = rng.standard_normal((1, 4, 512), dtype=np.float32)
        with mx.stream(mx.gpu):
            code = mx.array(codes)
            left = mx.array(rng.standard_normal(512, dtype=np.float32))
            right = mx.array(rng.standard_normal(out, dtype=np.float32))
            for dtype, limit in ((mx.float32, 1e-5), (mx.float16, 1e-3)):
                # Five rows force the original path even after integration.
                batch = mx.array(np.concatenate((x, x[:, :1]), axis=1)).astype(dtype)
                expected = tcq_metal.project(mx, batch, code, left, right)
                expected = np.asarray(expected.astype(mx.float32))
                singles = np.concatenate([
                    np.asarray(tcq_simd.project(mx, batch[:, i:i+1], code, left, right))
                    for i in range(4)
                ], axis=1)
                for n in (1, 2, 3, 4):
                    with self.subTest(n=n, dtype=dtype):
                        got = tcq_simd.project(mx, batch[:, :n], code, left, right)
                        self.assertEqual(got.dtype, dtype)
                        self.assertEqual(got.shape, (1, n, out))
                        self.assertEqual(np.asarray(got).tobytes(), singles[:, :n].tobytes())
                        actual = np.asarray(got.astype(mx.float32))
                        ref = expected[:, :n]
                        self.assertLess(np.linalg.norm(actual - ref) / np.linalg.norm(ref), limit)
