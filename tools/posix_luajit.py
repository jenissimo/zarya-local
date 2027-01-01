# SPDX-License-Identifier: Apache-2.0
"""Build a static native Linux LuaJIT archive from the pinned local source.

    python3 -B tools/posix_luajit.py --source /path/luajit-src.crate --output /new/libluajit.a

Builds offline in a temporary directory. No package manager or install step runs.
"""
import argparse
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile

import build_luajit as pinned


def command(args, cwd, env, what):
    result = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=600, check=False)
    text = result.stdout.decode('utf8', errors='replace')
    if result.returncode:
        raise ValueError(f'{what} failed (exit {result.returncode}):\n{text[-4000:]}')
    return text


def verify(archive, cwd, env, machine):
    if not archive.is_file() or archive.stat().st_size < 1024:
        raise ValueError('LuaJIT did not produce a static archive.')
    with archive.open('rb') as data:
        if data.read(8) != b'!<arch>\n':
            raise ValueError('LuaJIT output is not an archive.')
    members = command(['/usr/bin/ar', 't', str(archive)], cwd, env, 'Archive member check').splitlines()
    if not members or len(members) != len(set(members)):
        raise ValueError('Archive has no members or duplicate member names.')
    headers = command(['/usr/bin/readelf', '-h', str(archive)], cwd, env, 'ELF header check')
    classes = re.findall(r'^\s*Class:\s*(\S+)', headers, re.M)
    machines = re.findall(r'^\s*Machine:\s*(.*?)\s*$', headers, re.M)
    expected = 'Advanced Micro Devices X86-64' if machine == 'x86_64' else 'AArch64'
    if (len(classes) != len(members) or len(machines) != len(members) or
            any(c != 'ELF64' for c in classes) or any(m != expected for m in machines)):
        raise ValueError('Archive contains objects for a different architecture or format.')
    symbols = command(['/usr/bin/nm', '-g', '--defined-only', str(archive)], cwd, env, 'Archive symbol check')
    present = {line.split()[-1] for line in symbols.splitlines() if line.split()}
    missing = [name for name in pinned.SYMBOLS if name not in present]
    if missing:
        raise ValueError('Archive is missing required LuaJIT symbols: ' + ', '.join(missing))


def build(source, output):
    if sys.platform != 'linux' or platform.machine().lower() not in ('x86_64', 'aarch64'):
        raise ValueError('This builder requires native Linux x86_64 or aarch64.')
    machine = platform.machine().lower()
    if output.suffix != '.a':
        raise ValueError('Output must have a .a extension.')
    if output.exists() or output.is_symlink():
        raise ValueError('Choose a new output path; existing files are never overwritten.')
    data = pinned.input_bytes(source)
    for name in ('gcc', 'make', 'ar', 'nm', 'readelf'):
        if not Path('/usr/bin', name).is_file():
            raise ValueError(f'Missing /usr/bin/{name}; use an existing native C toolchain.')
    with tempfile.TemporaryDirectory(prefix='zarya-posix-luajit-') as temp:
        root = Path(temp)
        tree = root/'luajit2'
        pinned.extract(data, tree)
        env = {'PATH':'/usr/bin:/bin', 'HOME':temp, 'LC_ALL':'C', 'TZ':'UTC',
               'SOURCE_DATE_EPOCH':'0'}
        src = tree/'src'
        command(['/usr/bin/make', '-f', 'Makefile', 'BUILDMODE=static', 'CC=/usr/bin/gcc',
                 'libluajit.a'], src, env, 'LuaJIT static build')
        archive = src/'libluajit.a'
        verify(archive, src, env, machine)
        payload = archive.read_bytes()
        output.parent.mkdir(parents=True, exist_ok=True)
        # O_EXCL makes concurrent creation fail rather than replacing a file.
        # Remove only the same file we created if publishing fails.
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        identity = os.fstat(fd)
        try:
            with os.fdopen(fd, 'wb') as target:
                target.write(payload)
                target.flush()
                os.fsync(target.fileno())
        except BaseException:
            try:
                current = output.stat(follow_symlinks=False)
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    output.unlink()
            except OSError:
                pass
            raise
    print(f'Built static Linux {machine} LuaJIT: {output}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args.source, args.output)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        print(f'posix_luajit: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
