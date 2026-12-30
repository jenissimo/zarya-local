# SPDX-License-Identifier: Apache-2.0
"""Cancel DNS and downloads in a real ConPTY and guarded Windows jobs.

    python -B -X utf8 core/test/native_fetch_stop.py --compiler C:/.../blood.exe --luajit C:/.../luajit.lib

Builds a separate test-only executable from a temporary source copy using
 tools/blood_chat.py --agent. Only that copy replaces the two HTTPS transport
 entry points with local, long-lived Python child processes. Production code,
 its executable, and its permission model are never modified. The copy accepts
 only three .invalid test hosts, and no helper can make a network request.
 The success host returns in-memory bytes without DNS, curl or network I/O.
 The Blood compiler is invoked with --offline by tools/blood_chat.py.
"""
import argparse
import ctypes as C
from hashlib import sha256
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import blood_chat as wire
from native_build import copy_sources
import native_agent as agent
import native_terminal as tty
import native_scenes as scenes


DNS_HOST = "dns.fixture.invalid"
CURL_HOST = "curl.fixture.invalid"
SUCCESS_HOST = "success.fixture.invalid"
BINARY_FIXTURE = bytes(range(256)) + b"\x00offline\xffpublication\n"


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
    release = str(marker) + ".release"
    child = ("import os,time; "
             f"p={release!r}; end=time.monotonic()+60; "
             "exec('while not os.path.exists(p) and time.monotonic() < end:\\n time.sleep(0.01)')")
    return ("import json,os,subprocess,sys,time; "
            f"p=subprocess.Popen([sys.executable,'-I','-S','-c',{child!r}]); "
            f"f=open({str(marker)!r},'w',encoding='utf8'); "
            "json.dump({'parent':os.getpid(),'child':p.pid},f); f.close(); "
            "print('partial',flush=True); "
            f"flag={release!r}; end=time.monotonic()+60; "
            "exec('while not os.path.exists(flag) and time.monotonic() < end:\\n time.sleep(0.01)'); "
            "p.wait(timeout=3); sys.stdout.buffer.write(b'offline download'); sys.stdout.flush()")


