# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya v0.1.0-rc.2 tools/laptop.py (b1a127730908cace35785be8b000aea1527ba2e6). See docs/PORTABLE.md.
"""Managed, single-slot Glimmer on llama.cpp b13502. No GPU access on import or prepare()."""
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time

from .runtime import assets, models

LOOPBACK = "127.0.0.1"
CACHE = Path.home() / ".cache" / "zarya" / "laptop"
DOWNLOAD_BYTES = assets.DOWNLOAD_BYTES


class PortableError(RuntimeError):
    """An unavailable accelerator or unexpected response from the child server."""


@dataclass(frozen=True)
class Config:
    backend: str
    target: str
    draft: str | None = None
    context: int = 4096
    index: int = 0
    alias: str = "zarya-glimmer"
    cache: Path = CACHE
    port: int = 0
    target_path: Path | None = None
    draft_path: Path | None = None

    def __post_init__(self):
        if self.backend not in ("cuda", "metal"):
            raise ValueError("Use cuda or metal")
        if self.target not in ("IQ3_XXS", "IQ3_S", "IQ2_XS"):
            raise ValueError("Unknown Glimmer target")
        if self.draft not in (None, "L3", "Q4_K") or (self.draft is None and self.draft_path is not None):
            raise ValueError("Unexpected Glimmer drafter or draft path")
        if self.backend == "metal" and self.draft:
            raise ValueError("The Metal profile does not enable speculative decoding")
        if type(self.index) is not int or self.index < 0 or (self.backend == "metal" and self.index):
            raise ValueError("Expected a nonnegative CUDA device index, or 0 for Metal")
        if type(self.context) is not int or not 512 <= self.context <= 262144:
            raise ValueError("Invalid context size")
        if type(self.port) is not int or not (self.port == 0 or 1024 <= self.port <= 65535):
            raise ValueError("Use 0 or an unprivileged local port")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,254}", self.alias):
            raise ValueError("Invalid model alias")


@dataclass(frozen=True)
class Files:
    exe: Path
    target: Path
    draft: Path | None


def prepare(cfg: Config, *, download=False, report=print) -> Files:
    """Provision an explicit profile. Never fetch files for a user-specified path."""
    from . import gguf

    if download:
        _check_platform(cfg)
    cache = Path(cfg.cache).expanduser().absolute()
    exe = assets.ensure(cfg.backend, cache, download=download, report=report)

    def weight(key, supplied):
        spec = gguf.PROFILES[key]
        path = (Path(supplied).expanduser().absolute() if supplied is not None else
                models.acquire(cache / "gguf", spec, download=download, report=report))
        if not assets._status(path) or not path.is_file():
            raise ValueError(f"Expected a regular file at {path}")
        report(f"Checking Glimmer {key} directory and SHA-256")
        gguf.verify(path, key)
        return path

    return Files(exe, weight(cfg.target, cfg.target_path),
                 weight(cfg.draft, cfg.draft_path) if cfg.draft else None)


def _environment(cfg):
    # Do not pass through credentials or inherited llama.cpp, proxy, CUDA and loader overrides.
    keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "LANG", "LC_ALL", "LC_CTYPE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    if cfg.backend == "cuda":
        env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        env["CUDA_VISIBLE_DEVICES"] = str(cfg.index)
    return env


def _check_platform(cfg):
    system = platform.system(), platform.machine().lower()
    if (cfg.backend == "cuda" and system not in (("Windows", "amd64"), ("Windows", "x86_64"))) or (
            cfg.backend == "metal" and system != ("Darwin", "arm64")):
        raise PortableError("Use Windows x64 for CUDA or native macOS arm64 for Metal")


def _device(cfg, exe):
    _check_platform(cfg)
    probe = subprocess.run([exe, "--list-devices"], cwd=exe.parent, env=_environment(cfg),
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=40)
    name = rb"CUDA0" if cfg.backend == "cuda" else rb"(?:MTL|Metal)\d*"
    found = re.search(rb"^[ \t]*(" + name + rb")\s*:", probe.stdout, re.I | re.M)
    if probe.returncode or not found:
        raise PortableError(f"llama-server did not list a {cfg.backend} device. Check drivers and build.")
    return found[1].decode("ascii")


