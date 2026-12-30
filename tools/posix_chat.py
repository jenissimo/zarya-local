# SPDX-License-Identifier: Apache-2.0
"""Compile the private or project client for Linux x64 or Apple Silicon without a target SDK.

The first step produces relocatable objects. Only Linux x64 linking is tested.
The inputs to the linker must come from a trusted local build.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import blood_chat
import posix_luajit


TARGETS = {
    'linux-x64': ('x86_64-unknown-linux-gnu', '-march=x86-64-v3'),
    'macos-arm64': ('arm64-apple-macosx15.0', '-mcpu=apple-m1'),
}


def validate_object(path, target):
    with path.open('rb') as stream:
        head = stream.read(64)
    if target == 'linux-x64' and len(head) == 64 and head[:6] == b'\x7fELF\x02\x01':
        if struct.unpack_from('<HH', head, 16) == (1, 62):
            return
    if target == 'macos-arm64' and len(head) >= 32:
        magic, cpu, _, kind = struct.unpack_from('<IIII', head)
        if (magic, cpu, kind) == (0xfeedfacf, 0x100000c, 1):
            return
    raise ValueError(f'Invalid {target} object: {path.name}')


def new_path(output):
    if output.exists() or output.is_symlink():
        raise ValueError('Choose a fresh output path.')


def emit(compiler, clang, target, output, project=False):
    new_path(output)
    if target not in TARGETS:
        raise ValueError('Unsupported target.')
    compiler, clang = compiler.resolve(strict=True), clang.resolve(strict=True)
    triple, cpu = TARGETS[target]
    with tempfile.TemporaryDirectory(prefix='zarya-objects-') as temp:
        root = Path(temp)
        stage = root
        if project:
            blood_chat.stage_regex(root)
            stage = root / 'project'
            stage.mkdir()
        blood_chat.stage_sources(stage, None, inspect=project)
        env = dict(os.environ, BLOOD_TOOLCHAIN='local', BLOOD_CC=str(clang))
        ir = root / 'ir'
        subprocess.run([compiler, 'build', 'main', '--offline', '--release', '--target', target,
                        '--emit', 'ir', '-o', ir], cwd=stage, check=True, env=env, stdin=subprocess.DEVNULL)
        shards = sorted(ir.glob('*.ll'))
        if not shards or len(shards) > 10000 or any(not re.fullmatch(r'\d{4}-[\w.-]+\.ll', p.name) for p in shards):
            raise ValueError('Unexpected Blood IR layout.')
        dest = root / 'objects'
        dest.mkdir()

        def compile_shard(item):
            index, shard = item
            obj = dest / f'{index:04d}.o'
            subprocess.run([clang, f'--target={triple}', cpu, '-O3', '-ffp-contract=off', '-fPIC',
                            '-Wno-override-module', '-c', shard, '-o', obj], cwd=root, check=True,
                           stdin=subprocess.DEVNULL)
            validate_object(obj, target)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(compile_shard, enumerate(shards)))
        metadata = {'target': target, 'count': len(shards)}
        if project:
            metadata['project'] = True
        (dest / 'metadata.json').write_text(json.dumps(metadata), encoding='ascii')
        shutil.copytree(dest, output)
    print(f'Built {len(shards)} {target} objects. Linking is a separate step.')


def objects_for(directory, target, project=False):
    meta = directory / 'metadata.json'
    if not meta.is_file() or meta.is_symlink() or meta.stat().st_size > 1024:
        raise ValueError('Missing or invalid object metadata.')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate object metadata key.')
            result[key] = value
        return result
    info = json.loads(meta.read_text(encoding='ascii'), object_pairs_hook=unique)
    if not isinstance(info, dict) or info.get('target') != target:
        raise ValueError(f'Expected {target} objects.')
    if (project and info.get('project') is not True) or (not project and 'project' in info):
        raise ValueError('Object profile does not match --project.')
    count = info.get('count')
    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError('Invalid object count.')
    parts = [directory / f'{i:04d}.o' for i in range(count)]
    if set(directory.iterdir()) != {*parts, meta}:
        raise ValueError('Incomplete or unexpected object set.')
    for part in parts:
        if part.is_symlink() or not part.is_file():
            raise ValueError('Expected regular object files.')
        validate_object(part, target)
    return parts


def project_sources():
    included = blood_chat.CORE / 'posix' / 'project_publish.c'
    if not included.is_file() or included.is_symlink():
        raise ValueError('Missing checked project publication source.')
    for name in ('files.c', 'session_store.c'):
        source = blood_chat.CORE / 'posix' / name
        if not source.is_file() or source.is_symlink():
            raise ValueError('Missing trusted POSIX project source.')
        yield source


def link_linux(objects, luajit, output, project=False):
    new_path(output)
    if sys.platform != 'linux' or platform.machine().lower() != 'x86_64':
        raise ValueError('Run the linker on Linux x86_64.')
    parts = objects_for(objects, 'linux-x64', project)
    with tempfile.TemporaryDirectory(prefix='zarya-link-') as temp:
        root = Path(temp)
        env = {'PATH': '/usr/bin:/bin', 'HOME': temp, 'LC_ALL': 'C'}
        archive = luajit.resolve(strict=True)
        posix_luajit.verify(archive, root, env, 'x86_64')
        for boundary in project_sources() if project else ():
            obj = root / (boundary.stem + '.o')
            subprocess.run(['/usr/bin/gcc', '-std=c11', '-O2', '-fPIC', '-c', boundary, '-o', obj],
                           cwd=root, check=True, env=env, stdin=subprocess.DEVNULL)
            validate_object(obj, 'linux-x64')
            parts.append(obj)
        exe = root / ('zarya-posix' if project else 'zarya-chat')
        subprocess.run(['/usr/bin/gcc', '-o', exe, *(p.resolve() for p in parts), archive,
                        '-pthread', '-ldl', '-lm'], cwd=root, check=True, env=env, stdin=subprocess.DEVNULL)
        output.parent.mkdir(parents=True, exist_ok=True)
        with exe.open('rb') as source, output.open('xb') as target:
            shutil.copyfileobj(source, target)
            os.fchmod(target.fileno(), 0o755)
    print(f'Built Linux x64 standalone client: {output}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('objects', allow_abbrev=False)
    build.add_argument('--compiler', type=Path, required=True)
    build.add_argument('--clang', type=Path, required=True)
    build.add_argument('--target', choices=TARGETS, required=True)
    link = commands.add_parser('link-linux', allow_abbrev=False)
    link.add_argument('--objects', type=Path, required=True)
    link.add_argument('--luajit', type=Path, required=True)
    for cmd in (build, link):
        cmd.add_argument('--output', type=Path, required=True)
        cmd.add_argument('--project', action='store_true', help='Include project inspection and assigned file creation.')
    args = parser.parse_args()
    try:
        if args.command == 'objects':
            emit(args.compiler, args.clang, args.target, args.output, args.project)
        else:
            link_linux(args.objects, args.luajit, args.output, args.project)
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        sys.exit(str(err))


if __name__ == '__main__':
    main()
