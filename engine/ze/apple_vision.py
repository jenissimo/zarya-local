# SPDX-License-Identifier: Apache-2.0
"""CPU image encoder for the pinned Muse Glimmer 1.5 Q8_0 projector.

The planner and downloader don't import MLX. The tower runs on the CPU one
ViT block at a time, independently of the text model and its KV cache.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
import gc
import hashlib
import math
import os
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from . import vision
from .runtime import models

if TYPE_CHECKING:
    import mlx.core as mx


@dataclass(frozen=True)
class _Projector:
    filename: str = "mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf"
    size: int = 2_055_298_080
    sha256: str = "c4710bf65bd1434e801932207a8912944b0b00153c748949fd76b266f7e5eb48"
    url: str = ("https://huggingface.co/ggml-org/Muse-Glimmer-1.5-30B-GGUF/resolve/"
                "4d7120d7c9272fb8b6a99856c30d1a551dcbc2aa/" + filename)


PROFILE = _Projector()
CELL = 28
WIDTH = 6656
_verified = None


def _identity(f):
    st = os.fstat(f.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _verify(f, *, force=False):
    global _verified
    key = _identity(f)
    if key[2] != PROFILE.size:
        raise ValueError("Incorrect Muse Glimmer projector size")
    if force or _verified != key:
        if hashlib.file_digest(f, "sha256").hexdigest() != PROFILE.sha256 or _identity(f) != key:
            raise ValueError("Incorrect Muse Glimmer projector SHA-256")
        _verified = key


def prepare(cache: Path, *, download=False, report=print) -> Path:
    """Acquire and fully verify only the vision projector."""
    path = models.acquire(Path(cache).expanduser() / "gguf", PROFILE,
                          download=download, report=report, rate_limit=8_000_000)
    report("Checking Muse Glimmer 1.5 Q8_0 vision projector SHA-256")
    with path.open("rb") as f:
        _verify(f, force=True)
    return path


def _grid(image: vision.Image, cap: int) -> tuple[int, int]:
    """Choose a grid near the native size, preserving aspect ratio."""
    h, w = image.height, image.width
    if type(h) is not int or type(w) is not int or min(h, w) <= 0 or h * w > 8_000_000:
        raise ValueError("Invalid image dimensions")
    rows, cols = h / CELL, w / CELL
    if rows * cols > cap:
        ratio = cols / rows
        rows = math.sqrt(cap / ratio)
        cols = rows * ratio
    choices = [(a, b) for a in (math.floor(rows), math.ceil(rows))
               for b in (math.floor(cols), math.ceil(cols)) if a > 0 and b > 0 and a * b <= cap]
    if choices:
        return min(choices, key=lambda rc: (abs(rc[0] / rc[1] - h / w), -rc[0] * rc[1]))
    # A very narrow panorama may have less than one cell on its short side.
    return (1, cap) if w >= h else (cap, 1)


def _grids(images, cap):
    if type(cap) is not int or not 1 <= cap <= 1024:
        raise ValueError("Expected 1 to 1024 visual tokens per image")
    if len(images) > 8:
        raise ValueError("At most eight images")
    return [_grid(image, cap) for image in images]


def sizes(images: list[vision.Image], *, max_tokens: int = 256) -> list[int]:
    """Return the exact patch row counts, excluding image boundary tokens."""
    return [rows * cols for rows, cols in _grids(images, max_tokens)]


@dataclass(frozen=True)
class Batch:
    pictures: list[vision.Image]
    positions: list[int]
    counts: list[int]
    cap: int

    @property
    def key(self):
        return tuple((pic.key, rows) for pic, rows in zip(self.pictures, self.counts))


def expand(tokenizer, ids, pictures, context, limit):
    """Budget the image grids before checking prefix reuse or running the ViT."""
    vocab = tokenizer.get_vocab()
    pad, start, end = (vocab.get(f"<|{name}|>") for name in ("patch", "image_start", "image_end"))
    if None in (pad, start, end) or ids.count(pad) != len(pictures) or not pictures:
        raise ValueError("Image placeholder mismatch")
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive token limit")
    # A placeholder becomes two boundary tokens and one row per 28 px cell.
    room = context - len(ids) - len(pictures)
    if room <= len(pictures):
        raise ValueError("Context exhausted by images")
    reserved = min(limit, max(1, room // 2))
    cap = min(256, (room - reserved) // len(pictures))
    if cap < 1:
        cap = 1
    counts = sizes(pictures, max_tokens=cap)
    expanded, positions = [], []
    for token in ids:
        if token == pad:
            expanded.append(start)
            rows = counts[len(positions)]
            positions.append(len(expanded))
            expanded.extend([pad] * rows)
            expanded.append(end)
        else:
            expanded.append(token)
    return expanded, Batch(pictures, positions, counts, cap)


def embeddings(path, batch, reused):
    """Skip images entirely covered by this session's exact KV prefix."""
    pending = [(offset, count, pic) for offset, count, pic in zip(
        batch.positions, batch.counts, batch.pictures) if offset + count > reused]
    if not pending:
        return []
    features = encode(path, [pic for _, _, pic in pending], max_tokens=batch.cap)
    return [(offset - reused, array) for (offset, _, _), array in zip(pending, features, strict=True)]


def inject(model, tokens, start, features):
    """Replace only the patch rows in this prefill chunk, including partial overlaps."""
    values = None
    for offset, rows in features:
        lo, hi = max(start, offset), min(start + tokens.shape[1], offset + rows.shape[0])
        if lo >= hi:
            continue
        if values is None:
            values = model.embed_tokens(tokens)
        values[0, lo - start:hi - start] = rows[lo - offset:hi - offset].astype(values.dtype)
    return {} if values is None else {"inputs_embeds": values}


