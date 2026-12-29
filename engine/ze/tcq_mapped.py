# SPDX-License-Identifier: Apache-2.0
"""Page-aligned, read-only TCQ2 and DFlash2 projections on Apple Silicon."""
from __future__ import annotations

import ctypes
import hashlib
import mmap
import os
import shutil
import tempfile
import time

from . import plan, tcq_files


# The original safetensors offsets are not page aligned. Even uint32
# alignment is missing in shard two. Keep the codes unchanged in layer order.
PACK = tcq_files._file("trellis-v1.bin", 6_290_931_712,
                       "522110c4de142584ad4062bc12130a0d9f88fc56f53e3f8b72393ed176005ef7")
DRAFT_PACK = tcq_files._file("mlx4-v1.bin", 1_333_329_920,
                             "a406ba61219c0329f4c210adb4e99fe0bbe35e5766ed52045fbdf0f8fe3a7ae6")
_PROJECTIONS = ("self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj",
                "self_attn.gate_proj", "self_attn.o_proj", "mlp.gate_proj",
                "mlp.up_proj", "mlp.down_proj")


def io_counters():
    """Optional process-level macOS counters, including any non-model reads."""
    # Darwin <sys/resource.h>, RUSAGE_INFO_V2. 16-byte UUID followed by
    # 18 uint64 fields. ri_pageins and ri_diskio_bytesread are words 6 and 18.
    usage = (ctypes.c_uint64 * 20)()
    try:
        query = ctypes.CDLL(None).proc_pid_rusage
        if query(os.getpid(), 2, ctypes.byref(usage)) == 0:
            return usage[6], usage[18]
    except (OSError, AttributeError):
        pass
    return None


def warm_embeddings(tables, guard):
    """Read a byte on each input page once, after releasing prefill scratch."""
    if sum(a.nbytes for a in tables) != plan.TCQ_EMBEDDING_BYTES:
        raise ValueError("Unexpected TCQ2 input table size")
    guard.check()
    if plan.resident_available() < 2048:
        raise ValueError("Insufficient room after prefill. Omit --tcq-warm-embeddings.")
    # A large sequential burst can displace decoder pages. Pace the reads and
    # recheck availability between groups. Never lock pages or modify a file.
    step = 8 * plan.MIB
    for a in tables:
        raw = a.view("uint8").reshape(-1)
        for start in range(0, raw.size, step):
            guard.check()
            if start % (128 * plan.MIB) == 0 and plan.resident_available() < 1900:
                raise ValueError("TCQ2 input table warm-up stopped for memory pressure")
            raw[start:start + step:mmap.PAGESIZE].sum()
            time.sleep(0.012)
        # The source range can start inside the first page.
        raw[-1].item()
    guard.check()


def _layout(tensors, profile):
    import numpy as np

    if profile is DRAFT_PACK:
        from . import tcq_draft
        tcq_draft._check_tensors(tensors)
        keys = sorted(k for k, v in tensors.items() if v.dtype == np.uint32)
        ndim = 2
    else:
        keys = [f"language_model.model.layers.{i}.{name}.trellis"
                for i in range(plan.TCQ_LAYERS) for name in _PROJECTIONS]
        if set(keys) != {k for k in tensors if k.endswith(".trellis")}:
            raise ValueError("Unexpected mapped TCQ2 projections")
        ndim = 4
    offset = 0
    for i, key in enumerate(keys):
        a = tensors[key]
        if (a.dtype != np.uint32 or not a.flags.c_contiguous or a.ndim != ndim
                or not a.nbytes or a.nbytes % mmap.PAGESIZE):
            raise ValueError(f"Invalid mapped layout for {key}")
        yield key, a, offset
        offset += a.nbytes
        if (profile is PACK and (i + 1) % 8 == 0
                and offset != (i + 1) // 8 * plan.TCQ_LAYER_BYTES):
            raise ValueError("Incorrect TCQ2 layer size in mapped cache")
    if offset != profile.size:
        raise ValueError(f"Incomplete mapped layout for {profile.filename}")


def _build(path, tensors, guard, profile):
    if shutil.disk_usage(path.parent).free < profile.size + (4 << 30):
        raise ValueError("Insufficient disk space for mapped projections and 4 GiB headroom")
    with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
        tcq_files._uncached(stream)
        digest = hashlib.sha256()
        for _, a, _ in _layout(tensors, profile):
            guard.check()
            with memoryview(a).cast("B") as data:
                digest.update(data)
                if stream.write(data) != len(data):
                    raise OSError("Short projection write")
        if digest.hexdigest() != profile.sha256:
            raise ValueError("Unexpected projection SHA-256")
        stream.flush()
        os.fsync(stream.fileno())
        guard.check()
        # The winning file is complete. Other processes can only verify it.
        try:
            os.link(stream.name, path)
        except FileExistsError:
            pass


def _open(path):
    return open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))


