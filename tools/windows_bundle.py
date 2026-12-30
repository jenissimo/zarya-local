# SPDX-License-Identifier: Apache-2.0
"""Build the portable Windows x64 Blood client from the Git index and pinned local archives."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import zipfile

import check_sources

ROOT = Path(__file__).resolve().parents[1]
# https://www.python.org/downloads/release/python-31411/ (Windows embeddable, x86-64)
PYTHON_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
APP = {
    "zarya.py", "tools/onboard.py", "tools/model_cache.py", "tools/models.json",
    "core/get-git.ps1", "core/native/README.md", "README.md", "README.ru.md", "THIRD_PARTY.md", "SECURITY.md",
    "LICENSE", "engine/LICENSE", "engine/README.md", "engine/THIRD_PARTY.md",
    "engine/native/LICENSE.QEngine", "engine/native/ORIGINS.md",
    "engine/native/src/models/glimmer/kernels/gsq_LICENSE.txt",
}


def build(src, work, compiler, lua_source):
    """Build both EXEs offline from reviewed sources, including static LuaJIT."""
    from blood_chat import check_imports
    from native_setup import build_client
    env = dict(os.environ, BLOOD_TOOLCHAIN="local")
    launcher = work / "Zarya.exe"
    client = work / "client"

    def run(args, cwd=src):
        subprocess.run(args, cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL)

    run([compiler, "build", "main", "--release", "--lto", "off", "-o", launcher,
         "--offline"], src / "tools/launcher")
    check_imports(launcher)
    build_client(src, compiler, lua_source, client)
    run([client / "zarya.exe", "--version"])


def binary(path):
    data = path.read_bytes()
    for decoded in (data.decode("latin1"), data.decode("utf-16-le", errors="ignore")):
        # Match the fixed Docker guest path exception in check_sources.source.
        decoded = decoded.replace("/home/" + "me/.zarya", "")
        if (check_sources.PRIVATE.search(decoded) or str(ROOT).lower() in decoded.lower()
                or str(Path.home()).lower() in decoded.lower()):
            raise ValueError(f"Refusing to bundle local paths or private data in {path.name}")
    return data


def package(work, sources, runtime):
    # Select resources from the inventory, never glob an installation or the build output.
    marker = (work / "client/native-blood.txt").read_bytes()
    if marker != b"zarya-blood-v1\n":
        raise ValueError("Expected the standalone Blood project client")
    entries = {"app/out/zarya/native-blood.txt": marker,
               "Zarya.exe": binary(work/"Zarya.exe"),
               "app/out/zarya/zarya.exe": binary(work/"client/zarya.exe"),
               "START.md": sources["docs/WINDOWS.md"]}
    for name in APP:
        entries["app/"+name] = sources[name]
    for name, data in sources.items():
        if name.startswith(("engine/ze/", "engine/docs/", "engine/licenses/", "LICENSES/", "docs/")) \
                or (name.startswith("reader/vendor/") and name.endswith("/LICENSE")):
            entries["app/"+name] = data
    with zipfile.ZipFile(io.BytesIO(runtime)) as python:
        for name in python.namelist():
            entries["runtime/"+name] = python.read(name)
        # The Blood Windows toolchain links the dynamic VC runtime. Use
        # the exact x64 libraries shipped in the pinned CPython archive.
        for name in ("vcruntime140.dll", "vcruntime140_1.dll"):
            data = python.read(name)
            entries[name] = data
            entries["app/out/zarya/"+name] = data
    path = work/"Zarya.zip"
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(entries.items()):
            archive.writestr(name, data)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runtime", type=Path, required=True, help="python-3.14.11-embed-amd64.zip")
    parser.add_argument("--output", type=Path, default=ROOT/"out/Zarya-windows-x64.zip")
    parser.add_argument("--compiler", type=Path, required=True, help="Windows x64 Blood compiler")
    parser.add_argument("--luajit-source", type=Path, required=True, help="Pinned luajit-src .crate source archive")
    parser.add_argument("--offline", action="store_true", help="Accepted for compatibility. Builds are always offline.")
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        parser.error("Build on Windows x64 with the MSVC toolchain")
    compiler = args.compiler.resolve(strict=True)
    lua_source = args.luajit_source.resolve(strict=True)
    output = args.output.resolve()
    if output.exists() or output.suffix.lower() != ".zip":
        parser.error("Specify a new ZIP filename")
    runtime = args.runtime.read_bytes()
    if hashlib.sha256(runtime).hexdigest() != PYTHON_SHA256:
        parser.error("Wrong runtime SHA-256. Expected the CPython 3.14.11 Windows x64 embeddable ZIP.")
    check_sources.check()
    sources = {name: check_sources.source(ROOT, name)
               for name in (ROOT/check_sources.MANIFEST).read_text("ascii").splitlines()}
    check_sources.check_index(ROOT, sources)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="zarya-build-") as folder:
        work = Path(folder)
        src = work/"source"
        for name, content in sources.items():
            path = src/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        build(src, work, compiler, lua_source)
        archive = package(work, sources, runtime)
        archive.rename(output)
    print(f"{hashlib.sha256(output.read_bytes()).hexdigest()}  {output.name}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