def _read_tensor(f, offset, tensor):
    """Decode one GGUF tensor without a Metal mapping or a full float copy of the tower."""
    import mlx.core as mx
    import numpy as np

    f.seek(offset + tensor.offset)
    raw = f.read(tensor.nbytes)
    if len(raw) != tensor.nbytes:
        raise ValueError(f"Truncated projector tensor {tensor.name}")
    if tensor.type_name == "Q8_0":
        blocks = np.frombuffer(raw, dtype=[("scale", "<f2"), ("values", "i1", (32,))])
        values = np.multiply(blocks["values"], blocks["scale"][:, None], dtype=np.float32)
    elif tensor.type_name in ("F16", "F32"):
        values = np.frombuffer(raw, dtype="<f2" if tensor.type_name == "F16" else "<f4")
    elif tensor.type_name == "BF16":
        values = (np.frombuffer(raw, dtype="<u2").astype(np.uint32) << 16).view(np.float32)
    else:
        raise ValueError(f"Unexpected projector tensor format {tensor.type_name}")
    return mx.array(values.reshape(tensor.shape[::-1]), dtype=mx.float32)


def _load(module, f, offset, entries):
    weights = []
    for name, tensor, conv in entries:
        a = _read_tensor(f, offset, tensor)
        if conv:
            a = a.transpose(0, 2, 3, 1)  # GGUF OIHW to MLX OHWI
        weights.append((name, a))
    module.load_weights(weights, strict=True)
    module.eval()
    return module


def _block(config, f, offset, entries, x, tables_w, tables_h, groups):
    import mlx.core as mx
    from gmlx.models.muse_glimmer.vlm_model import VisionLayer

    layer = _load(VisionLayer(config), f, offset, entries)
    x = layer(x, tables_w, tables_h, groups)
    # A lazy chain across all 50 blocks would retain several GiB of weights.
    mx.eval(x)
    return x


def _tower(f, header):
    import mlx.nn as nn
    from gmlx.load.vlm import _muse_glimmer_vision_name, _synthesize_muse_glimmer_vlm_config
    from gmlx.models.muse_glimmer.vlm_model import VisionAdapter, VisionConfig, VisionModel

    shapes = {t.name: t.shape for t in header.tensors}
    cfg = _synthesize_muse_glimmer_vlm_config({}, header.kv, {}, shapes)
    config = VisionConfig(**cfg["vision_config"])
    if (config.patch_size * config.spatial_merge_size != CELL
            or config.projection_dim != WIDTH or config.num_hidden_layers != 50):
        raise ValueError("Unexpected Muse Glimmer vision geometry")
    layers = [[] for _ in range(config.num_hidden_layers)]
    outer = []
    for tensor in header.tensors:
        target = _muse_glimmer_vision_name(tensor.name)
        if target is None:
            raise ValueError(f"Unknown projector tensor {tensor.name}")
        name, conv = target
        if name.startswith("vision_tower.layers."):
            index, local = name.removeprefix("vision_tower.layers.").split(".", 1)
            layers[int(index)].append((local, tensor, conv))
        else:
            outer.append((name, tensor, conv))

    # The VLM container also constructs a 30B language model. Compose its
    # three visual modules directly and give the ViT streaming layer calls.
    model = nn.Module()
    model.config = SimpleNamespace(vision_config=config)
    model.vision_tower = VisionModel(replace(config, num_hidden_layers=0))
    model.vision_adapter = VisionAdapter(config)
    model.vision_projection = nn.Linear(config.adapter_hidden_size, WIDTH, bias=False)
    _load(model, f, header.data_offset, outer)
    model.vision_tower.layers = [partial(_block, config, f, header.data_offset, entries)
                                 for entries in layers]
    return model


def _encode(f, path, images, grids):
    import mlx.core as mx
    import numpy as np
    from PIL import Image
    from gmlx.load.headerscan import scan_gguf
    from gmlx.models.muse_glimmer.vlm_model import _project_patches

    header = scan_gguf(str(path))
    if header.truncated or header.kv.get("general.architecture") != "clip":
        raise ValueError("Invalid Muse Glimmer vision projector")
    model = _tower(f, header)
    mean = np.asarray(header.kv.get("clip.vision.image_mean", [0.5] * 3), dtype=np.float32)
    std = np.asarray(header.kv.get("clip.vision.image_std", [0.5] * 3), dtype=np.float32)
    patch = model.config.vision_config.patch_size
    outputs = []
    for image, (rows, cols) in zip(images, grids):
        h, w = rows * CELL, cols * CELL
        with Image.frombytes("RGB", (image.width, image.height), image.pixels) as original:
            resized = original.resize((w, h), Image.Resampling.LANCZOS)
            rgb = np.asarray(resized, dtype=np.float32) / 255.0
        patches = model.vision_tower(mx.array((rgb - mean) / std)[None])
        features = _project_patches(model, patches, h // patch, w // patch).astype(mx.float16)
        if features.shape != (rows * cols, WIDTH):
            raise ValueError("Unexpected image embedding shape")
        mx.eval(features)
        outputs.append(features)
    return outputs


def encode(path: Path, images: list[vision.Image], *, max_tokens: int = 256) -> list[mx.array]:
    """Return CPU FP16 soft tokens for each image before the text tower's RMSNorm."""
    grids = _grids(images, max_tokens)
    if not grids:
        return []
    if any(len(pic.pixels) != 3 * pic.width * pic.height for pic in images):
        raise ValueError("Invalid RGB image data")
    with Path(path).open("rb") as f:
        _verify(f)
        import mlx.core as mx
        with mx.stream(mx.cpu):
            try:
                return _encode(f, path, images, grids)
            finally:
                mx.synchronize(mx.cpu)
                gc.collect()
