# SPDX-License-Identifier: Apache-2.0
"""Build an offline standalone chat or project client on macOS 15+ Apple Silicon.

python3 -B tools/macos_chat.py --source luajit-src.crate --objects macos-objects --output /new/zarya-chat
The pinned source and Blood objects must already be available locally.
"""
import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile

import build_luajit as pinned
import posix_chat


def command(args, cwd, env, description):
    return pinned.command([str(x) for x in args], cwd, env, description)


def objects_for(directory, project=False):
    return posix_chat.objects_for(directory, 'macos-arm64', project)


def verify_archive(path, cwd, env):
    # Parse each ar member directly, including Darwin's #1/<n> names. This
    # checks every object, not merely the architecture of the first member.
    with path.open('rb') as stream:
        data = stream.read(64 * 1024 * 1024 + 1)
    if len(data) < 1024 or len(data) > 64 * 1024 * 1024 or not data.startswith(b'!<arch>\n'):
        raise ValueError('Invalid static LuaJIT archive.')
    offset, count = 8, 0
    while offset < len(data):
        if offset + 60 > len(data):
            raise ValueError('Truncated archive header.')
        head = data[offset:offset + 60]
        if head[58:60] != b'`\n':
            raise ValueError('Invalid archive header.')
        try:
            size = int(head[48:58].decode('ascii').strip())
            name = head[:16].decode('ascii').strip()
        except (ValueError, UnicodeDecodeError):
            raise ValueError('Invalid archive member.') from None
        start, end = offset + 60, offset + 60 + size
        if size < 0 or end > len(data):
            raise ValueError('Truncated archive member.')
        if name.startswith('#1/'):
            try: length = int(name[3:])
            except ValueError: raise ValueError('Invalid archive member name.') from None
            if length < 1 or length > size: raise ValueError('Invalid archive member name.')
            name = data[start:start + length].rstrip(b'\0').decode('ascii', errors='strict')
            start += length
        if not (name.startswith('__.SYMDEF') or name in ('/', '//', '/SYM64/')):
            if (end - start < 32 or struct.unpack_from('<II', data, start) != (0xfeedfacf, 0x100000c)
                    or struct.unpack_from('<I', data, start + 12)[0] != 1):
                raise ValueError('LuaJIT archive contains non-arm64 Mach-O objects.')
            count += 1
        offset = end + (size & 1)
    if offset != len(data) or not count:
        raise ValueError('Invalid or empty LuaJIT archive.')
    symbols = command(['/usr/bin/xcrun', 'nm', '-gU', path], cwd, env, 'LuaJIT symbol check')
    present = {line.split()[-1].removeprefix('_') for line in symbols.splitlines() if line.split()}
    missing = [name for name in pinned.SYMBOLS if name not in present]
    if missing:
        raise ValueError('LuaJIT archive missing symbols: ' + ', '.join(missing))


def build(source, objects, output, project=False):
    posix_chat.new_path(output)
    if sys.platform != 'darwin' or platform.machine().lower() != 'arm64':
        raise ValueError('This build requires native macOS Apple Silicon.')
    try: version = int(platform.mac_ver()[0].split('.')[0])
    except ValueError: version = 0
    if version < 15:
        raise ValueError('macOS 15 or newer is required.')
    parts = objects_for(objects, project)
    data = pinned.input_bytes(source)
    with tempfile.TemporaryDirectory(prefix='zarya-macos-chat-') as temp:
        root = Path(temp)
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': temp, 'LC_ALL': 'C',
               'TZ': 'UTC', 'MACOSX_DEPLOYMENT_TARGET': '15.0', 'SOURCE_DATE_EPOCH': '0'}
        sdk = command(['/usr/bin/xcrun', '--sdk', 'macosx', '--show-sdk-path'], root, env, 'macOS SDK lookup').strip()
        if not sdk or not Path(sdk).is_dir():
            raise ValueError('Cannot locate macOS SDK.')
        env['SDKROOT'] = sdk
        command(['/usr/bin/xcrun', '--find', 'clang'], root, env, 'Apple clang lookup')
        tree = root / 'luajit2'
        pinned.extract(data, tree)
        src = tree / 'src'
        command(['/usr/bin/make', '-f', 'Makefile', 'BUILDMODE=static', 'CC=/usr/bin/clang',
                 'libluajit.a'], src, env, 'LuaJIT static build')
        archive = src / 'libluajit.a'
        verify_archive(archive, root, env)
        project_sources = list(posix_chat.project_sources()) if project else []
        if project_sources:
            # files.c includes this checked source; it is not a separate
            # translation unit or a dependency of the private client.
            shutil.copyfile(project_sources[0].parent / 'project_publish.c', root / 'project_publish.c')
        for project_c in project_sources:
            staged = root / project_c.name
            shutil.copyfile(project_c, staged)
            project_obj = root / (project_c.stem + '.o')
            command(['/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64',
                     '-mmacosx-version-min=15.0', '-std=c11', '-O2', '-c', staged,
                     '-o', project_obj], root, env, 'Project source compile')
            posix_chat.validate_object(project_obj, 'macos-arm64')
            parts.append(project_obj)
        exe = root / 'zarya-chat'
        command(['/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64',
                 '-mmacosx-version-min=15.0', '-o', exe, *(p.resolve() for p in parts), archive,
                 '-lm'], root, env, 'Chat link')
        dependencies = command(['/usr/bin/xcrun', 'otool', '-L', exe], root, env, 'Dependency check')
        if not dependencies.strip().startswith(str(exe) + ':'):
            raise ValueError('Cannot verify executable dependencies.')
        if re.search(r'(?i)(?:^|[/\\])(?:lib)?lua(?:jit|5[.0-9]*)?[^/\s]*\.(?:dylib|so)', dependencies, re.M):
            raise ValueError('Executable depends on a dynamic Lua library.')
        command(['/usr/bin/codesign', '--force', '--sign', '-', exe], root, env, 'Ad hoc code signing')
        command(['/usr/bin/codesign', '--verify', '--strict', exe], root, env, 'Code signature check')
        command([exe, '--version'], root, env, 'Local version check')
        output.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
        identity = os.fstat(fd)
        try:
            with os.fdopen(fd, 'wb') as target, exe.open('rb') as source_file:
                shutil.copyfileobj(source_file, target)
                target.flush()
                os.fsync(target.fileno())
                os.fchmod(target.fileno(), 0o755)
        except BaseException:
            try:
                current = output.stat(follow_symlinks=False)
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino): output.unlink()
            except OSError: pass
            raise
    profile = 'project client' if project else 'private chat'
    print(f'Built macOS arm64 {profile}: {output}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--objects', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--project', action='store_true', help='Link the project tools')
    args = parser.parse_args()
    try:
        build(args.source, args.objects, args.output, project=args.project)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        print(f'macos_chat: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
