# SPDX-License-Identifier: Apache-2.0
"""Exercise local HTTPS permissions using .invalid hosts and a Windows ConPTY.

    python -B -X utf8 core/test/native_network.py path/to/zarya.exe

No DNS or external network is needed: allowed .invalid hosts must fail locally.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_terminal as tty


CODE = re.compile(r"Network code:\s*([0-9]{6})")


def fetch(host, **extra):
    return {"url": f"https://{host}/document", "why": "Read the reference", **extra}


def call(key, args):
    return wire.http(agent.call(key, "fetch", args))


def tool_names(body):
    return {t["function"]["name"] for t in body.get("tools", [])}


class Network(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    tearDown = wire.Chat.tearDown

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_TRACE", None)

    def start(self, *flags):
        app = self.terminal(*flags)
        self.expect(app, "ZARYA")
        return app

    def run_task(self, app, name, calls):
        for i, args in enumerate(calls):
            self.responses.append(call(f"{name}-{i}", args))
        self.responses.append(wire.http(wire.answer(f"finished-{name}")))
        at = len(self.requests)
        app.key(f"/build {name}\r")
        self.expect(app, lambda _: len(self.requests) >= at + 1)
        return at

    def challenge(self, app, count=1):
        self.expect(app, lambda screen: len(CODE.findall(screen)) >= count)
        return CODE.findall(app.screen())[-1]

    def choose(self, app, choice, count=1):
        code = self.challenge(app, count)
        app.key(f"{choice}{code}\r")
        return code

    def finished(self, app, name):
        self.expect(app, f"finished-{name}")
        self.assertFalse(self.responses)

    def response(self, index):
        body = self.requests[index][2]
        row = body["messages"][-1]
        self.assertEqual(row["role"], "tool")
        return row["content"]

    def test_project_grant_persists_until_revoked_across_processes(self):
        host = "project-grant.invalid"
        app = self.start()
        at = self.run_task(app, "grant", [fetch(host)])
        self.assertIn("fetch", tool_names(self.requests[at][2]))
        challenge = self.choose(app, 3)
        self.finished(app, "grant")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.assertNotIn(challenge, json.dumps([body for _, _, body in self.requests], ensure_ascii=False))
        self.finish(app)

        app = self.start()
        at = self.run_task(app, "reused", [fetch(host)])
        self.finished(app, "reused")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.assertNotRegex(app.screen(), CODE)
        app.key(f"/network revoke {host}\r")
        self.expect(app, "Project")
        self.finish(app)

        app = self.start()
        at = self.run_task(app, "revoked", [fetch(host)])
        self.choose(app, 0)
        self.finished(app, "revoked")
        self.assertIn("denied", self.response(at + 1).lower())
        self.finish(app)

    def test_session_revoke_and_clear_reset_task_and_session_grants(self):
        host = "session-host.invalid"
        app = self.start()
        app.key(f"/network session {host}\r")
        self.expect(app, host)
        at = self.run_task(app, "session", [fetch(host)])
        self.finished(app, "session")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.assertNotRegex(app.screen(), CODE)
        previous = app.screen().count("Project")
        app.key(f"/network revoke {host}\r")
        self.expect(app, lambda screen: screen.count("Project") > previous)
        at = self.run_task(app, "after-revoke", [fetch(host)])
        self.choose(app, 4)
        self.finished(app, "after-revoke")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        app.key("/network clear\r")
        self.expect(app, "Network permissions cleared")
        at = self.run_task(app, "after-clear", [fetch(host)])
        self.choose(app, 0, count=2)
        self.finished(app, "after-clear")
        self.assertIn("denied", self.response(at + 1).lower())
        self.finish(app)

    def test_once_does_not_grant_a_second_download_in_same_task(self):
        host = "once-host.invalid"
        app = self.start()
        at = self.run_task(app, "once", [fetch(host), fetch(host)])
        self.choose(app, 1)
        self.expect(app, lambda _: len(self.requests) >= at + 2)
        self.choose(app, 0, count=2)
        self.finished(app, "once")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.assertIn("denied", self.response(at + 2).lower())
        self.finish(app)

    def test_clear_removes_project_permission_for_next_process(self):
        host = "cleared-project.invalid"
        app = self.start()
        at = self.run_task(app, "persist", [fetch(host)])
        self.choose(app, 3)
        self.finished(app, "persist")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        app.key("/network clear\r")
        self.expect(app, "Network permissions cleared")
        self.finish(app)
        app = self.start()
        at = self.run_task(app, "cleared", [fetch(host)])
        self.choose(app, 0)
        self.finished(app, "cleared")
        self.assertIn("denied", self.response(at + 1).lower())
        self.finish(app)

    def test_denial_is_cached_for_task_but_expires_on_next_task(self):
        host = "denied-host.invalid"
        app = self.start()
        at = self.run_task(app, "denials", [fetch(host), fetch(host)])
        self.choose(app, 0)
        self.finished(app, "denials")
        self.assertIn("denied", self.response(at + 1).lower())
        self.assertIn("denied", self.response(at + 2).lower())
        self.assertEqual(len(CODE.findall(app.screen())), 1)
        at = self.run_task(app, "next", [fetch(host)])
        self.choose(app, 1, count=2)
        self.finished(app, "next")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.finish(app)

    def test_group_only_covers_explicit_hosts_and_expires(self):
        app = self.start()
        at = self.run_task(app, "group", [fetch("origin.invalid", related_hosts=["cdn.invalid"]),
                                           fetch("cdn.invalid"), fetch("sub.cdn.invalid")])
        self.choose(app, 5)
        self.expect(app, lambda _: len(self.requests) >= at + 3)
        self.choose(app, 0, count=2)
        self.finished(app, "group")
        self.assertIn("Reserved .invalid domain", self.response(at + 1))
        self.assertIn("Reserved .invalid domain", self.response(at + 2))
        self.assertIn("denied", self.response(at + 3).lower())
        at = self.run_task(app, "expired", [fetch("cdn.invalid")])
        self.choose(app, 0, count=3)
        self.finished(app, "expired")
        self.assertIn("denied", self.response(at + 1).lower())
        self.finish(app)

    def test_existing_destination_never_overwritten(self):
        target = self.work / "existing.txt"
        target.write_bytes(b"keep existing contents")
        app = self.start()
        app.key("/network session existing.invalid\r")
        self.expect(app, "existing.invalid")
        at = self.run_task(app, "existing", [fetch("existing.invalid", path="existing.txt")])
        self.finished(app, "existing")
        self.assertIn("requires a new regular project file", self.response(at + 1))
        self.assertEqual(target.read_bytes(), b"keep existing contents")
        self.finish(app)

    def test_missing_parent_never_creates_a_directory_or_prompts(self):
        app = self.start()
        at = self.run_task(app, "missing", [fetch("no-dir.invalid", path="missing/file.txt")])
        self.finished(app, "missing")
        self.assertIn("requires a new regular project file", self.response(at + 1))
        self.assertFalse((self.work / "missing").exists())
        self.assertNotRegex(app.screen(), CODE)
        self.finish(app)

    def test_wrong_challenge_cannot_create_a_project_permission(self):
        app = self.start()
        at = self.run_task(app, "wrong", [fetch("wrong-code.invalid")])
        code = self.challenge(app)
        wrong = (int(code) + 1) % 1000000
        app.key(f"3{wrong:06d}\r")
        self.finished(app, "wrong")
        self.assertIn("denied", self.response(at + 1))
        self.assertFalse(list((self.home / "network").glob("*.json")))
        self.finish(app)

    def test_corrupt_project_grant_never_authorizes_or_gets_overwritten(self):
        host = "damaged.invalid"
        app = self.start()
        self.run_task(app, "create", [fetch(host)])
        self.choose(app, 3)
        self.finished(app, "create")
        self.finish(app)
        store, = (self.home / "network").glob("*.json")
        saved = json.loads(store.read_bytes())
        self.assertEqual(saved["https_get"], [host])
        saved["project"] += "-other"
        corrupt = json.dumps(saved).encode()
        store.write_bytes(corrupt)
        app = self.start()
        at = self.run_task(app, "mismatch", [fetch(host)])
        self.choose(app, 3)
        self.finished(app, "mismatch")
        self.assertIn("denied", self.response(at + 1))
        self.assertEqual(store.read_bytes(), corrupt)
        self.finish(app)

    def test_tty_scoped_and_readonly_never_offer_fetch(self):
        for flags in (("--allow-write", self.file), ("--read-only",)):
            with self.subTest(flags=flags):
                app = self.start(*flags)
                at = self.run_task(app, "restricted", [fetch("scoped.invalid")])
                self.finished(app, "restricted")
                self.assertNotIn("fetch", tool_names(self.requests[at][2]))
                self.assertTrue(self.response(at + 1).startswith("error:"))
                self.assertNotRegex(app.screen(), CODE)
                self.finish(app)

    def test_intent_review_does_not_offer_fetch_before_approval(self):
        app = self.start()
        at = len(self.requests)
        self.responses.extend([call("forged", fetch("intent.invalid")), wire.http(wire.answer("Intent proposal"))])
        app.key("/intent inspect first\r")
        self.expect(app, "/approve")
        self.assertNotIn("fetch", tool_names(self.requests[at][2]))
        self.assertTrue(self.response(at + 1).startswith("error:"))
        self.assertNotRegex(app.screen(), CODE)
        app.key("/cancel\r")
        self.finish(app)
        self.assertFalse(self.responses)

    def test_redirected_headless_and_private_do_not_expose_fetch(self):
        for flags, data in ((("--interactive", "--no-session"), b"/build task\n/exit\n"),
                            (("-p", "-", "--no-session"), b"task"),
                            (("--private", "-p", "-"), b"task")):
            with self.subTest(flags=flags):
                at = len(self.requests)
                self.responses.extend([call("forged", fetch("piped.invalid")), wire.http(wire.answer("done"))])
                process = subprocess.run([self.exe, *flags], cwd=self.work, env=self.env, input=data,
                                         capture_output=True, timeout=12)
                self.assertGreater(len(self.requests), at)
                self.assertNotIn("fetch", tool_names(self.requests[at][2]))
                if "--private" not in flags:
                    self.assertEqual(process.returncode, 0, process.stderr)
                    self.assertEqual(len(self.requests), at + 2)
                    self.assertTrue(self.response(at + 1).startswith("error:"))
                else:
                    self.assertNotEqual(process.returncode, 0)
                    self.assertEqual(len(self.requests), at + 1)
                self.responses.clear()

    def test_fetch_in_mixed_batch_never_executes(self):
        first = agent.function(0, "read", "read", json.dumps({"path": self.file}))
        second = agent.function(1, "fetch", "fetch", json.dumps(fetch("batch.invalid")))
        self.responses.append(wire.http(wire.event({"tool_calls": [first, second]}) + agent.TOOL_END + wire.DONE))
        app = self.start()
        app.key("/build mixed\r")
        self.expect(app, lambda _: not app.alive() or len(self.requests) > 1)
        self.assertNotRegex(app.screen(), CODE)
        self.assertEqual((self.work / self.file).read_bytes(), 'before\r\nneedle.[x] 🐈\r\nafter'.encode())
        if app.alive():
            self.finish(app)
        self.responses.clear()


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Network.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
