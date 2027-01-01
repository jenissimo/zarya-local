# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya tools/trial.py at b1a127730908cace35785be8b000aea1527ba2e6.
"""Grade three text tasks through a real Blood + LuaJIT Zarya installation.

The only extension is a temporary, fixed read/write pair. No shell, executable
output, model-selected filename, inherited Lua module path or saved profile.
See docs/BENCH.md for sources and timing definitions.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


@dataclass(frozen=True)
class Task:
    source: str
    output: str
    read: str
    save: str
    data: bytes
    expected: dict | list
    prompt: str


_CASES = {
    "orders-v1": Task(
        "orders.json", "totals.json", "read_orders", "save_totals",
        json.dumps([
            ["blue", 3, 125, "paid"], ["fern", 1, 230, "paid"],
            ["fern", 2, 150, "cancelled"], ["red", 9, 250, "cancelled"],
            ["blue", 2, 40, "paid"], ["fern", 4, 30, "paid"],
        ]).encode(),
        {"blue": 455, "fern": 350},
        "Read orders.json. Each row contains item, quantity, unit price in cents, "
        "and status. Sum quantity times unit price per item for paid rows only. "
        "Omit items with no paid rows. Save totals.json as one JSON object mapping "
        "each item to integer cents. Then give a short final answer and stop.",
    ),
    "deps-v1": Task(
        "deps.json", "build.json", "read_deps", "save_build",
        json.dumps({
            "site": ["assets", "bundle"], "assets": ["fonts"], "bundle": ["parse", "lint"],
            "parse": ["schema"], "schema": [], "fonts": [], "lint": ["schema"], "docs": ["parse"],
        }).encode(),
        ["fonts", "assets", "schema", "lint", "parse", "bundle", "docs", "site"],
        "Read deps.json. Each key is a package, its value the prerequisites. Start with "
        "nothing built. Repeatedly build the alphabetically first unbuilt package whose "
        "prerequisites are all built. Reconsider all candidates after each single step. "
        "Save build.json as a JSON array of all package names in build order. "
        "Then give a short final answer and stop.",
    ),
    "logs-v1": Task(
        "events.log", "active.json", "read_events", "save_active",
        b"api OPEN\njobs OPEN\ndb OPEN\njobs ACK\napi ACK\ndb RESOLVE\n"
        b"cdn OPEN\ncdn ACK\napi RESOLVE\ndb OPEN\njobs RESOLVE\napi OPEN\napi ACK\n",
        {"api": "ack", "cdn": "ack", "db": "open"},
        "Read events.log in time order. Each line is a service name and an incident event. "
        "OPEN starts a new incident in state open, ACK sets state ack, RESOLVE closes it. "
        "A later OPEN starts fresh. Save active.json as one JSON object mapping only "
        "currently active services to their final lowercase state. "
        "Then give a short final answer and stop.",
    ),
}
TASKS = list(_CASES)


def _lua(task: Task) -> str:
    # The caller may select only a key from _CASES. None of the strings
    # interpolated into this Lua source comes from the model or server.
    return f"""
