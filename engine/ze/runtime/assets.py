# SPDX-License-Identifier: Apache-2.0
# Adapted from Zarya v0.1.0-rc.2 tools/llama_runtime.py (b1a127730908cace35785be8b000aea1527ba2e6). See docs/PORTABLE.md.
"""Install a pinned llama.cpp runtime into a separate cache. Offline by default."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, HTTPSConnection
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
from urllib.parse import urljoin, urlsplit
import zipfile

try:
    from ntpath import isreserved as windows_reserved
except ImportError:  # Python 3.12 and earlier
    from pathlib import PureWindowsPath

    def windows_reserved(name):
        return PureWindowsPath(name).is_reserved()


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    sha256: str


# ggml-org/llama.cpp release b13502, fc811bad2d1cf4ddc179b4671fb7a28e81b498ae
BASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13502/"
HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
         "github-releases.githubusercontent.com"}
ASSETS = {
    "cuda": (
        Asset("llama-b13502-bin-win-cuda-12.4-x64.zip", 407800923,
              "68eab5dfe625cd56dfc129b40dd66b2dd4c50f4c0310491cefa6a1b54ce88eab"),
        Asset("cudart-llama-bin-win-cuda-12.4-x64.zip", 391443627,
              "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
    ),
    "metal": (
        Asset("llama-b13502-bin-macos-arm64.tar.gz", 17857041,
              "e1f3ad2e357b514675a624b0a52c3a51e687b34d3327000d3bf5263c3ae1a620"),
    ),
}
DOWNLOAD_BYTES = {key: sum(a.size for a in assets) for key, assets in ASSETS.items()}
INSTALL_BYTES = {"cuda": 2 * 1024**3, "metal": 192 * 1024**2}
RESERVE = 64 * 1024**2
SERVER = {"cuda": "llama-server.exe", "metal": "llama-server"}
BLOCK = 1024 * 1024
ROOT = Path(__file__).resolve().parents[2]


def _status(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Unexpected link or reparse point at {path}")
    return info


def _space(directory, required):
    while not _status(directory):
        if directory == directory.parent:
            raise OSError(f"No accessible volume for {directory}")
        directory = directory.parent
    free = shutil.disk_usage(directory).free
    if free < required + RESERVE:
        raise OSError(f"Insufficient space for llama.cpp. Need {required + RESERVE:,} bytes "
                      f"including reserve, have {free:,}.")


def _fetch(asset, out):
    url = BASE + asset.name
    digest = hashlib.sha256()
    redirects, interruptions = 0, 0
    while out.tell() < asset.size:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.username is not None or parsed.hostname not in HOSTS
                or parsed.port not in (None, 443)):
            raise ValueError(f"Refusing non-GitHub HTTPS redirect for {asset.name}")
        target = parsed.path + ("?" + parsed.query if parsed.query else "")
        start, end = out.tell(), asset.size - 1
        headers = {"User-Agent": "Zarya-runtime-cache"}
        if interruptions:
            # A large 200 response may be cut short. Resume within this call
            # via bounded ranges, keeping the existing SHA-256 state.
            end = min(end, start + 16 * BLOCK - 1)
            headers["Range"] = f"bytes={start}-{end}"
        with closing(HTTPSConnection(parsed.hostname, timeout=90)) as conn:
            conn.request("GET", target, headers=headers)
            with conn.getresponse() as response:
                location = response.getheader("Location")
                if response.status in (301, 302, 303, 307, 308) and location:
                    redirects += 1
                    if redirects > 6:
                        raise ValueError(f"Too many redirects for {asset.name}")
                    url = urljoin(url, location)
                    continue
                if response.status != (206 if interruptions else 200):
                    raise ValueError(f"Unexpected HTTP {response.status} while downloading {asset.name}")
                if interruptions and response.getheader("Content-Range") != f"bytes {start}-{end}/{asset.size}":
                    raise ValueError(f"Unexpected Content-Range for {asset.name}")
                remaining = end - start + 1
                length = response.getheader("Content-Length")
                if length is not None and length.strip() != str(remaining):
                    raise ValueError(f"Unexpected Content-Length for {asset.name}")
                while True:
                    try:
                        chunk = response.read(min(BLOCK, remaining + 1))
                    except (HTTPException, OSError):
                        chunk = b""
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError(f"Oversized download for {asset.name}")
                    digest.update(chunk)
                    out.write(chunk)
                if remaining:
                    interruptions += 1
                    if interruptions > 4:
                        raise OSError(f"Repeated interruptions downloading {asset.name}")
    if digest.hexdigest() != asset.sha256:
        raise ValueError(f"Downloaded SHA-256 mismatch for {asset.name}")


def _download(cache, asset):
    target = cache / asset.name
    temp = tempfile.NamedTemporaryFile(dir=cache, prefix=".llama-", suffix=".part", delete=False)
    try:
        with temp:
            try:
                _fetch(asset, temp)
            except (HTTPException, OSError, ValueError) as error:
                # A failed redirect can include a signed query. Do not forward it.
                if isinstance(error, ValueError) and asset.name in str(error):
                    raise
                raise OSError(f"Transfer failed for {asset.name}") from None
            temp.flush()
            os.fsync(temp.fileno())
        if os.name == "nt":
            os.rename(temp.name, target)
        else:
            os.link(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def _leaf(name):
    # Both release formats are flat after stripping the single macOS prefix.
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", name)
            or name.endswith(".") or windows_reserved(name)):
        raise ValueError(f"Unsafe runtime archive name {name!r}")
    return name


def _members(file, backend):
    if backend == "cuda":
        with zipfile.ZipFile(file) as package:
            for item in package.infolist():
                if (item.filename != item.orig_filename or item.is_dir()
                        or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                        or item.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("Unexpected ZIP member type")
                name = _leaf(item.filename)
                with package.open(item) as src:
                    yield name, item.file_size, src, None
        return

    with tarfile.open(fileobj=file, mode="r:gz") as package:
        for item in package:
            if item.isdir() and item.name == "llama-b13502":
                continue
            if not item.name.startswith("llama-b13502/"):
                raise ValueError("Unexpected tar prefix")
            name = _leaf(item.name.split("/", 1)[1])
            if item.issym() and name.endswith(".dylib") and item.linkname.endswith(".dylib"):
                yield name, 0, None, _leaf(item.linkname)
            elif item.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                with package.extractfile(item) as src:
                    yield name, item.size, src, None
            else:
                raise ValueError("Unexpected tar member type")


def _audit(path, size, digest):
    info = _status(path)
    if not info or not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise ValueError(f"Wrong size or missing regular file at {path}")
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch at {path}. Existing data left in place.")


def _runtime(backend, cache, folder, install):
    # Never extract links or trust an editable manifest alongside an executable.
    seen, regular, aliases = set(), {}, {}
    remaining = INSTALL_BYTES[backend]
    for asset in ASSETS[backend]:
        path = cache / asset.name
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != asset.sha256:
                raise ValueError(f"SHA-256 mismatch at {path}. Existing data left in place.")
            file.seek(0)
            for name, size, src, target in _members(file, backend):
                remaining -= size
                if name.casefold() in seen or size < 0 or remaining < 0 or len(seen) > 512:
                    raise ValueError(f"Duplicate or oversized runtime entry {name}")
                seen.add(name.casefold())
                if target:
                    aliases[name] = target
                    continue
                dest = folder / name
                if install:
                    with dest.open("xb") as out:
                        shutil.copyfileobj(src, out, BLOCK)
                        if out.tell() != size:
                            raise ValueError(f"Incomplete runtime entry {name}")
                    if backend == "metal":
                        dest.chmod(0o700)
                    regular[name] = size, None
                else:
                    digest = hashlib.file_digest(src, "sha256").hexdigest()
                    _audit(dest, size, digest)
                    regular[name] = size, digest
    if SERVER[backend] not in regular:
        raise ValueError(f"Missing {SERVER[backend]} in runtime archives")
    # A .dylib alias may point at another alias. Resolve the full chain in
    # memory, then materialize only regular files inside this folder.
    for name, target in aliases.items():
        chain = {name}
        while target in aliases and target not in chain:
            chain.add(target)
            target = aliases[target]
        if target not in regular:
            raise ValueError(f"Cyclic or missing library target for {name}")
        remaining -= regular[target][0]
        if remaining < 0:
            raise ValueError("Oversized runtime aliases")
        if install:
            dest = folder / name
            with (folder / target).open("rb") as source, dest.open("xb") as out:
                shutil.copyfileobj(source, out, BLOCK)
            dest.chmod(0o700)
        else:
            _audit(folder / name, *regular[target])
    if {p.name for p in folder.iterdir()} != regular.keys() | aliases.keys():
        raise ValueError(f"Unexpected files in runtime directory {folder}")
    if backend == "metal" and os.name != "nt" and not os.access(folder / SERVER[backend], os.X_OK):
        raise ValueError(f"Server is not executable in {folder}")


def ensure(backend, cache: Path, *, download=False, report=print) -> Path:
    """Verify cached archives and install or audit the server. Never start it."""
    if backend not in ASSETS:
        raise ValueError("Expected a cuda or metal runtime")
    cache = Path(cache).expanduser().absolute()
    _status(cache)
    if Path(os.path.abspath(cache)).is_relative_to(ROOT) or cache.resolve().is_relative_to(ROOT):
        raise ValueError("Choose a runtime cache outside the source checkout.")
    cache = cache.resolve()
    folder = cache / ("llama-b13502-" + backend)
    for path in (cache, folder):
        info = _status(path)
        if info and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory at {path}")
    missing = []
    for asset in ASSETS[backend]:
        path = cache / asset.name
        info = _status(path)
        if not info:
            missing.append(asset)
        elif not stat.S_ISREG(info.st_mode) or info.st_size != asset.size:
            raise ValueError(f"Expected {asset.size:,} bytes in a regular file at {path}")
    if missing and not download:
        raise ValueError("Missing runtime archives in " + str(cache) + ": " +
                         ", ".join(a.name for a in missing))
    install = _status(folder) is None
    if install or missing:
        _space(cache, sum(a.size for a in missing) + (INSTALL_BYTES[backend] if install else 0))
    if missing:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        for asset in missing:
            report(f"Downloading {asset.name} ({asset.size:,} bytes)")
            _download(cache, asset)
    report(f"Verifying llama.cpp b13502 for {backend}")
    try:
        if install:
            with tempfile.TemporaryDirectory(dir=cache, prefix=".llama-") as tmp:
                _runtime(backend, cache, Path(tmp), True)
                if _status(folder):
                    raise FileExistsError(f"Runtime destination appeared at {folder}")
                Path(tmp).rename(folder)
        else:
            _runtime(backend, cache, folder, False)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as error:
        raise ValueError("Invalid llama.cpp runtime archive") from error
    return folder / SERVER[backend]
