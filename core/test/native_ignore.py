# SPDX-License-Identifier: Apache-2.0
"""Exercise project ignore rules through the scripted loopback model.

    python -B -X utf8 core/test/native_ignore.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_search


class NativeIgnore(unittest.TestCase):
    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.mark = "IGNORE_RULES_PRIVATE_319a"
        (self.work / ".gitignore").write_text(
            "# " + self.mark + "\n"
            "*.tmp\n!keep.tmp\n/root.txt\n**/generated/*.bin\n"
            "cache/\n\\#private.txt\n\\!notice.txt\n", encoding="utf8")
        (self.work / "src" / "nested" / "generated").mkdir(parents=True)
        (self.work / "src" / "cache").mkdir()
        (self.work / "src" / "empty").mkdir()
        (self.work / "src" / ".gitignore").write_text(
            "!special.tmp\n/nested_only.log\n", encoding="utf8")
        entries = {
            "root.txt": "root hidden",
            "drop.tmp": "drop hidden",
            "keep.tmp": "keep visible",
            "#private.txt": "hash hidden",
            "!notice.txt": "bang hidden",
            "src/root.txt": "nested root visible",
            "src/other.tmp": "nested drop hidden",
            "src/special.tmp": "special visible",
            "src/nested_only.log": "nested log hidden",
            "src/nested/nested_only.log": "deep log visible",
            "src/nested/generated/one.bin": "generated hidden",
            "src/cache/leak.txt": "cache hidden",
            "src/nested/found.txt": "deep visible",
        }
        for name, text in entries.items():
            (self.work / name).write_text("FINDME " + text + "\n", encoding="utf8")
        # An ignored directory must be pruned before its own negations run.
        (self.work / "src" / "cache" / ".gitignore").write_text("!leak.txt\n", encoding="utf8")

    tearDown = wire.Chat.tearDown
    search = native_search.NativeSearch.search

    def test_nested_anchored_negation_and_pruned_directories(self):
        found, hits = self.search(
            ("find", {"path": ".", "pattern": "*"}),
            ("grep", {"path": ".", "pattern": "FINDME", "literal": True}))
        for value in (found, hits):
            for path in ("keep.tmp", "src/root.txt", "src/special.tmp",
                         "src/nested/nested_only.log", "src/nested/found.txt"):
                self.assertIn(path, value)
            for path in ("drop.tmp", "src/other.tmp", "src/nested_only.log",
                         "src/nested/generated/one.bin", "src/cache/leak.txt",
                         "#private.txt", "!notice.txt"):
                self.assertNotIn(path, value)
            self.assertNotIn(".gitignore", value)
            self.assertNotIn(self.mark, value)
        self.assertNotIn("root.txt", found.splitlines())
        self.assertIn("src/empty/", found)
        self.assertNotIn("src/cache/", found)

    def test_parent_rules_apply_when_starting_in_subdirectory(self):
        found, hits = self.search(
            ("find", {"path": "src", "pattern": "*"}),
            ("grep", {"path": "src/nested", "pattern": "FINDME", "literal": True}))
        self.assertIn("special.tmp", found)
        self.assertIn("root.txt", found)
        self.assertNotIn("other.tmp", found)
        self.assertNotIn("cache/", found)
        self.assertNotIn("nested_only.log", found.splitlines())
        self.assertIn("nested_only.log", hits)
        self.assertIn("found.txt", hits)
        self.assertNotIn("one.bin", hits)

    def test_ignore_controls_discovery_not_explicit_file_access(self):
        read, grep, listing, metadata = self.search(
            ("read", {"path": "src/other.tmp"}),
            ("grep", {"path": "src/other.tmp", "pattern": "FINDME"}),
            ("ls", {"path": "src"}),
            ("read", {"path": ".gitignore"}))
        self.assertIn("nested drop hidden", read)
        self.assertIn("other.tmp:1:", grep)
        self.assertIn("nested drop hidden", grep)
        self.assertNotIn(".gitignore", listing)
        self.assertTrue(metadata.startswith("error:"), metadata)
        self.assertNotIn(self.mark, metadata)

    def test_hardlink_and_directory_reparse_rules_are_not_loaded(self):
        import _winapi

        hard = self.work / "hard"
        hard.mkdir()
        target = self.outside / "external-rules"
        target.write_text("hide.txt\n# " + self.mark + "\n", encoding="utf8")
        os.link(target, hard / ".gitignore")
        (hard / "hide.txt").write_text("FINDME hard visible\n", encoding="utf8")

        linked = self.work / "linked_rules"
        linked.mkdir()
        rules_dir = self.outside / "rules-dir"
        rules_dir.mkdir()
        (rules_dir / "hidden.txt").write_text(self.mark, encoding="utf8")
        _winapi.CreateJunction(str(rules_dir), str(linked / ".gitignore"))
        (linked / "hide.txt").write_text("FINDME linked visible\n", encoding="utf8")

        found, hits, direct = self.search(
            ("find", {"path": ".", "pattern": "hide.txt"}),
            ("grep", {"path": ".", "pattern": "FINDME", "literal": True}),
            ("read", {"path": "hard/.gitignore"}))
        for value in (found, hits):
            self.assertNotIn("hard/hide.txt", value)
            self.assertNotIn("linked_rules/hide.txt", value)
            self.assertTrue("incomplete" in value or "inaccessible" in value, value)
            self.assertNotIn(".gitignore", value)
            self.assertNotIn(self.mark, value)
        self.assertTrue(direct.startswith("error:"), direct)
        self.assertEqual(target.read_text(encoding="utf8"), "hide.txt\n# " + self.mark + "\n")

    def test_bad_metadata_prunes_affected_subtree_and_reports_incomplete(self):
        import ctypes

        rules = self.work / "src" / ".gitignore"
        original = rules.read_bytes()
        for data in [b"x" * 65537, b"rule\n" * 257, b"bad\xff", original]:
            with self.subTest(size=len(data)):
                rules.write_bytes(data)
                if data == original:
                    self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(str(rules), 2))
                try:
                    found, hits = self.search(
                        ("find", {"pattern": "*.txt"}),
                        ("grep", {"pattern": "FINDME"}))
                    for value in (found, hits):
                        self.assertNotIn("src/nested/found.txt", value)
                        self.assertTrue("incomplete" in value or "inaccessible" in value, value)
                        self.assertNotIn(self.mark, value)
                    self.assertIn("keep.tmp", hits)
                finally:
                    if data == original:
                        self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(str(rules), 128))

    def test_file_symlink_rule_is_not_loaded_when_supported(self):
        folder = self.work / "symlink_rules"
        folder.mkdir()
        target = self.outside / "link-rules"
        target.write_text("hide.txt\n# " + self.mark + "\n", encoding="utf8")
        try:
            os.symlink(target, folder / ".gitignore")
        except OSError as exc:
            self.skipTest(f"Creating file symlinks is unavailable: {exc}")
        (folder / "hide.txt").write_text("FINDME link visible\n", encoding="utf8")
        found, hits = self.search(
            ("find", {"path": ".", "pattern": "hide.txt"}),
            ("grep", {"path": ".", "pattern": "FINDME", "literal": True}))
        for value in (found, hits):
            self.assertNotIn("symlink_rules/hide.txt", value)
            self.assertTrue("incomplete" in value or "inaccessible" in value, value)
            self.assertNotIn(self.mark, value)
            self.assertNotIn(".gitignore", value)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeIgnore.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
