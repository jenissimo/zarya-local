# SPDX-License-Identifier: Apache-2.0
"""Compare two Windows clients on the same isolated 100k-event task.

Requires ZARYA_BASH, Windows process isolation and a shared Blood utility
directory. Default replay makes no model calls. --live uses a running
Glimmer endpoint on literal loopback. The output includes aggregate counts
and samples, never tool arguments, raw events or model responses.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from process_meter import Meter
from model_meter import summarize
from gpu_meter import GpuMeter

BLOOD_MARKER = b"zarya-blood-v1\n"
TASK = ("В рабочей папке events.jsonl со 100000 событиями. Посчитай по каждому service число событий со status >= 500. "
        "Используй локальный bjq через прямой argv инструмента bash. Получи JSON на stdout, не перенаправляй вывод в файл. "
        "Запиши summary.json отдельным инструментом write. В единственном JSON-объекте ключи — имена сервисов, значения — целые числа. "
        "Проверь файл инструментом read. Исходник не меняй, дополнительных файлов не создавай. Дай короткий итог.")
FILTER = "[.[] | select(.status >= 500) | .service] | sort | group_by(.) | map({(.[0]): length}) | add // {}"

SPEC = (
    "# Service incident report\n\n"
    "Read this specification before implementing the report. Count the rows in events.jsonl "
    "whose status is at least 500, grouped by service. For the count, use the trusted local "
    "bjq.exe through the bash tool's literal argv form. Pass the JSON result through stdout. "
    "Save it as summary.json using the write tool, then read the saved file to verify it. "
    "The output must be exactly one JSON object with service names as keys and integer counts. "
    "Keep both original files byte-for-byte unchanged and create no additional files.\n"
).encode()
SPEC_TASK = "Read SPEC.md and implement the service incident report it describes. Stop after verifying the output."


def replay_calls(utilities, reference):
    return [
        ("ls", {"path": "."}),
        ("read", {"path": "events.jsonl", "limit": 4}),
        ("grep", {"path": "events.jsonl", "pattern": '"status": 503', "literal": True, "limit": 100}),
        ("read", {"path": "events.jsonl", "offset": 99999, "limit": 2}),
        ("bash", {"argv": [str(utilities / "bjq.exe"), "-c", "-S", "-s", FILTER, "events.jsonl"]}),
        ("write", {"path": "summary.json", "content": json.dumps(reference, sort_keys=True) + "\n"}),
        ("read", {"path": "summary.json"}),
    ]


def fixtures():
    services = ("api", "billing", "editor", "search")
    reference, lines = Counter(), bytearray()
    for i in range(100000):
        service = services[(i * 7 + i // 11) % 4]
        failed = (i * 11 + i // 19) % 53 < i % 5 + 2
        reference[service] += int(failed)
        lines.extend((json.dumps(dict(id=i, service=service, status=503 if failed else 200)) + "\n").encode())
    return lines, dict(reference)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def regular(path):
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def summary_status(text, reference):
    """Classify a synthetic report without retaining any model-supplied keys or values."""
    def unique(items):
        if len(items) != len(dict(items)):
            raise ValueError("duplicate key")
        return dict(items)

    if not isinstance(text, str):
        return "missing"
    if len(text) >= 16384:
        return "oversize"
    try:
        data = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return "invalid-json"
    if not isinstance(data, dict):
        return "not-object"
    if data.keys() != reference.keys():
        return "wrong-keys"
    if not all(type(n) is int for n in data.values()):
        return "not-integer"
    return "ok" if data == reference else "wrong-counts"


def correct_summary(text, reference):
    return summary_status(text, reference) == "ok"


def project_path(path, project, expected):
    if not isinstance(path, str):
        return False
    path = path.strip().lstrip("@")
    # Both clients accept Git Bash drive paths on Windows.
    if len(path) >= 3 and path[0] == "/" and path[1].isascii() and path[1].isalpha() and path[2] == "/":
        path = path[1] + ":/" + path[3:]
    resolved = ntpath.normcase(ntpath.normpath(ntpath.join(str(project), path)))
    target = ntpath.normcase(ntpath.normpath(ntpath.join(str(project), expected)))
    return resolved == target


def invokes_bjq(args, utilities, project):
    # The specification asks for literal argv, not a shell command or pipeline.
    words = args.get("argv")
    if ("command" in args or not isinstance(words, list) or not words
            or not all(isinstance(w, str) for w in words)):
        return False
    program = words[0]
    trusted = (program.casefold() in ("bjq", "bjq.exe")
               or PureWindowsPath(program) == PureWindowsPath(utilities) / "bjq.exe")
    return trusted and any(project_path(word, project, "events.jsonl") for word in words[1:])


def tool_checks(events, project, utilities, reference, *, spec=False, diagnostics=None):
    # Result events have no call ID. A helper can run while its parent waits.
    pending = {}
    checks = dict(bjq=False, write=False, read_back=False)
    if spec:
        checks["spec_read"] = False

    def invalid():
        return {key: False for key in checks}

    for event in events:
        inner = event.get("inner") is True
        if event.get("type") == "call":
            if inner in pending:
                return invalid()
            pending[inner] = event
        elif event.get("type") == "result":
            call = pending.pop(inner, None)
            if call is None:
                return invalid()
            args = call.get("args")
            if (inner or not isinstance(args, dict) or event.get("bad") is not False
                    or event.get("running") is not None):
                continue
            name = call.get("name")
            if spec and name == "read" and event.get("exit") is None and project_path(args.get("path"), project, "SPEC.md"):
                checks["spec_read"] |= event.get("text") == SPEC.decode()
            if (name == "bash" and type(event.get("exit")) is int and event["exit"] == 0
                    and invokes_bjq(args, utilities, project)):
                status = summary_status(event.get("text"), reference)
                if diagnostics is not None:
                    diagnostics.setdefault("bjq", []).append(status)
                if (not spec or checks["spec_read"]) and status == "ok":
                    checks["bjq"] = True
            if (name in ("write", "edit") and event.get("exit") is None
                    and project_path(args.get("path"), project, "summary.json")):
                # Any later mutation invalidates an earlier write and read-back.
                status = summary_status(args.get("content"), reference) if name == "write" else "edit"
                if diagnostics is not None:
                    diagnostics["write"] = status
                    diagnostics.pop("read_back", None)
                checks["read_back"] = False
                checks["write"] = checks["bjq"] and status == "ok"
            if (name == "read" and event.get("exit") is None
                    and project_path(args.get("path"), project, "summary.json")):
                status = summary_status(event.get("text"), reference)
                if diagnostics is not None:
                    diagnostics["read_back"] = status
                if checks["write"] and status == "ok":
                    checks["read_back"] = True
    return checks if not pending else invalid()


def snapshot(project, original, reference, *, spec=False, diagnostics=None):
    source, output = project / "events.jsonl", project / "summary.json"
    status = "missing-or-unsafe"
    if regular(output):
        try:
            status = ("oversize" if output.stat().st_size >= 16384
                      else summary_status(output.read_text(encoding="utf-8"), reference))
        except (UnicodeError, OSError):
            status = "unreadable"
    if diagnostics is not None:
        diagnostics["file"] = status
    correct = status == "ok"
    guide = project / "SPEC.md"
    return dict(counts=correct, input_intact=regular(source) and source.stat().st_size == len(original)
                and source.read_bytes() == original,
                files=sorted(p.name for p in project.iterdir()) ==
                (["SPEC.md", "events.jsonl", "summary.json"] if spec else ["events.jsonl", "summary.json"]),
                **({"spec_intact": regular(guide) and guide.stat().st_size == len(SPEC) and guide.read_bytes() == SPEC}
                   if spec else {}))


def verify_session(home):
    records = list((home / "iterations").glob("*/events.jsonl"))
    return len(records) == 1 and any(
        e.get("event") == "session" and e.get("psec") is True
        for e in map(json.loads, records[0].read_bytes().splitlines()))


def native_blood(client):
    marker = client.parent / "native-blood.txt"
    if not marker.exists() and not marker.is_symlink():
        return False
    if not regular(marker) or marker.stat().st_size != len(BLOOD_MARKER) or marker.read_bytes() != BLOOD_MARKER:
        raise ValueError("Invalid native Blood installation marker")
    return True


def outer_completed(events):
    end = next((event for event in reversed(events)
                if event.get("type") == "end" and event.get("inner") is not True), None)
    return end is not None and "trouble" in end and end["trouble"] is None


def terminal_status(events, returncode):
    end = next((event for event in reversed(events) if event.get('type') == 'end' and event.get('inner') is not True), None)
    if end is None:
        return 'missing-end'
    trouble = end.get('trouble')
    if trouble is None:
        return 'ok' if returncode == 0 else 'nonzero-after-end'
    # Persist only fixed client diagnostics. Some end messages can include
    # data derived from a local path, command or model response.
    known = {
        'Invalid tool call batch.': 'invalid-tool-batch',
        'Project tool call limit reached.': 'tool-limit',
        'Cannot confirm background check completion.': 'background-check',
        'Cannot save the final recovery point. Check the project before proceeding.': 'final-recovery',
        'Cannot save the recovery point for the current project. Check the project before proceeding.': 'recheck-recovery',
        'Insufficient context for the final verification. Review the project.': 'verification-context',
        'Project context full.': 'context-full',
        'Project task exceeds the configured context.': 'context-full',
        'Project request exceeds the local server body limit.': 'request-size',
        'Local model request failed or returned an incomplete response.': 'incomplete-response',
        'Incomplete project response.': 'incomplete-response',
        'Expected a final response.': 'missing-answer',
    }
    status = known.get(trouble, 'other-error') if isinstance(trouble, str) else 'other-error'
    if status == 'incomplete-response':
        last = next((e for e in reversed(events) if e.get('type') == 'inference'
                     and e.get('inner') is not True), {})
        if last.get('finish') == 'length':
            return 'generation-limit'
        if last.get('error') == 'link':
            return 'inference-link'
        if last.get('error') == 'unread':
            kind = last.get('failure_kind')
            if isinstance(kind, str) and kind in {
                'server-error', 'missing-finish', 'incomplete-call', 'invalid-json',
                'invalid-arguments', 'invalid-call', 'invalid-event', 'invalid-finish',
                'event-limit', 'incomplete-stream', 'partial-draft', 'stream-limit',
                'repetition', 'thought-limit',
            }:
                return 'inference-' + kind
            return 'inference-unread'
    return status


def observe_output(pipe, output, began, seen):
    # Optional wall-clock trace. The receiver observes stdout, not the exact
    # instant the child emitted it, so scheduling can delay a sample.
    with pipe:
        for line in pipe:
            stamp = (time.perf_counter() - began) * 1000
            try:
                event = json.loads(line)
            except ValueError:
                pass
            else:
                if isinstance(event, dict) and event.get("type") == "result":
                    seen.append(stamp)
            output.write(line)


def run(args, index, pair, original, reference):
    exe = args.clients[index]
    script = replay_calls(args.utilities, reference)
    with tempfile.TemporaryDirectory(prefix="zarya profile ") as tmp, ExitStack() as resources:
        root = Path(tmp).resolve()
        home, project = root / "home", root / "work"
        home.mkdir()
        project.mkdir()
        (project / "events.jsonl").write_bytes(original)
        if args.spec:
            (project / "SPEC.md").write_bytes(SPEC)
        requests, arrival = [], []

        def answer(n, _):
            arrival.append(round((time.perf_counter() - start) * 1000, 3))
            if n <= len(script):
                return [("tool", *script[n - 1])]
            return [("content", "Готово.")]

        if args.live:
            address = args.live
        else:
            from console import serve
            address, requests = serve(answer, cleanup=resources)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ZARYA_")}
        env.update(ZARYA_URL=address, ZARYA_MODEL=args.model, ZARYA_HOME=str(home),
                   ZARYA_LANG="en", ZARYA_CONTEXT=str(args.context), ZARYA_REQUIRE_SANDBOX="1", ZARYA_WALL="1",
                   ZARYA_BASH=os.environ["ZARYA_BASH"], TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        env["PATH"] = str(args.utilities) + os.pathsep + env["PATH"]
        if args.shared_lua:
            env["ZARYA_LUA"] = str(args.shared_lua)
        if not args.live:
            env["ZARYA_RISK_JUDGE"] = "0"
        mode = ["--sandbox"] if args.blood[index] else []
        cmd = [str(exe), *mode, "--protect", "--effort", "xhigh", "--json", "-p", SPEC_TASK if args.spec else TASK]
        gpu = GpuMeter(pids=args.server_pid, device=args.device) if args.live and not args.counters_only else None
        if gpu:
            resources.callback(gpu.finish)
            gpu.sample()
        timed_out = False
        result_at = []
        observer = None
        first_output = None
        output = project / "summary.json"
        with (root / "stdout").open("wb") as out, (root / "stderr").open("wb") as err:
            start_ns = time.time_ns()
            start = time.perf_counter()
            destination = subprocess.PIPE if args.event_clock else out
            with subprocess.Popen(cmd, cwd=project, env=env, stdout=destination, stderr=err,
                                  stdin=subprocess.DEVNULL) as proc:
                spawned = (time.perf_counter() - start) * 1000
                if args.event_clock:
                    observer = threading.Thread(target=observe_output, args=(proc.stdout, out, start, result_at),
                                                daemon=True)
                    observer.start()
                meter = Meter(proc)
                next_gpu = start + .2
                if args.counters_only:
                    try:
                        proc.wait(timeout=args.timeout)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        proc.kill()
                        proc.wait()
                while not args.counters_only and proc.poll() is None:
                    now = time.perf_counter()
                    if now - start > args.timeout:
                        timed_out = True
                        proc.kill()
                        proc.wait()
                        break
                    meter.sample()
                    if first_output is None and regular(output):
                        try:
                            if output.stat().st_size:
                                first_output = round((time.perf_counter() - start) * 1000, 3)
                        except FileNotFoundError:
                            pass
                    if gpu and now >= next_gpu:
                        gpu.sample()
                        next_gpu = now + .2
                    try:
                        proc.wait(timeout=max(.001, .020 - (time.perf_counter() - now)))
                    except subprocess.TimeoutExpired:
                        pass
                elapsed = (time.perf_counter() - start) * 1000
                resource = meter.finish()
            if observer is not None:
                observer.join(timeout=5)
                if observer.is_alive():
                    raise RuntimeError("Benchmark stdout remains open after client exit")
        device = gpu.finish() if gpu else None
        events, valid = [], True
        for line in (root / "stdout").read_bytes().splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                valid = False
        results = [e for e in events if e["type"] == "result"]
        calls = [e for e in events if e["type"] == "call"]
        diagnostics = {}
        checks = snapshot(project, original, reference, spec=args.spec, diagnostics=diagnostics)
        checks.update(exit=proc.returncode == 0, psec=verify_session(home), jsonl=valid,
                      completed=outer_completed(events),
                      **tool_checks(events, project, args.utilities, reference, spec=args.spec, diagnostics=diagnostics))
        trace = summarize(events)
        result_hashes = []
        if not args.live:
            names = [e["name"] for e in calls]
            checks["script"] = (len(requests) == len(script) + 1 + trace["reminders"]
                                and len(results) == len(script)
                                and all(not r["bad"] for r in results)
                                and names == [x[0] for x in script])
            if checks["script"]:
                for name, result in zip(names, results, strict=True):
                    data = result["text"].encode()
                    if name == "bash":
                        checks["bjq_counts"] = correct_summary(result["text"], reference)
                        data = data.strip()
                    elif name == "write" and checks["counts"]:
                        # Compare what was written, not the client's acknowledgement.
                        data = output.read_bytes()
                    result_hashes.append(digest(data))
        # Compare the whole initial request while ignoring only the randomized
        # temporary directory. Do not retain the prompt or the work path.
        request_hash = None
        if requests:
            canonical = json.dumps(requests[0], ensure_ascii=False, sort_keys=True)
            for path in (str(root), root.as_posix()):
                canonical = canonical.replace(json.dumps(path, ensure_ascii=False)[1:-1], "<TMP>")
            request_hash = digest(canonical.encode())
        result_to_request_ms = None
        if args.event_clock and checks.get("script") and len(result_at) == len(script):
            gaps = [request - result for request, result in zip(arrival[1:len(script)+1], result_at, strict=True)]
            result_to_request_ms = [round(gap, 3) if gap >= 0 else None for gap in gaps]
        if args.counters_only:
            for field in ("peak_threads", "peak_handles", "peak_tree_ws_bytes", "peak_tree_private_bytes",
                          "sampled_peak_private_bytes", "children_seen", "children_final_cpu",
                          "child_cpu_user_ms", "child_cpu_kernel_ms"):
                resource[field] = None
        modified = None
        if regular(output):
            candidate = (output.stat().st_mtime_ns - start_ns) / 1e6
            if 0 < candidate <= elapsed:
                modified = round(candidate, 3)
        return dict(pair=pair, client=index, ok=all(checks.values()), timeout=timed_out, checks=checks,
                    summary_status=diagnostics, first_output_ms=first_output, modified_ms=modified,
                    wall_ms=round(elapsed, 3), spawned_ms=round(spawned, 3), returncode=proc.returncode,
                    profiler=resource, gpu=device, metrics=trace, arrivals_ms=arrival, request_sha256=request_hash,
                    result_to_request_ms=result_to_request_ms, terminal_status=terminal_status(events, proc.returncode),
                    stdout_bytes=(root / "stdout").stat().st_size, stderr_bytes=(root / "stderr").stat().st_size,
                    state_bytes=sum(p.stat().st_size for p in home.rglob("*") if regular(p)),
                    result_hashes=result_hashes)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("clients", nargs=2, type=Path)
    cli.add_argument("--utilities", type=Path, required=True)
    cli.add_argument("--shared-lua", type=Path, help="Load one trusted Lua resource tree in both clients")
    cli.add_argument("--output", type=Path, required=True, help="New JSONL file")
    cli.add_argument("--pairs", type=int, default=4)
    cli.add_argument("--counters-only", action="store_true",
                     help="No sampling during execution. Collect the client's OS counters after exit.")
    cli.add_argument("--event-clock", action="store_true",
                     help="Measure result-observation to next fixture-request gaps using a stdout pipe")
    cli.add_argument("--timeout", type=int, default=240, help="Seconds per attempt")
    cli.add_argument("--model", default="muse-sm86")
    cli.add_argument("--context", type=int, default=8192)
    cli.add_argument("--spec", action="store_true", help="Run the checked SPEC.md fixture with the live model")
    cli.add_argument("--live", help="http://127.0.0.1:PORT/v1")
    cli.add_argument("--server-pid", type=int, action="append", default=[])
    cli.add_argument("--device", type=int, default=0)
    args = cli.parse_args()
    if args.pairs < 1 or args.timeout < 1 or not os.environ.get("ZARYA_BASH"):
        cli.error("Specify ZARYA_BASH, at least one pair and a positive timeout")
    if args.event_clock and args.live:
        cli.error("--event-clock requires the local replay fixture")
    if args.spec and not args.live:
        cli.error("--spec requires --live")
    if args.context < 4096:
        cli.error("Choose a context of at least 4096")
    if args.live:
        address = urlsplit(args.live)
        if (address.scheme != "http" or address.hostname not in ("127.0.0.1", "::1") or not address.port
                or address.path != "/v1" or address.query or address.fragment or address.username is not None):
            cli.error("Use the local server's explicit HTTP loopback /v1 endpoint")
    args.clients = [p.resolve(strict=True) for p in args.clients]
    try:
        args.blood = [native_blood(client) for client in args.clients]
    except ValueError as exc:
        cli.error(str(exc))
    args.utilities = args.utilities.resolve(strict=True)
    if args.shared_lua:
        args.shared_lua = args.shared_lua.resolve(strict=True)
        if not (args.shared_lua / "keeper.lua").is_file() or ";" in str(args.shared_lua):
            cli.error("Expected a single trusted Lua distribution directory")
    original, reference = fixtures()
    utility = args.utilities / "bjq.exe"
    if not regular(utility):
        cli.error("Expected a trusted local bjq.exe in --utilities")
    hashes = {utility.name: digest(utility.read_bytes())}
    metadata = dict(validation="ordered-argv-v1", live=bool(args.live), model=args.model, effort="xhigh",
                    context=args.context, pairs=args.pairs,
                    spec_sha256=digest(SPEC) if args.spec else None,
                    counters_only=args.counters_only, event_clock=args.event_clock,
                    sample_ms=None if args.counters_only else 20,
                    shared_lua=bool(args.shared_lua), native_blood=args.blood,
                    sha256=[digest(p.read_bytes()) for p in args.clients],
                    client_bytes=[p.stat().st_size for p in args.clients], utilities=hashes,
                    bash=digest(Path(os.environ["ZARYA_BASH"]).read_bytes()),
                    input_sha256=digest(original), task_sha256=digest((SPEC_TASK if args.spec else TASK).encode()), counts=reference)
    signature = initial_request = None
    failed = 0
    with args.output.open("x", encoding="utf8", newline="\n") as file:
        print(json.dumps(metadata), file=file, flush=True)
        for pair in range(args.pairs + 1):
            for index in ([1, 0] if pair % 2 else [0, 1]):
                row = run(args, index, pair, original, reference)
                if row["ok"] and not args.live:
                    if signature is None:
                        signature = row["result_hashes"]
                    row["checks"]["outputs"] = signature == row["result_hashes"]
                    if args.shared_lua:
                        if initial_request is None:
                            initial_request = row["request_sha256"]
                        row["checks"]["initial_request"] = row["request_sha256"] == initial_request
                    row["ok"] = all(row["checks"].values())
                failed += int(not row["ok"])
                print(json.dumps(row), file=file, flush=True)
                print(pair, index, row["ok"], round(row["wall_ms"]), row["metrics"]["tool_calls"],
                      [k for k, v in row["checks"].items() if not v], flush=True)
                if not row["checks"]["psec"]:
                    sys.exit("Cannot verify Windows process isolation")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
