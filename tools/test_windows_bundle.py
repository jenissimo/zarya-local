# SPDX-License-Identifier: Apache-2.0
"""Offline bundle checks. Pass a locally built ZIP with --bundle for execution tests."""
import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import windows_bundle as bundle


class Inventory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.client = self.work / "client"
        self.client.mkdir()
        self.marker = self.client / "native-blood.txt"
        self.marker.write_bytes(b"zarya-blood-v1\n")
        (self.work / "Zarya.exe").write_bytes(b"entry")
        (self.client / "zarya.exe").write_bytes(b"client")
        (self.client / "local-secret.txt").write_bytes(b"never package")
        self.files = {name: b"source" for name in bundle.APP | {
            "docs/WINDOWS.md", "engine/ze/session.py", "LICENSES/LuaJIT-COPYRIGHT.txt",
            "core/src/main.rs", "core/Cargo.toml", "core/lua/look.lua", "tools/local-test.py"}}
        runtime = io.BytesIO()
        with zipfile.ZipFile(runtime, "w") as z:
            for name in ("python.exe", "vcruntime140.dll", "vcruntime140_1.dll"):
                z.writestr(name, name.encode())
        self.runtime = runtime.getvalue()

    def test_inventory_excludes_build_artifacts_and_old_host(self):
        path = bundle.package(self.work, self.files, self.runtime)
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.read("app/out/zarya/native-blood.txt"), self.marker.read_bytes())
            self.assertEqual(z.read("Zarya.exe"), b"entry")
            self.assertEqual(z.read("app/out/zarya/zarya.exe"), b"client")
            self.assertIn("app/engine/ze/session.py", z.namelist())
            self.assertIn("app/LICENSES/LuaJIT-COPYRIGHT.txt", z.namelist())
            for prefix in ("", "app/out/zarya/"):
                for dll in ("vcruntime140.dll", "vcruntime140_1.dll"):
                    self.assertEqual(z.read(prefix + dll), z.read("runtime/" + dll))
            for name in z.namelist():
                self.assertFalse(name.endswith((".rs", ".toml", ".lua", "local-test.py", "local-secret.txt")))

    def test_wrong_marker_rejected_before_packaging(self):
        self.marker.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "Blood project client"):
            bundle.package(self.work, self.files, self.runtime)
        self.assertFalse((self.work/"Zarya.zip").exists())

    def test_legacy_toolchain_is_not_invoked(self):
        compiler = self.work/"blood.exe"
        lua = self.work/"source.crate"
        with patch("blood_chat.check_imports") as imports, patch.object(subprocess, "run") as run:
            with patch("native_setup.build_client") as build:
                bundle.build(self.work/"source", self.work, compiler, lua)
            build.assert_called_once_with(self.work/"source", compiler, lua, self.work/"client")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][0], compiler)
        self.assertIn("--offline", commands[0])
        imports.assert_called_once_with(self.work/"Zarya.exe")
        self.assertFalse(any(Path(c[0]).stem.lower() in {"rustc", "cargo"} for c in commands))
        self.assertEqual(commands[-1], [self.work/"client/zarya.exe", "--version"])


