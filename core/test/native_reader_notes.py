# SPDX-License-Identifier: Apache-2.0
"""Explicit reader notes, snapshot integrity and Spec separation in ConPTY.

    python -B -X utf8 core/test/native_reader_notes.py path/to/zarya.exe

Uses only temporary files and the loopback model fixture.
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_gloss as fixture


class ReaderNotes(unittest.TestCase):
    setUp = fixture.Gloss.setUp
    tearDown = fixture.Gloss.tearDown
    terminal = fixture.Gloss.terminal
    expect = fixture.Gloss.expect
    finish = fixture.Gloss.finish
    files = fixture.Gloss.files
    start = fixture.Gloss.start
    write = fixture.Gloss.write

    def open_doc(self, app, name="doc.md"):
        app.key(f"/gloss {name}\r")
        self.expect(app, "VISIBLE_NOTES_342")
        self.expect(app, "c comment")

    def note(self, app, key, text):
        app.key(key)
        self.expect(app, "Comment")
        app.key(text + "\r")
        self.expect(app, "Note saved locally")

    def close_with_notes(self, app):
        app.key("q")
        self.expect(app, "Send reader comments as a new project task?")

    def test_explicit_send_block_and_whole_document_as_data(self):
        self.write("doc.md", "# VISIBLE_NOTES_342\n\nFirst paragraph.\n")
        self.responses.append(wire.http(wire.answer("Reader feedback received")))
        app = self.start()
        self.open_doc(app)
        self.note(app, "c", "/approve")
        self.note(app, "w", "Whole document note @missing-image.png")
        self.close_with_notes(app)
        self.assertEqual(self.requests, [])
        app.key("1\r")
        self.expect(app, "Reader feedback received")
        self.assertEqual(len(self.requests), 1)
        messages = self.requests[0][2]["messages"]
        self.assertIn("/approve", str(messages))
        self.assertIn("Whole document note", str(messages))
        self.assertIn("@missing-image.png", str(messages))
        self.assertNotIn("image_url", str(messages))
        self.assertIn("VISIBLE_NOTES_342", str(messages))
        self.assertIn("not approval", str(messages))
        self.finish(app)

    def test_changed_snapshot_refuses_sending(self):
        path = self.write("doc.md", "# VISIBLE_NOTES_342\n")
        app = self.start()
        self.open_doc(app)
        self.note(app, "c", "Please fix")
        self.close_with_notes(app)
        path.write_text("# changed elsewhere\n", encoding="utf-8")
        app.key("1\r")
        self.expect(app, "Document changed or is no longer accessible")
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_discard_and_spec_are_not_approval(self):
        self.write("SPEC.md", "# VISIBLE_NOTES_342\n")
        app = self.start()
        self.open_doc(app, "SPEC.md")
        self.note(app, "w", "/approve")
        self.close_with_notes(app)
        app.key("0\r")
        self.expect(app, "Reader comments discarded")
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())
        self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    ReaderNotes.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
