# SPDX-License-Identifier: Apache-2.0
"""Offline checks for the Linux LuaJIT builder; no compiler or WSL needed."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import posix_luajit as builder


class PosixLuaJIT(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'new' / 'libluajit.a'
        self.linux = patch.object(builder.sys, 'platform', 'linux')
        self.machine = patch.object(builder.platform, 'machine', return_value='x86_64')
        self.linux.start()
        self.machine.start()
        self.addCleanup(self.linux.stop)
        self.addCleanup(self.machine.stop)

    def test_existing_output_and_bad_source_do_not_build(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b'keep')
        with patch.object(builder, 'command') as run:
            with self.assertRaisesRegex(ValueError, 'never overwritten'):
                builder.build(self.root / 'missing', self.output)
            run.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b'keep')
        source = self.root / 'bad.crate'
        source.write_bytes(b'not the pinned archive')
        other = self.root / 'other' / 'libluajit.a'
        with patch.object(builder, 'command') as run:
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                builder.build(source, other)
            run.assert_not_called()
        self.assertFalse(other.parent.exists())

    def test_wrong_platform_and_output_extension_are_rejected(self):
        with patch.object(builder.platform, 'machine', return_value='armv7'):
            with self.assertRaisesRegex(ValueError, 'native Linux'):
                builder.build(self.root / 'missing', self.output)
        with self.assertRaisesRegex(ValueError, 'extension'):
            builder.build(self.root / 'missing', self.root / 'out.lib')

    def test_archive_verification_checks_all_members_and_symbols(self):
        archive = self.root / 'libluajit.a'
        archive.write_bytes(b'!<arch>\n' + bytes(1024))
        headers = ('Class: ELF64\nMachine: Advanced Micro Devices X86-64\n' * 2)
        symbols = '\n'.join('0000 T ' + name for name in builder.pinned.SYMBOLS)
        with patch.object(builder, 'command', side_effect=['one.o\ntwo.o\n', headers, symbols]):
            builder.verify(archive, self.root, {}, 'x86_64')
        cases = [
            ['one.o\none.o\n'],
            ['one.o\ntwo.o\n', headers.replace('ELF64', 'ELF32', 1)],
            ['one.o\ntwo.o\n', headers.replace('X86-64', 'AArch64', 1)],
            ['one.o\ntwo.o\n', headers, '0000 T lua_close'],
            ['one.o\ntwo.o\n', 'Class: ELF64\nMachine: Advanced Micro Devices X86-64\n'],
        ]
        for outputs in cases:
            with self.subTest(outputs=outputs), patch.object(builder, 'command', side_effect=outputs):
                with self.assertRaises(ValueError):
                    builder.verify(archive, self.root, {}, 'x86_64')
        archive.write_bytes(b'bad archive' + bytes(1024))
        with patch.object(builder, 'command') as run:
            with self.assertRaisesRegex(ValueError, 'not an archive'):
                builder.verify(archive, self.root, {}, 'x86_64')
            run.assert_not_called()

    def test_build_uses_isolated_tools_and_refuses_publication_race(self):
        payload = b'fake static archive'
        def extract(_data, tree):
            (tree / 'src').mkdir(parents=True)
        def compile_archive(args, cwd, env, what):
            self.assertEqual(args, ['/usr/bin/make', '-f', 'Makefile', 'BUILDMODE=static',
                                    'CC=/usr/bin/gcc', 'libluajit.a'])
            self.assertEqual(set(env), {'PATH', 'HOME', 'LC_ALL', 'TZ', 'SOURCE_DATE_EPOCH'})
            self.assertNotIn(str(self.root), str(cwd))
            (cwd / 'libluajit.a').write_bytes(payload)
        with patch.object(builder.pinned, 'input_bytes', return_value=b'pinned'), \
             patch.object(builder.pinned, 'extract', side_effect=extract), \
             patch.object(builder.Path, 'is_file', return_value=True), \
             patch.object(builder, 'command', side_effect=compile_archive), \
             patch.object(builder, 'verify'):
            builder.build(self.root / 'source.crate', self.output)
        self.assertEqual(self.output.read_bytes(), payload)

        other = self.root / 'race' / 'libluajit.a'
        def race(*_args):
            other.parent.mkdir()
            other.write_bytes(b'concurrent')
        with patch.object(builder.pinned, 'input_bytes', return_value=b'pinned'), \
             patch.object(builder.pinned, 'extract', side_effect=extract), \
             patch.object(builder.Path, 'is_file', return_value=True), \
             patch.object(builder, 'command', side_effect=compile_archive), \
             patch.object(builder, 'verify', side_effect=race):
            with self.assertRaises(FileExistsError):
                builder.build(self.root / 'source.crate', other)
        self.assertEqual(other.read_bytes(), b'concurrent')


if __name__ == '__main__':
    unittest.main()
