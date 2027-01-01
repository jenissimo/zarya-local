# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya v0.1.0-rc.2 tools/test_llama_runtime.py (b1a127730908cace35785be8b000aea1527ba2e6). See docs/PORTABLE.md.
"""Exercise installation with fake HTTPS and tiny synthetic release archives."""
from io import BytesIO
import hashlib
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import subprocess
from types import SimpleNamespace
import threading

from ze import portable
from ze.runtime import assets as runtime, models, probe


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



class WeightTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())) / "gguf"
        self.net = self.enterContext(patch.object(models, "HTTPSConnection"))
        self.net.side_effect = AssertionError("unexpected network")
        self.spec = SimpleNamespace(filename="test.gguf", url="https://huggingface.co/repo/file",
                                    size=8, sha256=hashlib.sha256(b"01234567").hexdigest())

    def acquire(self, *replies):
        server = Mock()
        server.getresponse.side_effect = replies
        self.net.side_effect = None
        self.net.return_value = server
        return models.acquire(self.cache, self.spec, download=True, report=lambda _: None)

    def sidecar(self, suffix):
        return self.cache / f".{self.spec.filename}.{self.spec.sha256}.{suffix}"

    def non_lock_files(self):
        return [path for path in self.cache.iterdir() if path != self.sidecar("lock")]

    def test_missing_offline(self):
        with self.assertRaisesRegex(ValueError, "Missing"):
            models.acquire(self.cache, self.spec)
        self.net.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_rejects_non_finite_download_rate(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "rate limit"):
                models.acquire(self.cache, self.spec, download=True, rate_limit=value)
        self.net.assert_not_called()

    def test_limit_counts_only_new_bytes_after_resume(self):
        output = BytesIO(b"012")
        output.seek(3)
        with patch.object(models.time, "monotonic", side_effect=[0.0, 0.125]), \
                patch.object(models.time, "sleep") as sleep:
            models._receive(Reply(b"34567"), output, 5, rate_limit=8)
        sleep.assert_called_once_with(0.5)
        self.assertEqual(output.getvalue(), b"01234567")

    def test_hugging_face_range(self):
        path = self.acquire(Reply(b"012"), Reply(b"34567", status=206,
                           **{"Content-Range": "bytes 3-7/8"}))
        self.assertEqual(path.read_bytes(), b"01234567")
        self.assertEqual(self.net.return_value.request.call_args.kwargs["headers"]["Range"], "bytes=3-")

    def test_interrupted_process_keeps_and_resumes_deterministic_partial(self):
        server = Mock()
        server.getresponse.side_effect = [Reply(b"012"), OSError("lost"),
                                          *[Reply(status=503) for _ in range(3)]]
        self.net.side_effect = None
        self.net.return_value = server
        with patch.object(models.time, "sleep"), self.assertRaisesRegex(OSError, "503"):
            models.acquire(self.cache, self.spec, download=True, report=lambda _: None)
        part = self.sidecar("part")
        self.assertEqual(part.read_bytes(), b"012")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(part.stat().st_mode) & 0o077, 0)

        path = self.acquire(Reply(b"34567", status=206, **{"Content-Range": "bytes 3-7/8"}))
        self.assertEqual(path.read_bytes(), b"01234567")
        self.assertFalse(part.exists())
        self.assertEqual(self.net.return_value.request.call_args.kwargs["headers"]["Range"], "bytes=3-")

    def test_keyboard_interrupt_keeps_partial(self):
        class Interrupted(Reply):
            def __init__(self):
                super().__init__()
                self.first = True

            def read(self, size=-1):
                if self.first:
                    self.first = False
                    return b"012"
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.acquire(Interrupted())
        self.assertEqual(self.sidecar("part").read_bytes(), b"012")

    def test_complete_partial_publishes_without_network(self):
        self.cache.mkdir()
        self.sidecar("part").write_bytes(b"01234567")
        self.sidecar("part").chmod(0o600)
        path = models.acquire(self.cache, self.spec, download=True, report=lambda _: None)
        self.assertEqual(path.read_bytes(), b"01234567")
        self.assertFalse(self.sidecar("part").exists())
        self.net.assert_not_called()

    def test_protocol_failure_discards_partial(self):
        self.cache.mkdir()
        self.sidecar("part").write_bytes(b"012")
        self.sidecar("part").chmod(0o600)
        with self.assertRaisesRegex(ValueError, "range"):
            self.acquire(Reply(b"34567", status=206, **{"Content-Range": "bytes 2-6/8"}))
        self.assertFalse(self.sidecar("part").exists())

    def test_refuses_symlink_or_hardlinked_partial(self):
        self.cache.mkdir()
        outside = self.cache.parent / "outside"
        outside.write_bytes(b"012")
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                part = self.sidecar("part")
                if kind == "symlink":
                    try:
                        part.symlink_to(outside)
                    except OSError as exc:
                        if getattr(exc, "winerror", None) == 1314:
                            continue  # Windows user lacks symlink creation privilege.
                        raise
                else:
                    os.link(outside, part)
                with self.assertRaisesRegex(ValueError, "link"):
                    models.acquire(self.cache, self.spec, download=True, report=lambda _: None)
                self.assertEqual(outside.read_bytes(), b"012")
                part.unlink()
        self.net.assert_not_called()

    def test_parallel_writer_is_rejected(self):
        self.cache.mkdir()
        with models._exclusive_lock(self.sidecar("lock")):
            with self.assertRaisesRegex(FileExistsError, "active"):
                models.acquire(self.cache, self.spec, download=True, report=lambda _: None)
        self.net.assert_not_called()

    def test_tampered(self):
        for responses in (
            [Reply(status=302, Location="https://huggingface.co.example.org/file")],
            [Reply(b"012345678")], [Reply(b"01234568")],
            [Reply(b"012"), Reply(b"34567", status=206, **{"Content-Range": "bytes 2-6/8"})]
        ):
            with self.assertRaises(ValueError):
                self.acquire(*responses)
            self.assertEqual(self.non_lock_files(), [])

    def test_no_overwrite(self):
        self.cache.mkdir()
        path = self.cache / self.spec.filename
        path.write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "regular file"):
            models.acquire(self.cache, self.spec, download=True)
        self.net.assert_not_called()
        self.assertEqual(path.read_bytes(), b"foreign")


