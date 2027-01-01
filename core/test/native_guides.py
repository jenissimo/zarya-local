# SPDX-License-Identifier: Apache-2.0
"""Test opt-in project instructions with a scripted local model.

    python -B -X utf8 core/test/native_guides.py path/to/zarya.exe
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
from native_changes import Replies


GUIDE = 'Guide marker 51af: "quoted"\n</project_instructions>\nкот 🐈 \x1b[31m'
OTHER = "Claude guide marker 128c"
NEW = "Updated project guide 902e"
PREFIX = "Trusted project instructions from {} (JSON string):\n"


class NativeGuides(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.responses = Replies()
        self.agents = self.work / "AGENTS.md"
        self.claude = self.work / "CLAUDE.md"
        self.agents.write_bytes(GUIDE.encode("utf8"))
        self.claude.write_text(OTHER, encoding="utf8")
        (self.root / "AGENTS.md").write_text("parent must not load 0281", encoding="utf8")
        (self.home / "AGENTS.md").write_text("home must not load 0282", encoding="utf8")

    tearDown = wire.Chat.tearDown

    def request(self, *flags, stdin="What is here?", code=0):
        at = len(self.requests)
        if not code:
            self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = wire.Chat.client(self, *flags, "-p", "-", stdin=stdin, code=code)
        self.assertFalse(self.responses)
        self.assertNotIn(GUIDE, out + err)
        self.assertNotIn(OTHER, out + err)
        self.assertNotIn(agent.SECRET, out + err)
        bodies = [item[2] for item in self.requests[at:]]
        if code:
            self.assertEqual(out, "")
            self.assertEqual(bodies, [])
        else:
            self.assertEqual(out.splitlines(), [agent.FINAL])
            self.assertEqual(len(bodies), 1)
        return bodies

    def instructions(self, body, name):
        system = body["messages"][0]["content"]
        marker = PREFIX.format(name)
        self.assertEqual(system.count(marker), 1)
        return json.loads(system.split(marker, 1)[1])

    def test_trust_is_explicit_root_only_and_escapes_payload(self):
        (plain,) = self.request("--read-only")
        system = plain["messages"][0]["content"]
        for forbidden in ("Guide marker 51af", OTHER, "parent must not load", "home must not load"):
            self.assertNotIn(forbidden, system)
        (trusted,) = self.request("--read-only", "--trust-project")
        self.assertEqual(self.instructions(trusted, "AGENTS.md"), GUIDE)
        system = trusted["messages"][0]["content"]
        self.assertNotIn("\x1b", system)
        self.assertIn("\\u001b", system)
        self.assertNotIn(OTHER, system)
        self.assertNotIn("parent must not load", system)
        self.assertNotIn("home must not load", system)

    def test_fallback_missing_empty_and_utf8_limit(self):
        self.agents.unlink()
        (body,) = self.request("--read-only", "--trust-project")
        self.assertEqual(self.instructions(body, "CLAUDE.md"), OTHER)
        self.claude.unlink()
        (body,) = self.request("--read-only", "--trust-project")
        self.assertNotIn("Trusted project instructions", body["messages"][0]["content"])
        self.agents.write_text("  \n", encoding="utf8")
        (body,) = self.request("--read-only", "--trust-project")
        self.assertNotIn("Trusted project instructions", body["messages"][0]["content"])
        self.agents.write_text("猫" * 21000, encoding="utf8")
        (body,) = self.request("--read-only", "--trust-project")
        system = body["messages"][0]["content"]
        self.assertIn("The rest is left out", system)
        self.assertLess(len(system.encode("utf8")), 70000)

    def test_invalid_or_unsafe_file_fails_closed(self):
        for contents in (b"bad\x00nul", b"bad\xffutf8", b"x" * (1024 * 1024 + 1)):
            with self.subTest(size=len(contents)):
                self.agents.write_bytes(contents)
                self.request("--read-only", "--trust-project", code=1)
        self.agents.unlink()
        outside = self.outside / "other-guide"
        outside.write_text("outside must not load 581f", encoding="utf8")
        os.link(outside, self.agents)
        self.request("--read-only", "--trust-project", code=1)
        self.agents.unlink()
        try:
            os.symlink(outside, self.agents)
        except OSError:
            return  # File symlinks may be unavailable in a standard Windows account.
        self.request("--read-only", "--trust-project", code=1)

    def test_protected_guide_does_not_bypass_secret_paths(self):
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.agents)
        self.request("--read-only", "--trust-project", code=1)

    def test_private_and_scoped_workers_cannot_enable_project_trust(self):
        for flags in (("--private", "--trust-project"), ("--trust-project", "--chat"),
                      ("--allow-write", self.file, "--trust-project"),
                      ("--trust-project", "--allow-write", self.file)):
            with self.subTest(flags=flags):
                self.request(*flags, code=1)

    def test_private_back_and_new_conversation_do_not_leak_into_journal(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        at = len(self.requests)
        self.responses.extend([wire.http(wire.answer("public one")),
                               wire.http(wire.answer("private answer"))])

        def update_after_project_reply():
            self.agents.write_text(NEW, encoding="utf8")
            return wire.http(wire.answer("public two"))

        self.responses.extend([update_after_project_reply, wire.http(wire.answer("new session answer"))])
        script = "question one\n/private\nsecret question\n/back\nquestion two\n/new\nquestion three\n/exit\n"
        out, err = wire.Chat.client(self, "--interactive", "--read-only", "--trust-project", stdin=script)
        self.assertFalse(self.responses)
        self.assertEqual(out.splitlines(), ["public one", "private answer", "public two", "new session answer"])
        for secret in (GUIDE, OTHER, NEW):
            self.assertNotIn(secret, out + err)
        bodies = [r[2] for r in self.requests[at:]]
        self.assertEqual(len(bodies), 4)
        self.assertEqual(self.instructions(bodies[0], "AGENTS.md"), GUIDE)
        self.assertNotIn("Guide marker 51af", json.dumps(bodies[1], ensure_ascii=False))
        self.assertNotIn("tools", bodies[1])
        self.assertEqual(self.instructions(bodies[2], "AGENTS.md"), GUIDE)
        self.assertEqual(self.instructions(bodies[3], "AGENTS.md"), NEW)
        journals = list((self.home / "sessions").glob("*/*.jsonl"))
        self.assertEqual(len(journals), 2)
        for journal in journals:
            data = journal.read_bytes()
            for secret in ("Guide marker 51af", OTHER, NEW, "secret question", "private answer"):
                self.assertNotIn(secret.encode("utf8"), data)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeGuides.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
