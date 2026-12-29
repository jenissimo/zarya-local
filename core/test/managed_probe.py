# SPDX-License-Identifier: Apache-2.0
"""Windows server lifecycle without model files, CUDA or a running service.

    python -B core/test/managed_probe.py PATH_TO_ZARYA_EXE

The client reads one temporary Lua definition. It launches this script, which
starts a separate HTTP worker, as a Python environment launcher would do.
"""
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import tempfile
import time


PYTHON = [sys._base_executable, "-I", "-S", "-B", "-u", "-X", "utf8", str(Path(__file__).resolve())]
WORD = 'с пробелом 🦊 и "кавычки" и хвост\\'


def serve(args, channel):
    with channel.makefile("rb") as source:
        size = int.from_bytes(source.read(4), "little")
        assert 0 < size <= 4096
        shared = source.read(size)

    # Record only protocol observations. The server never stores the prompt.
    def record(**data):
        with Path("observations").open("a", encoding="utf8") as log:
            print(json.dumps(data), file=log)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, payload, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            assert self.path == "/health"
            info = dict(model="muse-sm86", status="ok", loaded=True, zarya_backend="qengine",
                        vector="wrong" if args.mode == "invalid" else "muse-project",
                        pid=os.getpid(), launcher_pid=args.launcher, private_owner=args.private_owner,
                        max_context=32768, active=0)
            record(health=True)
            self.reply(json.dumps(info).encode(), "application/json")

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            record(model=data["model"], owner=data.get("zarya_owner"))
            choice = {"index": 0, "delta": {"content": "fixture-answer"}, "finish_reason": "stop"}
            line = json.dumps({"choices": [choice]})
            self.reply(f"data: {line}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")

    with HTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = socket.fromshare(shared)
        server.server_address = server.socket.getsockname()
        server.server_activate()
        server.timeout = 0.08
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if Path("finish.fixture").exists():
                record(clean_exit=True)
                return
            server.handle_request()
        raise TimeoutError("Fixture outlived the test")


def fixture():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=int, required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--word", required=True)
    parser.add_argument("--launcher", type=int)
    parser.add_argument("--launcher-pid-file")
    parser.add_argument("--private-owner", type=int)
    args = parser.parse_args()
    if args.launcher is None:
        if args.launcher_pid_file:
            Path(args.launcher_pid_file).write_text(str(os.getpid()), "ascii")
        print("fixture stdout", flush=True)
        print("fixture stderr", file=sys.stderr, flush=True)
    with socket.create_connection(("127.0.0.1", args.fixture), timeout=5) as channel:
        meta = dict(pid=os.getpid(), parent=os.getppid(), token=args.token, managed=bool(args.launcher_pid_file),
                    owner=args.private_owner, word=args.word, cwd=os.getcwd(),
                    inherited=os.environ["SYNTHETIC_SERVER_ONLY"], override=os.environ["OVERWRITE_ME"])
        channel.sendall(json.dumps(meta).encode() + b"\n")
        if args.launcher is None:
            worker = [*PYTHON, *sys.argv[1:], "--launcher", str(os.getpid())]
            subprocess.run(worker, stdin=subprocess.DEVNULL, check=True, timeout=30)
        else:
            assert args.launcher == os.getppid()
            serve(args, channel)


def reserve(stack):
    sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


