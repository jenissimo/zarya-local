"""Build or verify the Zarya Engine source ZIP locally. Standard library only.

All paths are explicit. Add reviewed release files to EXTRA_FILES and pin
new license notices in PINS using SHA-256 of UTF-8 with LF line endings.
The destination must be new. Without arguments the build stays in memory.
"""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import BadZipFile, ZipFile, ZipInfo, ZIP_STORED


ROOT = Path(__file__).resolve().parents[1]
RELEASE = "zarya-engine-source"
EXTRA_FILES = (".gitattributes", "docs/MEDIA.md", "docs/MEMORY.md", "licenses/ggml.txt",
               "tests/test_plan.py", "tools/summarize.py", "tools/check_media.py")
FILES = tuple("""
.gitignore LICENSE README.md THIRD_PARTY.md requirements.txt
docs/ANE.md docs/BENCH.md docs/GGUF.md docs/METAL.md docs/PORTABLE.md docs/RESULTS.md
licenses/QEngine.txt licenses/Strata-ggml.txt licenses/Sushi.txt
tests/test_apple_vision.py tests/test_bench.py tests/test_chat.py tests/test_gguf.py tests/test_hybrid.py tests/test_metal.py
tests/test_portable.py tests/test_release.py tests/test_session.py tests/test_tcq_draft.py tests/test_tcq_files.py
tests/test_tcq_mapped.py tests/test_tcq_metal.py tests/test_tcq_simd.py
tools/check_gguf.py tools/release.py
ze/__init__.py ze/__main__.py ze/apple_split.py ze/apple_vision.py ze/bench.py ze/gguf.py ze/glimmer.py ze/hybrid.py
ze/measure.py ze/metal.py ze/models.json ze/native.py ze/plan.py ze/portable.py ze/probe.py
ze/server.py ze/session.py ze/tcq_draft.py ze/tcq_files.py ze/tcq_mapped.py ze/tcq_metal.py ze/tcq_simd.py ze/vision.py
ze/catalog/draft.json ze/catalog/target.json
ze/runtime/__init__.py ze/runtime/assets.py ze/runtime/models.py ze/runtime/probe.py
""".split())

