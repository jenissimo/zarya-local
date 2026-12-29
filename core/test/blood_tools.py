"""Windows integration test for an installed Zarya client and its sibling blood-bin."""
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile

from console import serve


TOOLS = ("bfd", "bjq", "bgrep", "bsort", "bwc", "bsed", "bdiff")


def exercise(exe):
    tools = exe.parent / "blood-bin"
    for path in [exe, *(tools / (name + ".exe") for name in TOOLS)]:
        if not path.is_file():
            raise FileNotFoundError(path)

    with tempfile.TemporaryDirectory(prefix="zarya blood test ") as tmp:
        root = Path(tmp).resolve()
        work, home = root / "test project", root / "state"
        (work / "logs").mkdir(parents=True)
        (home / "iterations").mkdir(parents=True)
        marker = home / "iterations" / "private.txt"
        secret = secrets.token_hex(16)
        marker.write_text(secret, encoding="ascii")
        public = home / "public.txt"
        public.write_bytes(b"visible-marker\n")
        log = "logs/Заря test.log"
        fixtures = {
            log: "INFO 1\r\nERROR 42 Привет\r\nWARN 9\r\n",
            "logs/hidden.log": "ignored\n",
            "logs/.ignore": "hidden.log\r\n",
            "events.jsonl": '{"id":1,"name":"skip"}\r\n{"id":2,"name":"Заря 😺"}',
            "nums.txt": "10\n2\n2\n-3\n",
            "before.txt": "old\n",
            "after.txt": "new\n",
        }
        for name, data in fixtures.items():
            (work / name).write_bytes(data.encode("utf-8"))

        # Bare names exercise the client's own resolution for both execution paths.
        steps = [("paths", {"command": "type -P " + " ".join(TOOLS)}, 0, None)]
        cases = [
            (["bfd", "-t", "f", "-e", "log", ".", "logs"], 0, log),
            (["bjq", "-b", "-r", "select(.id == 2) | .name", "events.jsonl"], 0, "Заря 😺"),
            (["bgrep", "--no-config", "-n", "ERROR [0-9]+", log], 0, "2:ERROR 42 Привет"),
            (["bsort", "-nu", "nums.txt"], 0, "-3\n2\n10"),
            (["bwc", "-l", log], 0, "3 " + log),
            (["bsed", "-n", "s/ERROR/Found/p", log], 0, "Found 42 Привет"),
            (["bdiff", "-u", "--label", "a", "--label", "b", "before.txt", "after.txt"],
             1, "--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new"),
            (["bgrep", "--no-config", "NO_MATCH", log], 1, "(no output)"),
            (["bgrep", "--no-config", ".", public.as_posix()], 0, "visible-marker"),
            (["bgrep", "--no-config", ".", marker.as_posix()], 2, None),
        ]
        for mode in ("argv", "command"):
            for i, (args, status, expected) in enumerate(cases):
                call = {mode: args if mode == "argv" else shlex.join(args)}
                steps.append((f"{mode} {i+1} {args[0]}", call, status, expected))

        def answer(n, _body):
            if n > len(steps):
                return [("content", "Finished the local test.")]
            return [("tool", "bash", steps[n-1][1])]

        url, requests = serve(answer)
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("ZARYA_") or k.upper() == "ZARYA_BASH"}
        env.update(ZARYA_HOME=str(home), ZARYA_URL=url, ZARYA_WALL="1", ZARYA_REQUIRE_SANDBOX="1",
                   ZARYA_LANG="en", ZARYA_RISK_JUDGE="0", TEMP=tmp, TMP=tmp, TMPDIR=tmp, LC_ALL="C.UTF-8")
        proc = subprocess.run([str(exe), "--protect", "--json", "-p", "Inspect the test fixtures."],
                              env=env, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
        if secret.encode() in proc.stdout + proc.stderr or secret in json.dumps(requests):
            raise AssertionError("PSEC leaked the private marker")
        if proc.returncode:
            raise AssertionError(f"Zarya exited with {proc.returncode}: {proc.stderr[-1200:]!r}")
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        results = [e for e in events if e["type"] == "result"]
        journal, = (home / "iterations").glob("*/events.jsonl")
        records = [json.loads(line) for line in journal.read_bytes().splitlines()]
        if not any(r["event"] == "session" and r.get("psec") is True for r in records):
            raise AssertionError("PSEC inactive. Check Windows support and ZARYA_BASH")
        if len(results) != len(steps) or len(requests) != len(steps) + 1:
            raise AssertionError(f"Expected {len(steps)} tool results, got {len(results)}, "
                                 f"{len(requests)} requests. stderr={proc.stderr[-800:]!r}")
        failures = []
        for (label, _, code, expected), event in zip(steps, results):
            text = event["text"].rstrip("\n")
            suffix = f"Command exited with code {code}"
            ok = event["bad"] == bool(code) and (not code or text.endswith(suffix))
            if code:
                text = text.removesuffix(suffix).rstrip("\n")
            if label == "paths":
                # Git Bash reports e.g. /d/Program Files/.../blood-bin/bfd.
                paths = [re.sub(r"^/([A-Za-z])/", r"\1:/", s).removesuffix(".exe")
                         for s in text.splitlines()]
                ok = ok and list(map(Path, paths)) == [tools / name for name in TOOLS]
            elif expected is None:
                ok = ok and marker.name in text
            else:
                ok = ok and text.replace("\\", "/") == expected
            if not ok:
                failures.append(f"{label} expected exit={code} output={expected!r}, got {event!r}")
        if marker.read_text(encoding="ascii") != secret:
            failures.append("Private marker was changed")
        if failures:
            raise AssertionError("\n".join(failures) + f"\nstderr={proc.stderr[-800:]!r}")
        print(f"PASS PSEC, {len(TOOLS)} Blood tools via argv and Bash, {len(results)} calls")


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.name != "nt":
        sys.exit("Windows usage: python -B core/test/blood_tools.py PATH_TO_ZARYA_EXE")
    try:
        exercise(Path(sys.argv[1]).resolve())
    except (AssertionError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"FAIL blood_tools: {error}", file=sys.stderr)
        sys.exit(1)