def exercise(exe, mode):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="zarya manager "))).resolve()
        cwd, work, home, lua = (root / name for name in ("сервер с пробелами", "work", "home", "lua"))
        for folder in (cwd, work, home, lua):
            folder.mkdir()
        # Bind exclusively before launching the client. Health probes must
        # see no listener until the worker receives this very socket.
        bound, control = reserve(stack), reserve(stack)
        control.listen(2)
        control.settimeout(12)
        token = secrets.token_hex(24)
        launch = [*PYTHON, "--fixture", str(control.getsockname()[1]), "--token", token,
                  "--word", WORD, "--mode", mode]
        pid_file, log = root / "launcher.pid", root / "startup.log"
        quote = lambda s: json.dumps(str(s), ensure_ascii=False)
        # No PID-based stop target. Only the private client's own job can be
        # terminated. Released workers shut themselves down on a local file.
        (lua / "servers.lua").write_text(f"""
zarya.server {{
  managed = {quote("fixture" if mode == "detached" else "qengine")},
  address = "127.0.0.1:{bound.getsockname()[1]}/v1",
  models = {{ {{ id="muse-sm86", name="Fixture", context=32768 }} }},
  start = {{ program={quote(launch[0])}, args={{ {",".join(map(quote, launch[1:]))} }},
            cwd={quote(cwd)}, pid={quote(pid_file)}, log={quote(log)},
            env={{ OVERWRITE_ME="от запуска" }} }},
  stop = {{ pid={quote(pid_file)}, inside={quote(root / "no-executables")} }},
}}
""", encoding="utf8")
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "OS", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
            "PATH", "PATHEXT"}}
        env.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root), HOME=str(home), USERPROFILE=str(home),
                   ZARYA_HOME=str(home), ZARYA_LANG="en", ZARYA_LUA=str(lua),
                   SYNTHETIC_SERVER_ONLY="inherited 🦊", OVERWRITE_ME="old")
        command = [exe, "-m", "muse-sm86", "-p", "hello"]
        if mode == "private":
            command.insert(1, "--private")
        client = stack.enter_context(subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        owner = client.pid if mode == "private" else None

        def accept(parent):
            channel = stack.enter_context(control.accept()[0])
            channel.settimeout(5)
            with channel.makefile("rb") as stream:
                meta = json.loads(stream.readline(8192))
            assert meta["token"] == token and meta["parent"] == parent
            assert meta["managed"] == (mode != "detached") and meta["owner"] == owner
            assert meta["word"] == WORD and Path(meta["cwd"]).samefile(cwd)
            assert meta["inherited"] == "inherited 🦊" and meta["override"] == "от запуска"
            return channel, meta["pid"]

        try:
            launcher, launcher_pid = accept(client.pid)
            worker, worker_pid = accept(launcher_pid)
            assert launcher_pid != worker_pid
            shared = bound.share(worker_pid)
            worker.sendall(len(shared).to_bytes(4, "little") + shared)
            bound.close()
            out, err = client.communicate(timeout=15)
            assert client.returncode == (1 if mode == "invalid" else 0), (mode, out, err)
            survives = mode in ("public", "detached")
            if survives:
                assert not select.select([worker, launcher], [], [], 0.1)[0], "server stopped with client"
                (cwd / "finish.fixture").touch()
            for channel in (worker, launcher):
                try:
                    assert channel.recv(1) == b"", "unexpected fixture data"
                except ConnectionResetError:
                    pass  # Killing a job can reset the control socket.
            records = [json.loads(row) for row in (cwd / "observations").read_text("utf8").splitlines()]
            assert any(r.get("health") for r in records), records
            assert any(r.get("clean_exit") for r in records) == survives, records
            posted = [r for r in records if "model" in r]
            if mode == "invalid":
                assert not posted and not out and err.strip(), (posted, out, err)
            else:
                assert out.strip() == b"fixture-answer", (out, err)
                assert posted == [dict(model="muse-sm86", owner=owner)], posted
            if mode == "private":
                assert not log.exists() and not pid_file.exists()
                assert not list(home.rglob("*.jsonl"))
            else:
                assert int(pid_file.read_text("ascii")) == launcher_pid
                text = log.read_text("utf8")
                assert "fixture stdout" in text and "fixture stderr" in text
        finally:
            (cwd / "finish.fixture").touch(exist_ok=True)
            if client.poll() is None:
                try:
                    client.wait(2)
                except subprocess.TimeoutExpired:
                    client.kill()  # Only the Popen handle created by this test.
                    client.wait()
        print("PASS", mode, "launcher and worker", flush=True)


if __name__ == "__main__":
    if os.name != "nt" or sys.flags.optimize:
        sys.exit("Run this probe on Windows without -O")
    if sys.argv[1:2] == ["--fixture"]:
        fixture()
    elif len(sys.argv) == 2:
        binary = Path(sys.argv[1]).resolve(strict=True)
        for scenario in ("public", "private", "invalid", "detached"):
            exercise(binary, scenario)
    else:
        sys.exit(__doc__)
