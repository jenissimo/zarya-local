"""Check the pinned Glimmer model files offline. Downloads require --download-models."""
import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from urllib.parse import urljoin, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = Path.home() / ".cache" / "zarya" / "models"
MANIFEST = Path(__file__).with_name("models.json")
# Bind the paths, repos and exact content to this version of the helper.
MANIFEST_SHA256 = "ea3f98741d666a711b1480f697f70686df58d362538050d0bafd3d343e66d2ac"
RESERVE = 64 * 1024 * 1024


@dataclass(frozen=True)
class ModelFile:
    path: Path
    url: str
    size: int
    digest: str


def _files():
    raw = MANIFEST.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Unexpected models.json. Restore the manifest from the same release.")
    entries = []
    for folder, model in json.loads(raw).items():
        base = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/"
        for item in model["files"]:
            entries.append(ModelFile(Path(folder) / item["name"], base + item["name"],
                                     item["bytes"], item["sha256"]))
    # Try the small files from both repositories before any large transfers.
    return sorted(entries, key=lambda item: item.size)


def _status(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Use a real directory and regular files. Found a link or reparse point at {path}")
    return info


def _check_dirs(cache, entries):
    for directory in [cache, *sorted({(cache / entry.path).parent for entry in entries})]:
        info = _status(directory)
        if info and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory at {directory}")


def _check_space(cache, missing):
    # An existing model folder may be a separate mount. Charge each volume once.
    volumes = {}
    for item in missing:
        directory = (cache / item.path).parent
        while not (info := _status(directory)):
            if directory == directory.parent:
                raise OSError(f"Cannot find a volume for {directory}")
            directory = directory.parent
        _, required = volumes.get(info.st_dev, (directory, RESERVE))
        volumes[info.st_dev] = directory, required + item.size
    for directory, required in volumes.values():
        free = shutil.disk_usage(directory).free
        if free < required:
            raise OSError(f"Insufficient space on the volume containing {directory}. "
                          f"Need {required:,} bytes including reserve, have {free:,}.")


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


def ensure(cache=DEFAULT_CACHE, *, download=False, report=print) -> Path:
    """Return a verified cache root or raise ValueError or OSError. Offline by default."""
    return _ensure_files(cache, _files(), download=download, report=report)


def _ensure_files(cache, entries, *, download=False, report=print) -> Path:
    """Receive only trusted in-tree manifest entries, never user-supplied URLs."""
    if not entries or any(i.path.is_absolute() or i.path.drive or '..' in i.path.parts
                          or not i.path.name for i in entries):
        raise ValueError("Unexpected model paths")
    root = Path(cache).expanduser().absolute()
    _status(root)
    if Path(os.path.abspath(root)).is_relative_to(ROOT) or root.resolve().is_relative_to(ROOT):
        raise ValueError("Choose a model cache outside the source checkout.")
    root = root.resolve()
    _check_dirs(root, entries)
    missing, present = [], []
    for item in entries:
        info = _status(root / item.path)
        if not info:
            missing.append(item)
        elif not stat.S_ISREG(info.st_mode) or info.st_size != item.size:
            raise ValueError(f"Expected a regular file of {item.size:,} bytes at {root / item.path}")
        else:
            present.append(item)
    for item in present:
        report(f"Checking {item.path}")
        with (root / item.path).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != item.digest:
                raise ValueError(f"SHA-256 mismatch at {root / item.path}. Existing data left in place.")
    if missing:
        total = sum(item.size for item in missing)
        message = f"Missing {len(missing)} files ({total:,} bytes) in {root}"
        if not download:
            raise ValueError(message + ". Supply verified files offline or enable the download option.")
        report(message)
        _check_space(root, missing)
        for item in missing:
            report(f"Downloading {item.path} ({item.size:,} bytes)")
            _install(root, item)
    report(f"Verified {len(entries)} model files in {root}")
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="Directory containing both model folders")
    parser.add_argument("--download-models", action="store_true", help="Fetch missing files from Hugging Face")
    args = parser.parse_args()
    try:
        ensure(args.cache, download=args.download_models)
    except (ValueError, OSError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