NATIVE_FILES = tuple("""
native/CMakeLists.txt
native/LICENSE.QEngine
native/ORIGINS.md
native/README.md
native/RESULTS.md
native/build.py
native/server/qe_capi.h
native/server/ze_glimmer.h
native/src/common/common.h
native/src/common/env.h
native/src/common/json.h
native/src/common/load_safetensors.cpp
native/src/common/load_safetensors.h
native/src/common/lookup_host.h
native/src/common/memory_host.h
native/src/common/memory_vmm.h
native/src/common/steer.h
native/src/compat/win/dirent.h
native/src/compat/win/dlfcn.h
native/src/compat/win/poll.h
native/src/compat/win/qe_posix_win.cpp
native/src/compat/win/qe_win_compat.h
native/src/compat/win/sys/file.h
native/src/compat/win/sys/mman.h
native/src/compat/win/sys/statvfs.h
native/src/compat/win/sys/syscall.h
native/src/compat/win/unistd.h
native/src/models/glimmer/attention.cu
native/src/models/glimmer/attention_plan.h
native/src/models/glimmer/capi.cpp
native/src/models/glimmer/capi_exit.h
native/src/models/glimmer/capi_srv.cpp
native/src/models/glimmer/capi_srv.h
native/src/models/glimmer/compact.cuh
native/src/models/glimmer/config.h
native/src/models/glimmer/dgg_file.h
native/src/models/glimmer/dgg_load.cuh
native/src/models/glimmer/dgg_sha.cpp
native/src/models/glimmer/dispatch.cuh
native/src/models/glimmer/drafter.cuh
native/src/models/glimmer/drafter_basis.cpp
native/src/models/glimmer/drafter_basis.h
native/src/models/glimmer/drafter_basis.inc
native/src/models/glimmer/drafter_tree.h
native/src/models/glimmer/engine.cu
native/src/models/glimmer/engine.h
native/src/models/glimmer/exchange_cards.h
native/src/models/glimmer/exchange_order.h
native/src/models/glimmer/exchange_team.h
native/src/models/glimmer/format.h
native/src/models/glimmer/full_draft_books.h
native/src/models/glimmer/full_draft_load.cuh
native/src/models/glimmer/kernels/attention.cuh
native/src/models/glimmer/kernels/attention_moves.cuh
native/src/models/glimmer/kernels/attention_zero.cuh
native/src/models/glimmer/kernels/drafter.cuh
native/src/models/glimmer/kernels/drafter_head.cuh
native/src/models/glimmer/kernels/drafter_pick.cuh
native/src/models/glimmer/kernels/exchange.cuh
native/src/models/glimmer/kernels/exchange_link.cuh
native/src/models/glimmer/kernels/format.cuh
native/src/models/glimmer/kernels/gsq.cu
native/src/models/glimmer/kernels/gsq.h
native/src/models/glimmer/kernels/gsq_LICENSE.txt
native/src/models/glimmer/kernels/gsq_grids.cuh
native/src/models/glimmer/kernels/gsq_pack.cuh
native/src/models/glimmer/kernels/gsq_tile.cuh
native/src/models/glimmer/kernels/load_pack.cuh
native/src/models/glimmer/kernels/load_w2.cuh
native/src/models/glimmer/kernels/prefill_chunk.cuh
native/src/models/glimmer/kernels/prefill_products.cuh
native/src/models/glimmer/kernels/prefill_w2.cuh
native/src/models/glimmer/kernels/sample.cuh
native/src/models/glimmer/kernels/sample_cards.cuh
native/src/models/glimmer/kernels/step_clocks.cuh
native/src/models/glimmer/kernels/step_early.cuh
native/src/models/glimmer/kernels/step_half.cuh
native/src/models/glimmer/kernels/step_norm.cuh
native/src/models/glimmer/kernels/step_products.cuh
native/src/models/glimmer/kernels/step_quant.cuh
native/src/models/glimmer/kernels/step_round.cuh
native/src/models/glimmer/kernels/step_rows.cuh
native/src/models/glimmer/kernels/step_stream.cuh
native/src/models/glimmer/kernels/step_travel.cuh
native/src/models/glimmer/kv_copies.h
native/src/models/glimmer/kv_fronts.cuh
native/src/models/glimmer/kv_pool.h
native/src/models/glimmer/load.cuh
native/src/models/glimmer/load_gguf.h
native/src/models/glimmer/load_gsq.cuh
native/src/models/glimmer/load_w2.cuh
native/src/models/glimmer/main.cpp
native/src/models/glimmer/main_together.h
native/src/models/glimmer/memory_guard.cuh
native/src/models/glimmer/memory_slab.h
native/src/models/glimmer/prefill_ranges.cuh
native/src/models/glimmer/sample_rule.h
native/src/models/glimmer/state.cuh
native/src/models/glimmer/step.cuh
native/src/models/glimmer/step_gsq.cuh
native/src/models/glimmer/step_plan.h
native/src/models/glimmer/step_round.cu
native/src/models/glimmer/step_round.h
native/src/models/glimmer/vision.cu
native/src/models/glimmer/vision.h
native/src/models/glimmer/vision_cache.h
native/src/models/glimmer/vision_kernels.cuh
native/src/models/glimmer/vision_layout.h
native/src/models/glimmer/vision_resize.h
native/src/models/glimmer/vision_video.cuh
native/src/models/glimmer/vision_work.cuh
native/tests/draft_unit.cpp
native/tests/glimmer_gguf_unit.cpp
native/tools/glimmer/gsq_product.cpp
native/upstream.json
""".split())

