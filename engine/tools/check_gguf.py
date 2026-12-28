# SPDX-License-Identifier: Apache-2.0
"""Offline acceptance check. Optional independent gguf-py comparison, see docs/GGUF.md."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ze import gguf


def compare_reference(path: Path, spec: gguf.Profile, source: Path, *, header: bool) -> int:
    if not (source / "gguf" / "gguf_reader.py").is_file():
        raise ValueError("Pass the gguf-py directory of the reference checkout")
    sys.path.insert(0, str(source.resolve()))
    import gguf as reference
    import numpy as np
    if not Path(reference.__file__).resolve().is_relative_to(source.resolve()):
        raise ValueError("Unexpected gguf-py import source")

    class DirectoryOnly(reference.GGUFReader):
        # GGUFReader constructs array views for every payload. In header mode
        # there are no payload bytes. Give its view builder a zero-stride array
        # without changing any of the reference shape/type/size calculations.
        def _get(self, offset, dtype, count=1, override_order=None):
            if offset >= len(self.data):
                return np.broadcast_to(np.zeros(1, dtype=dtype), (int(count),))
            return super()._get(offset, dtype, count, override_order)

    reader = (DirectoryOnly if header else reference.GGUFReader)(path)
    if int(reader.data_offset) != spec.data_offset or len(reader.tensors) != len(spec.tensors):
        raise gguf.GGUFError("gguf-py count or data offset mismatch")
    for tensor, expected in zip(reader.tensors, spec.tensors, strict=True):
        actual = gguf.Tensor(tensor.name, tuple(map(int, tensor.shape)), int(tensor.tensor_type),
                             int(tensor.data_offset), int(tensor.n_bytes))
        if actual != expected:
            raise gguf.GGUFError(f"gguf-py mismatch: {actual} vs {expected}")
    return len(spec.tensors)


def check(path: Path, header_key: str | None, source: Path | None) -> dict:
    if header_key is None:
        spec = gguf.verify(path)
    else:
        with path.open("rb") as stream:
            data = stream.read(gguf.profile(header_key).data_offset + 1)
        spec = gguf.inspect_header(data, header_key)
    record = dict(profile=spec.key, role=spec.role, tensors=len(spec.tensors),
                  file_bytes=spec.size, data_offset=spec.data_offset,
                  tensor_bytes=spec.tensor_bytes, header_sha256=spec.header_sha256,
                  weights_verified=header_key is None)
    if header_key is None:
        record["sha256"] = spec.sha256
    if source:
        record["reference_matches"] = compare_reference(path, spec, source, header=header_key is not None)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--header-only", choices=gguf.PROFILES, metavar="KEY",
                        help="Only for a file containing exactly the GGUF header. Does not verify weights.")
    parser.add_argument("--gguf-py", type=Path, help="Optional trusted reference gguf-py source directory")
    args = parser.parse_args()
    try:
        for path in args.files:
            print(json.dumps(check(path, args.header_only, args.gguf_py)), flush=True)
    except (OSError, ValueError, ImportError) as exc:
        print(f"GGUF check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
