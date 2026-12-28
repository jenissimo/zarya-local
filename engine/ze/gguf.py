# SPDX-License-Identifier: Apache-2.0
"""Bounded GGUF v3 reader for the Glimmer release. No model code or GPU imports.

Use verify() or open_verified() before inference. inspect() checks only the
directory and size. Profile fields are in bytes, tensor shapes are K first.
Model, format and reference provenance: docs/GGUF.md.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import mmap
import os
from pathlib import Path
import stat
import struct
from types import MappingProxyType
from typing import BinaryIO, Iterator


class GGUFError(ValueError):
    """Unsupported artifact, invalid layout or failed integrity check."""


@dataclass(frozen=True, slots=True)
class Tensor:
    name: str
    shape: tuple[int, ...]
    type: int
    offset: int  # Absolute file offset, including the aligned GGUF header.
    nbytes: int


@dataclass(frozen=True, slots=True)
class Profile:
    key: str
    role: str
    filename: str
    size: int
    sha256: str
    url: str
    data_offset: int
    header_sha256: str
    tensors: tuple[Tensor, ...]

    @property
    def tensor_bytes(self) -> int:
        return sum(t.nbytes for t in self.tensors)

    def tensor(self, name: str) -> Tensor:
        for entry in self.tensors:
            if entry.name == name:
                return entry
        raise KeyError(name)


# GGML type ID -> (values per block, bytes including block metadata).
# Only formats in the five pinned directories are permitted.
_BLOCK = {
    0: (1, 4), 8: (32, 34), 10: (256, 84), 11: (256, 110), 12: (256, 144),
    14: (256, 210), 16: (256, 66), 17: (256, 74), 18: (256, 98),
    19: (256, 50), 21: (256, 110), 22: (256, 82), 23: (256, 136),
    29: (256, 56), 30: (1, 2), 42: (64, 18),
}


def _tensor(name: str, shape: tuple[int, ...], kind: int, offset: int, size: int) -> Tensor:
    if not 1 <= len(shape) <= 4 or not all(0 < dim <= 202048 for dim in shape):
        raise GGUFError(f"Invalid dimensions for {name}")
    if kind not in _BLOCK:
        raise GGUFError(f"Unsupported GGML type {kind} for {name}")
    block, width = _BLOCK[kind]
    if shape[0] % block:
        raise GGUFError(f"Incomplete quantization block in {name}")
    length = math.prod(shape) // block * width
    if offset < 0 or offset % 32 or offset + length > size:
        raise GGUFError(f"Unaligned or out-of-file tensor {name}")
    return Tensor(name, shape, kind, offset, length)


def _catalog() -> Iterator[Profile]:
    for role, count in (("target", 731), ("draft", 81)):
        resource = Path(__file__).with_name("catalog") / f"{role}.json"
        table = json.loads(resource.read_text(encoding="utf-8"))
        if len(table["tensors"]) != count or len({row[0] for row in table["tensors"]}) != count:
            raise GGUFError(f"Invalid tensor inventory in {resource.name}")
        for spec in table["profiles"]:
            rank = spec.pop("minimum_rank")
            column = table["columns"].index(spec["key"])
            offset = spec["data_offset"]
            if spec["role"] != role or not 0 < offset <= 16 << 20:
                raise GGUFError(f"Invalid profile in {resource.name}")
            tensors = []
            for row in table["tensors"]:
                name, dims = row[:2]
                # The original Q4_K writer recorded trailing unit axes.
                shape = tuple(dims) + (1,) * (rank - len(dims))
                t = _tensor(name, shape, row[column], offset, spec["size"])
                tensors.append(t)
                # These particular GGUFs are contiguous, even between tensors.
                offset += t.nbytes
            if offset != spec["size"]:
                raise GGUFError(f"Catalog lengths disagree for {spec['key']}")
            yield Profile(**spec, tensors=tuple(tensors))


PROFILES = MappingProxyType({p.key: p for p in _catalog()})


def profile(key: str) -> Profile:
    try:
        return PROFILES[key.upper()]
    except KeyError:
        raise GGUFError(f"Unsupported Glimmer profile {key!r}") from None


class _Directory:
    """Never seek beyond the known header, even for an untrusted length."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def advance(self, size: int) -> int:
        begin = self.pos
        self.pos += size
        if self.pos > len(self.data):
            raise GGUFError("Truncated GGUF directory or invalid length")
        return begin

    def u32(self) -> int:
        return struct.unpack_from("<I", self.data, self.advance(4))[0]

    def u64(self) -> int:
        return struct.unpack_from("<Q", self.data, self.advance(8))[0]

    def text(self) -> str:
        length = self.u64()
        if not 1 <= length <= 256:
            raise GGUFError("Invalid GGUF name length")
        begin = self.advance(length)
        try:
            return self.data[begin:self.pos].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GGUFError("Invalid UTF-8 in GGUF directory") from exc

    def skip(self, kind: int) -> None:
        count = 1
        if kind == 9:  # array
            kind, count = self.u32(), self.u64()
            if count > 1_000_000:
                raise GGUFError("Oversized metadata array")
        if kind == 8:
            for _ in range(count):
                self.advance(self.u64())
            return
        widths = (1, 1, 2, 2, 4, 4, 4, 1, 0, 0, 8, 8, 8)
        if kind >= len(widths) or not widths[kind]:
            raise GGUFError("Unsupported metadata type")
        self.advance(widths[kind] * count)


