# SPDX-License-Identifier: Apache-2.0
"""Cancel DNS and downloads in a real ConPTY and guarded Windows jobs.

    python -B -X utf8 core/test/native_fetch_stop.py --compiler C:/.../blood.exe --luajit C:/.../luajit.lib

Builds a separate test-only executable from a temporary source copy using
 tools/blood_chat.py --agent. Only that copy replaces the two HTTPS transport
 entry points with local, long-lived Python child processes. Production code,
 its executable, and its permission model are never modified. The copy accepts
 only two .invalid test hosts, and neither helper can make a network request.
 The Blood compiler is invoked with --offline by tools/blood_chat.py.
"""
import argparse
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_terminal as tty


ROOT = Path(__file__).resolve().parents[2]
DNS_HOST = "dns.fixture.invalid"
CURL_HOST = "curl.fixture.invalid"


def blood_literal(value):
    return json.dumps(str(value), ensure_ascii=False).replace("$", "$$")


def substitute_body(path, name, body):
    text = path.read_text(encoding="utf-8-sig")
    pattern = rf"(?ms)(^priv fn {re.escape(name)}\(.*?\n\{{\n).*?(?=^\}}\s*$)"
    result, count = re.subn(pattern, lambda m: m.group(1) + body.rstrip() + "\n", text, count=1)
    if count != 1:
        raise RuntimeError(f"Cannot isolate {name}; refusing to build an unsafe test executable")
    path.write_text(result, encoding="utf8")


def local_process_script(marker):
    # The child deliberately holds the same WinJob as its parent. It does not
    # import socket or use any network API. A PID marker is closed before the
    # stalled process sends partial bytes; the test checks both PIDs exit.
    grandchild = "import time; time.sleep(60)"
    return ("import json,os,subprocess,sys,time; "
            f"p=subprocess.Popen([sys.executable,'-I','-S','-c',{grandchild!r}]); "
            f"f=open({str(marker)!r},'w',encoding='utf8'); "
            "json.dump({'parent':os.getpid(),'child':p.pid},f); f.close(); "
            "print('partial',flush=True); time.sleep(60)")


def make_test_source(destination, markers):
    # Copy only what the official build script stages; never copy .git, user
    # files, build caches or a pre-existing production executable.
    for name in ("blood", "windows", "standalone", "native", "lua", "prompts", "vendor"):
        shutil.copytree(ROOT / "core" / name, destination / "core" / name)
    (destination / "reader").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "reader" / "blood", destination / "reader" / "blood")
    (destination / "tools").mkdir()
    # Preserve sibling build modules, e.g. blood_themes.py, while excluding
    # caches and tools' generated artifacts. Script-mode Python keeps this
    # temporary tools directory on sys.path for sibling imports.
    for script in (ROOT / "tools").glob("*.py"):
        shutil.copy2(script, destination / "tools" / script.name)
    shutil.copy2(ROOT / "core" / "Cargo.toml", destination / "core" / "Cargo.toml")
    for name in ("LICENSE", "THIRD_PARTY.md", "SECURITY.md"):
        shutil.copy2(ROOT / name, destination / name)
    shutil.copytree(ROOT / "LICENSES", destination / "LICENSES")

    # All test-only substitutions are validated before building. The normal
    # client remains untouched; any upstream structural change fails closed.
    path = destination / "core" / "native" / "fetch.blood"
    text = path.read_text(encoding="utf-8-sig")
    old = 'if url.host.ends_with(".invalid") { return "error: Reserved .invalid domain" }'
    if text.count(old) != 1:
        raise RuntimeError("Unexpected fixture-host gate; refusing test build")
    text = text.replace(old, f'if url.host != "{DNS_HOST}" && url.host != "{CURL_HOST}" '
                             '{ return "error: fixture host only" }')
    path.write_text(text, encoding="utf8")
    python = blood_literal(Path(sys.executable).resolve(strict=True))
    dns_script = blood_literal(local_process_script(markers["dns"]))
    curl_script = blood_literal(local_process_script(markers["curl"]))
    resolve = f'''    if host == "{CURL_HOST}" {{ return .Some("1.1.1.1") }}
    if host != "{DNS_HOST}" {{ return .None }}
    let system = program_system() ?? return .None
    let data = std.bytes.Bytes.new()
    let metadata = std.bytes.Bytes.new()
    let args: Vec<str> = ["-I", "-S", "-c", {dns_script}]
    let result = fetch_run({python}, system, args, 16, .Resolve, mut data, mut metadata, mut live, showing, mut cancelled, mut stop)
    if result != "" {{ return .None }}
    .None'''
    curl = f'''    if url.host != "{CURL_HOST}" || ip != "1.1.1.1" {{ return FetchResult {{ error: "fixture host only" }} }}
    let system = program_system() ?? return FetchResult {{ error: "fixture system unavailable" }}
    let metadata = std.bytes.Bytes.new()
    let args: Vec<str> = ["-I", "-S", "-c", {curl_script}]
    let result = fetch_run({python}, system, args, limit, .Download, mut data, mut metadata, mut live, showing, mut cancelled, mut stop)
    data.clear()
    FetchResult {{ error: if result == "" {{ "fixture unexpectedly finished" }} else {{ result }} }}'''
    substitute_body(destination / "core" / "native" / "fetch_resolve.blood", "fetch_resolve", resolve)
    substitute_body(destination / "core" / "native" / "fetch_curl.blood", "fetch_curl", curl)
    return destination


