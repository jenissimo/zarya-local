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
            (MAC, True, ("cpu", "IQ2_XS", None, 4096)),
        ):
            p = plan.choose(device, native_available=native)
            self.assertEqual((p.backend, p.target, p.draft, p.context), expected)
            self.assertTrue(p.fits)
            self.assertEqual(json.loads(json.dumps(p.json()))["device"]["name"], device.name)

    def test_no_incompatible_profiles(self):
        for device, backend, target, draft, ctx, vision in (
            (MAC, "cuda", "IQ2_XS", None, 4096, False),
            (MAC, "metal", "IQ2_XS", "L3", 4096, False),
            (MAC, "cpu", "IQ2_XS", "L3", 4096, False),
            (MAC, "metal", "IQ2_XS", None, 4096, True),
            (LAPTOP, "cpu", "IQ2_XS", None, 4096, False),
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
        p = plan.choose(MAC, backend="metal")
        self.assertEqual((p.peak_device_mib, p.kv_mib, p.embeddings_mib), (0, 140, 2566))
        self.assertEqual(p.peak_host_mib, 7903 + 2566 + 140 + 640)
        self.assertEqual(p.reserve_mib, 3072)
        enough = replace(MAC, host_free=p.peak_host_mib)
        self.assertTrue(replace(p, device=enough).fits)
        self.assertFalse(replace(p, device=replace(enough, host_free=enough.host_free - 1)).fits)
        self.assertFalse(replace(p, device=replace(enough, host_total=p.peak_host_mib + 3071)).fits)
        with self.assertRaisesRegex(ValueError, "reserved system space"):
            plan.choose(replace(MAC, host_free=16384), backend="metal", context=262144)

    def test_cpu_pages_weights_but_reserves_workspace_and_vision(self):
        mac = replace(MAC, host_free=6000)
        p = plan.choose(mac, vision=True)
        self.assertEqual((p.backend, p.vision_mib, p.kv_mib), ("cpu", 1961, 140))
        self.assertEqual(p.peak_host_mib, p.model_mib + p.embeddings_mib + p.kv_mib + p.scratch_mib)
        minimum = p.kv_mib + p.scratch_mib + p.vision_mib
        self.assertTrue(replace(p, device=replace(mac, host_free=minimum)).fits)
        self.assertFalse(replace(p, device=replace(mac, host_free=minimum-1)).fits)
        self.assertFalse(replace(p, device=replace(mac, host_total=8192)).fits)
        with self.assertRaises(ValueError):
            plan.choose(mac, backend="metal")

    def test_hybrid_prefix_weights(self):
        # At 13 layers the next input norm crosses a MiB boundary.
        for layers, expected in ((1, 114), (4, 524), (8, 1061), (13, 1731), (20, 2599)):
            with self.subTest(gpu_layers=layers):
                self.assertEqual(plan.hybrid_weights_mib("IQ2_XS", 4096, layers), expected)
        for args in (("IQ3_S", 4096, 4), ("IQ2_XS", 4096.0, 4), ("IQ2_XS", 8192, 4),
                     ("IQ2_XS", 4096, True), ("IQ2_XS", 4096, 0), ("IQ2_XS", 4096, 21)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                plan.hybrid_weights_mib(*args)

    def test_hybrid_requires_explicit_layer_count_and_compatible_backend(self):
        p = plan.choose(MAC, gpu_layers=4)
        self.assertEqual(p, plan.choose(MAC, backend="hybrid", gpu_layers=4))
        self.assertEqual((p.backend, p.target, p.draft, p.context), ("hybrid", "IQ2_XS", None, 4096))
        self.assertEqual((p.json()["gpu_layers"], p.json()["gpu_weights_mib"]), (4, 524))
        for device, backend in ((MAC, "cpu"), (MAC, "metal"), (LAPTOP, "cuda"), (DESKTOP, "native")):
            ordinary = plan.choose(device, backend=backend)
            self.assertEqual((ordinary.gpu_layers, ordinary.gpu_weights_mib), (0, 0))
            with self.subTest(backend=backend), self.assertRaises(ValueError):
                plan.choose(device, backend=backend, gpu_layers=1)
        for layers in (-1, 21, False, True, 0.0, 4.0, "4", None):
            with self.subTest(gpu_layers=layers), self.assertRaises(ValueError):
                plan.choose(MAC, gpu_layers=layers)
        for device, options in (
            (MAC, dict(backend="hybrid")),
            (MAC, dict(gpu_layers=4, context=8192)),
            (MAC, dict(gpu_layers=4, target="IQ3_XXS")),
            (MAC, dict(gpu_layers=4, draft="L3")),
            (DESKTOP, dict(gpu_layers=4)),
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                plan.choose(device, **options)

    def test_hybrid_memory_limits_with_and_without_vision(self):
        for vision in (False, True):
            cpu = plan.choose(MAC, vision=vision)
            hybrid = plan.choose(MAC, vision=vision, gpu_layers=8)
            self.assertEqual(hybrid.peak_host_mib, cpu.peak_host_mib)
            self.assertEqual(hybrid.peak_device_mib, 0)
            self.assertEqual(hybrid.vision_mib, cpu.vision_mib)
            minimum = cpu.scratch_mib + cpu.kv_mib + cpu.vision_mib + 1061 + 512
            exact = replace(MAC, host_free=minimum, host_total=cpu.peak_host_mib + cpu.reserve_mib)
            self.assertTrue(replace(hybrid, device=exact).fits)
            self.assertFalse(replace(hybrid, device=replace(exact, host_total=exact.host_total - 1)).fits)
            short = replace(exact, host_free=minimum - 1)
            with self.assertRaisesRegex(ValueError, f"{minimum} MiB free RAM.*1061 MiB.*512 MiB"):
                plan.choose(short, vision=vision, gpu_layers=8)
        self.assertTrue(replace(hybrid, gpu_weights_mib=MAC.host_total // 4).fits)
        self.assertFalse(replace(hybrid, gpu_weights_mib=MAC.host_total // 4 + 1).fits)

    def test_tcq_requires_explicit_backend(self):
        p = plan.choose(MAC, backend="tcq", target="auto")
        self.assertEqual(p, plan.estimate(MAC, "tcq", "TCQ2", None, 4096))
        self.assertEqual((p.backend, p.target, p.gpu_layers, p.draft), ("tcq", "TCQ2", 0, None))
        for device, options in (
            (MAC, dict(target="TCQ2")),
            (MAC, dict(backend="metal", target="TCQ2")),
            (MAC, dict(backend="tcq", target="IQ2_XS")),
            (MAC, dict(backend="tcq", context=8192)),
            (MAC, dict(backend="tcq", draft="L3")),
            (MAC, dict(backend="tcq", gpu_layers=1)),
            (DESKTOP, dict(backend="tcq")),
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                plan.choose(device, **options)

    def test_tcq_streaming_memory_bounds(self):
        exact = replace(MAC, host_total=13435, host_free=3724)
        p = plan.choose(exact, backend="tcq")
        self.assertEqual((p.model_mib, p.embeddings_mib), (6589, 562))
        self.assertEqual((p.scratch_mib, p.kv_mib, p.gpu_weights_mib), (1536, 140, 1536))
        self.assertEqual((p.peak_host_mib, p.peak_device_mib, p.reserve_mib), (10363, 0, 3072))
        self.assertEqual(p.required_free_mib, 1536 + 140 + 1536 + 512)
        for short in (replace(exact, host_free=3723), replace(exact, host_total=13434)):
            with self.subTest(device=short), self.assertRaisesRegex(ValueError, "3724 MiB free RAM.*13435 MiB"):
                plan.choose(short, backend="tcq")

    def test_resident_does_not_double_count_file_backed_pages(self):
        with patch.object(plan, "output", return_value=VM):
            self.assertEqual(plan.resident_available(), (65536 + 714000) // 64)
        with patch.object(plan, "output", return_value="bad"), self.assertRaises(ValueError):
            plan.resident_available()
        base = plan.choose(MAC, backend="tcq")
        with patch.object(plan, "check_apple_pressure"), patch.object(plan, "resident_available") as available:
            available.return_value = 10875
            p = plan.resident(base)
            self.assertEqual((p.required_free_mib, p.peak_host_mib, p.gpu_weights_mib), (10875, 8827, 6589))
            self.assertEqual(p.layer_placement()["streamed_gpu_layers"], 0)
            self.assertEqual(p.layer_placement()["resident_gpu_layers"], 52)
            for bad in (replace(base, draft="MLX4"), replace(base, vision_mib=1961),
                        replace(base, device=replace(MAC, host_total=11898))):
                with self.assertRaises(ValueError):
                    plan.resident(bad)
            available.return_value = 10874
            with self.assertRaisesRegex(ValueError, "10875"):
                plan.resident(base)

    def test_mapped_budgets_every_dense_layer_and_rechecks_memory(self):
        base = plan.choose(MAC, backend="tcq")
        with patch.object(plan, "check_apple_pressure"), patch.object(plan, "resident_available") as available:
            available.return_value = 8777
            p = plan.mapped(base)
            self.assertEqual((p.gpu_weights_mib, p.required_free_mib), (6589, 8777))
            self.assertEqual(p.layer_placement(), dict(mapped_gpu_layers=52, streamed_gpu_layers=0,
                                                       layers_per_group=1))
            with self.assertRaisesRegex(ValueError, "9339"):
                plan.mapped(base, warm_embeddings=True)
            available.return_value = 9339
            self.assertTrue(plan.mapped(base, warm_embeddings=True).tcq_warm_embeddings)
            for bad in (replace(base, draft="MLX4"), replace(base, vision_mib=1961),
                        replace(base, tcq_resident=True), replace(base, device=replace(MAC, host_total=13434))):
                with self.assertRaises(ValueError):
                    plan.mapped(bad)
            with self.assertRaises(ValueError):
                plan.resident(p)
            available.return_value = 8776
            with self.assertRaisesRegex(ValueError, "8777"):
                plan.mapped(base)

    def test_tcq_vision_counts_full_projector_in_both_budgets(self):
        exact = replace(MAC, host_total=15396, host_free=5685)
        text = plan.choose(exact, backend="tcq")
        p = plan.choose(exact, backend="tcq", vision=True)
        self.assertEqual(p.vision_mib, 1961)
        self.assertEqual(p.peak_host_mib, text.peak_host_mib + p.vision_mib)
        self.assertEqual(p.required_free_mib, text.required_free_mib + p.vision_mib)
        self.assertEqual(p.layer_placement(), text.layer_placement())
        for short in (replace(exact, host_free=5684), replace(exact, host_total=15395)):
            with self.subTest(device=short), self.assertRaisesRegex(ValueError, "5685 MiB free RAM.*15396 MiB"):
                plan.choose(short, backend="tcq", vision=True)

    def test_mlx4_requires_explicit_text_only_tcq(self):
        self.assertIsNone(plan.choose(MAC, backend="tcq").draft)
        self.assertEqual(plan.choose(MAC, backend="tcq", draft="MLX4").draft, "MLX4")
        for device, options in (
            (MAC, {}), (MAC, dict(backend="cpu")), (MAC, dict(backend="metal")),
            (MAC, dict(gpu_layers=1)), (MAC, dict(backend="tcq", vision=True)),
            (MAC, dict(backend="tcq", context=8192)), (MAC, dict(backend="tcq", target="IQ2_XS")),
            (DESKTOP, dict(backend="native")), (DESKTOP, dict(backend="cuda")),
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                plan.choose(device, draft="MLX4", **options)

    def test_tcq_mlx4_accounts_for_mapped_file_live_copies_and_cache(self):
        exact = replace(MAC, host_total=16035, host_free=4692)
        p = plan.choose(exact, backend="tcq", draft="MLX4")
        self.assertEqual((p.draft_mib, p.gpu_weights_mib, p.kv_mib), (1632, 1024 + 1435, 140 + 45))
        self.assertEqual(p.peak_host_mib, 6589 + 562 + 1632 + 1024 + 1435 + 1536 + 185)
        self.assertEqual(p.required_free_mib, 1536 + 185 + 1024 + 1435 + 512)
        for short in (replace(exact, host_free=4691), replace(exact, host_total=16034)):
            with self.subTest(device=short), self.assertRaisesRegex(ValueError, "4692 MiB free RAM.*16035 MiB"):
                plan.choose(short, backend="tcq", draft="MLX4")

    def test_mapped_mlx4_budget_and_admission_thresholds(self):
        base = plan.choose(MAC, backend="tcq", draft="MLX4")
        with patch.object(plan, "check_apple_pressure"), patch.object(plan, "resident_available") as available:
            available.return_value = 10257
            p = plan.mapped(base)
            self.assertEqual((p.required_free_mib, p.gpu_weights_mib), (10257, 8024))
            self.assertEqual((p.scratch_mib, p.kv_mib), (1536, 185))
            self.assertEqual(p.peak_host_mib + p.reserve_mib, 16035)
            self.assertEqual(p.layer_placement()["mapped_gpu_layers"], 52)
            self.assertEqual(p.json()["mlx_cache_mib"], 16)
            with self.assertRaises(ValueError):
                plan.mapped(base, warm_embeddings=True)
            available.return_value -= 1
            with self.assertRaisesRegex(ValueError, "10257"):
                plan.mapped(base)

    def test_mapped_prefix_reserves_two_layers_in_flight(self):
        base = plan.choose(MAC, backend="tcq", draft="MLX4")
        with patch.object(plan, "check_apple_pressure"), patch.object(plan, "resident_available", return_value=8181):
            p = plan.mapped(base, layers=32)
            self.assertNotIn("tcq_mapped_layers", base.json())
            self.assertNotIn("mlx_cache_mib", base.json())
            self.assertEqual(p.json()["mlx_cache_mib"], 160)
            self.assertEqual(plan.MAPPED_DRAFT_MLX_SCRATCH_MIB, 640)
            self.assertEqual(p.json()["required_free_mib"], 8181)
            self.assertEqual(p.layer_placement(), dict(streamed_gpu_layers=20, mapped_gpu_layers=32,
                                                       layers_per_group=1))
            self.assertEqual((p.gpu_weights_mib, p.required_free_mib), (5948, 8181))
            window = plan.mapped(base, layers=32, window=True)
            self.assertEqual(p.json(draft_block=8)["prefill_step"], 32)
            self.assertEqual(window.json(draft_block=6)["prefill_step"], 32)
            self.assertEqual(window.json(draft_block=8)["prefill_step"], 64)
            self.assertEqual(window.json(draft_block=8)["mlx_cache_mib"], 64)
            self.assertEqual(window.json(draft_block=6)["mlx_cache_mib"], 16)
            self.assertEqual((window.gpu_weights_mib, window.required_free_mib), (5948, 8181))
            self.assertEqual(window.json()["mlx_cache_mib"], 16)
            self.assertEqual(window.layer_placement(), dict(mapped_gpu_layers=32, window_gpu_layers=20,
                                                            streamed_gpu_layers=0, layers_per_group=1))
            with self.assertRaisesRegex(ValueError, "prefix"):
                plan.mapped(base, window=True)
            with self.assertRaisesRegex(ValueError, "8181 MiB estimated"):
                plan.mapped(base, layers=33, window=True)
            for n in (0, 33, 53, True, 1.5):
                with self.subTest(n=n), self.assertRaises(ValueError):
                    plan.mapped(base, layers=n)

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
