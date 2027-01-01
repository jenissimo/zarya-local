"""Check the reviewed source inventory, optionally against the Git index.

Never walk untracked directories or read local caches. The list and this
checker are part of the release review, not a signature on their own.
"""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "SOURCE_FILES.txt"
PINS = {
    "LICENSES/LuaJIT-COPYRIGHT.txt": "5b79fb4754728487cf43d55b213bb68369912484f2dd7ab68380435e994bce39",
    "LICENSES/Blood-Unicode-3.0.txt": "e7a93b009565cfce55919a381437ac4db883e9da2126fa28b91d12732bc53d96",
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "LICENSES/Blood-MIT.txt": "b1fe69afe2f6fe0884efc8936dab69bbdf3a319b3828a965ee1304fbd6a60021",
    "LICENSES/Pi-MIT.txt": "0567286d50b2c4b4afae9b98caa0824e38e68ea3bb9382782232e0af372cd1ef",
    "reader/vendor/pele/LICENSE": "311bccc30de6f7b9cbfb64232bb0c911ccb2191abe316550813ae25b2c7925b9",
    "reader/vendor/pele/ascii.js": "e7bc54b0ffb2ae9307cd0f85104df185387d8f9f25ec79a13d46c3dcb26d595b",
    "reader/vendor/pele/ascii.js.lzma": "e46c0cd5b6f900fbd98a8ec165d444f1e7a3c9b107b2cb2b4b54fff31f5bbec4",
    "reader/vendor/pulldown-cmark/LICENSE": "c4f10f55904bdb9f27d3fbf94c354926d6cfe8b982276e556238c258941b243b",
    "reader/vendor/quickjs/LICENSE": "07e8a53d1b7aefcf0be97aa31e69ad341cbdd6bb4db3c980bb3eb86acaf2adb0",
}
REQUIRED = set(PINS) | {
    MANIFEST, "THIRD_PARTY.md", "SECURITY.md",
    "engine/THIRD_PARTY.md", "engine/LICENSE", "engine/native/ORIGINS.md",
    "engine/licenses/QEngine.txt", "engine/licenses/Strata-ggml.txt", "engine/licenses/ggml.txt",
    "tools/models.json", "engine/ze/models.json", "zarya.py", "tools/build_luajit.py",
    "tools/launcher/main.blood", "core/native/main.blood", "core/standalone/main.blood",
    "core/posix/main.blood", "core/posix/files.c", "core/posix/guide.blood", "core/posix/session_store.c",
    "core/posix/interrupt.blood", "core/posix/interrupt.c", "core/posix/input.blood",
    "core/posix/reader_tty.blood", "core/posix/reader_tty.c", "core/native/reader_view.blood",
    "core/native/reader_project.blood", "core/native/reader_cli.blood",
    "core/posix/build.blood", "core/posix/build.c", "core/posix/build_cgroup.h", "core/posix/build_seccomp.h",
    "core/posix/filter.blood", "core/posix/filter.c", "core/posix/sandbox_linux.c",
    "core/posix/sandbox_linux.h", "core/posix/supervise_linux.c", "core/posix/supervise_linux.h",
    "core/native/image_attach.blood", "core/native/image_paste.blood", "core/native/clipboard_win.c",
    "tools/posix_setup.py", "core/posix/profiles.blood", "core/native/plugin.blood",
    "core/native/plugin_vm.c", "core/native/plugin.lua",
    "core/posix/create.blood", "core/posix/replace.blood", "core/posix/project_publish.c",
    "core/posix/session.blood", "core/native/replay_rows.blood", "reader/blood/reader_blocks.blood",
}
SUFFIXES = set(".md .txt .lua .py .rs .blood .toml .lock .h .c .cpp .cu .cuh .inc .css .html .js "
               ".mmd .cmd .ps1 .json .sha256 .yml .yaml .QEngine".split())
DOTFILES = {".gitignore", ".gitattributes"}
LOCAL = {"target", "build", "cache", "out", "dist", "venv", "__pycache__", "node_modules"}
PRIVATE = re.compile(
    r"(?i)\b[a-z]:[\\/]+(?:users|projects|models)[\\/]+|/(?:home|users)/[^/\s]+/"
    r"|-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|hf_|sk-)[\w-]{20,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|https?://[^/\s@]+:[^/\s@]+@"
)


def review_path(name):
    parts = name.split("/")
    if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name)
            or any(not p or p.endswith(".") or p.lower() in LOCAL or
                   (p.startswith(".") and p not in DOTFILES | {".github"}
                    and name != "core/.cargo/config.toml") or
                   re.match(r"(?i)^(?:aux|prn|con|nul|lpt\d|com\d)(?:\.|$)", p)
                   for p in parts)
            or (name != "core/shader/zarya.hlsl" and name not in PINS and parts[-1] not in DOTFILES | {"LICENSE"}
                and PurePosixPath(name).suffix not in SUFFIXES)):
        raise ValueError(f"Unexpected source path {name!r}")


