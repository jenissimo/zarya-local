# SPDX-License-Identifier: Apache-2.0
import contextlib
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import zarya as z


class Unified(unittest.TestCase):
    def test_one_command_setup(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(z, "windows_native", return_value=False), patch.object(z, "select") as choose, \
             patch.object(z.subprocess, "call", return_value=0) as build, \
             patch.object(z.cli, "run", return_value=0) as prepare:
            choose.return_value.backend = "cuda"
            self.assertEqual(z.main(["setup","--download"]),0)
            build.assert_called_once()
            self.assertIn("setup",build.call_args.args[0])
            opts=prepare.call_args.args[0]
            self.assertEqual(opts.action,"prepare")
            self.assertTrue(opts.download)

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

    def test_model_override_and_failed_start(self):
        s=SimpleNamespace(plan=SimpleNamespace(context=4096))
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            with self.assertRaisesRegex(ValueError,"Build"):
                z.run_client(s,base,[])
            (base/z.PROGRAM).touch()
            with self.assertRaisesRegex(ValueError,"controls"):
                z.run_client(s,base,["--model=foreign"])
            with patch.object(z,"Server") as server,patch.object(z.subprocess,"Popen",side_effect=OSError):
                with self.assertRaises(OSError):
                    z.run_client(s,base,[])
                server.return_value.__exit__.assert_called_once()

    def test_ctrl_c_reaps_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            (base/z.PROGRAM).touch()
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
                self.assertEqual(z.run_client(session,prefix,["--json","-p","Reply Ready."]),0)
                self.assertFalse(list(Path.cwd().iterdir()))
        self.assertEqual(len(got),1)
        self.assertEqual(got[0]["model"],z.MODEL)
        self.assertTrue(got[0]["stream"])
