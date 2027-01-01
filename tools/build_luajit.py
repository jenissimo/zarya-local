# SPDX-License-Identifier: Apache-2.0
"""Build a static x64 LuaJIT archive from the pinned, locally supplied crate.

Run in an x64 Visual Studio Native Tools prompt, with the Windows SDK installed:
    python -B tools/build_luajit.py --source luajit-src.crate --output out/luajit.lib
No package manager, network access or Rust toolchain is used.
"""
import argparse
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile


CRATE = "luajit-src-210.5.12+a4f56a4"
SHA256 = "b3a8e7962a5368d5f264d045a5a255e90f9aa3fc1941ae15a8d2940d42cac671"
MAX_CRATE = 16 * 1024 * 1024
MAX_TREE = 32 * 1024 * 1024
MAX_ENTRIES = 2048
SYMBOLS = ("luaL_newstate", "luaL_openlibs", "lua_close", "luaL_loadbufferx",
           "lua_pushlstring", "lua_pushnumber", "lua_pcall", "lua_tolstring",
           "lua_tonumber", "lua_type", "lua_pushvalue", "lua_settop")


def input_bytes(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_CRATE + 1)
    if len(data) > MAX_CRATE:
        raise ValueError("Source archive exceeds the size limit.")
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Source SHA-256 does not match the pinned LuaJIT crate.")
    return data


def extract(data, destination):
    # Do not use extractall: archive links, Windows aliases and path traversal
    # must never write outside our new temporary directory.
    prefix = CRATE + "/luajit2/"
    seen = set()
    count = size = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            if not member.name.startswith(prefix):
                continue
            relative = member.name[len(prefix):]
            path = PurePosixPath(relative)
            parts = relative.split("/")
            if (not relative or path.is_absolute() or "\\" in relative or
                    any(not p or p in (".", "..") or ":" in p or
                        p.endswith((".", " ")) for p in parts)):
                raise ValueError("Unsafe path in LuaJIT source archive.")
            # A Windows device name is reserved even with an extension.
            for part in parts:
                stem = part.split(".", 1)[0].upper()
                if stem in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9]", stem):
                    raise ValueError("Reserved path in LuaJIT source archive.")
            key = relative.casefold()
            if key in seen:
                raise ValueError("Duplicate path in LuaJIT source archive.")
            seen.add(key)
            count += 1
            size += member.size
            if count > MAX_ENTRIES or size > MAX_TREE or member.size < 0:
                raise ValueError("LuaJIT source archive exceeds the extraction limits.")
            target = destination.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("Cannot read a LuaJIT source file.")
                with stream, target.open("xb") as out:
                    shutil.copyfileobj(stream, out, length=65536)
            else:
                raise ValueError("Links and special files are not allowed in LuaJIT sources.")
    for name in (".relver", "src/msvcbuild.bat", "src/host/minilua.c", "dynasm/dynasm.lua"):
        if not (destination / name).is_file():
            raise ValueError(f"Missing required LuaJIT source: {name}")


def command(args, cwd, env, description):
    result = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=600, check=False)
    output = result.stdout.decode("utf-8", errors="replace")
    if result.returncode:
        raise ValueError(f"{description} failed (exit {result.returncode}):\n{output[-4000:]}")
    return output


def environment():
    if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise ValueError("This builder requires native Windows x64.")
    if (os.environ.get("VSCMD_ARG_TGT_ARCH", "").lower() != "x64" or
            os.environ.get("VSCMD_ARG_HOST_ARCH", "").lower() != "x64"):
        raise ValueError("Use the x64 Native Tools Command Prompt for Visual Studio.")
    env = os.environ.copy()
    # Prevent inherited compiler/linker switches from altering this build.
    for name in ("CL", "_CL_", "LINK", "_LINK_"):
        env.pop(name, None)
    for name in ("cl.exe", "link.exe", "lib.exe", "mt.exe", "dumpbin.exe"):
        if not shutil.which(name, path=env.get("PATH")):
            raise ValueError(f"Missing {name}; install MSVC x64 tools and the Windows SDK.")
    root = env.get("SYSTEMROOT")
    if not root or not (Path(root) / "System32" / "cmd.exe").is_file():
        raise ValueError("Cannot locate Windows System32 cmd.exe.")
    return env, str(Path(root) / "System32" / "cmd.exe")


def verify(archive, cwd, env):
    if not archive.is_file() or archive.stat().st_size < 1024:
        raise ValueError("LuaJIT did not produce a static library.")
    with archive.open("rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise ValueError("LuaJIT output is not a COFF archive.")
    dumpbin = shutil.which("dumpbin.exe", path=env.get("PATH"))
    headers = command([dumpbin, "/headers", str(archive)], cwd, env, "Archive header check")
    machines = re.findall(r"(?im)^\s*[0-9a-f]+\s+machine\s+\(([^)]+)\)", headers)
    if not machines or any(machine.lower() not in ("x64", "amd64") for machine in machines):
        raise ValueError("LuaJIT archive is not exclusively x64 COFF.")
    symbols = command([dumpbin, "/linkermember:1", str(archive)], cwd, env, "Archive symbol check")
    missing = [name for name in SYMBOLS if not re.search(r"(?m)\b" + re.escape(name) + r"\b", symbols)]
    if missing or re.search(r"(?i)__imp_(?:lua|luaL_)", symbols):
        raise ValueError("Archive is missing required static LuaJIT symbols: " + ", ".join(missing))


def build(source, output):
    if output.suffix.lower() != ".lib":
        raise ValueError("Output must have a .lib extension.")
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new output path; existing files are never overwritten.")
    data = input_bytes(source)
    env, cmd = environment()
    with tempfile.TemporaryDirectory(prefix="zarya-luajit-") as temp:
        tree = Path(temp) / "luajit2"
        extract(data, tree)
        src = tree / "src"
        # The command is fixed. Neither the source nor output name is inserted
        # into cmd.exe text; cwd is passed separately to CreateProcess.
        log = command([cmd, "/d", "/c", "msvcbuild.bat", "static"], src, env, "LuaJIT build")
        if "Successfully built LuaJIT for Windows/x64" not in log:
            raise ValueError("LuaJIT build did not report successful x64 static completion:\n" + log[-4000:])
        archive = src / "lua51.lib"
        verify(archive, src, env)
        output.parent.mkdir(parents=True, exist_ok=True)
        # Stage on the output volume. Windows rename fails if the destination
        # already exists, including one created while compilation was running.
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".luajit-") as staging:
            ready = Path(staging) / "lua51.lib"
            shutil.copyfile(archive, ready)
            ready.rename(output)
    print(f"Built static x64 LuaJIT: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Pinned local luajit-src .crate file")
    parser.add_argument("--output", type=Path, required=True, help="New output .lib path")
    args = parser.parse_args()
    try:
        build(args.source, args.output)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        print(f"build_luajit: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
