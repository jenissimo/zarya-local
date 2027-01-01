# SPDX-License-Identifier: Apache-2.0
"""Test managed startup in a disposable Windows venv, without CUDA or a model.

    python -B core/test/native_engine.py path/to/zarya.exe
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import venv


def running(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: no such PID
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 258
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def fixture():
    """The temporary venv runs this copy as tools/zarya_glimmer.py."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--managed", action="store_true", required=True)
    for key in ("model", "vector", "meta", "launcher-pid-file"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--private-owner", type=int)
    args = parser.parse_args()
    cwd = Path(__file__).resolve().parents[1]
    install = cwd.parents[2]
    launcher = os.getppid()  # Windows CPython venv redirector.
    assert Path.cwd() == cwd and Path(sys.prefix) == install / "python"
    assert args.model == install / "models/packed-int4"
    assert args.vector == install / "models/vectors/muse-project.gguf"
    assert args.meta == cwd.parent / "muse-project.json"
    assert args.launcher_pid_file == install / "state/server.pid"
    assert sys.flags.dont_write_bytecode and sys.flags.utf8_mode and sys.flags.no_user_site
    assert os.getenv("HF_HUB_OFFLINE") == "1" and not os.getenv("PYTHONPATH")

    def record(**data):
        with Path("observations").open("a", encoding="ascii") as f:
            print(json.dumps(data), file=f)

    info = dict(zarya_backend="qengine", status="ok", loaded=True, active=0, model="muse-sm86",
                vector="muse-project", max_context=32768, pid=os.getpid(),
                launcher_pid=launcher, private_owner=args.private_owner)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, kind, data):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            assert self.path == "/health"
            changed = Path("override.json")
            health = info | (json.loads(changed.read_bytes()) if changed.exists() else {})
            self.reply("application/json", json.dumps(health).encode())

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            keys = ("model", "reasoning_effort", "temperature", "top_k", "top_p", "steering",
                    "max_tokens", "zarya_owner")
            # Windows denies a write handle while the client holds its lease.
            leased = False
            try:
                with args.launcher_pid_file.with_suffix(".lock").open("r+b"):
                    pass
            except PermissionError:
                leased = True
            record(post={k: data[k] for k in keys if k in data}, tools=bool(data.get("tools")),
                   messages=len(data["messages"]), pid=os.getpid(), leased=leased)
            if args.private_owner is None:
                assert "zarya_owner" not in data
            else:
                assert data["zarya_owner"] == args.private_owner
            choice = {"index": 0, "delta": {"content": "fixture-answer"}, "finish_reason": "stop"}
            event = json.dumps({"choices": [choice]})
            self.reply("text/event-stream", f"data: {event}\n\ndata: [DONE]\n\n".encode())

    # A test can always release its resident server by file, even when --stop fails.
    # The fixture deliberately does not kill itself on private owner exit. That
    # exercises the client's Windows Job Object independent of QEngine's watcher.
    with HTTPServer(("127.0.0.1", args.port), Handler, bind_and_activate=False) as server:
        server.server_bind()
        tmp = args.launcher_pid_file.with_suffix(".tmp")
        tmp.write_text(str(launcher), "ascii")
        tmp.replace(args.launcher_pid_file)
        record(start=info)
        server.server_activate()
        server.timeout = 0.05
        deadline = time.monotonic() + 60
        while not Path("finish.fixture").exists() and time.monotonic() < deadline:
            server.handle_request()


def wait_for(condition):
    limit = time.monotonic() + 12
    while not condition():
        if time.monotonic() >= limit:
            raise TimeoutError("Timed out waiting for the local fixture")
        time.sleep(0.03)


