# SPDX-License-Identifier: Apache-2.0
"""Verify the existing Zarya weighted rank26 text package. Never generate weights.

The pinned hash authenticates the original, byte-exact rank26.json produced
by yard/speed/round3/weights26.py. It commits to every other file's SHA-256.
Check the unmodified Meta tokenizer and template separately before serving.
"""
import hashlib
import json
import os
from pathlib import Path
import stat

LAYERS = (*range(19), 40, 41, 45, 47, 48, 49, 51)
MASK = sum(1 << layer for layer in LAYERS)
MANIFEST_SHA256 = "4882bbe5b57f513c8ea37bb1240c41290be98b295c3389c13e173b83a548ef66"
_MANIFEST = "rank26.json"
_SIZES = {
    _MANIFEST: 27623,
    "chat_template.jinja": 17034,
    "config.json": 5428,
    "model-00001-of-00004.safetensors": 5365367904,
    "model-00002-of-00004.safetensors": 5325425088,
    "model-00003-of-00004.safetensors": 3674087016,
    "packed_quant_config.json": 4524,
    "processor_config.json": 1119,
    "qat_quantization_spec.json": 4856,
    "tokenizer.json": 28129897,
    "tokenizer_config.json": 79967,
}


def _stat(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if reparse or not expected(info.st_mode):
        raise ValueError(f"Expected an ordinary rank26 {'directory' if directory else 'file'}")
    return info


def _inventory(folder: Path) -> dict:
    _stat(folder, directory=True)
    if {entry.name for entry in folder.iterdir()} != _SIZES.keys():
        raise ValueError("Unexpected rank26 file set")
    snapshot = {}
    for name, size in _SIZES.items():
        info = _stat(folder / name)
        if info.st_size != size:
            raise ValueError(f"Unexpected rank26 size for {name}")
        snapshot[name] = (info.st_dev, info.st_ino, size, info.st_mtime_ns)
    return snapshot


def verify_hybrid(folder: Path) -> dict:
    """Verify this exact experimental text-only checkpoint before any GPU work."""
    folder = Path(folder)
    before = _inventory(folder)
    with (folder / _MANIFEST).open("rb") as f:
        raw = f.read(_SIZES[_MANIFEST] + 1)
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Unrecognized rank26 manifest SHA-256")
    manifest = json.loads(raw)
    if (manifest["calibration"] != "weighted" or tuple(manifest["layers"]) != LAYERS
            or set(manifest["fit"]) != {f"{i}.{op}" for i in LAYERS for op in ("gate", "up")}
            or set(manifest["files"]) != _SIZES.keys() - {_MANIFEST}):
        raise ValueError("Unexpected rank26 recipe")
    for name, expected in manifest["files"].items():
        with (folder / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                raise ValueError(f"rank26 SHA-256 mismatch for {name}")
    if _inventory(folder) != before:
        raise ValueError("rank26 files changed during verification")
    return {"mask": MASK, "sha256": MANIFEST_SHA256}
