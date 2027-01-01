# SPDX-License-Identifier: Apache-2.0
"""Read-only TCQ2 projection cache. No model files required."""
from contextlib import nullcontext
import hashlib
import mmap
from pathlib import Path
import os
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from ze import metal, plan, tcq_draft, tcq_files, tcq_mapped as mapped


class MappedConfigTests(unittest.TestCase):
    def test_incompatible_options(self):
        with self.assertRaisesRegex(ValueError, "requires mapped"):
            metal.Config(backend="tcq", target="TCQ2", tcq_warm_embeddings=True)
        for opts in (dict(tcq_resident=True), dict(vision=True), dict(tcq_cache=20),
                     dict(draft_block=4, tcq_warm_embeddings=True), dict(tcq_mapped_layers=0),
                     dict(tcq_window=True, draft_block=6), dict(tcq_window=True, tcq_mapped_layers=36),
                     dict(tcq_window=1, tcq_mapped_layers=36, draft_block=6),
                     dict(tcq_mapped=1), dict(backend="cpu", target="IQ2_XS")):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                metal.Config(**(dict(backend="tcq", target="TCQ2", tcq_mapped=True) | opts))

    def test_drafter_preparation_packs_only_when_requested(self):
        for mapped_draft in (False, True):
            cfg = metal.Config(backend="tcq", target="TCQ2", tcq_mapped=mapped_draft, draft_block=4)
            with patch.object(tcq_files, "prepare") as verify, patch.object(mapped, "prepare") as pack, \
                    patch.object(metal.apple_split, "MemoryGuard"):
                metal.prepare(cfg)
                self.assertEqual(verify.call_count, 2)
                self.assertTrue(verify.call_args.kwargs["draft"])
                self.assertEqual(verify.call_args.kwargs["uncached"], mapped_draft)
                self.assertEqual(pack.call_count, 2 if mapped_draft else 0)
                if mapped_draft:
                    self.assertTrue(pack.call_args.kwargs["draft"])


