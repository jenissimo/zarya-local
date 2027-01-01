# SPDX-License-Identifier: Apache-2.0
"""Greedy Muse DFlash2 proposals for the pinned NetProjects 4-bit assistant.

One sequence, unrotated cache only. The caller owns verification against the
target and commits just the target's verified input rows with append().
The capture points and draft score convention match mlx-vlm 0.8.6.
"""
from __future__ import annotations

from . import apple_split, plan

CAPTURE_LAYERS = (1, 13, 25, 37, 49)  # Zero-based residuals after each layer.
MAX_CONTEXT = 2047
_MASK = 201818
_WIDTH = 6656
_VOCAB = 202048
_DEPTH = 5
_HEAD = 128
_RANK = 256
_TOP = 16
_GROUP = 16
_PRED = "candidate_selector.predecessor_codebook.weight"
_SUCC = "candidate_selector.successor_codebook.weight"
_SELECT = "candidate_selector.hidden_projection.weight"
WEIGHT_BYTES = 1_504_098_816


def _layout():
    """Exact shard layout. BF16 arrives as raw uint16 words in tcq_files."""
    layout = {_PRED: (2, (_VOCAB, _RANK)), _SUCC: (2, (_VOCAB, _RANK)),
              _SELECT: (2, (_RANK, _WIDTH))}

    def norm(key, dim=_WIDTH):
        layout[key + ".weight"] = (2, (dim,))

    def affine(key, out, width=_WIDTH):
        layout[key + ".weight"] = (4, (out, width // 8))
        layout[key + ".biases"] = layout[key + ".scales"] = (2, (out, width // 64))

    affine("fc", _WIDTH, _WIDTH * len(CAPTURE_LAYERS))
    norm("hidden_norm")
    norm("norm")
    for i in range(_DEPTH):
        prefix = f"layers.{i}."
        norm(prefix + "input_layernorm")
        norm(prefix + "post_attention_layernorm")
        norm(prefix + "self_attn.q_norm", _HEAD)
        norm(prefix + "self_attn.k_norm", _HEAD)
        affine(prefix + "self_attn.q_proj", 4096)
        affine(prefix + "self_attn.k_proj", 1024)
        affine(prefix + "self_attn.v_proj", 1024)
        affine(prefix + "self_attn.o_proj", _WIDTH, 4096)
        affine(prefix + "mlp.up_proj", 19968)
        affine(prefix + "mlp.gate_proj", 19968)
        affine(prefix + "mlp.down_proj", _WIDTH, 19968)
        for conv in ("attention_conv.", "mlp_conv."):
            layout[prefix + conv + "base_kernel"] = (2, (2, 2, _WIDTH))
            affine(prefix + conv + "kernel_projection", 4 * _WIDTH // _GROUP)
    return layout


def _check_tensors(tensors):
    layout = _layout()
    if tensors.keys() != layout.keys():
        raise ValueError("Unexpected DFlash2 tensor inventory")
    size = 0
    for key, (width, shape) in layout.items():
        value = tensors[key]
        if value.shape != shape or value.dtype.str != f"<u{width}":
            raise ValueError(f"Unexpected DFlash2 tensor layout for {key}")
        if key not in (_PRED, _SUCC):
            size += value.nbytes
    if size != WEIGHT_BYTES:
        raise ValueError("DFlash2 weights do not match the planned layout")


def load(mx, target_model, tensors, *, mapped=None, guard=None):
    """Use verified, mapped arrays. No placeholder model or device wiring."""
    if mx.default_device() != mx.cpu:
        raise RuntimeError("Load DFlash2 on the outer CPU stream")
    _check_tensors(tensors)
    check = guard.check if guard else apple_split.check_pressure
    if mapped is not None:
        # A partial map must never cause a silent allocation of the suffix.
        if set(mapped) != {k for k, a in tensors.items() if a.dtype.itemsize == 4}:
            raise ValueError("Incomplete mapped DFlash2 projections")
    weights = {}
    for key, tensor in tensors.items():
        if key in (_PRED, _SUCC):
            continue
        check()
        if mapped is not None and tensor.dtype.itemsize == 4:
            packed = mapped[key]
            if packed.shape != tensor.shape or packed.dtype != mx.uint32:
                raise ValueError("Incorrect mapped DFlash2 projection")
            weights[key] = packed
            continue
        packed = mx.array(tensor)
        if tensor.dtype.itemsize == 2:
            packed = packed.view(mx.bfloat16).astype(mx.float16)
        mx.eval(packed)
        weights[key] = packed
    check()
    return Drafter(mx, target_model, weights, tensors[_PRED], tensors[_SUCC], guard=guard)


def _mix(mx, x, coefficients):
    """Two causal taps, with a zero predecessor at the start of the block."""
    past = mx.concatenate([mx.zeros_like(x[:, :1]), x[:, :-1]], axis=1)
    return x * coefficients[:, :, 0] + past * coefficients[:, :, 1]


def _shortlist(row):
    """Find the top 16 without partitioning the full vocabulary, or defer on ties."""
    import numpy as np

    width = 64
    keep = _TOP + 1
    if row.size % width or row.size <= width * keep or not np.isfinite(row).all():
        return None

    # Each of the 17 retained blocks contains at least one score as
    # high as every discarded score. Their union therefore contains the
    # top 17 values, even when many leaders share a single block.
    blocks = row.reshape(-1, width)
    groups = np.argpartition(blocks.max(axis=1), -keep)[-keep:]
    values = blocks[groups].reshape(-1)
    best = np.argpartition(values, -keep)[-keep:]
    if values[best[0]] == values[best[1:]].min():
        return None  # The original partition decides who wins a tie at rank 16.
    return groups[best[1:] // width] * width + best[1:] % width


def _select(anchor, logits, features, pred, succ):
    """Score only top-16 pairs. Read sparse codebook rows on the CPU."""
    import numpy as np

    def expand(bits):
        return (bits.astype(np.uint32) << np.uint32(16)).view(np.float32)

    scores = np.asarray(logits, dtype=np.float32)
    path = []
    for row, projected in zip(scores, np.asarray(features, dtype=np.float32), strict=True):
        context = expand(pred[anchor]) * projected
        codes = _shortlist(row)
        if codes is not None:
            adjusted = row[codes] + expand(succ[codes]) @ context
            # argmax breaks ties in partition order, which can differ here.
            if not np.isfinite(adjusted).all() or np.count_nonzero(adjusted == adjusted.max()) != 1:
                codes = None
        if codes is None:
            codes = np.argpartition(row, -_TOP)[-_TOP:]
            adjusted = row[codes] + expand(succ[codes]) @ context
        anchor = int(codes[np.argmax(adjusted)])
        path.append(anchor)
    return path


class Drafter:
    """Only committed context enters the assistant's KV. Proposals are read-only."""

    def __init__(self, mx, target_model, weights, pred, succ, *, guard=None):
        self.check = guard.check if guard else apple_split.check_pressure
        self.mx = mx
        self.target = target_model
        self.weights = weights
        self.pred, self.succ = pred, succ
        self.reset()

    def reset(self):
        self.offset = 0
        self._kv = []

    def trim(self, count):
        """Remove count committed tokens from the tail when reusing a prefix."""
        if type(count) is not int or not 0 <= count <= self.offset:
            raise ValueError("Invalid DFlash2 trim amount")
        if count:
            length = self.offset - count
            if not length:
                self.reset()
            else:
                with self.mx.stream(self.mx.gpu):
                    cache = [(k[:, :, :length], v[:, :, :length]) for k, v in self._kv]
                    self.mx.eval([item for pair in cache for item in pair])
                self._kv, self.offset = cache, length
        return count

    def _norm(self, key, x):
        return self.mx.fast.rms_norm(x, self.weights[key + ".weight"], 1e-5)

    def _linear(self, key, x):
        w = self.weights
        return self.mx.quantized_matmul(
            x, w[key + ".weight"], w[key + ".scales"], w[key + ".biases"],
            transpose=True, group_size=64, bits=4,
        )

    def _rotate(self, name, x):
        h = self._norm(name, x.reshape(1, x.shape[1], -1, _HEAD))
        return self.mx.fast.rope(h.transpose(0, 2, 1, 3), _HEAD, traditional=False,
                                 base=500000.0, scale=1.0, offset=self.offset)

    def _keys_values(self, i, x):
        prefix = f"layers.{i}.self_attn."
        keys = self._rotate(prefix + "k_norm", self._linear(prefix + "k_proj", x))
        values = self._linear(prefix + "v_proj", x).reshape(1, x.shape[1], 8, _HEAD)
        values = values.transpose(0, 2, 1, 3)
        if self.offset:
            old_k, old_v = self._kv[i]
            keys = self.mx.concatenate([old_k, keys], axis=2)
            values = self.mx.concatenate([old_v, values], axis=2)
        return keys, values

    def append(self, caps, count=None):
        """Commit a prefill chunk or a verified prefix of the current block."""
        if len(caps) != len(CAPTURE_LAYERS) or len(caps[0].shape) != 3:
            raise ValueError("Missing DFlash2 target captures")
        n = caps[0].shape[1]
        if not 1 <= n <= 128 or any(cap.shape != (1, n, _WIDTH) for cap in caps):
            raise ValueError("Incorrect DFlash2 capture dimensions")
        count = n if count is None else count
        if type(count) is not int or not 1 <= count <= n or self.offset + count > MAX_CONTEXT:
            raise ValueError("Invalid DFlash2 context length")
        mx = self.mx
        self.check()
        with mx.stream(mx.gpu):
            x = mx.concatenate([cap[:, :count] for cap in caps], axis=-1).astype(mx.float16)
            context = self._norm("hidden_norm", self._linear("fc", x))
            cache = [self._keys_values(i, context) for i in range(_DEPTH)]
            mx.eval([item for pair in cache for item in pair])
            mx.synchronize(mx.gpu)
        self.check()
        self._kv = cache
        self.offset += count

    def _conv(self, name, h):
        # Two sets of taps (before and after the sublayer), each with one
        # learned constant per channel plus one dynamic term per 16 channels.
        base = self.weights[name + ".base_kernel"].reshape(2, 2, -1, _GROUP)
        dyn = self._linear(name + ".kernel_projection", h).reshape(1, h.shape[1], 2, 2, -1, 1)
        taps = (base + dyn).reshape(1, h.shape[1], 2, 2, _WIDTH)
        return _mix(self.mx, h, taps[:, :, 0]), taps[:, :, 1]

    def _layer(self, i, x):
        mx = self.mx
        p = f"layers.{i}."
        h, outgoing = self._conv(p + "attention_conv", self._norm(p + "input_layernorm", x))
        q = self._rotate(p + "self_attn.q_norm", self._linear(p + "self_attn.q_proj", h))
        k, v = self._keys_values(i, h)
        # All proposal rows attend to each other. Only committed context
        # participates in the next call. No sliding window wraps in this mode.
        h = mx.fast.scaled_dot_product_attention(q, k, v, scale=_HEAD ** -0.5)
        h = h.transpose(0, 2, 1, 3).reshape(1, x.shape[1], -1)
        x = x + _mix(mx, self._linear(p + "self_attn.o_proj", h), outgoing)
        h, outgoing = self._conv(p + "mlp_conv", self._norm(p + "post_attention_layernorm", x))
        gate = self._linear(p + "mlp.gate_proj", h)
        h = gate * mx.sigmoid(gate) * self._linear(p + "mlp.up_proj", h)
        return x + _mix(mx, self._linear(p + "mlp.down_proj", h), outgoing)

    def propose(self, anchor: int, block_size: int) -> list[int]:
        """The target verifies one block of [anchor, *guesses]."""
        if type(anchor) is not int or not 0 <= anchor < _VOCAB:
            raise ValueError("Invalid DFlash2 anchor")
        if type(block_size) is not int or block_size not in plan.TCQ_DRAFT_BLOCKS:
            raise ValueError("DFlash2 requires a block of 2, 4, 5, 6 or 8 rows")
        if not self.offset or self.offset + block_size > MAX_CONTEXT + 1:
            raise ValueError("DFlash2 requires a nonempty, unrotated prefix")
        mx = self.mx
        self.check()
        with mx.stream(mx.cpu):
            ids = mx.array([[anchor] + [_MASK] * (block_size - 1)], dtype=mx.int32)
            x = self.target.model.embed_tokens(ids)
            mx.eval(x)
        with mx.stream(mx.gpu):
            for i in range(_DEPTH):
                x = self._layer(i, x)
                mx.eval(x)
                self.check()
            # This assistant uses the raw shared output projection, before
            # the target's output multiplier and tanh logit softcap.
            hidden = self._norm("norm", x[:, 1:])
            logits = self.target.lm_head(hidden)
            features = hidden @ self.weights[_SELECT].T
            mx.eval(logits, features)
            mx.synchronize(mx.gpu)
        self.check()
        return _select(anchor, logits[0], features[0], self.pred, self.succ)
