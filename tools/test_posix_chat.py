# SPDX-License-Identifier: Apache-2.0
"""Pure validation tests for the POSIX Blood emitter and linker.

    python -B -X utf8 tools/test_posix_chat.py

No Blood compiler, clang, linker, cross toolchain or POSIX host is needed.
"""
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import posix_chat


def elf_object():
    # ELF64 little endian, relocatable, x86-64; no section table is needed
    # by the object-header validator.
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    return ident + struct.pack("<HHIQQQIHHHHHH", 1, 62, 1, 0, 0, 0,
                               0, 64, 0, 0, 0, 0, 0)


def macho_object():
    # mach_header_64, little endian, ARM64 and MH_OBJECT.
    return struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 1, 0, 0, 0, 0)


class ObjectValidation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zarya-posix-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.obj = self.root / "candidate.o"

    def validate(self, contents, target):
        self.obj.write_bytes(contents)
        return posix_chat.validate_object(self.obj, target)

    def test_publication_include_required_before_compiling_project(self):
        root = self.root / "posix"
        root.mkdir()
        for name in ("files.c", "session_store.c"):
            (root / name).write_text("", encoding="ascii")
        with patch.object(posix_chat.blood_chat, "CORE", self.root):
            with self.assertRaises(ValueError):
                list(posix_chat.project_sources())
            (root / "project_publish.c").write_text("", encoding="ascii")
            self.assertEqual([p.name for p in posix_chat.project_sources()], ["files.c", "session_store.c"])

    def test_assigned_creation_is_disjoint_from_broader_profiles(self):
        build = posix_chat.blood_chat.agent_constants
        for kwargs in (dict(read_only=True), dict(read_only=False, sandbox=True),
                       dict(read_only=False, outputs=True), dict(read_only=False, network=True)):
            with self.subTest(options=kwargs), self.assertRaises(ValueError):
                build(**kwargs, create_only=True)
        self.assertIn("CREATE_SCHEMA", build(False, create_only=True))
        self.assertNotIn("CREATE_SCHEMA", build(True))

    def test_assigned_replacement_schema_is_narrow_and_posix_only(self):
        build = posix_chat.blood_chat.agent_constants
        for kwargs in (dict(read_only=True), dict(read_only=False, sandbox=True),
                       dict(read_only=False, outputs=True), dict(read_only=False, network=True),
                       dict(read_only=False, create_only=True)):
            with self.subTest(options=kwargs), self.assertRaises(ValueError):
                build(**kwargs, replace_only=True)
        output = build(False, replace_only=True)
        lines = dict(line.removeprefix('priv const ').split(': str = ', 1)
                     for line in output.splitlines())
        self.assertEqual(set(lines), {'REPLACE_SCHEMA', 'REPLACE_PROMPT'})
        schema = json.loads(json.loads(lines['REPLACE_SCHEMA']))
        self.assertEqual([tool['function']['name'] for tool in schema],
                         ['read', 'ls', 'find', 'grep', 'write', 'edit'])
        self.assertTrue(all(tool['function']['parameters']['additionalProperties'] is False for tool in schema))
        prompt = json.loads(lines['REPLACE_PROMPT'])
        for term in ('local replace_only = true', 'assigned new files', 'assigned existing files',
                     'separate earlier model request', 'same batch', 'read the resulting file again'):
            self.assertIn(term, prompt)
        for kwargs in (dict(read_only=True), dict(read_only=False), dict(read_only=False, create_only=True)):
            self.assertNotIn('REPLACE_SCHEMA', build(**kwargs))

    def test_project_staging_includes_pure_edit_and_private_excludes_it(self):
        project = self.root / 'project'
        private = self.root / 'private'
        project.mkdir()
        private.mkdir()
        posix_chat.blood_chat.stage_sources(project, None, inspect=True)
        posix_chat.blood_chat.stage_sources(private, None)
        for name in ('changes.blood', 'edit.blood'):
            self.assertTrue((project / name).is_file(), name)
            self.assertFalse((private / name).exists(), name)
        info = (project / 'info.blood').read_text(encoding='utf-8')
        for label in ('INSPECT_SCHEMA', 'CREATE_SCHEMA', 'REPLACE_SCHEMA',
                      'INSPECT_PROMPT', 'CREATE_PROMPT', 'REPLACE_PROMPT'):
            self.assertIn('priv const ' + label + ':', info)
        self.assertNotIn('REPLACE_SCHEMA', (private / 'info.blood').read_text(encoding='utf-8'))

    def test_supported_headers(self):
        self.assertIsNone(self.validate(elf_object(), "linux-x64"))
        self.assertIsNone(self.validate(macho_object(), "macos-arm64"))

    def test_elf_rejects_truncation_magic_class_endian_type_and_machine(self):
        good = elf_object()
        variants = [b"", good[:4], good[:19], good[:63],
                    b"FAIL" + good[4:],
                    good[:4] + b"\x01" + good[5:],
                    good[:5] + b"\x02" + good[6:],
                    good[:16] + struct.pack("<H", 2) + good[18:],
                    good[:18] + struct.pack("<H", 183) + good[20:]]
        for contents in variants:
            with self.subTest(header=contents[:24].hex(), length=len(contents)):
                with self.assertRaises(ValueError):
                    self.validate(contents, "linux-x64")

    def test_macho_rejects_truncation_endian_architecture_and_type(self):
        good = macho_object()
        variants = [b"", good[:4], good[:15], good[:31],
                    struct.pack(">I", 0xFEEDFACF) + good[4:],
                    good[:4] + struct.pack("<I", 0x01000007) + good[8:],
                    good[:12] + struct.pack("<I", 2) + good[16:]]
        for contents in variants:
            with self.subTest(header=contents[:16].hex(), length=len(contents)):
                with self.assertRaises(ValueError):
                    self.validate(contents, "macos-arm64")

    def test_format_must_match_target_and_unknown_target_rejected(self):
        for contents, target in ((elf_object(), "macos-arm64"),
                                 (macho_object(), "linux-x64"),
                                 (elf_object(), "other")):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.validate(contents, target)


