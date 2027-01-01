# SPDX-License-Identifier: Apache-2.0
"""Exercise POSIX preview setup without a compiler, real model or GPU."""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import posix_setup as setup
from test_posix_chat import elf_object, fixture_inputs, macho_object


class PreviewSetup(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(setup.posix_chat, "current_inputs", fixture_inputs))
        self.temp = tempfile.TemporaryDirectory(prefix='posix-preview-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.objects = self.root / 'objects'
        self.objects.mkdir()
        self.archive = self.root / 'libluajit.a'
        self.archive.write_bytes(b'trusted test archive')
        self.source = self.root / 'lua.crate'
        self.source.write_bytes(b'trusted test source')
        self.prefix = self.root / 'new-preview'
        if os.name == 'nt':
            # Windows cannot flush a read-only descriptor; the implementation
            # runs on POSIX and its durability checks run there.
            patcher = patch.object(setup, 'sync_file')
            patcher.start()
            self.addCleanup(patcher.stop)

    def manifest(self, target='linux-x64', project=True):
        (self.objects / '0000.o').write_bytes(elf_object() if target == 'linux-x64' else macho_object())
        setup.posix_chat.write_metadata(self.objects, target, project, setup.posix_chat.current_inputs(target, project))

    @staticmethod
    def fake_executable(_objects, _archive, output, project=False):
        assert project
        output.write_bytes(b'new test executable')
        output.chmod(0o755)

    @staticmethod
    def fake_link(src, dest, *, follow_symlinks):
        assert follow_symlinks is False
        with open(src, 'rb') as source, open(dest, 'xb') as target:
            target.write(source.read())

    def test_full_regression_runs_each_script_with_its_own_interface(self):
        exe = self.prefix / 'zarya-posix'
        for system in ('linux', 'darwin'):
            with self.subTest(system=system), patch.object(setup.sys, 'platform', system), \
                 patch.object(setup, 'preview_executable', return_value=exe), \
                 patch.object(setup, 'smoke') as smoke, patch.object(setup.subprocess, 'run') as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                setup.check('check', ['--preview', '--prefix', str(self.prefix), '--offline', '--full'])
                smoke.assert_called_once_with(exe)
                expected = ['posix_files', 'posix_project', 'posix_sessions', 'posix_create', 'posix_replace',
                            'posix_interrupt', 'posix_progress', 'posix_intent', 'posix_spec', 'posix_reader', 'native_reader', 'native_blocks', 'native_laptop']
                if system == 'linux':
                    expected += ['posix_sandbox', 'posix_filter', 'posix_build']
                self.assertEqual(len(run.call_args_list), len(expected))
                for case, call in zip(expected, run.call_args_list):
                    cmd = call.args[0]
                    self.assertEqual(Path(cmd[4]).name, f'{case}.py')
                    self.assertNotIn('ZARYA_RUST_ORACLE', call.kwargs['env'])
                    self.assertEqual(cmd[5:], [] if case in ('posix_files', 'posix_sandbox') else [str(exe)])
                    self.assertTrue(call.kwargs['check'])
                    self.assertEqual(call.kwargs['stdin'], subprocess.DEVNULL)

    def test_optional_guest_and_bwrap_are_explicit_and_linux_only(self):
        exe = self.prefix / 'zarya-posix'
        base = ['--preview', '--prefix', str(self.prefix)]
        extras = ['--kernel', str(self.source), '--bwrap', str(self.archive)]
        with patch.object(setup, 'preview_executable', return_value=exe) as get, \
             patch.object(setup, 'smoke'), patch.object(setup.os, 'access', return_value=True), \
             patch.object(setup.subprocess, 'run') as run, contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            for system, invalid in [('linux', extras), ('darwin', ['--full', *extras]),
                                    ('linux', ['--full', '--kernel', 'relative'])]:
                with patch.object(setup.sys, 'platform', system), self.assertRaises(SystemExit):
                    setup.check('check', base + invalid)
            get.assert_not_called()
            with patch.object(setup.sys, 'platform', 'linux'):
                setup.check('check', base + ['--full', *extras])
            cases = [call.args[0][5:] for call in run.call_args_list]
            self.assertEqual(cases[-2], [str(exe), '--bwrap', str(self.archive)])
            self.assertEqual(cases[-1], ['--kernel', str(self.source), '--client', str(exe)])
            self.assertEqual(cases[-4], [])

    def test_full_regression_stops_on_a_failed_suite(self):
        with patch.object(setup.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'cc')) as run, \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
            setup.regression(self.prefix / 'zarya-posix')
        self.assertEqual(run.call_count, 1)

    def test_install_stages_fresh_native_objects_then_releases_temporary_tree(self):
        for target in ("linux-x64", "macos-arm64"):
            with self.subTest(target=target), patch.object(setup, "preview_target", return_value=target), \
                 patch.object(setup.posix_chat, "emit") as emit, patch.object(setup, "setup_preview") as link:
                compiler, clang = self.root / "blood", self.root / "clang"
                setup.install(self.root, self.prefix, compiler=compiler, clang=clang, luajit=self.archive)
                staged = emit.call_args.args[3]
                emit.assert_called_once_with(compiler, clang, target, staged, project=True)
                link.assert_called_once_with(staged, self.prefix, luajit=self.archive, luajit_source=None)
                self.assertFalse(staged.parent.exists())

    def test_install_checks_prefix_before_invoking_compiler(self):
        self.prefix.mkdir()
        with patch.object(setup, "preview_target", return_value="linux-x64"), \
             patch.object(setup.posix_chat, "emit") as emit, self.assertRaises(ValueError):
            setup.install(self.root, self.prefix, compiler=Path("cc"), clang=Path("clang"), luajit=self.archive)
        emit.assert_not_called()

    def test_default_project_objects_follow_host_architecture(self):
        for target in ("linux-x64", "macos-arm64"):
            objects = self.root / "out/inspect" / target
            objects.mkdir(parents=True)
            with patch.object(setup, "preview_target", return_value=target), \
                 patch.object(setup, "setup_preview") as link:
                setup.install(self.root, self.root/"out/zarya", luajit_source=self.source)
                link.assert_called_once_with(objects, self.root/"out/zarya", luajit=None, luajit_source=self.source)

    def test_linux_static_archive_publishes_only_after_smoke(self):
        self.manifest()
        observed = []
        def smoke(exe):
            observed.append(exe.read_bytes())
            self.assertFalse(self.prefix.exists())
        with patch.object(setup.sys, 'platform', 'linux'), \
             patch.object(setup.platform, 'machine', return_value='x86_64'), \
             patch.object(setup.posix_chat, 'link_linux', side_effect=self.fake_executable) as link, \
             patch.object(setup, 'smoke', side_effect=smoke), \
             patch.object(setup, 'sync_directory') as sync, \
             patch.object(setup.os, 'link', side_effect=self.fake_link):
            result = setup.setup_preview(self.objects, self.prefix, luajit=self.archive)
        self.assertEqual(result, self.prefix / 'zarya-posix')
        self.assertEqual(result.read_bytes(), b'new test executable')
        self.assertEqual(observed, [b'new test executable'])
        self.assertEqual(link.call_args.kwargs, {'project': True})
        self.assertEqual(sync.call_count, 2)

    def test_linux_source_and_macos_source_or_archive_use_correct_builders(self):
        def fake_lua(_source, output):
            output.write_bytes(b'fresh lua')
        def fake_mac_source(_source, objects, output, project=False):
            self.fake_executable(objects, _source, output, project)
        cases = [('linux', 'x86_64', 'linux-x64', 'source'),
                 ('darwin', 'arm64', 'macos-arm64', 'source'),
                 ('darwin', 'arm64', 'macos-arm64', 'archive')]
        for system, machine, target, kind in cases:
            with self.subTest(system=system, kind=kind):
                self.manifest(target)
                dest = self.root / (system + '-' + kind)
                with patch.object(setup.sys, 'platform', system), \
                     patch.object(setup.platform, 'machine', return_value=machine), \
                     patch.object(setup.posix_chat, 'macos_platform'), \
                     patch.object(setup.posix_luajit, 'build', side_effect=fake_lua) as lua, \
                     patch.object(setup.macos_chat, 'build', side_effect=fake_mac_source) as mac_source, \
                     patch.object(setup.posix_chat, 'link_linux', side_effect=self.fake_executable) as linux, \
                     patch.object(setup.posix_chat, 'link_macos', side_effect=self.fake_executable) as mac, \
                     patch.object(setup, 'smoke'), patch.object(setup, 'sync_directory'), \
                     patch.object(setup.os, 'link', side_effect=self.fake_link):
                    kwargs = {'luajit_source': self.source} if kind == 'source' else {'luajit': self.archive}
                    result = setup.setup_preview(self.objects, dest, **kwargs)
                self.assertTrue(result.is_file())
                self.assertEqual(lua.called, system == 'linux' and kind == 'source')
                self.assertEqual(mac_source.called, system == 'darwin' and kind == 'source')
                self.assertEqual(linux.called, system == 'linux')
                self.assertEqual(mac.called, system == 'darwin' and kind == 'archive')

    def test_wrong_profile_existing_prefix_and_smoke_failure_never_publish(self):
        self.manifest(project=False)
        with patch.object(setup.sys, 'platform', 'linux'), \
             patch.object(setup.platform, 'machine', return_value='x86_64'), \
             patch.object(setup.posix_chat, 'link_linux', side_effect=self.fake_executable) as link:
            with self.assertRaises(ValueError):
                setup.setup_preview(self.objects, self.prefix, luajit=self.archive)
            link.assert_not_called()
            self.manifest()
            self.prefix.mkdir()
            keep = self.prefix / 'unrelated'
            keep.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                setup.setup_preview(self.objects, self.prefix, luajit=self.archive)
            self.assertEqual(keep.read_bytes(), b'keep')
            other = self.root / 'smoke-failed'
            with patch.object(setup, 'smoke', side_effect=ValueError('smoke failed')):
                with self.assertRaisesRegex(ValueError, 'smoke failed'):
                    setup.setup_preview(self.objects, other, luajit=self.archive)
            self.assertFalse(other.exists())

    def test_concurrent_destination_is_never_overwritten_or_removed(self):
        self.manifest()
        def race(_src, dest, **_kwargs):
            Path(dest).write_bytes(b'other writer')
            raise FileExistsError('fixture late arrival')
        with patch.object(setup.sys, 'platform', 'linux'), \
             patch.object(setup.platform, 'machine', return_value='x86_64'), \
             patch.object(setup.posix_chat, 'link_linux', side_effect=self.fake_executable), \
             patch.object(setup, 'smoke'), patch.object(setup.os, 'link', side_effect=race):
            with self.assertRaises(FileExistsError):
                setup.setup_preview(self.objects, self.prefix, luajit=self.archive)
        self.assertEqual((self.prefix / 'zarya-posix').read_bytes(), b'other writer')

    def test_installed_preview_requires_native_executable(self):
        self.prefix.mkdir()
        exe = self.prefix / 'zarya-posix'
        (self.prefix / 'zarya').write_bytes(b'legacy')
        with patch.object(setup, 'preview_target', return_value='linux-x64') as target:
            with self.assertRaisesRegex(ValueError, 'setup --preview'):
                setup.preview_executable(self.prefix)
            for obj, offset, kind, host in ((elf_object(), 16, 2, 'linux-x64'),
                                             (elf_object(), 16, 3, 'linux-x64'),
                                             (macho_object(), 12, 2, 'macos-arm64')):
                target.return_value = host
                exe.write_bytes(obj)
                exe.chmod(0o755)
                with self.assertRaisesRegex(ValueError, host):
                    setup.preview_executable(self.prefix)
                exe.write_bytes(obj[:offset] + bytes([kind]) + obj[offset + 1:])
                self.assertEqual(setup.preview_executable(self.prefix), exe)
            target.return_value = 'linux-x64'
            with self.assertRaisesRegex(ValueError, 'linux-x64'):
                setup.preview_executable(self.prefix)
            with patch.object(setup.os, 'access', return_value=False), self.assertRaisesRegex(
                    ValueError, 'setup --preview'):
                setup.preview_executable(self.prefix)
            with patch.object(Path, 'is_symlink', return_value=True), self.assertRaisesRegex(
                    ValueError, 'setup --preview'):
                setup.preview_executable(self.prefix)

    def test_preview_rejects_unsupported_hosts(self):
        for system, machine in [('win32', 'AMD64'), ('darwin', 'x86_64'), ('linux', 'aarch64')]:
            with patch.object(setup.sys, 'platform', system), \
                 patch.object(setup.platform, 'machine', return_value=machine), \
                 self.assertRaisesRegex(ValueError, 'native Linux'):
                setup.preview_executable(self.prefix)

    def test_preview_actions_require_explicit_installation(self):
        args = ['--preview', '--prefix', str(self.prefix)]
        exe = self.prefix / 'zarya-posix'
        for action in ('check', 'demo', 'doctor'):
            with self.subTest(action=action), patch.object(setup, 'preview_executable', return_value=exe) as get, \
                 patch.object(setup, 'smoke') as smoke, patch.object(setup.subprocess, 'run') as run, \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                for invalid in (args[1:], args[:1], [*args, '--download']):
                    with self.assertRaises(SystemExit):
                        setup.check(action, invalid)
                get.assert_not_called()
                self.assertEqual(setup.check(action, args + (['--offline'] if action == 'check' else [])), 0)
                get.assert_called_once_with(self.prefix)
                if action == 'doctor':
                    smoke.assert_not_called()
                    run.assert_called_once_with([str(exe), '--version'], check=True, timeout=15,
                                                stdin=subprocess.DEVNULL)
                else:
                    run.assert_not_called()
                    smoke.assert_called_once_with(exe)

    def test_smoke_exercises_read_tool_through_loopback(self):
        def run(command, **kwargs):
            self.assertEqual(command[1:], ['--read-only', '-p', '-'])
            self.assertEqual(kwargs['input'], setup.QUESTION.encode())
            env = kwargs['env']
            self.assertNotIn('HTTP_PROXY', env)
            self.assertNotIn('PYTHONPATH', env)
            self.assertEqual((kwargs['cwd'] / 'probe.txt').read_text(encoding='utf-8'), setup.FILE_TEXT)
            address = urlsplit(env['ZARYA_URL'])
            tools = [{'function': {'name': n}} for n in ('read', 'ls', 'find', 'grep')]
            def post(messages):
                connection = http.client.HTTPConnection(address.hostname, address.port, timeout=3)
                connection.request('POST', address.path + '/chat/completions',
                                   json.dumps({'stream': True, 'tools': tools, 'messages': messages}))
                response = connection.getresponse()
                data = response.read()
                connection.close()
                self.assertEqual(response.status, 200)
                return data
            first = post([{'role': 'user', 'content': setup.QUESTION}])
            self.assertIn(b'preview-read', first)
            second = post([{'role': 'tool', 'tool_call_id': 'preview-read', 'content': setup.FILE_TEXT}])
            self.assertIn(setup.ANSWER.encode(), second)
            return subprocess.CompletedProcess(command, 0, setup.ANSWER.encode() + b'\n', b'')
        with patch.object(setup.subprocess, 'run', side_effect=run):
            setup.smoke(self.root / 'fake')

    def test_smoke_refuses_a_fabricated_read_result(self):
        def run(command, **kwargs):
            address = urlsplit(kwargs['env']['ZARYA_URL'])
            tools = [{'function': {'name': n}} for n in ('read', 'ls', 'find', 'grep')]
            def post(messages):
                connection = http.client.HTTPConnection(address.hostname, address.port, timeout=3)
                connection.request('POST', address.path + '/chat/completions',
                                   json.dumps({'stream': True, 'tools': tools, 'messages': messages}))
                response = connection.getresponse()
                response.read()
                status = response.status
                connection.close()
                return status
            self.assertEqual(post([{'role': 'user', 'content': setup.QUESTION}]), 200)
            self.assertEqual(post([{'role': 'tool', 'tool_call_id': 'preview-read', 'content': 'invented'}]), 400)
            return subprocess.CompletedProcess(command, 0, setup.ANSWER.encode() + b'\n', b'')
        with patch.object(setup.subprocess, 'run', side_effect=run), \
             self.assertRaisesRegex(ValueError, 'smoke test'):
            setup.smoke(self.root / 'fake')

    def test_cli_requires_explicit_preview_and_passes_arguments(self):
        argv = ['--objects', str(self.objects), '--prefix', str(self.prefix), '--luajit', str(self.archive)]
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            setup.main(argv)
        with patch.object(setup, 'setup_preview', return_value=self.prefix / 'zarya-posix') as install, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(setup.main(['--preview', *argv]), 0)
        install.assert_called_once_with(self.objects, self.prefix, luajit=self.archive, luajit_source=None)


if __name__ == '__main__':
    unittest.main(verbosity=2)
