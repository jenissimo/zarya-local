# SPDX-License-Identifier: Apache-2.0
"""Test the CI driver without a compiler, subprocess, model or network."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ci_windows_blood as ci


class WindowsBloodCI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ci-driver-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.compiler = self.root / 'blood.exe'
        self.lua = self.root / 'lua.crate'
        self.bash = self.root / 'bash.exe'
        for path in (self.compiler, self.lua, self.bash):
            path.write_bytes(b'test-only input')
        self.reviewed = {'SOURCE_FILES.txt': b'placeholder', 'core/old.rs': b'legacy',
                         'core/native/main.blood': b'new'}

    def run_pipeline(self, side_effect, *, legacy=None):
        with patch.object(ci.sys, 'platform', 'win32'), \
             patch.object(ci.platform, 'machine', return_value='AMD64'), \
             patch.object(ci.check_sources, 'reviewed_sources', return_value=self.reviewed) as review, \
             patch.object(ci.subprocess, 'run', side_effect=side_effect), patch('builtins.print'):
            ci.pipeline(self.compiler, self.lua, self.bash, legacy=legacy)
        review.assert_called_once_with(index=True)

    def test_fresh_export_full_checks_and_local_environment(self):
        legacy = self.root / 'previous' / 'zarya.exe'
        legacy.parent.mkdir()
        legacy.write_bytes(b'previous executable')
        calls = []

        def run(command, **options):
            calls.append((command, options))
            src = options['cwd']
            env = options['env']
            self.assertIs(options['check'], True)
            self.assertIs(options['stdin'], subprocess.DEVNULL)
            self.assertNotIn('HTTP_PROXY', env)
            self.assertNotIn('ZARYA_URL', env)
            self.assertNotIn('ZARYA_TEST_BUN', env)
            self.assertNotIn('ZE_BENCH_PREFIX', env if '-m' not in command else {})
            self.assertEqual(env['ZARYA_BASH'], str(self.bash.resolve()))
            self.assertEqual(env['ZARYA_VIBE_OFFLINE'], '1')
            self.assertEqual(env['PYTHONNOUSERSITE'], '1')
            self.assertEqual(command[1:4], ['-B', '-X', 'utf8'])
            if 'setup' in command:
                prefix = Path(command[command.index('--prefix') + 1])
                self.assertFalse(prefix.exists())
                self.assertFalse((src / 'core/old.rs').exists())
                self.assertEqual((src / 'core/native/main.blood').read_bytes(), b'new')
                self.assertIn('--offline', command)
                self.assertIn('--test', command)
                self.assertEqual(Path(command[command.index('--compiler') + 1]), self.compiler.resolve())
                self.assertEqual(Path(command[command.index('--luajit-source') + 1]), self.lua.resolve())
                prefix.mkdir()
                (prefix / 'zarya.exe').write_bytes(b'new executable')
                (prefix / 'native-blood.txt').write_bytes(b'zarya-blood-v1\n')
            if 'check' in command:
                self.assertIn('--wall', command)
                self.assertIn('--offline', command)
                self.assertEqual((Path(command[command.index('--prefix') + 1]) / 'zarya.exe').read_bytes(), b'new executable')
            if str(command[4]).endswith('build_luajit.py'):
                library = Path(command[command.index('--output') + 1])
                self.assertFalse(library.exists())
                library.write_bytes(b'fresh archive')
            if str(command[4]).endswith(('native_tui_copy.py', 'native_paste.py', 'native_fetch_stop.py', 'native_append.py',
                                          'native_publish_race.py', 'native_undo_interrupt.py')):
                self.assertEqual(Path(command[command.index('--luajit') + 1]).read_bytes(), b'fresh archive')
                if str(command[4]).endswith('native_undo_interrupt.py'):
                    self.assertEqual(Path(command[command.index('--client') + 1]).read_bytes(), b'new executable')
            if '-m' in command:
                self.assertEqual(src.name, 'engine')
                self.assertEqual((Path(env['ZE_BENCH_PREFIX']) / 'zarya.exe').read_bytes(), b'new executable')
                self.assertEqual(command[-4:], ['unittest', 'discover', '-s', 'tests'])
            return subprocess.CompletedProcess(command, 0)

        with patch.dict(os.environ, {'ZARYA_URL': 'http://foreign', 'ZARYA_TEST_BUN': 'foreign',
                                     'ZE_BENCH_PREFIX': 'foreign', 'HTTP_PROXY': 'foreign'}):
            self.run_pipeline(run, legacy=legacy)
        self.assertEqual(len(calls), 18)
        for (cmd, _), script in zip(calls[4:6], ('native_sessions.py', 'native_recovery.py'), strict=True):
            self.assertEqual(Path(cmd[4]).name, script)
            self.assertEqual(Path(cmd[-1]), legacy.resolve())
            self.assertEqual(Path(cmd[-2]).parent.name, 'fresh-client')
        self.assertEqual([Path(cmd[4]).name for cmd, _ in calls[6:11]],
                         ['shader_install.py', 'shader.py', 'build_luajit.py', 'blood_chat.py', 'blood_chat.py'])
        minimal = calls[9][0]
        self.assertIn('--test', minimal)
        self.assertNotIn('--agent', minimal)
        self.assertEqual(Path(calls[10][0][-1]), Path(minimal[minimal.index('--prefix') + 1]) / 'zarya-chat.exe')
        self.assertTrue(str(calls[0][0][4]).endswith('check_sources.py'))
        self.assertTrue(str(calls[1][0][4]).endswith('release.py'))
        self.assertIn('setup', calls[2][0])
        self.assertIn('check', calls[3][0])

    def test_failed_build_stops_before_check_or_engine_suite(self):
        calls = []
        def run(command, **options):
            calls.append(command)
            if 'setup' in command:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_pipeline(run)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any('check' in command or '-m' in command for command in calls))

    def test_child_path_excludes_rust_toolchains_and_git_overrides(self):
        safe = self.root / 'safe'
        safe.mkdir()
        old = self.root / 'old'
        old.mkdir()
        (old / 'rustc.exe').touch()
        path = os.pathsep.join(('.', str(safe), str(old), ''))
        with patch.dict(os.environ, {'PATH': path, 'GIT_DIR': 'external', 'CARGO': 'cargo'}):
            env = ci.environment(self.bash)
        self.assertEqual(env['PATH'], str(safe))
        self.assertNotIn('GIT_DIR', env)
        self.assertNotIn('CARGO', env)

    def test_inaccessible_toolchain_is_excluded_from_path(self):
        original = Path.stat
        def restricted(path, *args, **kwargs):
            if path == self.root / 'rustc.exe':
                raise PermissionError('inherited but inaccessible')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'stat', restricted):
            self.assertFalse(ci.usable_directory(self.root))
        self.assertTrue(ci.usable_directory(self.root))
        self.assertFalse(ci.usable_directory(self.root / 'missing'))

    def test_missing_or_wrong_fresh_marker_stops_before_checks(self):
        calls = []
        def run(command, **options):
            calls.append(command)
            if 'setup' in command:
                prefix = Path(command[command.index('--prefix') + 1])
                prefix.mkdir()
                (prefix / 'zarya.exe').write_bytes(b'bad')
                (prefix / 'native-blood.txt').write_bytes(b'not the marker')
            return subprocess.CompletedProcess(command, 0)
        with self.assertRaisesRegex(ValueError, 'Fresh native build'):
            self.run_pipeline(run)
        self.assertEqual(len(calls), 3)

    def test_failed_safety_checks_stop_fault_and_engine_runs(self):
        calls = []
        def run(command, **options):
            calls.append(command)
            if 'setup' in command:
                prefix = Path(command[command.index('--prefix') + 1])
                prefix.mkdir()
                (prefix / 'zarya.exe').write_bytes(b'new')
                (prefix / 'native-blood.txt').write_bytes(b'zarya-blood-v1\n')
            if 'check' in command:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_pipeline(run)
        self.assertEqual(len(calls), 4)
        self.assertFalse(any('-m' in command for command in calls))

    def test_missing_input_fails_before_inventory_or_build(self):
        self.bash.unlink()
        with patch.object(ci.sys, 'platform', 'win32'), \
             patch.object(ci.platform, 'machine', return_value='AMD64'), \
             patch.object(ci.check_sources, 'reviewed_sources') as review, \
             patch.object(ci.subprocess, 'run') as run, self.assertRaises(OSError):
            ci.pipeline(self.compiler, self.lua, self.bash)
        review.assert_not_called()
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
