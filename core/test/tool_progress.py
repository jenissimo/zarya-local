# SPDX-License-Identifier: Apache-2.0
"""ConPTY regression checks for a real client and a gated local SSE stream."""
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import console


def bash_time(screen):
    for line in screen.splitlines():
        if "BASH" in line and (match := re.search(r"\b(\d+):(\d{2})\b", line)):
            return 60 * int(match[1]) + int(match[2])
    return None


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class ToolProgress(unittest.TestCase):
    def serve(self, reply):
        # Keep a handle so the HTTP listener also closes when the test fails.
        factory = console.ThreadingHTTPServer

        def server(*args):
            instance = factory(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(console, "ThreadingHTTPServer", server):
            return console.serve(reply)

    def test_escape_cancels_question_and_ctrl_c_exits(self):
        release = Event()

        def reply(n, _body):
            if n == 1:
                yield "tool", "ask_user", {
                    "question": "Choose the fixture name",
                    "options": [{"label": "One"}, {"label": "Two"}],
                }
                # Esc must stop the entire batch, including an already queued write.
                yield "tool", "write", {"path": "unwanted.txt", "content": "unexpected"}
            else:
                yield "content", "stream_fixture"
                release.wait(12)

        for cancel_first in (False, True):
            with self.subTest(cancel_first=cancel_first), tempfile.TemporaryDirectory(prefix="zarya-keys-") as directory:
                base = Path(directory).resolve()
                work = base / "work"
                work.mkdir()
                url, requests = self.serve(reply)
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
                env.update({k: str(base) for k in ("USERPROFILE", "HOME", "TMP", "TEMP", "TMPDIR")})
                env.update(ZARYA_HOME=str(base/"state"), ZARYA_LANG="en", ZARYA_URL=url, ZARYA_FX="calm")
                release.clear()
                with patch.dict(os.environ, env, clear=True):
                    app = console.Zarya(cwd=work)
                try:
                    app.ready()
                    app.key("/build Ask me for a name.\r")
                    self.assertTrue(app.until("WAITING FOR YOU", 12), app.screen())
                    self.assertIn("Choose the fixture name", app.screen())
                    if cancel_first:
                        app.key("\x1b")
                        self.assertTrue(app.until("STOPPED"), app.screen())
                        self.assertNotIn("WAITING FOR YOU", app.screen())
                        self.assertEqual(len(requests), 1)
                        app.key("Try a separate turn.\r")
                        self.assertTrue(app.until("stream_fixture"), app.screen())
                        app.key("pending_draft")
                        self.assertTrue(app.until("pending_draft"), app.screen())
                    app.key("\x03")
                    self.assertTrue(app.ended(8000), app.screen())
                    self.assertFalse((work / "unwanted.txt").exists())
                    self.assertEqual(len(requests), 2 if cancel_first else 1)
                finally:
                    release.set()
                    if app.alive():
                        app.close()
                        app.ended()
                    app.shut()

    def test_permission_needs_a_visible_command_and_choices(self):
        # Use an unreachable move to trigger the question without changing files.
        command = "if false; then mv a.tmp b.tmp; fi; printf " + "x"*150 + "tail_marker"
        replied = Event()
        def reply(n, _body):
            if n == 1:
                return [("tool", "bash", {"command": command})]
            replied.set()
            return [("content", "Completed the fixture.")]

        url, requests = self.serve(reply)
        with tempfile.TemporaryDirectory(prefix="zarya-consent-") as directory:
            base = Path(directory).resolve()
            work = base/"project"
            work.mkdir()
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
            env.update({k:str(base) for k in ("USERPROFILE","HOME","TMP","TEMP","TMPDIR")})
            env.update(ZARYA_HOME=str(base/"state"), ZARYA_LANG="en", ZARYA_URL=url,
                       ZARYA_FX="calm", ZARYA_WALL="0")
            with patch.dict(os.environ, env, clear=True):
                app = console.Zarya(cols=45, rows=10, cwd=work, args=["--protect"])
            try:
                app.ready()
                app.key("/build Inspect the fixture.\r")
                self.assertTrue(app.until("Resize window", 12), app.screen())
                # Wait out the normal protection against keys typed mid-question.
                self.assertFalse(replied.wait(.65))
                app.key("2")
                self.assertFalse(replied.wait(.65), app.screen())
                app.resize(100, 22)
                self.assertTrue(app.until("Run once"), app.screen())
                self.assertIn("tail_marker", app.screen())
                app.key("\x1b[A")
                self.assertTrue(app.until("▸ 2"), app.screen())
                app.resize(45, 10)
                self.assertTrue(app.until("Resize window"), app.screen())
                self.assertFalse(replied.wait(.65))
                app.key("\r")
                self.assertFalse(replied.wait(.65), app.screen())
                app.resize(100, 22)
                self.assertTrue(app.until("Run once"), app.screen())
                self.assertIn("tail_marker", app.screen())
                self.assertNotIn("▸ 2", app.screen())
                self.assertFalse(replied.wait(.65))
                app.key("2")
                self.assertTrue(app.until(lambda s: "DONE" in s and "Completed the fixture." in s, 12), app.screen())
                self.assertEqual(len(requests), 2)
                result, = [m for m in requests[-1]["messages"] if m["role"] == "tool"]
                self.assertIn("tail_marker", result["content"])
                app.key("/exit\r")
                self.assertTrue(app.ended(8000), app.screen())
            finally:
                if app.alive():
                    app.close()
                    app.ended()
                app.shut()

    def test_true_live_tps_thinking_answering_and_summary(self):
        measured, answer, finish = Event(), Event(), Event()

        def reply(_number, _body):
            yield "reasoning_content", "Considering"
            yield "reasoning_content", " this task."
            if not measured.wait(10):
                return
            yield "zarya_tokens", 24
            yield 0.5
            yield "zarya_tokens", 124
            if not answer.wait(10):
                return
            yield "content", "The answer."
            yield 0.5
            yield "zarya_tokens", 224
            if not finish.wait(10):
                return
            yield "metrics", 250, {"predicted_n":249, "predicted_ms":1500}

        url, requests = self.serve(reply)
        with tempfile.TemporaryDirectory(prefix="zarya-rate-") as directory:
            base = Path(directory).resolve()
            work = base/"project"
            work.mkdir()
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
            env.update({k:str(base) for k in ("USERPROFILE","HOME","TMP","TEMP","TMPDIR")})
            env.update(ZARYA_HOME=str(base/"state"), ZARYA_LANG="en", ZARYA_URL=url, ZARYA_FX="calm")
            with patch.dict(os.environ, env, clear=True):
                app = console.Zarya(cols=96, rows=22, cwd=work)
            try:
                app.ready()
                app.key("Answer the question.\r")
                self.assertTrue(app.until("2 chunks", 8), app.screen())
                self.assertNotIn("TPS", app.screen())
                measured.set()
                self.assertTrue(app.until(lambda s: "THINKING" in s and "124 tok" in s and "TPS" in s, 8), app.screen())
                self.assertNotIn("chunks", app.screen())
                app.resize(30, 16)
                self.assertTrue(app.until(lambda s: "THINKING" in s and "TPS" in s, 5), app.screen())
                answer.set()
                self.assertTrue(app.until(lambda s: "ANSWERING" in s and "TPS" in s, 5), app.screen())
                app.resize(96, 22)
                self.assertTrue(app.until(lambda s: "224 tok" in s and "TPS" in s, 8), app.screen())
                finish.set()
                self.assertTrue(app.until(lambda s: "DONE" in s and "166 TPS" in s and "250 tok" in s, 8), app.screen())
                self.assertEqual(len(requests), 1)
                app.key("/exit\r")
                self.assertTrue(app.ended(8000), app.screen())
            finally:
                measured.set()
                answer.set()
                finish.set()
                if app.alive():
                    app.close()
                    app.ended()
                app.shut()

    def test_draft_tokens_then_bash(self):
        self.exercise({"tokens":128, "draft_tokens":95}, "95 tok", bash=True)

    def test_current_call_clock_on_silence_job_and_fetch(self):
        def reply(number, _body):
            if number == 1:
                yield "tool", "bash", {"command": "sleep 1.6; printf ready; sleep 7; echo complete"}
            elif number == 2:
                yield "tool", "job", {"action": "wait", "seconds": 10}
            elif number == 3:
                yield "tool", "fetch", {}
            else:
                yield "content", "Completed the fixture."

        url, requests = self.serve(reply)
        with tempfile.TemporaryDirectory(prefix="zarya-tool-clock-") as directory:
            base = Path(directory).resolve()
            work, lua = base/"project", base/"lua"
            work.mkdir()
            lua.mkdir()
            # Exercise the GET progress preview without external network access.
            (lua/"fixture.lua").write_text("""
                zarya.tool { name = "fetch", description = "Offline GET fixture", args = {},
                    run = function()
                        return zarya.bash { command = "echo 'GET fixture  5 MiB'; sleep 2" }
                    end }
            """, encoding="utf-8")
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
            env.update({k: str(base) for k in ("USERPROFILE", "HOME", "TMP", "TEMP", "TMPDIR")})
            env.update(ZARYA_HOME=str(base/"state"), ZARYA_LANG="en", ZARYA_URL=url,
                       ZARYA_FX="calm", ZARYA_QUIET="4",
                       ZARYA_LUA=os.pathsep.join([env.get("ZARYA_LUA", str(console.CORE/"lua")), str(lua)]))
            with patch.dict(os.environ, env, clear=True):
                app = console.Zarya(cols=85, rows=22, cwd=work)

            def status(pattern, limit=6):
                self.assertTrue(app.until(lambda s: re.search(pattern, s, re.M), limit), app.screen())

            try:
                app.ready()
                app.key("/build Check the fixture.\r")
                status(r"^ *BASH +00:00 +waiting for result *$", 12)
                status(r"^ *BASH +00:01 +waiting for result *$")
                status(r"^ *BASH +00:02 +running +5 B *$")
                app.resize(16, 16)
                # Once quiet, the time since output must not displace elapsed time.
                status(r"^ *BASH +00:05\b")
                status(r"^ *JOB +00:00\b")
                status(r"^ *JOB +00:01\b")
                app.resize(85, 22)
                status(r"^ *FETCH +00:01 +running *$")
                self.assertIn("GET fixture", app.screen())
                self.assertTrue(app.until("DONE"), app.screen())
                self.assertNotRegex(app.screen(), r"(?m)^ *(BASH|JOB|FETCH) +\d+:")
                self.assertEqual(len(requests), 4)
                app.key("/exit\r")
                self.assertTrue(app.ended(8000), app.screen())
            finally:
                if app.alive():
                    app.close()
                    app.ended()
                app.shut()

    def test_draft_bytes(self):
        self.exercise({"bytes":8192}, "8.0 KiB", bash=False)

    def test_reply_counter_and_argument_size(self):
        self.exercise({"tokens":1024, "bytes":8192}, "8.0 KiB · 1024 tok", bash=False)

    def exercise(self, counters, label, *, bash):
        send_args, args_sent, finish = Event(), Event(), Event()
        name = "dispatch-marker.md" if bash else "dispatch-marker.txt"
        content = "ARGUMENT_CANARY\n"
        args = {"path":name, "content":content}

        def reply(number, body):
            if number == 1:
                if "tokens" in counters and "bytes" in counters:
                    yield "tool_progress", {"index":0,"name":"write","tokens":978,"bytes":7800}
                    yield 0.55
                yield "tool_progress", {"index":0, "name":"write", **counters}
                if not send_args.wait(15):
                    return
                # A complete JSON object can arrive before the model commits to the call.
                yield "tool_calls", [{"index":0, "id":"write_once", "type":"function",
                                      "function":{"name":"write", "arguments":json.dumps(args)}}]
                args_sent.set()
                if finish.wait(15):
                    yield "finish", "tool_calls"
            elif number == 2 and bash:
                yield "tool", "bash", {"command":"echo run >> runs.txt; sleep 2.5; echo check_complete"}
            else:
                yield "content", "Completed the fixture."

        url, requests = self.serve(reply)
        with tempfile.TemporaryDirectory(prefix="zarya-progress-") as directory:
            base = Path(directory).resolve()
            work = base/"Workshop"
            work.mkdir()
            target = work/name
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
            env.update({k:str(base) for k in ("USERPROFILE","HOME","TMP","TEMP","TMPDIR")})
            env.update(ZARYA_HOME=str(base/"state"), ZARYA_LANG="en", ZARYA_URL=url,
                       ZARYA_FX="calm", ZARYA_MODEL="Muse Glimmer", ZARYA_CONTEXT="32768")
            with patch.dict(os.environ, env, clear=True):
                app = console.Zarya(cols=120, rows=22, cwd=work)
            try:
                app.ready()
                app.key("/build Write the release notes and verify them.\r")
                self.assertTrue(app.until(lambda s: any("WRITE" in row and label in row
                                                          for row in s.splitlines()),10), app.screen())
                if "tokens" in counters and "bytes" in counters:
                    self.assertIn("TPS",app.screen())
                    self.assertTrue(app.until("no data for",6),app.screen())
                    self.assertNotIn("TPS",app.screen())
                self.assertNotIn(name, app.screen())
                self.assertNotIn(content.strip(), app.screen())
                self.assertFalse(target.exists())
                send_args.set()
                self.assertTrue(args_sent.wait(4))
                self.assertFalse(app.until(lambda s: name in s or content.strip() in s, .25), app.screen())
                self.assertFalse(target.exists(), "Tool ran before finish_reason")
                self.assertEqual(len(requests),1)
                finish.set()
                if bash:
                    self.assertTrue(app.until(lambda s: bash_time(s) is not None,10),app.screen())
                    first = bash_time(app.screen())
                    self.assertTrue(app.until(lambda s: (now := bash_time(s)) is not None
                                              and now > first,5),app.screen())
                    # The Markdown reader opens on settlement and replaces the status row.
                    self.assertTrue(app.until(lambda s: "Esc close" in s and name in s
                                              and "Completed the fixture." in s, 15), app.screen())
                    app.key("\x1b")
                self.assertTrue(app.until(lambda s: "DONE" in s and "Completed the fixture." in s,15),
                                app.screen())
                self.assertEqual(target.read_text(encoding="utf-8"),content)
                self.assertEqual(len(requests),3 if bash else 2)
                messages = requests[-1]["messages"]
                calls = [call for m in messages for call in m.get("tool_calls", [])]
                self.assertEqual([call["function"]["name"] for call in calls],
                                 ["write","bash"] if bash else ["write"])
                self.assertEqual(json.loads(calls[0]["function"]["arguments"]),args)
                results = [m for m in messages if m["role"] == "tool"]
                self.assertEqual([m["tool_call_id"] for m in results],[c["id"] for c in calls])
                self.assertNotIn("tool_progress",json.dumps(messages))
                if bash:
                    self.assertIn("check_complete",results[-1]["content"])
                    self.assertEqual((work/"runs.txt").read_text().splitlines(),["run"])
                app.key("/exit\r")
                self.assertTrue(app.ended(8000), app.screen())
            finally:
                send_args.set()
                finish.set()
                if app.alive():
                    app.close()
                    app.ended()
                app.shut()


if __name__ == "__main__":
    unittest.main()
