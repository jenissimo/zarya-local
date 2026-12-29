# SPDX-License-Identifier: Apache-2.0
"""Embedded adapter tests. Optional MLX checks use synthetic inputs only."""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ze import __main__ as cli, apple_split, metal, plan


class Vocab(dict):
    def __len__(self):
        return metal.VOCAB


class Tokenizer:
    chat_template = "template"
    eos_token_ids = {200008}

    def __init__(self):
        ids = (200001, 200002, 200003, 200008, 200000)
        self.vocab = Vocab(zip((f"<|{name}|>" for name in metal._MARKERS), ids))
        self.calls = []

    def get_vocab(self):
        return self.vocab

    def apply_chat_template(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return [1, 2, 3]

    def decode(self, ids, **_kwargs):
        return "".join(chr(96 + token) for token in ids)


class Cache:
    def __init__(self):
        self.offset = 0

    @property
    def state(self):
        return self.offset

    def trim(self, n):
        self.offset -= n
        return n

    def is_trimmable(self):
        return True


class Logits:
    def __getitem__(self, key):
        return self

    def __sub__(self, other):
        return self


class FakeStreams:
    cpu, gpu = "cpu", "gpu"

    def __init__(self):
        self.device = self.cpu
        self.calls = []

    def default_device(self):
        return self.device

    @contextmanager
    def stream(self, device):
        previous, self.device = self.device, device
        try:
            yield
        finally:
            self.device = previous

    def eval(self, h, x):
        self.calls.append(("eval", self.device, h, x))

    def synchronize(self, device):
        self.calls.append(("sync", device))


class FakeLayer:
    def __init__(self, mx):
        self.mx = mx

    def forward_handoff(self, h, x, mask, *, cache):
        self.mx.calls.append(("forward", self.mx.default_device(), mask, cache))
        return h + 1, x + 2


class FakeRuntime:
    """A synchronous model that records the exact rows evaluated."""
    def __init__(self):
        self.replies = []
        self.calls = []
        self.mx = SimpleNamespace(
            random=SimpleNamespace(seed=lambda value: self.calls.append(("seed", value))),
            array=lambda values, dtype: values,
            int32="int32", gpu="gpu", cpu="cpu", default_device=lambda: "cpu",
            eval=lambda states: self.calls.append(("eval", states)),
            synchronize=lambda device: self.calls.append(("sync", device)),
            logsumexp=lambda values, **kwargs: 0,
        )

    def model(self, rows, cache):
        self.calls.append(("prefill", rows[0]))
        for layer in cache:
            layer.offset += len(rows[0])

    def __call__(self, rows, cache):
        self.calls.append(("decode", rows[0]))
        for layer in cache:
            layer.offset += len(rows[0])
        return Logits()

    def make_sampler(self, **kwargs):
        self.calls.append(("sampler", kwargs))
        return lambda logits: SimpleNamespace(item=lambda: self.replies.pop(0))

    def make_logits_processors(self, **kwargs):
        self.calls.append(("processors", kwargs))
        def process(history, logits):
            self.calls.append(("history", list(history)))
            return logits
        return [process]

    def release_prompt_cache(self, cache):
        self.calls.append(("release", cache[0].offset))

    @staticmethod
    def run_request_step(model, cache, rows, limit, step):
        return step

    @staticmethod
    def make_prompt_cache(model):
        return [Cache()]

    @staticmethod
    def merge_suppressed_tokens(bias, tokenizer):
        return bias

    @staticmethod
    def trim_prompt_cache(caches, n):
        return caches[0].trim(n) if all(c.is_trimmable() for c in caches) else 0


class VerificationRuntime(FakeRuntime):
    """Use the token IDs themselves as the captured residual rows."""
    @staticmethod
    def make_prompt_cache(model):
        return [Cache() for _ in range(plan.TCQ_LAYERS)]

    def trim_prompt_cache(self, caches, n):
        self.calls.append(("trim", n))
        # Like gmlx, return the first count even if a later layer diverges.
        return [c.trim(n) for c in caches][0]

    def model(self, rows, cache, capture_layers=None):
        super().model(rows, cache)
        if capture_layers is not None:
            if tuple(capture_layers) != (1, 13, 25, 37, 49):
                raise AssertionError("Unexpected capture layers")
            class Hidden(list):
                def __getitem__(self, key):
                    if isinstance(key, tuple):
                        return super().__getitem__(key[1])
                    return super().__getitem__(key)

            return Hidden(rows[0]), rows[0]

    def head(self, hidden):
        calls = self.calls
        calls.append(("head", list(hidden)))

        class Scores:
            shape = (1, len(hidden), metal.VOCAB)

            def __getitem__(self, key):
                calls.append(("draw", key[1]))
                return Logits()

        return Scores()


class FakeDraft:
    def __init__(self, guesses):
        self.guesses = list(guesses)
        self.rounds = []
        self.committed = []

    @property
    def offset(self):
        return len(self.committed)

    def append(self, captures, count=None):
        self.committed.extend(captures[:count])

    def propose(self, anchor, width):
        self.rounds.append((self.offset, anchor, width))
        return self.guesses.pop(0)

    def trim(self, n):
        if n:
            del self.committed[-n:]
        return n

    def reset(self):
        self.committed.clear()


class PressureTests(unittest.TestCase):
    def test_mapped_draft_aggregate_budget_includes_inactive_mlx_cache(self):
        mx = SimpleNamespace(get_active_memory=lambda: plan.MIB, get_cache_memory=lambda: 0)
        with patch.object(apple_split, "check_pressure"), patch.object(apple_split, "swap_used", return_value=0):
            guard = apple_split.MemoryGuard(mx=mx, budget_mib=1)
            guard.check()
            mx.get_cache_memory = lambda: 1
            with self.assertRaisesRegex(ValueError, "MLX budget"):
                guard.check()

    @staticmethod
    def reading(level, size=4):
        def sysctl(name, value, length, new, newlen):
            ctypes.cast(value, ctypes.POINTER(ctypes.c_uint32))[0] = level
            ctypes.cast(length, ctypes.POINTER(ctypes.c_size_t))[0] = size
            return 0
        return patch.object(apple_split, "_sysctl", return_value=sysctl)

    def test_only_normal_pressure_is_accepted(self):
        with self.reading(1):
            apple_split.check_pressure()
        for level, label in ((2, "warning"), (4, "critical"), (0, "unknown")):
            with self.subTest(level=level), self.reading(level):
                with self.assertRaisesRegex(ValueError, f"macOS memory pressure level={level} .*{label}"):
                    apple_split.check_pressure()

    def test_failed_and_short_pressure_reads_stop_execution(self):
        with patch.object(apple_split, "_sysctl", return_value=Mock(return_value=-1)), \
                patch.object(ctypes, "get_errno", return_value=5):
            with self.assertRaisesRegex(ValueError, "macOS memory pressure sysctl failed .*errno=5"):
                apple_split.check_pressure()
        with self.reading(1, size=2):
            with self.assertRaisesRegex(ValueError, "macOS memory pressure sysctl returned 2 bytes"):
                apple_split.check_pressure()


class SamplingTests(unittest.TestCase):
    def test_inclusive_nucleus_before_top_k_and_ambiguous_boundaries(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("Requires NumPy")
        row = np.zeros(metal.VOCAB, dtype=np.float32)
        # Leaders share a single group. The discarded tail still contributes
        # to the nucleus; no renormalization over the shortlist is allowed.
        row[:5] = [.60, .25, .08, .04, .03]
        self.assertEqual(metal._nucleus_floor(row, .9, 64), float(row[2]))
        self.assertEqual(metal._nucleus_floor(row, .9, 2), float(row[1]))
        self.assertEqual(metal._nucleus_floor(row, .1, 1), float(row[0]))
        self.assertIsNone(metal._nucleus_floor(row, .85, 64))
        row[:5] = [.60, .10, .10, .10, .10]
        self.assertIsNone(metal._nucleus_floor(row, .95, 2))
        self.assertIsNone(metal._nucleus_floor(row, .75, 64))
        row[0] = np.nan
        self.assertIsNone(metal._nucleus_floor(row, .95, 64))

    @unittest.skipUnless(os.getenv("ZE_TEST_TCQ_METAL") == "1", "requires pinned MLX")
    def test_cpu_sampler_matches_mask_token_and_next_rng_state(self):
        import numpy as np
        import mlx.core as mx
        from gmlx._vendor.mlx_lm.sample_utils import apply_top_k, apply_top_p, make_sampler

        rt = SimpleNamespace(mx=mx, make_sampler=make_sampler)
        rng = np.random.default_rng(312)
        with mx.stream(mx.cpu):
            for k, p, temp in ((1, .6, .8), (64, .95, 1.), (128, .99, 1.25)):
                baseline = make_sampler(temp=temp, top_k=k, top_p=p)
                fallback = Mock(side_effect=baseline)
                sample = metal._tcq_sampler(rt, fallback, temp, p, k)
                for i, scale in enumerate((0., 1., 5., 10.)):
                    x = mx.array(rng.standard_normal((1, metal.VOCAB), dtype=np.float32) * scale)
                    x = x - mx.logsumexp(x, axis=-1, keepdims=True)
                    probs = mx.exp(x)
                    floor = metal._nucleus_floor(np.asarray(probs), p, k)
                    if floor is not None:
                        expected = apply_top_k(apply_top_p(x, p), k)
                        masked = mx.where(probs >= floor, x, -float("inf"))
                        self.assertTrue(mx.array_equal(masked, expected).item())
                    mx.random.seed(700 + i)
                    want = baseline(x).item()
                    after = mx.random.uniform(shape=(16,))
                    mx.eval(after)
                    mx.random.seed(700 + i)
                    self.assertEqual(sample(x).item(), want)
                    self.assertTrue(mx.array_equal(after, mx.random.uniform(shape=(16,))).item())
                self.assertGreater(fallback.call_count, 0)
                self.assertLess(fallback.call_count, 4)


class VerificationTests(unittest.TestCase):
    EOS = 200008

    def setUp(self):
        self.enterContext(patch.object(apple_split, "check_pressure"))

    def backend(self, replies, *guesses, block=4):
        rt = VerificationRuntime()
        rt.replies = list(replies)
        cfg = metal.Config(backend="tcq", target="TCQ2", draft_block=block)
        backend = metal.Backend(rt, rt, Tokenizer(), cfg, "draft-fingerprint")
        backend._draft = FakeDraft(guesses)
        return rt, backend, backend._draft

    def assert_committed(self, backend, expected):
        self.assertEqual(backend._cache_tokens, expected)
        self.assertEqual(backend._offsets(), [len(expected)] * plan.TCQ_LAYERS)
        self.assertEqual(backend._draft.committed, expected)

    def test_exact_match_samples_bonus_and_counts_anchor_in_verify_rows(self):
        for block in (2, 4, 5, 6, 8):
            replies = list(range(10, 11 + block))
            rt, engine, draft = self.backend(replies, replies[1:-1], block=block)
            with self.subTest(block=block):
                self.assertEqual(list(engine.generate([1, 2, 3], len(replies))), replies)
                self.assertEqual(draft.rounds, [(3, 10, block)])
                self.assertEqual([v for k, v in rt.calls if k == "draw"], [0, *range(block)])
                self.assertEqual([v for k, v in rt.calls if k == "history"],
                                 [[3, *replies[:i]] for i in range(len(replies))])
                self.assertEqual([engine.last[k] for k in ("drafted", "accepted", "verified", "verification_rows")],
                                 [block - 1, block - 1, 1, block])
                self.assertEqual(engine.last["finish"], "length")
                self.assert_committed(engine, [1, 2, 3, *replies[:-1]])

    def test_matrix_prefill_includes_anchor_and_projects_one_row(self):
        for length in (2, 32, 33, 64, 65, 2047):
            with self.subTest(length=length):
                rt, engine, draft = self.backend([21], block=8)
                ids = [7] * (length - 1) + [19]
                self.assertEqual(list(engine.generate(ids, 1)), [21])
                rows = [v for k, v in rt.calls if k == "prefill"]
                self.assertEqual(rows, [ids[i:i+metal.PREFILL_STEP] for i in range(0, length, metal.PREFILL_STEP)])
                self.assertEqual([v for k, v in rt.calls if k == "draw"], [0])
                self.assertEqual([v for k, v in rt.calls if k == "head"], [[19]])
                self.assert_committed(engine, ids)

    def test_window_prefill_reuses_prefix_and_restarts_after_cancel(self):
        rt, engine, draft = self.backend([21, 22, 23], block=8)
        engine.cfg = metal.Config(backend="tcq", target="TCQ2", draft_block=8,
                                  tcq_mapped=True, tcq_mapped_layers=36, tcq_window=True)
        engine.mapped_bytes = 36 * plan.TCQ_LAYER_BYTES
        self.enterContext(patch("ze.tcq_mapped.io_counters", return_value=None))
        rt.mx.clear_cache = lambda: None
        ids = [7] * 127 + [19]
        self.assertEqual(list(engine.generate(ids, 1)), [21])
        self.assert_committed(engine, ids)
        self.assertEqual((engine.last["prefill_rows"], engine.last["prefill_passes"]), (128, 2))
        self.assertEqual([len(v) for k, v in rt.calls if k == "prefill"], [64, 64])
        stream = engine.generate(ids + [21, 15], 4)
        self.assertEqual(next(stream), 22)
        self.assertEqual(engine.last["reused"], 128)
        self.assertEqual((engine.last["prefill_rows"], engine.last["prefill_passes"]), (2, 1))
        self.assertEqual([v for k, v in rt.calls if k == "head"], [[19], [15]])
        stream.close()
        self.assert_committed(engine, [])
        self.assertEqual(list(engine.generate([13], 1)), [23])
        self.assertEqual(engine.last["prefill_s"], 0.)
        self.assert_committed(engine, [13])

    def test_matrix_tail_respects_token_limit_and_rotation(self):
        for room, width in ((2, 2), (3, 2), (4, 4), (5, 5), (6, 6), (7, 6)):
            with self.subTest(room=room):
                replies = list(range(10, 11 + room))
                _, engine, draft = self.backend(replies, replies[1:width], block=8)
                self.assertEqual(list(engine.generate([17], len(replies))), replies)
                self.assertEqual(draft.rounds, [(1, 10, width)])
                self.assert_committed(engine, [17, *replies[:-1]])
        ids = [13] * 2043
        replies = [10, 11, 12, 13, 14, self.EOS]
        _, engine, draft = self.backend(replies, [11, 12, 13], block=8)
        self.assertEqual(list(engine.generate(ids, 16)), replies)
        self.assertEqual(draft.rounds, [(2043, 10, 4)])
        self.assertEqual((draft.offset, engine.last["kv"]), (0, 2048))

    def test_rejection_trims_rejected_input_and_never_samples_tail(self):
        replies = [10, 11, 12, 13, 14]
        rt, engine, draft = self.backend(replies, [11, 99, 98])
        self.assertEqual(list(engine.generate([1, 2], 5, temp=0.7)), replies)
        self.assertEqual(draft.rounds, [(2, 10, 4)])
        self.assertEqual(engine.last["accepted"], 1)
        self.assertEqual([v for k, v in rt.calls if k == "trim"], [2])
        self.assertEqual([v for k, v in rt.calls if k == "draw"], [0, 0, 1, 0, 0])
        self.assert_committed(engine, [1, 2, 10, 11, 12, 13])
        rt.replies = [self.EOS]
        self.assertEqual(list(engine.generate([1, 2, 10, 90], 5)), [self.EOS])
        self.assertEqual(engine.last["reused"], 3)
        self.assert_committed(engine, [1, 2, 10, 90])

    def test_eos_ends_round_whether_proposed_or_corrected(self):
        for second, accepted in ((self.EOS, 2), (99, 1)):
            with self.subTest(second=second):
                replies = [10, 11, self.EOS]
                rt, engine, _ = self.backend(replies, [11, second, 98])
                self.assertEqual(list(engine.generate([1], 5)), replies)
                self.assertEqual((engine.last["finish"], engine.last["accepted"]), ("stop", accepted))
                self.assertEqual([v for k, v in rt.calls if k == "trim"], [2])
                self.assert_committed(engine, [1, 10, 11])

    def test_cancel_mid_block_and_explicit_reset_clear_both_caches(self):
        rt, engine, _ = self.backend([10, 11, 12, 13, 14], [11, 12, 13])
        stream = engine.generate([1, 2], 5)
        self.assertEqual((next(stream), next(stream)), (10, 11))
        stream.close()
        self.assertEqual(engine.last["finish"], "cancelled")
        self.assertEqual(rt.calls[-3:], [("sync", "gpu"), ("sync", "cpu"), ("release", 6)])
        self.assert_committed(engine, [])
        rt.replies = [self.EOS]
        self.assertEqual(list(engine.generate([1, 2], 5)), [self.EOS])
        self.assertEqual(engine.last["reused"], 0)
        self.assert_committed(engine, [1, 2])
        engine.reset()
        self.assert_committed(engine, [])

    def test_invalid_proposals_and_divergent_cache_offsets_fail_closed(self):
        for guesses in ([1, 2], [False, 2, 3], [1, 2, metal.VOCAB]):
            _, engine, _ = self.backend([10], guesses)
            with self.subTest(guesses=guesses), self.assertRaisesRegex(metal.MetalError, "proposal"):
                list(engine.generate([1], 5))
            self.assert_committed(engine, [])
        _, engine, _ = self.backend([10, 11], [99, 98, 97])
        engine._cache[-1].trim = lambda n: n
        with self.assertRaisesRegex(metal.MetalError, "TCQ2 cache diverged"):
            list(engine.generate([1], 5))
        self.assert_committed(engine, [])
        with self.assertRaisesRegex(metal.MetalError, "cannot be reused"):
            engine.reset()
        _, engine, draft = self.backend([10])
        draft.append = lambda captures, count: None
        with self.assertRaisesRegex(metal.MetalError, "DFlash2 cache diverged"):
            list(engine.generate([1], 1))
        self.assert_committed(engine, [])

    def test_refused_rollback_never_yields_correction(self):
        rt, engine, _ = self.backend([10, 11], [42, 43, 44])
        rt.trim_prompt_cache = Mock(return_value=0)
        stream = engine.generate([1], 5)
        self.assertEqual(next(stream), 10)
        with self.assertRaisesRegex(metal.MetalError, "Cannot trim"):
            next(stream)
        self.assertEqual(rt.trim_prompt_cache.call_args.args[1], 3)
        self.assertEqual(engine.last["completion"], 1)
        self.assert_committed(engine, [])

    def test_swap_guard_stops_after_prefill_and_clears_draft(self):
        rt, engine, draft = self.backend([10])
        baseline = 64 * plan.MIB
        samples = [baseline, baseline + 32 * plan.MIB, baseline + 32 * plan.MIB + 1]
        with patch.object(apple_split, "swap_used", side_effect=samples):
            engine._guard = apple_split.MemoryGuard()
            with self.assertRaisesRegex(ValueError, "Swap grew"):
                list(engine.generate([1, 2], 5))
        self.assertEqual(engine.last["swap_growth_mib"], 33)
        self.assertEqual(rt.calls[-3:], [("sync", "gpu"), ("sync", "cpu"), ("release", 1)])
        self.assertEqual(draft.rounds, [])
        self.assert_committed(engine, [])

    def test_decode_crosses_sliding_limit_then_shorter_request_rebuilds_draft(self):
        prompt = [1] * 2045
        replies = [10, 11, 12, self.EOS]
        rt, engine, draft = self.backend(replies, [11], block=2)
        self.assertEqual(list(engine.generate(prompt, 8)), replies)
        self.assertEqual(draft.rounds, [(2045, 10, 2)])
        self.assertEqual([v for k, v in rt.calls if k == "decode"], [[12]])
        self.assertEqual((draft.offset, engine.last["kv"]), (0, 2048))
        rt.replies = [self.EOS]
        self.assertEqual(list(engine.generate([1, 1, 2], 4)), [self.EOS])
        self.assertEqual(engine.last["reused"], 0)
        self.assert_committed(engine, [1, 1, 2])


class MetalTests(unittest.TestCase):
    def setUp(self):
        self.pressure = self.enterContext(patch.object(plan, "check_apple_pressure"))
        self.hybrid_pressure = self.enterContext(patch.object(apple_split, "check_pressure"))

    def test_config_and_capped_acquisition(self):
        for kwargs in ({"context": 511}, {"index": 1}, {"target": "L3"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                metal.Config(**kwargs)
        cfg = metal.Config(cache=Path("cache"))
        target = Path("/tmp/model.gguf")
        with patch.object(metal.models, "acquire", return_value=target) as acquire, \
                patch.object(metal.gguf, "verify", return_value=metal.gguf.profile("IQ2_XS")):
            self.assertEqual(metal.prepare(cfg, download=True, report=lambda _s: None), target)
        self.assertEqual(acquire.call_args.kwargs["rate_limit"], 8_000_000)

    def test_direct_config_requires_bounded_explicit_hybrid_layers(self):
        for count in (1, 20):
            cfg = metal.Config(backend="hybrid", gpu_layers=count, vision=True)
            self.assertEqual(cfg.gpu_layers, count)
        for count in (0, -1, 21, 52, True, 1.0):
            with self.subTest(count=count), self.assertRaises(ValueError):
                metal.Config(backend="hybrid", gpu_layers=count)
        for backend in ("cpu", "metal"):
            with self.subTest(backend=backend), self.assertRaises(ValueError):
                metal.Config(backend=backend, gpu_layers=1)

    def test_hybrid_dispatch_bounds_graph_and_hands_both_outputs_to_cpu(self):
        for count, boundaries in ((5, (4, 5)), (7, (4, 7)), (8, (4, 8)), (9, (4, 8, 9))):
            with self.subTest(gpu_layers=count):
                mx = FakeStreams()
                layers = [FakeLayer(mx) for _ in range(count + 2)]

                def before():
                    mx.calls.append(("read", mx.default_device()))

                expected = [("read", "cpu"), ("eval", "cpu", 0, 0)]
                h = x = 0
                with apple_split.dispatch(mx, layers, count, before=before):
                    for index, layer in enumerate(layers):
                        h, x = layer.forward_handoff(h, x, "causal", cache=index)
                        self.assertEqual(mx.default_device(), mx.cpu)
                        device = "gpu" if index < count else "cpu"
                        expected.append(("forward", device, "causal", index))
                        if index + 1 in boundaries:
                            expected.extend([("eval", "gpu", index + 1, 2 * (index + 1)), ("sync", "gpu")])
                self.assertEqual(mx.calls, expected)
                self.assertEqual((h, x), (len(layers), 2 * len(layers)))
                self.assertFalse(any("forward_handoff" in vars(layer) for layer in layers))

    def test_hybrid_dispatch_restores_device_and_hooks_on_pressure(self):
        mx = FakeStreams()
        layers = [FakeLayer(mx) for _ in range(7)]
        self.hybrid_pressure.side_effect = [None, ValueError("memory pressure")]
        with self.assertRaisesRegex(ValueError, "memory pressure"):
            with apple_split.dispatch(mx, layers, 5):
                for index, layer in enumerate(layers):
                    layer.forward_handoff(index, 2 * index, None, cache=index)
        self.assertEqual(mx.calls[-2:], [("eval", "gpu", 4, 8), ("sync", "gpu")])
        self.assertEqual(mx.default_device(), mx.cpu)
        self.assertFalse(any("forward_handoff" in vars(layer) for layer in layers))

    def test_overlap_waits_for_each_layer_before_submitting_another(self):
        mx = FakeStreams()
        mx.async_eval = lambda h, x: mx.calls.append(("async", mx.device, h, x))
        layers = [FakeLayer(mx) for _ in range(3)]
        guard = Mock()
        with apple_split.dispatch(mx, layers, 3, group=1, guard=guard, overlap=True):
            h = x = 0
            for i, layer in enumerate(layers):
                h, x = layer.forward_handoff(h, x, None, cache=i)
        self.assertEqual([call[0] for call in mx.calls],
                         ["eval", "forward", "async", "forward", "sync", "async",
                          "forward", "sync", "eval", "sync"])
        self.assertEqual((mx.device, h, x), ("cpu", 3, 6))
        self.assertEqual(guard.check.call_count, 5)
        for group, monitor in ((1, None), (2, guard)):
            with self.assertRaisesRegex(ValueError, "Overlap"):
                with apple_split.dispatch(mx, layers, 3, group=group, guard=monitor, overlap=True):
                    self.fail("overlap must be bounded")

    def test_window_exports_before_forward_and_releases_only_after_sync(self):
        mx = FakeStreams()
        mx.async_eval = lambda h, x: mx.calls.append(("async",))
        layers = [FakeLayer(mx) for _ in range(3)]
        active = set()

        def start(index):
            self.assertEqual(mx.default_device(), mx.cpu)
            self.assertEqual(active, {index - 1} if index else set())
            active.add(index)
            return True

        def finish(index):
            self.assertEqual(mx.calls[-1], ("sync", "gpu"))
            active.remove(index)

        window = SimpleNamespace(start=start, finish=finish)
        with self.assertRaisesRegex(ValueError, "window"):
            with apple_split.dispatch(mx, layers, 3, window=window):
                self.fail("window requires overlap")
        checks = []
        guard = SimpleNamespace(check=lambda: checks.append(active.copy()))
        with apple_split.dispatch(mx, layers, 3, group=1, guard=guard, overlap=True, window=window):
            for i, layer in enumerate(layers):
                layer.forward_handoff(0, 0, None, cache=i)
            self.assertEqual(active, set())
            self.assertIn({0, 1}, checks)
            self.assertIn({1, 2}, checks)
            layers[0].forward_handoff(0, 0, None, cache=0)
            with patch.object(mx, "synchronize", side_effect=RuntimeError("sync failed")):
                with self.assertRaisesRegex(RuntimeError, "sync failed"):
                    layers[1].forward_handoff(0, 0, None, cache=1)
            self.assertEqual(active, {0, 1})

    def test_cpu_read_order_skips_exact_hybrid_prefix(self):
        spec = metal.gguf.profile("IQ2_XS")
        head = spec.tensor("output.weight")
        last = [t for t in spec.tensors if t.name.startswith("blk.51.")][-1]
        for count in (5, 7):
            with self.subTest(gpu_layers=count):
                spans = metal._read_ranges(spec, 52, 4, first_layer=count)
                starts = [spec.tensor(f"blk.{i}.attn_gate.weight").offset for i in range(count, 52, 4)]
                ends = starts[1:] + [last.offset + last.nbytes]
                self.assertEqual(spans[:-1], list(zip(starts, ends)))
                self.assertEqual(spans[-1], (head.offset, head.offset + head.nbytes))

    def test_cpu_read_order_skips_sparse_embedding_table(self):
        spec = metal.gguf.profile("IQ2_XS")
        spans = metal._read_ranges(spec, 52, 4)
        self.assertEqual(len(spans), 14)
        embed = spec.tensor("token_embd.weight")
        for first, end in spans:
            self.assertTrue(end <= embed.offset or embed.offset + embed.nbytes <= first)
        self.assertEqual(spans[-1][0], spec.tensor("output.weight").offset)
        self.assertEqual(spans[0][0], spec.tensor("blk.0.attn_gate.weight").offset)
        self.assertEqual(spans[0][1], spec.tensor("blk.4.attn_gate.weight").offset)

    def test_cpu_readahead_is_scoped_to_one_model(self):
        class Layer:
            def forward_handoff(self, h, x):
                return h + 1, x + 2

        layers = [Layer() for _ in range(5)]
        model = SimpleNamespace(model=SimpleNamespace(layers=layers))
        mx = Mock()
        runs = [(2, 4), (4, 7), (0, 2)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(metal, "_read_ranges", return_value=runs), \
                patch.object(metal.os, "preadv", create=True, side_effect=lambda fd, buf, off: len(buf[0])) as read:
            path = Path(tmp) / "tiny"
            path.write_bytes(b"fixture")
            with metal._cpu_readahead(mx, model, path, None):
                for layer in layers:
                    self.assertEqual(layer.forward_handoff(1, 2), (2, 4))
            self.assertEqual([call.args[2] for call in read.call_args_list], [2, 4, 0])
        self.assertEqual(mx.eval.call_count, 2)
        self.assertFalse(any("forward_handoff" in vars(layer) for layer in layers))

    def test_readahead_groups_cpu_layers_from_hybrid_split(self):
        mx = FakeStreams()
        layers = [FakeLayer(mx) for _ in range(10)]
        model = SimpleNamespace(model=SimpleNamespace(layers=layers))
        runs = [(2, 4), (4, 7), (0, 2)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(metal, "_read_ranges", return_value=runs) as ranges, \
                patch.object(metal.os, "preadv", create=True, side_effect=lambda fd, buf, off: len(buf[0])) as read:
            target = Path(tmp) / "tiny"
            target.write_bytes(b"fixture")
            with metal._cpu_readahead(mx, model, target, None, gpu_layers=5):
                h = x = 0
                for index, layer in enumerate(layers):
                    h, x = layer.forward_handoff(h, x, None, cache=index)
            ranges.assert_called_once_with(None, 10, 4, 5)
            self.assertEqual([call.args[2] for call in read.call_args_list], [2, 4, 0])
        self.assertEqual([c[1:] for c in mx.calls if c[0] == "eval"], [
            ("cpu", 0, 0), ("gpu", 4, 8), ("gpu", 5, 10), ("cpu", 9, 18), ("cpu", 10, 20)
        ])
        self.assertFalse(any("forward_handoff" in vars(layer) for layer in layers))

    def test_auto_uses_cpu_and_metal_cannot_execute_implicitly(self):
        device = plan.Device("test Metal", 16384, 15000, unified=True)
        p = plan.choose(device, backend="metal")
        self.assertIsNone(p.draft)
        for action in ("serve", "bench"):
            auto = cli.parser().parse_args([action])
            self.assertEqual(cli.config(auto, plan.choose(device)).backend, "cpu")
            with self.assertRaisesRegex(ValueError, "kernel panic"):
                cli.config(cli.parser().parse_args([action]), p)
            explicit = cli.parser().parse_args([action, "--backend", "metal"])
            self.assertIsInstance(cli.config(explicit, p), metal.Config)
        self.assertIsInstance(cli.config(cli.parser().parse_args(["prepare"]), p), metal.Config)
        with self.assertRaisesRegex(ValueError, "Unsupported assistant"):
            plan.choose(device, backend="metal", draft="L3")

    def test_direct_call_checks_full_memory_after_hash_before_import(self):
        order = []
        def detect(index):
            order.append("detect")
            return plan.Device("test Metal", 16384, 11248, unified=True)
        with patch.object(metal, "_check_platform"), \
                patch.object(metal, "prepare", side_effect=lambda *a, **k: order.append("verify")), \
                patch.object(plan, "detect", side_effect=detect), \
                patch.object(metal, "_runtime") as runtime:
            with self.assertRaisesRegex(ValueError, "Free RAM"):
                with metal.open_apple(metal.Config(backend="metal"), report=lambda _: None):
                    self.fail("loaded model")
            self.assertEqual(order, ["verify", "detect"])
            runtime.assert_not_called()
            self.assertFalse(metal._lock.locked())

    def test_direct_hybrid_rechecks_memory_after_hash_before_import(self):
        cfg = metal.Config(backend="hybrid", gpu_layers=5, vision=True)
        available = plan.Device("test Apple", 16384, 15000, unified=True)
        selected = plan.choose(available, gpu_layers=5, vision=True)
        low = plan.Device("test Apple", 16384, selected.required_free_mib - 1, unified=True)
        order = []

        def detect(index):
            order.append("detect")
            return low

        with patch.object(metal, "_check_platform"), \
                patch.object(metal, "prepare", side_effect=lambda *a, **k: order.append("verify")), \
                patch.object(plan, "detect", side_effect=detect), \
                patch.object(metal, "_cpu_device") as device, patch.object(metal, "_runtime") as runtime:
            with self.assertRaisesRegex(ValueError, "free RAM"):
                with metal.open_apple(cfg, report=lambda _: None):
                    self.fail("loaded hybrid model without enough memory")
            self.assertEqual(order, ["verify", "detect"])
            device.assert_not_called()
            runtime.assert_not_called()
            self.assertFalse(metal._lock.locked())

    def test_teardown_waits_before_releasing_cache_and_restores_device(self):
        rt = FakeRuntime()
        rt.ceiling = Mock()
        rt.preflight = lambda _: SimpleNamespace(arch="muse-glimmer")
        rt.gmlx = Mock()
        rt.gmlx.load_model.return_value = (rt, {"model_type": "muse_glimmer"}, Tokenizer())
        rt.mx.default_device = lambda: "cpu"
        rt.mx.set_default_device = lambda device: rt.calls.append(("device", device))
        rt.mx.clear_cache = lambda: rt.calls.append(("clear",))
        device = plan.Device("test Metal", 16384, 14000, unified=True)
        with patch.object(metal, "_check_platform"), patch.object(metal, "prepare"), \
                patch.object(plan, "detect", return_value=device), \
                patch.object(metal, "_runtime", return_value=rt), \
                patch.object(metal, "_install_fast_embedding", return_value=False):
            with metal.open_apple(metal.Config(backend="metal"), report=lambda _: None) as backend:
                self.assertTrue(metal._lock.locked())
            self.assertTrue(backend._closed)
            self.assertFalse(metal._lock.locked())
            self.assertEqual(rt.calls, [
                ("device", "gpu"), ("sync", "gpu"), ("release", 0), ("clear",), ("device", "cpu")
            ])
            rt.ceiling.forget_untracked_weights.assert_called_once()

    def test_formatter_uses_gguf_template(self):
        tokenizer = Tokenizer()
        formatter = metal.Formatter(tokenizer)
        body = {"messages": [{"role": "user", "content": "hi"}],
                "reasoning_effort": "high"}
        self.assertEqual(formatter.encode(body, today="2026-12-28"), [1, 2, 3])
        messages, options = tokenizer.calls[0]
        self.assertEqual(messages, body["messages"])
        self.assertEqual(options["reasoning_effort"], "high")
        self.assertEqual(options["current_date"], "2026-12-28")
        self.assertTrue(options["add_generation_prompt"])
        self.assertIs(options["return_dict"], False)

    def test_formatter_ignores_transformers_thinking_alias(self):
        tokenizer = Tokenizer()
        formatter = metal.Formatter(tokenizer)
        formatter.encode({"messages": [{"role": "assistant", "content": "x",
                                          "thinking": "not native"}]})
        messages, _ = tokenizer.calls[0]
        self.assertNotIn("thinking", messages[0])

    def test_direct_answer_preserves_token_protocol_and_tool_choice(self):
        tokenizer = Tokenizer()
        tokenizer.encode = Mock(return_value=[30, 200002])
        tokenizer.decode = lambda ids, **kw: "".join({30: " to=user", 5: "blue"}[i] for i in ids)
        fmt = metal.Formatter(tokenizer, direct_answer=True)
        data = {"messages": [{"role": "user", "content": "color?"}]}
        self.assertEqual(fmt.encode(data), [1, 2, 3, 30, 200002])
        self.assertEqual(list(fmt.events([5, 200008], {})), [{"content": "blue"}])
        self.assertEqual(list(fmt.events([5, 200008], {}, progress=True)),
                         [{"content": "blue", "zarya_tokens": 2}])
        self.assertEqual(fmt.encode(dict(data, tools=[{"type": "function"}])), [1, 2, 3])
        self.assertEqual(list(fmt.events([30, 200002, 5, 200008], {})), [{"content": "blue"}])
        self.assertEqual(list(fmt.events([30, 200002, 5, 200008], {}, progress=True)),
                         [{"content": "blue", "zarya_tokens": 4}])

    def backend(self, gpu_layers=0):
        runtime = FakeRuntime()
        cfg = metal.Config(backend="hybrid" if gpu_layers else "metal", gpu_layers=gpu_layers)
        backend = metal.Backend(runtime, runtime, Tokenizer(), cfg, "model-fingerprint")
        return runtime, backend

    def test_mapped_warmup_once_and_decode_only_io(self):
        rt = FakeRuntime()
        rt.mx.clear_cache = Mock()
        cfg = metal.Config(backend="tcq", target="TCQ2", tcq_mapped=True, tcq_warm_embeddings=True)
        backend = metal.Backend(rt, rt, Tokenizer(), cfg, "mapped")
        backend.mapped_bytes = 4096
        backend._warm_tables = (object(),)
        backend._guard = SimpleNamespace(check=Mock(), initial=0, peak=0)
        rt.replies = [10, 200008, 11, 200008]
        with patch("ze.tcq_mapped.warm_embeddings") as warm, \
                patch("ze.tcq_mapped.io_counters", side_effect=[(9, 1234), (11, 2234), None]):
            self.assertEqual(list(backend.generate([1, 2], 2)), [10, 200008])
            self.assertEqual(backend.last["decode_read_bytes"], 1000)
            self.assertEqual(backend.last["decode_pageins"], 2)
            self.assertEqual(backend.last["copied_bytes"], 0)
            self.assertEqual(backend.last["mapped_bytes"], 4096)
            self.assertIn("embedding_warm_s", backend.last)
            self.assertEqual(list(backend.generate([4, 5], 2)), [11, 200008])
            self.assertNotIn("decode_read_bytes", backend.last)
            self.assertNotIn("embedding_warm_s", backend.last)
            warm.assert_called_once()
        self.assertEqual(rt.mx.clear_cache.call_count, 2)

    def test_generation_preserves_eos_and_reuses_exact_prefix(self):
        runtime, backend = self.backend()
        runtime.replies = [10, 200008, 11, 200008]
        first = list(backend.generate([1, 2, 3], 2, seed=7))
        self.assertEqual(first, [10, 200008])
        self.assertEqual(backend.last["reused"], 0)
        second_prompt = [1, 2, 3, 10, 200008, 4]
        second = list(backend.generate(second_prompt, 2, seed=8))
        self.assertEqual(second, [11, 200008])
        self.assertEqual(backend.last["reused"], 4)
        self.assertEqual((backend.last["prompt"], backend.last["completion"]), (6, 2))
        self.assertEqual(backend.last["finish"], "stop")
        self.assertEqual([c[1] for c in runtime.calls if c[0] == "prefill"], [[1, 2], [200008]])
        self.assertEqual([c[1] for c in runtime.calls if c[0] == "decode"], [[3], [10], [4], [11]])
        self.assertEqual(runtime.calls.count(("sync", "gpu")), 2)

    def test_cancellation_discards_partial_kv(self):
        runtime, backend = self.backend()
        runtime.replies = [10, 200008]
        stream = backend.generate([1, 2, 3], 2)
        self.assertEqual(next(stream), 10)
        stream.close()
        self.assertFalse(backend._active)
        self.assertEqual(backend._cache_tokens, [])
        self.assertEqual(backend._cache[0].offset, 0)
        self.assertEqual(backend.last["finish"], "cancelled")
        self.assertEqual(runtime.calls[-2:], [("sync", "gpu"), ("release", 3)])
        self.assertEqual(runtime.replies, [200008])

    def test_hybrid_cancel_drains_gpu_then_cpu_before_replacing_kv(self):
        rt, backend = self.backend(gpu_layers=5)
        rt.run_request_step = Mock(side_effect=AssertionError("Hybrid prefill must use the fixed batch limit"))
        rt.replies = [10, 200008]
        stream = backend.generate(list(range(260)), 2)
        self.assertEqual(next(stream), 10)
        stream.close()
        self.assertEqual([len(rows) for op, rows in rt.calls if op == "prefill"], [128, 128, 3])
        self.assertEqual(rt.calls[-3:], [("sync", "gpu"), ("sync", "cpu"), ("release", 260)])
        self.assertEqual(backend.last["finish"], "cancelled")
        self.assertEqual(backend._cache_tokens, [])
        self.assertEqual(backend._cache[0].offset, 0)
        self.assertEqual(list(backend.generate([1], 1)), [200008])
        self.assertEqual(backend.last["reused"], 0)

    def test_hybrid_failure_drains_both_devices_and_blocks_reuse(self):
        rt, backend = self.backend(gpu_layers=7)
        self.hybrid_pressure.side_effect = [None, ValueError("memory pressure")]
        with self.assertRaisesRegex(ValueError, "memory pressure"):
            list(backend.generate([1] * 260, 2))
        self.assertFalse(backend._active)
        self.assertEqual(rt.calls[-3:], [("sync", "gpu"), ("sync", "cpu"), ("release", 128)])
        self.assertEqual(backend._cache_tokens, [])
        self.assertEqual(backend._cache[0].offset, 0)
        with self.assertRaisesRegex(metal.MetalError, "cannot be reused"):
            backend.reset()

    def test_hybrid_gpu_sync_failure_still_drains_cpu_and_retains_kv(self):
        rt, backend = self.backend(gpu_layers=5)
        rt.replies = [10]

        def synchronize(device):
            rt.calls.append(("sync", device))
            if device == "gpu":
                raise RuntimeError("lost device")

        rt.mx.synchronize = synchronize
        with self.assertRaisesRegex(RuntimeError, "lost device"):
            list(backend.generate([1], 1))
        self.assertEqual(rt.calls[-2:], [("sync", "gpu"), ("sync", "cpu")])
        self.assertFalse(any(call[0] == "release" for call in rt.calls))
        with self.assertRaisesRegex(metal.MetalError, "cannot be reused"):
            backend.reset()

    def test_invalid_sampling_does_not_taint_backend(self):
        runtime, backend = self.backend()
        with self.assertRaises(ValueError):
            list(backend.generate([1], 1, top_k=metal.VOCAB + 1))
        runtime.replies = [200008]
        self.assertEqual(list(backend.generate([1], 1)), [200008])

    def test_greedy_penalties_and_full_vocab_top_k_match_native(self):
        runtime, backend = self.backend()
        runtime.replies = [200008]
        list(backend.generate([1], 1, temp=0, top_k=metal.VOCAB,
                              presence=1.0, frequency=-1.0))
        sampler = next(call for call in runtime.calls if call[0] == "sampler")
        self.assertEqual(sampler[1]["top_k"], 0)
        processor = next(call for call in runtime.calls if call[0] == "processors")
        self.assertEqual(processor[1]["presence_penalty"], 1.0)
        self.assertEqual(processor[1]["frequency_penalty"], -1.0)

    def test_prefill_eval_before_decode_and_no_forward_past_limit(self):
        rt, backend = self.backend()
        rt.replies = [7, 8]
        prompt = list(range(260))
        self.assertEqual(list(backend.generate(prompt, 2, temp=0.5)), [7, 8])
        self.assertEqual(backend.last["finish"], "length")
        self.assertEqual(backend.last["kv"], 261)
        self.assertEqual(backend._cache_tokens, prompt + [7])
        self.assertEqual([c for c in rt.calls if c[0] in {"prefill", "eval", "decode"}], [
            ("prefill", prompt[:128]), ("eval", [128]),
            ("prefill", prompt[128:256]), ("eval", [256]),
            ("prefill", prompt[256:-1]), ("eval", [259]),
            ("decode", [259]), ("decode", [7]),
        ])

    def test_failed_forward_synchronizes_before_discard(self):
        rt, backend = self.backend()
        rt.replies = [metal.VOCAB]
        with self.assertRaisesRegex(metal.MetalError, "vocabulary"):
            list(backend.generate([1], 1))
        self.assertFalse(backend._active)
        self.assertEqual(rt.calls[-2:], [("sync", "gpu"), ("release", 1)])

    def test_pressure_stops_long_prompt_before_next_chunk(self):
        rt, backend = self.backend()
        self.pressure.side_effect = [None, ValueError("memory pressure")]
        with self.assertRaisesRegex(ValueError, "memory pressure"):
            list(backend.generate([1] * 2048, 8))
        self.assertEqual([c[0] for c in rt.calls if c[0] in {"prefill", "decode"}], ["prefill"])
        self.assertEqual(rt.calls[-2:], [("sync", "gpu"), ("release", 128)])
        self.assertEqual(backend._cache_tokens, [])

    def test_pressure_stops_decode(self):
        rt, backend = self.backend()
        rt.replies = [7] * 40
        self.pressure.side_effect = [None, ValueError("memory pressure")]
        with self.assertRaisesRegex(ValueError, "memory pressure"):
            list(backend.generate([1], 40))
        self.assertEqual(backend.last["completion"], 32)
        self.assertEqual(rt.calls[-2:], [("sync", "gpu"), ("release", 32)])

    def test_failed_sync_blocks_reuse(self):
        rt, backend = self.backend()
        rt.replies = [7]
        with patch.object(rt.mx, "synchronize", side_effect=RuntimeError("lost device")):
            with self.assertRaisesRegex(RuntimeError, "lost device"):
                list(backend.generate([1], 1))
        self.assertFalse(backend._active)
        self.assertFalse(any(c[0] == "release" for c in rt.calls))
        with self.assertRaisesRegex(metal.MetalError, "cannot be reused"):
            backend.reset()


if __name__ == "__main__":
    unittest.main()
