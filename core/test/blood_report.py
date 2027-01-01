# SPDX-License-Identifier: Apache-2.0
"""Combine trusted blood_profile.py JSONL files into a local side-by-side report.

Use only your own logs. The full input metadata is embedded in the report.
"""
import argparse
import json
from pathlib import Path


def load(path):
    with path.open(encoding="utf8") as f:
        header = json.loads(next(f))
        rows = [json.loads(line) for line in f]
    pairs = header["pairs"]
    if pairs < 1 or sorted((r["pair"], r["client"]) for r in rows) != [
            (p, c) for p in range(pairs + 1) for c in (0, 1)]:
        raise ValueError(f"{path.name}: missing or duplicate runs")
    for r in rows:
        # Keep the first timestamp and the peaks of each bin for the memory plot.
        # Scalar peaks are always those of the full series.
        prof = r["profiler"]
        samples = prof.pop("samples")
        prof["observations"] = len(samples)
        step = max(1, len(samples) // 380)
        plot = []
        for i in range(0, len(samples), step):
            batch = samples[i:i + step]
            plot.append([round(batch[0]["ms"], 1)] + [
                round(max(x[key] for x in batch) / 1048576, 2) for key in
                ("ws_bytes", "private_bytes", "tree_ws_bytes", "tree_private_bytes")])
        r["plot"] = plot
        if r.get("gpu"):
            r["gpu"].pop("samples")
        r.pop("result_hashes")
    return dict(header=header, rows=rows)


def build(inputs, output):
    data = [load(p) for p in inputs]
    for key in ("validation", "model", "effort", "sha256", "utilities", "bash", "input_sha256",
                "task_sha256", "spec_sha256", "context", "counts"):
        if any(item["header"].get(key) != data[0]["header"].get(key) for item in data):
            raise ValueError("Different workloads or clients: " + key)
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    # No executable interpolation. The viewer uses the text of a JSON script.
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    if template.count("PROFILE_DATA") != 1:
        raise ValueError("Report template missing or ambiguous")
    with output.open("x", encoding="utf8", newline="\n") as f:
        f.write(template.replace("PROFILE_DATA", payload))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("files", type=Path, nargs="+")
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    build(args.files, args.output)
