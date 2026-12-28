"""Offline model-cache tests. Only tiny generated files and simulated HTTPS responses."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_cache as cache


def entry(folder, data):
    return cache.ModelFile(Path(folder, "config.json"),
                           f"https://huggingface.co/{folder}/resolve/test/config.json",
                           len(data), hashlib.sha256(data).hexdigest())


A = entry("packed-int4", b"one")
B = entry("packed-int4-assistant", b"draft")


class Reply(BytesIO):
    def __init__(self, body=b"", status=200, **headers):
        super().__init__(body)
        self.status = status
        self.getheader = headers.get


class ManifestTests(unittest.TestCase):
    def test_reference_pair(self):
        files = cache._files()
        self.assertEqual(len({f.path for f in files}), 16)
        self.assertEqual(len(files), 16)
        self.assertEqual(sum(f.size for f in files), 17_799_179_252)
        self.assertEqual(sum(f.path.suffix == ".safetensors" for f in files), 5)
        revisions = {"packed-int4": "a40eef960bfbb0afd41ced4ba1fc168f46d968bf",
                     "packed-int4-assistant": "1966a87abdb368b106ae19d1382667ecf6d0b928"}
        for item in files:
            folder, name = item.path.parts
            suffix = "-assistant" if folder.endswith("-assistant") else ""
            self.assertRegex(item.digest, r"^[0-9a-f]{64}$")
            self.assertRegex(name, r"^[a-z0-9][a-z0-9._-]+$")
            self.assertEqual(item.url, "https://huggingface.co/meta-models/"
                             f"Muse-Glimmer-1.5-30B-INT4{suffix}/resolve/{revisions[folder]}/{name}")

    def test_reject_modified_manifest_before_creating_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models"
            with patch.object(cache, "MANIFEST") as manifest:
                manifest.read_bytes.return_value = b'{"../elsewhere":{}}'
                with self.assertRaisesRegex(ValueError, "models.json"):
                    cache.ensure(path, download=True)
            self.assertFalse(path.exists())


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "external cache"
        self.project = self.root / "project"
        self.project.mkdir()
        self.enterContext(patch.object(cache, "ROOT", self.project))
        self.enterContext(patch.object(cache, "_files", return_value=[A, B]))
        self.requests = []
        self.replies = []
        def connection(host, timeout):
            conn = Mock()
            conn.request.side_effect = lambda method, target, headers: self.requests.append(
                (host, method, target, headers))
            conn.getresponse.side_effect = lambda: self.replies.pop(0)
            return conn
        self.enterContext(patch.object(cache, "HTTPSConnection", connection))
        self.disk = self.enterContext(patch.object(cache.shutil, "disk_usage",
                                                  return_value=SimpleNamespace(free=10**9)))

    def put(self, item, data):
        path = self.cache / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def run_cache(self, download=False):
        return cache.ensure(str(self.cache), download=download, report=lambda message: None)

    def assert_no_parts(self):
        self.assertEqual(list(self.cache.rglob("*.part")), [])

    def test_default_check_makes_no_requests_or_directories(self):
        with self.assertRaisesRegex(ValueError, r"Missing 2 files .*8 bytes"):
            self.run_cache()
        self.assertEqual(self.requests, [])
        self.assertFalse(self.cache.exists())
        self.disk.assert_not_called()

    def test_gguf_resume_and_verify(self):
        item=cache.ModelFile(Path('part.gguf'),B.url,B.size,B.digest)
        self.replies=[Reply(b'dr'),Reply(b'aft',206,**{'Content-Range':'bytes 2-4/5'})]
        cache._ensure_files(self.cache,[item],download=True,report=lambda msg:None)
        self.assertEqual(self.requests[-1][3]['Range'],'bytes=2-')
        self.assertEqual((self.cache/item.path).read_bytes(),b'draft')
        self.assert_no_parts()

    def test_reject_incorrect_or_corrupt_range(self):
        item=cache.ModelFile(Path('part.gguf'),B.url,B.size,B.digest)
        for header in ('bytes 2-4/5','bytes 1-3/5'):
            self.replies=[Reply(b'dr'),Reply(b'xxx',206,**{'Content-Range':header})]
            with self.assertRaises(ValueError):
                cache._ensure_files(self.cache,[item],download=True,report=lambda msg:None)
            self.assertFalse((self.cache/item.path).exists())
            self.assert_no_parts()

    def test_existing_data_is_only_read_on_repeats(self):
        first = self.put(A, b"one")
        self.put(B, b"draft")
        extra = first.parent / ".zarya-old.part"
        extra.write_bytes(b"unrelated")
        before = first.stat()
        for download in (False, True):
            self.assertEqual(self.run_cache(download), self.cache)
        self.assertEqual(self.requests, [])
        self.assertEqual(before.st_mtime_ns, first.stat().st_mtime_ns)
        self.assertEqual(extra.read_bytes(), b"unrelated")
        self.disk.assert_not_called()

    def test_existing_conflict_wins_over_missing_and_space(self):
        self.disk.return_value.free = 0
        for data, error in ((b"too big", "regular file"), (b"bogus", "SHA-256")):
            path = self.put(B, data)
            with self.assertRaisesRegex(ValueError, error):
                self.run_cache(True)
            self.assertEqual(path.read_bytes(), data)
        self.disk.assert_not_called()
        self.assertEqual(self.requests, [])
        self.assertFalse((self.cache / A.path.parent).exists())

    def test_cache_must_be_outside_checkout(self):
        self.cache = self.project / "models"
        with self.assertRaisesRegex(ValueError, "outside"):
            self.run_cache(True)
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.requests, [])

    def test_non_directory_rejected(self):
        path = self.cache / B.path.parent
        path.parent.mkdir()
        path.write_bytes(b"keep me")
        with self.assertRaisesRegex(ValueError, "directory"):
            self.run_cache(True)
        self.assertEqual(path.read_bytes(), b"keep me")
        self.assertEqual(self.requests, [])

    def test_link_does_not_redirect_download(self):
        self.cache.mkdir()
        link = self.cache / B.path.parent
        try:
            link.symlink_to(self.project, target_is_directory=True)
        except OSError:
            # Windows can require a privilege for symlink creation. Simulate a junction there.
            original = Path.lstat
            def lstat(path):
                if path == link:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original(path)
            self.enterContext(patch.object(Path, "lstat", lstat))
        with self.assertRaisesRegex(ValueError, "link"):
            self.run_cache(True)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertEqual(self.requests, [])

    def test_missing_bytes_only_and_no_writes_on_space_failure(self):
        self.disk.return_value.free = cache.RESERVE + 7
        with self.assertRaisesRegex(OSError, "Insufficient space"):
            self.run_cache(True)
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.requests, [])
        self.put(B, b"draft")
        self.replies = [Reply(b"one")]
        self.run_cache(True)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual((self.cache / A.path).read_bytes(), b"one")
        self.assert_no_parts()

    def test_retry_keeps_verified_files_after_interrupt(self):
        self.replies = [Reply(b"one"), Reply(b"d")]
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.run_cache(True)
        self.assertEqual((self.cache / A.path).read_bytes(), b"one")
        self.assertFalse((self.cache / B.path).exists())
        self.assert_no_parts()
        self.replies = [Reply(b"draft", **{"Content-Length": "5"})]
        self.run_cache(True)
        self.run_cache()
        self.assertEqual([r[2] for r in self.requests], [f.url.split(".co")[1] for f in (A, B, B)])
        self.assert_no_parts()

    def test_signed_https_redirect_without_forwarded_credentials(self):
        self.put(B, b"draft")
        self.replies = [Reply(status=302, Location="/api/resolve-cache/a"),
                        Reply(status=307, Location="https://cas-bridge.xethub.hf.co/data?signature=abc"),
                        Reply(b"one")]
        with patch.dict(os.environ, HF_TOKEN="should-not-leak", HTTPS_PROXY="http://user:pw@proxy.invalid"):
            self.run_cache(True)
        self.assertEqual(self.requests[-1][0], "cas-bridge.xethub.hf.co")
        self.assertEqual(self.requests[-1][2], "/data?signature=abc")
        for _, method, _, headers in self.requests:
            self.assertEqual(method, "GET")
            self.assertEqual(set(headers), {"User-Agent"})

    def test_redirects_fail_closed(self):
        for target in ("http://huggingface.co/path", "file:///tmp/a", "https://bob@huggingface.co/x",
                       "https://huggingface.co.example.org/x", "https://huggingface.co:8080/x"):
            with self.subTest(target=target):
                self.replies = [Reply(status=302, Location=target)]
                self.requests.clear()
                with self.assertRaisesRegex(ValueError, "redirect"):
                    self.run_cache(True)
                self.assertEqual(len(self.requests), 1)
                self.assert_no_parts()

    def test_http_errors_and_invalid_bytes_do_not_create_model_files(self):
        for reply, error in [(Reply(status=401), "denied"),
                             (Reply(b"This model is not available in your region.", 403), "region"),
                             (Reply(status=404), "404"), (Reply(status=206), "206"),
                             (Reply(b"one", **{"Content-Length": "12"}), "Content-Length"),
                             (Reply(b"two"), "SHA-256"), (Reply(b"ones"), "exceeds")]:
            with self.subTest(error=error):
                self.replies = [reply]
                with self.assertRaisesRegex(ValueError, error):
                    self.run_cache(True)
                self.assertFalse((self.cache / A.path).exists())
                self.assert_no_parts()

    def test_concurrent_writer_never_replaced(self):
        def race(item, output):
            output.write(b"one")
            self.put(item, b"theirs")
        with patch.object(cache, "_download", race):
            with self.assertRaises(FileExistsError):
                self.run_cache(True)
        self.assertEqual((self.cache / A.path).read_bytes(), b"theirs")
        self.assert_no_parts()


if __name__ == "__main__":
    unittest.main()
