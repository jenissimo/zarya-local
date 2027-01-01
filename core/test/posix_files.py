# SPDX-License-Identifier: Apache-2.0
"""Compile and exercise the POSIX descriptor-rooted project reader.

    python3 -B core/test/posix_files.py

Uses only a temporary tree and the local C compiler. On Linux the kernel must
support openat2; a missing backend is a test failure, never an insecure skip.
No network, elevated permissions, project build or user files are used.
"""
import ctypes
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "posix" / "files.c"
SECRET_VARS = ("XDG_CONFIG_HOME", "GH_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
               "AWS_SHARED_CREDENTIALS_FILE", "CLOUDSDK_CONFIG", "DOCKER_CONFIG", "NETRC",
               "NPM_CONFIG_USERCONFIG", "ZARYA_HOME")


class PosixFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform not in ("linux", "darwin"):
            raise unittest.SkipTest("Linux or macOS required")
        cls.build = tempfile.TemporaryDirectory(prefix="zarya-posix-files-build-")
        library = Path(cls.build.name) / ("files.dylib" if sys.platform == "darwin" else "files.so")
        command = [os.environ.get("CC", "cc"), "-std=c11", "-O2", "-Wall", "-Wextra",
                   "-dynamiclib" if sys.platform == "darwin" else "-shared", "-fPIC", str(SOURCE), "-o", str(library)]
        subprocess.run(command, check=True, timeout=30)
        cls.lib = ctypes.CDLL(str(library))
        cls.lib.zarya_root.argtypes = []
        cls.lib.zarya_root.restype = ctypes.c_int32
        cls.lib.zarya_release.argtypes = [ctypes.c_int32]
        cls.lib.zarya_release.restype = ctypes.c_int32
        cls.lib.zarya_inspect.argtypes = [ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint64]
        cls.lib.zarya_inspect.restype = ctypes.c_int64

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()

    def test_locked_recovery_slot(self):
        self.check_store("posix_undo_store")

    def test_private_reader_store(self):
        self.check_store("posix_reader_store")

    def check_store(self, name):
        source = Path(__file__).with_name(name + ".c")
        exe = Path(self.build.name) / name
        subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-O2", "-Wall", "-Wextra",
                        str(source), "-o", str(exe)], check=True, timeout=30)
        subprocess.run([exe], check=True, timeout=15)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zarya-posix-files-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.project = base / "project"
        self.outside = base / "outside"
        self.project.mkdir()
        self.outside.mkdir()
        saved = {key: os.environ.get(key) for key in ("HOME", "CARGO_HOME", *SECRET_VARS)}
        def restore_environment():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore_environment)
        for key in ("CARGO_HOME", *SECRET_VARS):
            os.environ.pop(key, None)
        os.environ["HOME"] = str(self.outside)
        self.previous = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, self.previous)
        self.root = self.lib.zarya_root()
        self.assertGreaterEqual(self.root, 0, "failed to pin a valid temporary project")
        self.addCleanup(self.lib.zarya_release, self.root)

    def inspect(self, mode, path, cap=4096, fd=None):
        path = os.fsencode(path) if isinstance(path, (str, Path)) else path
        data = ctypes.create_string_buffer(max(1, cap))
        name = ctypes.create_string_buffer(path, len(path) + 1)
        n = self.lib.zarya_inspect(self.root if fd is None else fd, mode, name, len(path), data, cap)
        return n, data.raw[:n] if n >= 0 else b""

    def test_read_list_nested_and_repeat_without_consuming_root_cursor(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "猫.txt").write_bytes("test🐈".encode())
        (self.project / "one.txt").write_bytes(b"first\x00last")
        self.assertEqual(self.inspect(0, "one.txt"), (10, b"first\x00last"))
        self.assertEqual(self.inspect(0, "src/猫.txt"), (8, "test🐈".encode()))
        n, listing = self.inspect(1, ".")
        self.assertGreater(n, 0)
        self.assertEqual(set(listing.split(b"\0")[:-1]), {b"one.txt", b"src/"})
        self.assertEqual(listing[-1:], b"\0")
        self.assertEqual(self.inspect(1, "."), (n, listing))
        self.assertEqual(self.inspect(1, "src")[1], "猫.txt".encode() + b"\0")

    def test_internal_gitignore_absent_present_and_not_directly_addressable(self):
        self.assertEqual(self.inspect(2, ".")[0], -3)
        (self.project / ".gitignore").write_bytes(b"ignored/\n")
        self.assertEqual(self.inspect(2, "."), (9, b"ignored/\n"))
        self.assertEqual(self.inspect(0, ".gitignore")[0], -1)
        self.assertNotIn(b".gitignore", self.inspect(1, ".")[1])
        (self.project / "nested").mkdir()
        self.assertEqual(self.inspect(2, "nested")[0], -3)
        self.assertEqual(self.inspect(2, "missing")[0], -1)

    def test_limits_empty_files_and_invalid_calls(self):
        (self.project / "empty").write_bytes(b"")
        (self.project / "data").write_bytes(b"abcd")
        self.assertEqual(self.inspect(0, "empty", 0), (0, b""))
        self.assertEqual(self.inspect(0, "data", 3)[0], -2)
        self.assertEqual(self.inspect(0, "data", 4), (4, b"abcd"))
        self.assertEqual(self.inspect(1, ".", 0)[0], -2)
        self.assertEqual(self.inspect(3, ".")[0], -1)
        self.assertEqual(self.inspect(0, ".")[0], -1)
        self.assertEqual(self.inspect(0, "data", fd=-1)[0], -1)
        self.assertEqual(self.lib.zarya_release(-1), -1)

    def test_rejects_absolute_dot_hidden_and_invalid_utf8_components(self):
        (self.project / "safe").write_bytes(b"ok")
        for path in (b"", b"/safe", b"../safe", b"safe/..", b"./safe", b"a//b", b"safe/",
                     b".hidden", b"a\\b", b"a\0b", b"bad\x1b", b"bad\xff"):
            with self.subTest(path=path):
                self.assertEqual(self.inspect(0, path)[0], -1)

    def test_symlinks_hardlinks_and_fifo_are_refused_and_skipped(self):
        secret = self.outside / "secret"
        secret.write_bytes(b"EXTERNAL_SECRET")
        os.symlink(secret, self.project / "file-link")
        os.symlink(self.outside, self.project / "dir-link")
        os.link(secret, self.project / "hardlink")
        os.mkfifo(self.project / "pipe")
        (self.project / "ordinary").write_bytes(b"allowed")
        for path in ("file-link", "dir-link/secret", "hardlink", "pipe"):
            with self.subTest(path=path):
                self.assertEqual(self.inspect(0, path)[0], -1)
        listing = self.inspect(1, ".")[1]
        self.assertEqual(listing, b"ordinary\0")
        os.symlink(secret, self.project / ".gitignore")
        self.assertEqual(self.inspect(2, ".")[0], -1, "unsafe ignore must not look absent")

    def test_home_and_filesystem_root_cannot_be_opened_as_project(self):
        os.chdir("/")
        self.assertEqual(self.lib.zarya_root(), -1)
        home = self.outside
        old_home = os.environ.get("HOME")
        try:
            os.environ["HOME"] = str(home)
            os.chdir(home)
            self.assertEqual(self.lib.zarya_root(), -1)
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
            os.chdir(self.project)

    def test_invalid_utf8_child_is_not_exposed(self):
        raw = os.fsencode(self.project) + b"/bad-\xff"
        try:
            fd = os.open(raw, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            if exc.errno == errno.EILSEQ:
                self.skipTest("filesystem rejects non-UTF-8 filenames")
            raise
        os.close(fd)
        (self.project / "good").write_bytes(b"x")
        self.assertEqual(self.inspect(1, ".")[1], b"good\0")

    def test_root_inside_hidden_tree_and_parent_of_home_are_refused(self):
        for hidden in (".ssh", ".git", ".config"):
            child = self.project / hidden / "nested"
            child.mkdir(parents=True)
            os.chdir(child)
            self.assertEqual(self.lib.zarya_root(), -1, hidden)
        os.chdir(self.project.parent)
        self.assertEqual(self.lib.zarya_root(), -1, "project root contains configured HOME")
        os.chdir(self.project)

    def test_configured_sensitive_files_and_directories_are_filtered(self):
        secret_dir = self.project / "SensitiveDir"
        secret_dir.mkdir()
        (secret_dir / "credential").write_bytes(b"SECRET")
        secret_file = self.project / "CredentialFile"
        secret_file.write_bytes(b"SECRET")
        (self.project / "visible").write_bytes(b"ok")
        for index, key in enumerate(SECRET_VARS):
            with self.subTest(key=key):
                value = secret_dir if index % 2 == 0 else secret_file
                os.environ[key] = str(value)
                path = "SensitiveDir/credential" if value == secret_dir else "CredentialFile"
                self.assertEqual(self.inspect(0, path)[0], -1)
                n, listing = self.inspect(1, ".")
                self.assertGreaterEqual(n, 0)
                self.assertNotIn(os.fsencode(value.name) + (b"/" if value.is_dir() else b"") + b"\0", listing)
                self.assertIn(b"visible\0", listing)
                os.environ.pop(key)

    def test_relocated_cargo_credentials_and_resolved_targets(self):
        cargo = self.project / "tools"
        os.environ["CARGO_HOME"] = str(cargo) + "/"
        (self.project / "visible").write_bytes(b"ok")
        self.assertEqual(self.inspect(0, "visible"), (2, b"ok"))
        cargo.mkdir()
        (cargo / "config.toml").write_bytes(b"ok")
        for name in ("credentials", "credentials.toml"):
            (cargo / name).write_bytes(b"PRIVATE")
            self.assertEqual(self.inspect(0, "tools/" + name)[0], -1)
        self.assertEqual(self.inspect(1, "tools")[1], b"config.toml\0")
        (cargo / "credentials").unlink()
        (self.project / "alternate").write_bytes(b"PRIVATE")
        (cargo / "credentials").symlink_to(self.project / "alternate")
        self.assertEqual(self.inspect(0, "alternate")[0], -1)
        self.assertEqual(self.inspect(0, "tools/config.toml"), (2, b"ok"))

    @unittest.skipUnless(sys.platform == "linux", "Linux build mounts")
    def test_relocated_cargo_credentials_excluded_from_build_mounts(self):
        check = self.lib.zarya_build_mounts_ok
        check.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t]
        check.restype = ctypes.c_int
        tools = self.project.parent / "toolchain"
        tools.mkdir()
        roots = (ctypes.c_char_p * 1)(os.fsencode(tools))
        self.assertEqual(check(self.root, roots, 1), 1)
        os.environ["CARGO_HOME"] = str(tools)
        self.assertEqual(check(self.root, roots, 1), 0)
        os.environ["CARGO_HOME"] = str(self.outside)
        self.assertEqual(check(self.root, roots, 1), 1)
        (tools / "alternate").write_bytes(b"PRIVATE")
        (self.outside / "credentials.toml").symlink_to(tools / "alternate")
        self.assertEqual(check(self.root, roots, 1), 0)

    @unittest.skipUnless(sys.platform == "darwin", "macOS profile directories")
    def test_macos_profile_directories(self):
        library = self.outside / "Library"
        library.mkdir()
        for name in ("Accounts", "Safari", "Keychains", "Application Support"):
            target = self.project / name
            target.mkdir()
            (target / "entry").write_bytes(b"PRIVATE")
            (library / name).symlink_to(target, target_is_directory=True)
            self.assertEqual(self.inspect(0, name + "/entry")[0], -1)
            self.assertNotIn(os.fsencode(name) + b"/\0", self.inspect(1, ".")[1])
        (self.project / "visible").write_bytes(b"ok")
        self.assertEqual(self.inspect(0, "visible"), (2, b"ok"))

    def test_configured_case_alias_and_ambiguous_missing_parent_fail_closed(self):
        (self.project / "CredentialFile").write_bytes(b"SECRET")
        os.environ["NETRC"] = str(self.project / "credentialfile")
        self.assertEqual(self.inspect(0, "CredentialFile")[0], -1)
        self.assertNotIn(b"CredentialFile\0", self.inspect(1, ".")[1])
        os.environ["NETRC"] = str(self.project / "missing-parent" / "credential")
        self.assertEqual(self.inspect(1, ".")[0], -1)

    def test_entering_configured_secret_root_is_rejected(self):
        secret = self.project / "visible-state"
        secret.mkdir()
        os.environ["ZARYA_HOME"] = str(secret)
        os.chdir(secret)
        self.assertEqual(self.lib.zarya_root(), -1)
        os.chdir(self.project)


if __name__ == "__main__":
    unittest.main(verbosity=2)
