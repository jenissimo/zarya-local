# SPDX-License-Identifier: Apache-2.0
import contextlib
from dataclasses import replace
from importlib import metadata
import io
import json
import os
from pathlib import Path
import signal
import shlex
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
             patch.object(z.metal, "open_apple"), patch.object(z, "Session", return_value=SimpleNamespace(plan=profile)), \
             patch.object(z, "Server") as server, patch.object(z.subprocess, "Popen") as popen, \
             patch.dict(os.environ, {"ZARYA_PROTECT":"1", "ZARYA_NO_SESSION":"1"}), contextlib.redirect_stdout(io.StringIO()):
            server.return_value.__enter__.return_value.server_port = 31415
            popen.return_value.poll.return_value = popen.return_value.returncode = 0
            for flags in ([], ["--chat"], ["--read-only", "-p", "--preview"]):
                self.assertEqual(z.main(["run", "--preview", "--prefix", str(base), "--", *flags]), 0)
                resolve.assert_called_with(base)
                self.assertEqual(popen.call_args.args[0], [str(exe), *(flags or ["--read-only"])])
                env = popen.call_args.kwargs["env"]
                self.assertNotIn("ZARYA_PROTECT", env)
                self.assertEqual(env.get("ZARYA_NO_SESSION"), "1")
                self.assertEqual(env["ZARYA_URL"], "http://127.0.0.1:31415/v1")

            # POSIX is the default release client too. Do not silently drop
            # an operator's recovery setting for an assigned writable task,
            # or for an incompatible sandbox invocation that must fail closed.
            for flags in (["--allow-edit", "note.txt", "-p", "Edit"],
                          ["--allow-write", "new.txt", "-p", "Create"],
                          ["--allow-edit", "note.txt", "--save-session", "test", "-p", "Edit"],
                          ["--sandbox", "-p", "Build"]):
                with self.subTest(flags=flags), patch.object(z, "windows_native", return_value=False):
                    self.assertEqual(z.main(["run", "--prefix", str(base), "--", *flags]), 0)
                    self.assertEqual(popen.call_args.args[0], [str(exe), *flags])
                    self.assertEqual(popen.call_args.kwargs["env"].get("ZARYA_PROTECT"), "1")
                    self.assertEqual(popen.call_args.kwargs["env"].get("ZARYA_NO_SESSION"), "1")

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
        for backend, module in (("cuda", z.portable), ("tcq", z.metal)):
            with self.subTest(backend=backend):
                profile = Mock(backend=backend)
                profile.json.return_value = {"backend": backend}
                args = SimpleNamespace(download=True)
                cfg = object()
                with patch.object(z.cli, "config", return_value=cfg) as config, \
                     patch.object(module, "prepare") as prepare, contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(z.prepare_selected(args, profile), 0)
                config.assert_called_once_with(args, profile)
                prepare.assert_called_once_with(cfg, download=True)

    def test_mac_first_run_checks_empty_cache_without_downloading(self):
        mac=z.plan.Device("Apple",16384,9000,unified=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(z.sys,"platform","darwin"), \
                patch("posix_setup.preview_executable", side_effect=ValueError) as installed, \
                patch.object(z.plan,"detect",return_value=mac), patch.object(z.metal,"open_apple") as load, \
                patch.object(z.metal,"prepare") as prepare, patch.object(z,"run_client") as client, \
                patch.object(metadata,"version",side_effect=metadata.PackageNotFoundError), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cache=Path(tmp)/"empty cache"
            self.assertEqual(z.main(["app","--check","--prefix",tmp,"--cache",str(cache)]),0)
            report=output.getvalue()
            for item in ("Client missing", "engine/requirements.txt", "cpu / IQ2_XS", "prepare --download"):
                self.assertIn(item,report)
            self.assertEqual(shlex.split(report.splitlines()[-1])[-2:],["--cache",str(cache)])
            self.assertFalse(cache.exists())
            installed.assert_called_once_with(Path(tmp))
            prepare.assert_not_called()
            load.assert_not_called()
            client.assert_not_called()

    def test_mac_first_run_distinguishes_cached_and_truncated_files(self):
        from ze import gguf
        mac=z.plan.Device("Apple",16384,9000,unified=True)
        spec=SimpleNamespace(filename="sample.gguf",size=4)
        with tempfile.TemporaryDirectory() as tmp,patch.object(z.sys,"platform","darwin"), \
                patch.object(z.plan,"detect",return_value=mac),patch.object(gguf,"profile",return_value=spec), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            path=Path(tmp)/"gguf"/spec.filename
            path.parent.mkdir()
            path.write_bytes(b"test")
            opts=["app","--check","--cache",tmp]
            self.assertEqual(z.main(opts),0)
            self.assertNotIn("--download",output.getvalue())
            path.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError,"type or size"):
                z.main(opts)
            self.assertEqual(path.read_bytes(),b"bad")

    def test_mac_first_run_reuses_the_tcq_plan_and_counts_local_files_separately(self):
        from ze import tcq_files, tcq_mapped
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(z.sys,"platform","darwin"), \
                patch.object(z.plan,"detect",return_value=mac),patch.object(z.plan,"check_apple_pressure"), \
                patch.object(z.plan,"resident_available",return_value=12000), \
                patch.object(z.metal,"open_apple") as load, patch.object(z.metal,"prepare") as prepare, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            opts=["app","--check","--backend","tcq","--cache",tmp,"--tcq-mapped","--tcq-mapped-layers","36",
                  "--tcq-window","--draft","MLX4","--draft-block-size","8"]
            self.assertEqual(z.main(opts),0)
            report=output.getvalue()
            self.assertIn("36 persistent layers",report)
            self.assertIn("Verification block 8",report)
            self.assertIn("including reserve",report)
            self.assertIn(f"{sum(s.size for s in tcq_files.FILES)+tcq_files.DRAFT.size:,}",report)
            self.assertIn(f"{tcq_mapped.PACK.size+tcq_mapped.DRAFT_PACK.size:,}",report)
            self.assertEqual(list(Path(tmp).iterdir()),[])
            with patch.object(z.plan,"resident_available",return_value=6000), \
                    self.assertRaisesRegex(ValueError,"Mapped TCQ2 needs"):
                z.main(opts)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                z.main([*opts,"--download"])
            prepare.assert_not_called()
            load.assert_not_called()

    def test_mac_first_run_reports_blocked_hardware_probe(self):
        with patch.object(z.sys,"platform","darwin"),patch.object(z.plan,"detect",side_effect=PermissionError), \
                patch.object(z.metal,"prepare") as prepare,contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(ValueError,"sysctl"):
            z.main(["app","--check"])
        prepare.assert_not_called()

    def test_mac_run_accepts_interactive_read_only_and_explicit_task(self):
        mac = z.plan.Device("Apple", 16384, 12000, unified=True)
        with patch.object(z.plan, "detect", return_value=mac), \
             patch.object(z.metal, "open_apple") as load, \
             patch.object(z, "client_executable"), \
             patch.object(z, "run_client", return_value=0) as client, \
             contextlib.redirect_stdout(io.StringIO()), patch.object(z.sys, "platform", "darwin"):
            load.return_value.__enter__.return_value.cfg = SimpleNamespace(vision=False, vector=False)
            opts = ["run", "--backend", "tcq", "--"]
            for supplied, forwarded in [
                ([], ["--read-only"]),
                (["--read-only"], ["--read-only"]),
                (["--protect", "-p", "Task"], ["--protect", "-p", "Task"]),
                (["--chat", "-p", "-"], ["--chat", "-p", "-"]),
            ]:
                with self.subTest(args=supplied):
                    self.assertEqual(z.main([*opts, *supplied]), 0)
                    self.assertEqual(client.call_args.args[2], forwarded)

    def test_ask_uses_cpu_and_never_runs_tools_or_a_server(self):
        mac=z.plan.Device("Apple",16384,6000,unified=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.metal,"open_apple") as load, patch.object(z,"Session") as session, \
                patch.object(z,"Server") as server, contextlib.redirect_stdout(io.StringIO()) as output:
            path=Path(tmp)/"photo.png"
            path.write_bytes(b"picture")
            load.return_value.__enter__.return_value.last={"finish":"stop"}
            session.return_value.run.return_value=[{"choices":[{"delta":{"content":"blue"}}]}]
            self.assertEqual(z.main(["ask","Color?","--image",str(path)]),0)
            self.assertEqual(output.getvalue(),"blue\n")
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.gpu_layers,cfg.direct_answer,cfg.vision),("cpu",0,True,True))
            req=session.return_value.run.call_args.args[0]
            self.assertNotIn("tools",req)
            self.assertEqual(req["messages"][0]["content"][0]["image_url"]["url"],
                             "data:image/png;base64,cGljdHVyZQ==")
            server.assert_not_called()

    def test_ask_gpu_layers_preserves_vision_and_answer_output(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.metal,"open_apple") as load, patch.object(z,"Session") as session, \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as log:
            path=Path(tmp)/"photo.png"
            path.write_bytes(b"picture")
            load.return_value.__enter__.return_value.last={"finish":"stop"}
            session.return_value.run.return_value=[{"choices":[{"delta":{"content":"blue"}}]}]
            self.assertEqual(z.main(["ask","Color?","--image",str(path),"--gpu-layers","2"]),0)
            self.assertEqual(output.getvalue(),"blue\n")
            self.assertIn("2 GPU layers",log.getvalue())
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.gpu_layers,cfg.direct_answer,cfg.vision),("hybrid",2,True,True))

    def test_apple_execution_requires_explicit_matching_gpu_layers(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        selected=z.plan.choose(mac,gpu_layers=2)
        for action in ("serve","bench"):
            for options in ([],["--backend","hybrid"],["--gpu-layers","1"]):
                with self.subTest(action=action,options=options),self.assertRaisesRegex(ValueError,"gpu-layers"):
                    z.cli.config(z.cli.parser().parse_args([action,*options]),selected)
        with patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"open_apple") as load:
            for options in (["--backend","hybrid"],["--gpu-layers","-1"],["--backend","cpu","--gpu-layers","2"]):
                with self.subTest(options=options),self.assertRaises(ValueError):
                    z.main(["ask","Hi",*options])
            with patch.object(z.plan,"choose",return_value=selected),self.assertRaisesRegex(ValueError,"gpu-layers"):
                z.main(["ask","Hi"])
            with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                z.main(["ask","Hi","--gpu","2"])
            load.assert_not_called()

    def test_apple_plan_and_prepare_select_hybrid_without_loading(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with patch.dict(os.environ,{"ZARYA_LIBRARY":"ignored"}),patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.metal,"open_apple") as load,patch.object(z.metal,"prepare") as prepare, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(z.main(["plan","--gpu-layers","2"]),0)
            result=json.loads(output.getvalue())
            self.assertEqual((result["backend"],result["gpu_layers"]),("hybrid",2))
            prepare.assert_not_called()
            self.assertEqual(z.main(["prepare","--backend","hybrid","--gpu-layers","2","--vision"]),0)
            cfg=prepare.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.gpu_layers,cfg.vision),("hybrid",2,True))
            self.assertFalse(prepare.call_args.kwargs["download"])
            load.assert_not_called()

    def test_run_reports_gpu_layers_and_image_support(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with patch.object(z, "client_executable"), tempfile.TemporaryDirectory() as tmp,patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.metal,"open_apple") as load,patch.object(z,"run_client",return_value=0) as client, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            load.return_value.__enter__.return_value.cfg=SimpleNamespace(vision=True,vector=False)
            self.assertEqual(z.main(["run","--prefix",tmp,"--gpu-layers","2","--vision","--direct-answer",
                                     "--","-p","Hi"]),0)
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.gpu_layers,cfg.direct_answer,cfg.vision),("hybrid",2,True,True))
            info=client.call_args.args[0].describe()
            self.assertEqual((info["backend"],info["gpu_layers"],info["capabilities"]["images"]),("hybrid",2,True))
            self.assertIn("2 GPU layers",output.getvalue())

    def test_ask_rejects_invalid_files_before_model_load(self):
        with patch.object(z.metal,"open_apple") as load:
            with self.assertRaisesRegex(ValueError,"local image"):
                z.main(["ask","Photo?","--image","https://example.invalid/test.jpg"])
            load.assert_not_called()

    def test_tcq_ask_uses_experimental_apple_backend_for_text(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"open_apple") as load, \
                patch.object(z,"Session") as session,contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            load.return_value.__enter__.return_value.last=dict(
                finish="stop", prompt=120, completion=3, first_s=10., elapsed_s=11.)
            session.return_value.run.return_value=[{"choices":[{"delta":{"content":"hello"}}]}]
            self.assertEqual(z.main(["ask","Hi","--backend","tcq","--stats"]),0)
            stats=json.loads(log.getvalue().splitlines()[-1])
            self.assertEqual((stats["streamed_gpu_layers"],stats["layers_per_group"]),(52,1))
            self.assertNotIn("gpu_layers",stats)
            self.assertNotIn("copied_bytes",stats)
            self.assertNotIn("resident_gpu_layers",stats)
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.target,cfg.gpu_layers),("tcq","TCQ2",0))
            self.assertTrue(cfg.direct_answer)
            self.assertFalse(cfg.vision)
            self.assertIn("experimental",log.getvalue().lower())
            self.assertEqual(output.getvalue(),"hello\n")

    def test_stats_excludes_prompt_and_first_token(self):
        mac=z.plan.Device("Apple",16384,6000,unified=True)
        with patch.object(z.plan,"detect",return_value=mac), patch.object(z.metal,"open_apple") as load, \
                patch.object(z,"Session") as session, contextlib.redirect_stdout(io.StringIO()) as answer, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            info=dict(prompt=127, completion=6, first_s=9., elapsed_s=11., finish="stop")
            load.return_value.__enter__.return_value.last=info
            session.return_value.run.return_value=[{"choices":[{"delta":{"content":"OK"}}]}]
            for count, rate in ((6, 2.5), (1, None)):
                info["completion"]=count
                z.main(["ask","Hi","--stats"])
                self.assertEqual(json.loads(log.getvalue().splitlines()[-1])["decode_tps"],rate)
            self.assertEqual(answer.getvalue(), "OK\nOK\n")

    def test_tcq_plan_and_prepare_ignore_native_environment(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with patch.dict(os.environ,{"ZARYA_LIBRARY":"ignored","ZARYA_MODEL_DIR":"ignored"}), \
                patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"prepare") as prepare, \
                patch.object(z.metal,"open_apple") as load,patch.object(z.portable,"prepare") as portable, \
                contextlib.redirect_stdout(io.StringIO()) as output,contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(z.main(["plan","--backend","tcq"]),0)
            result=json.loads(output.getvalue())
            self.assertEqual((result["backend"],result["target"],result["gpu_layers"]),("tcq","TCQ2",0))
            self.assertEqual((result["streamed_gpu_layers"],result["layers_per_group"]),(52,1))
            prepare.assert_not_called()
            self.assertEqual(z.main(["prepare","--backend","tcq","--target","TCQ2","--direct-answer"]),0)
            cfg=prepare.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.target,cfg.direct_answer),("tcq","TCQ2",True))
            self.assertFalse(prepare.call_args.kwargs["download"])
            portable.assert_not_called()
            load.assert_not_called()
            with patch.object(z, "client_executable"), tempfile.TemporaryDirectory() as tmp, patch.object(z,"run_client",return_value=0) as client:
                load.return_value.__enter__.return_value.cfg=cfg
                load.return_value.__enter__.return_value.cached_layers=0
                self.assertEqual(z.main(["run","--prefix",tmp,"--backend","tcq","--","-p","Hi"]),0)
                info=client.call_args.args[0].describe()
                self.assertEqual((info["backend"],info["target"]),("tcq","TCQ2"))
                self.assertEqual((info["streamed_gpu_layers"],info["layers_per_group"]),(52,1))
                self.assertFalse(info["capabilities"]["images"])
                self.assertEqual(load.call_args.args[0].backend,"tcq")

    def test_tcq_vision_prepare_and_ask_forward_image_input(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        with tempfile.TemporaryDirectory() as tmp,patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.metal,"prepare") as prepare,patch.object(z.metal,"open_apple") as load, \
                patch.object(z,"Session") as session,contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(z.main(["prepare","--backend","tcq","--vision"]),0)
            cfg=prepare.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.target,cfg.vision),("tcq","TCQ2",True))
            self.assertFalse(prepare.call_args.kwargs["download"])
            path=Path(tmp)/"photo.png"
            path.write_bytes(b"picture")
            load.return_value.__enter__.return_value.last=dict(
                finish="stop", prompt=182, completion=2, first_s=17., elapsed_s=18.,
                image_tokens=16, images_encoded=1)
            session.return_value.run.return_value=[{"choices":[{"delta":{"content":"blue"}}]}]
            self.assertEqual(z.main(["ask","Color?","--backend","tcq","--image",str(path),"--stats"]),0)
            stats=json.loads(log.getvalue().splitlines()[-1])
            self.assertEqual((stats["image_tokens"],stats["images_encoded"]),(16,1))
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.backend,cfg.gpu_layers,cfg.direct_answer,cfg.vision),("tcq",0,True,True))
            parts=session.return_value.run.call_args.args[0]["messages"][0]["content"]
            self.assertEqual(parts[0]["image_url"]["url"],"data:image/png;base64,cGljdHVyZQ==")
            self.assertEqual(parts[1],{"type":"text","text":"Color?"})

    def test_tcq_rejects_draft_and_layer_overrides_before_loading(self):
        with patch.object(z.metal,"open_apple") as load,patch.object(z.metal,"prepare") as prepare, \
                patch.object(z.plan,"detect") as detect:
            for options in (["--gpu-layers","1"],["--draft","L3"],["--draft-path","draft"],
                            ["--target-path","weights"],["--target","IQ2_XS"],["--library","native"]):
                with self.subTest(options=options),self.assertRaisesRegex(ValueError,"--backend tcq"):
                    z.main(["prepare","--backend","tcq",*options])
            with self.assertRaisesRegex(ValueError,"--backend tcq"):
                z.main(["ask","Hi","--backend","tcq","--gpu-layers","1"])
            with self.assertRaisesRegex(ValueError,"--backend tcq"):
                z.main(["prepare","--target","TCQ2"])
            detect.assert_not_called()
            prepare.assert_not_called()
            load.assert_not_called()

    def test_tcq_mlx4_plan_config_and_ask_stats(self):
        mac=z.plan.Device("Apple",16384,6000,unified=True)
        opts=["--backend","tcq","--draft","MLX4","--tcq-cache-layers","6"]
        with patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"prepare") as prepare, \
                patch.object(z.metal,"open_apple") as load,patch.object(z,"Session") as session, \
                contextlib.redirect_stdout(io.StringIO()) as output,contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(z.main(["plan",*opts]),0)
            result=json.loads(output.getvalue())
            self.assertEqual((result["draft"],result["draft_block"],result["tcq_cache"]),("MLX4",4,6))
            load.assert_not_called()
            self.assertEqual(z.main(["prepare",*opts]),0)
            cfg=prepare.call_args.args[0]
            self.assertEqual((cfg.draft_block,cfg.tcq_cache),(4,6))
            counters=dict(cached_layers=1,drafted=3,accepted=2,verified=3,verification_rows=6,
                          draft_block=2,mlx_peak_mib=2500)
            load.return_value.__enter__.return_value.last=dict(
                finish="stop",prompt=120,completion=6,first_s=10.,elapsed_s=11.,**counters)
            session.return_value.run.return_value=[]
            self.assertEqual(z.main(["ask","Hi",*opts,"--draft-block-size","2","--stats"]),0)
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.draft_block,cfg.tcq_cache),(2,6))
            stats=json.loads(log.getvalue().splitlines()[-1])
            self.assertEqual({name:stats[name] for name in counters},counters)

    def test_tcq_cache_cap_does_not_select_draft(self):
        mac=z.plan.Device("Apple",16384,6000,unified=True)
        with patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"prepare") as prepare, \
                contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            for limit in (0,52):
                self.assertEqual(z.main(["prepare","--backend","tcq","--tcq-cache-layers",str(limit)]),0)
                cfg=prepare.call_args.args[0]
                self.assertEqual((cfg.draft_block,cfg.tcq_cache),(0,limit))
                self.assertFalse(cfg.tcq_resident)
                self.assertFalse(cfg.tcq_mapped)

    def test_resident_requires_rechecked_plan_and_reports_zero_copies(self):
        self._check_tcq_placement("resident")

    def test_mapped_requires_rechecked_plan_and_reports_zero_copies(self):
        self._check_tcq_placement("mapped")

    def _check_tcq_placement(self, mode):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        opts=["--backend","tcq",f"--tcq-{mode}"]
        flag=f"tcq_{mode}"
        layers=f"{mode}_gpu_layers"
        with patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.plan,mode,side_effect=lambda p,**kw:replace(p,**{flag:True})) as admission, \
                patch.object(z.metal,"prepare") as prepare, patch.object(z.metal,"open_apple") as load, \
                patch.object(z,"Session") as session,contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(z.main(["plan",*opts]),0)
            placement=json.loads(output.getvalue())
            self.assertTrue(placement[flag])
            self.assertEqual((placement["streamed_gpu_layers"],placement[layers]),(0,52))
            prepare.assert_not_called()
            load.assert_not_called()
            self.assertEqual(z.main(["prepare",*opts]),0)
            self.assertTrue(getattr(prepare.call_args.args[0],flag))
            load.return_value.__enter__.return_value.last=dict(
                finish="stop",prompt=120,completion=3,first_s=10.,elapsed_s=11.,copied_bytes=0,swap_growth_mib=1)
            if mode=="mapped":
                load.return_value.__enter__.return_value.last["mapped_bytes"]=6290931712
            session.return_value.run.return_value=[]
            self.assertEqual(z.main(["ask","Hi",*opts,"--stats"]),0)
            self.assertTrue(getattr(load.call_args.args[0],flag))
            self.assertIn(f"tcq ({mode}, experimental)",log.getvalue())
            stats=json.loads(log.getvalue().splitlines()[-1])
            self.assertEqual((stats["streamed_gpu_layers"],stats[layers],stats["copied_bytes"]),(0,52,0))
            self.assertEqual(stats["swap_growth_mib"],1)
            if mode=="mapped":
                self.assertEqual(stats["mapped_bytes"],6290931712)
                self.assertNotIn("resident_gpu_layers",stats)
            else:
                self.assertNotIn("mapped_bytes",stats)
            with patch.object(z, "client_executable"), tempfile.TemporaryDirectory() as tmp, patch.object(z,"run_client",return_value=0):
                self.assertEqual(z.main(["run","--prefix",tmp,*opts,"--","-p","Hi"]),0)
                self.assertTrue(getattr(load.call_args.args[0],flag))
                self.assertIn(f"tcq ({mode}, experimental)",output.getvalue())
            self.assertEqual(admission.call_count,4)
            for call in admission.call_args_list:
                base=call.args[0]
                self.assertEqual((base.backend,base.target,base.tcq_resident,base.tcq_mapped),("tcq","TCQ2",False,False))

    def test_mapped_embedding_prefetch_is_explicit(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        opts=["--backend","tcq","--tcq-mapped","--tcq-warm-embeddings"]
        with patch.object(z.plan,"detect",return_value=mac), patch.object(z.plan,"check_apple_pressure"), \
                patch.object(z.plan,"resident_available", return_value=9800), \
                patch.object(z.metal,"prepare") as prepare,contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(z.main(["prepare",*opts]),0)
            self.assertTrue(prepare.call_args.args[0].tcq_warm_embeddings)
            with self.assertRaisesRegex(ValueError,"requires --tcq-mapped"):
                z.main(["ask","Hi","--backend","tcq","--tcq-warm-embeddings"])

    def test_mapped_prefix_and_streamed_suffix(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        opts=["--backend","tcq","--tcq-mapped"]
        layer_opt="--tcq-mapped-layers"
        full=z.cli.parser().parse_args(["serve",*opts])
        self.assertIsNone(full.tcq_mapped_layers)
        with patch.object(z.plan,"detect",return_value=mac), patch.object(z.plan,"check_apple_pressure"), \
                patch.object(z.plan,"resident_available",return_value=12000), \
                patch.object(z.metal,"prepare") as prepare, contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(z.main(["plan",*opts,layer_opt,"32"]),0)
            details=json.loads(output.getvalue())
            self.assertEqual((details["mapped_gpu_layers"],details["streamed_gpu_layers"]),(32,20))
            for count,extra in ((1,[]),(32,["--draft","MLX4"]),(52,["--tcq-warm-embeddings"])):
                with self.subTest(count=count,extra=extra):
                    self.assertEqual(z.main(["prepare",*opts,layer_opt,str(count),*extra]),0)
                    cfg=prepare.call_args.args[0]
                    self.assertTrue(cfg.tcq_mapped)
                    self.assertEqual(cfg.tcq_mapped_layers,count)
            prefix=z.cli.parser().parse_args(["serve",*opts,layer_opt,"32"])
            self.assertEqual(z.select(full).tcq_mapped_layers,52)
            for requested,actual in ((full,prefix),(prefix,full)):
                with self.assertRaisesRegex(ValueError,layer_opt):
                    z.cli.config(requested,z.select(actual))

    def test_mapped_prefix_validation_precedes_detection(self):
        opts=["--backend","tcq","--tcq-mapped"]
        flag="--tcq-mapped-layers"
        with patch.object(z.plan,"detect") as detect:
            for extra in (["--backend","tcq",flag,"32"],["--tcq-mapped",flag,"32"],
                          [*opts,"--tcq-window",flag,"36"],[*opts,"--tcq-window","--draft","MLX4"],
                          [*opts,"--tcq-window",flag,"52","--draft","MLX4"],
                          [*opts,flag,"-1"],[*opts,flag,"0"],[*opts,flag,"53"],
                          [*opts,flag,"51","--tcq-warm-embeddings"]):
                with self.subTest(extra=extra),self.assertRaises(ValueError):
                    z.main(["ask","Hi",*extra])
            detect.assert_not_called()

    def test_mapped_mlx4_plan_and_verification_block(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        opts=["--backend","tcq","--tcq-mapped","--draft","MLX4"]
        with patch.object(z.plan,"detect",return_value=mac), patch.object(z.plan,"check_apple_pressure"), \
                patch.object(z.plan,"resident_available",return_value=12000), \
                patch.object(z.metal,"prepare") as prepare, contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(z.main(["plan",*opts]),0)
            details=json.loads(output.getvalue())
            self.assertEqual((details["mapped_gpu_layers"],details["draft"],details["draft_block"]),(52,"MLX4",4))
            self.assertEqual(details["tcq_mapped_layers"],52)
            prepare.assert_not_called()
            for block in (2,4,5,6,8):
                self.assertEqual(z.main(["prepare",*opts,"--draft-block-size",str(block)]),0)
                cfg=prepare.call_args.args[0]
                self.assertTrue(cfg.tcq_mapped)
                self.assertFalse(cfg.tcq_warm_embeddings)
                self.assertEqual((cfg.draft_block,cfg.tcq_cache),(block,0))
            window=[*opts,"--tcq-mapped-layers","36","--tcq-window","--draft-block-size","6"]
            self.assertEqual(z.main(["prepare",*window]),0)
            self.assertTrue(prepare.call_args.args[0].tcq_window)
            args=z.cli.parser().parse_args(["serve",*window])
            selected=z.select(args)
            self.assertEqual(selected.json()["window_gpu_layers"],16)
            self.assertEqual(selected.json()["streamed_gpu_layers"],0)
            args.tcq_window=False
            with self.assertRaisesRegex(ValueError,"tcq-window"):
                z.cli.config(args,selected)

    def test_mapped_prefix_with_mlx4_ask(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        opts=["--backend","tcq","--tcq-mapped","--tcq-mapped-layers","32","--draft","MLX4","--draft-block-size","2"]
        with patch.object(z.plan,"detect",return_value=mac), patch.object(z.plan,"check_apple_pressure"), \
                patch.object(z.plan,"resident_available",return_value=12000), \
                patch.object(z.metal,"open_apple") as load, patch.object(z,"Session") as session, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as log:
            load.return_value.__enter__.return_value.last=dict(
                finish="stop",prompt=120,completion=3,first_s=10.,elapsed_s=11.,draft_block=2)
            session.return_value.run.return_value=[]
            self.assertEqual(z.main(["ask","Hi",*opts,"--stats"]),0)
            cfg=load.call_args.args[0]
            self.assertEqual((cfg.tcq_mapped,cfg.tcq_mapped_layers,cfg.draft_block),(True,32,2))
            stats=json.loads(log.getvalue().splitlines()[-1])
            self.assertEqual((stats["mapped_gpu_layers"],stats["streamed_gpu_layers"],stats["draft_block"]),(32,20,2))

    def test_tcq_preflight_refusal_blocks_all_engine_actions(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        with patch.object(z, "client_executable"), tempfile.TemporaryDirectory() as tmp,patch.object(z.plan,"detect",return_value=mac), \
                patch.object(z.plan,"resident",side_effect=ValueError("insufficient memory")), \
                patch.object(z.plan,"mapped",side_effect=ValueError("insufficient memory")), \
                patch.object(z.metal,"open_apple") as load,patch.object(z.metal,"prepare") as prepare:
            for cmd in (["plan"], ["ask","Hi"], ["prepare"], ["serve"], ["run","--prefix",tmp],
                        ["bench","--prefix",tmp,"--out",str(Path(tmp)/"result.json")]):
                for option in ("--tcq-resident","--tcq-mapped"):
                    with self.subTest(cmd=cmd,option=option), self.assertRaisesRegex(ValueError,"insufficient memory"):
                        args=["--","-p","Hi"] if cmd[0]=="run" else []
                        z.main([*cmd,"--backend","tcq",option,*args])
            prepare.assert_not_called()
            load.assert_not_called()

    def test_tcq_placement_must_match_explicit_options(self):
        mac=z.plan.Device("Apple",16384,12000,unified=True)
        base=z.plan.choose(mac,backend="tcq")
        for mode in ("resident","mapped"):
            flag=f"--tcq-{mode}"
            for selected,options in ((True,[]),(False,[flag])):
                args=z.cli.parser().parse_args(["serve","--backend","tcq",*options])
                with self.assertRaisesRegex(ValueError,flag):
                    z.cli.config(args,replace(base,**{f"tcq_{mode}":selected}))

    def test_tcq_acceleration_rejects_incompatible_options_before_detection(self):
        tcq=["--backend","tcq"]
        mapped_draft=[*tcq,"--tcq-mapped","--draft","MLX4"]
        with patch.object(z.plan,"detect") as detect, contextlib.redirect_stderr(io.StringIO()):
            for action,image in ((["prepare"],["--vision"]),(["ask","Hi"],["--image","photo.png"])):
                for opts in (["--draft","MLX4"],["--tcq-cache-layers","3"],
                             ["--tcq-resident"],["--backend","cpu","--tcq-resident"],
                             [*tcq,"--tcq-resident","--tcq-cache-layers","0"],
                             [*tcq,"--tcq-resident","--draft","MLX4"],[*tcq,"--tcq-resident",*image],
                             ["--tcq-mapped"],["--backend","cpu","--tcq-mapped"],
                             [*tcq,"--tcq-mapped","--tcq-resident"],[*tcq,"--tcq-mapped","--tcq-cache-layers","0"],
                             [*tcq,"--tcq-mapped",*image],[*mapped_draft,*image],
                             [*mapped_draft,"--tcq-warm-embeddings"],[*mapped_draft,"--tcq-resident"],
                             [*mapped_draft,"--tcq-cache-layers","1"],
                             [*tcq,"--draft-block-size","2"],[*tcq,"--tcq-cache-layers","53"],
                             [*tcq,"--tcq-cache-layers","-1"],[*tcq,"--draft","MLX4",*image],
                             [*tcq,"--tcq-cache-layers","1",*image]):
                    with self.subTest(action=action,opts=opts), self.assertRaises(ValueError):
                        z.main([*action,*opts])
                with self.assertRaises(SystemExit):
                    z.main([*action,*tcq,"--draft","MLX4","--draft-block-size","3"])
            detect.assert_not_called()

    def test_tcq_draft_requires_matching_plan(self):
        mac=z.plan.Device("Apple",16384,6000,unified=True)
        for draft,opts in ((None,["--draft","MLX4"]),("MLX4",[])):
            selected=z.plan.choose(mac,backend="tcq",draft=draft)
            args=z.cli.parser().parse_args(["serve","--backend","tcq",*opts])
            with self.assertRaisesRegex(ValueError,"--draft"):
                z.cli.config(args,selected)

    def test_tcq_backend_cannot_be_substituted_implicitly(self):
        mac=z.plan.Device("Apple",16384,15000,unified=True)
        tcq=z.plan.choose(mac,backend="tcq")
        cpu=z.plan.choose(mac,backend="cpu")
        with patch.object(z.plan,"detect",return_value=mac),patch.object(z.metal,"open_apple") as load:
            for selected,args in ((tcq,[]),(cpu,["--backend","tcq"])):
                with self.subTest(backend=selected.backend),patch.object(z.plan,"choose",return_value=selected):
                    with self.assertRaisesRegex(ValueError,"--backend tcq"):
                        z.main(["ask","Hi",*args])
                    with self.assertRaisesRegex(ValueError,"--backend tcq"):
                        z.cli.config(z.cli.parser().parse_args(["serve",*args]),selected)
            load.assert_not_called()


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
                 (z.plan.Device("test Apple",16384,15000,unified=True),"cpu","IQ2_XS")]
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
            base=Path(tmp).resolve()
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
