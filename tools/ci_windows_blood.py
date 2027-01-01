# SPDX-License-Identifier: Apache-2.0
"""Offline Windows Blood CI in a fresh Rust-free source export.

    python -B tools/ci_windows_blood.py --compiler C:/tools/blood.exe \
        --luajit-source C:/inputs/luajit-src.crate --bash C:/Git/bin/bash.exe

Requires the Windows x64 SDK/LLVM and a sandbox-compatible Git Bash. All
inputs are local. No model weights or network downloads are requested.
"""
import argparse
import ctypes
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

import check_sources


def regular(path, label):
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f'{label} must be a local regular file')
    return path


def usable_directory(path):
    if not path.is_absolute():
        return False
    try:
        if not path.is_dir():
            return False
        for name in ('cargo.exe', 'rustc.exe'):
            try:
                (path / name).stat()
            except FileNotFoundError:
                continue
            return False
    except OSError:
        # Inherited PATH may include another account's WindowsApps directory.
        # Keep only directories whose toolchain can actually be checked.
        return False
    return True


def environment(bash):
    # Do not let an existing install, model endpoint, plugin, opt-in test,
    # Python import hook or proxy redirect the isolated checks.
    blocked = ('ZARYA_', 'ZE_', 'LUA_', 'LUAJIT_', 'PYTHON', 'CARGO', 'RUST', 'GIT_')
    proxies = {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(blocked) and key.upper() not in proxies | {'PATH'}}
    # Do not let optional Rust comparisons discover a toolchain installed on
    # the developer machine. Ignore empty and relative search directories too.
    paths = (Path(p.strip('"')) for p in os.environ.get('PATH', '').split(os.pathsep) if p)
    env['PATH'] = os.pathsep.join(str(p) for p in paths if usable_directory(p))
    env.update(PYTHONNOUSERSITE='1', ZARYA_BASH=str(bash), ZARYA_VIBE_OFFLINE='1')
    return env


def psec_version_supported():
    try:
        library = ctypes.WinDLL('processmodel.dll', winmode=0x800)  # System32 only
    except FileNotFoundError:
        return False
    except OSError as error:
        if error.winerror == 126:
            return False
        raise
    try:
        supported = library.IsProcessSecurityEnvironmentVersionSupported
        library.CreateProcessSecurityEnvironment
        library.CloseProcessSecurityEnvironment
    except AttributeError:
        return False
    supported.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32))
    supported.restype = ctypes.c_int32
    available, minor = ctypes.c_uint8(), ctypes.c_uint32()
    status = supported(1, ctypes.byref(available), ctypes.byref(minor))
    if status < 0:
        raise OSError(f'Windows PSEC version query returned 0x{status & 0xffffffff:08x}')
    return bool(available.value and minor.value >= 1)


