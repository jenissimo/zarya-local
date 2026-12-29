# SPDX-License-Identifier: Apache-2.0
"""Embedded Muse Glimmer inference on Apple Silicon through gmlx/MLX (CPU or Metal).

The module is deliberately safe to import on non-Apple hosts: gmlx, MLX and
the Metal kernel extension are imported only by :func:`open_apple`. Model
provisioning verifies the pinned GGUF or TCQ2 files before loading.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date
import gc
import hashlib
from importlib import metadata
from itertools import chain
import json
import math
import os
from pathlib import Path
import platform
import threading
import time
from typing import Any, Iterator

from . import apple_split, apple_vision, gguf, plan
from .glimmer import Glimmer, prepare as prepare_messages
from .runtime import models


CACHE = Path.home() / ".cache" / "zarya" / "laptop"
VOCAB = 202048
GMLX_VERSION = "0.6.0"
KQUANT_VERSION = "0.7.2"
MLX_VERSION = "0.33.0"
DOWNLOAD_RATE = 8_000_000
PREFILL_STEP = 128
CPU_PREFILL_STEP = 256
_MARKERS = ("start", "message", "eom", "eot", "end_of_text")
_lock = threading.Lock()


class MetalError(RuntimeError):
    """The pinned embedded Metal runtime is unavailable or inconsistent."""


@dataclass(frozen=True, slots=True)
class Config:
    target: str = "IQ2_XS"
    context: int = 4096
    cache: Path = CACHE
    target_path: Path | None = None
    index: int = 0
    backend: str = "cpu"
    vision: bool = False
    direct_answer: bool = False
    gpu_layers: int = 0
    tcq_cache: int = 0
    draft_block: int = 0
    tcq_resident: bool = False
    tcq_mapped: bool = False
    tcq_mapped_layers: int = plan.TCQ_LAYERS
    tcq_warm_embeddings: bool = False
    tcq_window: bool = False

    def __post_init__(self) -> None:
        if self.backend not in ("metal", "cpu", "hybrid", "tcq") or (
                self.vision and self.backend == "metal"):
            raise ValueError("Choose Apple CPU, hybrid or TCQ2 for inline images")
        if type(self.gpu_layers) is not int or (self.gpu_layers and self.backend != "hybrid"):
            raise ValueError("GPU layers require the hybrid backend")
        if type(self.tcq_resident) is not bool or (self.tcq_resident and (
                self.backend != "tcq" or self.vision or self.tcq_cache or self.draft_block)):
            raise ValueError("Resident TCQ2 requires text only with no assistant or partial cache")
        if (type(self.tcq_mapped_layers) is not int or not 1 <= self.tcq_mapped_layers <= plan.TCQ_LAYERS
                or (self.tcq_mapped_layers != plan.TCQ_LAYERS and (not self.tcq_mapped or self.tcq_warm_embeddings))):
            raise ValueError("A mapped prefix requires mapped TCQ2 without embedding warm-up")
        if type(self.tcq_window) is not bool or (self.tcq_window and (
                not self.tcq_mapped or self.tcq_mapped_layers == plan.TCQ_LAYERS or not self.draft_block)):
            raise ValueError("TCQ2 window requires a mapped prefix and MLX4")
        if (type(self.tcq_warm_embeddings) is not bool
                or (self.tcq_warm_embeddings and (not self.tcq_mapped or self.draft_block))):
            raise ValueError("Input table warm-up requires mapped TCQ2 without a drafter")
        if type(self.tcq_mapped) is not bool or (self.tcq_mapped and (
                self.backend != "tcq" or self.vision or self.tcq_cache or self.tcq_resident)):
            raise ValueError("Mapped TCQ2 requires text only with no residency or partial cache")
        if (type(self.tcq_cache) is not int or not 0 <= self.tcq_cache <= plan.TCQ_LAYERS
                or type(self.draft_block) is not int or self.draft_block not in (0, *plan.TCQ_DRAFT_BLOCKS)
                or ((self.tcq_cache or self.draft_block) and (self.backend != "tcq" or self.vision))):
            raise ValueError("TCQ2 text only: cache up to 52 layers and use a DFlash2 block of 2, 4, 5, 6 or 8")
        if not isinstance(self.target, str):
            raise ValueError("Expected a Glimmer target name")
        key = self.target.upper()
        if self.backend == "tcq":
            if key != "TCQ2" or self.context != 4096 or self.target_path is not None:
                raise ValueError("TCQ requires the cached TCQ2 profile with a 4096-token context")
        elif gguf.profile(key).role != "target":
            raise ValueError("Expected a Glimmer target profile")
        if type(self.context) is not int or self.context not in plan.WINDOWS:
            raise ValueError("Invalid Metal context size")
        if self.backend == "hybrid":
            plan.hybrid_weights_mib(key, self.context, self.gpu_layers)
        if type(self.index) is not int or self.index != 0:
            raise ValueError("Metal exposes one device at index 0")
        object.__setattr__(self, "target", key)
        object.__setattr__(self, "cache", Path(self.cache).expanduser())
        if self.target_path is not None:
            object.__setattr__(self, "target_path", Path(self.target_path).expanduser())

    @property
    def mixed(self):
        return self.backend in ("hybrid", "tcq")


def prepare(cfg: Config, *, download: bool = False, report=print, verified=None) -> Path:
    """Verify the entire target. Explicit paths are always offline."""
    if cfg.backend == "tcq":
        from . import tcq_files
        if cfg.tcq_mapped and verified is None:
            verified = {}
        path = tcq_files.prepare(cfg.cache.absolute(), download=download, report=report,
                                 verified=verified, uncached=cfg.tcq_resident or cfg.tcq_mapped)
        if cfg.tcq_mapped:
            from . import tcq_mapped
            tcq_mapped.prepare(path, verified, apple_split.MemoryGuard(), report)
        if cfg.draft_block:
            draft = tcq_files.prepare(cfg.cache.absolute(), download=download, report=report,
                                      verified=verified, draft=True,
                                      uncached=cfg.tcq_mapped)
            if cfg.tcq_mapped:
                tcq_mapped.prepare(draft, verified, apple_split.MemoryGuard(), report, draft=True)
    else:
        if cfg.target_path is None:
            path = models.acquire(
                cfg.cache.absolute() / "gguf", gguf.profile(cfg.target),
                download=download, report=report,
                rate_limit=DOWNLOAD_RATE if download else None,
            )
        else:
            path = cfg.target_path.absolute()
        report(f"Checking Glimmer {cfg.target} directory and SHA-256")
        if gguf.verify(path, cfg.target).role != "target":
            raise ValueError("Expected a Glimmer target GGUF")
    if cfg.vision:
        apple_vision.prepare(cfg.cache, download=download, report=report)
    return path


class Formatter(Glimmer):
    """Muse Glimmer prompt formatter and ATEM event decoder."""

    def __init__(self, tokenizer: Any, *, direct_answer=False):
        self.tok = tokenizer
        self.direct_answer = direct_answer
        self._header = []
        vocab = tokenizer.get_vocab()
        self.markers = {vocab.get(f"<|{name}|>"): name for name in _MARKERS}
        if (
            len(vocab) != VOCAB
            or None in self.markers
            or len(self.markers) != len(_MARKERS)
            or self.markers.get(200008) != "eot"
        ):
            raise ValueError("Expected Muse Glimmer 1.5 tokenizer")
        if not getattr(tokenizer, "chat_template", None):
            raise ValueError("Muse Glimmer tokenizer has no chat template")

    def encode(self, body: dict, today: str | None = None) -> list[int]:
        messages = prepare_messages(body["messages"])
        # ``transformers`` treats ``thinking`` as an alias for
        # ``reasoning_content``.  The pinned native Glimmer template does not;
        # it accepts only reasoning_content/reasoning.  Drop the alias so the
        # same request history produces the same token IDs on both backends.
        for message in messages:
            message.pop("thinking", None)
        ids = self.tok.apply_chat_template(
            messages,
            tools=body.get("tools") or None,
            current_date=today or date.today().isoformat(),
            reasoning_effort=body.get("reasoning_effort") or "xhigh",
            tokenize=True,
            return_dict=False,
            add_generation_prompt=True,
        )
        if not isinstance(ids, (list, tuple)):
            raise RuntimeError("Glimmer template did not return token IDs")
        out = [int(token) for token in ids]
        if not out or not all(0 <= token < VOCAB for token in out):
            raise RuntimeError("Glimmer template returned invalid token IDs")
        self._header = []
        if self.direct_answer and not body.get("tools"):
            # The GGUF template already ends with <|start|>assistant. Prefill
            # a user-facing recipient only for requests without tools.
            header = self.tok.encode(" to=user<|message|>", add_special_tokens=False)
            if not header or self.markers.get(header[-1]) != "message":
                raise MetalError("Unexpected Glimmer recipient header")
            self._header = list(header)
            out.extend(self._header)
        return out

    def events(self, stream, spec, *, progress=False):
        # The prefilled header belongs to the prompt for KV and billing, but
        # the shared ATEM parser still needs to see it before the first delta.
        prefix = self._header
        for delta in super().events(chain(prefix, stream), spec, progress=progress):
            if prefix and "zarya_tokens" in delta:
                delta["zarya_tokens"] -= len(prefix)
            yield delta


@dataclass(frozen=True, slots=True)
class _Runtime:
    mx: Any
    gmlx: Any
    ceiling: Any
    preflight: Any
    run_request_step: Any
    make_prompt_cache: Any
    make_sampler: Any
    make_logits_processors: Any
    trim_prompt_cache: Any
    release_prompt_cache: Any
    merge_suppressed_tokens: Any


@contextmanager
def _cpu_device():
    # Select CPU before importing any gmlx modules. Cached MLX streams
    # and constant tables may be created by those modules at import time.
    import mlx.core as mx
    old = mx.default_device()
    warm = os.environ.get("GMLX_RESIDENCY_WARM")
    mx.set_default_device(mx.cpu)
    try:
        os.environ["GMLX_RESIDENCY_WARM"] = "0"
        yield
    finally:
        if warm is None:
            os.environ.pop("GMLX_RESIDENCY_WARM", None)
        else:
            os.environ["GMLX_RESIDENCY_WARM"] = warm
        mx.set_default_device(old)


def _runtime(cpu=False, hybrid=False) -> _Runtime:
    try:
        gmlx_version = metadata.version("gmlx")
        kquant_version = metadata.version("mlx-kquant")
        mlx_version = metadata.version("mlx")
    except metadata.PackageNotFoundError as exc:
        raise MetalError(
            "Install the pinned gmlx==0.6.0 and mlx-kquant==0.7.2 runtime"
        ) from exc
    if (gmlx_version != GMLX_VERSION or kquant_version != KQUANT_VERSION
            or mlx_version != MLX_VERSION):
        raise MetalError(
            f"Expected gmlx=={GMLX_VERSION} and mlx-kquant=={KQUANT_VERSION}; "
            f"mlx=={MLX_VERSION}; found gmlx=={gmlx_version}, "
            f"mlx-kquant=={kquant_version}, mlx=={mlx_version}"
        )
    try:
        import gmlx
        import mlx.core as mx
        import mlx_kquant
        from gmlx._vendor.mlx_lm.models.cache import trim_prompt_cache
        from gmlx._vendor.mlx_lm.sample_utils import (
            make_logits_processors,
            make_sampler,
        )
        from gmlx.cache import kv_cache
        from gmlx.cache.kv_cache import make_prompt_cache
        from gmlx.gen.prefill_decay import run_request_step
        from gmlx.load.preflight import preflight
        from gmlx.load.tokenizer import merge_suppressed_tokens
        from gmlx.memory import ceiling
    except ImportError as exc:
        raise MetalError("The pinned gmlx Metal runtime could not be imported") from exc
    if cpu:
        if mx.default_device() != mx.cpu or not mlx_kquant.cpu_neon_available():
            raise MetalError("Apple CPU mode requires the ARM64 NEON kernels")
    if (not cpu or hybrid) and not mx.metal.is_available():
        raise MetalError("MLX reports that Metal is unavailable")
    release_prompt_cache = getattr(kv_cache,"release_prompt_cache",None)
    if release_prompt_cache is None:
        # gmlx 0.6.0 wheels before the post-release helper rely on ordinary
        # MLX reference release. Muse caches are a flat mutable list.
        def release_prompt_cache(caches):
            caches.clear()
    try:
        loads = getattr(mlx_kquant, "metallib_loads", None)
        if (not cpu or hybrid) and (not callable(loads) or not loads()):
            raise MetalError("mlx-kquant could not load its Metal kernel library")
        # Every quantized tensor type present in the pinned IQ2_XS target.
        # Checking only the profile name misses its IQ1/Q2_0 mixed rows.
        required = {"q8_0", "q2_k", "q3_k", "q4_k", "q6_k", "iq2_xxs", "iq2_xs",
                    "iq3_xxs", "iq1_s", "iq3_s", "iq2_s", "iq1_m", "q2_0"}
        present = {str(codec).lower() for codec in mlx_kquant.codecs()}
        if missing := required - present:
            raise MetalError(
                "mlx-kquant lacks required Glimmer codec(s): "
                + ", ".join(sorted(missing))
            )
    except MetalError:
        raise
    except Exception as exc:
        raise MetalError("mlx-kquant kernel preflight failed") from exc
    return _Runtime(
        mx,
        gmlx,
        ceiling,
        preflight,
        run_request_step,
        make_prompt_cache,
        make_sampler,
        make_logits_processors,
        trim_prompt_cache,
        release_prompt_cache,
        merge_suppressed_tokens,
    )


def _nucleus_floor(probs, top_p, top_k):
    """Find a probability cutoff only when both ranks and FP32 sums are unambiguous."""
    import numpy as np

    # The top K+1 groups by maximum cover the top K+1 values, including
    # the neighbour just outside the mask. Equal values can cross groups.
    width = 64
    groups = probs.reshape(-1, width)
    need = top_k + 1
    maxima = groups.max(axis=1)
    winners = np.argpartition(maxima, -need)[-need:]
    pool = groups[winners].reshape(-1)
    high = np.sort(np.partition(pool, -need)[-need:])[::-1]

    total = probs.sum(dtype=np.float64)
    if not 0.99 < total < 1.01:
        return None
    # gmlx sums in ascending order, keeping tokens whose inclusive CDF
    # exceeds 1-p. Subtract larger probabilities from the measured total.
    tails = np.empty(top_k, dtype=np.float64)
    tails[0] = total
    tails[1:] = total - np.cumsum(high[:top_k - 1], dtype=np.float64)
    bound = float(np.float32(1.0 - top_p))
    # At 202048 nonnegative FP32 terms the worst-case relative summation
    # error is below 1.3%. Give it 2%, plus an absolute rounding margin.
    if np.any(np.abs(tails - bound) <= bound * .02 + 1e-9):
        return None
    rank = np.count_nonzero(tails > bound)
    if not rank or high[rank - 1] == high[rank]:
        return None
    return float(high[rank - 1])


def _tcq_sampler(rt, fallback, temp, top_p, top_k):
    """Keep the pinned full-width categorical draw and its exact RNG sequence."""
    import numpy as np

    mx = rt.mx
    draw = rt.make_sampler(temp=temp, top_p=0., top_k=0, min_p=0.)

    def sample(logprobs):
        if (mx.default_device() != mx.cpu or logprobs.shape != (1, VOCAB)
                or logprobs.dtype != mx.float32):
            return fallback(logprobs)
        probs = mx.exp(logprobs)
        floor = _nucleus_floor(np.asarray(probs), top_p, top_k)
        if floor is None:
            return fallback(logprobs)
        return draw(mx.where(probs >= floor, logprobs, -float("inf")))

    return sample


def _check_platform(cfg: Config) -> None:
    if (platform.system(), platform.machine().lower()) != ("Darwin", "arm64"):
        raise MetalError("The embedded Metal backend requires native macOS arm64")
    if cfg.index != 0:
        raise MetalError("Metal exposes one device at index 0")


def _install_fast_embedding(runtime: _Runtime, model: Any) -> bool:
    """Cast only gathered BF16 embedding rows to FP16 on M1/M2.

    Converting the full 2.69 GB table would defeat the zero-copy mapping.  The
    target has a separate Q3_K output head, so this wrapper touches only the
    small rows selected at prompt time.
    """
    mx = runtime.mx
    from gmlx.load.dtypes import activation_dtype

    if activation_dtype("muse_glimmer") != mx.float16:
        return False
    try:
        embedding = model.model.embed_tokens
        weight = embedding.weight
    except AttributeError as exc:
        raise MetalError("Muse model has no expected token embedding") from exc
    if weight.dtype == mx.float16:
        return False
    if weight.dtype != mx.bfloat16:
        raise MetalError(f"Unexpected Muse embedding dtype {weight.dtype}")
    if bool(getattr(model.args, "tie_word_embeddings", True)):
        raise MetalError("FP16 embedding fast path requires an untied output head")

    import mlx.nn as nn

    class _GatherCastEmbedding(nn.Module):
        def __init__(self, base):
            super().__init__()
            self.base = base
            self.freeze()

        @property
        def weight(self):
            return self.base.weight

        def __call__(self, tokens):
            return self.base(tokens).astype(mx.float16)

        def as_linear(self, values):
            return self.base.as_linear(values)

    wrapped = _GatherCastEmbedding(embedding)
    model.model.embed_tokens = wrapped
    probe = wrapped(mx.array([0], dtype=mx.uint32))
    mx.eval(probe)
    if probe.dtype != mx.float16:
        raise MetalError("Muse embedding did not enter the FP16 graph")
    return True


def _read_ranges(spec, layer_count, stride, first_layer=0):
    """Read transformer blocks in execution order, then the untied head."""
    spans = []
    for first in range(first_layer, layer_count, stride):
        prefixes = tuple(f"blk.{i}." for i in range(first, min(first + stride, layer_count)))
        tensors = [t for t in spec.tensors if t.name.startswith(prefixes)]
        spans.append((tensors[0].offset, tensors[-1].offset + tensors[-1].nbytes))
    head = spec.tensor("output.weight")
    spans.append((head.offset, head.offset + head.nbytes))
    return spans


@contextmanager
def _cpu_readahead(mx, model, target, spec, gpu_layers=0):
    """Overlap disk reads with CPU work, without locking any file pages.

    A scan of all the dense matrices is larger than the inactive page queue
    on a busy 16 GiB Mac. Reading the whole file ahead can evict its start.
    Stay one group ahead of the evaluated graph instead. Workers only read
    file bytes, and each owns a reusable 4 MiB scratch buffer.
    """
    all_layers = model.model.layers
    if not hasattr(os, "preadv"):
        with apple_split.dispatch(mx, all_layers, gpu_layers):
            yield
        return
    layers = all_layers[gpu_layers:]
    stride = 4
    runs = _read_ranges(spec, len(all_layers), stride, gpu_layers)
    buffers = threading.local()
    pending = []

    def read(offset, stop):
        if not hasattr(buffers, "data"):
            buffers.data = memoryview(bytearray(4 << 20))
        while offset < stop:
            n = os.preadv(fd, [buffers.data[:stop - offset]], offset)
            if not n:
                raise OSError("Unexpected EOF reading the Glimmer weights")
            offset += n

    def start(group):
        first, end = runs[group]
        chunk = 16 << 20
        pending.extend(pool.submit(read, pos, min(end, pos + chunk))
                       for pos in range(first, end, chunk))

    def finish():
        for task in pending:
            task.result()
        pending.clear()

    def begin():
        finish()
        start(0)

    def schedule(forward, index):
        def step(*args, **kwargs):
            if index == 0 and not gpu_layers:
                begin()
            hidden, norm = forward(*args, **kwargs)
            if (index + 1) % stride == 0 or index + 1 == len(layers):
                finish()
                if gpu_layers:
                    apple_split.check_pressure()
                start(index // stride + 1)
                mx.eval(hidden, norm)
                if index + 1 == len(layers):
                    finish()
            return hidden, norm
        return step

    # gmlx 0.6.0 calls forward_handoff for each Muse inference layer. Scope
    # the scheduling hooks to this model instance, never the shared class.
    with target.open("rb") as file, ThreadPoolExecutor(max_workers=4) as pool:
        fd = file.fileno()
        installed = []
        try:
            for index, layer in enumerate(layers):
                if index == 0 or (index + 1) % stride == 0 or index + 1 == len(layers):
                    object.__setattr__(layer, "forward_handoff", schedule(layer.forward_handoff, index))
                    installed.append(layer)
            with apple_split.dispatch(mx, all_layers, gpu_layers, before=begin):
                yield
        finally:
            for layer in installed:
                object.__delattr__(layer, "forward_handoff")
            for task in pending:
                task.cancel()


@contextmanager
def open_apple(
    cfg: Config, *, download: bool = False, report=print
) -> Iterator["Backend"]:
    """Own one MLX session from admission through the last completed command."""
    if not _lock.acquire(blocking=False):
        raise MetalError("One embedded Metal session is allowed per process")
    try:
        _check_platform(cfg)
        if cfg.backend != "cpu":
            report("Experimental Metal backend. A previous test coincided with a GPU "
                   "kernel panic. Stability is unverified.")
        verified = {}
        target = prepare(cfg, download=download, report=report, verified=verified)
        # Re-read pressure and available memory after hashing. This is required
        # for direct callers too, before any Metal imports or weight mapping.
        selected = plan.choose(plan.detect(cfg.index), backend=cfg.backend, target=cfg.target,
                               draft="MLX4" if cfg.draft_block else None, context=cfg.context, vision=cfg.vision,
                               gpu_layers=cfg.gpu_layers)
        if cfg.tcq_resident:
            selected = plan.resident(selected)
        elif cfg.tcq_mapped:
            selected = plan.mapped(selected, warm_embeddings=cfg.tcq_warm_embeddings,
                                   layers=cfg.tcq_mapped_layers, window=cfg.tcq_window)
        if cfg.mixed:
            apple_split.check_pressure()
        if cfg.gpu_layers:
            report(f"Metal layers 0..{cfg.gpu_layers - 1} ({selected.gpu_weights_mib} MiB budget), "
                   f"CPU layers {cfg.gpu_layers}..51, embedding and output")
        if cfg.tcq_resident:
            report(f"Resident TCQ2, {selected.peak_host_mib} MiB estimated working set")
        elif cfg.tcq_mapped:
            report(f"Mapped TCQ2, read-only Metal projections ({cfg.tcq_mapped_layers}/52 layers)")
            if cfg.tcq_window:
                report("Direct read-only Metal window for the remaining TCQ2 layers")
        elif cfg.backend == "tcq":
            report(f"LayerFit TCQ2, streaming Metal weights ({selected.gpu_weights_mib} MiB base budget)")
        with _cpu_device() if cfg.backend != "metal" else nullcontext():
            with _loaded(cfg, target, report, verified, selected) as backend:
                yield backend
    finally:
        _lock.release()


@contextmanager
def _loaded(cfg, target, report, verified, selected):
    cpu = cfg.backend != "metal"
    runtime = _runtime(cpu, hybrid=cfg.mixed)
    tcq = cfg.backend == "tcq"
    guarded = cfg.tcq_cache or cfg.draft_block or cfg.tcq_resident or cfg.tcq_mapped
    mapped_draft = cfg.tcq_mapped and bool(cfg.draft_block)
    if mapped_draft:
        guard = apple_split.MemoryGuard(mx=runtime.mx, budget_mib=(
            selected.gpu_weights_mib + selected.kv_mib + plan.MAPPED_DRAFT_MLX_SCRATCH_MIB))
    else:
        guard = apple_split.MemoryGuard() if guarded else None
    resident = {}
    window = None
    cached = 0
    drafter = draft_codes = None
    if not tcq:
        check = runtime.preflight(str(target))
        if check.arch != "muse-glimmer":
            raise MetalError(f"Unexpected GGUF architecture {check.arch!r}")

    mx = runtime.mx
    ceiling = runtime.ceiling
    old_device = mx.default_device()
    backend = model = tokenizer = None
    mapped = ExitStack()
    owner = object()
    previous_owner = ceiling.thread_untracked_weights_owner()
    old_limit = None
    device = mx.cpu if cpu else mx.gpu
    mx.set_default_device(device)
    try:
        ceiling.set_thread_untracked_weights_owner(owner)
        started = time.perf_counter()
        if cfg.mixed:
            # With no streaming copies the decoder needs much less scratch.
            cache_mib = 64 if cfg.tcq_mapped else 192 if tcq else 128
            if mapped_draft:
                cache_mib = selected.mapped_draft_cache_mib(cfg.draft_block)
            old_limit = mx.set_cache_limit(cache_mib * plan.MIB)
        if tcq:
            from . import tcq_files, tcq_metal
            if cfg.tcq_resident:
                tensors = mapped.enter_context(tcq_files.resident_tensors(target, verified, mx, guard, report))
                resident.update((k, v) for k, v in tensors.items() if k.endswith(".trellis"))
                if len(resident) != plan.TCQ_LAYERS * 8:
                    raise MetalError("Incomplete resident TCQ2 decoder")
                cached = plan.TCQ_LAYERS
            else:
                tensors = mapped.enter_context(tcq_files.open_tensors(target, verified))
                if cfg.tcq_mapped:
                    from . import tcq_mapped
                    frames = {} if cfg.tcq_window else None
                    resident.update(tcq_mapped.load(target, verified, tensors, mx, guard, selected,
                                                    frames=frames))
                    if len(resident) != cfg.tcq_mapped_layers * 8:
                        raise MetalError("Incomplete mapped TCQ2 decoder")
            if cfg.tcq_window:
                window = tcq_mapped.LayerWindow(mx, tensors, resident, frames)
            model, tokenizer = tcq_metal.load(mx, target, tensors, window if window is not None else resident,
                                              matrix=cfg.draft_block == 8)
            if cfg.draft_block:
                from . import tcq_draft
                guard.check()
                directory = target.parent / "dflash2-mlx4"
                draft_weights = mapped.enter_context(tcq_files.open_tensors(directory, verified, draft=True))
                if mapped_draft:
                    draft_codes = tcq_mapped.load(directory, verified, draft_weights, mx, guard, selected,
                                                  draft=True)
                drafter = tcq_draft.load(mx, model, draft_weights, mapped=draft_codes, guard=guard)
                if cfg.tcq_window:
                    tables = [a for k, a in tensors.items()
                              if k.startswith("language_model.model.embed_tokens.")]
                    hints = sum(tcq_mapped.sparse_rows(a) for a in (*tables, drafter.pred, drafter.succ))
                    report(f"CPU token tables with random access hints: {hints}")
                if mapped_draft:
                    mx.clear_cache()
                guard.check()
                report(f"DFlash2 MLX4, verification block {cfg.draft_block}")
            if cfg.tcq_cache:
                cached = tcq_metal.cache_layers(mx, tensors, resident, cfg.tcq_cache, guard, selected)
                report(f"TCQ2 cached {cached}/{cfg.tcq_cache} requested layers, "
                       f"{plan.mib(sum(v.nbytes for v in resident.values()))} MiB")
            model_config = {"model_type": "muse_glimmer", "max_position_embeddings": 4096}
        elif cfg.gpu_layers:
            model, model_config, tokenizer = apple_split.load(mx, target, cfg)
        else:
            model, model_config, tokenizer = runtime.gmlx.load_model(
                str(target), zero_copy=True, verbose=False
            )
        if model_config.get("model_type") != "muse_glimmer":
            raise MetalError("gmlx did not load a Muse Glimmer text model")
        maximum = model_config.get("max_position_embeddings")
        if maximum is not None and cfg.context > int(maximum):
            raise MetalError(f"Requested context exceeds the model limit {maximum}")
        if not tcq and _install_fast_embedding(runtime, model):
            report("Muse embedding rows: BF16 mmap -> FP16 activations")
        identity = {
            "weights": ([item.sha256 for item in tcq_files.FILES] if tcq
                        else gguf.profile(cfg.target).sha256),
            "device": cfg.backend,
            "gpu_layers": cfg.gpu_layers,
            "vision": cfg.vision,
            "gmlx": GMLX_VERSION,
            "mlx-kquant": KQUANT_VERSION,
            "mlx": MLX_VERSION,
        }
        if cfg.vision:
            identity["vision_projector"] = apple_vision.PROFILE.sha256
        if tcq:
            identity.update(kernel="matrix2" if cfg.draft_block == 8 else "simd2",
                            cached_layers=cached, draft_block=cfg.draft_block)
            if cfg.tcq_mapped:
                identity["mapped"] = tcq_mapped.PACK.sha256
                identity["mapped_layers"] = cfg.tcq_mapped_layers
                identity["window"] = cfg.tcq_window
                identity["warm_embeddings"] = cfg.tcq_warm_embeddings
            if cfg.draft_block:
                identity["drafter"] = tcq_files.DRAFT.sha256
                if mapped_draft:
                    identity["draft_mapped"] = tcq_mapped.DRAFT_PACK.sha256
                    identity["prefill_step"] = plan.mapped_prefill(cfg.draft_block, cfg.tcq_window)
        fingerprint = hashlib.sha256(
            json.dumps(identity, sort_keys=True).encode("utf-8")
        ).hexdigest()
        backend = Backend(runtime, model, tokenizer, cfg, fingerprint)
        backend._draft = drafter
        backend._guard = guard
        backend._window = window
        backend.cached_layers = cached
        if cfg.tcq_mapped:
            backend.mapped_bytes = sum(v.nbytes for v in resident.values())
            if draft_codes:
                backend.draft_mapped_bytes = sum(v.nbytes for v in draft_codes.values())
            if cfg.tcq_warm_embeddings:
                backend._warm_tables = tuple(v for k, v in tensors.items()
                                             if k.startswith("language_model.model.embed_tokens."))
        backend.load_s = time.perf_counter() - started
        if tcq:
            execution = apple_split.dispatch(mx, model.layers, tcq_metal.LAYERS,
                                             before=backend._count_pass if cfg.tcq_mapped else None,
                                             group=tcq_metal.GROUP, guard=guard,
                                             overlap=cfg.tcq_mapped or bool(cfg.tcq_cache), window=window)
        elif cpu:
            execution = _cpu_readahead(mx, model, target, gguf.profile(cfg.target), cfg.gpu_layers)
        else:
            execution = nullcontext()
        with execution:
            yield backend
    finally:
        try:
            if backend is not None:
                backend._synchronize()
                backend._close()
            else:
                mx.synchronize(device)
            if window is not None:
                window.active.clear()
            resident.clear()
            draft_codes = drafter = backend = model = tokenizer = None
            gc.collect()
            mx.clear_cache()
        finally:
            mapped.close()
            if old_limit is not None:
                mx.set_cache_limit(old_limit)
            ceiling.set_thread_untracked_weights_owner(previous_owner)
            ceiling.forget_untracked_weights(owner)
            mx.set_default_device(old_device)


class Backend:
    """Single-threaded, token-level Glimmer backend with persistent KV state."""

    token_backend = True

    def __init__(
        self,
        runtime: _Runtime,
        model: Any,
        tokenizer: Any,
        cfg: Config,
        fingerprint: str,
    ):
        self._runtime = runtime
        self._model = model
        self._tokenizer = tokenizer
        self._cache = runtime.make_prompt_cache(self._model)
        self._cache_tokens: list[int] = []
        self._owner = threading.get_ident()
        self._active = False
        self._draft = self._guard = None
        self.cached_layers = 0
        self._warm_tables = ()
        self.draft_mapped_bytes = 0
        self._target_passes = 0
        self._closed = False
        self._window = None
        self._failed = False
        self.cfg = cfg
        self.context = cfg.context
        self.fingerprint = fingerprint
        self.formatter = Formatter(tokenizer, direct_answer=cfg.direct_answer)
        self.last: dict[str, Any] = {}
        self.load_s = 0.0

    def _count_pass(self):
        self._target_passes += 1

    def _check(self) -> None:
        if self._failed:
            raise MetalError("Metal inference or synchronization failed. Session cannot be reused")
        if self._closed or self._model is None:
            raise MetalError("Closed Metal session")
        if threading.get_ident() != self._owner:
            raise MetalError("Metal session used from a foreign thread")

    def _synchronize(self) -> None:
        mx = self._runtime.mx
        try:
            if self.cfg.mixed:
                try:
                    mx.synchronize(mx.gpu)
                finally:
                    mx.synchronize(mx.cpu)
            else:
                mx.synchronize(mx.cpu if self.cfg.backend == "cpu" else mx.gpu)
        except Exception:
            self._failed = True
            raise

    def _offsets(self) -> list[int]:
        return [
            int(cache.offset)
            for cache in self._cache
            if hasattr(cache, "offset")
        ]

    def _replace_cache(self) -> None:
        if self._draft is not None:
            self._draft.reset()
        old = self._cache
        self._cache = self._runtime.make_prompt_cache(self._model)
        self._cache_tokens = []
        self._runtime.release_prompt_cache(old)

    def _commit_cache(self, sequence: list[int]) -> None:
        """Record the prefix actually retained by every target cache layer.

        Synchronous decode ends without forwarding the last sampled token.
        Only reuse the rows actually written to every KV layer.
        """
        offsets = self._offsets()
        held = min(offsets) if offsets else -1
        if offsets and all(offset == held for offset in offsets) and 0 <= held <= len(sequence):
            self._cache_tokens = list(sequence[:held])
        else:
            self._replace_cache()

    def reset(self) -> None:
        self._check()
        if self._active:
            raise MetalError("Cannot reset an active Metal generation")
        self._replace_cache()

    def steer(self, scale: float) -> None:
        self._check()
        if type(scale) not in (int, float) or not math.isfinite(scale):
            raise ValueError("Invalid steering scale")
        if scale:
            raise ValueError("Steering is unavailable on Metal")

    def _prompt_suffix(self, ids: list[int]) -> tuple[list[int], int]:
        offsets = self._offsets()
        if offsets and any(offset != len(self._cache_tokens) for offset in offsets):
            self._replace_cache()

        cached = self._cache_tokens
        common = next(
            (
                i
                for i, (left, right) in enumerate(zip(cached, ids))
                if left != right
            ),
            min(len(cached), len(ids)),
        )
        # The generation engine needs at least one input token to produce its
        # first logit, so even an identical prompt keeps its last token uncached.
        reused = min(common, len(ids) - 1)
        trim = len(cached) - reused
        if trim:
            got = int(self._runtime.trim_prompt_cache(self._cache, trim))
            if got != trim:
                self._replace_cache()
                reused = 0
        self._cache_tokens = list(ids[:reused])
        return list(ids[reused:]), reused

    def _verify(self, draft, current, width, draw, eos, info):
        """Evaluate one proposal, then commit only the target-sampled prefix.

        Each prediction (including the correction) has exactly one preceding
        input in the retained KV. Never sample a row after a mismatch.
        """
        from .tcq_draft import CAPTURE_LAYERS

        mx = self._runtime.mx
        before = draft.offset
        guesses = draft.propose(current, width) if width > 1 else []
        if len(guesses) != width - 1 or any(type(t) is not int or not 0 <= t < VOCAB for t in guesses):
            raise MetalError("Invalid DFlash2 proposal")
        inputs = mx.array([[current, *guesses]], dtype=mx.int32)
        hidden, captures = self._model.model(inputs, cache=self._cache, capture_layers=CAPTURE_LAYERS)
        scores = self._model.head(hidden)
        if scores.shape != (1, width, VOCAB):
            raise MetalError("Unexpected target verification shape")
        if guesses:
            info["drafted"] += len(guesses)
            info["verified"] += 1
            info["verification_rows"] += width
        output = []
        for j in range(width):
            token = draw(scores[:, j, :], output)
            output.append(token)
            if j == len(guesses) or token != guesses[j]:
                break
            info["accepted"] += 1
            if token in eos:
                break
        discard = width - len(output)
        if discard and self._runtime.trim_prompt_cache(self._cache, discard) != discard:
            raise MetalError("Cannot trim unverified TCQ2 rows")
        expected = before + len(output)
        if self._offsets() != [expected] * plan.TCQ_LAYERS:
            raise MetalError("TCQ2 cache diverged during verification")
        draft.append(captures, len(output))
        if draft.offset != expected:
            raise MetalError("DFlash2 cache diverged during verification")
        return output

    def _validate_generate(
        self,
        ids,
        limit,
        temp,
        top_p,
        top_k,
        min_p,
        seed,
        presence,
        frequency,
        images,
    ) -> list[int]:
        self._check()
        if self._active:
            raise MetalError("A Metal generation is already active")
        if images and not (self.cfg.vision and isinstance(images, apple_vision.Batch)):
            raise ValueError("Expected a prepared Apple CPU image batch")
        if not isinstance(ids, (list, tuple)):
            raise ValueError("Expected token IDs")
        prompt = [int(token) for token in ids]
        if (
            not prompt
            or not all(type(token) is int and 0 <= token < VOCAB for token in ids)
            or type(limit) is not int
            or not 0 < limit <= self.context - len(prompt)
        ):
            raise ValueError("Invalid prompt or completion length")
        numeric = (temp, top_p, min_p, presence, frequency)
        if not all(type(value) in (int, float) and math.isfinite(value) for value in numeric):
            raise ValueError("Invalid sampling parameters")
        if (
            not 0 <= temp <= 5
            or not 0 < top_p <= 1
            or type(top_k) is not int
            or not 0 <= top_k <= VOCAB
            or not 0 <= min_p <= 1
            or not -2 <= presence <= 2
            or not -2 <= frequency <= 2
            or type(seed) is not int
            or not 0 <= seed < 2**64
        ):
            raise ValueError("Invalid sampling parameters")
        return prompt

    def generate(
        self,
        ids,
        limit,
        *,
        temp=0.0,
        top_p=1.0,
        top_k=0,
        min_p=0.0,
        seed=0,
        presence=0.0,
        frequency=0.0,
        images=None,
    ):
        prompt = self._validate_generate(
            ids,
            limit,
            temp,
            top_p,
            top_k,
            min_p,
            seed,
            presence,
            frequency,
            images,
        )
        started = time.perf_counter()
        info = {
            "prompt": len(prompt),
            "completion": 0,
            "reused": 0,
            "finish": "cancelled",
            "drafted": 0,
            "accepted": 0,
            "verified": 0,
            "lookup": 0,
            "lookup_kept": 0,
        }
        self.last = info
        if self.cfg.backend == "tcq":
            info["cached_layers"] = self.cached_layers
            if self.cfg.tcq_mapped:
                info["mapped_bytes"] = self.mapped_bytes
                if self.cfg.draft_block:
                    info["draft_mapped_bytes"] = self.draft_mapped_bytes
            if self.cfg.tcq_resident or self.cfg.tcq_mapped:
                info["copied_bytes"] = 0
        generated: list[int] = []
        natural = False
        io_start = None
        self._target_passes = 0
        window_start = self._window.bytes if self._window is not None else 0
        rt = self._runtime
        mx = rt.mx
        self._active = True
        check_pressure = apple_split.check_pressure if self.cfg.mixed else plan.check_apple_pressure
        if self._guard:
            check_pressure = self._guard.check
        try:
            suffix, reused = self._prompt_suffix(prompt)
            draft = self._draft
            if draft is not None:
                from .tcq_draft import CAPTURE_LAYERS, MAX_CONTEXT
                info.update(draft_block=self.cfg.draft_block, verification_rows=0)
                if len(prompt) > MAX_CONTEXT:
                    draft.reset()
                    draft = None
                elif draft.offset < reused:
                    self._replace_cache()
                    suffix, reused = prompt, 0
                else:
                    draft.trim(draft.offset - reused)
            info["reused"] = reused
            check_pressure()
            if self.cfg.backend != "metal" and mx.default_device() != mx.cpu:
                raise MetalError("Unexpected MLX device change during CPU inference")
            features = []
            if images:
                path = self.cfg.cache / "gguf" / apple_vision.PROFILE.filename
                features = apple_vision.embeddings(path, images, reused)
                info["image_tokens"] = sum(images.counts)
                info["images_encoded"] = len(features)
                check_pressure()
            mx.random.seed(seed)
            sampler = rt.make_sampler(
                temp=temp, top_p=top_p, top_k=0 if top_k == VOCAB else top_k, min_p=min_p
            )
            if self.cfg.backend == "tcq" and temp and 0 < top_k <= 128 and top_p < 1 and not min_p:
                sampler = _tcq_sampler(rt, sampler, temp, top_p, top_k)
            processors = rt.make_logits_processors(
                logit_bias=rt.merge_suppressed_tokens(None, self._tokenizer),
                presence_penalty=presence or None, frequency_penalty=frequency or None,
            )
            eos = set(getattr(self._tokenizer, "eos_token_ids", ()) or ())
            if not eos:
                raise MetalError("Missing Glimmer stop tokens")

            # Stay on the selected default stream. The high-level generator raises
            # the process wired limit and queues an extra forward at each yield.
            # Here a cancelled request has no speculative work in flight.
            # Keep every Metal pass within the same transient budget.
            if self.cfg.tcq_mapped and self.cfg.draft_block:
                step = plan.mapped_prefill(self.cfg.draft_block, self.cfg.tcq_window)
            elif self.cfg.mixed:
                step = PREFILL_STEP
            elif self.cfg.backend == "cpu":
                step = CPU_PREFILL_STEP
            else:
                step = rt.run_request_step(self._model, self._cache, len(suffix), limit, PREFILL_STEP)
                if not 0 < step <= PREFILL_STEP:
                    raise MetalError("Invalid prefill step")
            # In matrix mode the final prompt row already has the hidden
            # state needed for generation. Project just that row to logits.
            joint = draft is not None and self.cfg.draft_block == 8 and len(suffix) > 1
            stop = len(suffix) if joint else len(suffix) - 1
            last_hidden = None
            prefill_start = time.perf_counter()
            for start in range(0, stop, step):
                if start:
                    check_pressure()
                chunk = suffix[start:min(stop, start + step)]
                # Only KV is needed for these rows. Avoid projecting all of
                # them to the 202048-token vocabulary.
                tokens = mx.array([chunk], dtype=mx.int32)
                extra = apple_vision.inject(self._model.model, tokens, start, features) if features else {}
                if draft is None:
                    self._model.model(tokens, cache=self._cache, **extra)
                else:
                    hidden, captures = self._model.model(tokens, cache=self._cache, capture_layers=CAPTURE_LAYERS)
                    draft.append(captures)
                    if joint and start + len(chunk) == stop:
                        last_hidden = hidden[:, -1:, :]
                    del hidden, captures
                mx.eval([layer.state for layer in self._cache])

            if self.cfg.backend == "tcq":
                info.update(prefill_rows=stop, prefill_passes=(stop + step - 1) // step,
                            prefill_s=time.perf_counter() - prefill_start if stop else 0.)
            if self.cfg.tcq_mapped and len(suffix) > 1:
                mx.clear_cache()

            def draw(logits, pending):
                for processor in processors:
                    logits = processor([suffix[-1], *generated, *pending], logits)
                if temp:
                    logits = logits - mx.logsumexp(logits, axis=-1, keepdims=True)
                token = int(sampler(logits).item())
                if not 0 <= token < VOCAB:
                    raise MetalError("Generated token outside the Glimmer vocabulary")
                return token

            current = suffix[-1]
            while not natural:
                self._check()
                if len(generated) % 32 == 0 and (generated or len(suffix) > 1):
                    check_pressure()
                # Do not speculate into rotating KV. The rest of a long
                # request can still use the full target context.
                if last_hidden is None and draft is not None and draft.offset >= MAX_CONTEXT:
                    draft.reset()
                    draft = None
                if last_hidden is not None:
                    if draft.offset != len(prompt) or self._offsets() != [len(prompt)] * plan.TCQ_LAYERS:
                        raise MetalError("TCQ2 and DFlash2 caches diverged during prefill")
                    output = [draw(self._model.head(last_hidden)[:, 0, :], ())]
                    last_hidden = None
                elif draft is None:
                    row = mx.array([[current]], dtype=mx.int32)
                    logits = self._model(row, cache=self._cache)[:, -1, :]
                    output = [draw(logits, ())]
                else:
                    room = min(limit - len(generated), MAX_CONTEXT - draft.offset)
                    width = self.cfg.draft_block if generated and room >= self.cfg.draft_block else 1
                    # Verify a shorter block at the end of a capped answer
                    # or just before KV rotation. Stay inside both bounds.
                    if generated and self.cfg.draft_block == 8 and 2 <= room < 8:
                        width = max(n for n in plan.TCQ_DRAFT_BLOCKS if n <= room)
                    output = self._verify(draft, current, width, draw, eos, info)
                for current in output:
                    generated.append(current)
                    info["completion"] = len(generated)
                    if len(generated) == 1:
                        if self.cfg.tcq_mapped:
                            from . import tcq_mapped
                            if self._warm_tables:
                                warm_start = time.perf_counter()
                                tcq_mapped.warm_embeddings(self._warm_tables, self._guard)
                                info["embedding_warm_s"] = time.perf_counter() - warm_start
                                self._warm_tables = ()
                        info["first_s"] = time.perf_counter() - started
                        if self.cfg.tcq_mapped:
                            io_start = tcq_mapped.io_counters()
                    natural = current in eos or len(generated) == limit
                    if natural:
                        info["finish"] = "stop" if current in eos else "length"
                    yield current
                    if natural:
                        break
        except Exception:
            if self.cfg.mixed:
                self._failed = True
            raise
        finally:
            try:
                if not self._closed:
                    self._synchronize()
                    if natural:
                        self._commit_cache(prompt + generated)
                    else:
                        self._replace_cache()
                info["kv"] = min(self._offsets(), default=0)
            finally:
                self._active = False
                info["elapsed_s"] = time.perf_counter() - started
                info.setdefault("first_s", info["elapsed_s"])
                if self.cfg.mixed and hasattr(mx, "get_peak_memory"):
                    # High water mark for this MLX process. File cache and
                    # external allocations are outside this counter.
                    info["mlx_peak_mib"] = plan.mib(mx.get_peak_memory())
                if self._guard:
                    info["swap_growth_mib"] = plan.mib(self._guard.peak - self._guard.initial)
                if self.cfg.tcq_mapped:
                    streamed = plan.TCQ_LAYERS - self.cfg.tcq_mapped_layers
                    if self._window is not None:
                        info["window_bytes"] = self._window.bytes - window_start
                    else:
                        info["copied_bytes"] = self._target_passes * streamed * plan.TCQ_LAYER_BYTES
                if io_start is not None and len(generated) > 1:
                    io_end = tcq_mapped.io_counters()
                    if io_end is not None:
                        info["decode_pageins"] = io_end[0] - io_start[0]
                        info["decode_read_bytes"] = io_end[1] - io_start[1]

    def _close(self) -> None:
        if self._closed:
            return
        if threading.get_ident() != self._owner:
            raise MetalError("Metal session closed from a foreign thread")
        self._closed = True
        self._window = None
        self._warm_tables = ()
        cache, self._cache = self._cache, []
        self._cache_tokens = []
        self._runtime.release_prompt_cache(cache)
        self._draft = None
        self._model = None
        self._tokenizer = None
        self.formatter = None
