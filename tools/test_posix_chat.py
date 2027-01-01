# SPDX-License-Identifier: Apache-2.0
"""Pure validation tests for the POSIX Blood emitter and linker.

    python -B -X utf8 tools/test_posix_chat.py

No Blood compiler, clang, linker, cross toolchain or POSIX host is needed.
"""
from functools import cache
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


# Synthetic link tests use the same immutable checkout. Avoid staging the
# compiler tree dozens of times. The real linker always restages its inputs.
fixture_inputs = cache(posix_chat.current_inputs)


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
        (self.root / "native").mkdir()
        (self.root / "native/plugin_vm.c").touch()
        for name in ("files.c", "session_store.c", "filter.c", "build.c", "interrupt.c", "reader_tty.c"):
            (root / name).write_text("", encoding="ascii")
        with patch.object(posix_chat.blood_chat, "CORE", self.root):
            with self.assertRaises(ValueError):
                list(posix_chat.project_sources())
            (root / "project_publish.c").write_text("", encoding="ascii")
            self.assertEqual([p.name for p in posix_chat.project_sources()], ["files.c", "session_store.c", "filter.c", "build.c", "interrupt.c", "reader_tty.c", "plugin_vm.c"])
            linux = ["supervise_linux.h", "sandbox_linux.h", "build_seccomp.h", "build_cgroup.h", "supervise_linux.c", "sandbox_linux.c"]
            for name in linux:
                with self.assertRaises(ValueError):
                    list(posix_chat.project_sources(linux=True))
                (root / name).touch()
            self.assertEqual([p.name for p in posix_chat.project_sources(linux=True)][-2:], linux[-2:])
            first = posix_chat.inputs_digest(self.root, "linux-x64", True)
            (root / "sandbox_linux.h").write_bytes(b"changed ABI")
            self.assertNotEqual(first, posix_chat.inputs_digest(self.root, "linux-x64", True))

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
        for name in ('changes.blood', 'edit.blood', 'diff_text.blood', 'reader_cli.blood', 'reader_view.blood', 'reader_layout.blood', 'reader_tty.blood'):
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
        self.enterContext(patch.object(posix_chat, "current_inputs", fixture_inputs))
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
        (self.objects / "0000.o").write_bytes(elf_object())
        (self.objects / "0001.o").write_bytes(elf_object())
        self.manifest()
        # Any subprocess, including a version probe, is a test failure. The
        # required validation must happen before the first process launch.
        for target in ("subprocess.run", "subprocess.Popen", "subprocess.check_call",
                       "subprocess.check_output", "os.system"):
            p = patch(target, side_effect=AssertionError("unexpected process launch"))
            p.start()
            self.addCleanup(p.stop)

    def manifest(self, target="linux-x64", project=False):
        posix_chat.write_metadata(self.objects, target, project, posix_chat.current_inputs(target, project))

    def test_valid_headers_cannot_mask_mixed_or_stale_objects(self):
        self.linux()
        second = self.objects / "0001.o"
        second.write_bytes(elf_object() + b"changed")
        with self.assertRaisesRegex(ValueError, "object digest"):
            posix_chat.objects_for(self.objects, "linux-x64")
        self.manifest()
        with patch.object(posix_chat, "current_inputs", return_value="0" * 64):
            with self.assertRaisesRegex(ValueError, "current sources"):
                posix_chat.link_linux(self.objects, self.luajit, self.output)
        (self.objects / "metadata.json").write_text('{"target":"linux-x64","count":2}')
        self.assert_link_rejected()

    def test_source_digest_is_relocatable_and_includes_generated_code(self):
        generated = self.root / "info.blood"
        generated.write_bytes(b"one\r\n")
        first = posix_chat.inputs_digest(self.root, "linux-x64", False)
        generated.write_bytes(b"one\n")
        self.assertEqual(first, posix_chat.inputs_digest(self.root, "linux-x64", False))
        generated.write_bytes(b"two\n")
        self.assertNotEqual(first, posix_chat.inputs_digest(self.root, "linux-x64", False))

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
        self.manifest(project=True)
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
        self.manifest("macos-arm64")
        self.assert_link_rejected()

    def test_emit_rejects_unknown_target_before_process(self):
        with self.assertRaises(ValueError):
            posix_chat.emit(self.compiler, self.clang, "freebsd-x64", self.output)
        self.assertFalse(self.output.exists())


