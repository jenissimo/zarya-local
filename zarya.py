# SPDX-License-Identifier: Apache-2.0
"""Single source-tree entry point for Zarya and its local engine."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
CLIENT = ROOT / "out" / "zarya"
ENGINE = ROOT / "engine"
PROGRAM = "zarya.exe" if os.name == "nt" else "zarya"
sys.path[:0] = [str(ENGINE),str(ROOT/"tools")]
from ze import MODEL, __main__ as cli
from ze import native, plan, portable
from ze.server import Server
from ze.session import Session
import model_cache

USAGE = """Zarya — local source preview

  python zarya.py setup [--offline]          Build the client and test without weights
  python zarya.py setup --help               Show Blood compiler and LuaJIT options
  python zarya.py setup --download           Build the client and provision the selected model
  python zarya.py app [--prefix DIR] [--check]   Windows first run for an installed client
  python zarya.py reader [--prefix DIR] FILE   Read a project document offline
  python zarya.py run [--prefix DIR] -- --read-only   Start a read-only project
  python zarya.py check --offline            Check an installed client
  python zarya.py plan                       Inspect hardware, no download
  python zarya.py prepare --download         Verify or install selected engine assets
  python zarya.py run [engine options] -- [client arguments]
  python zarya.py bench --single --out NEW.json
  python zarya.py serve                      Engine only

