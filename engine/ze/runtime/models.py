# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya v0.1.0-rc.2 tools/model_cache.py (b1a127730908cace35785be8b000aea1527ba2e6). See docs/PORTABLE.md.
"""Atomic HF GGUF downloads for the pinned profiles in ze.gguf."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, HTTPSConnection
import os
from pathlib import Path
import stat
import tempfile
from urllib.parse import urljoin, urlsplit

from .assets import ROOT, _space, _status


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


def _copy(response, output, item):
    length = response.getheader("Content-Length")
    if length is not None and length.strip() != str(item.size):
        raise ValueError(f"Unexpected Content-Length for {item.path}")
    digest = hashlib.sha256()
    remaining = item.size
    while chunk := response.read(min(4 * 1024 * 1024, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise ValueError(f"Download exceeds expected size for {item.path}")
        output.write(chunk)
        digest.update(chunk)
    if remaining or digest.hexdigest() != item.digest:
        raise ValueError(f"Downloaded size or SHA-256 mismatch for {item.path}")


def _request(item, output, offset=0):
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
                    while chunk := response.read(min(4*1024*1024,item.size-output.tell()+1)):
                        if output.tell()+len(chunk)>item.size:
                            raise ValueError(f"Oversize range for {item.path}")
                        output.write(chunk)
                    if output.tell()!=item.size:
                        raise OSError(f"Short range for {item.path}")
                    output.flush()
                    output.seek(0)
                    if hashlib.file_digest(output,"sha256").hexdigest()!=item.digest:
                        raise ValueError(f"Downloaded SHA-256 mismatch for {item.path}")
                    output.seek(0,2)
                    return
                if status == 200 and not offset:
                    _copy(response, output, item)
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
                raise ValueError(f"HTTP {status} while downloading {item.path}")
    raise ValueError(f"Too many redirects for {item.path}")


def _download(item, output):
    # For large GGUF files a temporary network interruption should not
    # discard gigabytes. Reopen from the original URL for a fresh signed link.
    for attempt in range(5):
        offset=output.tell()
        try:
            return _request(item,output,offset)
        except (HTTPException,OSError,ValueError):
            if (item.path.suffix!='.gguf' or attempt==4 or
                    not offset<output.tell()<item.size):
                raise


def _install(cache, item):
    dest = cache / item.path
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_dirs(cache, [item])
    if _status(dest):
        raise FileExistsError(f"Destination appeared while downloading. Check {dest} and retry.")
    temp = tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".zarya-", suffix=".part", delete=False)
    try:
        with temp:
            try:
                _download(item, temp)
            except HTTPException:
                # Protocol errors can include a signed redirect URL.
                raise OSError(f"HTTP transfer failed for {item.path}") from None
            temp.flush()
            os.fsync(temp.fileno())
        # Both operations fail if another writer created the destination first.
        if os.name == "nt":
            os.rename(temp.name, dest)
        else:
            os.link(temp.name, dest)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def acquire(cache: Path, profile, *, download=False, report=print) -> Path:
    """Get a model from the catalog. Caller always runs gguf.verify() on the result."""
    name = profile.filename
    if not name or Path(name).name != str(name) or not str(name).endswith(".gguf"):
        raise ValueError("Unexpected GGUF file name")
    item = ModelFile(Path(name), profile.url, profile.size, profile.sha256)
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
        _space(cache, item.size)
        report(f"Downloading {name} ({item.size:,} bytes)")
        _install(cache, item)
    elif not stat.S_ISREG(info.st_mode) or info.st_size != item.size:
        raise ValueError(f"Expected a regular file of {item.size:,} bytes at {path}")
    return path