def process_exited(pid):
    kernel = C.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.CloseHandle.argtypes = [W.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = C.get_last_error()
        if error == 87:  # No process with this PID.
            return True
        raise C.WinError(error)
    try:
        status = kernel.WaitForSingleObject(handle, 0)
        if status == 0:
            return True
        if status == 258:
            return False
        raise C.WinError(C.get_last_error())
    finally:
        kernel.CloseHandle(handle)


class FetchStop(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    tearDown = wire.Chat.tearDown

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="zarya fetch stop ")
        try:
            root = Path(cls.tmp.name).resolve()
            cls.markers = {stage: root / f"{stage}.json" for stage in ("dns", "curl")}
            source = make_test_source(root / "src", cls.markers)
            prefix = root / "test-client"
            command = [sys.executable, "-S", str(source / "tools" / "blood_chat.py"),
                       "--agent", "--compiler", str(cls.compiler), "--luajit", str(cls.luajit),
                       "--prefix", str(prefix)]
            build_env = {k: v for k, v in os.environ.items()
                         if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}}
            build_env["PYTHONNOUSERSITE"] = "1"
            subprocess.run(command, cwd=source, env=build_env, check=True, timeout=900)
            cls.exe = prefix / "zarya.exe"
            if not cls.exe.is_file():
                raise RuntimeError("test-only client was not built")
        except BaseException:
            cls.tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        agent.NativeAgent.setUp(self)
        for marker in self.markers.values():
            marker.unlink(missing_ok=True)
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def started(self, marker, app):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and app.alive():
            try:
                info = json.loads(marker.read_text(encoding="utf8"))
                if all(type(info.get(k)) is int and info[k] > 0 for k in ("parent", "child")):
                    return info
            except (OSError, ValueError):
                pass
            threading.Event().wait(0.025)
        self.fail("fixture child did not start: " + app.screen())

    def stopped(self, info):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if all(process_exited(info[k]) for k in ("parent", "child")):
                return
            threading.Event().wait(0.025)
        self.fail(f"guarded process or descendant survived: {info}")

    def test_corrupt_grants_stop_before_dns(self):
        app = self.terminal()
        self.expect(app, "ZARYA")
        app.key("/network clear\r")
        self.expect(app, "Network permissions cleared")
        store, = (self.home / "network").glob("*.json")
        args = {"url": f"https://{DNS_HOST}/document", "why": "Offline fixture"}
        self.responses.extend([wire.http(agent.call("fetch", "fetch", args)),
                               wire.http(wire.answer("Refusal received"))])
        app.key("/build test corrupt grants\r")
        challenge = re.compile(r"Network code:\s*([0-9]{6})")
        self.expect(app, lambda screen: bool(challenge.search(screen)))
        # Invalidate the previously healthy store while the prompt is open.
        store.write_bytes(b"broken")
        app.key("3" + challenge.search(app.screen()).group(1) + "\r")
        self.expect(app, "Refusal received")
        self.assertIn("denied", self.requests[-1][2]["messages"][-1]["content"])
        self.assertFalse(self.markers["dns"].exists())
        self.assertEqual(store.read_bytes(), b"broken")
        self.finish(app)

    def exercise(self, stage, key):
        host = DNS_HOST if stage == "dns" else CURL_HOST
        target = self.work / f"{stage}-download.txt"
        later = self.work / f"{stage}-must-not-run.txt"
        args = {"url": f"https://{host}/document", "why": "Offline fixture", "path": target.name}
        late = {"path": later.name, "content": "late write", "preserve": "keep existing"}
        self.responses.extend([
            wire.http(agent.call("fetch", "fetch", args)),
            wire.http(agent.call("late", "write", late)),
        ])
        app = self.terminal()
        self.expect(app, "ZARYA")
        app.key("/build offline cancellation test\r")
        challenge = re.compile(r"Network code:\s*([0-9]{6})")
        self.expect(app, lambda screen: bool(challenge.search(screen)))
        code = challenge.search(app.screen()).group(1)
        # Stage a project grant; cancellation must discard it, rather than
        # turning this selection into lasting access.
        app.key("3" + code + "\r")
        info = self.started(self.markers[stage], app)
        self.expect(app, "Esc stop")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(target.exists())
        app.key(key)
        self.expect(app, "Download cancelled")
        self.expect(app, lambda screen: "›" in screen.rsplit("Download cancelled", 1)[-1])
        self.stopped(info)
        self.assertTrue(app.alive())
        self.assertFalse(target.exists(), "partial download was published")
        self.assertFalse(later.exists(), "subsequent model tool call ran")
        self.assertEqual(len(self.requests), 1, "cancelled task requested another model turn")
        self.assertEqual(len(self.responses), 1, "remaining scripted model call was consumed")
        self.responses.pop(0)
        self.assertFalse(list((self.home / "network").glob("*.json")),
                         "cancelled project grant was persisted")
        self.responses.extend([
            wire.http(agent.call("retry", "fetch", args)),
            wire.http(wire.answer("Повтор отклонён")),
        ])
        app.key("/build retry cancelled host\r")
        # Do not confuse the original challenge with the fresh one.
        def retry_code(screen):
            tail = screen.rsplit("Download cancelled", 1)[-1]
            return challenge.search(tail)
        self.expect(app, retry_code)
        retry = retry_code(app.screen()).group(1)
        app.key("0" + retry + "\r")
        self.expect(app, "Повтор отклонён")
        self.assertFalse(list((self.home / "network").glob("*.json")))
        self.responses.append(wire.http(wire.answer("Новая задача завершена")))
        app.key("Новая задача\r")
        self.expect(app, "Новая задача завершена")
        self.assertEqual(len(self.requests), 4)
        self.assertFalse(target.exists())
        self.assertFalse(later.exists())
        self.finish(app)

    def test_escape_stops_resolver_and_descendant(self):
        self.exercise("dns", "\x1b")

    def test_ctrl_c_stops_resolver_and_descendant(self):
        self.exercise("dns", "\x03")

    def test_escape_stops_transfer_and_descendant(self):
        self.exercise("curl", "\x1b")

    def test_ctrl_c_stops_transfer_and_descendant(self):
        self.exercise("curl", "\x03")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This test requires Windows ConPTY and WinJobs.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    options = parser.parse_args()
    FetchStop.compiler = options.compiler.resolve(strict=True)
    FetchStop.luajit = options.luajit.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