QE_NOTICE = "3c448d270a90b040745dcc8021bed31e9f73a0eff9f644caa88ad8af4a80d629"
GSQ_NOTICE = "6c5d5eec104f91b58c81f39ba3abfb9f5708f436d65703ad78b779c61e379db1"
PINS = {
    "licenses/ggml.txt": "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d",
    "THIRD_PARTY.md": "905cee266a4c7e32e9b37c5ffe30e608770519856dbba234f1c8f29678d54ae5",
    "licenses/Sushi.txt": "4372eb850b22f909ab491777efec032e12ec53c4787a1401aba697b9b6796556",
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "licenses/QEngine.txt": QE_NOTICE,
    "licenses/Strata-ggml.txt": GSQ_NOTICE,
    "native/LICENSE.QEngine": QE_NOTICE,
    "native/src/models/glimmer/kernels/gsq_LICENSE.txt": GSQ_NOTICE,
    "native/ORIGINS.md": "be83ebead349a2280253d88ba252bb13094fd149ddf87a23ad5d12c62e92b693",
    "native/upstream.json": "202cbab582e8e78698830b82c6969c90b6fec54b4c2bb079e624ed7f8d013f0b",
    # Upstream QEngine includes this textual screening basis in the source.
    "native/src/models/glimmer/drafter_basis.inc": "f80fa047338eb49087112aa3456f8b60af1037a3896e452202691847f857acbf",
}
MAX_FILE = 4 * 1024 * 1024
MAX_ARCHIVE = 16 * 1024 * 1024
EXTENSIONS = {".md", ".txt", ".py", ".json", ".cpp", ".h", ".cu", ".cuh", ".yml", ".yaml", ".toml"}
SPECIAL = {"LICENSE", ".gitignore", ".gitattributes", "native/LICENSE.QEngine",
           "native/src/models/glimmer/drafter_basis.inc"}
RESERVED = re.compile(r"(?i)^(?:aux|prn|con|nul|lpt[0-9]|com[0-9])(?:\.|$)")
BLOCKED = {"__pycache__", "build", "target", "out", "venv", "node_modules", "dist", "cache", "tmp"}
PRIVATE = re.compile(
    r"(?i)(?:\b[a-z]:[\\/]+|/(?:home|users|root|mnt)/[^/\s]+/|/private/var/" r"folders/|"
    r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|hf_|sk-)[\w-]{20,}|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|https?://[^/\s@]+@|"
    r"\bBearer\s+[\w./+-]{20,}|"
    r"""\b(?:api[_-]?key|password|client[_-]?secret|access[_-]?token)\b["']?\s*[:=]\s*["'][^"'\r\n]{8,}["'])"""
)


def digest(data):
    return sha256(data).hexdigest()


def checked_paths():
    names = FILES + NATIVE_FILES + EXTRA_FILES
    seen = {"sha256sums"}
    for name in names:
        parts = name.split("/")
        if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name) or name.casefold() in seen
                or any(not part or part.endswith(".") or RESERVED.match(part)
                       or part.casefold() in BLOCKED or
                       (part.startswith(".") and name not in SPECIAL and part != ".github")
                       for part in parts)
                or (name not in SPECIAL and PurePosixPath(name).suffix not in EXTENSIONS)
                or (name.startswith("licenses/") and name not in PINS)):
            raise ValueError(f"Unsafe or unreviewed source path: {name!r}")
        seen.add(name.casefold())
    required = set(PINS) | {"README.md", "THIRD_PARTY.md", "docs/RESULTS.md"}
    if missing := required.difference(names):
        raise ValueError(f"Missing required source paths: {sorted(missing)}")
    return sorted(names)


def inspect_text(name, raw):
    if not raw or len(raw) > MAX_FILE:
        raise ValueError(f"Empty or oversized source: {name}")
    if name in PINS:
        if digest(raw) != PINS[name]:
            raise ValueError(f"Pinned content changed: {name}")
        if name == "native/src/models/glimmer/drafter_basis.inc":
            return  # Pinned upstream base64 literal, checked by exact digest.
    text = raw.decode("utf-8")
    if name in {"ze/native.py", "native/src/compat/win/qe_posix_win.cpp"}:
        # These files probe the default system-wide CUDA and NVML locations.
        text = re.sub(r"(?i)\bc:[\\/]+Program Files[\\/]+NVIDIA ", "", text)
    if ("\r" in text or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text)
            or PRIVATE.search(text) or raw.startswith((b"MZ", b"GGUF", b"PK\x03\x04"))):
        raise ValueError(f"Review non-source or private content: {name}")
    if name == "THIRD_PARTY.md":
        for term in ("QEngine", "Strata", "ggml", "Apache-2.0", "MIT"):
            if term.casefold() not in text.casefold():
                raise ValueError(f"Missing attribution in {name}: {term}")