class Managed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="zarya managed ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.home = self.root / "home"
        self.work.mkdir()
        self.home.mkdir()
        self.install = self.root / "движок с пробелами"
        release = self.install / "releases/local"
        self.engine = release / "engine"
        self.pid = self.install / "state/server.pid"
        self.pause = self.install / "PAUSE"
        self.override = self.engine / "override.json"
        self.log = self.engine / "observations"
        for path in (self.engine / "build/qglimmer.dll", release / "muse-project.json",
                     self.install / "models/packed-int4/tokenizer.json",
                     self.install / "models/packed-int4-assistant/model.safetensors",
                     self.install / "models/vectors/muse-project.gguf"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        # The installer can deduplicate read-only draft weights.
        os.link(self.install / "models/packed-int4-assistant/model.safetensors", self.root / "shared.safetensors")
        (self.engine / "tools").mkdir()
        shutil.copyfile(__file__, self.engine / "tools/zarya_glimmer.py")
        venv.EnvBuilder(symlinks=False, with_pip=False).create(self.install / "python")
        self.addCleanup(self.finish)
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            self.port = candidate.getsockname()[1]
        self.env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "OS", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
            "PATH", "PATHEXT"}}
        self.env.update(TEMP=tmp.name, TMP=tmp.name, TMPDIR=tmp.name, HOME=str(self.home),
                        USERPROFILE=str(self.home), ZARYA_HOME=str(self.home),
                        ZARYA_INSTALL=str(self.install), ZARYA_ENGINE_PORT=str(self.port),
                        PYTHONPATH=str(self.work), HF_HUB_OFFLINE="0")

    def records(self, key):
        if not self.log.exists():
            return []
        return [r for r in map(json.loads, self.log.read_bytes().splitlines()) if key in r]

    def starts(self):
        return [r["start"] for r in self.records("start")]

    def finish(self):
        (self.engine / "finish.fixture").touch()
        for info in self.starts():
            self.gone(info)

    def gone(self, info):
        wait_for(lambda: not running(info["pid"]) and not running(info["launcher_pid"]))

    def client(self, *args, stdin="", code=0, diagnostic=None, **env):
        with subprocess.Popen([self.exe, *args], cwd=self.work, env=self.env | env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            try:
                out, err = p.communicate(stdin.encode(), timeout=18)
            except subprocess.TimeoutExpired:
                p.kill()
                raise
        self.assertEqual(p.returncode, code, (args, out, err, self.starts()))
        if code:
            self.assertTrue(err.strip())
            if diagnostic:
                self.assertIn(diagnostic, err)
                self.assertNotIn(str(self.install).encode(), err)
        elif "-p" in args:
            self.assertEqual(out.strip(), b"fixture-answer", err)
        return p.pid

    def test_workers_join_one_managed_server_with_one_lease_per_request(self):
        tasks = []
        for name in ("one", "two"):
            (self.work / name).write_bytes(b"input\n")
            tasks.append(dict(task="review " + name, files=[name], write=[name]))
        p = subprocess.run([self.exe, "--workers"], cwd=self.work, env=self.env,
                           input=json.dumps(dict(tasks=tasks, parallel=2)).encode(),
                           capture_output=True, timeout=24)
        self.assertEqual(p.returncode, 0, (p.stderr, self.starts()))
        data = json.loads(p.stdout)
        self.assertEqual([r["report"] for r in data["workers"]], ["fixture-answer"] * 2)
        self.assertEqual(set(data["view"]["files"]), {"one", "two"})
        first, = self.starts()
        calls = self.records("post")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call["pid"], first["pid"])
            self.assertTrue(call["leased"])
            self.assertTrue(call["tools"])
            self.assertEqual(call["messages"], 2)
            self.assertEqual(call["post"]["reasoning_effort"], "xhigh")
        self.assertFalse((self.home / "sessions").exists())
        self.client("--stop")
        self.gone(first)

    def test_reuse_defaults_context_and_stop(self):
        self.client("-m", "glimmer", "-p", "first")
        first, = self.starts()
        self.assertIsNone(first["private_owner"])
        self.assertNotEqual(first["launcher_pid"], first["pid"])
        self.assertEqual(int(self.pid.read_bytes()), first["launcher_pid"])
        self.override.write_text('{"status":"degraded"}', "ascii")
        self.client("-m", "muse", "--effort", "low", "-p", "second", ZARYA_CONTEXT="16384",
                    ZARYA_RELEASE="local")
        self.assertEqual(self.starts(), [first])
        one, two = self.records("post")
        for row, effort, context in ((one, "xhigh", 32768), (two, "low", 16384)):
            self.assertEqual(row["pid"], first["pid"])
            self.assertTrue(row["leased"])
            self.assertTrue(row["tools"])
            data = row["post"]
            self.assertTrue(0 < data.pop("max_tokens") < context)
            self.assertEqual(data, dict(model="muse-sm86", reasoning_effort=effort, temperature=1,
                                        top_k=64, top_p=0.95, steering=False))
        self.client("--stop")
        self.gone(first)
        self.assertFalse(self.pid.exists())
        self.client("--unload")

    def test_two_clients_share_one_cold_launch_and_independent_leases(self):
        rendezvous = threading.Barrier(2)

        def send(task):
            rendezvous.wait(timeout=5)
            return self.client("--no-session", "-p", task)

        with ThreadPoolExecutor(max_workers=2) as pair:
            owners = list(pair.map(send, ["alpha", "beta"]))
        self.assertNotEqual(*owners)
        started, = self.starts()
        self.assertEqual([r["pid"] for r in self.records("post")], [started["pid"]] * 2)
        # A reader such as the hybrid client prevents replacement or stop,
        # while still allowing new requests from other project clients.
        with self.pid.with_suffix(".lock").open("rb"):
            self.client("--no-session", "-p", "while another client reads")
            self.client("--stop", code=1)
            self.assertTrue(running(started["pid"]))
        self.client("--stop")
        self.gone(started)

    def test_malformed_health_aborts_only_the_new_launch(self):
        self.override.write_text('{"vector":"wrong"}', "ascii")
        self.client("--no-session", "-p", "never delivered", code=1)
        started, = self.starts()
        self.gone(started)
        self.assertFalse(self.pid.exists())
        self.assertEqual(self.records("post"), [])

    def test_foreign_listener_and_busy_or_inconsistent_health(self):
        self.client("-p", "first")
        info, = self.starts()
        self.pid.write_text("0", "ascii")
        self.client("--stop", code=1)
        self.pid.write_text(str(info["launcher_pid"]), "ascii")
        # The venv launcher is a real live process with the right executable,
        # but the socket belongs to its child.
        for change in ({"pid": info["launcher_pid"]}, {"vector": "wrong"}, {"private_owner": 1},
                       {"loaded": False}, {"active": 1}):
            with self.subTest(change=change):
                self.override.write_text(json.dumps(change), "ascii")
                self.client("--stop", code=1)
                if "active" not in change:
                    self.client("-p", "must not be posted", code=1)
                self.assertTrue(running(info["pid"]))
        self.override.unlink()
        self.assertEqual(len(self.records("post")), 1)
        self.assertEqual(self.starts(), [info])

        # Replay a correct health document on a different socket. The client
        # must verify the actual port owner before sending a task or stopping.
        class Other(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                data = json.dumps(info).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                self.server.posted = True
                self.send_error(403)

        with HTTPServer(("127.0.0.1", 0), Other) as other:
            other.posted = False
            thread = threading.Thread(target=other.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                for args in (("--stop",), ("-p", "never forward this")):
                    self.client(*args, code=1, ZARYA_ENGINE_PORT=str(other.server_port))
                self.assertFalse(other.posted)
                self.assertTrue(running(info["pid"]))
            finally:
                other.shutdown()
                thread.join()

    def test_private_replaces_idle_project_and_leaves_no_history(self):
        self.client("--no-session", "-p", "project")
        public, = self.starts()
        self.client("--interactive", stdin="/private\n/back\n/exit\n")
        self.assertTrue(running(public["pid"]))
        self.pause.touch()
        self.client("--private", "-p", "must stay local", code=1)
        self.assertTrue(running(public["pid"]))
        self.pause.unlink()
        owner = self.client("--private", stdin="one\ntwo\n/exit\n")
        _, private = self.starts()
        self.assertFalse(running(private["pid"]), "private listener outlived the client")
        self.gone(public)
        self.gone(private)
        self.assertEqual(private["private_owner"], owner)
        _, one, two = self.records("post")
        for row in (one, two):
            self.assertEqual(row["pid"], private["pid"])
            self.assertEqual(row["post"]["zarya_owner"], owner)
            self.assertFalse(row["tools"])
        self.assertEqual(two["messages"], one["messages"] + 2)
        self.assertFalse(self.pid.exists())
        self.assertFalse(list(self.home.rglob("*.jsonl")))

    def test_private_process_follows_abrupt_client_exit(self):
        with subprocess.Popen([self.exe, "--private"], cwd=self.work, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            try:
                p.stdin.write(b"secret\n")
                p.stdin.flush()
                wait_for(lambda: p.poll() is not None or self.records("post"))
                self.assertIsNone(p.poll())
                private, = self.starts()
                self.assertEqual(private["private_owner"], p.pid)
                self.client("--stop", code=1)
                self.assertTrue(running(private["pid"]))
            finally:
                p.kill()
                p.communicate(timeout=5)
        self.gone(private)

    def test_paused_or_invalid_install_does_not_launch(self):
        self.client("--check-engine")
        self.client("--check-engine", code=1, ZARYA_INSTALL=str(self.work),
                    diagnostic=b"separate from the QEngine installation")
        self.assertFalse(self.pid.parent.exists())
        alias = self.root / "linked-script.py"
        os.link(self.engine / "tools/zarya_glimmer.py", alias)
        self.client("--check-engine", code=1, diagnostic=b"Cannot verify QEngine file zarya_glimmer.py")
        alias.unlink()
        self.pause.touch()
        self.client("-p", "paused", code=1)
        self.pause.unlink()
        for changes in (dict(ZARYA_RELEASE="../local"), dict(ZARYA_ENGINE_PORT="65536"),
                        dict(ZARYA_ENGINE_PORT="0"), dict(ZARYA_URL="invalid")):
            self.client("-p", "invalid", code=1, **changes)
        self.client("-m", "unknown", "-p", "invalid", code=1)
        self.client("--effort", "unknown", "-p", "invalid", code=1)
        (self.engine / "build/qglimmer.dll").unlink()
        for args in (("--check-engine",), ("-p", "incomplete")):
            self.client(*args, code=1, diagnostic=b"Cannot open required QEngine file qglimmer.dll")
        self.assertEqual(self.starts(), [])

    def test_explicit_endpoint_does_not_manage_a_server(self):
        self.client("-p", "first")
        info, = self.starts()
        external = dict(ZARYA_URL=f"http://127.0.0.1:{self.port}/v1", ZARYA_RELEASE="../invalid")
        self.client("--private", "-p", "external", **external)
        _, post = self.records("post")
        self.assertFalse(post["leased"])
        self.assertNotIn("steering", post["post"])
        self.assertNotIn("zarya_owner", post["post"])
        self.client("--stop", code=1, **external)
        self.assertTrue(running(info["pid"]))
        self.assertEqual(self.starts(), [info])


if __name__ == "__main__":
    if Path(__file__).name == "zarya_glimmer.py":
        fixture()
    elif os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    else:
        Managed.exe = Path(sys.argv[1]).resolve(strict=True)
        unittest.main(argv=sys.argv[:1])
