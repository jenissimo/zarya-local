# SPDX-License-Identifier: Apache-2.0
"""Assistant geometry, cache accounting and tiny CPU references without MLX."""
from contextlib import nullcontext
from importlib.util import find_spec
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ze import tcq_draft as td


class DraftChecks(unittest.TestCase):
    def test_tensor_inventory_and_budget(self):
        tensors = {
            key: SimpleNamespace(shape=shape, nbytes=size * math.prod(shape),
                                 dtype=SimpleNamespace(str=f"<u{size}"))
            for key, (size, shape) in td._layout().items()
        }
        td._check_tensors(tensors)
        self.assertEqual(len(tensors), 173)
        self.assertEqual(sum(t.nbytes for t in tensors.values()), 1_710_995_968)
        self.assertEqual(tensors["fc.weight"].shape, (6656, 4160))
        self.assertEqual(td.CAPTURE_LAYERS, (1, 13, 25, 37, 49))
        with patch.object(td, "WEIGHT_BYTES", td.WEIGHT_BYTES - 1), self.assertRaises(ValueError):
            td._check_tensors(tensors)
        tensors["fc.weight"].dtype.str = "<f4"
        with self.assertRaisesRegex(ValueError, "fc.weight"):
            td._check_tensors(tensors)
        del tensors["fc.weight"]
        with self.assertRaisesRegex(ValueError, "inventory"):
            td._check_tensors(tensors)

    def test_mapped_draft_rejects_partial_views_and_never_copies_codes(self):
        tensors = {
            key: SimpleNamespace(shape=shape, nbytes=size * math.prod(shape),
                                 dtype=SimpleNamespace(str=f"<u{size}", itemsize=size))
            for key, (size, shape) in td._layout().items()
        }
        mx = Mock()
        mx.default_device.return_value = mx.cpu
        mapped = {k: SimpleNamespace(shape=a.shape, dtype=mx.uint32) for k, a in tensors.items()
                  if a.dtype.itemsize == 4}
        self.assertEqual(len(mapped), 46)
        guard = Mock()
        with self.assertRaisesRegex(ValueError, "Incomplete mapped"):
            td.load(mx, None, tensors, mapped={}, guard=guard)
        mx.array.assert_not_called()
        draft = td.load(mx, None, tensors, mapped=mapped, guard=guard)
        self.assertTrue(all(draft.weights[k] is a for k, a in mapped.items()))
        self.assertTrue(all(c.args[0].dtype.itemsize == 2 for c in mx.array.call_args_list))
        self.assertEqual(mx.array.call_count, len(tensors) - len(mapped) - 2)
        guard.check.assert_called()

    def test_validation_precedes_device_dispatch(self):
        drafter = td.Drafter(None, None, {}, None, None)
        caps = [SimpleNamespace(shape=(1, 2, 6656))] * 5
        for n in (0, -1, True, 3, 1.5):
            with self.assertRaises(ValueError):
                drafter.append(caps, n)
        for values in ([], caps[1:], caps[:4] + [SimpleNamespace(shape=(1, 3, 6656))],
                       [SimpleNamespace(shape=(1, 129, 6656))] * 5):
            with self.assertRaises(ValueError):
                drafter.append(values)
        with self.assertRaises(ValueError):
            drafter.propose(42, 4)
        drafter.offset = 10
        for count in (11, -1, 1.5, True):
            with self.assertRaises(ValueError):
                drafter.trim(count)
        for anchor, block in ((-1, 2), (202048, 2), (True, 2), (42, 3), (42, 2.0)):
            with self.assertRaises(ValueError):
                drafter.propose(anchor, block)
        drafter.offset = 2046
        with self.assertRaises(ValueError):
            drafter.propose(42, 4)
        with self.assertRaises(ValueError):
            drafter.append(caps)


