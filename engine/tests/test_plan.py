"""Single-slot estimates, derived from tensor sizes and archived observations. No GPU use."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from ze import plan, portable


LAPTOP = plan.Device("RTX 4090 Laptop", 32768, 24576, 16384, 14000, "89")
DESKTOP = plan.Device("RTX 3090", 65536, 42000, 24576, 21000, "86")
MAC = plan.Device("Apple M1", 16384, 12000, unified=True)
VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                           65536.
Pages active:                         40000.
Pages inactive:                      655360.
Pages speculative:                    32768.
Pages wired down:                     50000.
Pages purgeable:                      70000.
File-backed pages:                   714000.
"""


class AdmissionTests(unittest.TestCase):
    def test_pick(self):
        for device, native, expected in (
            (LAPTOP, False, ("cuda", "IQ3_XXS", "L3", 8192)),
            (LAPTOP, True, ("native", "IQ3_XXS", "L3", 8192)),
            (DESKTOP, True, ("native", "INT4", "META", 32768)),
            (MAC, True, ("metal", "IQ2_XS", None, 4096)),
        ):
            p = plan.choose(device, native_available=native)
            self.assertEqual((p.backend, p.target, p.draft, p.context), expected)
            self.assertTrue(p.fits)
            self.assertEqual(json.loads(json.dumps(p.json()))["device"]["name"], device.name)

    def test_no_incompatible_profiles(self):
        for device, backend, target, draft, ctx, vision in (
            (MAC, "cuda", "IQ2_XS", None, 4096, False),
            (MAC, "metal", "IQ2_XS", "L3", 4096, False),
            (MAC, "metal", "INT4", None, 4096, False),
            (LAPTOP, "cuda", "IQ3_S", "META", 8192, False),
            (DESKTOP, "native", "IQ2_XS", None, 4096, False),
            (DESKTOP, "native", "W2", "L3", 4096, False),
            (DESKTOP, "native", "W2", "META", 4096, True),
            (DESKTOP, "cuda", "IQ3_S", "L3", 4096, True),
            (DESKTOP, "native", "INT4", None, 4096.0, False),
            (replace(DESKTOP, arch="75"), "native", "INT4", None, 4096, False),
        ):
            with self.subTest(target=target, backend=backend), self.assertRaises(ValueError):
                plan.estimate(device, backend, target, draft, ctx, vision)

    def test_automatic_assistant_fallback_only(self):
        d = replace(LAPTOP, gpu_free=12700)
        p = plan.choose(d)
        self.assertEqual((p.context, p.draft), (8192, None))
        self.assertTrue(any("L3/8192" in why for why in p.reasons))
        with self.assertRaisesRegex(ValueError, "L3/8192"):
            plan.choose(d, draft="L3", context=8192)
        with self.assertRaisesRegex(ValueError, "32768"):
            plan.choose(d, draft=None, context=32768)
        with self.assertRaisesRegex(ValueError, "RAM"):
            plan.choose(replace(LAPTOP, host_free=2048), native_available=True)

    def test_native_kv_budget_in_decimal_mb(self):
        self.assertEqual(plan.PAGE_BYTES, 1089536)
        for draft in (None, "L3"):
            for context in plan.WINDOWS:
                p = plan.estimate(DESKTOP, "native", "IQ3_XXS", draft, context)
                pages = (78 + (40 if draft else 0)) + 2 * (context // 512 + 2)
                mapped = (p.pool_mb * 1_000_000 // (64 * plan.MIB)) * (64 * plan.MIB)
                self.assertGreaterEqual(mapped, pages * plan.PAGE_BYTES)
                self.assertGreaterEqual(p.kv_mib * plan.MIB, p.pool_mb * 1_000_000)
                self.assertLess((p.kv_mib - 1) * plan.MIB, p.pool_mb * 1_000_000)
        small = plan.estimate(DESKTOP, "native", "IQ3_XXS", "L3", 8192)
        self.assertEqual((small.pool_mb, small.kv_mib), (400, 382))

    def test_gguf_and_native_placements(self):
        native = plan.estimate(DESKTOP, "native", "IQ3_XXS", "L3", 8192)
        llama = plan.estimate(DESKTOP, "cuda", "IQ3_XXS", "L3", 8192)
        self.assertEqual((native.model_mib, llama.model_mib), (9479, 9466))
        self.assertEqual((native.embeddings_mib, llama.embeddings_mib), (2566, 2566))
        self.assertEqual((native.selector_mib, llama.selector_mib), (198, 0))
        self.assertEqual((native.draft_mib, llama.draft_mib), (770, 850))
        self.assertEqual((native.conversion_mib, llama.conversion_mib), (112, 0))
        self.assertEqual(native.peak_host_mib, 2566 + 198 + 2048)
        self.assertEqual(llama.peak_host_mib, 2566 + 2048)
        self.assertEqual(native.peak_device_mib, 9479 + 770 + 382 + native.scratch_mib + 512)
        with_vision = plan.estimate(DESKTOP, "native", "IQ3_XXS", "L3", 8192, vision=True)
        self.assertEqual(with_vision.peak_device_mib - native.peak_device_mib, 1950)

    def test_packed_and_compact(self):
        w4 = plan.estimate(DESKTOP, "native", "INT4", "META", 8192)
        w2 = plan.estimate(DESKTOP, "native", "W2", "META", 8192)
        self.assertEqual((w4.model_mib, w2.model_mib), (13054, 11355))
        self.assertEqual(w4.embeddings_mib, 662)
        self.assertEqual(w4.embeddings_mib, w2.embeddings_mib)
        self.assertEqual(w4.model_mib - w2.model_mib, 1699)
        self.assertEqual((w4.conversion_mib, w2.conversion_mib), (96, 227))

    def test_llama_swa_matches_archived_cuda_buffers(self):
        for context, global_kv in ((8192, 104), (32768, 416)):
            for draft in ("Q4_K", "L3", None):
                p = plan.estimate(DESKTOP, "cuda", "IQ3_S", draft, context)
                # 87.75 MiB for the target window layers, 45 MiB for the drafter.
                self.assertEqual(p.kv_mib, global_kv + 88 + (45 if draft else 0))

    def test_budget_covers_archived_above_background_peaks(self):
        for backend, target, draft, context, peak in (
            ("native", "INT4", "META", 8192, 16222),
            ("native", "IQ3_XXS", "L3", 8192, 12216),
            ("native", "INT4", "META", 32768, 17.09 * 1024),
            ("native", "W2", "META", 32768, 14.73 * 1024),
            ("native", "IQ3_XXS", "L3", 32768, 12228),
            ("native", "IQ3_S", "L3", 32768, 13273),
            ("native", "IQ3_S", "Q4_K", 32768, 13775),
            ("cuda", "IQ3_XXS", "L3", 8192, 11686),
            ("cuda", "IQ3_S", "L3", 32768, 15601.1 - 2545.1),
            ("cuda", "IQ3_S", "Q4_K", 32768, 16307.0 - 2914.0),
        ):
            with self.subTest(profile=(backend, target, draft)):
                p = plan.estimate(DESKTOP, backend, target, draft, context)
                self.assertGreaterEqual(p.peak_device_mib - p.reserve_mib, peak)

    def test_unified_counted_once(self):
        p = plan.choose(MAC)
        self.assertEqual((p.peak_device_mib, p.kv_mib, p.embeddings_mib), (0, 140, 2566))
        self.assertEqual(p.peak_host_mib, 7903 + 2566 + 140 + 640)
        self.assertEqual(p.reserve_mib, 3072)
        enough = replace(MAC, host_free=p.peak_host_mib)
        self.assertTrue(replace(p, device=enough).fits)
        self.assertFalse(replace(p, device=replace(enough, host_free=enough.host_free - 1)).fits)
        self.assertFalse(replace(p, device=replace(enough, host_total=p.peak_host_mib + 3071)).fits)
        with self.assertRaisesRegex(ValueError, "reserved system space"):
            plan.choose(replace(MAC, host_free=16384), context=262144)

    def test_after_hash_guard_runs_before_process(self):
        order = []
        cfg = portable.Config("metal", "IQ2_XS")
        files = portable.Files(Path("llama-server"), Path("test.gguf"), None)

        def changed():
            order.append("guard")
            raise RuntimeError("changed")

        with patch.object(portable, "prepare", side_effect=lambda *a, **kw: order.append("verify") or files), \
                patch.object(portable, "_device", side_effect=lambda *a: order.append("probe") or "MTL0"), \
                patch.object(portable, "_idle_port", return_value=45213), \
                patch.object(portable.subprocess, "Popen") as start:
            with self.assertRaisesRegex(RuntimeError, "changed"):
                with portable.serve(cfg, before_start=changed):
                    self.fail("unexpected startup")
            start.assert_not_called()
        self.assertEqual(order, ["verify", "probe", "guard"])


class AppleTests(unittest.TestCase):
    def detect(self, pressure="1", arch="arm64"):
        def fake(*args):
            if args[-1] == "kern.memorystatus_vm_pressure_level":
                if isinstance(pressure, Exception):
                    raise pressure
                return pressure
            return {"hw.memsize": str(16384 * plan.MIB), "/usr/bin/vm_stat": VM,
                    "machdep.cpu.brand_string": "Apple M1"}[args[-1]]
        with patch.object(plan.sys, "platform", "darwin"), patch.object(plan.platform, "machine", return_value=arch), \
                patch.object(plan, "output", side_effect=fake):
            return plan.detect()

    def test_apple_pages(self):
        self.assertEqual(plan._apple_available(VM), 11776)
        self.assertEqual(plan._apple_available(VM.replace("16384", "4096")), 2944)
        for text in ("", VM.replace("16384", "0"), VM.replace("Pages inactive:", "Other:")):
            with self.assertRaises(ValueError):
                plan._apple_available(text)
        self.assertEqual(self.detect(), replace(MAC, host_free=11776))
        self.assertEqual(self.detect(pressure=subprocess.CalledProcessError(1, "sysctl")).host_free, 11776)

    def test_pressure_and_rosetta(self):
        for code in ("2", "4"):
            with self.assertRaisesRegex(ValueError, "pressure"):
                self.detect(code)
        with self.assertRaisesRegex(ValueError, "Apple Silicon"):
            self.detect(arch="x86_64")


if __name__ == "__main__":
    unittest.main()
