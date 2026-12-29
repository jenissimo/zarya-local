# SPDX-License-Identifier: Apache-2.0
"""Build the Windows private chat client from Blood and static LuaJIT without Cargo."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / 'core'
MODULES = 'agent args http request sse stream'.split()


def literal(value):
    # Blood interpolates dollar signs even in quoted strings.
    return json.dumps(value, ensure_ascii=False).replace('$', '\\$')


def stage_sources(stage, library):
    (stage / 'lib').mkdir()
    shutil.copy2(library, stage / 'lib' / 'luajit.lib')
    for name in MODULES:
        shutil.copy2(CORE / 'blood' / (name + '.blood'), stage)
    for file in (CORE / 'standalone').glob('*.blood'):
        if (stage / file.name).exists():
            raise ValueError(f'Duplicate module {file.name}')
        shutil.copy2(file, stage)
    prompt = (CORE / 'lua/prompt.lua').read_text(encoding='utf-8')
    version = tomllib.loads((CORE / 'Cargo.toml').read_text(encoding='utf-8'))['package']['version']
    (stage / 'info.blood').write_text(
        f'priv const VERSION: str = {literal(version)}\n'
        f'priv const PROMPT_SOURCE: str = {literal(prompt)}\n', encoding='utf-8')


def check_imports(exe):
    # A Windows import library also ends in .lib. Do not install a client
    # that will silently look for a Lua, Blood or Zarya DLL on the user PATH.
    inspect = shutil.which('llvm-readobj')
    if not inspect:
        raise ValueError('Put llvm-readobj from the LLVM toolchain on PATH')
    output = subprocess.check_output([inspect, '--coff-imports', exe])
    names = [line.strip().split(b': ', 1)[1].lower() for line in output.splitlines()
             if line.strip().startswith(b'Name: ')]
    if b'kernel32.dll' not in names or any(n.startswith((b'lua', b'zarya', b'blood', b'std-')) for n in names):
        raise ValueError(f'Expected a standalone executable, got {names!r}')


def build(args):
    compiler = args.compiler.resolve(strict=True)
    library = args.luajit.resolve(strict=True)
    prefix = args.prefix.resolve()
    if prefix.exists() or os.name != 'nt':
        raise ValueError('Use a new prefix and a Windows x64 compiler')
    with tempfile.TemporaryDirectory(prefix='zarya-chat-') as tmp:
        stage = Path(tmp)
        stage_sources(stage, library)
        env = {**os.environ, 'BLOOD_TOOLCHAIN': 'local'}
        exe = stage / 'zarya-chat.exe'
        mode = '--dev' if args.dev else '--release'
        def blood(*options):
            subprocess.run([compiler, *options, '--offline'], cwd=stage, env=env,
                           check=True, stdin=subprocess.DEVNULL)
        if args.test:
            blood('test', mode)
        blood('build', 'main', mode, '--lto', 'off', '-o', exe)
        check_imports(exe)
        prefix.mkdir(parents=True)
        shutil.copy2(exe, prefix)
    for name in ('LICENSE', 'THIRD_PARTY.md', 'SECURITY.md'):
        shutil.copy2(ROOT / name, prefix)
    shutil.copytree(ROOT / 'LICENSES', prefix / 'LICENSES')
    print('Installed', prefix / exe.name, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--luajit', type=Path, required=True, help='Static LuaJIT library built for Windows x64')
    parser.add_argument('--prefix', type=Path, default=ROOT / 'out/chat')
    parser.add_argument('--dev', action='store_true')
    parser.add_argument('--test', action='store_true')
    try:
        build(parser.parse_args())
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(str(err))
