# SPDX-License-Identifier: Apache-2.0
"""Build the experimental Windows client with Blood's main and a native session library."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

from project import CORE, RESOURCES, ROOT, run


def host(target, offline, dev):
    # A Cargo bin cannot also be a staticlib. Reuse the exact dependency graph
    # and lock, but omit build.rs: Blood owns the executable and its one runtime.
    staging = target / 'host'
    staging.mkdir(parents=True, exist_ok=True)
    manifest = (CORE / 'Cargo.toml').read_text(encoding='utf-8')
    reader = json.dumps((ROOT / 'reader').as_posix(), ensure_ascii=False)
    source = json.dumps((CORE / 'src/main.rs').as_posix(), ensure_ascii=False)
    manifest = manifest.replace('[package]', '[package]\nbuild = false')
    manifest = manifest.replace('path = "../reader"', 'path = ' + reader)
    manifest += f'\n[lib]\nname = "zarya_host"\npath = {source}\ncrate-type = ["staticlib"]\n'
    path = staging / 'Cargo.toml'
    if not path.exists() or path.read_text(encoding='utf-8') != manifest:
        path.write_text(manifest, encoding='utf-8')
    lock = staging / 'Cargo.lock'
    if not lock.exists() or lock.read_bytes() != (CORE / 'Cargo.lock').read_bytes():
        shutil.copyfile(CORE / 'Cargo.lock', lock)
    cargo = ['cargo', 'rustc', '--lib', '--locked', '--manifest-path', path, '--target-dir', target,
             '--features', 'blood']
    if not dev:
        cargo.append('--release')
    if offline:
        cargo.append('--offline')
    run([*cargo, '--', '--cfg', 'zarya_host', '--cfg', 'zarya_portable',
         '--check-cfg', 'cfg(zarya_host)', '--check-cfg', 'cfg(zarya_portable)', '--allow', 'dead_code'], cwd=CORE)
    return target / ('debug' if dev else 'release') / 'zarya_host.lib'


def build(args):
    compiler = args.compiler.resolve()
    prefix = args.prefix.resolve()
    target = args.target.resolve()
    if prefix.exists() or target.is_relative_to(prefix) or any((CORE / r).resolve() in prefix.parents for r in RESOURCES):
        raise ValueError('Choose an unused prefix outside the source resources and Cargo output')
    if not compiler.is_file() or os.name != 'nt':
        raise ValueError('Specify a Windows x64 Blood compiler with --compiler')
    library = host(target, args.offline, args.dev)
    with tempfile.TemporaryDirectory(dir=target, prefix='client-') as tmp:
        stage = Path(tmp)
        (stage / 'lib').mkdir()
        shutil.copyfile(library, stage / 'lib' / library.name)
        for src in (CORE / 'blood', CORE / 'client'):
            for source in src.glob('*.blood'):
                if source.name != 'package.blood':
                    shutil.copyfile(source, stage / source.name)
        shutil.copyfile(CORE / 'client/package.blood', stage / 'package.blood')
        for name in ('command.blood', 'spawn.blood', 'sandbox.blood', 'trusted.blood', 'jobs.blood', 'loopback.blood'):
            shutil.copyfile(CORE / 'windows' / name, stage / name)
        version = tomllib.loads((CORE / 'Cargo.toml').read_text(encoding='utf-8'))['package']['version']
        help_text = (CORE / 'client/help.txt').read_text(encoding='utf-8').rstrip('\n')
        (stage / 'info.blood').write_text(
            f'priv const VERSION: str = {json.dumps(version)}\npriv const HELP: str = {json.dumps(help_text)}\n',
            encoding='utf-8')
        exe = stage / 'zarya.exe'
        if args.test:
            run([compiler, 'test', '--offline', '--dev' if args.dev else '--release'],
                cwd=stage, env={**os.environ, 'BLOOD_TOOLCHAIN': 'local'})
        run([compiler, 'build', 'main', '--offline', '--dev' if args.dev else '--release',
             '--lto', 'off', '-o', exe], cwd=stage, env={**os.environ, 'BLOOD_TOOLCHAIN': 'local'})
        prefix.mkdir(parents=True)
        shutil.copy2(exe, prefix / exe.name)
    for part in RESOURCES:
        shutil.copytree(CORE / part, prefix / part)
    shutil.copy2(ROOT / 'tools/start.py', prefix / 'start.py')
    for name in ('LICENSE', 'THIRD_PARTY.md', 'SECURITY.md'):
        shutil.copy2(ROOT / name, prefix / name)
    shutil.copytree(ROOT / 'LICENSES', prefix / 'LICENSES')
    for name in ('pele', 'quickjs', 'pulldown-cmark'):
        license_file = Path('reader') / 'vendor' / name / 'LICENSE'
        (prefix / license_file).parent.mkdir(parents=True)
        shutil.copy2(ROOT / license_file, prefix / license_file)
    print('Installed', prefix / 'zarya.exe', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, default=ROOT / 'out/blood-client')
    parser.add_argument('--target', type=Path, default=ROOT / 'target/blood-client')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--dev', action='store_true')
    parser.add_argument('--test', action='store_true', help='Test the staged Blood client and Windows modules')
    try:
        build(parser.parse_args())
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(str(err))