def make_test_source(destination, markers):
    copy_sources(destination)

    # All test-only substitutions are validated before building. The normal
    # client remains untouched; any upstream structural change fails closed.
    path = destination / "core" / "native" / "fetch.blood"
    text = path.read_text(encoding="utf-8-sig")
    old = 'if url.host.ends_with(".invalid") { return "error: Reserved .invalid domain" }'
    if text.count(old) != 1:
        raise RuntimeError("Unexpected fixture-host gate; refusing test build")
    text = text.replace(old, f'if url.host != "{DNS_HOST}" && url.host != "{CURL_HOST}" '
                             f'&& url.host != "{SUCCESS_HOST}" '
                             '{ return "error: fixture host only" }')
    path.write_text(text, encoding="utf8")
    python = blood_literal(Path(sys.executable).resolve(strict=True))
    dns_script = blood_literal(local_process_script(markers["dns"]))
    curl_script = blood_literal(local_process_script(markers["curl"]))
    fixture_bytes = 'b"' + ''.join(f'\\x{byte:02x}' for byte in BINARY_FIXTURE) + '"'
    resolve = f'''    if host == "{SUCCESS_HOST}" {{ return .Some("192.0.2.1") }}
    if host == "{CURL_HOST}" {{ return .Some("1.1.1.1") }}
    if host != "{DNS_HOST}" {{ return .None }}
    let system = program_system() ?? return .None
    let data = std.bytes.Bytes.new()
    let metadata = std.bytes.Bytes.new()
    let args: Vec<str> = ["-I", "-S", "-c", {dns_script}]
    let result = fetch_run({python}, system, args, 16, .Resolve, mut data, mut metadata, mut live, showing, ui, mut cancelled, mut stop)
    if result != "" {{ return .None }}
    .None'''
    curl = f'''    if url.host == "{SUCCESS_HOST}" && ip == "192.0.2.1" {{
        data.clear()
        if limit < {len(BINARY_FIXTURE)} {{ return FetchResult {{ error: "fixture limit" }} }}
        data.push_bytes({fixture_bytes})
        return FetchResult {{}}
    }}
    if url.host != "{CURL_HOST}" || ip != "1.1.1.1" {{ return FetchResult {{ error: "fixture host only" }} }}
    let system = program_system() ?? return FetchResult {{ error: "fixture system unavailable" }}
    let metadata = std.bytes.Bytes.new()
    let args: Vec<str> = ["-I", "-S", "-c", {curl_script}]
    let result = fetch_run({python}, system, args, limit, .Download, mut data, mut metadata, mut live, showing, ui, mut cancelled, mut stop)
    if result != "" {{ data.clear(); return FetchResult {{ error: result }} }}
    FetchResult {{}}'''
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
            Path(str(marker) + ".release").unlink(missing_ok=True)
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def begin(self, stage):
        self.env["ZARYA_TUI"] = "1"
        host = DNS_HOST if stage == "dns" else CURL_HOST
        target = self.work / (stage + "-scene-download.txt")
        args = {"url": f"https://{host}/file", "why": "Offline fixture", "path": target.name}
        self.responses.append(wire.http(agent.call("scene-fetch", "fetch", args)))
        app = self.terminal()
        self.expect(app, "›")
        app.key("/build Download fixture\r")
        challenge = re.compile(r"Network code:\s*([0-9]{6})")
        self.expect(app, lambda screen: bool(challenge.search(screen)))
        app.key("3" + challenge.search(app.screen()).group(1) + "\r")
        info = self.started(self.markers[stage], app)
        self.expect(app, "Esc stop")
        return app, target, info

    def test_scene_escape_then_cancel_resolver_without_grant(self):
        app, target, info = self.begin("dns")
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\t")
        self.expect(app, scenes.HIGHWAY)
        app.key(scenes.ESC)
        self.expect(app, lambda screen: "zarya ·" not in screen and "Esc stop" in screen)
        self.assertFalse(process_exited(info["parent"]))
        app.key(scenes.ESC)
        self.expect(app, "Task cancelled")
        self.stopped(info)
        self.assertFalse(target.exists())
        self.assertFalse(list((self.home / "network").glob("*.json")))
        self.assertEqual(len(self.requests), 1)
        self.finish(app)

    def test_ctrl_c_in_scene_cancels_transfer_and_discards_grant(self):
        app, target, info = self.begin("curl")
        app.key(scenes.F8)
        self.expect(app, scenes.ORBIT)
        app.key("\x03")
        self.expect(app, "Task cancelled")
        self.stopped(info)
        self.assertFalse(target.exists())
        self.assertFalse(list((self.home / "network").glob("*.json")))
        self.assertEqual(len(self.requests), 1)
        self.finish(app)

    def test_correction_during_transfer_refuses_delayed_publication(self):
        app, target, info = self.begin("curl")
        self.responses.append(wire.http(wire.answer("AFTER-CORRECTION-864")))
        app.key("Save nothing now\r")
        self.expect(app, "Queued 1 for lead")
        Path(str(self.markers["curl"]) + ".release").write_text("go", encoding="utf-8")
        self.expect(app, "AFTER-CORRECTION-864")
        self.stopped(info)
        self.assertFalse(target.exists())
        self.assertFalse(list((self.home / "network").glob("*.json")))
        rows = self.requests[-1][2]["messages"]
        self.assertEqual(rows[-2]["tool_call_id"], "scene-fetch")
        self.assertIn("operator supplied a correction", rows[-2]["content"])
        self.assertEqual(rows[-1], {"role": "user", "content": "Save nothing now"})
        self.finish(app)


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

    def test_protected_download_records_publication_and_refuses_overwrite(self):
        target = self.work / "fixture-download.bin"
        args = {"url": f"https://{SUCCESS_HOST}/fixture", "why": "Offline binary fixture", "path": target.name}
        self.responses.extend([
            wire.http(agent.call("download", "fetch", args)),
            wire.http(agent.call("repeat", "fetch", args)),
            wire.http(wire.answer("BINARY-PUBLICATION-DONE")),
        ])
        app = self.terminal("--protect", "--no-session")
        self.expect(app, "ZARYA")
        app.key("/build Save the offline binary fixture\r")
        challenge = re.compile(r"Network code:\s*([0-9]{6})")
        self.expect(app, lambda screen: bool(challenge.search(screen)))
        app.key("1" + challenge.search(app.screen()).group(1) + "\r")
        self.expect(app, "BINARY-PUBLICATION-DONE")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 3)
        first = self.requests[1][2]["messages"][-1]
        second = self.requests[2][2]["messages"][-1]
        self.assertEqual((first["role"], first["tool_call_id"]), ("tool", "download"))
        self.assertIn("Saved", first["content"])
        self.assertEqual((second["role"], second["tool_call_id"]), ("tool", "repeat"))
        self.assertTrue(second["content"].lower().startswith("error"), second)
        self.assertIn("requires a new regular project file", second["content"])
        self.assertEqual(target.read_bytes(), BINARY_FIXTURE)
        self.assertFalse(self.markers["dns"].exists())
        self.assertFalse(self.markers["curl"].exists())
        self.finish(app)

        project_id = sha256(str(self.work.resolve()).lower().encode()).hexdigest()
        store = self.home / "iterations" / project_id
        rows = [json.loads(line) for line in (store / "events.jsonl").read_bytes().splitlines()]
        sessions = [row for row in rows if row["event"] == "session"]
        self.assertEqual(len(sessions), 1)
        before = [row for row in rows if row["event"] == "before" and row["tool"] == "fetch"]
        after = [row for row in rows if row["event"] == "after" and row["tool"] == "fetch"]
        self.assertEqual(len(before), 2)
        self.assertEqual(len(after), 2)
        self.assertIs(after[0]["ok"], True)
        self.assertIs(after[1]["ok"], False)
        publication = after[0]["publication"]
        self.assertEqual(publication["task"], sessions[0]["undo_task"])
        self.assertEqual(publication["serial"], before[0]["serial"])
        self.assertGreater(publication["serial"], 0)
        self.assertEqual(after[0]["before"], before[0]["id"])
        self.assertEqual(publication["path"], target.name)
        self.assertIsNone(publication["previous"])
        self.assertEqual(publication["current"]["hash"], sha256(BINARY_FIXTURE).hexdigest())
        self.assertNotIn("publication", after[1])
        self.assertEqual(target.read_bytes(), BINARY_FIXTURE)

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
