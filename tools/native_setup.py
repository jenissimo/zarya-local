# SPDX-License-Identifier: Apache-2.0
"""Offline Windows x64 source build and isolated scripted client smoke test."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
MARKER = b"zarya-blood-v1\n"
ANSWER = "Native Blood loopback ready."


def compiler_path(explicit=None):
    name = explicit or os.environ.get("ZARYA_BLOOD_COMPILER") or shutil.which("blood")
    if not name:
        raise ValueError("Set --compiler or ZARYA_BLOOD_COMPILER, or install blood on PATH.")
    path = Path(name).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("Blood compiler must be a regular file.")
    return path


def build_client(src, compiler, luajit_source, prefix, *, tests=False):
    """Build into a new prefix; never fetch inputs or overwrite an install.

    The helper is usable with an isolated source copy by windows_bundle.py.
    The Lua builder verifies the pinned crate and compiler environment itself.
    """
    src = Path(src).resolve(strict=True)
    compiler = compiler_path(compiler)
    source = Path(luajit_source).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("LuaJIT source archive must be a file.")
    prefix = Path(prefix).expanduser()
    if prefix.exists() or prefix.is_symlink():
        raise ValueError("Choose a new installation prefix; existing files are never overwritten.")
    prefix = prefix.resolve()
    with tempfile.TemporaryDirectory(prefix="zarya-native-build-") as temp:
        library = Path(temp) / "lua51.lib"
        base = [sys.executable, "-B", "-S"]
        subprocess.run([*base, str(src / "tools/build_luajit.py"), "--source", str(source),
                        "--output", str(library)], cwd=src, stdin=subprocess.DEVNULL, check=True)
        cmd = [*base, str(src / "tools/blood_chat.py"), "--agent", "--compiler", str(compiler),
               "--luajit", str(library), "--prefix", str(prefix)]
        if tests:
            cmd.append("--test")
        subprocess.run(cmd, cwd=src, stdin=subprocess.DEVNULL, check=True)
    if not (prefix / "zarya.exe").is_file() or (prefix / "native-blood.txt").read_bytes() != MARKER:
        raise ValueError("The native build did not produce its executable and exact marker.")
    return prefix


def smoke(prefix):
    """Exercise only the local model protocol; no model, external network or user files."""
    exe = Path(prefix).resolve(strict=True) / "zarya.exe"
    if not exe.is_file() or (exe.parent / "native-blood.txt").read_bytes() != MARKER:
        raise ValueError("Not a complete native Blood installation.")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/v1/chat/completions" or size < 1 or size > 1024 * 1024:
                    self.send_error(400)
                    return
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or body.get("stream") is not True:
                    self.send_error(400)
                    return
                requests.append(body)
                pieces = [
                    {"choices": [{"index": 0, "delta": {"content": ANSWER}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                ]
                data = b"".join(b"data: " + json.dumps(piece).encode("ascii") + b"\n\n" for piece in pieces) + b"data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ValueError, OSError):
                self.close_connection = True

    with tempfile.TemporaryDirectory(prefix="zarya-native-smoke-") as temp:
        root = Path(temp).resolve()
        work, home = root / "project", root / "home"
        work.mkdir()
        home.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith("ZARYA_") and
               key.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")}
        env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                   ZARYA_HOME=str(home), TEMP=temp, TMP=temp, TMPDIR=temp,
                   ZARYA_MODEL="smoke", ZARYA_CONTEXT="8192")
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                env["ZARYA_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
                result = subprocess.run([str(exe), "--chat", "-p", "-"], input=b"Say ready.",
                                        cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        timeout=30, check=False)
            finally:
                server.shutdown()
                thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("Loopback smoke server did not stop.")
        if result.returncode != 0 or result.stdout.decode("utf-8", errors="replace").strip() != ANSWER or len(requests) != 1:
            raise ValueError("Native client failed the isolated loopback smoke test: " +
                             result.stderr.decode("utf-8", errors="replace")[-1000:])
    print("PASS   native client scripted loopback (no model)", flush=True)
