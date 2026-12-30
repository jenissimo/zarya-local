# SPDX-License-Identifier: Apache-2.0
"""Exercise interactive /diff against protected checkpoints and live files.

    python -B -X utf8 core/test/native_diff.py path/to/zarya.exe

The local model is scripted. /diff itself must not call it or change the
project or checkpoint store. No Git or other subprocess is used for the diff.
"""
from hashlib import sha256
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes


class NativeDiff(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.env.pop("ZARYA_TRACE", None)
        # Keep recovery complete and avoid placing test credentials in it.
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.path = self.work / self.file
        self.original = self.path.read_bytes()
        self.store = self.home / "iterations" / sha256(str(self.work.resolve()).lower().encode()).hexdigest()

    tearDown = wire.Chat.tearDown

    def checkpoint(self, old="before", new="after-change"):
        self.responses.extend([wire.http(agent.call("edit", *changes.edit(self.file, (old, new)))),
                               wire.http(wire.answer("Task finished"))])
        out, err = wire.Chat.client(self, "--protect", "-p", "-", stdin="Change the test file")
        self.assertEqual(out.splitlines(), ["Task finished"])
        self.assertFalse(self.responses)
        self.assertNotIn(agent.SECRET, out + err)

    def commands(self, *lines):
        before = len(self.requests)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="\n".join((*lines, "/exit")) + "\n")
        self.assertEqual(len(self.requests), before, "/diff unexpectedly called the model")
        self.assertEqual(out, "")
        self.assertNotIn(agent.SECRET, err)
        return err

    def test_list_file_patch_and_live_changes_without_store_mutation(self):
        self.checkpoint()
        extra = self.work / "added.txt"
        extra.write_text("added value\n", encoding="utf8")
        before_store = agent.files(self.store)
        before_project = agent.files(self.work)
        text = self.commands("/diff", "/diff " + self.file)
        self.assertIn("latest saved initial checkpoint", text.lower())
        self.assertIn("M " + self.file, text)
        self.assertIn("A added.txt", text)
        self.assertIn("-before", text)
        self.assertIn("+after-change", text)
        self.assertEqual(agent.files(self.store), before_store)
        self.assertEqual(agent.files(self.work), before_project)

    def test_latest_protected_baseline_not_first_checkpoint(self):
        self.checkpoint()
        self.checkpoint("after-change", "later-change")
        text = self.commands("/diff " + self.file)
        self.assertIn("-after-change", text)
        self.assertIn("+later-change", text)
        self.assertNotIn("-before", text)

    def test_no_checkpoint_and_unsafe_path_fail_without_model(self):
        before = agent.files(self.root)
        text = self.commands("/diff", "/diff ../outside/hidden.txt", "/diff .env")
        self.assertIn("Invalid project-relative", self.commands("/diff ./"))
        self.assertIn("checkpoint", text.lower())
        self.assertIn("invalid", text.lower())
        self.assertNotIn(agent.SECRET, text)
        self.assertEqual(agent.files(self.root), before)

    def test_deleted_binary_and_untrusted_terminal_text(self):
        self.path.write_bytes(b"old\n\x1b]0;INJECT_TITLE\x07\n")
        binary = self.work / "binary.bin"
        binary.write_bytes(b"old\x00secret fixture")
        self.responses.append(wire.http(wire.answer("Checkpoint made")))
        out, _ = wire.Chat.client(self, "--protect", "-p", "-", stdin="Inspect")
        self.assertEqual(out.splitlines(), ["Checkpoint made"])
        self.path.write_bytes(b"new\n\x1b]0;INJECT_TITLE\x07\n")
        binary.write_bytes(b"new\x00secret fixture")
        text = self.commands("/diff " + self.file, "/diff binary.bin")
        self.assertIn("-old", text)
        self.assertIn("+new", text)
        self.assertIn("Binary", text)
        self.assertNotIn("secret fixture", text)
        self.assertNotIn("\x1b]0;INJECT_TITLE\x07", text)
        self.path.unlink()
        listing = self.commands("/diff")
        self.assertIn("D " + self.file, listing)

    def test_corrupt_checkpoint_object_is_not_displayed(self):
        self.checkpoint()
        obj = self.store / "objects" / sha256(self.original).hexdigest()
        obj.write_bytes(b"tampered checkpoint content")
        text = self.commands("/diff " + self.file)
        self.assertIn("damaged", text.lower())
        self.assertNotIn("tampered checkpoint content", text)
        self.assertNotIn("-before", text)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeDiff.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