class EarlyRejection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zarya-posix-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.objects = self.root / "objects"
        self.objects.mkdir()
        self.luajit = self.root / "libluajit.a"
        self.luajit.write_bytes(b"!<arch>\n")
        self.compiler = self.root / "bloodc"
        self.clang = self.root / "clang"
        self.compiler.write_bytes(b"fake compiler")
        self.clang.write_bytes(b"fake clang")
        self.output = self.root / "output"
        self.manifest(2)
        (self.objects / "0000.o").write_bytes(elf_object())
        (self.objects / "0001.o").write_bytes(elf_object())
        # Any subprocess, including a version probe, is a test failure. The
        # required validation must happen before the first process launch.
        for target in ("subprocess.run", "subprocess.Popen", "subprocess.check_call",
                       "subprocess.check_output", "os.system"):
            p = patch(target, side_effect=AssertionError("unexpected process launch"))
            p.start()
            self.addCleanup(p.stop)

    def manifest(self, count, target="linux-x64"):
        (self.objects / "metadata.json").write_text(json.dumps({"target": target, "count": count}), encoding="utf-8")

    def linux(self, machine="x86_64"):
        # Support either standard way of detecting the native platform.
        stack = [patch.object(sys, "platform", "linux"),
                 patch.object(platform, "system", return_value="Linux"),
                 patch.object(platform, "machine", return_value=machine)]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)

    def assert_link_rejected(self):
        with self.assertRaises(ValueError):
            posix_chat.link_linux(self.objects, self.luajit, self.output)
        self.assertFalse(self.output.exists())

    def test_project_profile_is_explicit_and_cannot_be_ambiguous(self):
        self.linux()
        meta = self.objects / "metadata.json"
        with self.assertRaises(ValueError):
            posix_chat.link_linux(self.objects, self.luajit, self.output, project=True)
        for value in ("false", "1", "null", 'false, "project":true'):
            meta.write_text('{"target":"linux-x64","count":2,"project":' + value + '}', encoding="ascii")
            with self.subTest(value=value), self.assertRaises(ValueError):
                posix_chat.link_linux(self.objects, self.luajit, self.output, project=True)
        meta.write_text('{"target":"linux-x64","count":2,"project":true}', encoding="ascii")
        self.assert_link_rejected()
        parts = posix_chat.objects_for(self.objects, "linux-x64", True)
        self.assertEqual([p.name for p in parts], ["0000.o", "0001.o"])

    def test_existing_output_is_not_overwritten(self):
        self.output.write_bytes(b"do not touch")
        with self.assertRaises(ValueError):
            posix_chat.link_linux(self.objects, self.luajit, self.output)
        self.assertEqual(self.output.read_bytes(), b"do not touch")
        with self.assertRaises(ValueError):
            posix_chat.emit(self.compiler, self.clang, "linux-x64", self.output)
        self.assertEqual(self.output.read_bytes(), b"do not touch")

    def test_non_linux_and_non_x86_64_are_rejected(self):
        with patch.object(sys, "platform", "win32"), patch.object(platform, "system", return_value="Windows"):
            self.assert_link_rejected()
        self.linux("aarch64")
        self.assert_link_rejected()

    def test_incomplete_objects_rejected_before_link(self):
        self.linux()
        (self.objects / "0001.o").unlink()
        self.assert_link_rejected()

    def test_bad_object_rejected_before_link(self):
        self.linux()
        (self.objects / "0001.o").write_bytes(macho_object())
        self.assert_link_rejected()

    def test_wrong_metadata_target_rejected_before_link(self):
        self.linux()
        self.manifest(2, "macos-arm64")
        self.assert_link_rejected()

    def test_emit_rejects_unknown_target_before_process(self):
        with self.assertRaises(ValueError):
            posix_chat.emit(self.compiler, self.clang, "freebsd-x64", self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
