"""First run and local profile tests. Mock server binds only to loopback."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import start


class Setup(unittest.TestCase):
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
            (prefix / ("zarya.exe" if os.name == "nt" else "zarya")).touch()
            if os.name != "nt":
                (prefix / "zarya-posix").touch()
            row={"model":"test","port":18089,"context":65536}
            start.save(prefix,row)
            start.save(prefix,row)
            with self.assertRaises(ValueError):
                start.save(prefix,{**row,"port":9000})
            self.assertEqual(json.loads((prefix/start.NAME).read_bytes()),row)
            with patch.object(start,"BASE",prefix),patch.object(start,"discover",return_value={**row,"context":8192}),\
                 patch.dict("os.environ",{"ZARYA_WALL":"0","ZARYA_LUA":"local","ZARYA_LANG":"ru","ZARYA_PROTECT":"1",
                                          "ZARYA_REQUIRE_SANDBOX":"1","ZARYA_STREAM_TIMEOUT":"30",
                                          "ZARYA_NO_SESSION":"1"}),\
                 patch("sys.argv",["start.py","--protect"]),patch("subprocess.call",return_value=0) as run:
                self.assertEqual(start.launch(reference=True),0)
                env=run.call_args.kwargs["env"]
                self.assertEqual(env["ZARYA_CONTEXT"],"8192")
                self.assertEqual(env["ZARYA_URL"],"http://127.0.0.1:18089/v1")
                self.assertEqual(env["ZARYA_LANG"],"ru")
                self.assertEqual(env["ZARYA_PROTECT"],"1")
                self.assertEqual(env["ZARYA_REQUIRE_SANDBOX"],"1")
                self.assertEqual(env["ZARYA_STREAM_TIMEOUT"],"30")
                self.assertEqual(env["ZARYA_NO_SESSION"],"1")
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
                    self.assertEqual(env.get("ZARYA_TUI"),expected if os.name == "nt" else None)
                    self.assertNotIn("ZARYA_LUA",env)
            (prefix / "native-blood.txt").unlink()
            with patch.object(start,"BASE",prefix), patch.object(start,"discover",return_value=row), \
                 patch.dict("os.environ",{"ZARYA_TUI":"0"},clear=True), patch("sys.argv",["start.py"]), \
                 patch("subprocess.call",return_value=0) as run:
                self.assertEqual(start.launch(reference=True),0)
                self.assertNotIn("ZARYA_TUI",run.call_args.kwargs["env"])
            with patch("sys.argv",["start.py","--model","different"]),self.assertRaises(ValueError):
                start.launch()

    def test_missing_blood_does_not_launch_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder)
            legacy = prefix / ("zarya.exe" if os.name == "nt" else "zarya")
            legacy.touch()
            row = {"model": "test", "port": 18089, "context": 8192}
            start.save(prefix, row)
            with patch.object(start, "BASE", prefix), patch.object(start, "discover", return_value=row), \
                 patch("sys.argv", ["start.py"]), patch("subprocess.call", return_value=0) as run:
                with self.assertRaisesRegex(ValueError, "Blood"):
                    start.launch()
                run.assert_not_called()
                self.assertEqual(start.launch(reference=True), 0)
                self.assertEqual(run.call_args.args[0][0], legacy)

if __name__=="__main__":
    unittest.main()