zarya.prompt(function()
  return "Use {task.read} to inspect the input and {task.save} to submit the result."
end)
zarya.tool {{
  name = "{task.read}", description = "Read {task.source} in the temporary project.",
  run = function() return zarya.read {{path = "{task.source}"}} end,
}}
zarya.tool {{
  name = "{task.save}", description = "Write the JSON string to {task.output}.",
  args = {{{{"content", "string", "A JSON value encoded as text, without Markdown."}}}},
  run = function(a)
    if type(a.content) ~= "string" or #a.content > 4096 then
      return {{bad = true, text = "Supply up to 4096 bytes of JSON."}}
    end
    return zarya.write {{path = "{task.output}", content = a.content}}
  end,
}}
"""


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def _grade(work: Path, task: Task) -> bool:
    source, output = work / task.source, work / task.output
    try:
        if any(p.is_symlink() or not p.is_file() or p.stat().st_size > 4096 for p in (source, output)):
            return False
        if source.read_bytes() != task.data:
            return False
        answer = json.loads(output.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        if answer != task.expected:
            return False
        # Python equality alone would accept floats or booleans for integers.
        return not isinstance(answer, dict) or all(type(v) is type(task.expected[k]) for k, v in answer.items())
    except (OSError, ValueError, RecursionError):
        return False


def _count(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _duration(value):
    return round(value, 6) if type(value) in (int, float) and 0 <= value <= 1e9 else None


def _summarize(events, code, elapsed, correct, task):
    # Only bounded numeric metrics and fixed fields leave this function.
    # Never include JSON lines, IDs, request arguments, paths or model output.
    turns, saved_at, after = [], None, None
    read_at = pending = finish = None
    calls = failures = 0
    malformed = rejected = ended = False
    for at, line in events:
        try:
            row = json.loads(line, object_pairs_hook=_unique)
            if not isinstance(row, dict) or not isinstance(row.get("type"), str):
                raise ValueError("Invalid event")
        except (ValueError, RecursionError):
            malformed = True
            continue
        if ended or row.get("inner"):
            malformed = True
        kind = row["type"]
        if kind == "inference":
            finish = None
            metrics = row.get("timings")
            if not isinstance(metrics, dict):
                metrics = {}
            step = {name: _count(row.get(name)) for name in
                    ("prompt_tokens", "completion_tokens", "cached_tokens", "new_input")}
            first, wall = _duration(row.get("first_delta_s")), _duration(row.get("wall_s"))
            latency = None
            if after is not None and first is not None and wall is not None:
                latency = _duration(at - after - wall + first)
            step.update(first_delta_s=first, wall_s=wall, post_tool=after is not None,
                        tool_to_delta_est_s=latency, error=row.get("error") is not None,
                        predicted_n=_count(metrics.get("predicted_n")),
                        predicted_ms=_duration(metrics.get("predicted_ms")))
            turns.append(step)
            after = None
        elif kind == "answer":
            finish = row.get("finish")
        elif kind == "call":
            calls += 1
            if pending is not None or row.get("name") not in (task.read, task.save):
                rejected = True
            pending = row.get("name")
        elif kind == "result":
            if pending is None:
                rejected = True
            if row.get("bad") is not False:
                failures += 1
            elif pending == task.read and read_at is None:
                read_at = len(turns)
            elif pending == task.save and read_at and len(turns) > read_at:
                saved_at = len(turns)
            pending, after = None, at
        elif kind == "end":
            ended = True
            if "trouble" not in row or row["trouble"] is not None:
                malformed = True
    normal = bool(code == 0 and not malformed and ended and finish == "stop" and after is None)
    sequence = bool(saved_at and not rejected and pending is None)
    totals = {}
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "new_input", "predicted_n", "predicted_ms"):
        values = [step[key] for step in turns]
        totals[key] = sum(values) if values and None not in values else None
    rate = None
    if totals["predicted_n"] is not None and turns and all(t["predicted_ms"] for t in turns):
        rate = round(1000 * totals["predicted_n"] / totals["predicted_ms"], 2)
    return dict(passed=correct and normal and sequence, correct=correct, normal_stop=normal,
                tool_sequence=sequence, calls=calls, tool_errors=failures, timeout=code is None,
                requests=len(turns), elapsed_s=round(elapsed, 3), decode_tps=rate, turns=turns,
                first_delta_s=turns[0]["first_delta_s"] if turns else None,
                post_tool_first_delta_s=[t["first_delta_s"] for t in turns if t["post_tool"]],
                **totals)


def _client(program, task, work, env, seconds):
    events = []

    def collect(stream):
        for line in stream:
            events.append((time.monotonic(), line))

    began = time.monotonic()
    grants = ["--protect"] if program.name != "zarya-posix" else ["--allow-write", task.output]
    cmd = [program, *grants, "--json", "--effort", "xhigh", "-p", task.prompt]
    with subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        reader = threading.Thread(target=collect, args=(proc.stdout,), daemon=True)
        reader.start()
        try:
            code = proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            code = None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            reader.join()
    return events, code, time.monotonic() - began


def run(prefix: Path, port: int, model: str, context: int, task: str, seconds: int, *, reference=False) -> dict:
    """Launch one xhigh attempt on the caller's already-running loopback server."""
    if (task not in _CASES or type(port) is not int or not 1 <= port <= 65535
            or type(context) is not int or not 1 <= context <= 2**31 - 1
            or type(seconds) is not int or not 1 <= seconds <= 3600
            or not isinstance(model, str) or not model or len(model) > 256 or not model.isprintable()):
        raise ValueError("Invalid benchmark configuration")
    case = _CASES[task]
    # Legacy CI supplies an explicit reference prefix. A missing standalone
    # binary must never silently redirect a normal benchmark to a Rust build.
    program = Path(prefix).resolve() / ("zarya.exe" if os.name == "nt" else "zarya" if reference else "zarya-posix")
    if not program.is_file():
        raise ValueError("Missing installed Zarya client")
    with tempfile.TemporaryDirectory(prefix="ze-bench-") as tmp:
        base = Path(tmp).resolve()
        work, home, lua = base / "work", base / "state", base / "lua"
        if os.pathsep in str(lua):
            raise ValueError("Invalid Lua extension path")
        for folder in (work, home, lua):
            folder.mkdir()
        (lua / "bench.lua").write_text(_lua(case), encoding="utf-8")
        (work / case.source).write_bytes(case.data)
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "LC_CTYPE", "PROGRAMDATA"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env.update(ZARYA_HOME=str(home), ZARYA_LUA=str(lua), ZARYA_CONTEXT=str(context),
                   ZARYA_URL=f"http://127.0.0.1:{port}/v1", ZARYA_MODEL=model,
                   HOME=str(home), USERPROFILE=str(home), TMP=tmp, TEMP=tmp, TMPDIR=tmp)
        events, code, elapsed = _client(program, case, work, env, seconds)
        result = _summarize(events, code, elapsed, _grade(work, case), case)
        return dict(task=task, mode="client", platform=sys.platform, effort="xhigh",
                    limit_s=seconds, context=context, **result)