'run' starts and stops its own loopback engine. It runs the client in the current
directory, with access to project files and commands. Use a trusted project.
Pass --library and --library-sha256 to select a trusted native Glimmer build.
Read docs/UNIFIED.md before downloading weights or running an agent.
Setup uses Blood on Windows x64, Linux x64 and Apple Silicon. On POSIX supply
--objects DIR or --compiler PATH and --clang PATH. See core/posix/README.md.
"""


def client_env(port, context):
    # Do not inherit an unrelated endpoint, model, Lua path or saved engine.
    allow = {"ZARYA_BASH", "ZARYA_LANG", "ZARYA_HOME", "ZARYA_PROTECT",
             "ZARYA_REQUIRE_SANDBOX", "ZARYA_STREAM_TIMEOUT"}
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("ZARYA_") or k.upper() in allow}
    env.update(ZARYA_URL=f"http://127.0.0.1:{port}/v1", ZARYA_MODEL=MODEL, ZARYA_CONTEXT=str(context))
    return env


def client_executable(prefix, *, preview=False, legacy=False):
    if preview or (not legacy and not windows_native()):
        from posix_setup import preview_executable
        return preview_executable(prefix)
    exe = prefix.resolve() / PROGRAM
    if not exe.is_file():
        raise ValueError("Build the client first: python zarya.py setup")
    if not legacy and windows_native():
        from onboard import require_native
        require_native(exe.parent)
    return exe


@contextmanager
def preview_interrupts(preview):
    if not preview or os.name != "posix":
        yield None
        return
    # The terminal already signals both processes. A caught handler resets on
    # exec (unlike SIG_IGN), so only Blood acts on Ctrl+C and closes the stream.
    # If a backend stalls before noticing the disconnect, a second interrupt
    # during the same request must still allow the operator to stop the app.
    interrupted = False

    def handle(signum, frame):
        nonlocal interrupted
        if interrupted:
            raise KeyboardInterrupt
        interrupted = True

    def rearm():
        nonlocal interrupted
        interrupted = False

    previous = signal.signal(signal.SIGINT, handle)
    try:
        yield rearm
    finally:
        signal.signal(signal.SIGINT, previous)


def run_client(session, prefix, args, port=0, *, cwd=None, bash=None, preview=False, legacy=False):
    """HTTP handlers, model initialization and inference stay on one thread."""
    if any(s in ("-m","--model") or s.startswith("--model=") for s in args):
        raise ValueError("This launcher controls the local model")
    preview = preview or (not legacy and not windows_native())
    exe = client_executable(prefix, preview=preview, legacy=legacy)
    from onboard import native_blood
    blood = not preview and not legacy and native_blood(prefix)
    with Server(session, port) as server, preview_interrupts(preview) as rearm:
        server.timeout = .15
        env = client_env(server.server_port, session.plan.context)
        if blood:
            # The native client itself enters the TUI only for a real console.
            value = os.environ.get("ZARYA_TUI", "1")
            env["ZARYA_TUI"] = value if value in ("0", "1") else "1"
        if preview or "--chat" in args:
            env.pop("ZARYA_PROTECT",None)
        if bash is not None:
            env["ZARYA_BASH"]=str(bash)
        child = subprocess.Popen([str(exe), *args],env=env,cwd=cwd)
        try:
            while child.poll() is None:
                if rearm is not None:
                    rearm()
                server.handle_request()
            if preview and os.name == "posix" and child.returncode == -signal.SIGINT:
                return 130
            return child.returncode
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def paths(a):
    if a.backend in ("metal", "cuda"):
        return
    if not a.library and os.getenv("ZARYA_LIBRARY"):
        a.library = Path(os.environ["ZARYA_LIBRARY"])
    if not a.library:
        if a.model or a.backend=="native" or a.library_sha256:
            raise ValueError("Supply a native --library or use portable plan without native options")
        return
    a.library_sha256 = a.library_sha256 or os.getenv("ZARYA_LIBRARY_SHA256")
    if a.action != "plan":
        if not a.library_sha256 or native.digest(a.library) != a.library_sha256.lower():
            raise ValueError("Supply the expected --library-sha256 of your trusted build")
    a.backend = "native"
    if not a.model:
        a.model = Path(os.getenv("ZARYA_MODEL_DIR",str(model_cache.DEFAULT_CACHE/"packed-int4")))
        a.managed_model = "ZARYA_MODEL_DIR" not in os.environ


def select(a):
    if not 0<=a.device<64:
        raise ValueError("Invalid GPU index")
    return plan.choose(plan.detect(a.device),backend=a.backend,target=a.target,
                       draft=None if a.draft=="off" else a.draft,context=a.context,
                       vision=a.vision,native_available=bool(a.library and a.model))


def acquire_native(a,p):
    if p.backend!="native" or not a.download or not getattr(a,"managed_model",False):
        return
    if p.target!="INT4":
        raise ValueError("For native GGUF supply --model pointing to an existing verified base. "
                         "Use the portable profile to download only GGUF.")
    model_cache.ensure(a.model.parent,download=True)


def prepare_selected(args, profile):
    """Prepare the exact profile selected after the client passes setup."""
    print(json.dumps(profile.json(), ensure_ascii=False, indent=2), flush=True)
    cfg = cli.config(args, profile)
    if profile.backend == "native":
        native.checked_environment(cfg)
    else:
        portable.prepare(cfg, download=args.download)
    print("Files verified, no inference performed.")
    return 0


def run(a, args):
    # Resolve the selected installation before downloads or model loading.
    client_executable(a.prefix, preview=a.preview)
    if a.preview and not args:
        args = ["--read-only"]
    if a.draft_path and a.draft in ("auto","off") or a.target_path and a.target=="auto":
        raise ValueError("Set an explicit profile for a supplied GGUF path")
    p = select(a)
    print(f"Zarya Engine · {p.backend} / {p.target} / {p.draft or 'off'} · {p.context} tokens", flush=True)
    acquire_native(a,p)
    cfg=cli.config(a,p)
    runtime = (native.open_native(cfg) if p.backend=="native" else
               portable.serve(cfg,download=a.download,before_start=lambda:cli.guard(p)))
    with runtime as backend:
        session = Session(backend,p,reuse=not a.no_reuse)
        return run_client(session,a.prefix,args,a.port,preview=a.preview)


def windows_native():
    return sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64")


def native_build(action, options):
    parser = argparse.ArgumentParser(prog=f"zarya.py {action}", allow_abbrev=False)
    windows = windows_native()
    if windows:
        parser.add_argument("--compiler", type=Path, help="Blood compiler; defaults to ZARYA_BLOOD_COMPILER or PATH")
        parser.add_argument("--test", action="store_true", help="Run native Blood unit tests during build")
    else:
        inputs = parser.add_mutually_exclusive_group()
        inputs.add_argument("--objects", type=Path, help="Trusted project objects (default out/inspect/TARGET)")
        inputs.add_argument("--compiler", type=Path, help="Compile fresh project objects with this Blood compiler")
        parser.add_argument("--clang", type=Path, help="LLVM clang executable used with --compiler")
    lua = parser.add_mutually_exclusive_group()
    lua.add_argument("--luajit-source", type=Path, help="Pinned local source archive (default out/luajit-src.crate)")
    if not windows:
        lua.add_argument("--luajit", type=Path, help="Trusted native static LuaJIT library")
    parser.add_argument("--prefix", type=Path, default=CLIENT)
    parser.add_argument("--offline", action="store_true", help="Build offline (always enabled)")
    parser.add_argument("--download", action="store_true", help="After setup, provision selected model")
    args, remaining = parser.parse_known_args(options)
    if args.download and action != "setup":
        parser.error("--download is only supported by setup")
    if args.download and args.offline:
        parser.error("--download and --offline cannot be combined")
    parsed = None
    if args.download:
        parsed = cli.parser().parse_args(["prepare", "--download", *remaining])
        parsed.prefix = args.prefix
    elif remaining:
        parser.error("unrecognized arguments: " + " ".join(remaining))
    if args.luajit_source is None and not getattr(args, "luajit", None):
        args.luajit_source = Path(os.environ.get("ZARYA_LUAJIT_SOURCE", str(ROOT / "out/luajit-src.crate")))
    if windows:
        import native_setup
        prefix = native_setup.build_client(ROOT, args.compiler, args.luajit_source, args.prefix, tests=args.test)
        if action == "setup":
            native_setup.smoke(prefix)
    else:
        import posix_setup
        if bool(args.compiler) != bool(args.clang):
            parser.error("supply --compiler and --clang together")
        exe = posix_setup.install(ROOT, args.prefix, objects=args.objects, compiler=args.compiler,
                                  clang=args.clang, luajit=args.luajit, luajit_source=args.luajit_source)
        print(f"Installed POSIX Blood client at {exe}", flush=True)
    if parsed is not None:
        paths(parsed)
        selected = select(parsed)
        acquire_native(parsed, selected)
        return prepare_selected(parsed, selected)
    return 0


def main(argv):
    if not argv or argv[0] in ("-h","--help"):
        print(USAGE)
        return 0
    action,*options=argv
    if action == "reader":
        parser = argparse.ArgumentParser(prog="zarya.py reader", allow_abbrev=False)
        parser.add_argument("--preview", action="store_true")
        parser.add_argument("--prefix", type=Path)
        parser.add_argument("file")
        args = parser.parse_args(options)
        if args.preview and args.prefix is None:
            parser.error("--preview requires --prefix pointing to a trusted installation")
        posix = args.preview or not windows_native()
        exe = client_executable((args.prefix or CLIENT).expanduser(), preview=posix)
        with preview_interrupts(posix):
            return subprocess.call([str(exe), "--reader", args.file])
    if action == "setup" and "--preview" in options:
        import posix_setup
        return posix_setup.main(options)
    if action in ("check", "demo", "doctor") and ("--preview" in options or not windows_native()):
        import posix_setup
        return posix_setup.check(action, options, default_prefix=CLIENT)
    if action=="app":
        import onboard
        parser = argparse.ArgumentParser(prog="zarya.py app", allow_abbrev=False)
        parser.add_argument("--prefix", type=Path, default=CLIENT)
        parser.add_argument("--check", action="store_true")
        args = parser.parse_args(options)
        return onboard.start(args.prefix.expanduser().resolve(),run_client,["--check"] if args.check else [])
    if action in ("doctor", "demo", "check") and windows_native():
        import native_check
        return native_check.main(action, options)
    if action in ("setup", "build"):
        return native_build(action, options)
    if action not in ("plan","prepare","serve","bench","run"):
        raise ValueError(USAGE)
    client=[]
    if action=="run" and "--" in options:
        separator=options.index("--")
        options,client=options[:separator],options[separator+1:]
    parser=cli.parser()
    parser.prog=f"zarya.py {action}"
    parser.set_defaults(prefix=CLIENT)
    if action=="run":
        parser.add_argument("--preview", action="store_true", help="Use the POSIX Blood client at --prefix")
        parser.set_defaults(port=0, prefix=None)
    a=parser.parse_args(["serve" if action=="run" else action,*options])
    if action == "run":
        if a.preview and a.prefix is None:
            parser.error("--preview requires --prefix pointing to a trusted installation")
        a.preview = a.preview or not windows_native()
        a.prefix = (a.prefix or CLIENT).expanduser().resolve()
    paths(a)
    if action=="run":
        return run(a,client)
    if a.action!="plan" and a.library and a.download and getattr(a,"managed_model",False):
        acquire_native(a,select(a))
    return cli.run(a)


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,RuntimeError,ValueError,subprocess.CalledProcessError) as error:
        sys.exit(str(error))