def source_file(root, name):
    path = root
    for part in name.split("/"):
        path = path / part
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                (getattr(info, "st_file_attributes", 0) or 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Linked path: {name}")
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE or info.st_nlink != 1:
        raise ValueError(f"Unexpected source type, link count or size: {name}")
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    inspect_text(name, raw)
    return raw


def checksums(files):
    return "".join(f"{digest(files[p])}  {p}\n" for p in sorted(files)).encode("ascii")


def collect(root=ROOT):
    files = {path: source_file(root, path) for path in checked_paths()}
    files["SHA256SUMS"] = checksums(files)
    return files


def archive(files):
    # Stored entries avoid compressor version differences and decompression bombs.
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED, allowZip64=False) as z:
        for name, raw in sorted(files.items()):
            info = ZipInfo(f"{RELEASE}/{name}", (2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            z.writestr(info, raw)
    return buf.getvalue()


def verify(data, expected=None):
    """Validate the archive against this tool's inventory without extraction."""
    keys = sorted(checked_paths() + ["SHA256SUMS"])
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Oversized archive")
    files = {}
    with ZipFile(BytesIO(data)) as z:
        if z.namelist() != [f"{RELEASE}/{k}" for k in keys]:
            raise ValueError("Missing, duplicate, reordered or unreviewed ZIP entries")
        total = 0
        for name, info in zip(keys, z.infolist()):
            total += info.file_size
            if (info.compress_type != ZIP_STORED or info.file_size != info.compress_size
                    or info.file_size > MAX_FILE or total > MAX_ARCHIVE or
                    (info.external_attr >> 16) != (stat.S_IFREG | 0o644) or info.flag_bits):
                raise ValueError(f"Invalid ZIP member: {name}")
            raw = z.read(info)
            if name != "SHA256SUMS":
                inspect_text(name, raw)
            files[name] = raw
    sums = files.pop("SHA256SUMS")
    if sums != checksums(files):
        raise ValueError("Manifest mismatch")
    files["SHA256SUMS"] = sums
    if expected is not None and files != expected:
        raise ValueError("Source and archive differ")
    if archive(files) != data:
        raise ValueError("Archive is not canonical")
    return len(keys)


def verify_release(target):
    if target.name != RELEASE + ".zip" or target.stat().st_size > MAX_ARCHIVE:
        raise ValueError("Unexpected archive name or size")
    data = target.read_bytes()
    checksum = target.with_suffix(".zip.sha256")
    if checksum.stat().st_size > 512 or checksum.read_bytes() != checksums({target.name: data}):
        raise ValueError("External SHA-256 mismatch")
    return verify(data)


def build(out=None, root=ROOT):
    files = collect(root)
    data = archive(files)
    count = verify(data, files)
    if archive(collect(root)) != data:
        raise ValueError("Inputs or archive changed during reproduction")
    name = RELEASE + ".zip"
    if out is not None:
        out.mkdir(parents=True, exist_ok=False)
        target = out / name
        with target.open("xb") as f:
            f.write(data)
        with target.with_suffix(".zip.sha256").open("xb") as f:
            f.write(checksums({name: data}))
        verify_release(target)
    return count, len(data), digest(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("out", type=Path, nargs="?", help="New directory for ZIP and .sha256")
    group.add_argument("--verify", type=Path, metavar="ZIP", help="Check a ZIP and its .sha256")
    args = parser.parse_args()
    try:
        if args.verify:
            print(f"{verify_release(args.verify)} files verified")
        else:
            count, size, sha = build(args.out)
            print(f"{count} files, {size} bytes, SHA-256 {sha}  {RELEASE}.zip")
    except (BadZipFile, OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
