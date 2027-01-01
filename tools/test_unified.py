# SPDX-License-Identifier: Apache-2.0
import contextlib
import io
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import zarya as z


class Unified(unittest.TestCase):
    def test_app_uses_explicit_install_and_keeps_check_mode(self):
        import onboard
        with patch.object(onboard, "start", return_value=0) as start:
            self.assertEqual(z.main(["app", "--check", "--prefix", "alternate install"]), 0)
            start.assert_called_once_with(Path("alternate install").resolve(), z.run_client, ["--check"])
            self.assertEqual(z.main(["app"]), 0)
            self.assertEqual(start.call_args.args, (z.CLIENT.resolve(), z.run_client, []))

    def test_windows_unmarked_binary_cannot_select_or_download(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(z, "windows_native", return_value=True), \
             patch.object(z, "PROGRAM", "zarya.exe"), patch.object(z, "select") as select:
            base = Path(tmp)
            (base / "zarya.exe").touch()
            (base / "lua").mkdir()
            (base / "lua/look.lua").touch()
            with self.assertRaisesRegex(ValueError, "Blood client"):
                z.main(["run", "--download", "--prefix", tmp])
            select.assert_not_called()

    def test_explicit_preview_dispatch_and_no_implicit_prefix(self):
        import posix_setup
        with patch.object(posix_setup, "check", return_value=0) as check, \
             patch.object(z.subprocess, "call") as legacy, patch.object(z, "select") as select:
            for action in ("check", "demo", "doctor"):
                options = ["--preview", "--prefix", "chosen"]
                self.assertEqual(z.main([action, *options]), 0)
                check.assert_called_with(action, options, default_prefix=z.CLIENT)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                z.main(["run", "--preview"])
            legacy.assert_not_called()
            select.assert_not_called()

    def test_preview_uses_correct_program_and_read_only_default(self):
        import posix_setup
        base = Path("chosen preview").resolve()
        exe = base / "zarya-posix"
        profile = SimpleNamespace(backend="metal", target="IQ2_XS", draft=None, context=8192)
        with patch.object(posix_setup, "preview_executable", return_value=exe) as resolve, \
             patch.object(z, "select", return_value=profile), patch.object(z.cli, "config"), \
             patch.object(z.portable, "serve"), patch.object(z, "Session", return_value=SimpleNamespace(plan=profile)), \
             patch.object(z, "Server") as server, patch.object(z.subprocess, "Popen") as popen, \
             patch.dict(os.environ, {"ZARYA_PROTECT":"1"}), contextlib.redirect_stdout(io.StringIO()):
            server.return_value.__enter__.return_value.server_port = 31415
            popen.return_value.poll.return_value = popen.return_value.returncode = 0
            for flags in ([], ["--chat"], ["--read-only", "-p", "--preview"]):
                self.assertEqual(z.main(["run", "--preview", "--prefix", str(base), "--", *flags]), 0)
                resolve.assert_called_with(base)
                self.assertEqual(popen.call_args.args[0], [str(exe), *(flags or ["--read-only"])])
                env = popen.call_args.kwargs["env"]
                self.assertNotIn("ZARYA_PROTECT", env)
                self.assertEqual(env["ZARYA_URL"], "http://127.0.0.1:31415/v1")

    @unittest.skipUnless(os.name == "posix", "POSIX foreground process group")
    def test_preview_ctrl_c_leaves_engine_running_and_restores_handler(self):
        session = SimpleNamespace(plan=SimpleNamespace(context=8192))
        previous = signal.getsignal(signal.SIGINT)
        with patch.object(z, "client_executable", return_value=Path("zarya-posix")), \
             patch.object(z, "Server") as server, patch.object(z.subprocess, "Popen") as popen:
            handle = server.return_value.__enter__.return_value.handle_request

            def interrupt():
                self.assertNotEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
                signal.raise_signal(signal.SIGINT)

            handle.side_effect = interrupt
            for status in (0, 130, -signal.SIGINT):
                with self.subTest(status=status):
                    child = popen.return_value = Mock(returncode=status)
                    child.poll.side_effect = [None, status, status]
                    handle.reset_mock()
                    args = ["-p", "hello"] if status else []
                    self.assertEqual(z.run_client(session, Path(), args, preview=True), 130 if status else 0)
                    handle.assert_called_once()
                    child.send_signal.assert_not_called()
                    child.terminate.assert_not_called()
                    self.assertIs(signal.getsignal(signal.SIGINT), previous)
            popen.side_effect = OSError
            with self.assertRaises(OSError):
                z.run_client(session, Path(), [], preview=True)
            self.assertIs(signal.getsignal(signal.SIGINT), previous)

    @unittest.skipUnless(os.name == "posix", "POSIX foreground process group")
    def test_second_ctrl_c_can_stop_stalled_preview_backend(self):
        previous = signal.getsignal(signal.SIGINT)
        with self.assertRaises(KeyboardInterrupt), z.preview_interrupts(True) as rearm:
            signal.raise_signal(signal.SIGINT)
            rearm()
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)

    def test_reader_uses_trusted_client_without_engine_or_model_selection(self):
        with patch.object(z, 'client_executable', return_value=Path('client')) as resolve, \
             patch.object(z, 'windows_native', return_value=True), patch.object(z, 'select') as select, \
             patch.object(z, 'Server') as server, patch.object(z.subprocess, 'call', return_value=0) as launch:
            for preview in (True, False):
                params = ['--preview'] if preview else []
                self.assertEqual(z.main(['reader', *params, '--prefix', 'trusted', 'папка/a b.md']), 0)
                resolve.assert_called_with(Path('trusted'), preview=preview)
                launch.assert_called_with(['client', '--reader', 'папка/a b.md'])
            select.assert_not_called()
            server.assert_not_called()

    def test_posix_defaults_never_fall_back_to_cargo_or_a_legacy_binary(self):
        import posix_setup
        with tempfile.TemporaryDirectory() as tmp, patch.object(z, "ROOT", Path(tmp)), \
             patch.object(z, "CLIENT", Path(tmp)/"out/zarya"), patch.object(z, "windows_native", return_value=False), \
             patch.object(posix_setup, "preview_target", return_value="linux-x64"), \
             patch.object(z.subprocess, "call") as build, patch.object(z, "select") as choose:
            for reference in (False, True):
                if reference:
                    (z.ROOT / "core").mkdir()
                    (z.ROOT / "core/Cargo.toml").touch()
                for command in ("setup", "setup --download", "build"):
                    with self.subTest(command=command), self.assertRaisesRegex(ValueError, "--objects"):
                        z.main(command.split())
            z.CLIENT.mkdir()
            (z.CLIENT / "zarya").touch()
            for command in ("check", "demo", "doctor", "run --download", "reader notes.md"):
                with self.subTest(command=command), self.assertRaisesRegex(ValueError, "zarya-posix"):
                    z.main(command.split())
            build.assert_not_called()
            choose.assert_not_called()

    def test_posix_setup_and_download_order(self):
        import posix_setup
        order = []
        with patch.dict(os.environ, {}, clear=True), patch.object(z, "windows_native", return_value=False), \
             patch.object(posix_setup, "install", side_effect=lambda *a, **kw: order.append("install")) as build, \
             patch.object(z, "select", side_effect=lambda a: order.append("select")), \
             patch.object(z, "acquire_native", side_effect=lambda *a: order.append("acquire")), \
             patch.object(z, "prepare_selected", side_effect=lambda *a: order.append("prepare") or 0), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(z.main(["setup", "--download", "--objects", "objs", "--luajit", "lib.a"]), 0)
            self.assertEqual(order, ["install", "select", "acquire", "prepare"])
            self.assertEqual(build.call_args.args, (z.ROOT, z.CLIENT))
            self.assertEqual(build.call_args.kwargs["objects"], Path("objs"))
            self.assertIsNone(build.call_args.kwargs["luajit_source"])
            order.clear()
            for args in (["--compiler", "cc"], ["--clang", "clang"], ["--download", "--offline"],
                         ["--objects", "dir", "--compiler", "c"], ["--luajit", "lib", "--luajit-source", "src"]):
                with self.assertRaises(SystemExit):
                    z.main(["setup", *args])
            build.side_effect = ValueError("smoke failed")
            with self.assertRaisesRegex(ValueError, "smoke failed"):
                z.main(["setup", "--download"])
            self.assertEqual(order, [])

    def test_posix_defaults_for_reader_and_run(self):
        import posix_setup
        with patch.object(z, "windows_native", return_value=False), \
             patch.object(posix_setup, "preview_executable", return_value=Path("zarya-posix")) as resolve, \
             patch.object(z.subprocess, "call", return_value=0) as launch, \
             patch.object(z, "run", return_value=0) as run:
            self.assertEqual(z.main(["reader", "doc.md"]), 0)
            resolve.assert_called_once_with(z.CLIENT)
            launch.assert_called_once_with(["zarya-posix", "--reader", "doc.md"])
            self.assertEqual(z.main(["run", "--", "-p", "--preview"]), 0)
            options, flags = run.call_args.args
            self.assertTrue(options.preview)
            self.assertEqual(options.prefix, z.CLIENT.resolve())
            self.assertEqual(flags, ["-p", "--preview"])

    def test_windows_build_and_setup_download_order(self):
        import native_setup
        order = []
        def build(*args, **kwargs):
            order.append(("build", args, kwargs))
            return args[3]
        with patch.object(z, "windows_native", return_value=True), \
             patch.object(native_setup, "build_client", side_effect=build), \
             patch.object(native_setup, "smoke", side_effect=lambda path: order.append(("smoke", path))), \
             patch.object(z, "paths", side_effect=lambda args: order.append(("paths", args))), \
             patch.object(z, "select", side_effect=lambda args: order.append(("select", args)) or SimpleNamespace(backend="cuda")), \
             patch.object(z, "acquire_native", side_effect=lambda args, profile: order.append(("acquire", args))), \
             patch.object(z, "prepare_selected", side_effect=lambda args, profile: order.append(("prepare", args)) or 0):
            self.assertEqual(z.main(["setup", "--download", "--compiler", "C:/blood.exe",
                                     "--luajit-source", "C:/lua.crate", "--prefix", "C:/client",
                                     "--test", "--context", "8192"]), 0)
            self.assertEqual([item[0] for item in order], ["build", "smoke", "paths", "select", "acquire", "prepare"])
            self.assertEqual(order[0][1][1:], (Path("C:/blood.exe"), Path("C:/lua.crate"), Path("C:/client")))
            self.assertTrue(order[0][2]["tests"])
            self.assertEqual(order[-1][1].prefix, Path("C:/client"))
            self.assertEqual(order[-1][1].context, 8192)
            order.clear()
            self.assertEqual(z.main(["build", "--offline"]), 0)
            self.assertEqual([item[0] for item in order], ["build"])

    def test_windows_failure_never_selects_or_prepares_model(self):
        import native_setup
        with patch.object(z, "windows_native", return_value=True), \
             patch.object(native_setup, "build_client", side_effect=ValueError("build failed")), \
             patch.object(z, "select") as select, patch.object(z, "prepare_selected") as prepare:
            with self.assertRaisesRegex(ValueError, "build failed"):
                z.main(["setup", "--download"])
            select.assert_not_called()
            prepare.assert_not_called()
        with patch.object(z, "windows_native", return_value=True), \
             patch.object(native_setup, "build_client") as build:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                z.main(["setup", "--download", "--offline"])
            build.assert_not_called()
        with patch.object(z, "windows_native", return_value=True), \
             patch.object(native_setup, "build_client", return_value=Path("new")), \
             patch.object(native_setup, "smoke", side_effect=ValueError("smoke failed")), \
             patch.object(z, "select") as select, patch.object(z, "prepare_selected") as prepare:
            with self.assertRaisesRegex(ValueError, "smoke failed"):
                z.main(["setup", "--download"])
            select.assert_not_called()
            prepare.assert_not_called()

    def test_selected_profile_is_reused_for_preparation(self):
        profile = Mock(backend="cuda")
        profile.json.return_value = {"backend": "cuda"}
        args = SimpleNamespace(download=True)
        cfg = object()
        with patch.object(z.cli, "config", return_value=cfg) as config, \
             patch.object(z.portable, "prepare") as prepare, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(z.prepare_selected(args, profile), 0)
        config.assert_called_once_with(args, profile)
        prepare.assert_called_once_with(cfg, download=True)

    def test_environment_is_specific_to_our_session(self):
        with patch.dict(os.environ, {"ZARYA_MODEL":"other","ZARYA_URL":"http://invalid.invalid/",
                                     "ZARYA_LIBRARY":"bad","ZARYA_LANG":"ru","ZARYA_LUA":"wrong"}):
            env=z.client_env(18100,8192)
        self.assertEqual(env["ZARYA_URL"],"http://127.0.0.1:18100/v1")
        self.assertEqual(env["ZARYA_CONTEXT"],"8192")
        self.assertEqual(env["ZARYA_MODEL"],z.MODEL)
        self.assertEqual(env["ZARYA_LANG"],"ru")
        self.assertNotIn("ZARYA_LIBRARY",env)
        self.assertNotIn("ZARYA_LUA",env)

    def test_run_has_private_port_and_explicit_arg_boundary(self):
        with patch.dict(os.environ,{},clear=True),patch.object(z,"run",return_value=7) as start:
            self.assertEqual(z.main(["run","--context","8192","--","--protect","-p","a b"]),7)
            a,args=start.call_args.args
            self.assertEqual((a.port,a.context,a.download,a.prefix),(0,8192,False,z.CLIENT))
            self.assertEqual(args,["--protect","-p","a b"])

    def test_native_install_needs_trusted_digest(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{},clear=True):
            lib=Path(tmp)/"library"
            lib.write_bytes(b"test")
            with self.assertRaisesRegex(ValueError,"sha256"):
                z.main(["prepare","--library",str(lib),"--download"])
            with patch.object(z.cli,"run",return_value=0) as run:
                z.main(["prepare","--library",str(lib),"--library-sha256",z.native.digest(lib)])
                cfg=run.call_args.args[0]
                self.assertEqual(cfg.model,z.model_cache.DEFAULT_CACHE/"packed-int4")
                self.assertFalse(cfg.download)

    def test_hardware_profiles_do_not_fetch(self):
        devices=[(z.plan.Device("test CUDA",32768,24000,16384,16000,"89"),"cuda","IQ3_XXS"),
                 (z.plan.Device("test Metal",16384,15000,unified=True),"metal","IQ2_XS")]
        for device,backend,target in devices:
            with self.subTest(backend=backend),patch.object(z.plan,"detect",return_value=device),\
                 patch.dict(os.environ,{},clear=True),contextlib.redirect_stdout(io.StringIO()) as output,\
                 patch.object(z.portable,"prepare") as install:
                self.assertEqual(z.main(["plan"]),0)
                install.assert_not_called()
                self.assertIn(backend,output.getvalue())
                self.assertIn(target,output.getvalue())

    @patch.object(z, "PROGRAM", "zarya.exe")
    @patch.object(z, "windows_native", return_value=True)
    def test_model_override_and_failed_start(self, windows):
        s=SimpleNamespace(plan=SimpleNamespace(context=4096))
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            with self.assertRaisesRegex(ValueError,"Build"):
                z.run_client(s,base,[])
            (base/z.PROGRAM).touch()
            (base/"native-blood.txt").write_bytes(b"zarya-blood-v1\n")
            with self.assertRaisesRegex(ValueError,"controls"):
                z.run_client(s,base,["--model=foreign"])
            with patch.object(z,"Server") as server,patch.object(z.subprocess,"Popen",side_effect=OSError):
                with self.assertRaises(OSError):
                    z.run_client(s,base,[])
                server.return_value.__exit__.assert_called_once()

    @patch.object(z, "PROGRAM", "zarya.exe")
    def test_ctrl_c_reaps_client(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(z, "windows_native", return_value=True):
            base=Path(tmp)
            (base/z.PROGRAM).touch()
            (base/"native-blood.txt").write_bytes(b"zarya-blood-v1\n")
            child=Mock()
            child.poll.return_value=None
            with patch.object(z,"Server") as server,patch.object(z.subprocess,"Popen",return_value=child):
                server.return_value.__enter__.return_value.handle_request.side_effect=KeyboardInterrupt
                with self.assertRaises(KeyboardInterrupt):
                    z.run_client(SimpleNamespace(plan=SimpleNamespace(context=8192)),base,[])
                child.terminate.assert_called_once()
                child.wait.assert_called_once()

    @unittest.skipUnless(os.getenv("ZARYA_TEST_PREFIX"),"Set ZARYA_TEST_PREFIX to a built client for the live protocol test")
    def test_client_uses_engine_in_disposable_project(self):
        prefix=Path(os.environ["ZARYA_TEST_PREFIX"]).resolve()
        got=[]
        def chunks(body):
            got.append(body)
            yield {"choices":[{"index":0,"delta":{"content":"Ready."},"finish_reason":None}]}
            yield {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}
        session=SimpleNamespace(plan=SimpleNamespace(context=8192),run=chunks,reset=lambda:None)
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            (base/"work").mkdir()
            (base/"home").mkdir()
            with patch.dict(os.environ,{"ZARYA_HOME":str(base/"home")}),contextlib.chdir(base/"work"):
                posix = (prefix / "zarya-posix").is_file()
                legacy = not posix and not (prefix / "native-blood.txt").exists()
                flags = ["--read-only" if posix else "--json", "-p", "Reply Ready."]
                self.assertEqual(z.run_client(session, prefix, flags, legacy=legacy), 0)
                self.assertFalse(list(Path.cwd().iterdir()))
        self.assertEqual(len(got),1)
        self.assertEqual(got[0]["model"],z.MODEL)
        self.assertTrue(got[0]["stream"])
