# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya v0.1.0-rc.2 tools/model_cache.py (b1a127730908cace35785be8b000aea1527ba2e6). See docs/PORTABLE.md.
"""Atomic Hugging Face downloads for the pinned GGUF and TCQ profiles."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, HTTPSConnection
import math
import os
from pathlib import Path
import stat
import time
from urllib.parse import urljoin, urlsplit

from .assets import ROOT, _space, _status

_WEIGHTS = (".gguf", ".safetensors")
_TOKENIZER = ("tokenizer.json", "chat_template.jinja", "tokenizer_config.json")


@dataclass(frozen=True)
class ModelFile:
    path: Path
    url: str
    size: int
    digest: str


def _check_dirs(cache, entries):
    for directory in [cache, *sorted({(cache / entry.path).parent for entry in entries})]:
        info = _status(directory)
        if info and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory at {directory}")


def _receive(response, output, remaining, *, digest=None, rate_limit=None):
    """Copy at most ``remaining`` bytes and optionally cap average throughput."""
    started, initial = time.monotonic(), output.tell()
    while chunk := response.read(min(1024 * 1024, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise ValueError("Download exceeds expected size")
        output.write(chunk)
        if digest is not None:
            digest.update(chunk)
        if rate_limit:
            due = (output.tell() - initial) / rate_limit - (time.monotonic() - started)
            if due > 0:
                time.sleep(due)
    return remaining


def _copy(response, output, item, *, rate_limit=None):
    length = response.getheader("Content-Length")
    if length is not None and length.strip() != str(item.size):
        raise ValueError(f"Unexpected Content-Length for {item.path}")
    digest = hashlib.sha256()
    remaining = _receive(response, output, item.size, digest=digest, rate_limit=rate_limit)
    if remaining or digest.hexdigest() != item.digest:
        raise ValueError(f"Downloaded size or SHA-256 mismatch for {item.path}")


def _request(item, output, offset=0, *, rate_limit=None):
    # No credential discovery, proxy credentials, cookies or forwarded request headers.
    url = item.url
    for _ in range(9):
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username is not None or parsed.port not in (None, 443)
                or not (host == "huggingface.co" or host.endswith((".huggingface.co", ".hf.co")))):
            raise ValueError(f"Refusing a redirect outside Hugging Face HTTPS for {item.path}")
        target = parsed.path + ("?" + parsed.query if parsed.query else "")
        with closing(HTTPSConnection(host, timeout=60)) as connection:
            headers={"User-Agent":"Zarya-model-cache"}
            if offset:
                headers["Range"]=f"bytes={offset}-"
            connection.request("GET", target, headers=headers)
            with connection.getresponse() as response:
                status = response.status
                if offset and status == 206:
                    expected=f"bytes {offset}-{item.size-1}/{item.size}"
                    if response.getheader("Content-Range") != expected:
                        raise ValueError(f"Incorrect download range for {item.path}")
                    remaining = _receive(response,output,item.size-output.tell(),rate_limit=rate_limit)
                    if remaining or output.tell()!=item.size:
                        raise OSError(f"Short range for {item.path}")
                    output.flush()
                    output.seek(0)
                    if hashlib.file_digest(output,"sha256").hexdigest()!=item.digest:
                        raise ValueError(f"Downloaded SHA-256 mismatch for {item.path}")
                    output.seek(0,2)
                    return
                if status == 200 and not offset:
                    _copy(response, output, item, rate_limit=rate_limit)
                    return
                location = response.getheader("Location")
                if status in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                if status == 403 and b"not available in your region" in response.read(512).lower():
                    raise ValueError(f"Hugging Face reports that {item.path} is unavailable in your region "
                                     "(HTTP 403). Check the provider's access conditions.")
                if status in (401, 403):
                    raise ValueError(f"Hugging Face denied anonymous access to {item.path} (HTTP {status}). "
                                     "Check the model card and use authorized files offline.")
                if status in (408, 429) or 500 <= status < 600:
                    raise OSError(f"Temporary HTTP {status} while downloading {item.path}")
                raise ValueError(f"HTTP {status} while downloading {item.path}")
    raise ValueError(f"Too many redirects for {item.path}")


def _download(item, output, *, rate_limit=None):
    # For large model files a temporary network interruption should not
    # discard gigabytes. Reopen from the original URL for a fresh signed link.
    for attempt in range(5):
        offset=output.tell()
        try:
            return _request(item,output,offset,rate_limit=rate_limit)
        except (HTTPException, OSError):
            if item.path.suffix not in _WEIGHTS or attempt == 4 or output.tell() >= item.size:
                raise
            if offset == output.tell():
                time.sleep(2 ** attempt)
        except ValueError:
            if (item.path.suffix not in _WEIGHTS or attempt==4 or
                    not offset<output.tell()<item.size):
                raise


def _sidecar(dest, item, suffix):
    """Return a deterministic sidecar bound to this exact catalog object."""
    return dest.with_name(f".{dest.name}.{item.digest}.{suffix}")


def _trusted_regular(path, info, label):
    """Reject links, shared inodes and files that cannot belong to this user."""
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular {label} at {path}")
    if info.st_nlink != 1:
        raise ValueError(f"Refusing a linked {label} at {path}")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise ValueError(f"Refusing a foreign {label} at {path}")
    if os.name != "nt" and stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(f"Refusing a shared {label} at {path}")


def _same_file(path, opened):
    current = _status(path)
    if current is None or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
        raise ValueError(f"Download sidecar changed while open: {path}")
    return current


def _open_sidecar(path, label):
    """Open a private regular sidecar without following a link."""
    existing = _status(path)
    if existing is not None:
        _trusted_regular(path, existing, label)
    flags = os.O_RDWR | os.O_CREAT
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        opened = os.fstat(fd)
        current = _same_file(path, opened)
        _trusted_regular(path, current, label)
        return fd, opened
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _exclusive_lock(path):
    """Hold a process-safe advisory lock without leaving a stale lock state."""
    fd, opened = _open_sidecar(path, "download lock")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            if opened.st_size == 0:
                os.write(fd, b"\0")
                os.fsync(fd)
            elif opened.st_size != 1:
                raise ValueError(f"Unexpected download lock contents at {path}")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise FileExistsError(f"Another model download is active: {path.name}") from exc
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise FileExistsError(f"Another model download is active: {path.name}") from exc
        locked = True
        _same_file(path, opened)
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _sync(output):
    output.flush()
    os.fsync(output.fileno())


def _unlink_same(path, opened):
    """Remove only the sidecar inode that this invocation validated."""
    try:
        current = _status(path)
    except ValueError:
        return
    if current is not None and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino):
        path.unlink()


def _install(cache, item, *, rate_limit=None):
    dest = cache / item.path
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_dirs(cache, [item])
    part = _sidecar(dest, item, "part")
    lock = _sidecar(dest, item, "lock")
    with _exclusive_lock(lock):
        if _status(dest):
            raise FileExistsError(f"Destination appeared while downloading. Check {dest} and retry.")
        fd, opened = _open_sidecar(part, "partial download")
        output = os.fdopen(fd, "r+b")
        try:
            if opened.st_size > item.size:
                raise ValueError(f"Partial download exceeds expected size for {item.path}")
            output.seek(0, os.SEEK_END)
            _space(cache, item.size - output.tell())
            if output.tell() == item.size:
                output.seek(0)
                if hashlib.file_digest(output, "sha256").hexdigest() != item.digest:
                    raise ValueError(f"Partial SHA-256 mismatch for {item.path}")
                output.seek(0, os.SEEK_END)
            else:
                try:
                    _download(item, output, rate_limit=rate_limit)
                except HTTPException:
                    # Protocol errors can include a signed redirect URL.
                    try:
                        _sync(output)
                    except OSError:
                        pass
                    raise OSError(f"HTTP transfer failed for {item.path}") from None
                except (OSError, KeyboardInterrupt, SystemExit):
                    # A process restart can safely continue this catalog-bound
                    # file. The final full SHA-256 still authenticates it.
                    try:
                        _sync(output)
                    except OSError:
                        pass
                    raise
            _sync(output)
            current = _same_file(part, opened)
            if current.st_size != item.size:
                raise ValueError(f"Downloaded size mismatch for {item.path}")
            output.close()
            # Both operations fail if another writer created the destination first.
            if os.name == "nt":
                os.rename(part, dest)
            else:
                os.link(part, dest)
                _unlink_same(part, opened)
        except ValueError:
            try:
                output.close()
            finally:
                _unlink_same(part, opened)
            raise
        finally:
            if not output.closed:
                output.close()


def acquire(cache: Path, profile, *, download=False, report=print, rate_limit=None) -> Path:
    """Fetch a catalog entry. Caller verifies the complete file before use."""
    name = profile.filename
    if (not name or Path(name).name != str(name) or
            (not str(name).endswith(_WEIGHTS) and name not in _TOKENIZER)):
        raise ValueError("Unexpected model file name")
    item = ModelFile(Path(name), profile.url, profile.size, profile.sha256)
    if (rate_limit is not None and
            (type(rate_limit) not in (int,float) or not math.isfinite(rate_limit)
             or rate_limit <= 0)):
        raise ValueError("Expected a positive download rate limit")
    if not item.url:
        if not (cache / name).exists():
            raise ValueError(f"{name} has no public download. Supply a verified offline file.")
    _status(cache)
    if cache.resolve().is_relative_to(ROOT):
        raise ValueError("Choose a cache outside the source checkout.")
    _check_dirs(cache, [item])
    path = cache / name
    info = _status(path)
    if not info:
        if not download:
            raise ValueError(f"Missing {path}. Supply verified files offline or enable downloads.")
        report(f"Downloading {name} ({item.size:,} bytes)")
        _install(cache, item, rate_limit=rate_limit)
    elif not stat.S_ISREG(info.st_mode) or info.st_size != item.size:
        raise ValueError(f"Expected a regular file of {item.size:,} bytes at {path}")
    return path