def _command(cfg, files, device, port, slots):
    cmd = [str(files.exe), "-m", str(files.target), "--alias", cfg.alias,
           "--host", LOOPBACK, "--port", str(port), "--offline", "--no-ui", "--no-mmproj",
           "--cors-origins", "localhost", "--slots", "--slot-save-path", str(slots),
           "--cache-ram", "0", "--cache-prompt", "--chat-input-special",
           "--jinja", "--no-context-shift", "--fit", "off", "--device", device,
           "-ngl", "99", "-fa", "on", "-np", "1", "-c", str(cfg.context), "-ub", "256",
           "-t", "1" if cfg.backend == "cuda" else "4", "-ctk", "f16", "-ctv", "f16",
           "--reasoning-effort", "xhigh", "--temp", "1", "--top-p", "0.95",
           "--top-k", "64", "--min-p", "0"]
    if cfg.draft:
        cmd += ["--model-draft", str(files.draft), "-ngld", "99", "-ctkd", "f16", "-ctvd", "f16",
                "--spec-type", "draft-dflash2", "--spec-draft-n-max", "4",
                "--spec-draft-p-min", "0", "--spec-draft-sampling", "probabilistic"]
    return cmd


def _idle_port(port):
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((LOOPBACK, port))
        return sock.getsockname()[1]


def _text(payload):
    # Reject paths, URIs and media before sending anything to the local template engine.
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("Expected chat messages")
    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("Expected a chat message")
        content = msg.get("content")
        if isinstance(content, list):
            if all(isinstance(p, dict) and p.get("type") == "text"
                   and isinstance(p.get("text"), str) for p in content):
                continue
        elif content is None or isinstance(content, str):
            continue
        raise ValueError("This Glimmer runtime supports text only")


