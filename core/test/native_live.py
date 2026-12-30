# SPDX-License-Identifier: Apache-2.0
"""Test live project-chat status and cancellation in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_live.py path/to/zarya.exe

The chunked loopback server keeps each response open until a test releases it.
All waits are bounded; no external model or internet service is used.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty


SECRET = "secret-reasoning-live-781d"
ARGUMENT = "private-tool-arguments-4931"
PARTIAL = "partial-answer-must-not-be-saved"
SERVER_TEXT = "untrusted-server-metadata-7831"
CANCELLED_ROW = "[Generation cancelled by the operator. Do not resume that task without a new request.]"
FINAL = "Единственный окончательный ответ"


class Stream:
    def __init__(self, hold_headers=False):
        self.arrived = threading.Event()
        self.opened = threading.Event()
        self.headers = threading.Event()
        if not hold_headers:
            self.headers.set()
        self.queue = queue.Queue()

    def send(self, part):
        sent = threading.Event()
        self.queue.put((part, sent))
        if not sent.wait(4):
            raise AssertionError("loopback server did not send the SSE chunk")

    def finish(self):
        self.headers.set()
        self.queue.put((None, None))


class Live(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    tearDown = fixture.Console.tearDown

    def setUp(self):
        fixture.Console.setUp(self)
        self.plans = queue.Queue()
        self.live_requests = []
        self.all_streams = []
        case = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                case.live_requests.append(json.loads(body))
                case.progress_headers = self.headers.get_all("X-Zarya-Progress")
                try:
                    stream = case.plans.get(timeout=5)
                except queue.Empty:
                    self.send_error(503)
                    return
                stream.arrived.set()
                try:
                    # The default is already open; an explicit held-header
                    # plan exercises cancellation before any HTTP response.
                    if not stream.headers.wait(8):
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.flush()
                    stream.opened.set()
                    while True:
                        try:
                            data, sent = stream.queue.get(timeout=12)
                        except queue.Empty:
                            break
                        if data is None:
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                            break
                        try:
                            self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
                            self.wfile.flush()
                        finally:
                            sent.set()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                self.close_connection = True

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 4)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.release_streams)
        self.env["ZARYA_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        self.env.pop("ZARYA_TRACE", None)

    def release_streams(self):
        for stream in self.all_streams:
            stream.finish()

    def stream(self, hold_headers=False):
        plan = Stream(hold_headers)
        self.all_streams.append(plan)
        self.plans.put(plan)
        return plan

    def start(self, *args):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*args)
        self.expect(app, "local history")
        return app

    def opened(self, stream):
        self.assertTrue(stream.opened.wait(5), "model request did not reach loopback server")

    def completed_answer(self, stream, text):
        self.opened(stream)
        stream.send(wire.answer(text))
        stream.finish()

    def session_bytes(self):
        return b"\n".join(path.read_bytes() for path in self.files())

    def test_live_phases_rate_and_single_clean_answer(self):
        import console
        captured = []
        old_feed = console.Grid.feed
        def capture(grid, data):
            captured.append(data)
            return old_feed(grid, data)

        first, second = self.stream(), self.stream()
        with patch.object(console.Grid, "feed", capture):
            app = self.start()
            app.key("Проверь данные\r")
            self.opened(first)
            self.assertEqual(self.progress_headers, ["1"])
            first.send(wire.event({"reasoning_content": SECRET + "\x1b[6n", "zarya_tokens": 10,
                                   "untrusted_metadata": SERVER_TEXT}))
            self.expect(app, "Thinking")
            self.expect(app, "Esc stop")
            # Rate samples need to be separated by at least 300 ms.
            threading.Event().wait(0.4)
            first.send(wire.event({"reasoning_content": "more-hidden", "zarya_tokens": 35}))
            self.expect(app, lambda screen: bool(re.search(r"\b(?:[1-9]\d*)(?:\.\d+)?\s+tok/s\b", screen)))
            rate = float(re.search(r"\b([1-9]\d*(?:\.\d+)?)\s+tok/s\b", app.screen()).group(1))
            self.assertGreater(rate, 5.0)
            self.assertLess(rate, 200.0)  # 25 cumulative tokens over ~0.4 s.
            self.assertIn("35 tok", app.screen())
            self.expect(app, lambda screen: bool(re.search(r"\b\d+(?:\.\d+)?s\b", screen)))
            # The engine buffers arguments until parsing is complete. Its
            # draft count resets for each call, its output ID count does not.
            threading.Event().wait(0.4)
            first.send(wire.event({"tool_progress": {"name": "read", "index": 0,
                                                      "tokens": 71, "draft_tokens": 32}}))
            self.expect(app, lambda screen: "Writing" in screen and "71 tok" in screen and "tok/s" in screen)
            call = agent.function(0, "read-private", "read", json.dumps({"path": ARGUMENT}))
            first.send(wire.event({"tool_calls": [call]}))
            first.send(agent.TOOL_END + wire.DONE)
            first.finish()
            self.opened(second)
            second.send(wire.event({"content": FINAL[:12], "zarya_tokens": 1}))
            self.expect(app, "Answering")
            second.send(wire.event({"content": FINAL[12:], "zarya_tokens": 2}) + wire.STOP + wire.DONE)
            second.finish()
            self.expect(app, FINAL)
            self.finish(app)
        output = "".join(captured)
        self.assertEqual(output.count(FINAL), 1, output)
        self.assertNotIn(SECRET, output)
        self.assertNotIn("more-hidden", output)
        self.assertNotIn(ARGUMENT, output)
        self.assertNotIn(SERVER_TEXT, output)
        self.assertNotIn("\x1b[6n", output)
        records = [row for path in self.files() for row in fixture.messages(path)]
        self.assertEqual(sum(row.get("content") == FINAL for row in records), 1)

    def test_language_switch_localizes_live_progress_without_reasoning(self):
        import console
        captured = []
        old_feed = console.Grid.feed

        def capture(grid, data):
            captured.append(data)
            return old_feed(grid, data)

        self.env["ZARYA_TUI"] = "0"
        first = self.stream()
        with patch.object(console.Grid, "feed", capture):
            app = self.start()
            app.key("/lang en\r")
            self.expect(app, "The interface speaks English now")
            app.key("/lang ru\r")
            self.expect(app, "Интерфейс теперь на русском")
            self.assertFalse(self.live_requests)
            app.key("Проверь локализацию\r")
            self.opened(first)
            first.send(wire.event({"reasoning_content": SECRET + "\x1b[6n", "zarya_tokens": 10}))
            self.expect(app, "Думаю")
            self.expect(app, "Esc остановить")
            threading.Event().wait(0.4)
            first.send(wire.event({"reasoning_content": "more-hidden-ru", "zarya_tokens": 35}))
            self.expect(app, lambda screen: "Думаю" in screen and "35 tok" in screen and
                        bool(re.search(r"\b(?:[1-9]\d*)(?:\.\d+)?\s+tok/s\b", screen)))
            self.expect(app, "Esc остановить")
            first.send(wire.event({"content": FINAL}) + wire.STOP + wire.DONE)
            first.finish()
            self.expect(app, FINAL)
            self.finish(app)
        output = "".join(captured)
        self.assertNotIn(SECRET, output)
        self.assertNotIn("more-hidden-ru", output)
        self.assertNotIn("\x1b[6n", output)
        self.assertEqual(len(self.live_requests), 1)
        self.assertEqual(self.live_requests[0]["messages"][-1]["content"], "Проверь локализацию")

    def test_escape_cancels_silent_server_then_new_task_and_resume_work(self):
        silent, next_task, resumed = self.stream(), self.stream(), self.stream()
        app = self.start()
        app.key("Молчаливый запрос\r")
        self.opened(silent)
        self.expect(app, "Esc stop")
        app.key("\x1b")
        self.expect(app, "Generation cancelled")
        silent.finish()
        app.key("Новая задача\r")
        self.completed_answer(next_task, "Ответ после отмены")
        self.expect(app, "Ответ после отмены")
        paths = self.files()
        self.assertEqual(len(paths), 1)
        name = paths[0].name
        app.key("/new\r")
        self.expect(app, lambda screen: screen.count("local history") >= 2)
        app.key("/resume " + name + "\r")
        self.expect(app, lambda screen: screen.count("local history") >= 3)
        app.key("После восстановления\r")
        self.completed_answer(resumed, "История доступна")
        self.expect(app, "История доступна")
        self.assertIn("Новая задача", str(self.live_requests[-1]["messages"]))
        self.assertIn(CANCELLED_ROW, [m.get("content") for m in self.live_requests[-1]["messages"] if m["role"] == "user"])
        self.finish(app)

    def test_escape_cancels_before_headers_and_discards_queued_input(self):
        pending = self.stream(hold_headers=True)
        follow = self.stream()
        queued = "queued-before-headers-must-not-be-sent"
        late = "late-preheader-answer-must-not-be-saved"
        app = self.start()
        app.key("Запрос до заголовков\r")
        self.assertTrue(pending.arrived.wait(5), "loopback server did not receive the request")
        self.assertFalse(pending.opened.is_set(), "fixture sent headers before cancellation")
        self.expect(app, "Esc stop")
        app.key(queued + "\r")
        threading.Event().wait(0.15)
        self.assertEqual(len(self.live_requests), 1)
        app.key("\x1b")
        self.expect(app, "Generation cancelled")
        self.assertTrue(app.alive(), app.screen())
        self.assertFalse(pending.opened.is_set())
        # Release a valid late reply after cancellation. The client must not
        # publish it or insert it into the following request/session.
        pending.queue.put((wire.event({"content": late}) + wire.STOP + wire.DONE, threading.Event()))
        pending.finish()
        app.key("Новая задача после заголовков\r")
        self.completed_answer(follow, "Ответ после ожидания")
        self.expect(app, "Ответ после ожидания")
        self.assertEqual(len(self.live_requests), 2)
        messages = self.live_requests[-1]["messages"]
        self.assertEqual(messages[-1]["content"], "Новая задача после заголовков")
        self.assertNotIn(queued, str(messages))
        self.assertNotIn(late, str(messages))
        self.assertIn(CANCELLED_ROW, [m.get("content") for m in messages if m["role"] == "user"])
        self.finish(app)
        self.assertNotIn(queued.encode(), self.session_bytes())
        self.assertNotIn(late.encode(), self.session_bytes())

    def test_ctrl_c_cancels_stream_without_saving_partial_deltas(self):
        pending, follow = self.stream(), self.stream()
        app = self.start()
        app.key("Запрос с отменой\r")
        self.opened(pending)
        pending.send(wire.event({"reasoning_content": SECRET, "content": PARTIAL, "zarya_tokens": 2}))
        self.expect(app, "Answering")
        app.key("\x03")
        self.expect(app, "Generation cancelled")
        pending.finish()
        app.key("Продолжить после Ctrl+C\r")
        self.completed_answer(follow, "Готово после Ctrl+C")
        self.expect(app, "Готово после Ctrl+C")
        self.finish(app)
        self.assertNotIn(PARTIAL.encode(), self.session_bytes())
        self.assertNotIn(SECRET.encode(), self.session_bytes())
        self.assertNotIn(PARTIAL, str(self.live_requests[-1]["messages"]))
        self.assertIn(CANCELLED_ROW, [m.get("content") for m in self.live_requests[-1]["messages"] if m["role"] == "user"])

    def test_cancelled_partial_tool_call_never_writes_even_if_server_finishes_late(self):
        pending, follow = self.stream(), self.stream()
        app = self.start()
        app.key("Прервать инструмент\r")
        self.opened(pending)
        tool = agent.function(0, "late-write", "write", json.dumps({"path": "never-created.txt", "content": ARGUMENT}))
        pending.send(wire.event({"tool_calls": [tool], "reasoning_content": SECRET, "zarya_tokens": 3}))
        self.expect(app, "Writing")
        app.key("\x1b")
        self.expect(app, "Generation cancelled")
        # The server may already observe a closed socket; either outcome must
        # leave the late tool call unexecuted.
        pending.queue.put((agent.TOOL_END + wire.DONE, threading.Event()))
        pending.finish()
        app.key("Следующая задача\r")
        self.completed_answer(follow, "Следующая готова")
        self.expect(app, "Следующая готова")
        self.finish(app)
        self.assertFalse((self.work / "never-created.txt").exists())
        self.assertNotIn(ARGUMENT.encode(), self.session_bytes())
        self.assertNotIn(SECRET.encode(), self.session_bytes())
        self.assertNotIn(ARGUMENT, str(self.live_requests[-1]["messages"]))

    def test_redirected_interactive_has_no_live_terminal_sequences_or_reasoning(self):
        # Existing basic HTTP fixture is sufficient here: only the ConPTY
        # tests above require an explicitly held-open response.
        stream = self.stream()
        def serve():
            self.opened(stream)
            stream.send(wire.answer("Обычный вывод"))
            stream.finish()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        out, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="привет\n/exit\n")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(out.splitlines(), ["Обычный вывод"])
        self.assertNotIn("\x1b", out + err)
        self.assertNotIn(wire.HIDDEN, out + err)
        self.assertNotIn("Esc stop", out + err)
        self.assertNotIn("tok/s", out + err)


    def test_headless_task_has_no_live_terminal_sequences_or_reasoning(self):
        stream = self.stream()
        def serve():
            self.opened(stream)
            stream.send(wire.answer("Ответ без терминала"))
            stream.finish()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        out, err = wire.Chat.client(self, "--no-session", "-p", "-", stdin="вопрос")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(out.splitlines(), ["Ответ без терминала"])
        self.assertNotIn("\x1b", out + err)
        self.assertNotIn(wire.HIDDEN, out + err)
        self.assertNotIn("Esc stop", out + err)
        self.assertNotIn("tok/s", out + err)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Live.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