class MacLink(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(posix_chat, "current_inputs", fixture_inputs))
        import macos_chat
        self.mac = macos_chat
        self.tmp = tempfile.TemporaryDirectory(prefix="zarya-mac-link-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.objects = self.root / "objects"
        self.objects.mkdir()
        (self.objects / "0000.o").write_bytes(macho_object())
        self.meta(False)
        self.output = self.root / "result"
        self.archive = self.root / "luajit.a"
        payload = macho_object() + bytes(1024)
        head = (f'{"object.o/":<16}{0:<12}{0:<6}{0:<6}{0:<8}{len(payload):<10}`\n').encode('ascii')
        self.archive.write_bytes(b'!<arch>\n' + head + payload + (b'\n' if len(payload) % 2 else b''))

    def meta(self, project):
        posix_chat.write_metadata(self.objects, "macos-arm64", project,
                                  posix_chat.current_inputs("macos-arm64", project))

    def platform(self, machine="arm64", version="15.2"):
        for fixture in (patch.object(sys, "platform", "darwin"),
                        patch.object(platform, "machine", return_value=machine),
                        patch.object(platform, "mac_ver", return_value=(version, ("", "", ""), machine))):
            fixture.start()
            self.addCleanup(fixture.stop)

    def commands(self, *, dynamic=False, fail=None):
        calls = []
        def execute(args, cwd, env, description):
            args = [str(arg) for arg in args]
            calls.append((args, dict(env), description))
            if description == fail:
                raise ValueError("fixture failure")
            if description == 'LuaJIT symbol check':
                return '\n'.join('000 T _' + name for name in self.mac.pinned.SYMBOLS)
            if description == 'macOS SDK lookup':
                return str(self.root)
            if description == 'Project source compile':
                source = Path(args[args.index('-c') + 1])
                if source.name == 'files.c':
                    self.assertTrue((source.parent / 'project_publish.c').is_file())
                Path(args[args.index('-o') + 1]).write_bytes(macho_object())
            if description == 'Chat link':
                Path(args[args.index('-o') + 1]).write_bytes(b'fixture executable')
            if description == 'Dependency check':
                dependency = '/usr/local/lib/libluajit.dylib' if dynamic else '/usr/lib/libSystem.B.dylib'
                return args[-1] + ':\n\t' + dependency + ' (compatibility version 1.0)\n'
            return 'ok'
        fixture = patch.object(posix_chat, 'macos_command', side_effect=execute)
        fixture.start()
        self.addCleanup(fixture.stop)
        fixture = patch.object(posix_chat.os, 'fchmod', create=True)
        fixture.start()
        self.addCleanup(fixture.stop)
        return calls

    def test_platform_and_profile_rejected_before_commands(self):
        with patch.object(posix_chat, 'macos_command', side_effect=AssertionError('unexpected command')):
            with patch.object(sys, 'platform', 'win32'), self.assertRaises(ValueError):
                posix_chat.link_macos(self.objects, self.archive, self.output)
            with patch.object(sys, 'platform', 'darwin'), patch.object(platform, 'machine', return_value='x86_64'), self.assertRaises(ValueError):
                posix_chat.link_macos(self.objects, self.archive, self.output)
            with patch.object(sys, 'platform', 'darwin'), patch.object(platform, 'machine', return_value='arm64'), \
                 patch.object(platform, 'mac_ver', return_value=('14.7', ('', '', ''), 'arm64')), self.assertRaises(ValueError):
                posix_chat.link_macos(self.objects, self.archive, self.output)
            self.platform()
            with self.assertRaises(ValueError):
                posix_chat.link_macos(self.objects, self.archive, self.output, project=True)
            self.assertFalse(self.output.exists())

    def test_private_and_project_link_compile_expected_inputs(self):
        self.platform()
        calls = self.commands()
        posix_chat.link_macos(self.objects, self.archive, self.output)
        self.assertEqual(self.output.read_bytes(), b'fixture executable')
        self.assertNotIn('Project source compile', [name for _, _, name in calls])
        self.assertIn('LuaJIT symbol check', [name for _, _, name in calls])
        self.assertIn('Code signature check', [name for _, _, name in calls])
        with self.assertRaises(ValueError):
            posix_chat.link_macos(self.objects, self.archive, self.output)
        self.output.unlink()
        calls.clear()
        self.meta(True)
        posix_chat.link_macos(self.objects, self.archive, self.output, project=True)
        sources = [Path(args[args.index('-c') + 1]).name for args, _, desc in calls if desc == 'Project source compile']
        self.assertEqual(sources, ['files.c', 'session_store.c', 'filter.c', 'build.c', 'interrupt.c', 'reader_tty.c', 'plugin_vm.c'])
        linked = next(args for args, _, desc in calls if desc == 'Chat link')
        self.assertIn('-mmacosx-version-min=15.0', linked)
        self.assertTrue(any(arg.endswith('files.o') for arg in linked))
        self.assertTrue(any(arg.endswith('session_store.o') for arg in linked))
        self.assertFalse(any(arg.endswith('project_publish.o') for arg in linked))

    def test_prebuilt_route_uses_shared_linker(self):
        self.platform()
        self.commands()
        with patch.object(posix_chat, 'finish_macos', wraps=posix_chat.finish_macos) as finish:
            posix_chat.link_macos(self.objects, self.archive, self.output)
        finish.assert_called_once()
        self.assertEqual(self.output.read_bytes(), b'fixture executable')

    def test_bad_archive_or_dynamic_lua_never_published(self):
        self.platform()
        calls = self.commands(dynamic=True)
        self.archive.write_bytes(b'not an archive')
        with self.assertRaises(ValueError):
            posix_chat.link_macos(self.objects, self.archive, self.output)
        self.assertEqual(calls, [])
        self.assertFalse(self.output.exists())
        payload = macho_object() + bytes(1024)
        head = (f'{"object.o/":<16}{0:<12}{0:<6}{0:<6}{0:<8}{len(payload):<10}`\n').encode('ascii')
        self.archive.write_bytes(b'!<arch>\n' + head + payload)
        with self.assertRaises(ValueError):
            posix_chat.link_macos(self.objects, self.archive, self.output)
        self.assertFalse(self.output.exists())
        self.assertNotIn('Ad hoc code signing', [name for _, _, name in calls])

    def test_failed_signature_and_missing_symbols_never_publish(self):
        self.platform()
        self.commands(fail='Code signature check')
        with self.assertRaises(ValueError):
            posix_chat.link_macos(self.objects, self.archive, self.output)
        self.assertFalse(self.output.exists())
        with patch.object(posix_chat, 'macos_command', return_value=''):
            with self.assertRaises(ValueError):
                posix_chat.link_macos(self.objects, self.archive, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
