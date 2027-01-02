# SPDX-License-Identifier: Apache-2.0
"""Exercise small client windows. Only the fixture paths and one fixed check are allowed."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


def loopback_endpoint(value):
    try:
        url = urlsplit(value)
        if (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1") and url.port
                and not (url.username is not None or url.query or url.fragment) and url.path == "/v1"):
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use an HTTP loopback endpoint with an explicit port and /v1 path")


def configure_endpoint(env, endpoint, model):
    if endpoint is not None:
        env["ZARYA_URL"] = loopback_endpoint(endpoint)
    if model is not None:
        env["ZARYA_MODEL"] = model


def cases():
    rows = "".join(f"K{n:04d} region-{n%7} value-{(n*197+13)%10007:04d}\n" for n in range(1200))
    yield "lookup", rows, "Copy the value field for K1187, including the value- prefix.", "value-3691"
    yield "filter", "red paid 12\nblue due 31\nred paid 8\nblue paid 9\n", (
        "Sum paid values only. Write one line per color, sorted alphabetically as color=total."), "blue=9\nred=20"
    yield "patch", "“First” part — second part\nnext — line\n", (
        "Replace only 'second part' by 'third part'. Preserve punctuation and both lines."), "“First” part — third part\nnext — line"
    yield "join", rows, "Copy the region fields of K0027 and K1008 in that order, separated by one space.", "region-6 region-0"


# The fixture is data. Even a model that submits code cannot execute it.
CHECK = """set -eu
test -s result.txt
test "$(wc -c < result.txt)" -lt 1000
echo '2 checks passed'
"""
LIMIT = """zarya.on("call", function(c)
  local a = c.args or {}
  if (c.name == "read" or c.name == "grep") and (a.path == "input.txt" or a.path == "result.txt") then return end
  if (c.name == "write" or c.name == "edit") and a.path == "result.txt" then return end
  if c.name == "bash" and a.command == "bash check.sh" then return end
  return "Fixture only. Use read or grep on input.txt or result.txt, write or edit result.txt, bash check.sh."
end)
"""


def run(args, case, window, keeper):
    name, source, task, expected = case
    with tempfile.TemporaryDirectory(prefix="zarya-window-") as root:
        folder = Path(root)
        home, work, overlay = (folder / n for n in ("home", "project", "policy"))
        for path in (home, work, overlay):
            path.mkdir()
        (work / "input.txt").write_bytes(source.encode())
        (work / "check.sh").write_bytes(CHECK.encode())
        (overlay / "fixture.lua").write_text(LIMIT, encoding="utf8")
        if not keeper:
            (overlay / "keeper.lua").write_text("return\n", encoding="utf8")
        env = {k: v for k,v in os.environ.items() if not k.startswith("ZARYA_") or
               k in ("ZARYA_URL", "ZARYA_MODEL", "ZARYA_BASH", "ZARYA_INSTALL", "ZARYA_RELEASE", "ZARYA_REQUIRE_SANDBOX")}
        env.update(ZARYA_HOME=str(home), ZARYA_CONTEXT=str(window),
                   ZARYA_LUA=os.pathsep.join([str(args.prefix / "lua"), str(overlay)]))
        configure_endpoint(env, args.endpoint, args.model)
        prompt = (f"Read input.txt. {task} Save only the answer in result.txt. "
                  "Use read or grep with an explicit path, write or edit result.txt, then run exactly bash check.sh "
                  "to check the output size. No other commands. Reply briefly and stop.")
        exe = args.prefix / ("zarya.exe" if os.name == "nt" else "zarya")
        before = time.monotonic()
        try:
            proc = subprocess.run([str(exe), "--protect", "--json", "--effort", "xhigh", "-p", prompt],
                                  cwd=work, env=env, capture_output=True, timeout=args.seconds)
            raw, status = proc.stdout, proc.returncode
            if status and proc.stderr:
                print(proc.stderr[-300:].decode("utf8", "replace"), file=sys.stderr)
        except subprocess.TimeoutExpired as exc:
            raw, status = exc.stdout or b"", "timeout"
        elapsed = round(time.monotonic() - before, 2)
        events = [json.loads(line) for line in raw.splitlines() if line.startswith(b"{") and line.endswith(b"}")]
        calls = [e for e in events if e["type"] == "call"]
        reads = Counter(json.dumps(e["args"], sort_keys=True) for e in calls if e["name"] == "read")
        folds = [e for e in events if e["type"] == "fold"]
        logs = [json.loads(line) for p in (home / "iterations").glob("*/events.jsonl") for line in p.read_bytes().splitlines()]
        final = next((e for e in reversed(logs) if e["event"] == "final"), {})
        target = work / "result.txt"
        correct = target.is_file() and target.read_bytes().replace(b"\r\n", b"\n").rstrip(b"\n") == expected.encode()
        return dict(case=name, context=window, keeper=keeper, status=status, correct=correct,
                    verified=final.get("verified", False), seconds=elapsed, calls=[c["name"] for c in calls],
                    folds=len(folds), fallback=sum(not f["notes"] for f in folds),
                    repeated_reads=sum(n-1 for n in reads.values()),
                    max_context=max((e["context"] for e in events if e["type"] == "answer"), default=0),
                    issue=next((e.get("trouble") for e in events if e["type"] == "end"), None))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--windows", nargs="+", type=int, default=[4096, 8192, 32768])
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--endpoint", type=loopback_endpoint, help="Loopback OpenAI-compatible /v1 endpoint")
    parser.add_argument("--model", help="Model ID to send to the endpoint")
    parser.add_argument("--case", choices=[c[0] for c in cases()])
    parser.add_argument("--keeper", choices=("on", "off", "both"), default="on")
    args = parser.parse_args()
    args.prefix = args.prefix.resolve(strict=True)
    if not (args.prefix / "lua" / "guard.lua").is_file():
        parser.error("Use the directory containing the installed client and its Lua tools.")
    for window in args.windows:
        for i, case in enumerate(cases()):
            if args.case and case[0] != args.case:
                continue
            for enabled in ([i%2 == 0, i%2 != 0] if args.keeper == "both" else [args.keeper == "on"]):
                print(json.dumps(run(args, case, window, enabled), ensure_ascii=True), flush=True)
