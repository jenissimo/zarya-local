"""Exercise installation with fake HTTPS and tiny synthetic release archives."""
from io import BytesIO
import hashlib
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_runtime as runtime


def windows(*files):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files:
            archive.writestr(name, payload)
    return data.getvalue()


def mac(*files):
    data = BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        root = tarfile.TarInfo("llama-b13502")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        for name, payload in files:
            item = tarfile.TarInfo("llama-b13502/" + name)
            if isinstance(payload, str):
                item.type, item.linkname = tarfile.SYMTYPE, payload
                archive.addfile(item)
            else:
                item.size = len(payload)
                archive.addfile(item, BytesIO(payload))
    return data.getvalue()


class Reply(BytesIO):
    def __init__(self, data=b"", status=200, **headers):
        super().__init__(data)
        self.status = status
        self.getheader = headers.get


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())) / "external"
        self.net = self.enterContext(patch.object(runtime, "HTTPSConnection"))
        self.net.side_effect = AssertionError("unexpected network")
        self.space = self.enterContext(patch.object(runtime.shutil, "disk_usage"))
        self.space.return_value.free = 6 * 1024**3
        self.win = windows(("llama-server.exe", b"exe"), ("ggml-cuda.dll", b"cuda"))
        self.dll = windows(("cudart64_12.dll", b"rt"))
        self.metal = mac(("llama-server", b"bin"), ("libggml.dylib", "libggml.1.dylib"),
                         ("libggml.1.dylib", "libggml.1.3.dylib"), ("libggml.1.3.dylib", b"metal"))

    def pin(self, backend, *archives, ready=True):
        entries = []
        for asset, data in zip(runtime.ASSETS[backend], archives, strict=True):
            entries.append(runtime.Asset(asset.name, len(data), hashlib.sha256(data).hexdigest()))
            if ready:
                self.cache.mkdir(exist_ok=True)
                (self.cache / asset.name).write_bytes(data)
        self.enterContext(patch.dict(runtime.ASSETS, {backend: tuple(entries)}))
        return entries

    def ensure(self, backend="cuda", download=False):
        return runtime.ensure(backend, self.cache, download=download, report=lambda _: None)

    def test_real_pins(self):
        self.assertEqual(runtime.DOWNLOAD_BYTES, {"cuda": 799244550, "metal": 17857041})
        for assets in runtime.ASSETS.values():
            for asset in assets:
                self.assertRegex(asset.sha256, r"^[0-9a-f]{64}$")
                self.assertEqual(Path(asset.name).name, asset.name)

    def test_offline_missing_no_side_effects(self):
        with self.assertRaisesRegex(ValueError, "Missing"):
            self.ensure()
        self.assertFalse(self.cache.exists())
        with self.assertRaises(ValueError):
            self.ensure("cpu")

    def test_both_zips_and_offline_audit(self):
        self.pin("cuda", self.win, self.dll)
        exe = self.ensure()
        self.assertEqual(exe.name, "llama-server.exe")
        self.assertEqual((exe.parent / "cudart64_12.dll").read_bytes(), b"rt")
        self.space.return_value.free = 0
        self.assertEqual(exe, self.ensure())
        lib = exe.parent / "ggml-cuda.dll"
        lib.write_bytes(b"edit")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.ensure(download=True)
        self.assertEqual(lib.read_bytes(), b"edit")

    def test_extra_runtime_file_rejected(self):
        self.pin("cuda", self.win, self.dll)
        (self.ensure().parent / "injected.dll").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "Unexpected files"):
            self.ensure()

    def test_reparse_point_in_installed_files(self):
        self.pin("cuda", self.win, self.dll)
        exe = self.ensure()
        original = Path.lstat
        def lstat(path):
            if path == exe:
                return Mock(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)
        with patch.object(Path, "lstat", lstat), self.assertRaisesRegex(ValueError, "reparse point"):
            self.ensure()

    def test_second_archive_failure_does_not_publish_runtime(self):
        _, cuda = self.pin("cuda", self.win, self.dll)
        (self.cache / cuda.name).write_bytes(bytes(cuda.size))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.ensure()
        self.assertEqual({p.name for p in self.cache.iterdir()}, {a.name for a in runtime.ASSETS["cuda"]})

    def test_reject_cache_in_source(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            runtime.ensure("metal", runtime.ROOT / "subdirectory", download=True)
        self.net.assert_not_called()

    def test_archive_checksum_and_space(self):
        a, _ = self.pin("cuda", self.win, self.dll)
        self.space.return_value.free = runtime.INSTALL_BYTES["cuda"] - 1
        with self.assertRaisesRegex(OSError, "Insufficient space"):
            self.ensure()
        self.space.return_value.free = 6 * 1024**3
        (self.cache / a.name).write_bytes(b"x" * a.size)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.ensure(download=True)
        self.assertEqual(len(list(self.cache.iterdir())), 2)

    def test_apple_library_chains(self):
        self.pin("metal", self.metal)
        exe = self.ensure("metal")
        self.assertEqual(exe.read_bytes(), b"bin")
        alias = exe.parent / "libggml.dylib"
        self.assertTrue(alias.is_file() and not alias.is_symlink())
        self.assertEqual(alias.read_bytes(), b"metal")
        self.assertEqual(exe, self.ensure("metal"))

    def test_archive_names_follow_windows_rules_on_every_host(self):
        for name in ("CON", "prn.txt", "Aux.dll", "nUl.so.1", "com1", "COM9.dll", "lPt1.a.b", "LPT9",
                     "COM¹.txt", "LPT²", "CONIN$", "conout$.dll", "NUL .bin", "a:stream", "other."):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Unsafe runtime archive name"):
                runtime._leaf(name)
        for name in ("console.exe", "auxiliary.dll", "COM10.dll", "LPT11", "lib.nul.dylib", "ggml-cuda.dll"):
            with self.subTest(name=name):
                self.assertEqual(runtime._leaf(name), name)

    def test_reserved_device_in_tar_member_or_link_target(self):
        for member in (("cOm2.dylib", b"x"), ("lib.dylib", "lpt8.1.dylib")):
            with self.subTest(member=member):
                self.pin("metal", mac(("llama-server", b"x"), member))
                with self.assertRaisesRegex(ValueError, "Unsafe runtime archive name"):
                    self.ensure("metal")
                self.assertEqual({p.name for p in self.cache.iterdir()}, {runtime.ASSETS["metal"][0].name})

    def test_unsafe_windows_members(self):
        symlink = zipfile.ZipInfo("unsafe.dll")
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        for entry in ("../escape", "dir/escape", r"..\escape", "/absolute", "CON", "a:stream",
                      "other.", "LLAMA-SERVER.EXE", "cudart64_12.dll", symlink):
            with self.subTest(entry=entry):
                self.pin("cuda", windows(("llama-server.exe", b"x"), (entry, b"other")), self.dll)
                with self.assertRaises(ValueError):
                    self.ensure()
                self.assertEqual(len(list(self.cache.iterdir())), 2)
                self.assertFalse((self.cache.parent / "escape").exists())

    def test_unsafe_tar_links(self):
        for target in ("/etc/bad.dylib", "../outside.dylib", "missing.dylib", "alias.dylib", "llama-server"):
            with self.subTest(target=target):
                self.pin("metal", mac(("llama-server", b"x"), ("alias.dylib", target)))
                with self.assertRaises(ValueError):
                    self.ensure("metal")
                self.assertEqual(len(list(self.cache.iterdir())), 1)

    def responses(self, *replies):
        server = Mock()
        server.getresponse.side_effect = replies
        self.net.side_effect = None
        self.net.return_value = server

    def test_https_redirect_and_offline_reuse(self):
        self.pin("metal", self.metal, ready=False)
        self.responses(Reply(status=302, Location="https://release-assets.githubusercontent.com/asset"),
                       Reply(self.metal))
        exe = self.ensure("metal", True)
        self.assertEqual(exe, self.ensure("metal"))
        self.assertEqual(self.net.call_count, 2)

    def test_interrupted_transfer_resumes_at_verified_range(self):
        self.pin("metal", self.metal, ready=False)
        n = len(self.metal)
        self.responses(Reply(self.metal[:9], **{"Content-Length": str(n)}),
                       Reply(self.metal[9:], status=206, **{"Content-Range": f"bytes 9-{n-1}/{n}"}))
        self.ensure("metal", True)
        sent = self.net.return_value.request.call_args.kwargs["headers"]
        self.assertEqual(sent["Range"], f"bytes=9-{n-1}")

    def test_resume_rejects_wrong_range_status_or_hash(self):
        self.pin("metal", self.metal, ready=False)
        n = len(self.metal)
        for reply in (Reply(self.metal),
                      Reply(self.metal[9:], status=206, **{"Content-Range": f"bytes 8-{n-1}/{n}"}),
                      Reply(bytes(n - 9), status=206, **{"Content-Range": f"bytes 9-{n-1}/{n}"})):
            with self.subTest(reply=reply):
                self.responses(Reply(self.metal[:9]), reply)
                with self.assertRaises(ValueError):
                    self.ensure("metal", True)
                self.assertFalse(any(self.cache.iterdir()))

    def test_reject_untrusted_redirects_and_bad_downloads(self):
        self.pin("metal", self.metal, ready=False)
        for reply in [Reply(status=302, Location="http://github.com/file"),
                      Reply(status=302, Location="https://github.com.example.invalid/file"),
                      Reply(b"x" * len(self.metal)), Reply(self.metal + b"x")]:
            with self.subTest(reply=reply):
                self.responses(reply)
                with self.assertRaises(ValueError):
                    self.ensure("metal", True)
                self.assertFalse(any(self.cache.iterdir()))


if __name__ == "__main__":
    unittest.main()