def pipeline(compiler, luajit_source, bash, *, legacy=None, allow_missing_psec=False):
    if sys.platform != 'win32' or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise ValueError('Run this regression on Windows x64')
    if sys.flags.optimize:
        raise ValueError('Run without Python optimization')
    compiler = regular(compiler, 'Blood compiler')
    luajit_source = regular(luajit_source, 'LuaJIT source archive')
    bash = regular(bash, 'Git Bash')
    if legacy is not None:
        legacy = regular(legacy, 'Previous client')
    # --index verifies both inventory and worktree bytes against staged Git
    # objects, before filtering out Rust. No old output or executable enters.
    reviewed = check_sources.reviewed_sources(index=True)
    selected = check_sources.blood_sources(reviewed)
    if any(check_sources.rust_input(name) for name in selected):
        raise ValueError('Rust source unexpectedly present in export')
    with tempfile.TemporaryDirectory(prefix='zarya-blood-ci-') as temp:
        root = Path(temp).resolve()
        src = root / 'source'
        prefix = root / 'fresh-client'
        check_sources.write_sources(src, selected)
        if prefix.exists():
            raise ValueError('Expected an unused client prefix')
        env = environment(bash)
        python = [sys.executable, '-B', '-X', 'utf8']
        def run(args, cwd, extra=None, timeout=1800):
            print('Windows Blood CI:', Path(args[0]).name, *([args[1]] if args[0] == '-m' or
                  Path(args[0]).name == 'zarya.py' else []), flush=True)
            subprocess.run([*python, *map(str, args)], cwd=cwd, env={**env, **(extra or {})},
                           stdin=subprocess.DEVNULL, check=True, timeout=timeout)

        run([src / 'tools/check_sources.py'], src, timeout=120)
        run([src / 'engine/tools/release.py'], src, timeout=120)
        run([src / 'zarya.py', 'setup', '--compiler', compiler, '--luajit-source', luajit_source,
             '--prefix', prefix, '--offline', '--test'], src)
        exe = prefix / 'zarya.exe'
        marker = prefix / 'native-blood.txt'
        if (exe.is_symlink() or not exe.is_file() or marker.is_symlink() or not marker.is_file()
                or marker.read_bytes() != b'zarya-blood-v1\n'):
            raise ValueError('Fresh native build did not produce the expected client')
        # native_check covers the tools suite, scripted bench, reader frozen
        # corpus and the full native + PSEC groups; setup already runs smoke.
        checks = [src / 'zarya.py', 'check', '--prefix', prefix, '--offline']
        if not allow_missing_psec or psec_version_supported():
            checks.append('--wall')
        else:
            print('::warning::Windows System32 lacks PSEC v1.1; full PSEC suites require a compatible Windows host.',
                  flush=True)
        run(checks, src, timeout=3600)
        if legacy is not None:
            for script in ('native_sessions.py', 'native_recovery.py'):
                run([src / 'core/test' / script, exe, legacy], src, timeout=600)
        # The optional Terminal fragment is tested outside the user's profile.
        # shader.py uses D3D11 WARP and needs no physical GPU.
        for script in ('shader_install.py', 'shader.py'):
            run([src / 'core/test' / script], src, timeout=120)
        # These fault-injection tests build modified disposable clients and
        # are not included in native_check's ordinary executable suites.
        library = root / 'test-luajit.lib'
        run([src / 'tools/build_luajit.py', '--source', luajit_source, '--output', library], src)
        if library.is_symlink() or not library.is_file():
            raise ValueError('Fault tests require the freshly built LuaJIT library')
        # The small chat build shares the HTTP/SSE code but no project UI.
        minimal = root / 'minimal'
        run([src / 'tools/blood_chat.py', '--compiler', compiler, '--luajit', library,
             '--prefix', minimal, '--test'], src)
        run([src / 'core/test/blood_chat.py', minimal / 'zarya-chat.exe'], src, timeout=180)
        for name in ('native_tui_copy', 'native_paste', 'native_fetch_stop', 'native_append',
                     'native_publish_race', 'native_undo_interrupt'):
            args = [src / 'core/test' / (name + '.py'), '--compiler', compiler, '--luajit', library]
            if name == 'native_undo_interrupt':
                args += ['--client', exe]
            run(args, src, timeout=1200)
        # The regular CI engine suite also covers more than test_bench.py.
        run(['-m', 'unittest', 'discover', '-s', 'tests'], src / 'engine',
            {'ZE_BENCH_PREFIX': str(prefix)}, timeout=600)
    print('PASS   fresh Rust-free Windows Blood regression', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--luajit-source', type=Path, required=True)
    parser.add_argument('--bash', type=Path, required=True)
    parser.add_argument('--legacy', type=Path, help='Trusted previous Windows client with its original Lua files')
    parser.add_argument('--allow-missing-psec', action='store_true',
                        help='Continue the remaining suites when Windows lacks the PSEC v1.1 API')
    args = parser.parse_args()
    pipeline(args.compiler, args.luajit_source, args.bash, legacy=args.legacy,
             allow_missing_psec=args.allow_missing_psec)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'Windows Blood CI: {error}')
