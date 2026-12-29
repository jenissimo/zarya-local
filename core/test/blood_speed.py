# SPDX-License-Identifier: Apache-2.0
"""Paired Windows client benchmark. Local model stub, real tool execution and recovery."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from console import serve


def fixtures(work, unique):
    (work / "src").mkdir()
    for i in range(1300):
        file = work / "src" / f"file_{i:04}.{'rs' if i % 24 == 0 else 'h'}"
        file.write_bytes((f"file {i} Привет " * 10).encode() if unique else b"")
    line = "        a short log line, no symbols " + "." * 55 + "\r\n"
    part = ("ERROR   registered an entry at 14:25\r\n" + line * 49).encode()
    (work / "test.log").write_bytes(part * 10500 + b"LAST_KEY ok\r\n")
    text = "".join(f"row {n:08} / 12345678\r\n" for n in range(34000))
    original = text.encode()
    swaps = [{"oldText": f"row {i * 1300:08}", "newText": f"new {i * 1300:08}"} for i in range(24)]
    expected = text
    for s in swaps:
        expected = expected.replace(s["oldText"], s["newText"])
    steps = [
        ("grep first 100", "grep", dict(path="test.log", pattern="ERROR", literal=True)),
        ("grep last", "grep", dict(path="test.log", pattern="LAST_KEY", literal=True)),
        ("grep regex", "grep", dict(path="test.log", pattern=r"ERR[O]R\s+registered")),
        ("read tail", "read", dict(path="test.log", offset=525000, limit=2)),
        ("find mask", "find", dict(path="src", pattern="*.rs")),
        ("read edit target", "read", dict(path="target.txt", offset=1, limit=30)),
        ("edit 24", "edit", dict(path="target.txt", edits=swaps)),
    ]
    return original, expected.encode(), steps, (work / "test.log").stat().st_size


def bench(exes, pairs, unique):
    samples = []
    signatures = None
    with tempfile.TemporaryDirectory(prefix="zarya time ") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        original, expected, steps, log_bytes = fixtures(work, unique)
        # A fixed output for both clients. Use a fresh connection and a clean
        # transcript on each run, never let a live model determine the workload.
        def answer(n, _):
            if n > len(steps):
                return [("content", "All done.")]
            _, name, args = steps[n - 1]
            return [("tool", name, args)]
        for pair in range(pairs + 1):
            for which in ([1, 0] if pair % 2 else [0, 1]):
                exe = exes[which]
                (work / "target.txt").write_bytes(original)
                home = root / f"history-{pair}-{which}"
                home.mkdir()
                url, requests = serve(answer)
                env = {k: v for k, v in os.environ.items()
                       if not k.upper().startswith("ZARYA_") or k.upper() == "ZARYA_BASH"}
                env.update(ZARYA_HOME=str(home), ZARYA_URL=url, ZARYA_WALL="1",
                           ZARYA_REQUIRE_SANDBOX="1", ZARYA_LANG="en", ZARYA_RISK_JUDGE="0",
                           TEMP=tmp, TMP=tmp, TMPDIR=tmp, LC_ALL="C.UTF-8")
                start = time.perf_counter()
                run = subprocess.run([exe, "--protect", "--json", "-p", "Inspect the test fixtures and update the rows."],
                                     env=env, cwd=work, capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
                elapsed = (time.perf_counter() - start) * 1000
                if run.returncode:
                    raise RuntimeError(f"{exe.name}: {run.returncode} {run.stderr[-600:]!r} {run.stdout[-450:]!r}")
                events = [json.loads(line) for line in run.stdout.splitlines()]
                results = [e for e in events if e["type"] == "result"]
                if len(results) != len(steps) or len(requests) != len(steps) + 1:
                    raise ValueError(f"Unexpected steps: {len(results)} results, {len(requests)} requests")
                for (name, *_), result in zip(steps, results):
                    if result["bad"]:
                        raise ValueError((name, result["text"][:250]))
                if (work / "target.txt").read_bytes() != expected:
                    raise ValueError("Wrong final file")
                journal, = (home / "iterations").glob("*/events.jsonl")
                if not any(e.get("event") == "session" and e.get("psec") is True
                           for e in map(json.loads, journal.read_bytes().splitlines())):
                    raise ValueError("Windows sandbox is inactive")
                current = [hashlib.sha256(e["text"].encode()).hexdigest() for e in results]
                if signatures is not None and current != signatures:
                    raise ValueError(("Mismatched output", [s[0] for s, x, y in zip(steps, current, signatures) if x != y]))
                signatures = current
                row = {"pair": pair, "exe": which, "wall": elapsed,
                       "tools": [1000 * e["seconds"] for e in results]}
                samples.append(row)
                print(json.dumps(row), flush=True)
    data = {"executables": [hashlib.sha256(exe.read_bytes()).hexdigest() for exe in exes],
            "step_sha256": signatures, "pairs": pairs, "log_bytes": log_bytes, "unique": unique}
    for key, f in [(s[0], lambda r, i=i: r["tools"][i]) for i, s in enumerate(steps)] + [
            ("sum", lambda r: sum(r["tools"])), ("wall", lambda r: r["wall"])]:
        data[key] = [statistics.median(f(r) for r in samples if r["pair"] and r["exe"] == i) for i in [0, 1]]
    print(json.dumps(data), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("executables", nargs=2, type=Path)
    cli.add_argument("--pairs", type=int, default=8)
    cli.add_argument("--unique", action="store_true", help="Write a different payload in each of the 1300 source files")
    args = cli.parse_args()
    if args.pairs < 1:
        cli.error("Expected at least one measured pair")
    bench([p.resolve(strict=True) for p in args.executables], args.pairs, args.unique)
