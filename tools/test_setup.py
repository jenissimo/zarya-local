"""First run and local profile tests. Mock server binds only to loopback."""
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import project
import start


class Setup(unittest.TestCase):
    @patch("builtins.print")
    @patch.object(project, "RESOURCES", ())
    def test_blood_build_modes(self, _print):
        with tempfile.TemporaryDirectory() as temp, patch.object(project, "run") as cargo:
            root = Path(temp)
            target = root/"target"
            (target/"release").mkdir(parents=True)
            (target/"release"/project.PROGRAM).write_bytes(b"client")
            compiler = root/"patched blood.exe"
            compiler.touch()
            # The same target can hold several old DLLs from other builds.
            for name in ("stale", "current"):
                folder = target/name
                folder.mkdir()
                (folder/"zarya_blood.dll").write_bytes(name.encode())
            cargo.return_value.stdout = json.dumps({
                "reason":"build-script-executed", "out_dir":str(target/"current"),
                "linked_libs":["dylib=zarya_blood"],
            }).encode()
            for mode in ("default", "blood", "blood-static"):
                with self.subTest(mode=mode):
                    prefix = root/mode
                    args = Namespace(target=target, prefix=prefix, offline=True, blood=mode=="blood",
                                     blood_static=compiler if mode=="blood-static" else None)
                    project.build(args)
                    command = cargo.call_args.args[0]
                    self.assertEqual(cargo.call_args.kwargs["cwd"], project.CORE)
                    self.assertIn("--offline", command)
                    if mode == "default":
                        self.assertNotIn("--features", command)
                    else:
                        self.assertEqual(command[command.index("--features")+1], mode)
                    if mode == "blood-static":
                        self.assertEqual(cargo.call_args.kwargs["env"]["ZARYA_BLOOD_COMPILER"], str(compiler.resolve()))
                    library = prefix/"zarya_blood.dll"
                    if mode == "blood":
                        self.assertEqual(library.read_bytes(), b"current")
                    else:
                        self.assertFalse(library.exists())

    def test_server_limit(self):
        self.assertEqual(start.choose([{"id":"model","max_model_len":32768}]),
                         {"model":"model","context":32768})
        self.assertEqual(start.choose([{"id":"a","max_model_len":400000}])["context"],262144)
        self.assertEqual(start.choose([{"id":"a","max_model_len":8192}],cap=4096)["context"],4096)
        self.assertEqual(start.choose([{"id":"a"},{"id":"b"}],"b",8192)["context"],8192)

    def test_invalid(self):
        for rows in ([], {}, [{}], [{"id":"a"},{"id":"b"}], [{"id":"a\n"}], [{"id":"a","max_model_len":False}],
                     [{"id":"a","max_model_len":0}], [{"id":"a","max_model_len":"100"}]):
            with self.assertRaises(ValueError):
                start.choose(rows,cap=12345)
        with self.assertRaises(ValueError):
            start.choose([{"id":"a"}])
        with self.assertRaises(ValueError):
            start.choose([{"id":"a"}], cap=1)
        for port in (0,True,"123",65536,-1):
            with self.assertRaises(ValueError):
                start.discover(port)

    def test_discovery(self):
        calls=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                calls.append(self.path)
                if len(calls)>1:
                    self.send_response(302)
                    self.send_header("Location","/unexpected")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"test","max_model_len":8192}]}')
        with HTTPServer(("127.0.0.1",0),Handler) as server:
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                port=server.server_port
                row=start.discover(port)
                self.assertEqual(row,{"model":"test","port":port,"context":8192})
                with self.assertRaises(ValueError):
                    start.discover(port)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(calls,["/v1/models"]*2)

    def test_saved_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            prefix=Path(folder)
            row={"model":"test","port":18089,"context":65536}
            start.save(prefix,row)
            start.save(prefix,row)
            with self.assertRaises(ValueError):
                start.save(prefix,{**row,"port":9000})
            self.assertEqual(json.loads((prefix/start.NAME).read_bytes()),row)
            with patch.object(start,"BASE",prefix),patch.object(start,"discover",return_value={**row,"context":8192}),\
                 patch.dict("os.environ",{"ZARYA_WALL":"0","ZARYA_LUA":"local","ZARYA_LANG":"ru","ZARYA_PROTECT":"1",
                                          "ZARYA_REQUIRE_SANDBOX":"1","ZARYA_STREAM_TIMEOUT":"30"}),\
                 patch("sys.argv",["start.py","--protect"]),patch("subprocess.call",return_value=0) as run:
                self.assertEqual(start.launch(),0)
                env=run.call_args.kwargs["env"]
                self.assertEqual(env["ZARYA_CONTEXT"],"8192")
                self.assertEqual(env["ZARYA_URL"],"http://127.0.0.1:18089/v1")
                self.assertEqual(env["ZARYA_LANG"],"ru")
                self.assertEqual(env["ZARYA_PROTECT"],"1")
                self.assertEqual(env["ZARYA_REQUIRE_SANDBOX"],"1")
                self.assertEqual(env["ZARYA_STREAM_TIMEOUT"],"30")
                self.assertNotIn("ZARYA_WALL",env)
                self.assertNotIn("ZARYA_LUA",env)
            (prefix / "native-blood.txt").write_bytes(b"zarya-blood-v1\n")
            for value, expected in ((None, "1"), ("0", "0"), ("1", "1"), ("2", "1"), ("00", "1")):
                incoming = {"ZARYA_LUA": "untrusted"}
                if value is not None:
                    incoming["ZARYA_TUI"] = value
                with self.subTest(value=value), patch.object(start,"BASE",prefix), \
                     patch.object(start,"discover",return_value={**row,"context":8192}), \
                     patch.dict("os.environ",incoming,clear=True), patch("sys.argv",["start.py"]), \
                     patch("subprocess.call",return_value=0) as run:
                    self.assertEqual(start.launch(),0)
                    env = run.call_args.kwargs["env"]
                    self.assertEqual(env["ZARYA_TUI"],expected)
                    self.assertNotIn("ZARYA_LUA",env)
            (prefix / "native-blood.txt").unlink()
            with patch.object(start,"BASE",prefix), patch.object(start,"discover",return_value=row), \
                 patch.dict("os.environ",{"ZARYA_TUI":"0"},clear=True), patch("sys.argv",["start.py"]), \
                 patch("subprocess.call",return_value=0) as run:
                self.assertEqual(start.launch(),0)
                self.assertNotIn("ZARYA_TUI",run.call_args.kwargs["env"])
            with patch("sys.argv",["start.py","--model","different"]),self.assertRaises(ValueError):
                start.launch()

    @patch("builtins.print")
    def test_download_policy(self, _print):
        with tempfile.TemporaryDirectory() as folder,patch.object(project,"build"),\
             patch.object(project,"doctor"),patch.object(project,"demo"),\
             patch.object(project.hardware,"detect") as detect,patch.object(project.model_cache,"ensure") as fetch:
            args=Namespace(prefix=Path(folder)/"new",offline=False,model=None,connect=None,context=None,
                           download_models=True,cache=None)
            for profile in ("nvidia-16gb","apple-silicon-16gb","external"):
                detect.return_value={"profile":{"id":profile}}
                with self.assertRaises(ValueError):
                    project.setup(args)
            args.offline=True
            with self.assertRaises(ValueError):
                project.setup(args)
            fetch.assert_not_called()
            args.offline=False
            detect.return_value={"profile":{"id":"nvidia-24gb"}}
            project.setup(args)
            fetch.assert_called_once_with(project.model_cache.DEFAULT_CACHE,download=True)


if __name__=="__main__":
    unittest.main()
