# SPDX-License-Identifier: Apache-2.0
"""Fault-inject a Windows replace race into a disposable test-only client.

    python -B -X utf8 core/test/native_publish_race.py --compiler C:/.../blood.exe --luajit C:/.../luajit.lib

The builder and sources are copied to a temporary directory. Race hooks are
inserted only in that copy before ReplaceFileW and during conflict recovery.
No production executable, project, network endpoint or installed plugin is
modified. All model responses use the local wire.Chat fixture.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import blood_chat as wire
import native_agent as agent
from native_build import copy_sources
import native_changes as changes
import native_recovery as recovery

HUMAN = b"HUMAN-REPLACEMENT-781D\r\n"
SECOND = b"SECOND-WRITER-781D\r\n"
TARGET = "папка/пример 1.txt"
SEAM = "    if ProjectWrite.replace(dest, stage, backup, 0, 0, 0) != 0 {"
RESTORE = "    ProjectWrite.set_info(saved, 3, data, (data.len() * 2).to_u32()) != 0"


def literal(value):
    return json.dumps(str(value), ensure_ascii=False).replace("$", "$$")


def make_source(destination, replacement, marker):
    copy_sources(destination)
    path = destination / "core" / "native" / "publish.blood"
    source = path.read_text(encoding="utf-8-sig")
    if source.count(SEAM) != 1 or source.count(RESTORE) != 1:
        raise RuntimeError("Publication seam is not unique; refusing test build")
    injected = f'''    // TEST-ONLY: attempt an actual MoveFileExW after the last original pin.
    let race_source = std.sys.utf8_to_utf16_nul({literal(replacement)})
    let race_old = std.sys.utf8_to_utf16_nul({literal(replacement.with_suffix(".old"))})
    if content.len >= 15 && std.bytes.eq(content[..15], b"MODEL-EDIT-781D")
        && ProjectWrite.rename(dest, race_old, 0) != 0 && ProjectWrite.rename(race_source, dest, 0) != 0 {{
        let race_marker = std.sys.utf8_to_utf16_nul({literal(marker)})
        let h = ProjectFs.open(race_marker, 0x40000000, 0, 0, 1, 0x80, 0)
        if h != 0 && h != std.u64.MAX {{
            let written = 0u32
            let _ = ProjectWrite.write(h, b"renamed", 7, mut written, 0)
            let _ = ProjectFs.close(h)
        }}
    }}
'''
    retry = f'''    // TEST-ONLY: a second editor can claim the newly empty name.
    let another = std.sys.utf8_to_utf16_nul({literal(replacement.with_suffix(".another"))})
    let _ = ProjectWrite.rename(another, dest, 0)
'''
    path.write_text(source.replace(SEAM, injected + SEAM).replace(RESTORE, retry + RESTORE), encoding="utf-8")
    return destination


class PublishRace(unittest.TestCase):
    tearDown = wire.Chat.tearDown

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="zarya publish race ")
        try:
            root = Path(cls.tmp.name).resolve()
            cls.replacement = root / "human-input.bin"
            cls.marker = root / "rename-succeeded.marker"
            source = make_source(root / "src", cls.replacement, cls.marker)
            prefix = root / "test-client"
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}}
            env["PYTHONNOUSERSITE"] = "1"
            subprocess.run([sys.executable, "-S", str(source / "tools" / "blood_chat.py"),
                            "--agent", "--compiler", str(cls.compiler), "--luajit", str(cls.luajit),
                            "--prefix", str(prefix)], cwd=source, env=env, check=True, timeout=900)
            cls.exe = prefix / "zarya.exe"
            if not cls.exe.is_file():
                raise RuntimeError("test-only client was not built")
        except BaseException:
            cls.tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        recovery.Recovery.setUp(self)
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        self.assertEqual(self.file, TARGET)
        self.marker.unlink(missing_ok=True)
        self.replacement.with_suffix(".old").unlink(missing_ok=True)
        self.second = self.replacement.with_suffix(".another")
        self.second.unlink(missing_ok=True)
        self.replacement.write_bytes(HUMAN)
        self.assertEqual(os.stat(self.replacement).st_dev, os.stat(self.work).st_dev,
                         "replacement must be on the same volume")

    def test_after_pin_replacement_preserves_human_data_and_has_no_receipt(self):
        self.check_conflict(None)

    def test_second_editor_during_restore_keeps_both_edits(self):
        self.second.write_bytes(SECOND)
        self.check_conflict(SECOND)

    def check_conflict(self, later):
        original = self.doc.read_bytes()
        self.assertIn(b"before", original)
        self.responses.extend([
            wire.http(agent.call("race-edit", *changes.edit(self.file, ("before", "MODEL-EDIT-781D")))),
            wire.http(wire.answer("DONE")),
        ])
        try:
            proc = subprocess.run([str(self.exe), "--protect", "--json", "-p", "-"],
                                  cwd=self.work, env=self.env, input=b"Change the fixture",
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        finally:
            self.responses.clear()
        output = proc.stdout.decode("utf-8", errors="strict")
        error = proc.stderr.decode("utf-8", errors="replace")
        self.assertIn(proc.returncode, (0, 1), (proc.returncode, output, error))
        self.assertTrue(self.marker.is_file(), ("fixture rename failed", output, error))
        self.assertEqual(self.replacement.with_suffix(".old").read_bytes(), original)
        self.assertEqual(self.marker.read_bytes(), b"renamed")
        self.assertFalse(self.replacement.exists(), "fixture input was not moved")
        self.assertEqual(self.doc.read_bytes(), later or HUMAN, "the concurrent human replacement was overwritten")
        self.assertFalse(self.second.exists())
        backups = [p.read_bytes() for p in self.doc.parent.glob(".zarya-*.tmp")]
        self.assertEqual(backups, [HUMAN] if later else [])
        events = [json.loads(line) for line in output.splitlines() if line.strip()]
        self.assertEqual([row["id"] for row in events if row.get("type") == "call"], ["race-edit"])
        result = [row for row in events if row.get("type") == "result"]
        self.assertEqual(len(result), 1, (events, error))
        self.assertIs(result[0].get("bad"), True, result[0])
        self.assertTrue(result[0].get("text", "").lower().startswith("error"), result[0])
        self.assertIn(".zarya-*.tmp" if later else "restored", result[0]["text"])
        records = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        after = [row for row in records if row.get("event") == "after" and row.get("tool") == "edit"]
        self.assertEqual(len(after), 1, records)
        self.assertFalse(after[0].get("ok"))
        self.assertNotIn("publication", after[0])
        self.assertNotIn(agent.SECRET, output + error + str(self.requests))


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This test requires Windows and the Windows SDK.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    options = parser.parse_args()
    PublishRace.compiler = options.compiler.resolve(strict=True)
    PublishRace.luajit = options.luajit.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
