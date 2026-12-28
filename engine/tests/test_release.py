import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile
import stat

from tools import release


def snapshot():
    """A deliberately tiny working tree with the real notice files."""
    data = {name: b"source\n" for name in release.checked_paths()}
    data["THIRD_PARTY.md"] = b"QEngine, Strata, ggml, MIT, Apache-2.0\n"
    for name in release.PINS:
        data[name] = release.source_file(release.ROOT, name)
    return data


def sealed(data):
    entries = dict(data, SHA256SUMS=release.checksums(data))
    return release.archive(entries)


class TestRelease(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = snapshot()
        cls.raw = sealed(cls.files)

    def test_canonical_and_sorted(self):
        items = dict(reversed(list(self.files.items())))
        self.assertEqual(sealed(items), self.raw)
        self.assertEqual(release.verify(self.raw), len(items) + 1)
        with ZipFile(BytesIO(self.raw)) as z:
            sums = z.read(release.RELEASE + "/SHA256SUMS").decode().splitlines()
            self.assertEqual(len(sums), len(items))
            self.assertEqual([line[66:] for line in sums], sorted(items))
            self.assertTrue(all(i.date_time == (2000, 1, 1, 0, 0, 0) for i in z.infolist()))

    def test_unsafe_entries_even_with_valid_checksums(self):
        for path in ("../escape.py", ".git/config", "data.gguf", ".build/native.dll",
                     "native/tool.exe", "ze/.env", "tests/extra.py", "ZE/NATIVE.PY"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                release.verify(sealed({**self.files, path: b"extra"}))

    def test_missing_or_changed_notices(self):
        keys = ["LICENSE", "licenses/QEngine.txt", "licenses/Strata-ggml.txt",
                "native/src/models/glimmer/kernels/gsq_LICENSE.txt", "native/LICENSE.QEngine",
                "native/upstream.json", "native/ORIGINS.md", "THIRD_PARTY.md"]
        for key in keys:
            damaged = self.files.copy()
            damaged.pop(key)
            with self.subTest(key=key, issue="missing"), self.assertRaises(ValueError):
                release.verify(sealed(damaged))
            with self.subTest(key=key, issue="changed"), self.assertRaises(ValueError):
                release.verify(sealed({**self.files, key: b"unattributed"}))

    def test_tamper_and_extra_zip_bytes(self):
        with self.assertRaisesRegex(ValueError, "Manifest"):
            release.verify(release.archive(dict(self.files, SHA256SUMS=b"untrusted")))
        with self.assertRaisesRegex(ValueError, "canonical"):
            release.verify(self.raw + b"trailer")
        with self.assertRaisesRegex(ValueError, "archive differ"):
            release.verify(self.raw, {})

    def test_link_entry(self):
        output = BytesIO()
        with ZipFile(BytesIO(self.raw)) as source, ZipFile(output, "w") as target:
            for info in source.infolist():
                raw = source.read(info)
                if info.filename.endswith("/README.md"):
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                target.writestr(info, raw)
        with self.assertRaisesRegex(ValueError, "Invalid ZIP member"):
            release.verify(output.getvalue())

    def test_private_or_binary_source(self):
        for raw in (b"C:" + b"/Users" + b"/owner/file", b"/home" + b"/owner/doc",
                    b"F:" + b"/private/file", b"/root" + b"/owner/file",
                    b"ghp_" + b"q" * 24, b"sk-" + b"z" * 24,
                    b"-----BEGIN " + b"PRIVATE KEY-----", b"https://" + b"user:pw@example.invalid",
                    b"MZEXE", b"\x00", b"\xff", b"GGUFfake", b"a" * (release.MAX_FILE + 1)):
            with self.subTest(first=raw[:2]), self.assertRaises(ValueError):
                release.inspect_text("ze/bench.py", raw)

    def test_added_paths_are_checked(self):
        for name in ("ze/.env.py", ".git/HEAD.md", "aux.py", "/out.py", "ze/../out.py",
                     "test.exe", "licenses/nonpinned.txt", "ze/CHAT.py/.", "Ze/NaTive.Py"):
            with self.subTest(name=name), patch.object(release, "EXTRA_FILES", (name,)), self.assertRaises(ValueError):
                release.checked_paths()

    def test_source_link(self):
        # Some Windows hosts deny creation of test links.
        for mode, count in ((stat.S_IFREG, 2), (stat.S_IFLNK, 1)):
            info = os.stat_result((mode, 0, 0, count, 0, 0, 8, 0, 0, 0))
            with patch.object(Path, "lstat", return_value=info), self.assertRaises(ValueError):
                release.source_file(Path("dummy"), "read.py")

    def test_local_package(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, raw in self.files.items():
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw.replace(b"\n", b"\r\n"))
            for extra in ("ze/forgotten.py", ".git/config", "scratch.log", "model.gguf"):
                p = root / extra
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"local-only")
            output = root / "build"
            count, size, sha = release.build(output, root)
            target = output / (release.RELEASE + ".zip")
            self.assertEqual((count, size, sha),
                             (len(self.files) + 1, len(self.raw), release.digest(self.raw)))
            self.assertEqual(target.read_bytes(), self.raw)
            self.assertEqual(release.verify_release(target), count)
            with self.assertRaises(FileExistsError):
                release.build(output, root)
            target.with_suffix(".zip.sha256").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "External"):
                release.verify_release(target)