def prepare(directory, verified, guard, report, *, draft=False):
    profile = DRAFT_PACK if draft else PACK
    path = directory / profile.filename
    if not path.exists():
        report(f"Building {profile.filename} from local weights ({profile.size / 1e9:.2f} GB)")
        with tcq_files.open_tensors(directory, verified, draft=draft) as tensors:
            _build(path, tensors, guard, profile)
    report(f"Checking {profile.filename} SHA-256")
    with _open(path) as stream:
        before = tcq_files._check_size(stream, profile)
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(4 << 20), b""):
            guard.check()
            digest.update(block)
        if digest.hexdigest() != profile.sha256 or before != tcq_files._check_size(stream, profile):
            raise ValueError("Invalid mapped projections or SHA-256")
        verified[profile.filename] = before


def load(directory, verified, tensors, mx, guard, selected, *, draft=False):
    """Each MLX array owns a separate read-only view until final synchronization."""
    import numpy as np

    profile = DRAFT_PACK if draft else PACK
    if draft and selected.draft != "MLX4":
        raise ValueError("Expected a mapped DFlash2 plan")
    if mx.default_device() != mx.cpu or not selected.tcq_mapped:
        raise ValueError("Expected a mapped TCQ2 plan and CPU staging")
    with mx.stream(mx.gpu):
        limit = mx.device_info()["max_recommended_working_set_size"]
    if selected.required_free_mib * plan.MIB > limit:
        raise ValueError("Mapped TCQ2 exceeds the Metal recommended working set")
    codes = {}
    with _open(directory / profile.filename) as stream:
        identity = verified.get(profile.filename)
        if tcq_files._check_size(stream, profile) != identity:
            raise ValueError("Mapped weight file changed after verification")
        for i, (key, a, offset) in enumerate(_layout(tensors, profile)):
            guard.check()
            # MAP_PRIVATE writable views can trigger a full copy on GPU use.
            # Never allow writable or copy-on-write fallback here.
            view = np.memmap(stream, mode="r", offset=offset, dtype=a.dtype, shape=a.shape)
            if view.flags.writeable or view.ctypes.data % mmap.PAGESIZE:
                raise ValueError("Expected page-aligned read-only weights")
            if not draft and i >= selected.tcq_mapped_layers * 8:
                # Reuse the verified aligned file for the CPU-owned suffix.
                # Avoid reading the same bytes again from the original shards.
                tensors[key] = view
                continue
            try:
                code = mx.from_dlpack(view, copy=False)
            except BufferError as error:
                raise ValueError("Read-only DLPack export unavailable. Check NumPy and MLX.") from error
            if (code.dtype != mx.uint32 or code.shape != a.shape
                    or np.asarray(code).ctypes.data != view.ctypes.data):
                raise ValueError("MLX failed to share the projection buffer")
            codes[key] = code
        if tcq_files._check_size(stream, profile) != identity:
            raise ValueError("Mapped weight file changed during load")
    guard.check()
    return codes
