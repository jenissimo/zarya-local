# SPDX-License-Identifier: Apache-2.0
"""Compile the private or project client for Linux x64 or Apple Silicon without a target SDK.

The first step produces relocatable objects. Linking runs on the native target.
The inputs to the linker must come from a trusted local build.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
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
import build_luajit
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


def stage_inputs(root, project):
    stage = root
    if project:
        blood_chat.stage_regex(root)
        stage = root / 'project'
        stage.mkdir()
    blood_chat.stage_sources(stage, None, inspect=project)
    return stage


def inputs_digest(root, target, project):
    # Hash the actual compiler inputs including generated prompts, schemas,
    # language tables and local dependencies. Git checkout EOLs can differ.
    digest = hashlib.sha256(json.dumps([target, TARGETS[target], project]).encode('ascii'))
    sources = {p.relative_to(root).as_posix(): p for p in root.rglob('*.blood')}
    if project:
        native = blood_chat.CORE / 'posix'
        sources.update(('native/' + p.name, p) for p in project_sources(linux=target == 'linux-x64'))
        sources['native/project_publish.c'] = native / 'project_publish.c'
        if target == 'linux-x64':
            sources.update(('native/' + name, native / name) for name in LINUX_HEADERS)
    for name, path in sorted(sources.items()):
        data = path.read_bytes().replace(b'\r\n', b'\n')
        digest.update(name.encode('utf-8') + b'\0' + hashlib.sha256(data).digest())
    return digest.hexdigest()


def current_inputs(target, project):
    with tempfile.TemporaryDirectory(prefix='zarya-source-check-') as folder:
        root = Path(folder)
        stage_inputs(root, project)
        return inputs_digest(root, target, project)


def object_digest(parts):
    digest = hashlib.sha256()
    for path in parts:
        with path.open('rb') as stream:
            digest.update(path.name.encode('ascii') + b'\0' + hashlib.file_digest(stream, 'sha256').digest())
    return digest.hexdigest()


def write_metadata(directory, target, project, source_digest):
    parts = sorted(directory.glob('*.o'))
    metadata = {'target': target, 'count': len(parts), 'source_sha256': source_digest,
                'objects_sha256': object_digest(parts)}
    if project:
        metadata['project'] = True
    (directory / 'metadata.json').write_text(json.dumps(metadata), encoding='ascii')


def emit(compiler, clang, target, output, project=False):
    new_path(output)
    if target not in TARGETS:
        raise ValueError('Unsupported target.')
    compiler, clang = compiler.resolve(strict=True), clang.resolve(strict=True)
    triple, cpu = TARGETS[target]
    with tempfile.TemporaryDirectory(prefix='zarya-objects-') as temp:
        root = Path(temp)
        stage = stage_inputs(root, project)
        source_digest = inputs_digest(root, target, project)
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
        write_metadata(dest, target, project, source_digest)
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
    if info.get('objects_sha256') != object_digest(parts):
        raise ValueError('Missing or mismatched object digest. Rebuild the Blood objects.')
    if info.get('source_sha256') != current_inputs(target, project):
        raise ValueError('Blood objects do not match the current sources. Rebuild the Blood objects.')
    return parts


LINUX_HEADERS = ('supervise_linux.h', 'sandbox_linux.h', 'build_seccomp.h', 'build_cgroup.h')


def project_sources(*, linux=False):
    included = blood_chat.CORE / 'posix' / 'project_publish.c'
    if not included.is_file() or included.is_symlink():
        raise ValueError('Missing checked project publication source.')
    sources = ['files.c', 'session_store.c', 'filter.c', 'build.c', 'interrupt.c', 'reader_tty.c', 'plugin_vm.c']
    if linux:
        for header in LINUX_HEADERS:
            path = included.parent / header
            if not path.is_file() or path.is_symlink():
                raise ValueError('Missing checked Linux sandbox header.')
        sources.extend(['supervise_linux.c', 'sandbox_linux.c'])
    for name in sources:
        source = blood_chat.CORE / ('native' if name == 'plugin_vm.c' else 'posix') / name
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
        for boundary in project_sources(linux=True) if project else ():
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


def macos_platform():
    if sys.platform != 'darwin' or platform.machine().lower() != 'arm64':
        raise ValueError('This build requires native macOS Apple Silicon.')
    try:
        version = int(platform.mac_ver()[0].split('.')[0])
    except ValueError:
        version = 0
    if version < 15:
        raise ValueError('macOS 15 or newer is required.')


def macos_command(args, cwd, env, description):
    return build_luajit.command([str(x) for x in args], cwd, env, description)


def macos_base_environment(root):
    return {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(root), 'LC_ALL': 'C',
            'TZ': 'UTC', 'MACOSX_DEPLOYMENT_TARGET': '15.0', 'SOURCE_DATE_EPOCH': '0'}


def macos_environment(root, command, env=None):
    if env is None:
        env = macos_base_environment(root)
    sdk = command(['/usr/bin/xcrun', '--sdk', 'macosx', '--show-sdk-path'], root, env,
                  'macOS SDK lookup').strip()
    if not sdk or not Path(sdk).is_dir():
        raise ValueError('Cannot locate macOS SDK.')
    env['SDKROOT'] = sdk
    command(['/usr/bin/xcrun', '--find', 'clang'], root, env, 'Apple clang lookup')
    return env


def verify_macos_archive(path, cwd, env, command):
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
    missing = [name for name in build_luajit.SYMBOLS if name not in present]
    if missing:
        raise ValueError('LuaJIT archive missing symbols: ' + ', '.join(missing))


def finish_macos(parts, archive, output, project, root, env, command):
    sources = list(project_sources()) if project else []
    if sources:
        shutil.copyfile(sources[0].parent / 'project_publish.c', root / 'project_publish.c')
    for source in sources:
        staged = root / source.name
        shutil.copyfile(source, staged)
        obj = root / (source.stem + '.o')
        command(['/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64',
                 '-mmacosx-version-min=15.0', '-std=c11', '-O2', '-c', staged, '-o', obj],
                root, env, 'Project source compile')
        validate_object(obj, 'macos-arm64')
        parts.append(obj)
    exe = root / ('zarya-posix' if project else 'zarya-chat')
    command(['/usr/bin/xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64',
             '-mmacosx-version-min=15.0', '-o', exe, *(p.resolve() for p in parts), archive, '-lm'],
            root, env, 'Chat link')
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
        with os.fdopen(fd, 'wb') as target, exe.open('rb') as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
            os.fchmod(target.fileno(), 0o755)
    except BaseException:
        try:
            current = output.stat(follow_symlinks=False)
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                output.unlink()
        except OSError:
            pass
        raise


def link_macos(objects, luajit, output, project=False):
    new_path(output)
    macos_platform()
    parts = objects_for(objects, 'macos-arm64', project)
    if luajit.is_symlink() or not luajit.is_file():
        raise ValueError('Expected a regular static LuaJIT archive.')
    archive = luajit.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='zarya-macos-link-') as temp:
        root = Path(temp)
        env = macos_base_environment(root)
        verify_macos_archive(archive, root, env, macos_command)
        macos_environment(root, macos_command, env)
        finish_macos(parts, archive, output, project, root, env, macos_command)
    print(f'Built macOS arm64 {"project client" if project else "private chat"}: {output}')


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
    mac = commands.add_parser('link-macos', allow_abbrev=False)
    mac.add_argument('--objects', type=Path, required=True)
    mac.add_argument('--luajit', type=Path, required=True)
    for cmd in (build, link, mac):
        cmd.add_argument('--output', type=Path, required=True)
        cmd.add_argument('--project', action='store_true', help='Include project inspection and assigned file creation.')
    args = parser.parse_args()
    try:
        if args.command == 'objects':
            emit(args.compiler, args.clang, args.target, args.output, args.project)
        elif args.command == 'link-linux':
            link_linux(args.objects, args.luajit, args.output, args.project)
        else:
            link_macos(args.objects, args.luajit, args.output, args.project)
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        sys.exit(str(err))


if __name__ == '__main__':
    main()
