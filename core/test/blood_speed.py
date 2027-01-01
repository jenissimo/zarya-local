# SPDX-License-Identifier: Apache-2.0
"""Paired Windows client benchmark. Local model stub, real tool execution and recovery."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shlex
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


def commands(work, exes, variant):
    # Compare identical executables first. A second run can additionally
    # substitute the optional Blood tools, keeping the same output checks.
    bash = Path(os.environ["ZARYA_BASH"]).resolve(strict=True)
    git = bash.parents[1] / "usr" / "bin"
    data = "line-1\nline-2\nline-3\n".encode()
    (work / "numbers.txt").write_bytes(b"10\n2\n2\n-3\n")
    (work / "sample log.txt").write_text("hello\nERROR 12 Привет\n", encoding="utf8", newline="\n")
    steps = []
    for mode in ("argv", "command"):
        for name, args in [
            ("wc", ["-l", "target.txt"]),
            ("sort", ["-nu", "numbers.txt"]),
            ("grep", ["-n", "ERROR [0-9][0-9]*", "sample log.txt"]),
            ("sed", ["-n", "s/ERROR/Found/p", "sample log.txt"]),
        ]:
            calls = []
            for index in (0, 1):
                alt = index == 1 and variant == "blood"
                path = exes[index].parent / "blood-bin" / f"b{name}.exe" if alt else git / f"{name}.exe"
                actual = [path.resolve(strict=True).as_posix()]
                if alt and name == "grep":
                    actual.append("--no-config")
                actual.extend(args)
                calls.append({mode: actual if mode == "argv" else shlex.join(actual)})
            steps.append((f"{mode} {name}", "bash", calls))
    return data, data, steps, 0


def bench(exes, pairs, unique, utilities=None):
    samples = []
    signatures = None
    if utilities:
        expected_output = ["3 target.txt\n", "-3\n2\n10\n", "2:ERROR 12 Привет\n", "Found 12 Привет\n"]
        signatures = [hashlib.sha256(text.encode()).hexdigest() for text in expected_output] * 2
    failed = []
    with tempfile.TemporaryDirectory(prefix="zarya time ") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        original, expected, steps, log_bytes = commands(work, exes, utilities) if utilities else fixtures(work, unique)
        # A fixed output for both clients. Use a fresh connection and a clean
        # transcript on each run, never let a live model determine the workload.
        def answer(n, _, index):
            if n > len(steps):
                return [("content", "All done.")]
            _, name, args = steps[n - 1]
            return [("tool", name, args[index] if utilities else args)]
        for pair in range(pairs + 1):
            for which in ([1, 0] if pair % 2 else [0, 1]):
                exe = exes[which]
                (work / "target.txt").write_bytes(original)
                home = root / f"history-{pair}-{which}"
                home.mkdir()
                env = {k: v for k, v in os.environ.items()
                       if not k.upper().startswith("ZARYA_") or k.upper() == "ZARYA_BASH"}
                env.update(ZARYA_HOME=str(home), ZARYA_WALL="1",
                           ZARYA_REQUIRE_SANDBOX="1", ZARYA_LANG="en", ZARYA_RISK_JUDGE="0",
                           TEMP=tmp, TMP=tmp, TMPDIR=tmp, LC_ALL="C.UTF-8")
                with ExitStack() as cleanup:
                    url, requests = serve(lambda n, body, index=which: answer(n, body, index), cleanup=cleanup)
                    env["ZARYA_URL"] = url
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
                errors = []
                for (name, *_), result in zip(steps, results):
                    if result["bad"]:
                        errors.append((name, result["text"][:250]))
                if (work / "target.txt").read_bytes() != expected:
                    raise ValueError("Wrong final file")
                journal, = (home / "iterations").glob("*/events.jsonl")
                if not any(e.get("event") == "session" and e.get("psec") is True
                           for e in map(json.loads, journal.read_bytes().splitlines())):
                    raise ValueError("Windows sandbox is inactive")
                current = [hashlib.sha256(e["text"].encode()).hexdigest() for e in results]
                if signatures is not None:
                    mismatch = [s[0] for s, e, x, y in zip(steps, results, current, signatures)
                                if not e["bad"] and x != y]
                    if mismatch:
                        raise ValueError(("Mismatched output", mismatch))
                if errors:
                    failure = {"pair": pair, "exe": which, "errors": errors}
                    failed.append(failure)
                    print(json.dumps(failure), flush=True)
                    continue
                signatures = current
                row = {"pair": pair, "exe": which, "wall": elapsed,
                       "tools": [1000 * e["seconds"] for e in results]}
                samples.append(row)
                print(json.dumps(row), flush=True)
    data = {"executables": [hashlib.sha256(exe.read_bytes()).hexdigest() for exe in exes],
            "step_sha256": signatures, "pairs": pairs, "log_bytes": log_bytes, "unique": unique}
    if utilities:
        data["utilities"] = utilities
    excluded = {row["pair"] for row in failed}
    samples = [row for row in samples if row["pair"] not in excluded]
    data["complete_pairs"] = len(samples) // 2 - int(0 not in excluded)
    data["failed_runs"] = failed
    if not data["complete_pairs"]:
        print(json.dumps(data), flush=True)
        raise SystemExit(1)
    for key, f in [(s[0], lambda r, i=i: r["tools"][i]) for i, s in enumerate(steps)] + [
            ("sum", lambda r: sum(r["tools"])), ("wall", lambda r: r["wall"])]:
        data[key] = [statistics.median(f(r) for r in samples if r["pair"] and r["exe"] == i) for i in [0, 1]]
    print(json.dumps(data), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("executables", nargs=2, type=Path)
    cli.add_argument("--pairs", type=int, default=8)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--unique", action="store_true", help="Write a different payload in each of the 1300 source files")
    mode.add_argument("--utilities", choices=["same", "blood"],
                      help="Run four Git tools via argv and Bash. 'blood' substitutes the second client's packaged utilities.")
    args = cli.parse_args()
    if args.pairs < 1:
        cli.error("Expected at least one measured pair")
    if args.utilities and not os.environ.get("ZARYA_BASH"):
        cli.error("Set ZARYA_BASH to the absolute path of Git's bin/bash.exe")
    bench([p.resolve(strict=True) for p in args.executables], args.pairs, args.unique, args.utilities)
