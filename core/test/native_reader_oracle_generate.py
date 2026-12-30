# SPDX-License-Identifier: Apache-2.0
"""Create the checked-in Rust reader parity corpora, using a local rustc.

Use --output-dir to regenerate into an existing empty directory for review.
Existing corpora are never overwritten. Compilation happens entirely in a
disposable temporary directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import native_blocks
import native_reader

ROOT = Path(__file__).resolve().parents[2]


def build_reference(module, directory, compiler):
    source = directory / "reference.rs"
    exe = directory / ("reference.exe" if os.name == "nt" else "reference")
    source.write_text(module.reference_source(), encoding="utf-8")
    subprocess.run([compiler, "--edition=2021", "-O", str(source), "-o", str(exe)],
                   check=True, capture_output=True, timeout=90)
    return exe


def reader_wire(samples):
    rows = []
    for item in samples:
        rows.append("\t".join((item["old"].encode().hex(), item["new"].encode().hex(),
                               str(item["from"]), str(item["to"]), item["quote"].encode().hex())))
    return ("\n".join(rows) + "\n").encode()


def oracle(module, samples, wire, compiler):
    with tempfile.TemporaryDirectory(prefix="zarya-oracle-") as temp:
        exe = build_reference(module, Path(temp), compiler)
        result = subprocess.run([exe], input=wire, capture_output=True, check=True, timeout=60)
    outputs = [json.loads(line) for line in result.stdout.splitlines()]
    if len(outputs) != len(samples):
        raise ValueError("Reference output count does not match the input count")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output-dir", type=Path, default=HERE)
    args = parser.parse_args()
    destination = args.output_dir.resolve(strict=True)
    if not destination.is_dir():
        raise ValueError("The output directory must already exist")
    compiler = shutil.which("rustc")
    if not compiler:
        raise ValueError("rustc is required only to regenerate or compare the reference corpus")
    targets = [destination / "native_reader_oracle.json", destination / "native_blocks_oracle.json"]
    if any(p.exists() or p.is_symlink() for p in targets):
        raise ValueError("Corpora already exist; preserve and review them before regeneration")
    source_hash = hashlib.sha256((ROOT / "reader/src/compare.rs").read_bytes()).hexdigest()
    reader = native_reader.cases()
    blocks = native_blocks.samples()
    for path, module, samples, wire in (
        (targets[0], native_reader, reader, reader_wire(reader)),
        (targets[1], native_blocks, blocks, "".join(native_blocks.encode_oracle(s) for s in blocks).encode()),
    ):
        expected = oracle(module, samples, wire, compiler)
        document = {"schema": 1, "source_sha256": source_hash,
                    "cases": [{"input": x, "expected": y} for x, y in zip(samples, expected)]}
        with path.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(document, out, ensure_ascii=False, separators=(",", ":"))
            out.write("\n")
        print(f"Wrote {path.name}: {len(samples)} cases")


if __name__ == "__main__":
    main()
