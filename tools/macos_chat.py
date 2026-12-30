# SPDX-License-Identifier: Apache-2.0
"""Build an offline standalone chat or project client on macOS 15+ Apple Silicon.

python3 -B tools/macos_chat.py --source luajit-src.crate --objects macos-objects --output /new/zarya-chat
The pinned source and Blood objects must already be available locally.
"""
import argparse
from pathlib import Path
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
    return posix_chat.verify_macos_archive(path, cwd, env, command)


def build(source, objects, output, project=False):
    posix_chat.new_path(output)
    posix_chat.macos_platform()
    parts = objects_for(objects, project)
    data = pinned.input_bytes(source)
    with tempfile.TemporaryDirectory(prefix='zarya-macos-chat-') as temp:
        root = Path(temp)
        env = posix_chat.macos_environment(root, command)
        tree = root / 'luajit2'
        pinned.extract(data, tree)
        src = tree / 'src'
        command(['/usr/bin/make', '-f', 'Makefile', 'BUILDMODE=static', 'CC=/usr/bin/clang',
                 'libluajit.a'], src, env, 'LuaJIT static build')
        archive = src / 'libluajit.a'
        verify_archive(archive, root, env)
        posix_chat.finish_macos(parts, archive, output, project, root, env, command)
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
