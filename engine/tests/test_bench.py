# SPDX-License-Identifier: Apache-2.0
"""Offline graders and optional scripted Blood + LuaJIT integration on loopback.

Set ZE_BENCH_PREFIX to an existing installation to enable the integration test.
Streaming fixture follows Zarya core/test/console.py at b1a127730908cace35785be8b000aea1527ba2e6.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from ze import bench


class Bench(unittest.TestCase):
    def test_grade(self):
        for name in bench.TASKS:
            case = bench._CASES[name]
            with TemporaryDirectory() as tmp, self.subTest(task=name):
                root = Path(tmp)
                source, result = root / case.source, root / case.output
                source.write_bytes(case.data)
                self.assertFalse(bench._grade(root, case))
                for body in ("{}", "[]", "null", "{" , " " * 4097, '{"blue": 455.0, "fern": 350}',
                             '{"blue": 0, "blue": 455, "fern": 350}'):
                    result.write_text(body, encoding="utf8")
                    self.assertFalse(bench._grade(root, case))
                result.write_text(json.dumps(case.expected), encoding="utf8")
                self.assertTrue(bench._grade(root, case))
                source.write_bytes(b"")
                self.assertFalse(bench._grade(root, case))

    def test_independent_answers(self):
        orders, deps, logs = [bench._CASES[key] for key in bench.TASKS]
        totals = {}
        for name, count, price, state in json.loads(orders.data):
            if state == "paid":
                totals[name] = totals.get(name, 0) + count * price
        self.assertEqual(orders.expected, totals)
        graph, built = json.loads(deps.data), []
        while graph:
            item = min(k for k, needs in graph.items() if not set(needs) - set(built))
            built.append(item)
            del graph[item]
        self.assertEqual(deps.expected, built)
        latest = dict(row.split() for row in logs.data.decode().splitlines())
        self.assertEqual(logs.expected, {k: v.lower() for k, v in latest.items() if v != "RESOLVE"})

    def test_report(self):
        case = bench._CASES["orders-v1"]
        query = dict(type="inference", first_delta_s=0.1, wall_s=0.8, completion_tokens=12, cached_tokens=4,
                     new_input=17, prompt_tokens=21, timings=dict(predicted_n=11, predicted_ms=50))
        rows = [query, dict(type="call", name=case.read), dict(type="result", bad=False),
                query, dict(type="call", name=case.save), dict(type="result", bad=False),
                query, dict(type="answer", finish="stop", text="private"), dict(type="end", trouble=None)]

        def summary(rc=0, correct=True):
            events = [(i, json.dumps(row).encode()) for i, row in enumerate(rows)]
            return bench._summarize(events, rc, 4.5, correct, case)

        row = summary()
        self.assertTrue(row["passed"])
        self.assertEqual(row["new_input"], 51)
        self.assertEqual(row["completion_tokens"], 36)
        self.assertEqual(row["decode_tps"], 220)
        self.assertEqual(row["post_tool_first_delta_s"], [0.1, 0.1])
        self.assertEqual(row["turns"][2]["tool_to_delta_est_s"], 0.3)
        self.assertNotIn("private", json.dumps(row))
        self.assertFalse(summary(None)["passed"])
        self.assertTrue(summary(None)["timeout"])
        self.assertFalse(summary(correct=False)["passed"])
        query.update(timings=None, completion_tokens="private", first_delta_s="private")
        self.assertIsNone(summary()["completion_tokens"])
        self.assertIsNone(summary()["decode_tps"])
        self.assertNotIn("private", json.dumps(summary()))
        for index, field, value in ((8, "trouble", "error"), (7, "finish", "length"),
                                    (1, "name", "bash"), (2, "bad", True), (5, "bad", True)):
            with patch.dict(rows[index], {field: value}):
                self.assertFalse(summary()["passed"])
        rows.insert(3, None)
        self.assertFalse(summary()["normal_stop"])

    def test_invalid_config(self):
        for key, value in (("port", "example.com"), ("port", True), ("task", "../file"),
                           ("seconds", 0), ("context", -1), ("model", "\n")):
            args = dict(port=18080, model="test", context=8192, task=bench.TASKS[0], seconds=5)
            args[key] = value
            with self.assertRaisesRegex(ValueError, "configuration"):
                bench.run(Path("."), **args)

    @unittest.skipIf(os.name == "nt", "Windows installations share the same executable name")
    def test_standalone_never_falls_back_to_reference(self):
        with TemporaryDirectory() as tmp, patch.object(bench, "_client", return_value=([], 1, 0.0)) as launch:
            prefix = Path(tmp)
            (prefix / "zarya").touch()
            args = (prefix, 1234, "test", 8192, "deps-v1", 10)
            with self.assertRaisesRegex(ValueError, "Missing installed"):
                bench.run(*args)
            launch.assert_not_called()
            bench.run(*args, reference=True)
            self.assertEqual(launch.call_args.args[0].name, "zarya")
            (prefix / "zarya-posix").touch()
            bench.run(*args)
            self.assertEqual(launch.call_args.args[0].name, "zarya-posix")

    def test_fresh_environment(self):
        seen = []

        def fake(program, case, work, env, seconds):
            seen.append(work)
            self.assertEqual(env["ZARYA_URL"], "http://127.0.0.1:1234/v1")
            self.assertNotIn("ZARYA_EFFORT", env)
            self.assertNotIn("LUA_INIT", env)
            self.assertNotIn("HF_TOKEN", env)
            self.assertEqual([p.name for p in Path(env["ZARYA_LUA"]).iterdir()], ["bench.lua"])
            self.assertEqual([p.name for p in work.iterdir()], [case.source])
            return [(0, b'{"type":"incomplete')], None, 0.01

        with TemporaryDirectory() as tmp, patch.object(bench, "_client", fake), \
                patch.dict(os.environ, dict(ZARYA_EFFORT="low", LUA_INIT="unsafe", HF_TOKEN="secret")):
            prefix = Path(tmp)
            (prefix / ("zarya.exe" if os.name == "nt" else "zarya-posix")).touch()
            (prefix / "local-model.json").write_bytes(b"invalid")
            result = bench.run(prefix, 1234, "test", 8192, "deps-v1", 10)
            self.assertTrue(result["timeout"])
            self.assertFalse(result["passed"])
            self.assertEqual((prefix / "local-model.json").read_bytes(), b"invalid")
            self.assertFalse(seen[0].exists())

    @unittest.skipUnless(os.environ.get("ZE_BENCH_PREFIX") or os.environ.get("ZE_REFERENCE_PREFIX"),
                         "Set ZE_BENCH_PREFIX to test the installed client")
    def test_loopback_client(self):
        reference = not os.environ.get("ZE_BENCH_PREFIX")
        prefix = Path(os.environ["ZE_REFERENCE_PREFIX" if reference else "ZE_BENCH_PREFIX"])
        for name in bench.TASKS:
            with self.subTest(task=name):
                case, calls = bench._CASES[name], []

                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *_):
                        pass

                    def do_POST(self):
                        calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                        i = len(calls)
                        if i < 3:
                            tool = case.read if i == 1 else case.save
                            args = {} if i == 1 else {"content": json.dumps(case.expected)}
                            delta = {"tool_calls": [{"index": 0, "id": f"call_{i}", "type": "function",
                                                      "function": {"name": tool, "arguments": json.dumps(args)}}]}
                        else:
                            delta = {"content": "Done."}
                        chunks = [
                            {"choices": [{"index": 0, "delta": delta}]},
                            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if i < 3 else "stop"}]},
                            {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 8,
                                                       "prompt_tokens_details": {"cached_tokens": 40 if i > 1 else 0}},
                             "timings": {"predicted_n": 7, "predicted_ms": 35}},
                        ]
                        text = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Content-Length", str(len(text)))
                        self.end_headers()
                        self.wfile.write(text.encode())

                with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                    thread.start()
                    try:
                        result = bench.run(prefix, server.server_port, "bench-scripted", 4096, name, 12, reference=reference)
                    finally:
                        server.shutdown()
                        thread.join()
                self.assertTrue(result["passed"], result)
                self.assertEqual(len(calls), 3)
                for request in calls:
                    self.assertEqual({item["function"]["name"] for item in request["tools"]},
                                     {case.read, case.save})
                    self.assertIn(case.read, request["messages"][0]["content"])
                    self.assertIn(case.save, request["messages"][0]["content"])
                self.assertEqual(result["calls"], 2)
                self.assertEqual(result["decode_tps"], 200)
                self.assertEqual(result["cached_tokens"], 80)
                self.assertEqual(result["new_input"], 220)
                self.assertEqual(result["completion_tokens"], 24)
                self.assertEqual(len(result["post_tool_first_delta_s"]), 2)
                self.assertTrue(all("tool" == body["messages"][-1]["role"] for body in calls[1:]))
                for body in calls:
                    self.assertEqual(body["model"], "bench-scripted")
                    self.assertEqual(body["reasoning_effort"], "xhigh")
                    self.assertEqual({t["function"]["name"] for t in body["tools"]}, {case.read, case.save})


if __name__ == "__main__":
    unittest.main()