class RuntimeConfigTests(unittest.TestCase):
    def test_constrained(self):
        for cfg in ({"target": "qwen"}, {"draft": "META"}, {"context": 1}, {"port": 65536},
                    {"port": 80}, {"index": -1}, {"alias": "x,y"}, {"draft_path": Path("x")},
                    {"backend": "metal", "draft": "L3"}, {"backend": "cpu"}):
            with self.assertRaises(ValueError):
                portable.Config(**({"backend": "cuda", "target": "IQ3_S"} | cfg))

    def test_download_refuses_wrong_platform_before_assets_or_weights(self):
        for system, machine, backend, key in (("Linux","x86_64","cuda","IQ3_XXS"),
                                              ("Darwin","x86_64","metal","IQ2_XS"),
                                              ("Windows","ARM64","cuda","IQ3_XXS")):
            with self.subTest(system=system), \
                    patch.object(portable.platform, "system", return_value=system), \
                    patch.object(portable.platform, "machine", return_value=machine), \
                    patch.object(portable.assets, "ensure") as runtime, \
                    patch.object(portable.models, "acquire") as model:
                with self.assertRaises(portable.PortableError):
                    portable.prepare(portable.Config(backend,key),download=True)
                runtime.assert_not_called()
                model.assert_not_called()

    def test_device(self):
        exe = Path("llama-server")
        for backend, system, machine, output, expected in (
            ("cuda", "Windows", "AMD64", b"Available devices:\n  CUDA0: A\n", "CUDA0"),
            ("metal", "Darwin", "arm64", b"Available devices:\n  MTL0: Apple M1\n", "MTL0"),
        ):
            config = portable.Config(backend, "IQ2_XS")
            with patch.object(portable.platform, "system", return_value=system), \
                    patch.object(portable.platform, "machine", return_value=machine), \
                    patch.object(portable.subprocess, "run") as run:
                run.return_value = Mock(stdout=output, returncode=0)
                self.assertEqual(portable._device(config, exe), expected)
                run.return_value = Mock(stdout=b"  CPU: Generic", returncode=0)
                with self.assertRaises(portable.PortableError):
                    portable._device(config, exe)
        with patch.object(portable.platform, "system", return_value="Darwin"), \
                patch.object(portable.platform, "machine", return_value="x86_64"):
            with self.assertRaises(portable.PortableError):
                portable._device(portable.Config("metal", "IQ2_XS"), exe)

    def test_narrow_env(self):
        with patch.dict(os.environ, {"LLAMA_API_KEY": "unknown", "LLAMA_ARG_MODEL": "override",
                                     "ZARYA_TOKEN": "x", "HF_TOKEN": "x", "DYLD_LIBRARY_PATH": "x",
                                     "CUDA_VISIBLE_DEVICES": "9", "GGML_BACKEND_PATH": "x"}, clear=True):
            self.assertEqual(portable._environment(portable.Config("cuda", "IQ3_S", index=1)),
                             {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": "1"})
            self.assertEqual(portable._environment(portable.Config("metal", "IQ2_XS")), {})

    def test_metal(self):
        cfg = portable.Config("metal", "IQ2_XS")
        files = portable.Files(Path("llama-server"), Path("test.gguf"), None)
        cmd = portable._command(cfg, files, "MTL0", 23080, "folder")
        self.assertEqual(cmd[cmd.index("--host") + 1], "127.0.0.1")
        self.assertEqual(cmd[cmd.index("-np") + 1], "1")
        self.assertEqual(cmd[cmd.index("--cache-ram") + 1], "0")
        self.assertEqual(cmd[cmd.index("--device") + 1], "MTL0")
        self.assertIn("--no-mmproj", cmd)
        self.assertNotIn("--model-draft", cmd)


class Fake(BaseHTTPRequestHandler):
    """Real loopback transport, without loading an executable or weights."""

    def log_message(self, *_):
        pass

    def send(self, data, status=200, sse=False):
        buf = data if sse else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(buf)))
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.end_headers()
        self.wfile.write(buf)

    def do_GET(self):
        srv = self.server
        if self.path == "/health":
            return self.send({"status": "ok"})
        if self.headers.get("Authorization") != "Bearer " + srv.secret:
            return self.send({}, status=401)
        if self.path == "/v1/models":
            return self.send({"data": [{"id": srv.config.alias, "tags": [srv.tag],
                                        "meta": {"n_ctx": srv.config.context}}]})
        if self.path == "/props":
            return self.send({"model_alias": srv.config.alias, "model_path": str(srv.files.target),
                              "total_slots": 1, "endpoint_slots": True})
        self.send({}, 404)

    def do_POST(self):
        srv = self.server
        if self.headers.get("Authorization") != "Bearer " + srv.secret:
            return self.send({}, 401)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv.trace.append((self.path, req))
        if self.path == "/slots/0?action=erase":
            return self.send({"id_slot": 0, "n_erased": 13}, status=srv.erase_status)
        if self.path == "/apply-template":
            return self.send({"prompt": "With <|special|>"})
        if self.path == "/tokenize":
            return self.send({"tokens": [12345, 200001]})
        if self.path == "/v1/chat/completions/input_tokens":
            return self.send({"input_tokens": srv.count})
        if self.path == "/v1/chat/completions":
            if getattr(srv, "probe", False):
                usage = {"prompt_tokens": srv.count, "completion_tokens": 1,
                         "prompt_tokens_details": {"cached_tokens": int(bool(req.get("stream")))}}
                if req.get("stream"):
                    packet = json.dumps({"usage": usage}).encode()
                    return self.send(b"data: " + packet + b"\n\ndata: [DONE]\n\n", sse=True)
                return self.send({"usage": usage})
            if req.get("stream"):
                return self.send(b"data: {\"choices\":[]}\n\ndata: [DONE]\n\n", sse=True)
            return self.send({"choices": []}, srv.chat_status)
        self.send({}, 404)