class Portable(unittest.TestCase):
    archive = None
    hardware = False
    legacy = None

    def setUp(self):
        if self.archive is None or os.name != "nt":
            self.skipTest("Requires a locally built --bundle on Windows x64")
        temp = tempfile.TemporaryDirectory(prefix="Zarya relocate ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "Заря & 42 (пример)"
        self.cwd = self.base / "other working directory"
        self.cwd.mkdir()
        with zipfile.ZipFile(self.archive) as z:
            names = z.namelist()
            self.assertEqual(len(names), len(set(name.casefold() for name in names)))
            self.assertFalse(any(name.lower().endswith((".rs", ".lib", ".pdb", ".gguf")) for name in names))
            self.assertEqual(z.read("app/out/zarya/native-blood.txt"), b"zarya-blood-v1\n")
            z.extractall(self.root)
        self.exe = self.root / "Zarya.exe"
        self.app = self.root / "app"
        self.prefix = self.app / "out/zarya"
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ZARYA_", "PYTHON"))}
        system = Path(os.environ["SystemRoot"])
        home = self.base / "profile"
        home.mkdir()
        self.env.update(PATH=os.pathsep.join([str(system/"System32"), str(system)]),
                        USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(home),
                        ZARYA_URL="https://invalid.invalid/", zarya_home="inherited",
                        PYTHONPATH=str(self.cwd), PYTHONHOME=str(self.cwd))

    def run_exe(self, *args, ok=True, stdin=""):
        result = subprocess.run([self.exe, *args], env=self.env, cwd=self.cwd, input=stdin,
                                text=True, encoding="utf-8", errors="replace",
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout

    def test_isolated_launcher_and_argument_boundary(self):
        # Only the disposable extracted copy receives the probe.
        (self.app/"zarya.py").write_text(
            "import json, os, sys\n"
            "print(json.dumps([os.getcwd(), sys.argv, sys.flags.isolated, sys.flags.utf8_mode, "
            "sys.dont_write_bytecode, [k for k in os.environ if k.upper().startswith('ZARYA_')]]))\n",
            encoding="utf-8")
        for args in ([], ["--check"]):
            output = self.run_exe(*args)
            cwd, argv, isolated, utf8, no_pyc, inherited = json.loads(output)
            self.assertEqual(Path(cwd), self.root)
            self.assertEqual(Path(argv[0]), self.app / "zarya.py")
            self.assertEqual(argv[1:], ["app", *args])
            self.assertEqual((isolated, utf8, no_pyc, inherited), (1, 1, True, []))
        for args in (["--other"], ["--check", "extra"], ["--check & echo wrong"]):
            self.assertNotIn("zarya.py", self.run_exe(*args, ok=False))
        (self.app/"zarya.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
        self.run_exe("--check", ok=False)
        self.assertFalse(list(self.cwd.iterdir()))

    def test_missing_parent_streams_do_not_break_check(self):
        # Detached GUI parents sometimes start a checker with null handles.
        (self.app/"zarya.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "assert sys.stdin.read(1)==''\n"
            "print('status')\nprint('diagnostic',file=sys.stderr)\n"
            "Path('checked').write_bytes(b'ok')\n", encoding="utf8")
        # CREATE_NO_WINDOW still allocates a hidden console and a blocking stdin.
        detached_process = 0x00000008
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESTDHANDLES
        startup.hStdInput = startup.hStdOutput = startup.hStdError = 0
        result = subprocess.run([self.exe, "--check"], cwd=self.cwd, env=self.env,
                                startupinfo=startup, creationflags=detached_process, timeout=12)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((self.root/"checked").read_bytes(), b"ok")

    def test_real_blood_client_and_bundled_engine_transport(self):
        # Use the installed Python, adapter, server, and Blood client. Supply
        # just a deterministic response generator in place of model weights.
        script = self.app / "protocol_test.py"
        script.write_text(
            "import sys, os\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
            "sys.path.insert(0, str(Path(__file__).parent))\nimport zarya\n"
            "requests = []\n"
            "def chunks(body):\n"
            "    requests.append(body)\n"
            "    yield {'choices':[{'index':0,'delta':{'content':'Bundle ready.'},'finish_reason':None}]}\n"
            "    yield {'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}\n"
            "session = SimpleNamespace(plan=SimpleNamespace(context=8192), run=chunks, reset=lambda:None)\n"
            "os.environ['ZARYA_HOME'] = str(Path.home()/'client-home')\n"
            "for flags in (['--chat'], ['--read-only', '--no-session']):\n"
            "    code = zarya.run_client(session, zarya.CLIENT, flags + ['-p','ping'])\n"
            "    assert code == 0, code\n"
            "assert len(requests) == 2\n"
            "assert all(req['model'] == zarya.MODEL and req['stream'] for req in requests)\n"
            "assert not requests[0].get('tools') and requests[1]['tools']\n",
            encoding="utf-8")
        run = subprocess.run([self.root/"runtime/python.exe", "-I", "-B", "-X", "utf8", script],
                             cwd=self.cwd, env=self.env, text=True, encoding="utf-8",
                             capture_output=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.count("Bundle ready."), 2)
        self.assertFalse(list(self.cwd.iterdir()))

    def terminal(self):
        # The compiler driver and the wire fixture are both called
        # blood_chat.py. Keep this test independent of suite import order.
        self.enterContext(patch.object(sys, "path", [str(bundle.ROOT/"core/test"), *sys.path]))
        self.enterContext(patch.dict(sys.modules))
        sys.modules.pop("blood_chat", None)
        import native_terminal
        import console
        self.work = self.cwd
        with patch.object(console, "EXE", self.exe):
            return native_terminal.ConPTY.terminal(self)

    def test_launcher_inherits_the_pseudoconsole(self):
        # Exercise the launcher and inherited console through a real client.
        # Exit at the prompt without starting an inference request.
        (self.app/"zarya.py").write_text(
            "import os, sys, subprocess\nfrom pathlib import Path\n"
            "assert sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()\n"
            "os.environ.update(ZARYA_TUI='1', ZARYA_URL='http://127.0.0.1:1/v1')\n"
            "exe=Path(__file__).resolve().parent/'out/zarya/zarya.exe'\n"
            "raise SystemExit(subprocess.call([str(exe),'--private']))\n", encoding="utf-8")
        app = self.terminal()
        self.assertTrue(app.until("ZARYA PRIVATE", 8), app.screen())
        app.key("проверка-clipboard")
        self.assertTrue(app.until("проверка-clipboard", 4), app.screen())
        app.key("\x03")
        self.assertTrue(app.ended(5000), app.screen())
        self.assertFalse(list(self.cwd.iterdir()))


    def test_project_wizard_runs_installed_client_and_isolates_private_turn(self):
        # Use the real wizard, launcher, server and client. This private copy
        # replaces only device discovery, cached asset accounting and inference.
        script = self.app / "zarya.py"
        script.rename(self.app / "driver.py")
        bash = os.getenv("ZARYA_BASH")
        if bash:
            # Windows creates the per-job PSEC profile in the OS-managed
            # location. MSYS cannot use a synthetic LOCALAPPDATA for /tmp.
            self.env["LOCALAPPDATA"] = os.environ["LOCALAPPDATA"]
        script.write_text(
            "import sys, os, contextlib, json\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
            "sys.path.insert(0, str(Path(__file__).parent))\nimport driver as app, onboard as ui\n"
            "os.environ.update(ZARYA_LANG='en', ZARYA_HOME=str(Path.home()/'local-state'))\n"
            f"if {bool(bash)!r}: os.environ['ZARYA_BASH']={bash!r}\n"
            "ui.plan.detect=lambda: ui.plan.Device('test',32768,24000,16384,15600,'89')\n"
            "ui.inventory=lambda *a,**k: 0\nui.require_space=lambda *a: None\n"
            "ui.portable.serve=lambda *a,**k: contextlib.nullcontext(None)\n"
            "requests=[]\n"
            "def chunks(body):\n"
            "    requests.append(body)\n"
            "    text='wizard-reply-'+str(len(requests))\n"
            "    yield {'choices':[{'index':0,'delta':{'content':text},'finish_reason':None}]}\n"
            "    yield {'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}\n"
            "ui.Session=lambda backend,p: SimpleNamespace(plan=p,run=chunks,reset=lambda:None)\n"
            "status=app.main(sys.argv[1:])\n"
            "Path('captured.json').write_text(json.dumps(requests),encoding='utf8')\n"
            "raise SystemExit(status)\n", encoding="utf8")
        project = self.base/"sample project"
        project.mkdir()
        (project/"AGENTS.md").write_text("guide-marker-3379", encoding="utf-8")
        app = self.terminal()
        def send_after(marker, line):
            self.assertTrue(app.until(marker, 12), app.screen())
            app.key(line + "\r")
        send_after("trusted project directory", str(project))
        send_after("Enable sandboxed Git Bash", "y" if bash else "n")
        if bash:
            send_after("Allow individual output-directory", "y")
        send_after("Trust this folder", "y")
        # "local history" also occurs in the private disclaimer. Never use
        # that text alone as the signal to send a project command after /back.
        def project_ready(screen):
            return ("ZARYA   " in screen and "  /   local history" in screen
                    and "ZARYA PRIVATE" not in screen and "›" in screen)
        send_after(project_ready, "/build initial project request")
        send_after("wizard-reply-1", "/private")
        send_after("ZARYA PRIVATE", "private-marker-472")
        send_after("wizard-reply-2", "/back")
        send_after(project_ready, "/build second project request")
        send_after("wizard-reply-3", "/exit")
        self.assertTrue(app.ended(8000), app.screen())
        one, secret, two = json.loads((self.root/"captured.json").read_text(encoding="utf8"))
        self.assertIn("guide-marker-3379", one["messages"][0]["content"])
        self.assertIn("guide-marker-3379", two["messages"][0]["content"])
        self.assertNotIn("private-marker-472", json.dumps(two))
        self.assertNotIn("guide-marker-3379", json.dumps(secret))
        self.assertFalse(secret.get("tools"))
        names = {tool["function"]["name"] for tool in one["tools"]}
        self.assertEqual("bash" in names, bool(bash))
        self.assertIn("write", names)
        sessions = list((self.base/"profile/local-state/sessions").glob("*/*.jsonl"))
        self.assertEqual(len(sessions), 1)
        self.assertNotIn(b"private-marker-472", sessions[0].read_bytes())
        self.assertNotIn(b"guide-marker-3379", sessions[0].read_bytes())
        self.assertEqual([p.name for p in project.iterdir()], ["AGENTS.md"])

    def test_hardware_and_quit_without_model(self):
        if not self.hardware:
            self.skipTest("Requires --check-hardware and an available supported GPU")
        for args in (["--check"], []):
            out = self.run_exe(*args, stdin="q\n")
            self.assertIn("VRAM", out)
            self.assertIn("Glimmer", out)
        self.assertFalse((self.base/"profile/.cache/zarya").exists())
        self.assertFalse(list(self.cwd.iterdir()))

    def test_extracted_client_history(self):
        # Exercise the shipped binary, not a sibling build on the developer's
        # PATH. The fixtures own temporary projects, homes and loopback models.
        # Separate interpreters keep the two blood_chat modules independent.
        client = self.prefix / "zarya.exe"
        for suite in ("native_sessions", "native_recovery"):
            with self.subTest(suite=suite):
                cmd = [sys.executable, "-B", "-X", "utf8", bundle.ROOT / "core/test" / (suite + ".py"), client]
                if self.legacy is not None:
                    cmd.append(self.legacy)
                env = {k: v for k, v in self.env.items()
                       if not k.upper().startswith(("ZARYA_", "PYTHON"))}
                result = subprocess.run(cmd, cwd=self.cwd, env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, encoding="utf-8", timeout=180)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stderr, r"Ran [1-9]\d* tests")
                if self.legacy is not None:
                    self.assertNotIn("skipped=", result.stderr)
                print(f"{suite}: {result.stderr.strip().splitlines()[-1]}", flush=True)
        self.assertFalse(list(self.cwd.iterdir()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, help="Trusted locally built ZIP to extract and run")
    parser.add_argument("--check-hardware", action="store_true")
    parser.add_argument("--legacy", type=Path, help="Trusted previous Windows client for bidirectional session and recovery checks")
    args = parser.parse_args()
    if args.legacy is not None:
        if args.bundle is None or os.name != "nt" or not args.legacy.is_file():
            parser.error("--legacy requires a Windows --bundle and an existing executable")
        Portable.legacy = args.legacy.resolve(strict=True)
    Portable.archive = args.bundle
    Portable.hardware = args.check_hardware
    unittest.main(argv=sys.argv[:1], verbosity=2)
