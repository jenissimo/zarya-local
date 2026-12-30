# SPDX-License-Identifier: Apache-2.0
"""Install an explicitly selected POSIX Blood project preview, offline.

python3 -B tools/posix_setup.py --preview --objects /trusted/project-objects \
    --luajit /trusted/libluajit.a --prefix /new/preview

Alternatively use --luajit-source with the pinned local LuaJIT source archive.
The existing client and its launcher are not modified.
"""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading

import macos_chat
import posix_chat
import posix_luajit


ANSWER = "POSIX-PREVIEW-SMOKE-READY"
QUESTION = "Read probe.txt and confirm the fixture."
FILE_TEXT = "local preview smoke 🐈\n"


def smoke(exe):
    """Verify the actual project read tool against a temporary loopback peer."""
    requests, failures = [], []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if self.path != '/v1/chat/completions' or not 0 < size <= 1024 * 1024:
                    raise ValueError('invalid request envelope')
                body = json.loads(self.rfile.read(size))
                requests.append(body)
                names = {x['function']['name'] for x in body.get('tools', [])}
                if body.get('stream') is not True or names != {'read', 'ls', 'find', 'grep'}:
                    raise ValueError('unexpected read-only schema')
                if len(requests) == 1:
                    if body['messages'][-1] != {'role': 'user', 'content': QUESTION}:
                        raise ValueError('unexpected user message')
                    delta = {'tool_calls': [{'index': 0, 'id': 'preview-read', 'type': 'function',
                             'function': {'name': 'read', 'arguments': '{"path":"probe.txt"}'}}]}
                    finish = 'tool_calls'
                elif len(requests) == 2:
                    rows = body['messages']
                    result = rows[-1]
                    if (result.get('role') != 'tool' or result.get('tool_call_id') != 'preview-read'
                            or FILE_TEXT.strip() not in result.get('content', '')):
                        raise ValueError('project read result missing')
                    delta, finish = {'content': ANSWER}, 'stop'
                else:
                    raise ValueError('unexpected extra request')
                event = {'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
                end = {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]}
                data = (b'data: ' + json.dumps(event, ensure_ascii=False).encode() + b'\n\n'
                        + b'data: ' + json.dumps(end).encode() + b'\n\ndata: [DONE]\n\n')
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
                failures.append(str(error))
                try:
                    self.send_error(400)
                except OSError:
                    pass

    with tempfile.TemporaryDirectory(prefix='zarya-posix-smoke-') as temp:
        root = Path(temp).resolve()
        work, home = root / 'project', root / 'home'
        work.mkdir()
        home.mkdir()
        probe = work / 'probe.txt'
        probe.write_bytes(FILE_TEXT.encode('utf-8'))
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'ZARYA_HOME': str(home),
               'TMPDIR': str(root), 'ZARYA_NO_SESSION': '1', 'ZARYA_MODEL': 'smoke',
               'ZARYA_CONTEXT': '8192'}
        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            server.timeout = 0.05
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
            thread.start()
            try:
                env['ZARYA_URL'] = f'http://127.0.0.1:{server.server_port}/v1'
                result = subprocess.run([str(exe), '--read-only', '-p', '-'], cwd=work, env=env,
                                        input=QUESTION.encode(), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=30, check=False)
            finally:
                server.shutdown()
                thread.join(timeout=5)
            if thread.is_alive():
                raise ValueError('Loopback smoke server did not stop')
        if (failures or result.returncode != 0 or result.stdout.decode('utf-8', 'strict').strip() != ANSWER
                or len(requests) != 2 or probe.read_bytes() != FILE_TEXT.encode()
                or sorted(p.name for p in work.iterdir()) != ['probe.txt'] or any(home.iterdir())):
            raise ValueError('POSIX project client did not pass the isolated read-only smoke test')


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_file(path):
    with path.open('rb') as checked:
        os.fsync(checked.fileno())


def setup_preview(objects, prefix, *, luajit=None, luajit_source=None):
    """Link, smoke-test and publish a new prefix; return its executable path.

    Inputs must be trusted local artifacts. A failure after exclusive prefix
    creation can leave that new directory for inspection; it is never reused.
    """
    if (luajit is None) == (luajit_source is None):
        raise ValueError('Provide exactly one of luajit or luajit_source')
    machine = platform.machine().lower()
    if sys.platform == 'linux' and machine == 'x86_64':
        target = 'linux-x64'
    elif sys.platform == 'darwin' and machine == 'arm64':
        posix_chat.macos_platform()
        target = 'macos-arm64'
    else:
        raise ValueError('Preview requires native Linux x64 or macOS arm64')
    objects = Path(objects).expanduser().resolve(strict=True)
    if not objects.is_dir():
        raise ValueError('Expected a project object directory')
    posix_chat.objects_for(objects, target, project=True)
    # Current object metadata records architecture and profile but no source
    # digest. A successful smoke check cannot establish provenance or freshness.
    print('Use trusted project objects from the intended source revision; '
          'architecture and smoke checks cannot establish their freshness.', file=sys.stderr)
    path = Path(luajit if luajit is not None else luajit_source).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError('LuaJIT input must be a local regular file')
    path = path.resolve(strict=True)
    requested = Path(prefix).expanduser().absolute()
    if requested.name in ('', '.', '..'):
        raise ValueError('Choose a new installation directory')
    parent = requested.parent.resolve(strict=True)
    if not parent.is_dir():
        raise ValueError('Installation parent must already exist')
    destination = parent / requested.name
    posix_chat.new_path(destination)
    with tempfile.TemporaryDirectory(prefix='.zarya-preview-build-', dir=parent) as temp:
        work = Path(temp)
        exe = work / 'zarya-posix'
        if luajit_source is not None and target == 'macos-arm64':
            macos_chat.build(path, objects, exe, project=True)
        else:
            archive = path
            if luajit_source is not None:
                archive = work / 'libluajit.a'
                posix_luajit.build(path, archive)
            if target == 'linux-x64':
                posix_chat.link_linux(objects, archive, exe, project=True)
            else:
                posix_chat.link_macos(objects, archive, exe, project=True)
        if exe.is_symlink() or not exe.is_file() or not os.access(exe, os.X_OK):
            raise ValueError('The preview build did not produce an executable')
        smoke(exe)
        sync_file(exe)
        # mkdir is exclusive, unlike rename of a directory onto an existing
        # empty directory. link is create-new and uses the same filesystem.
        destination.mkdir(mode=0o700)
        installed = destination / 'zarya-posix'
        os.link(exe, installed, follow_symlinks=False)
        for folder in (destination, parent):
            sync_directory(folder)
    return installed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--preview', required=True, action='store_true', help='Explicitly choose the POSIX preview')
    parser.add_argument('--objects', required=True, type=Path)
    parser.add_argument('--prefix', required=True, type=Path, help='New installation directory')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--luajit', type=Path, help='Trusted native static archive')
    source.add_argument('--luajit-source', type=Path, help='Pinned local source archive')
    args = parser.parse_args(argv)
    exe = setup_preview(args.objects, args.prefix, luajit=args.luajit, luajit_source=args.luajit_source)
    print(f'Installed POSIX Blood preview: {exe}')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'posix setup: {error}')