class MappedTests(unittest.TestCase):
    def setUp(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("Requires NumPy")
        self.np = np
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tensors = {
            f"language_model.model.layers.0.{name}.trellis":
                np.full((8, 32, 2, 16), i, dtype=np.uint32)
            for i, name in enumerate(mapped._PROJECTIONS)
        }
        payload = b"".join(a.tobytes() for a in self.tensors.values())
        self.assertEqual(len(payload) % mmap.PAGESIZE, 0)
        profile = tcq_files._file("trellis-v1.bin", len(payload), hashlib.sha256(payload).hexdigest())
        self.enterContext(patch.object(plan, "TCQ_LAYERS", 1))
        self.enterContext(patch.object(plan, "TCQ_LAYER_BYTES", len(payload)))
        self.enterContext(patch.object(mapped, "PACK", profile))
        self.enterContext(patch.object(tcq_files, "_uncached"))
        self.enterContext(patch.object(tcq_files, "open_tensors", return_value=nullcontext(self.tensors)))
        self.enterContext(patch.object(mapped.shutil, "disk_usage", return_value=SimpleNamespace(free=8 << 30)))
        self.path = self.tmp / profile.filename
        self.mx = SimpleNamespace(default_device=lambda: "cpu", cpu="cpu", gpu="gpu",
                                  stream=lambda _: nullcontext(), uint32=np.uint32,
                                  device_info=lambda: dict(max_recommended_working_set_size=12 << 30),
                                  from_dlpack=lambda a, *, copy: np.asarray(a) if not copy else a.copy())
        self.guard = Mock()
        self.verified = {}
        self.selected = SimpleNamespace(required_free_mib=8777, tcq_mapped=True, tcq_mapped_layers=1)

    def prepare(self):
        if not hasattr(os, "O_NOFOLLOW"):
            self.skipTest("Projection pack opening requires POSIX no-follow support")
        mapped.prepare(self.tmp, self.verified, self.guard, [].append)

    def load(self):
        return mapped.load(self.tmp, self.verified, self.tensors, self.mx, self.guard, self.selected)

    def test_persistent_read_only_pack(self):
        self.prepare()
        with patch.object(mapped, "_build", side_effect=AssertionError):
            self.prepare()
        codes = self.load()
        self.assertEqual(set(codes), set(self.tensors))
        for key, a in codes.items():
            self.assertFalse(a.flags.writeable)
            self.assertEqual(a.ctypes.data % mmap.PAGESIZE, 0)
            self.np.testing.assert_array_equal(a, self.tensors[key])

    def test_mapped_prefix_retains_only_requested_views(self):
        tail = {k.replace("layers.0.", "layers.1."): v.copy() for k, v in self.tensors.items()}
        self.tensors.update(tail)
        payload = b"".join(a.tobytes() for a in self.tensors.values())
        profile = tcq_files._file("trellis-v1.bin", len(payload), hashlib.sha256(payload).hexdigest())
        with patch.object(plan, "TCQ_LAYERS", 2), patch.object(mapped, "PACK", profile):
            self.prepare()
            codes = self.load()
            self.assertEqual(len(codes), 8)
            self.assertFalse(tail.keys() & codes.keys())
            for key, original in tail.items():
                view = self.tensors[key]
                self.assertFalse(view.flags.writeable)
                self.assertIsInstance(view, self.np.memmap)
                self.np.testing.assert_array_equal(view, original)
            self.selected.tcq_window = True
            with self.assertRaisesRegex(ValueError, "matching plan"):
                self.load()
            frames = {}
            self.mx.eval = lambda arrays: None
            codes = mapped.load(self.tmp, self.verified, self.tensors, self.mx, self.guard,
                                self.selected, frames=frames)
            window = mapped.LayerWindow(self.mx, self.tensors, codes, frames)
            key = next(iter(tail))
            with self.assertRaisesRegex(RuntimeError, "Missing"):
                window.get(key)
            window.start(1)
            with self.assertRaisesRegex(RuntimeError, "still in use"):
                window.start(1)
            self.assertIs(window.get(next(iter(codes))), next(iter(codes.values())))
            self.assertEqual(window.get(key).ctypes.data, frames[1].ctypes.data)
            window.finish(1)
            self.assertFalse(window.active)
            self.assertEqual(window.bytes, plan.TCQ_LAYER_BYTES)
            self.mx.from_dlpack = lambda a, **_: a.copy()
            with self.assertRaisesRegex(ValueError, "failed to share"):
                window.start(1)
            self.assertFalse(window.active)

    @unittest.skipUnless(os.getenv("ZE_TEST_TCQ_METAL") == "1", "requires Apple Metal")
    def test_metal_window_reuses_file_views_after_sync(self):
        import mlx.core as mx
        from ze import tcq_simd

        self.tensors.update({k.replace("layers.0.", "layers.1."): a.copy()
                             for k, a in self.tensors.items()})
        payload = b"".join(a.tobytes() for a in self.tensors.values())
        profile = tcq_files._file("trellis-v1.bin", len(payload), hashlib.sha256(payload).hexdigest())
        with patch.object(plan, "TCQ_LAYERS", 2), patch.object(mapped, "PACK", profile), mx.stream(mx.cpu):
            self.prepare()
            self.mx = mx
            self.selected.tcq_window = True
            frames = {}
            codes = mapped.load(self.tmp, self.verified, self.tensors, mx, self.guard,
                                self.selected, frames=frames)
            window = mapped.LayerWindow(mx, self.tensors, codes, frames)
            prefix = list(codes)[-1]
            suffix = prefix.replace("layers.0.", "layers.1.")
            for _ in range(3):
                window.start(1)
                with mx.stream(mx.gpu):
                    def project(key):
                        return tcq_simd.project(mx, mx.ones((4, 512)), window.get(key),
                                                mx.ones((512,)), mx.ones((256,)))
                    want, got = project(prefix), project(suffix)
                    mx.eval(want, got)
                    mx.synchronize(mx.gpu)
                    self.assertTrue(mx.array_equal(want, got).item())
                window.finish(1)
            self.assertFalse(window.active)
            self.assertEqual(window.bytes, 3 * plan.TCQ_LAYER_BYTES)

    def test_draft_pack_contains_only_the_46_packed_matrices(self):
        # The complete layout can be checked without allocating a model.
        tensors = {}
        for k, (size, shape) in tcq_draft._layout().items():
            tensors[k] = SimpleNamespace(
                shape=shape, ndim=len(shape), dtype=self.np.dtype(f"<u{size}"),
                flags=SimpleNamespace(c_contiguous=True), nbytes=size * int(self.np.prod(shape)))
        rows = list(mapped._layout(tensors, mapped.DRAFT_PACK))
        self.assertEqual(len(rows), 46)
        self.assertEqual([k for k, _, _ in rows], sorted(k for k, a in tensors.items()
                                                        if a.dtype.itemsize == 4))
        self.assertTrue(all(pos % mmap.PAGESIZE == 0 for _, _, pos in rows))
        self.assertEqual(sum(a.nbytes for _, a, _ in rows), 1_333_329_920)
        del tensors["fc.weight"]
        with self.assertRaisesRegex(ValueError, "inventory"):
            list(mapped._layout(tensors, mapped.DRAFT_PACK))

    @unittest.skipUnless(hasattr(mmap, "MADV_RANDOM") and hasattr(mmap.mmap, "madvise"),
                         "mmap access hints unavailable")
    def test_sparse_hint_is_limited_to_cpu_file_views(self):
        self.prepare()
        raw = self.np.memmap(self.path, dtype=self.np.uint8, mode="r")
        table = self.np.ndarray((4, 256), dtype=self.np.uint16, buffer=raw, offset=mmap.PAGESIZE + 24)
        self.assertTrue(mapped.sparse_rows(table))
        self.assertFalse(mapped.sparse_rows(table.copy()))
        self.assertFalse(mapped.sparse_rows(table[:, ::2]))

    def test_table_warmup_requires_memory_and_guard(self):
        data = next(iter(self.tensors.values()))
        with patch.object(plan, "TCQ_EMBEDDING_BYTES", data.nbytes), \
                patch.object(plan, "resident_available", side_effect=[2047, 2048, 1899, 2048, 2100]), \
                patch.object(mapped.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "Insufficient room"):
                mapped.warm_embeddings([data], self.guard)
            with self.assertRaisesRegex(ValueError, "stopped"):
                mapped.warm_embeddings([data], self.guard)
            sleep.assert_not_called()
            mapped.warm_embeddings([data], self.guard)
            sleep.assert_called_once()
            self.guard.check.assert_called()

    def test_refuse_changed_or_copied_buffers(self):
        self.prepare()
        self.mx.from_dlpack = lambda a, **_: a.copy()
        with self.assertRaisesRegex(ValueError, "failed to share"):
            self.load()
        self.path.rename(self.tmp / "orig.bin")
        self.path.write_bytes(bytes(mapped.PACK.size))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.load()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.prepare()

    def test_fail_closed_without_installing_partial_cache(self):
        with patch.object(mapped.shutil, "disk_usage", return_value=SimpleNamespace(free=mapped.PACK.size)), \
                self.assertRaisesRegex(ValueError, "disk space"):
            self.prepare()
        self.guard.check.side_effect = [None, ValueError("pressure")]
        with self.assertRaisesRegex(ValueError, "pressure"):
            self.prepare()
        self.assertFalse(list(self.tmp.iterdir()))
        self.guard.check.side_effect = None
        self.tensors.pop(next(iter(self.tensors)))
        with self.assertRaisesRegex(ValueError, "projections"):
            self.prepare()
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(os.getenv("ZE_TEST_TCQ_METAL") == "1", "requires Apple Metal")
    def test_read_only_dlpack_on_metal(self):
        import mlx.core as mx
        from ze import tcq_simd

        self.prepare()
        self.mx = mx
        with mx.stream(mx.cpu):
            codes = self.load()
            key = list(codes)[-1]
            with mx.stream(mx.gpu):
                def project(code):
                    return tcq_simd.project(mx, mx.ones((1, 512)), code, mx.ones((512,)), mx.ones((256,)))
                actual = project(codes[key])
                expected = project(mx.array(self.tensors[key]))
                mx.eval(actual, expected)
                mx.synchronize(mx.gpu)
                self.assertTrue(mx.array_equal(actual, expected).item())
