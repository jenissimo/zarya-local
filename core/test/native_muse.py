# SPDX-License-Identifier: Apache-2.0
"""Opt-in smoke test for a dedicated, idle Windows managed Muse installation.

This test loads real weights twice. Use only with exclusive access to the
installation. A shared client must not start during the test. No downloads,
external endpoint, shell tools, inherited user profile or performance claims.
"""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def snapshot(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest()
            for p in folder.rglob("*") if p.is_file()}


def events(raw):
    rows = [json.loads(line) for line in raw.splitlines()]
    check(rows and rows[-1] == {"type": "end", "trouble": None}, "incomplete task")
    check(any(r["type"] == "inference" and r["completion_tokens"] > 0 for r in rows),
          "missing inference events")
    answers = [r["text"].strip() for r in rows if r["type"] == "answer" and r["finish"] == "stop"]
    calls = [(r["name"], r["args"].get("path")) for r in rows if r["type"] == "call"]
    results = [r for r in rows if r["type"] == "result"]
    check(len(answers) == 1 and len(calls) == len(results) and all(r["bad"] is False for r in results),
          "unexpected answer, missing result or failed tool")
    return answers[0], calls


def idle(pid, *, closing=False):
    check(not os.path.lexists(pid), "server.pid exists, refusing to replace a server")
    # An absent PID file alone does not prove the listener is gone. Only
    # retry after our own shutdown, never on the initial exclusivity check.
    start = time.monotonic()
    attempts = 0
    while True:
        with socket.socket() as probe:
            probe.settimeout(6)
            code = probe.connect_ex(("127.0.0.1", 18089))
        if code in (errno.ECONNREFUSED, 10061):
            check(not os.path.lexists(pid), "a new server appeared during shutdown")
            return
        check(code == 0, f"could not verify loopback listener ({code})")
        age = time.monotonic() - start
        check(closing and age < 5, "engine port already in use")
        attempts += 1
        if attempts == 1 or attempts % 10 == 0:
            print(f"Listener still accepted a connection {age:.3f}s after exit", flush=True)
        time.sleep(0.05)


def trial(exe, install, release, folder):
    pid = install / "state/server.pid"
    home, work = folder / "profile", folder / "project"
    home.mkdir()
    work.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ZARYA_")}
    env.update(ZARYA_INSTALL=str(install), ZARYA_RELEASE=release, ZARYA_HOME=str(home), ZARYA_LANG="en")

    def run(*args):
        proc = subprocess.run([exe, *args], env=env, cwd=work, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=240)
        check(proc.returncode == 0, f"{args[0]} failed ({proc.returncode}): "
              + proc.stderr[-500:].decode("utf-8", errors="replace"))
        return proc.stdout

    def task(prompt, *flags):
        return events(run(*flags, "--effort", "xhigh", "--json", "-p", prompt))

    token = secrets.token_hex(6)
    source = f"Контрольная строка {token}\n".encode()
    (work / "sample.txt").write_bytes(source)
    run("--check-engine")
    idle(pid)
    owner = None
    try:
        raw = run("--read-only", "--effort", "xhigh", "--json", "-p",
                  "Read sample.txt using the read tool. Return only the 12-character identifier "
                  "written on the first line, with no punctuation.")
        owner = pid.read_bytes()
        check(owner.strip().isdigit(), "invalid managed PID")
        answer, calls = events(raw)
        check(answer == token and ("read", "sample.txt") in calls, "unexpected file answer")
        print("PASS managed startup and real read", flush=True)
        answer, calls = task("Repeat the exact identifier from your previous answer. No tools or other text.",
                             "--read-only", "-c")
        check(answer == token and not calls, "resume did not recover the previous answer without tools")
        check(pid.read_bytes() == owner, "server changed during resume")
        sessions = snapshot(home / "sessions")
        check(any(p.suffix == ".jsonl" for p in sessions), "missing public session")
        print("PASS session resume and server reuse", flush=True)
        _, calls = task("Read sample.txt. Create receipt.txt containing just its 12-character identifier "
                        "followed by one LF. Read back receipt.txt to verify. Do not run commands. Finish with OK.",
                        "--protect", "--allow-write", "receipt.txt")
        write = calls.index(("write", "receipt.txt"))
        check(("read", "sample.txt") in calls[:write] and ("read", "receipt.txt") in calls[write + 1:],
              "missing source read or verification")
        check(snapshot(home / "sessions") == sessions, "restricted task changed session history")
        check((work / "receipt.txt").read_bytes() == (token + "\n").encode()
              and (work / "sample.txt").read_bytes() == source, "unexpected project bytes")
        journal, = (home / "iterations").rglob("events.jsonl")
        rows = [json.loads(line) for line in journal.read_bytes().splitlines()]
        check(rows[0]["event"] == "session" and rows[-1]["event"] == "final"
              and rows[-1]["undo_outcome"] == "success" and rows[0]["undo_task"] == rows[-1]["undo_task"]
              and [r["event"] for r in rows if r.get("tool") == "write"] == ["before", "after"],
              "incomplete protection history")
        print("PASS protected assignment, readback and recovery history", flush=True)
    finally:
        if owner and owner.strip().isdigit() and pid.is_file() and pid.read_bytes() == owner:
            run("--stop")
    idle(pid, closing=True)
    before = snapshot(home)
    private = secrets.token_hex(6)
    answer = run("--private", "--effort", "xhigh", "-p",
                 f"Repeat exactly this identifier and nothing else. {private}")
    idle(pid, closing=True)
    check(answer.decode().strip() == private, "unexpected private answer")
    check(snapshot(home) == before, "private request changed client profile")
    print("PASS private answer, unchanged profile and managed shutdown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--install", type=Path, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--exclusive", action="store_true", required=True,
                        help="confirm no other clients use this managed installation")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("requires Windows")
    with tempfile.TemporaryDirectory(prefix="zarya-muse-") as temp:
        trial(args.exe.resolve(strict=True), args.install.resolve(strict=True), args.release, Path(temp))