def source(root, name):
    review_path(name)
    path = root
    for part in name.split("/"):
        path /= part
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Linked source {name}")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
        raise ValueError(f"Unexpected source type or size {name}")
    data = path.read_bytes()
    if not name.endswith((".png", ".lzma")):
        if name != "reader/vendor/pele/ascii.js":
            data = data.replace(b"\r\n", b"\n")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"Unexpected binary file {name}") from None
        # Exact negative test cases and the fixed Docker guest mount.
        exceptions = {
            "core/src/main.rs": "http://user:secret@host:80",
            "core/src/protection.rs": "/home/me/.zarya",
            "core/test/guard.lua": "/Users/test/",
            "tools/test_model_cache.py": "http://user:pw@proxy.invalid",
        }
        for fixture, value in exceptions.items():
            if name in (fixture, "tools/check_sources.py"):
                text = text.replace(value, "")
        if "\0" in text or PRIVATE.search(text) or data.startswith((b"MZ", b"GGUF", b"PK\x03\x04")):
            raise ValueError(f"Review binary or private content in {name}")
    if name in PINS and hashlib.sha256(data).hexdigest() != PINS[name]:
        raise ValueError(f"Pinned asset or license changed {name}")
    return data


def check_index(root, files):
    listing = subprocess.check_output(
        ["git", "--no-optional-locks", "ls-files", "--stage", "-z"], cwd=root)
    index = {}
    for row in listing.decode("utf-8").split("\0"):
        if not row:
            continue
        meta, name = row.split("\t", 1)
        mode, oid, stage = meta.split()
        if mode not in {"100644", "100755"} or stage != "0":
            raise ValueError(f"Unexpected Git entry {name}")
        index[name] = oid
    if mismatch := set(files) ^ set(index):
        raise ValueError(f"Git index and inventory differ at {sorted(mismatch)}")
    for name, data in files.items():
        oid = index[name]
        hashed = hashlib.new("sha256" if len(oid) == 64 else "sha1", usedforsecurity=False)
        hashed.update(b"blob %d\0" % len(data))
        hashed.update(data)
        if hashed.hexdigest() != oid:
            raise ValueError(f"Staged content differs from reviewed source {name}")


# These paths require the legacy Rust session archive or Cargo even though
# their file extensions are shared with the standalone build.
REFERENCE_ONLY = {"tools/blood_client.py", "tools/project.py", "tools/test_reference.py",
                  "core/blood/reference.md"}


def rust_input(name):
    path = PurePosixPath(name.casefold())
    return (path.as_posix() in REFERENCE_ONLY or path.parts[:2] in {("core", "client"), ("core", "host")}
            or path.suffix in {".rs", ".rlib", ".rmeta"} or ".cargo" in path.parts
            or path.name in {"cargo.lock", "cargo.toml", "rust-toolchain", "rust-toolchain.toml"})


def blood_sources(files):
    """Filter only after the *whole* input inventory has passed review."""
    selected = {name: data for name, data in files.items() if not rust_input(name)}
    selected[MANIFEST] = ("\n".join(sorted(selected)) + "\n").encode("ascii")
    return selected


def write_sources(destination, files):
    destination.mkdir(parents=True, exist_ok=False)
    for name, content in files.items():
        review_path(name)
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)


def reviewed_sources(root=ROOT, *, index=False):
    names = source(root, MANIFEST).decode("ascii").splitlines()
    if names != sorted(names) or len(set(n.casefold() for n in names)) != len(names):
        raise ValueError("Sort the inventory and remove duplicate or case-colliding paths")
    if legacy := [name for name in names if rust_input(name)]:
        raise ValueError(f"Legacy Rust inputs belong in the reference tree: {legacy}")
    if missing := REQUIRED.difference(names):
        raise ValueError(f"Required sources missing {sorted(missing)}")
    files = {name: source(root, name) for name in names}
    if files["tools/models.json"] != files["engine/ze/models.json"]:
        raise ValueError("Client and engine model pins differ")
    if files["LICENSE"] != files["engine/LICENSE"]:
        raise ValueError("Client and engine license files differ")
    if index:
        check_index(root, files)
    return files


def check(root=ROOT, *, index=False):
    return len(reviewed_sources(root, index=index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", action="store_true", help="Check staged files and contents too")
    parser.add_argument("--export-blood", type=Path, metavar="NEW_DIRECTORY",
                        help="Export reviewed build inputs without the Rust and Cargo sources")
    args = parser.parse_args()
    try:
        files = reviewed_sources(index=args.index)
        print(f"{len(files)} reviewed source files checked")
        if args.export_blood:
            selected = blood_sources(files)
            write_sources(args.export_blood, selected)
            print(f"Exported {len(selected)} Blood build inputs to {args.export_blood}")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
