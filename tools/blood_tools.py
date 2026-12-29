"""Build seven optional Blood commands offline for an installed Zarya. Python 3.11+."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile


REVISION = 'e975acbb70b0aa16cc4bdb0e93d776b2dd29716d'
SOURCE_SHA256 = '8e57b05c8136624b3bb1e3578f37af104f523fe3649aa491ea077149910f444d'
COMMANDS = ('bfd', 'bwc', 'bsort', 'bjq', 'bsed', 'bdiff', 'bgrep')
PARTS = ('LICENSE', 'pkg/regex', 'pkg/walk', 'pkg/git', 'pkg/diff', 'pkg/verify',
         *(f'apps/{name}' for name in COMMANDS))
EXE = '.exe' if os.name == 'nt' else ''


def snapshot(source, workspace):
    """Use committed bytes only, even in a checkout with local edits."""
    def git(*args):
        return subprocess.check_output(
            ['git', '--no-replace-objects', *args], cwd=source, stdin=subprocess.DEVNULL,
            env={**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''})

    head = git('rev-parse', '--verify', 'HEAD').decode().strip()
    if head != REVISION:
        raise ValueError(f'Expected Blood revision {REVISION}, found {head}')
    raw = git('archive', '--format=tar', REVISION, '--', *PARTS)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or member.name in files:
                raise ValueError(f'Unexpected Git archive entry {member.name}')
            files[member.name] = archive.extractfile(member).read()

    # Pin the paths and contents, independent of tar metadata and file order.
    # No archive path reaches the filesystem until the whole set is verified.
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b'\0' + hashlib.sha256(data).digest())
    if digest.hexdigest() != SOURCE_SHA256:
        raise ValueError('Blood source SHA-256 mismatch')
    for name, data in files.items():
        path = workspace/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (workspace/'workspace.blood').write_text(
        'Workspace { members: ["pkg/**", "apps/*"] }\n', encoding='utf-8', newline='\n')


def build(source, prefix):
    prefix = prefix.resolve()
    destination = prefix/'blood-bin'
    if not (prefix/('zarya' + EXE)).is_file():
        raise ValueError(f'Expected an installed Zarya at {prefix}')
    if os.path.lexists(destination):
        raise FileExistsError(f'Refusing to replace existing {destination}')

    # Keep the staging directory on the installation volume for the final rename.
    # Blood rejects a compiler cache inside a checkout, including a local
    # installation under the Zarya tree. Only the atomic rename needs this volume.
    with tempfile.TemporaryDirectory(prefix='.blood-', dir=prefix) as staging, \
            tempfile.TemporaryDirectory(prefix='blood-build-') as tmp:
        root = Path(tmp)
        workspace, stage = root/'src', Path(staging)/'bin'
        snapshot(source, workspace)
        stage.mkdir()
        (stage/'LICENSE').write_bytes((workspace/'LICENSE').read_bytes())
        env = {**os.environ, 'BLOOD_TOOLCHAIN': 'local', 'BLOOD_CACHE_DIR': str(root/'cache'),
               'TEMP': tmp, 'TMP': tmp, 'TMPDIR': tmp}
        env.setdefault('BLOOD_JOBS', '4')
        version = subprocess.check_output(['blood', '--version'], cwd=workspace,
                                          env=env, stdin=subprocess.DEVNULL, text=True).strip()
        if version.split()[:2] != ['blood', '0.0.26']:
            raise ValueError(f'Expected Blood 0.0.26, found {version}')
        hashes = {'LICENSE': hashlib.sha256((stage/'LICENSE').read_bytes()).hexdigest()}
        for name in COMMANDS:
            binary = stage/(name + EXE)
            subprocess.run(['blood', 'build', name+'.main', '--offline', '--release', '-o', binary],
                           cwd=workspace, env=env, stdin=subprocess.DEVNULL, check=True)
            if not binary.is_file() or not binary.stat().st_size:
                raise ValueError(f'Missing Blood executable {binary.name}')
            hashes[binary.name] = hashlib.sha256(binary.read_bytes()).hexdigest()
        manifest = {
            'source': 'https://github.com/jenissimo/blood',
            'revision': REVISION, 'source_sha256': SOURCE_SHA256,
            'compiler': version, 'sha256': hashes,
        }
        (stage/'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n',
                                           encoding='utf-8', newline='\n')
        if os.path.lexists(destination):
            raise FileExistsError(f'Refusing to replace existing {destination}')
        stage.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--source', type=Path, required=True, help=f'Local Blood checkout at {REVISION}')
    parser.add_argument('--prefix', type=Path, required=True, help='Existing Zarya installation')
    args = parser.parse_args()
    try:
        print('Installed', build(args.source, args.prefix))
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