class Backend:
    """One managed server. The caller must drain successful streaming responses to EOF."""

    def __init__(self, cfg, port, proc, key):
        self.alias = cfg.alias
        self.context = cfg.context
        self.port = port
        self.proc = proc
        self.load_s = 0.0
        self._key = key
        self._lock = threading.Lock()
        self._dirty = False

    def check(self):
        if self.proc.poll() is not None:
            raise PortableError(f"llama-server exited with status {self.proc.returncode}")

    @contextmanager
    def _response(self, path, data=None, *, timeout=30, auth=True):
        self.check()
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if auth:
            headers["Authorization"] = "Bearer " + self._key
        body = None if data is None else json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        conn = http.client.HTTPConnection(LOOPBACK, self.port, timeout=timeout)
        try:
            conn.request("GET" if data is None else "POST", path, body=body, headers=headers)
            with conn.getresponse() as response:
                yield response
        finally:
            conn.close()

    def _json(self, path, data=None, *, limit=2**20, timeout=30):
        with self._response(path, data, timeout=timeout) as response:
            if response.status != 200:
                raise PortableError(f"llama-server {path} returned HTTP {response.status}")
            body = response.read(limit + 1)
            if len(body) > limit:
                raise PortableError(f"Excessive response from {path}")
            try:
                value = json.loads(body)
            except (UnicodeError, ValueError) as exc:
                raise PortableError(f"Invalid JSON from {path}") from exc
            if not isinstance(value, dict):
                raise PortableError(f"Invalid result from {path}")
            return value

    def _identify(self, files, tag):
        with self._response("/v1/models", auth=False, timeout=3) as response:
            if response.status != 401:
                raise PortableError("Expected private llama-server on the selected port")
        listing = self._json("/v1/models", timeout=3).get("data")
        if not isinstance(listing, list) or len(listing) != 1 or not isinstance(listing[0], dict):
            raise PortableError("Unexpected server model list")
        item = listing[0]
        meta = item.get("meta") or {}
        if (item.get("id") != self.alias or item.get("tags") != [tag]
                or not isinstance(meta, dict) or meta.get("n_ctx") != self.context):
            raise PortableError("Unexpected child identity, alias or context")
        props = self._json("/props", timeout=3)
        if (props.get("model_alias") != self.alias or props.get("total_slots") != 1
                or not isinstance(props.get("model_path"), str)
                or Path(props["model_path"]).resolve() != files.target.resolve()
                or props.get("endpoint_slots") is not True):
            raise PortableError("Unexpected active weights or slot configuration")
        self.check()

    def _chat(self, payload):
        _text(payload)
        return dict(payload, model=self.alias, id_slot=0)

    def tokenize(self, payload: dict) -> list[int]:
        """Render with the live chat template and verify BOS/EOS against the chat endpoint."""
        body = self._chat(payload)
        prompt = self._json("/apply-template", body, limit=16 << 20).get("prompt")
        if not isinstance(prompt, str):
            raise PortableError("Missing rendered prompt")
        tokens = self._json("/tokenize", {"content": prompt, "add_special": True,
                                          "parse_special": True}, limit=16 << 20).get("tokens")
        count = self._json("/v1/chat/completions/input_tokens", body).get("input_tokens")
        if (not isinstance(tokens, list) or not tokens or type(count) is not int or len(tokens) != count
                or any(type(n) is not int or not 0 <= n < 202048 for n in tokens)):
            raise PortableError("Inconsistent Glimmer tokenization")
        return tokens

    def _erase(self):
        self._dirty = True
        reply = self._json("/slots/0?action=erase", {})
        n = reply.get("n_erased")
        if reply.get("id_slot") != 0 or type(n) is not int or n < 0:
            raise PortableError("Could not confirm prompt cache erasure")
        self._dirty = False
        return n

    def reset(self) -> int:
        with self._lock:
            return self._erase()

    @contextmanager
    def request(self, payload: dict, *, cache_prompt: bool, timeout=240):
        """Yield an HTTPResponse. Never replay failed generations or mix concurrent sessions."""
        if type(cache_prompt) is not bool:
            raise ValueError("cache_prompt must be explicit")
        body = self._chat(payload)
        body["cache_prompt"] = cache_prompt
        with self._lock:
            if self._dirty:
                self._erase()
            self._dirty = True
            with self._response("/v1/chat/completions", body, timeout=timeout) as response:
                yield response
                if response.status == 200 and response.isclosed():
                    self._dirty = False


def _ready(backend, files, tag, started, log, timeout):
    while True:
        if backend.proc.poll() is not None:
            log.seek(max(0, log.seek(0, 2) - 2000))
            tail = log.read().decode(errors="replace").replace(backend._key, "(hidden)")
            raise PortableError("llama-server exited during startup. " + tail)
        if time.monotonic() - started > timeout:
            raise PortableError(f"llama-server was not ready within {timeout} s")
        try:
            with backend._response("/health", auth=False, timeout=2) as res:
                if res.status == 200 and json.loads(res.read(4096)) == {"status": "ok"}:
                    break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.25)
    backend._identify(files, tag)


@contextmanager
def serve(cfg: Config, *, download=False, report=print, startup_timeout=240, before_start=None):
    """Verify, start, authenticate and always reap the private loopback server."""
    files = prepare(cfg, download=download, report=report)
    device = _device(cfg, files.exe)
    key, tag = secrets.token_hex(32), secrets.token_hex(16)
    env = dict(_environment(cfg), LLAMA_API_KEY=key, LLAMA_ARG_TAGS=tag)
    with tempfile.TemporaryDirectory(prefix="ze-slots-") as slots, tempfile.TemporaryFile() as log:
        port = _idle_port(cfg.port)
        if before_start is not None:
            before_start()
        started = time.monotonic()
        proc = subprocess.Popen(_command(cfg, files, device, port, slots), env=env,
                                cwd=files.exe.parent, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            backend = Backend(cfg, port, proc, key)
            _ready(backend, files, tag, started, log, startup_timeout)
            backend.load_s = round(time.monotonic() - started, 3)
            yield backend
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
