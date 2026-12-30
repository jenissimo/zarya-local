# SPDX-License-Identifier: Apache-2.0
"""Local /gloss document navigation in a hidden Windows ConPTY.

    python -B -X utf8 core/test/native_gloss.py path/to/zarya.exe

Only temporary project files and a loopback model fixture are used.
"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty


class Gloss(unittest.TestCase):
    setUp = fixture.Console.setUp
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def start(self, *args):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*args)
        self.expect(app, "in memory" if "--allow-write" in args else "local history")
        self.expect(app, "›")
        return app

    def write(self, name, body):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def close_reader(self, app):
        app.key("q")
        # Returning to the main buffer briefly restores the OLD input row.
        # Wait for the new banner and editor, after the handoff input flush.
        self.expect(app, lambda screen: screen.count("Theme dawn") >= 2 and screen.rstrip().endswith("›"))

    def test_explicit_and_quoted_paths_do_not_reach_model(self):
        self.write("docs/Notes with spaces.md", "# QUOTED_DOCUMENT_817\n")
        app = self.start()
        app.key('/gloss @"docs/Notes with spaces.md"\r')
        self.expect(app, "QUOTED_DOCUMENT_817")
        self.close_reader(app)
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_folder_prefers_readme_over_index_and_nested_documents(self):
        self.write("docs/README.md", "# PREFERRED_README_817\n")
        self.write("docs/index.md", "# NOT_INDEX_817\n")
        self.write("docs/nested/other.md", "# NOT_NESTED_817\n")
        app = self.start()
        app.key("/gloss docs\r")
        self.expect(app, "PREFERRED_README_817")
        self.assertNotIn("NOT_INDEX_817", app.screen())
        self.close_reader(app)
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_recent_list_is_local_ordered_and_obeys_gitignore(self):
        first = self.write("old.md", "# OLD_DOCUMENT_817\n")
        second = self.write("new.md", "# NEW_DOCUMENT_817\n")
        hidden = self.write("skip/secret.md", "# SECRET_DOCUMENT_817\n")
        self.write(".gitignore", "skip/\n")
        for path, stamp in ((first, 946684800), (second, 946684900), (hidden, 946685000)):
            os.utime(path, (stamp, stamp))
        app = self.start()
        app.key("/gloss\r")
        self.expect(app, "Which document?")
        self.expect(app, "1. new.md")
        self.assertIn("2. old.md", app.screen())
        self.assertNotIn("secret.md", app.screen())
        app.key("1\r")
        self.expect(app, "NEW_DOCUMENT_817")
        self.close_reader(app)
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_ignored_and_traversal_paths_rejected(self):
        self.write("skip/secret.md", "# SECRET_DOCUMENT_817\n")
        self.write(".gitignore", "skip/\n")
        app = self.start()
        for count, path in enumerate(("skip/secret.md", "../outside.md"), 1):
            app.key("/gloss " + path + "\r")
            self.expect(app, lambda screen: screen.count("Cannot open document") == count
                        and "›" in screen.rsplit("Cannot open document", 1)[-1])
            self.assertNotIn("SECRET_DOCUMENT_817", app.screen())
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_file_ignored_after_menu_is_not_opened(self):
        self.write("doc.md", "# NO_LONGER_VISIBLE_817\n")
        app = self.start()
        app.key("/gloss\r")
        self.expect(app, "1. doc.md")
        self.write(".gitignore", "doc.md\n")
        app.key("1\r")
        self.expect(app, lambda screen: "Cannot open document" in screen
                    and screen.rsplit("Cannot open document", 1)[-1].rstrip().endswith("›"))
        self.assertNotIn("NO_LONGER_VISIBLE_817", app.screen())
        self.assertEqual(self.requests, [])
        self.finish(app)

    def test_auto_toggle_and_single_written_document(self):
        self.responses.extend([
            wire.http(agent.call("manual", "write", {"path": "manual.md", "content": "# MANUAL_GLOSS_918\n"})),
            wire.http(wire.answer("Manual task finished")),
            wire.http(agent.call("auto", "write", {"path": "auto.markdown", "content": "# AUTO_GLOSS_918\n"})),
            wire.http(wire.answer("Automatic task finished")),
        ])
        app = self.start()
        app.key("/gloss auto\r")
        self.expect(app, "Automatic document opening off.")
        app.key("/build Make manual document\r")
        self.expect(app, "Manual task finished")
        self.assertTrue((self.work / "manual.md").is_file())
        self.assertNotIn("MANUAL_GLOSS_918", app.screen())
        app.key("/gloss\r")
        self.expect(app, "1. manual.md")
        app.key("1\r")
        self.expect(app, "MANUAL_GLOSS_918")
        self.close_reader(app)
        app.key("/gloss auto\r")
        self.expect(app, "Automatic document opening on.")
        app.key("/build Make automatic document\r")
        self.expect(app, "AUTO_GLOSS_918")
        self.close_reader(app)
        self.assertEqual(len(self.requests), 4)
        self.assertNotIn("/gloss", str([r[2]["messages"] for r in self.requests]))
        self.finish(app)

    def test_mixed_changes_never_open_automatically(self):
        self.responses.extend([
            wire.http(agent.call("document", "write", {"path": "mixed.md", "content": "# MIXED_GLOSS_919\n"})),
            wire.http(agent.call("other", "write", {"path": "mixed.txt", "content": "plain"})),
            wire.http(wire.answer("Mixed task finished")),
        ])
        app = self.start()
        app.key("/build Write two kinds of file\r")
        self.expect(app, "Mixed task finished")
        self.expect(app, lambda screen: "Mixed task finished" in screen and screen.rstrip().endswith("›"))
        self.assertTrue((self.work / "mixed.md").is_file())
        self.assertTrue((self.work / "mixed.txt").is_file())
        self.assertNotIn("MIXED_GLOSS_919", app.screen())
        self.finish(app)

    def test_multiple_written_documents_offer_only_written_items(self):
        self.write("existing.md", "# EXISTING_GLOSS_920\n")
        self.responses.extend([
            wire.http(agent.call("one", "write", {"path": "one.md", "content": "# ONE_GLOSS_920\n"})),
            wire.http(agent.call("two", "write", {"path": "two.markdown", "content": "# TWO_GLOSS_920\n"})),
            wire.http(wire.answer("Two documents finished")),
        ])
        app = self.start()
        app.key("/build Create two documents\r")
        self.expect(app, "Which document?")
        self.expect(app, "1. one.md")
        self.expect(app, "2. two.markdown")
        self.assertNotIn("existing.md", app.screen())
        app.key("2\r")
        self.expect(app, "TWO_GLOSS_920")
        self.close_reader(app)
        self.finish(app)

    def test_read_only_and_allow_write_do_not_grant_review_approval(self):
        self.write("SPEC.md", "# SPEC_GLOSS_817\n")
        for args in (("--read-only",), ("--allow-write", "other")):
            with self.subTest(args=args):
                app = self.start(*args)
                app.key("/gloss SPEC.md\r")
                self.expect(app, "SPEC_GLOSS_817")
                self.assertNotIn("/approve", app.screen())
                self.close_reader(app)
                self.finish(app)
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Gloss.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
