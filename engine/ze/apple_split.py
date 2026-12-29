# SPDX-License-Identifier: Apache-2.0
"""Bounded Metal layer offload for a CPU-hosted Glimmer model."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from functools import cache

from . import gguf, plan


@cache
def _sysctl():
    fn = ctypes.CDLL(None, use_errno=True).sysctlbyname
    fn.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                   ctypes.c_void_p, ctypes.c_size_t]
    fn.restype = ctypes.c_int
    return fn


def check_pressure():
    """Require a normal macOS signal before each batch, without forking."""
    level = ctypes.c_uint32()
    size = ctypes.c_size_t(ctypes.sizeof(level))
    status = _sysctl()(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level),
                       ctypes.byref(size), None, 0)
    if status:
        detail = f"sysctl failed (errno={ctypes.get_errno()})"
    elif size.value != ctypes.sizeof(level):
        detail = f"sysctl returned {size.value} bytes (expected {ctypes.sizeof(level)})"
    elif level.value == 1:
        return
    else:
        label = {2: "warning", 4: "critical"}.get(level.value, "unknown")
        detail = f"level={level.value} ({label})"
    raise ValueError(f"macOS memory pressure {detail}. Stopping Metal execution.")


def swap_used():
    """xsw_usage.xsu_used on macOS in bytes. Fail closed for optional residency."""
    values = (ctypes.c_uint64 * 4)()
    size = ctypes.c_size_t(ctypes.sizeof(values))
    status = _sysctl()(b"vm.swapusage", values, ctypes.byref(size), None, 0)
    if status or size.value != ctypes.sizeof(values):
        raise ValueError("Cannot monitor macOS swap usage")
    return values[2]


class MemoryGuard:
    """Abort on pressure or a substantial system-wide swap increase."""
    def __init__(self, *, mx=None, budget_mib=None):
        check_pressure()
        self.initial = self.peak = swap_used()
        self.mx = mx
        self.budget_mib = budget_mib

    def check(self):
        check_pressure()
        used = swap_used()
        self.peak = max(self.peak, used)
        if used > self.initial + 32 * plan.MIB:
            raise ValueError("Swap grew by more than 32 MiB. Stopping TCQ2 execution.")
        if self.mx is not None:
            allocated = self.mx.get_active_memory() + self.mx.get_cache_memory()
            if allocated > self.budget_mib * plan.MIB:
                raise ValueError(f"Mapped DFlash2 exceeded its {self.budget_mib} MiB MLX budget")


def load(mx, target, cfg):
    """Load just the pinned single-file Muse layout, outside MLX residency sets.

    The general gmlx loader can register *every* mapped tensor with Metal.
    Keep the source views untracked and use the gmlx model, remapper, packed
    linear kernels and tokenizer directly. No automatic warm-up or wire pass.
    """
    import mlx_kquant as kq
    import numpy as np
    from mlx.utils import tree_flatten
    from gmlx._vendor.mlx_lm.tokenizer_utils import TokenizerWrapper
    from gmlx.load import loadlog
    from gmlx.load.config_synth import synthesize_config
    from gmlx.load.loader import activation_dtype, build_model, install_kquant_modules
    from gmlx.load.tokenizer import (bundled_chat_template, finish_gguf_tokenizer,
                                     load_tokenizer_from_gguf)
    from gmlx.load.wire import remap_arrays

    if mx.default_device() != mx.cpu:
        raise RuntimeError("Hybrid model must load on CPU")
    check_pressure()
    count = cfg.gpu_layers
    budget = plan.hybrid_weights_mib(cfg.target, cfg.context, count) * plan.MIB
    spec = gguf.profile(cfg.target)
    arrays, codecs, meta, shapes = kq.load_gguf(
        str(target), zero_copy=True, untracked=[t.name for t in spec.tensors])
    with loadlog.quiet():
        model, config = build_model(synthesize_config(meta, shapes))
    arch = meta["general.architecture"]
    family = config["model_type"]
    if arch != "muse-glimmer" or family != "muse_glimmer" or len(model.layers) != 52:
        raise RuntimeError("Unexpected hybrid model layout")
    weights, types, _ = remap_arrays(
        arrays, codecs, arch, fail_on_unknown=True, n_head=model.args.num_attention_heads,
        n_head_kv=model.args.num_key_value_heads)
    del arrays
    dtype = activation_dtype(family)
    if install_kquant_modules(model, types, act_dtype=dtype, hf_weights=weights) != len(codecs):
        raise RuntimeError("Incomplete Muse quantized projections")
    model.eval()

    # The only float parameters in this file are the BF16 embedding and
    # F32 norms. Casting the latter also owns the first CPU layer's input
    # norm, which is fused into the last Metal layer's forward_handoff.
    prefixes = tuple(f"model.layers.{i}." for i in range(count))
    boundary = f"model.layers.{count}.input_layernorm.weight"
    owned = []
    copied = 0
    for name, value in weights.items():
        selected = name.startswith(prefixes) or name == boundary
        if selected:
            copied += value.nbytes
            if copied > budget:
                raise RuntimeError("Metal layer sizes exceed the admitted budget")
            owned.append(name)
        if value.dtype == mx.float32 and name.endswith("norm.weight"):
            weights[name] = value.astype(dtype)
        elif value.dtype == mx.uint8:
            if selected:
                if value.nbytes > plan.MIB:
                    check_pressure()
                weights[name] = mx.array(np.array(value, order="C", copy=True))
        elif name != "model.embed_tokens.weight" or value.dtype != mx.bfloat16:
            raise RuntimeError(f"Unexpected hybrid parameter {name}")
    model.load_weights(list(weights.items()), strict=True)
    named = tree_flatten(model.parameters())
    mx.eval([value for _, value in named])
    if boundary not in owned or kq.verify_zero_copy_views(named, owned):
        raise RuntimeError("Metal parameters must be isolated from all file mappings")
    check_pressure()
    with loadlog.quiet():
        raw = load_tokenizer_from_gguf(meta, arch, chat_template_override=bundled_chat_template(family))
        finish_gguf_tokenizer(raw, family)
    return model, config, TokenizerWrapper(raw, eos_token_ids=getattr(raw, "_gguf_eos_token_ids", None))


@contextmanager
def dispatch(mx, layers, count, before=None, *, group=4, guard=None, overlap=False, window=None):
    """Run a fixed prefix on Metal, with at most one queued group in flight."""
    if overlap and (group != 1 or guard is None):
        raise ValueError("Overlap requires guarded single-layer execution")
    if window is not None and not overlap:
        raise ValueError("TCQ2 window requires guarded single-layer overlap")
    installed = []
    check = guard.check if guard else check_pressure

    def wait_for(index):
        mx.synchronize(mx.gpu)
        if window is not None:
            window.finish(index)

    def wrap(forward, index):
        def step(h, x, *args, **kwargs):
            if mx.default_device() != mx.cpu:
                raise RuntimeError("Unexpected outer MLX device in hybrid inference")
            if index == 0:
                check()
                if before:
                    before()
                mx.eval(h, x)
            if window is not None and window.start(index):
                # Both layer buffers can be live until the previous GPU
                # command completes. Check the budget before dropping either.
                check()
            with mx.stream(mx.gpu):
                if mx.default_device() != mx.gpu:
                    raise RuntimeError("Metal stream unavailable for hybrid inference")
                h, x = forward(h, x, *args, **kwargs)
                # Limit the graph and the amount of queued work. At the
                # split both outputs must be ready for CPU consumption.
                if overlap and index:
                    wait_for(index - 1)
                if overlap and index + 1 < count:
                    check()
                    mx.async_eval(h, x)
                elif index + 1 == count or (index + 1) % group == 0:
                    if overlap and index:
                        check()
                    mx.eval(h, x)
                    wait_for(index)
                    check()
            return h, x
        return step

    try:
        for index, layer in enumerate(layers[:count]):
            object.__setattr__(layer, "forward_handoff", wrap(layer.forward_handoff, index))
            installed.append(layer)
        yield
    finally:
        for layer in installed:
            object.__delattr__(layer, "forward_handoff")