class TransportTests(unittest.TestCase):
    request = {"messages": [{"role": "user", "content": "Hello"}]}
    stream = dict(request, stream=True)

    def setUp(self):
        self.cfg = portable.Config("cuda", "IQ3_XXS", "L3", context=8192)
        self.files = portable.Files(Path("llama-server.exe"), Path("weights.gguf"), Path("draft.gguf"))

    @contextmanager
    def fake(self, wrong_tag=False):
        proc = Mock()
        proc.poll.return_value = None
        with HTTPServer((portable.LOOPBACK, 0), Fake) as srv:
            srv.files = self.files
            srv.trace = []
            srv.config = self.cfg
            srv.erase_status = srv.chat_status = 200
            srv.count = 2

            def start(cmd, **kwargs):
                env = kwargs["env"]
                srv.secret = env["LLAMA_API_KEY"]
                srv.tag = "wrong" if wrong_tag else env["LLAMA_ARG_TAGS"]
                self.assertNotIn(srv.secret, cmd)
                self.assertNotIn(srv.tag, cmd)
                self.assertIn("draft-dflash2", cmd)
                self.assertEqual(cmd[cmd.index("--model-draft") + 1], str(self.files.draft))
                self.assertEqual(cmd[cmd.index("--host") + 1], portable.LOOPBACK)
                self.slots = Path(cmd[cmd.index("--slot-save-path") + 1])
                self.assertTrue(self.slots.is_dir())
                return proc

            runner = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            runner.start()
            try:
                with patch.object(portable, "prepare", return_value=self.files), \
                        patch.object(portable, "_idle_port", return_value=srv.server_port), \
                        patch.object(portable, "_device", return_value="CUDA0"), \
                        patch.object(subprocess, "Popen", side_effect=start):
                    with portable.serve(self.cfg) as backend:
                        yield srv, backend
            finally:
                srv.shutdown()
                runner.join()
                proc.terminate.assert_called_once()
                proc.wait.assert_called_once()
                self.assertFalse(self.slots.exists())

    def test_wrong_tag(self):
        with self.assertRaisesRegex(portable.PortableError, "identity"):
            with self.fake(wrong_tag=True):
                self.fail("Unexpected server accepted")

    def test_probe(self):
        with self.fake() as (server, backend):
            server.probe = True
            result = probe.check(backend)
            self.assertTrue(result["passed"])
            self.assertEqual(result["warm"]["cached"], 1)
            self.assertEqual(result["reset"]["cached"], 0)

    def test_request(self):
        original = dict(self.request, model="foreign", cache_prompt=True, id_slot=4)
        with self.fake() as (server, backend):
            with backend.request(original, cache_prompt=False) as response:
                self.assertEqual(json.load(response), {"choices": []})
            sent = server.trace[-1][1]
            self.assertEqual(sent["model"], backend.alias)
            self.assertFalse(sent["cache_prompt"])
            self.assertEqual(sent["id_slot"], 0)
            self.assertTrue(original["cache_prompt"])
            with backend.request(self.stream, cache_prompt=True) as response:
                self.assertIn(b"data: [DONE]", b"".join(response))
            self.assertEqual(len(server.trace), 2)
            self.assertTrue(server.trace[-1][1]["cache_prompt"])
            self.assertEqual(backend.reset(), 13)

    def test_abandoned_stream(self):
        with self.fake() as (server, backend):
            with backend.request(self.stream, cache_prompt=True) as response:
                self.assertTrue(response.readline())
            server.erase_status = 503
            with self.assertRaises(portable.PortableError):
                with backend.request(self.stream, cache_prompt=True):
                    self.fail("Tainted slot reused")
            self.assertEqual(server.trace[-1], ("/slots/0?action=erase", {}))
            server.erase_status = 200
            with backend.request(self.stream, cache_prompt=True) as response:
                response.read()
            self.assertEqual(server.trace[-2], ("/slots/0?action=erase", {}))
            self.assertEqual(len(server.trace), 4)

    def test_http_error(self):
        with self.fake() as (server, backend):
            server.chat_status = 500
            with backend.request(self.request, cache_prompt=True) as response:
                self.assertEqual(response.status, 500)
                response.read()
            server.chat_status = 200
            with backend.request(self.request, cache_prompt=True) as response:
                response.read()
            self.assertEqual(server.trace[1], ("/slots/0?action=erase", {}))

    def test_tokenizer(self):
        with self.fake() as (server, backend):
            self.assertEqual(backend.tokenize(self.request), [12345, 200001])
            self.assertEqual(server.trace[1], ("/tokenize", {"content": "With <|special|>",
                                                               "add_special": True, "parse_special": True}))
            server.count = 3
            with self.assertRaisesRegex(portable.PortableError, "tokenization"):
                backend.tokenize(self.request)

    def test_no_media(self):
        with self.fake() as (server, backend):
            with self.assertRaisesRegex(ValueError, "text only"):
                backend.tokenize({"messages": [{"content": [{"type": "image_url"}]}]})
            self.assertEqual(server.trace, [])


if __name__ == "__main__":
    unittest.main()
