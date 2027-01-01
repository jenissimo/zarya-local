# SPDX-License-Identifier: Apache-2.0
"""Host-independent validation of the macOS private chat builder."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import macos_chat as mac


def obj(cpu=0x100000c):
    return struct.pack('<IIIIIIII', 0xfeedfacf, cpu, 0, 1, 0, 0, 0, 0)


def member(name, data):
    header = (f'{name:<16}{0:<12}{0:<6}{0:<6}{0:<8}{len(data):<10}`\n').encode('ascii')
    return header + data + (b'\n' if len(data) % 2 else b'')


def archive(cpu=0x100000c):
    return b'!<arch>\n' + member('object.o/', obj(cpu) + bytes(1024))


class MacBuilder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.objects = self.root / 'objects'
        self.objects.mkdir()
        (self.objects / 'metadata.json').write_text(json.dumps({'target': 'macos-arm64', 'count': 1}))
        (self.objects / '0000.o').write_bytes(obj())
        self.output = self.root / 'chat'
        self.source = self.root / 'source.crate'
        self.source.write_bytes(b'fixture')

    def test_objects_reject_wrong_target_count_extra_and_bad_architecture(self):
        self.assertEqual(len(mac.objects_for(self.objects)), 1)
        meta = self.objects / 'metadata.json'
        for info in ({'target': 'linux-x64', 'count': 1}, {'target': 'macos-arm64', 'count': True},
                     {'target': 'macos-arm64', 'count': 2}):
            meta.write_text(json.dumps(info))
            with self.assertRaises(ValueError): mac.objects_for(self.objects)
        meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1}))
        (self.objects / 'extra').write_bytes(b'x')
        with self.assertRaises(ValueError): mac.objects_for(self.objects)
        (self.objects / 'extra').unlink()
        (self.objects / '0000.o').write_bytes(obj(0x1000007))
        with self.assertRaises(ValueError): mac.objects_for(self.objects)

    def test_object_profile_requires_explicit_matching_flag(self):
        meta = self.objects / 'metadata.json'
        for marker in (None, False, 1, 'true'):
            meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1, 'project': marker}))
            with self.subTest(marker=marker):
                with self.assertRaises(ValueError): mac.objects_for(self.objects)
                with self.assertRaises(ValueError): mac.objects_for(self.objects, project=True)
        meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1, 'project': True}))
        self.assertEqual(len(mac.objects_for(self.objects, project=True)), 1)
        with self.assertRaises(ValueError): mac.objects_for(self.objects)
        meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1}))
        with self.assertRaises(ValueError): mac.objects_for(self.objects, project=True)
        meta.write_text('{"target":"macos-arm64","count":1,"project":true,"project":false}')
        with self.assertRaises(ValueError): mac.objects_for(self.objects, project=True)

    def test_archive_checks_every_object_and_required_symbols(self):
        path = self.root / 'lib.a'
        symbols = '\n'.join('000 T _' + s for s in mac.pinned.SYMBOLS)
        with patch.object(mac, 'command', return_value=symbols):
            path.write_bytes(archive())
            mac.verify_archive(path, self.root, {})
            path.write_bytes(archive() + member('bad.o/', obj(0x1000007)))
            with self.assertRaises(ValueError): mac.verify_archive(path, self.root, {})
            path.write_bytes(archive()[:-1])
            with self.assertRaises(ValueError): mac.verify_archive(path, self.root, {})
        path.write_bytes(archive())
        with patch.object(mac, 'command', return_value=''):
            with self.assertRaises(ValueError): mac.verify_archive(path, self.root, {})

    def mock_build(self, dependency='/usr/lib/libSystem.B.dylib', failing=None):
        calls = []
        def command(args, cwd, env, description):
            args = list(map(str, args))
            calls.append((args, dict(env), description))
            if failing == description: raise ValueError('fixture failure')
            if description == 'macOS SDK lookup': return str(self.root)
            if description == 'Project source compile':
                source = Path(args[args.index('-c') + 1])
                if source.name == 'files.c':
                    include = source.parent / 'project_publish.c'
                    self.assertIn('#include "project_publish.c"', source.read_text(encoding='utf-8'))
                    self.assertTrue(include.is_file(), 'include must exist while files.c is compiled')
                    self.assertEqual(include.read_bytes(),
                                     (mac.posix_chat.blood_chat.CORE / 'posix' / 'project_publish.c').read_bytes())
                Path(args[args.index('-o') + 1]).write_bytes(obj())
            if description == 'Chat link':
                project = any(name == 'Project source compile' for _, _, name in calls)
                self.assertEqual((Path(cwd) / 'project_publish.c').is_file(), project)
                self.assertNotIn('project_publish.o', [Path(arg).name for arg in args])
                Path(args[args.index('-o') + 1]).write_bytes(b'signed executable')
            if description == 'Dependency check': return args[-1] + ':\n\t' + dependency + ' (compatibility version 1.0)\n'
            return 'ok'
        def extract(data, tree): (tree / 'src').mkdir(parents=True)
        patches = [patch.object(mac.sys, 'platform', 'darwin'), patch.object(mac.posix_chat.platform, 'machine', return_value='arm64'),
                   patch.object(mac.posix_chat.platform, 'mac_ver', return_value=('15.2', ('', '', ''), 'arm64')),
                   patch.object(mac.pinned, 'input_bytes', return_value=b'checked'),
                   patch.object(mac.pinned, 'extract', side_effect=extract),
                   patch.object(mac, 'verify_archive'), patch.object(mac, 'command', side_effect=command),
                   patch.object(mac.posix_chat.os, 'fchmod', create=True)]
        for p in patches: p.start(); self.addCleanup(p.stop)
        return calls

    def test_build_commands_sign_verify_run_and_publish(self):
        calls = self.mock_build()
        mac.build(self.source, self.objects, self.output)
        self.assertEqual(self.output.read_bytes(), b'signed executable')
        by_name = {name: (args, env) for args, env, name in calls}
        self.assertNotIn('Project source compile', by_name)
        make, env = by_name['LuaJIT static build']
        self.assertIn('BUILDMODE=static', make)
        self.assertIn('CC=/usr/bin/clang', make)
        self.assertEqual(env['MACOSX_DEPLOYMENT_TARGET'], '15.0')
        self.assertEqual(by_name['Chat link'][0][1:4], ['--sdk', 'macosx', 'clang'])
        self.assertIn('--sign', by_name['Ad hoc code signing'][0])
        self.assertIn('--strict', by_name['Code signature check'][0])
        self.assertEqual(by_name['Local version check'][0][-1], '--version')
        with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output)
        self.assertEqual(self.output.read_bytes(), b'signed executable')

    def test_project_profile_compiles_and_links_checked_native_source(self):
        meta = self.objects / 'metadata.json'
        meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1, 'project': True}))
        calls = self.mock_build()
        mac.build(self.source, self.objects, self.output, project=True)
        by_name = {name: args for args, _, name in calls}
        commands = [args for args, _, name in calls if name == 'Project source compile']
        self.assertEqual([Path(args[args.index('-c') + 1]).name for args in commands],
                         ['files.c', 'session_store.c', 'filter.c', 'build.c', 'interrupt.c', 'reader_tty.c'])
        self.assertFalse(any(Path(arg).name in ('supervise_linux.o', 'sandbox_linux.o')
                             for arg in by_name['Chat link']))
        for args in commands:
            self.assertIn(Path(args[args.index('-o') + 1]), [Path(arg) for arg in by_name['Chat link']])
        compile_args = by_name['Project source compile']
        self.assertEqual(compile_args[1:4], ['--sdk', 'macosx', 'clang'])
        self.assertIn('-arch', compile_args)
        self.assertIn('arm64', compile_args)
        self.assertIn('-mmacosx-version-min=15.0', compile_args)
        self.assertIn('-std=c11', compile_args)
        self.assertIn('-c', compile_args)
        project_obj = compile_args[compile_args.index('-o') + 1]
        self.assertIn(project_obj.casefold(), [arg.casefold() for arg in by_name['Chat link']])
        self.assertIn('Dependency check', by_name)
        self.assertIn('Code signature check', by_name)
        self.assertIn('Local version check', by_name)
        self.assertEqual(self.output.read_bytes(), b'signed executable')

    def test_bad_project_object_never_links_or_publishes(self):
        meta = self.objects / 'metadata.json'
        meta.write_text(json.dumps({'target': 'macos-arm64', 'count': 1, 'project': True}))
        calls = self.mock_build()
        with patch.object(mac.posix_chat, 'validate_object', side_effect=[None, ValueError('bad project object')]):
            with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output, project=True)
        self.assertNotIn('Chat link', [name for _, _, name in calls])
        self.assertFalse(self.output.exists())

    def test_project_compile_failure_does_not_link(self):
        (self.objects / 'metadata.json').write_text(json.dumps({'target': 'macos-arm64', 'count': 1, 'project': True}))
        calls = self.mock_build(failing='Project source compile')
        with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output, project=True)
        self.assertNotIn('Chat link', [name for _, _, name in calls])
        self.assertFalse(self.output.exists())

    def test_invalid_built_archive_never_links_or_publishes(self):
        calls = self.mock_build()
        with patch.object(mac, 'verify_archive', side_effect=ValueError('bad archive')):
            with self.assertRaises(ValueError):
                mac.build(self.source, self.objects, self.output)
        self.assertNotIn('Chat link', [name for _, _, name in calls])
        self.assertFalse(self.output.exists())

    def test_source_route_uses_shared_linker(self):
        self.mock_build()
        with patch.object(mac.posix_chat, 'finish_macos', wraps=mac.posix_chat.finish_macos) as finish:
            mac.build(self.source, self.objects, self.output)
        finish.assert_called_once()
        self.assertEqual(self.output.read_bytes(), b'signed executable')

    def test_dynamic_lua_never_publishes(self):
        self.mock_build('/usr/local/lib/libluajit-5.1.dylib')
        with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output)
        self.assertFalse(self.output.exists())

    def test_failed_signing_never_publishes(self):
        self.mock_build(failing='Ad hoc code signing')
        with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output)
        self.assertFalse(self.output.exists())

    def test_wrong_platform_or_version_fails_before_build(self):
        with patch.object(mac.sys, 'platform', 'darwin'), patch.object(mac.posix_chat.platform, 'machine', return_value='x86_64'):
            with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output)
        with patch.object(mac.sys, 'platform', 'darwin'), patch.object(mac.posix_chat.platform, 'machine', return_value='arm64'), \
             patch.object(mac.posix_chat.platform, 'mac_ver', return_value=('14.7', ('', '', ''), 'arm64')):
            with self.assertRaises(ValueError): mac.build(self.source, self.objects, self.output)
        self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