def _check_header(data: bytes, spec: Profile) -> None:
    if len(data) != spec.data_offset or data[:8] != b"GGUF\x03\x00\x00\x00":
        raise GGUFError("Expected a complete little-endian GGUF v3 directory")
    cursor = _Directory(data)
    cursor.advance(8)
    if cursor.u64() != len(spec.tensors):
        raise GGUFError("Unexpected tensor count")
    fields = cursor.u64()
    if not 1 <= fields <= 128:
        raise GGUFError("Invalid metadata count")
    names = set()
    architecture = "muse-glimmer" if spec.role == "target" else "dflash"
    for _ in range(fields):
        name, kind = cursor.text(), cursor.u32()
        if name in names:
            raise GGUFError(f"Duplicate metadata key {name}")
        names.add(name)
        if name == "general.architecture":
            if kind != 8 or cursor.text() != architecture:
                raise GGUFError(f"Expected {architecture}")
        elif name == "general.alignment":
            if kind != 4 or cursor.u32() != 32:
                raise GGUFError("Expected 32-byte GGUF alignment")
        else:
            cursor.skip(kind)
    if "general.architecture" not in names:
        raise GGUFError("No model architecture")
    for expected in spec.tensors:
        name, rank = cursor.text(), cursor.u32()
        if not 1 <= rank <= 4:
            raise GGUFError(f"Invalid rank in {name}")
        shape = tuple(cursor.u64() for _ in range(rank))
        kind, relative = cursor.u32(), cursor.u64()
        entry = _tensor(name, shape, kind, spec.data_offset + relative, spec.size)
        if entry != expected:
            raise GGUFError(f"Directory mismatch at {expected.name} in {spec.key}")
    if (cursor.pos + 31) // 32 * 32 != spec.data_offset:
        raise GGUFError("Unexpected directory padding")
    # Includes the template, tokenizer vocabulary, scales, sliding-window
    # pattern and all metadata that a structural parser does not interpret.
    if hashlib.sha256(data).hexdigest() != spec.header_sha256:
        raise GGUFError(f"Unknown header revision for {spec.key}")


@contextmanager
def _file(path: os.PathLike | str) -> Iterator[BinaryIO]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise GGUFError("Expected a regular GGUF file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _check(stream: BinaryIO, path: os.PathLike | str, key: str | None, full: bool) -> Profile:
    before = os.fstat(stream.fileno())
    if key is None:
        matches = [p for p in PROFILES.values() if p.size == before.st_size]
        if len(matches) != 1:
            raise GGUFError(f"No unique supported GGUF of {before.st_size} bytes")
        spec = matches[0]
    else:
        spec = profile(key)
        if before.st_size != spec.size:
            raise GGUFError(f"{spec.key} requires {spec.size} bytes, got {before.st_size}")
    _check_header(stream.read(spec.data_offset), spec)
    if full:
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != spec.sha256:
            raise GGUFError(f"SHA-256 mismatch for {spec.key}")
    after = os.stat(path)
    if (not os.path.samestat(before, after) or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns):
        raise GGUFError("File changed during GGUF verification")
    return spec


def inspect(path: os.PathLike | str, key: str | None = None) -> Profile:
    """Check size, schema and pinned directory. Does not verify weight bytes."""
    with _file(path) as stream:
        return _check(stream, path, key, False)


def inspect_header(data: bytes, key: str) -> Profile:
    """Check a directory-only HTTP range, not the existence or integrity of weights."""
    spec = profile(key)
    _check_header(data, spec)
    return spec


def verify(path: os.PathLike | str, key: str | None = None) -> Profile:
    """Check a complete release file, including SHA-256 over every byte."""
    with _file(path) as stream:
        return _check(stream, path, key, True)


@dataclass(frozen=True, slots=True)
class TensorFile:
    profile: Profile
    _mapping: mmap.mmap

    def read(self, name: str, offset: int, length: int) -> bytes:
        """Copy only the requested range, relative to a single tensor."""
        entry = self.profile.tensor(name)
        if offset < 0 or length < 0 or offset + length > entry.nbytes:
            raise GGUFError(f"Requested bytes fall outside {name}")
        start = entry.offset + offset
        return self._mapping[start:start + length]


@contextmanager
def open_verified(path: os.PathLike | str, key: str | None = None) -> Iterator[TensorFile]:
    """Map the same verified file descriptor read-only until the context exits."""
    with _file(path) as stream:
        spec = _check(stream, path, key, True)
        with mmap.mmap(stream.fileno(), spec.size, access=mmap.ACCESS_READ) as mapping:
            yield TensorFile(spec, mapping)
