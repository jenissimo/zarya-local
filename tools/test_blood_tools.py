"""Offline installer tests. No compiler or external checkout required."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import blood_tools as tools


class BloodTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='Blood tools ')
        self.addCleanup(tmp.cleanup)
        self.prefix = Path(tmp.name)
        self.client = self.prefix/('zarya' + tools.EXE)
        self.client.write_bytes(b'client')
        self.destination = self.prefix/'blood-bin'

    def test_pin_before_unpacking(self):
        workspace = self.prefix/'src'
        with patch.object(subprocess, 'check_output', return_value=b'wrong revision') as git:
            with self.assertRaisesRegex(ValueError, 'revision'):
                tools.snapshot(self.prefix, workspace)
            self.assertEqual(git.call_count, 1)
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode='w') as archive:
            info = tarfile.TarInfo('LICENSE')
            info.size = 1
            archive.addfile(info, io.BytesIO(b'!'))
        with patch.object(subprocess, 'check_output', side_effect=[tools.REVISION.encode(), tar.getvalue()]) as git:
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                tools.snapshot(self.prefix, workspace)
            args, = git.call_args.args
            self.assertIn('--no-replace-objects', args)
            self.assertIn(tools.REVISION, args)
        self.assertFalse(workspace.exists())

    @staticmethod
    def snapshot(source, workspace):
        workspace.mkdir()
        (workspace/'LICENSE').write_bytes(b'MIT')

    def compile(self, args, **kwargs):
        self.assertFalse(self.destination.exists())
        self.assertIn('--offline', args)
        self.assertIn('--release', args)
        self.assertTrue(kwargs['check'])
        self.assertEqual(kwargs['env']['BLOOD_TOOLCHAIN'], 'local')
        self.assertFalse(Path(kwargs['env']['BLOOD_CACHE_DIR']).is_relative_to(self.prefix))
        path = args[args.index('-o') + 1]
        self.assertEqual(args[2], path.stem + '.main')
        path.write_bytes(args[2].encode())

    def install(self, compiler):
        with patch.object(tools, 'snapshot', self.snapshot), \
                patch.object(subprocess, 'check_output', return_value='blood 0.0.26'), \
                patch.object(subprocess, 'run', side_effect=compiler):
            return tools.build(self.prefix, self.prefix)

    def test_publish_once_with_hashes(self):
        dest = self.install(self.compile)
        self.assertEqual(dest, self.destination.resolve())
        self.assertEqual((dest/'LICENSE').read_bytes(), b'MIT')
        manifest = json.loads((dest/'manifest.json').read_bytes())
        self.assertEqual(manifest['revision'], tools.REVISION)
        self.assertEqual(manifest['source_sha256'], tools.SOURCE_SHA256)
        names = {'bfd', 'bwc', 'bsort', 'bjq', 'bsed', 'bdiff', 'bgrep'}
        expected = {name + tools.EXE for name in names} | {'LICENSE'}
        self.assertEqual({p.name for p in dest.iterdir()}, expected | {'manifest.json'})
        self.assertEqual(manifest['sha256'], {
            name: hashlib.sha256((dest/name).read_bytes()).hexdigest() for name in expected})
        with self.assertRaises(FileExistsError):
            self.install(self.fail)

    def test_failed_build_leaves_no_partial_installation(self):
        def fail_late(args, **kwargs):
            if args[2] == 'bgrep.main':
                raise subprocess.CalledProcessError(1, args)
            self.compile(args, **kwargs)

        with self.assertRaises(subprocess.CalledProcessError):
            self.install(fail_late)
        self.assertEqual(list(self.prefix.iterdir()), [self.client])

    def test_existing_empty_directory_is_never_replaced(self):
        self.destination.mkdir()
        with self.assertRaises(FileExistsError):
            self.install(self.fail)
        self.assertFalse(list(self.destination.iterdir()))

    def test_destination_created_during_build(self):
        def concurrent(args, **kwargs):
            self.compile(args, **kwargs)
            if args[2] == 'bgrep.main':
                self.destination.mkdir()

        with self.assertRaises(FileExistsError):
            self.install(concurrent)
        self.assertFalse(list(self.destination.iterdir()))

    def test_wrong_compiler_is_rejected_before_build(self):
        with patch.object(tools, 'snapshot', self.snapshot), \
                patch.object(subprocess, 'check_output', return_value='blood 0.0.25'), \
                patch.object(subprocess, 'run') as compiler:
            with self.assertRaisesRegex(ValueError, '0.0.26'):
                tools.build(self.prefix, self.prefix)
        compiler.assert_not_called()
        self.assertEqual(list(self.prefix.iterdir()), [self.client])

    def test_requires_installed_client(self):
        with self.assertRaisesRegex(ValueError, 'installed'):
            tools.build(self.prefix, self.prefix/'missing')
