# SPDX-License-Identifier: Apache-2.0
"""Exercise an installed, standalone Blood chat client against a local SSE fixture.

    python -B core/test/blood_chat.py out/chat41/zarya-chat.exe
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest


def event(delta, finish=None):
    data = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return b"data: " + json.dumps(data, ensure_ascii=False).encode() + b"\r\n\r\n"


DONE = b"data: [DONE]\r\n\r\n"
STOP = event({}, "stop")
HIDDEN = "hidden-reasoning-никому"


def answer(text):
    mid = len(text) // 2
    return (event({"reasoning_content": HIDDEN}) + event({"content": text[:mid]})
            + event({"content": text[mid:]}) + STOP + DONE)


def http(body, headers=None, status="200 OK"):
    if headers is None:
        headers = f"Content-Length: {len(body)}"
    return (f"HTTP/1.1 {status}\r\nContent-Type: text/event-stream\r\n"
            f"Connection: close\r\n{headers}\r\n\r\n").encode() + body


def chunked(body):
    # Split even multibyte scalars on the wire, independent of TCP segmentation.
    chunks = b"".join(b"1\r\n" + bytes([b]) + b"\r\n" for b in body)
    return http(chunks + b"0\r\nX-End: yes\r\n\r\n", "Transfer-Encoding: chunked")


class Chat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="zarya chat ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home, self.work = self.root / "home", self.root / "проект"
        self.home.mkdir()
        self.work.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.upper().startswith(("ZARYA_", "LUA_"))}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), ZARYA_HOME=str(self.home),
                        TEMP=tmp.name, TMP=tmp.name, TMPDIR=tmp.name)
        self.requests = []
        self.responses = []
        self.connections = 0
        case = self

        class Model(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                case.connections += 1

            def log_message(self, *_):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                case.requests.append((self.path, self.headers, json.loads(raw)))
                response = case.responses.pop(0) if case.responses else http(answer("ok"))
                self.wfile.write(response)

        server = HTTPServer(("127.0.0.1", 0), Model)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.env["ZARYA_URL"] = f"http://127.0.0.1:{self.port}/v1"

    def tearDown(self):
        # Catch stray probes or attempts to follow an HTTP redirect with GET.
        self.assertEqual(self.connections, len(self.requests))

    def client(self, *args, stdin=b"", code=0):
        if isinstance(stdin, str):
            stdin = stdin.encode()
        p = subprocess.run([self.exe, *args], input=stdin, capture_output=True,
                           cwd=self.work, env=self.env, timeout=12)
        # Keep evidence of the failed exchange without copying prompts,
        # source files, tool arguments or model responses into CI logs.
        if p.returncode != code:
            self.fail(f"client exit {p.returncode}, expected {code}; connections={self.connections}, "
                      f"requests={len(self.requests)}, queued={len(self.responses)}, "
                      f"stderr tail={p.stderr[-300:]!r}, stdout bytes={len(p.stdout)}")
        out, err = p.stdout.decode(), p.stderr.decode()
        self.assertNotIn(HIDDEN, out + err)
        if code:
            self.assertTrue(err.strip())
        return out, err

    def test_help_version_and_unsupported_options(self):
        url = self.env.pop("ZARYA_URL")
        self.assertIn("-p", self.client("--help")[0])
        self.assertIn("zarya-chat", self.client("--version")[0])
        self.client("-p", "no server", code=1)
        self.env["ZARYA_URL"] = url
        for option in ("--json", "--resume", "-r", "--continue", "-c", "--anywhere", "--trust-project",
                       "--protect", "--host-checkpoints", "--iterations", "--stop", "--unload",
                       "--unknown", "-p", "-m", "--effort"):
            with self.subTest(option=option):
                self.client(option, stdin="should not be sent\n", code=1)
        self.client("--allow", str(self.work), "-p", "no access", code=1)
        self.client("--allow-write", "a.txt", "-p", "no access", code=1)
        self.client("--compare", "base", "latest", code=1)
        self.client("--extract", "id", "recovered", code=1)
        self.assertEqual(self.requests, [])

    def test_invalid_configuration_does_not_contact_the_server(self):
        url = self.env["ZARYA_URL"]
        for invalid in (f"https://127.0.0.1:{self.port}/v1", f"http://user@127.0.0.1:{self.port}",
                        "http://127.0.0.1:0", "localhost:65536", "127.0.0.1",
                        url + "/../admin", url + "?token=secret", url + "/%0a", url + "\r\nX: bad"):
            with self.subTest(url=invalid):
                self.env["ZARYA_URL"] = invalid
                self.client("-p", "offline", code=1)
        self.env["ZARYA_URL"] = url
        for flag, bad in (("-m", "</model>"), ("--model", "a\nb"), ("--effort", "bad value")):
            self.client(flag, bad, "-p", "offline", code=1)
        self.client("-p", "-", stdin=b"\xff", code=1)
        for limit in ("0", "invalid", "1"):
            self.env["ZARYA_CONTEXT"] = limit
            self.client("-p", "offline", code=1)
        self.assertEqual(self.requests, [])

    def test_bounded_input_distinguishes_invalid_utf8_and_eof(self):
        self.assertEqual(self.client()[0], "")
        self.client(stdin=b"\xff\nignored\n", code=1)
        self.client(stdin=b"\xf0\x9f", code=1)
        limit = 16 * 1024 * 1024
        full = b" " * limit
        # Blank lines do not prompt the model. The CRLF itself is outside
        # the line limit, and an oversized line must not become a quiet EOF.
        self.client(stdin=full + b" \r\nignored\n", code=1)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.client(stdin=full + b"\r\nok\n")[0].strip(), "ok")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0][2]["messages"][-1]["content"], "ok")
        # -p - counts all bytes. An exact-limit task reaches the context
        # check, while one extra byte fails earlier when reading stdin.
        self.env["ZARYA_CONTEXT"] = "1"
        _, context = self.client("-p", "small", code=1)
        _, exact = self.client("-p", "-", stdin=full, code=1)
        _, too_long = self.client("-p", "-", stdin=full + b"\n", code=1)
        self.assertEqual(exact, context)
        self.assertNotEqual(too_long, context)
        self.assertEqual(len(self.requests), 1)

    def test_cli_stdin_and_chunked_unicode(self):
        self.env.update(ZARYA_URL=f"localhost:{self.port}/local/v1///", ZARYA_CONTEXT="4096",
                        ZARYA_MODEL="overridden", ZARYA_EFFORT="low")
        text = 'Как "это" работает? 🐈\r\n\r\nВторая строка\\\n'
        model = 'Заря "local"'
        self.responses.append(chunked(answer("Готово 🐈")))
        out, _ = self.client("--incognito", "--chat", "-m", model, "--effort", "high",
                             "-p", "-", stdin=text)
        self.assertEqual(out.strip(), "Готово 🐈")
        (path, headers, body), = self.requests
        self.assertEqual(path, "/local/v1/chat/completions")
        self.assertEqual(headers["Host"], f"localhost:{self.port}")
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertEqual(body["model"], model)
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertTrue(body["stream"])
        self.assertTrue(0 < body["max_tokens"] < 4096)
        self.assertNotIn("tools", body)
        system, user = body["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn(model, system["content"])
        self.assertEqual(user, {"role": "user", "content": text})

    def test_private_language_switches_locally_without_persistence_or_model(self):
        self.env["ZARYA_LANG"] = "en"
        settings = self.home / "settings.json"
        original = b'{"lang":"ru","other":"keep"}\n'
        settings.write_bytes(original)
        out, err = self.client("--private", stdin=(
            "/help\n/lang ru\n/help\n/lang English\n/help\n/exit\n"))
        self.assertEqual(out, "")
        self.assertIn("Интерфейс теперь на русском", err)
        self.assertIn("The interface speaks English now", err)
        self.assertIn("язык интерфейса", err.lower())
        self.assertIn("interface language", err.lower())
        self.assertEqual(self.requests, [])
        self.assertEqual(settings.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["settings.json"])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_private_never_sends_image_commands_as_messages(self):
        out, err = self.client("--private", stdin="/image sensitive-private-name.png\n/IMAGE off\n/exit\n")
        self.assertEqual(out, "")
        self.assertEqual(err.count("only at the project prompt"), 2)
        self.assertFalse(self.requests)
        self.assertNotIn("sensitive-private-name", err)

    def test_history_clear_exit_and_private_state(self):
        self.env.update(ZARYA_MODEL="local-test", ZARYA_EFFORT="medium",
                        ZARYA_TRACE=str(self.root / "trace"), ZARYA_PROTECT="1")
        self.responses.extend(http(answer(text)) for text in ("Один", "Два", "Три"))
        out, _ = self.client("--private", stdin="\r\nпервый\r\n \t\nвторой\n/clear\nтретий\n/exit\nлишний\n")
        self.assertEqual(out.splitlines(), ["Один", "Два", "Три"])
        self.assertEqual(len(self.requests), 3)
        history = []
        for path, _, body in self.requests:
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(body["model"], "local-test")
            self.assertEqual(body["reasoning_effort"], "medium")
            self.assertNotIn(HIDDEN, json.dumps(body, ensure_ascii=False))
            system, *messages = body["messages"]
            self.assertEqual(system, self.requests[0][2]["messages"][0])
            history.append(messages)
        first = {"role": "user", "content": "первый"}
        self.assertEqual(history, [[first], [first, {"role": "assistant", "content": "Один"},
                                             {"role": "user", "content": "второй"}],
                                   [{"role": "user", "content": "третий"}]])
        self.client(stdin="новый процесс")
        self.assertEqual(self.requests[-1][2]["messages"][1:], [{"role": "user", "content": "новый процесс"}])
        self.assertEqual(set(self.root.rglob("*")), {self.home, self.work})

    def test_only_embedded_prompt_is_used(self):
        # A relocatable binary must ignore even a prompt placed next to it.
        install = self.root / "bin"
        install.mkdir()
        # Exercise the copied executable on POSIX as well as Windows.
        self.exe = Path(shutil.copy(self.exe, install / self.exe.name))
        self.env["ZARYA_LUA"] = str(self.work / "lua")
        marker = "untrusted-project-instruction"
        for folder in (install, install / "lua", self.work, self.work / "lua", self.home / "lua"):
            folder.mkdir(exist_ok=True)
            (folder / "prompt.lua").write_text(f'error("{marker}")', encoding="utf-8")
        (self.work / "AGENTS.md").write_text(marker, encoding="utf-8")
        out, err = self.client("-p", "--version")
        self.assertEqual(out.strip(), "ok")
        (_, _, body), = self.requests
        system, question = body["messages"]
        self.assertIn("<rules>", system["content"])
        self.assertNotIn("<cwd>", system["content"])
        self.assertNotIn("<tools>", system["content"])
        self.assertNotIn(str(self.work), system["content"])
        self.assertNotIn(marker, out + err + json.dumps(body))
        self.assertEqual(question["content"], "--version")

    def test_no_tool_dispatch_or_continuation_after_incomplete_reply(self):
        args = {"path": "should-not-exist", "content": "no"}
        call = {"index": 0, "id": "one", "type": "function",
                "function": {"name": "write", "arguments": json.dumps(args)}}
        partial = event({"reasoning_content": HIDDEN, "content": "partial"})
        for name, tail in (("eof", b""), ("no finish", DONE), ("length", event({}, "length") + DONE),
                           ("draft", event({"tool_draft": {"text": "write"}}) + STOP + DONE),
                           ("call", event({"tool_calls": [call]}, "tool_calls") + DONE),
                           ("call before stop", event({"tool_calls": [call]}) + STOP + DONE),
                           ("trailing event", STOP + DONE + event({"content": "late"})),
                           ("malformed", b"data: {bad}\n" + STOP + DONE)):
            with self.subTest(case=name):
                before = len(self.requests)
                self.responses.append(http(partial + tail))
                self.client(stdin="первый\nsecond\n", code=1)
                self.assertEqual(len(self.requests), before + 1)
                self.assertFalse((self.work / args["path"]).exists())

    def test_refuses_redirects_and_broken_framing(self):
        data = answer("not accepted")
        size = f"Content-Length: {len(data)}"
        for response in (http(data, f"Location: {self.env['ZARYA_URL']}", "307 Redirect"),
                         http(data, f"Content-Length: {len(data) + 1}"),
                         http(data, f"{size}\r\n{size}"),
                         http(data, f"{size}\r\nTransfer-Encoding: chunked"),
                         http(data, "Content-Encoding: gzip")):
            with self.subTest(head=response.split(b"\r\n\r\n")[0]):
                before = len(self.requests)
                self.responses.append(response)
                self.client("-p", "test", code=1)
                self.assertEqual(len(self.requests), before + 1)

    def test_terminal_controls_cannot_change_the_screen(self):
        text = "Привет 🐈\r\n\x1b]52;c;payload\x07\rX\b\x9b2J\x7f\u202eФиниш"
        self.responses.append(chunked(answer(text)))
        out, _ = self.client("-p", "hello")
        self.assertIn("Привет 🐈\n", out)
        self.assertIn("Финиш", out)
        self.assertFalse(any(c != "\n" and (ord(c) < 32 or 127 <= ord(c) <= 159 or c == "\u202e")
                             for c in out))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Chat.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