@unittest.skipUnless(find_spec("numpy"), "NumPy required for draft reference checks")
class DraftArithmetic(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.np = np
        self.mx = SimpleNamespace(
            cpu="cpu", gpu="gpu", stream=lambda _: nullcontext(),
            eval=lambda *_: None, synchronize=lambda *_: None,
            array=np.array, zeros_like=np.zeros_like, concatenate=np.concatenate,
            float16=np.float16, int32=np.int32,
        )
        self.enterContext(patch.object(td.apple_split, "check_pressure"))

    def test_context_uses_only_verified_rows_and_can_be_trimmed(self):
        np = self.np
        drafter = td.Drafter(self.mx, None, {}, None, None)
        inputs = []

        def fake_projection(name, x):
            if name == "fc":
                inputs.append(x[0, :, ::6656].tolist())
                return x[:, :, :1]
            return np.repeat(x, 1024, axis=-1)

        drafter._linear = fake_projection
        drafter._norm = lambda name, x: x
        drafter._rotate = lambda name, x: x.reshape(1, x.shape[1], 8, 128).transpose(0, 2, 1, 3)
        caps = [np.broadcast_to(np.arange(3).reshape(1, 3, 1) + i, (1, 3, 6656)) for i in range(5)]
        drafter.append(caps)
        drafter.append(caps, 2)
        self.assertEqual(inputs[1], [[0, 1, 2, 3, 4], [1, 2, 3, 4, 5]])
        self.assertEqual(drafter.offset, 5)
        self.assertEqual(drafter.trim(1), 1)
        self.assertEqual(drafter.offset, 4)
        for k, v in drafter._kv:
            self.assertEqual(k[0, 0, :, 0].tolist(), [0, 1, 2, 0])
            self.assertTrue(np.array_equal(k, v))
        self.assertEqual(drafter.trim(4), 4)
        self.assertEqual((drafter.offset, drafter._kv), (0, []))

    def test_proposal_attention_keeps_context_and_rotates_at_absolute_offset(self):
        np = self.np
        old = np.ones((1, 8, 3, 128), dtype=np.float16)
        draft = td.Drafter(self.mx, None, {}, None, None)
        draft.offset = 3
        draft._kv = [(old, old)]
        rotations = []

        def rotate(h, dims, **kw):
            rotations.append((h.shape, dims, kw))
            return h

        def attention(q, k, v, *, scale):
            self.assertEqual(scale, 128 ** -0.5)
            for item in (k, v):
                self.assertEqual(item.shape, (1, 8, 7, 128))
                self.assertTrue(np.array_equal(item[:, :, :3], old))
                self.assertFalse(item[:, :, 3:].any())
            return q

        self.mx.fast = SimpleNamespace(rope=rotate, scaled_dot_product_attention=attention)
        self.mx.sigmoid = lambda x: x
        draft._norm = lambda name, x: x
        draft._conv = lambda name, x: (x, np.zeros((1, 4, 2, 1)))
        sizes = {"q_proj": 4096, "k_proj": 1024, "v_proj": 1024}
        draft._linear = lambda name, x: np.zeros((1, 4, sizes.get(name.split(".")[-1], 1)))
        draft._layer(0, np.zeros((1, 4, 1)))
        params = dict(offset=3, scale=1.0, traditional=False, base=500000.)
        self.assertEqual(rotations, [((1, 32, 4, 128), 128, params),
                                     ((1, 8, 4, 128), 128, params)])
        self.assertIs(draft._kv[0][0], old)
        self.assertIs(draft._kv[0][1], old)
        self.assertEqual(draft.offset, 3)

    def test_dynamic_taps_follow_each_channel_group(self):
        np = self.np
        rng = np.random.default_rng(91)
        base = rng.standard_normal((2, 2, 32))
        coefficients = rng.standard_normal((1, 4, 2, 2, 2))
        x = rng.standard_normal((1, 4, 32))
        drafter = td.Drafter(self.mx, None, {"conv.base_kernel": base}, None, None)
        drafter._linear = lambda name, h: coefficients
        with patch.object(td, "_WIDTH", 32):
            first, outgoing = drafter._conv("conv", x)
        second = td._mix(self.mx, x, outgoing)
        for phase, actual in enumerate((first, second)):
            reference = np.zeros_like(x)
            for t in range(4):
                for lag in range(min(2, t + 1)):
                    for channel in range(32):
                        weight = base[phase, lag, channel] + coefficients[0, t, phase, lag, channel // 16]
                        reference[0, t, channel] += weight * x[0, t - lag, channel]
            np.testing.assert_allclose(actual, reference)

    def test_shortlist_matches_global_partition_even_for_clustered_leaders(self):
        np = self.np
        rng = np.random.default_rng(23)
        row = rng.permutation(td._VOCAB).astype(np.float32)
        for clustered in (False, True):
            if clustered:
                row[-16:] = td._VOCAB + np.arange(16)
            codes = td._shortlist(row)
            self.assertIsNotNone(codes)
            np.testing.assert_array_equal(np.sort(codes), np.sort(np.argpartition(row, -16)[-16:]))
        self.assertIsNone(td._shortlist(row[:20]))
        self.assertIsNone(td._shortlist(row[:-1]))
        row.fill(0)
        row[::64][:15] = 1
        self.assertIsNone(td._shortlist(row))

    def test_sparse_selector_matches_original_partition_and_bf16_scores(self):
        np = self.np
        rng = np.random.default_rng(111)

        def bf16(values):
            return (values.astype(np.float32).view(np.uint32) >> 16).astype(np.uint16)

        def expand(bits):
            return (bits.astype(np.uint32) << np.uint32(16)).view(np.float32)

        def reference(anchor, logits, features, pred, succ):
            scores = logits.astype(np.float32)
            candidates = np.argpartition(scores, -16, axis=1)[:, -16:]
            path = []
            for row, codes, projected in zip(scores, candidates, features.astype(np.float32), strict=True):
                edge = expand(succ[codes]) @ (expand(pred[anchor]) * projected)
                anchor = int(codes[np.argmax(row[codes] + edge)])
                path.append(anchor)
            return path

        n = 2048
        shape = (n, td._RANK)
        pred = bf16(rng.standard_normal(shape, dtype=np.float32))
        succ = bf16(rng.standard_normal(shape, dtype=np.float32))
        features = rng.standard_normal((3, td._RANK)).astype(np.float16)
        logits = rng.standard_normal((3, n)).astype(np.float16)
        self.assertEqual(td._select(7, logits, features, pred, succ),
                         reference(7, logits, features, pred, succ))
        # Ties across the last slot, all equal, and nonfinite inputs.
        logits.fill(0)
        logits[0, :15] = 1
        logits[2, :3] = [np.nan, np.inf, -np.inf]
        self.assertEqual(td._select(7, logits, features, pred, succ),
                         reference(7, logits, features, pred, succ))

        # All adjusted scores tie while the raw top 16 are unique.
        logits = rng.permutation(n).reshape(1, n).astype(np.float16)
        self.assertIsNotNone(td._shortlist(logits[0]))
        pred = bf16(np.ones((n, 1)))
        succ = bf16((n - logits[0]).reshape(n, 1))
        features = np.ones((1, 1), dtype=np.float16)
        self.assertEqual(td._select(7, logits, features, pred, succ),
                         reference(7, logits, features, pred, succ))

    def test_proposals_use_raw_target_head_and_chain_selector_decisions(self):
        np = self.np
        pred = np.zeros((20, 2), dtype=np.uint16)
        succ = np.zeros_like(pred)
        pred[2, 0] = pred[5, 1] = succ[5, 0] = succ[7, 1] = 0x3F80  # BF16 one.
        calls = []

        def embedding(ids):
            calls.append(ids.tolist())
            return np.ones((1, ids.shape[1], 2), dtype=np.float16)

        def head(x):
            result = np.full((1, x.shape[1], 20), -2., dtype=np.float16)
            result[..., 0] = 0.5
            result[..., [5, 7]] = 0.
            return result

        target = SimpleNamespace(model=SimpleNamespace(embed_tokens=embedding), lm_head=head)
        draft = td.Drafter(self.mx, target, {td._SELECT: np.eye(2)}, pred, succ)
        draft._norm = lambda name, x: x
        draft._layer = lambda i, x: x
        draft.offset = 25
        self.assertEqual(draft.propose(2, 2), [5])
        self.assertEqual(draft.propose(2, 4), [5, 7, 0])
        self.assertEqual(calls, [[[2, 201818]], [[2, 201818, 201818, 201818]]])
        self.assertEqual(draft.propose(2, 5), [5, 7, 0, 0])
        self.assertEqual(draft.propose(2, 6), [5, 7, 0, 0, 0])
        self.assertEqual(draft.propose(2, 8), [5, 7, 0, 0, 0, 0, 0])
        self.assertEqual(draft.offset, 25)


if __name__ == "__main__":
    unittest.main()
