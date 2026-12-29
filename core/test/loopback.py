# SPDX-License-Identifier: Apache-2.0
"""Exercise the full client's local HTTP transport without a model or CUDA.

    python -B core/test/loopback.py PATH_TO_ZARYA_EXE
"""
import errno
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time


def event(text, finish=None):
    choice = dict(index=0, delta={"content": text}, finish_reason=finish)
    return b"data: " + json.dumps({"choices": [choice]}, ensure_ascii=False).encode() + b"\r\n\r\n"


ANSWER = "Заря на связи 🦊"
BODY = event("Заря ") + event("на связи 🦊", "stop") + b"data: [DONE]\r\n\r\n"
# HTTP chunk boundaries force the UTF-8 splits even if TCP coalesces writes.
FIRST = BODY.index("З".encode()) + 1
LAST = BODY.index("🦊".encode()) + 2
PARTS = BODY[:FIRST], BODY[FIRST:LAST], BODY[LAST:]


def exercise(exe, host, mode):
    posts, probes, closed, errors = [], [], [], []

    class Server(HTTPServer):
        address_family = socket.AF_INET6 if host == "[::1]" else socket.AF_INET

        def handle_error(self, request, address):
            errors.append(sys.exc_info()[1])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 4

        def log_message(self, *_):
            pass

        def do_GET(self):
            # The client probes this endpoint before retrying a lost stream.
            probes.append(self.path)
            self.wfile.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{"data":[]}')
            self.close_connection = True

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append((self.path, request.get("stream")))
            self.send_response(200)
            self.send_header("Connection", "close")
            self.send_header("Content-Type", "text/event-stream")
            if mode == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            for index, part in enumerate(PARTS):
                if index:
                    time.sleep(0.02)
                if mode == "chunked":
                    end = b"0\r\n\r\n" if index == len(PARTS) - 1 else b""
                    self.wfile.write(b"%x\r\n" % len(part) + part + b"\r\n" + end)
                else:
                    self.wfile.write(part)
                if mode == "timeout" and len(posts) == 1:
                    # Leave an incomplete SSE line open. Only the client may end it.
                    start = time.monotonic()
                    try:
                        assert self.connection.recv(1) == b""
                    except ConnectionResetError:
                        pass
                    closed.append(time.monotonic() - start)
                    return

    bind = "::1" if host == "[::1]" else "127.0.0.1"
    try:
        server = Server((bind, 0), Handler)
    except OSError as exc:
        if bind == "::1" and exc.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
            print("SKIP IPv6", exc)
            return
        raise

    with server, tempfile.TemporaryDirectory(prefix="zarya loopback ") as tmp:
        root = Path(tmp).resolve()
        work, home, lua = root / "work", root / "home", root / "lua"
        for folder in (work, home, lua):
            folder.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "OS", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
            "PATH", "PATHEXT"}}
        env.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp, HOME=str(home), USERPROFILE=str(home),
                   ZARYA_HOME=str(home), ZARYA_LUA=str(lua), ZARYA_LANG="en", ZARYA_STREAM_TIMEOUT="1",
                   ZARYA_URL=f"http://{host}:{server.server_port}/v1")
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            client = subprocess.run([exe, "--private", "--chat", "-p", "Привет"], cwd=work, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        finally:
            server.shutdown()
            thread.join()
        assert not errors, errors
        assert client.returncode == 0 and client.stdout.strip() == ANSWER.encode(), (
            host, mode, client.returncode, client.stdout, client.stderr)
        assert posts == [("/v1/chat/completions", True)] * (2 if mode == "timeout" else 1), posts
        if mode == "timeout":
            assert len(closed) == 1 and 0.7 <= closed[0] < 4, closed
            assert "/v1/models" in probes, probes
        assert not list(root.rglob("*.jsonl"))
        print("PASS", host, mode, flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.flags.optimize:
        sys.exit(__doc__)
    binary = Path(sys.argv[1]).resolve(strict=True)
    for mode in ("parts", "chunked"):
        exercise(binary, "127.0.0.1", mode)
        exercise(binary, "localhost", mode)
        if socket.has_ipv6:
            exercise(binary, "[::1]", mode)
    exercise(binary, "127.0.0.1", "timeout")
