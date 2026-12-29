# SPDX-License-Identifier: Apache-2.0
"""Pinned TCQ2 weights and tokenizer data. No model code is downloaded."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Iterator

from .runtime import models

if TYPE_CHECKING:
    import numpy as np


_BASE = ("https://huggingface.co/netprojects/Muse-Glimmer-1.5-30B-LayerFit-TCQ-MLX-2bit-text/"
         "resolve/82f8893e1de37b97fa01f00e3658e44538b9fab0/")


def _file(name, size, sha256, header_size=0, header_sha256=None):
    return SimpleNamespace(filename=name, size=size, sha256=sha256, url=_BASE + name,
                           header_size=header_size, header_sha256=header_sha256)


# Header lengths exclude the eight-byte little-endian prefix. Digests include it.
FILES = (
    _file("model-00001.safetensors", 4_018_889_544,
          "7d2a6e49b5dad76fa52f7d000ca465c9fdd80c44e55bea1612f266f96ed09711",
          72_512, "b4fc31af9a9d93156dabba018924b796ae5348cea75c7f70eca85dc10abdbf36"),
    _file("model-00002.safetensors", 3_477_936_083,
          "df51b6305a20669f73f236b0543c5efd9204c34a1a4bccbca20c1b76eac15c5c",
          113_611, "3a90eb9cba0528496b9260cc27325c298312cea078403e8219e9bda0b7562097"),
    _file("tokenizer.json", 28_129_897,
          "c9dbee66967b58f31a7c27f723c3760da3526ccd0427578e8905b0abb0031c4d"),
    _file("chat_template.jinja", 17_034,
          "ea996e9c9830d740c1527fbd51a3dd88ef2633bbfce9a6e969b2d617af5f5be3"),
    _file("tokenizer_config.json", 79_967,
          "69a5398d64dd4b539c8dda2cd66a36397950241d6846acd3e24c75ef3586137f"),
)

# Only data is fetched. Architecture and token IDs are fixed in tcq_draft.
DRAFT = SimpleNamespace(
    filename="model.safetensors", size=1_711_014_903,
    url=("https://huggingface.co/netprojects/Muse-Glimmer-1.5-30B-DFlash2-MLX-4bit/"
         "resolve/f443a5b27dd65a8a19807c61126e3f52d8f3bfca/model.safetensors"),
    sha256="108540de5a1430035943a13a3883e02fcc60e2ec5b5adfff855b1ff74cb87de3",
    header_size=18_927,
    header_sha256="284ac2b8115038db9010035e8bcded5515b2e672bbcb5767b2c1ef954dcb6fb0",
)


def _check_size(stream, profile):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size != profile.size:
        raise ValueError(f"Incorrect TCQ2 file type or size for {profile.filename}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _uncached(stream):
    import fcntl
    fcntl.fcntl(stream.fileno(), fcntl.F_NOCACHE, 1)


def prepare(cache: Path, *, download=False, report=print, verified=None, draft=False,
            uncached=False) -> Path:
    """Verify the target, tokenizer and, when requested, the separate MLX4 file."""
    directory = Path(cache).expanduser() / ("dflash2-mlx4" if draft else "tcq2")
    for profile in (DRAFT,) if draft else FILES:
        path = models.acquire(directory, profile, download=download, report=report,
                              rate_limit=8_000_000)
        report(f"Checking {'DFlash2' if draft else 'TCQ2'} SHA-256 for {profile.filename}")
        with path.open("rb") as stream:
            if uncached and profile.header_size:
                _uncached(stream)
            before = _check_size(stream, profile)
            if hashlib.file_digest(stream, "sha256").hexdigest() != profile.sha256:
                raise ValueError(f"Incorrect TCQ2 SHA-256 for {profile.filename}")
            if before != _check_size(stream, profile):
                raise ValueError(f"TCQ2 file changed during verification: {profile.filename}")
            if verified is not None:
                verified[profile.filename] = before
    return directory


def _header(stream, profile, verified):
    identity = _check_size(stream, profile)
    if verified is not None and identity != verified.get(profile.filename):
        raise ValueError(f"TCQ2 file changed after verification: {profile.filename}")
    base = 8 + profile.header_size
    prefix = stream.read(base)
    if (int.from_bytes(prefix[:8], "little") != profile.header_size
            or hashlib.sha256(prefix).hexdigest() != profile.header_sha256):
        raise ValueError(f"Incorrect TCQ2 header length or SHA-256 for {profile.filename}")
    return base, json.loads(prefix[8:])


def _read_shard(path, profile, tensors, verified):
    with path.open("rb") as stream:
        base, header = _header(stream, profile, verified)
        import numpy as np
        raw = np.memmap(stream, dtype=np.uint8, mode="r", shape=(profile.size,))

    dtypes = {"BF16": "<u2", "F32": "<f4", "U32": "<u4"}
    for name, desc in header.items():
        if name == "__metadata__":
            continue
        if name in tensors:
            raise ValueError(f"Duplicate TCQ2 tensor {name}")
        start, end = desc["data_offsets"]
        dtype = np.dtype(dtypes[desc["dtype"]])
        view = np.ndarray(desc["shape"], dtype=dtype, buffer=raw, offset=base + start)
        if view.nbytes != end - start:
            raise ValueError(f"Incorrect TCQ2 tensor size for {name}")
        tensors[name] = view


def _read_ordered(stream, profile, verified, guard):
    """Read in file order. A reusable anonymous buffer absorbs unaligned edges."""
    import mmap
    import numpy as np

    base, header = _header(stream, profile, verified)
    header.pop("__metadata__", None)
    dtypes = {"BF16": "<u2", "F32": "<f4", "U32": "<u4"}
    step = 8 << 20
    window = -step
    ready = time.monotonic()
    with mmap.mmap(-1, step) as arena, memoryview(arena) as buf:
        for name, desc in sorted(header.items(), key=lambda item: item[1]["data_offsets"][0]):
            guard.check()
            start, end = desc["data_offsets"]
            data = np.empty(desc["shape"], dtype=dtypes[desc["dtype"]])
            if data.nbytes != end - start or not 0 <= start < end <= profile.size - base:
                raise ValueError(f"Incorrect TCQ2 tensor size for {name}")
            with memoryview(data).cast("B") as dest:
                pos = 0
                while pos < data.nbytes:
                    off = base + start + pos
                    if off >= window + step:
                        # Pace even cache hits so the OS has time to reclaim
                        # cold file pages between allocations (256 MiB/s).
                        delay = ready - time.monotonic()
                        if delay > 0:
                            time.sleep(delay)
                        guard.check()
                        ready = time.monotonic() + step / (256 << 20)
                        window = off // step * step
                        expected = min(profile.size - window, step)
                        if os.preadv(stream.fileno(), [buf], window) != expected:
                            raise OSError("Short uncached TCQ2 read")
                    i = off - window
                    size = min(data.nbytes - pos, step - i)
                    dest[pos:pos+size] = buf[i:i+size]
                    pos += size
            data.flags.writeable = False
            yield name, data
            del data
    if _check_size(stream, profile) != verified[profile.filename]:
        raise ValueError("TCQ2 file changed during resident load")


@contextmanager
def resident_tensors(directory, verified, mx, guard, report):
    """Keep all packed parameters in process-owned memory without file mappings."""
    from . import plan

    if mx.default_device() != mx.cpu:
        raise ValueError("TCQ2 resident weights must be staged on CPU")
    with mx.stream(mx.gpu):
        recommended = mx.device_info()["max_recommended_working_set_size"]
    if recommended < plan.TCQ_TENSOR_BYTES + (1536 + 140) * plan.MIB:
        raise ValueError("TCQ2 exceeds the Metal recommended working set")
    tensors = {}
    total = 0
    milestone = 0
    try:
        for profile in FILES:
            with (directory / profile.filename).open("rb") as stream:
                if _check_size(stream, profile) != verified.get(profile.filename):
                    raise ValueError(f"File changed after verification: {profile.filename}")
                if not profile.header_size:
                    continue
                _uncached(stream)
                for key, data in _read_ordered(stream, profile, verified, guard):
                    total += data.nbytes
                    if key in tensors or total > plan.TCQ_TENSOR_BYTES:
                        raise ValueError("Invalid TCQ2 inventory")
                    if key.endswith(".trellis") or key == "language_model.lm_head.weight":
                        tensors[key] = mx.array(data)
                        mx.eval(tensors[key])
                    else:
                        tensors[key] = data
                    del data
                    if total >= milestone:
                        guard.check()
                        available = plan.resident_available()
                        remaining = plan.mib(plan.TCQ_TENSOR_BYTES - total)
                        if available < remaining + plan.TCQ_RESIDENT_MARGIN_MIB + 1024:
                            raise ValueError(f"Resident load stopped at {plan.mib(total)} MiB: "
                                             f"{available} MiB left for {remaining} MiB and scratch")
                        report(f"Resident TCQ2: {plan.mib(total)} MiB loaded, {available} MiB available")
                        milestone = total + 256 * plan.MIB
        if total != plan.TCQ_TENSOR_BYTES:
            raise ValueError("Incomplete resident TCQ2 tensors")
        guard.check()
        yield tensors
    finally:
        tensors.clear()


@contextmanager
def open_tensors(directory: Path, verified=None, *, draft=False) -> Iterator[dict[str, np.ndarray]]:
    """Map prepared TCQ2 weights read-only. BF16 values retain their uint16 bits."""
    tensors = {}
    try:
        for profile in (DRAFT,) if draft else FILES:
            if profile.header_size:
                _read_shard(Path(directory) / profile.filename, profile, tensors, verified)
            elif verified is not None:
                with (directory / profile.filename).open("rb") as stream:
                    if _check_size(stream, profile) != verified.get(profile.filename):
                        raise ValueError(f"TCQ2 tokenizer changed after verification: {profile.filename}")
        yield tensors
    finally:
        # NumPy releases each mapping with its last view, including retained slices.
        tensors.clear()
