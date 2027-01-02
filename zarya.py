# SPDX-License-Identifier: Apache-2.0
"""Single source-tree entry point for Zarya and its local engine."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import stat
import signal
import subprocess
import sys

if __name__ == "__main__" and sys.version_info < (3, 11):
    sys.exit("Zarya requires Python 3.11+. For Apple Silicon inference use native arm64 "
             "Python 3.11.1+ and follow docs/UNIFIED.md.")

ROOT = Path(__file__).resolve().parent
CLIENT = ROOT / "out" / "zarya"
ENGINE = ROOT / "engine"
PROGRAM = "zarya.exe" if os.name == "nt" else "zarya"
sys.path[:0] = [str(ENGINE),str(ROOT/"tools")]
from ze import MODEL, __main__ as cli
from ze import metal, native, plan, portable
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
  python3 zarya.py app --check               Apple Silicon environment and model inventory, offline
  python zarya.py check --offline            Check an installed client
  python zarya.py plan                       Inspect hardware, no download
  python zarya.py prepare --download         Verify or install selected engine assets
  python zarya.py ask "Question" [--image FILE] [--gpu-layers N]
                                             Local Apple CPU or hybrid answer, no tools or server
  python zarya.py ask "Question" --backend tcq [--image FILE]
                                             Experimental TCQ2 with CPU image encoding on Apple Silicon
  python zarya.py ask "Question" --backend tcq --draft MLX4 --stats
                                             Experimental TCQ2 text with a 4-bit DFlash2 drafter
  python zarya.py plan --backend tcq --tcq-resident
                                             Check memory for all TCQ2 layers without a drafter
  python zarya.py plan --backend tcq --tcq-mapped
                                             Check memory for file-backed TCQ2 layers without a drafter
  python zarya.py run [engine options] -- [client arguments]
  python3 zarya.py run [engine options] -- --protect -p "Task"
                                             macOS client in a trusted project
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
    allow = {"ZARYA_BASH", "ZARYA_LANG", "ZARYA_HOME", "ZARYA_PROTECT", "ZARYA_NO_SESSION",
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
        if "--chat" in args or (preview and "--read-only" in args):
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
    cli.validate_tcq_options(a)
    if (a.backend in cli.APPLE_BACKENDS or a.backend=="cuda" or a.target=="TCQ2"
            or (a.backend=="auto" and a.gpu_layers)):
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
    cli.validate_tcq_options(a)
    if not 0<=a.device<64:
        raise ValueError("Invalid GPU index")
    p = plan.choose(plan.detect(a.device),backend=a.backend,target=a.target,
                    draft=None if a.draft=="off" else a.draft,context=a.context,
                    vision=a.vision,native_available=bool(a.library and a.model),gpu_layers=a.gpu_layers)
    return cli.tcq_placement(a, p)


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
    elif profile.backend in cli.APPLE_BACKENDS:
        metal.prepare(cfg, download=args.download)
    else:
        portable.prepare(cfg, download=args.download)
    print("Files verified, no inference performed.")
    return 0


def backend_label(p):
    if p.backend == "tcq":
        if p.tcq_mapped:
            if p.tcq_window:
                return f"tcq ({p.tcq_mapped_layers} persistent layers, remaining layers windowed, experimental)"
            if p.tcq_mapped_layers != plan.TCQ_LAYERS:
                return f"tcq ({p.tcq_mapped_layers}/{plan.TCQ_LAYERS} layers mapped, experimental)"
            return "tcq (mapped, experimental)"
        return "tcq (resident, experimental)" if p.tcq_resident else "tcq (experimental)"
    if p.backend != "hybrid":
        return p.backend
    unit = "layer" if p.gpu_layers == 1 else "layers"
    return f"hybrid ({p.gpu_layers} GPU {unit})"


def mac_check(options):
    """Inspect the selected Apple text profile without importing MLX or opening weights."""
    from importlib import metadata
    from ze import gguf, tcq_files, tcq_mapped
    from ze.runtime.assets import RESERVE, ROOT as engine_root, _status

    parser = argparse.ArgumentParser(prog="zarya.py app", description=mac_check.__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="Default on macOS. No downloads or inference.")
    parser.add_argument("--prefix", type=Path, default=CLIENT)
    parser.add_argument("--cache", type=Path, default=metal.CACHE)
    parser.add_argument("--backend", choices=("cpu", "tcq"), default="cpu")
    parser.add_argument("--draft", choices=("off", "MLX4"), default="off")
    cli.tcq_options(parser)
    a = parser.parse_args(options)
    decode = cli.tcq_decode_options(a, False)
    print("Apple Silicon check only. No downloads, model loading or inference.")
    release = platform.mac_ver()[0]
    print(f"Python {platform.python_version()} ({platform.machine()})   macOS {release}")
    if (sys.version_info < (3, 11, 1) or platform.machine() != "arm64" or
            tuple(int(x) for x in release.split(".")[:2] if x.isdigit()) < (26, 2)):
        print("Local inference requires macOS 26.2+ and native arm64 Python 3.11.1+.")
    from posix_setup import preview_executable

    try:
        preview_executable(a.prefix)
    except ValueError:
        setup = ["python3", "zarya.py", "setup"]
        if a.prefix.exists():
            print("Choose a new installation directory with --prefix and use it with run.")
            setup += ["--prefix", "out/new-client"]
        elif a.prefix != CLIENT:
            setup += ["--prefix", str(a.prefix)]
        print("Client missing or incomplete. The ask command needs no client.")
        print("Prepare the Blood objects and LuaJIT inputs described in core/posix/README.md.")
        print("With Xcode Command Line Tools, run " + shlex.join(setup))
    else:
        print(f"Client found at {a.prefix}. From a trusted project use run [options] -- --read-only.")
    packages = (("mlx", metal.MLX_VERSION), ("mlx-kquant", metal.KQUANT_VERSION), ("gmlx", metal.GMLX_VERSION))
    missing = []
    for name, pin in packages:
        try:
            found = metadata.version(name)
        except metadata.PackageNotFoundError:
            found = "missing"
        if found != pin:
            missing.append(f"{name}=={pin} (found {found})")
    if missing:
        print("Required runtime packages   " + ", ".join(missing))
        print("Create a virtual environment with python3 -m venv .venv if needed.")
        print("Then run .venv/bin/python -m pip install -r engine/requirements.txt and use .venv/bin/python.")
    else:
        print("MLX, mlx-kquant and gmlx package versions match.")
    try:
        device = plan.detect()
        draft = None if a.draft == "off" else a.draft
        p = cli.tcq_placement(a, plan.choose(device, backend=a.backend, draft=draft))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot read Mac hardware or memory using sysctl and vm_stat. "
                         "Retry from a local terminal with access to those commands.") from exc
    print(f"{device.name}   RAM {p.device.host_free} / {device.host_total} MiB available")
    print(f"{backend_label(p)} / {p.target} / {p.draft or 'off'} / {p.context} tokens")
    if p.draft:
        print(f"Verification block {decode['draft_block']} rows")
    if p.backend == "tcq":
        print("Experimental Metal profile. A previous GPU test coincided with a kernel panic. Save your work.")
        files = [("tcq2", spec) for spec in tcq_files.FILES]
        if p.draft:
            files.append(("dflash2-mlx4", tcq_files.DRAFT))
    else:
        files = [("gguf", gguf.profile(p.target))]
    packs = []
    if p.tcq_mapped:
        packs.append(("tcq2", tcq_mapped.PACK))
        if p.draft:
            packs.append(("dflash2-mlx4", tcq_mapped.DRAFT_PACK))

    def needed(folder, spec):
        directory = a.cache / folder
        _status(directory)
        if directory.resolve().is_relative_to(engine_root):
            raise ValueError("Choose a cache outside the source checkout.")
        path = directory / spec.filename
        info = _status(path)
        if not info:
            return spec.size
        if not stat.S_ISREG(info.st_mode) or info.st_size != spec.size:
            raise ValueError(f"Unexpected file type or size at {path}")
        return 0

    _status(a.cache)
    download = sum(needed(*entry) for entry in files)
    extra = sum(needed(*entry) for entry in packs)
    print(f"Cache {a.cache} (file sizes only, no checksum verification)")
    print(f"Missing downloads up to {download:,} bytes   Local files to build {extra:,} bytes")
    if download or extra:
        volume = next(path for path in (a.cache, *a.cache.parents) if path.exists())
        free = shutil.disk_usage(volume).free
        budget = download + extra + ((4 << 30) if extra else RESERVE)
        print(f"Disk space including reserve   up to {budget:,} bytes needed   {free:,} bytes free")
        if free < budget:
            print("Disk space may be insufficient. Check partial downloads or choose a larger volume with --cache.")
    command = [".venv/bin/python" if missing else sys.executable, "zarya.py", "prepare"]
    if download:
        command.append("--download")
    if not any(arg == "--backend" or arg.startswith("--backend=") for arg in options):
        command.extend(["--backend", a.backend])
    command.extend(arg for arg in options if arg != "--check")
    print("To prepare this profile from the repository root, review docs/UNIFIED.md and run")
    print(shlex.join(command))
    return 0


def run(a, args):
    if a.slots != 1:
        raise ValueError("Use serve --slots to start a batched engine")
    # Resolve the selected installation before downloads or model loading.
    client_executable(a.prefix, preview=a.preview)
    if a.preview and not args:
        args = ["--read-only"]
    if a.draft_path and a.draft in ("auto","off") or a.target_path and a.target=="auto":
        raise ValueError("Set an explicit profile for a supplied GGUF path")
    p = select(a)
    print(f"Zarya Engine · {backend_label(p)} / {p.target} / {p.draft or 'off'} · {p.context} tokens", flush=True)
    acquire_native(a,p)
    cfg=cli.config(a,p)
    if p.backend=="native":
        runtime = native.open_native(cfg)
    elif p.backend in cli.APPLE_BACKENDS:
        runtime = metal.open_apple(cfg,download=a.download)
    else:
        runtime = portable.serve(cfg,download=a.download,before_start=lambda:cli.guard(p))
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


def ask(argv):
    """Submit a plain question locally, without launching the agent or a server."""
    parser = argparse.ArgumentParser(prog="zarya.py ask", description=ask.__doc__, allow_abbrev=False)
    parser.add_argument("prompt")
    parser.add_argument("--backend", choices=("cpu", "hybrid", "tcq"), help=cli.TCQ_HELP)
    cli.gpu_layers_option(parser)
    parser.add_argument("--draft", choices=("off", "MLX4"), default="off",
                        help="Enable experimental DFlash2 with --backend tcq --draft MLX4")
    cli.tcq_options(parser)
    parser.add_argument("--image", action="append", type=Path, default=[], help="Repeat for multiple images")
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--stats", action="store_true",
                        help="Print timings and token counts as JSON on stderr")
    parser.add_argument("--cache", type=Path, default=metal.CACHE)
    args = parser.parse_args(argv)
    options = cli.tcq_decode_options(args, bool(args.image))
    if args.backend == "tcq" and args.gpu_layers:
        raise ValueError("--backend tcq does not support --gpu-layers")
    if not args.prompt.strip() or not 1 <= args.max_tokens < 4096 or len(args.image) > 8:
        raise ValueError("Expected a question, 1–4095 output tokens and up to eight images")
    parts = []
    for path in args.image:
        mime = path.suffix.lower().lstrip(".")
        if mime not in ("png", "jpeg", "jpg", "webp", "gif", "bmp") or not path.is_file():
            raise ValueError(f"Expected a local image file: {path}")
        with path.open("rb") as f:
            raw = f.read(9_000_001)
        if len(raw) > 9_000_000:
            raise ValueError("Image too large for inline input")
        url = f"data:image/{mime};base64," + base64.b64encode(raw).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": url}})
    parts.append({"type": "text", "text": args.prompt})
    messages = [{"role": "user", "content": parts if args.image else args.prompt}]
    backend_name = args.backend or ("hybrid" if args.gpu_layers else "cpu")
    p = plan.choose(plan.detect(), backend=backend_name, target="auto",
                    draft=None if args.draft=="off" else args.draft,
                    gpu_layers=args.gpu_layers, vision=bool(args.image))
    p = cli.tcq_placement(args, p)
    cli.guard_apple_execution(p, backend_name, args)
    cfg = metal.Config(backend=p.backend, target=p.target, context=p.context, cache=args.cache,
                       vision=bool(args.image), direct_answer=True, gpu_layers=p.gpu_layers, **options)
    def report(msg):
        print(msg, file=sys.stderr, flush=True)
    if p.backend in ("hybrid", "tcq"):
        report(f"Zarya Engine · {backend_label(p)} / {p.target} / {p.draft or 'off'}")
    with metal.open_apple(cfg, report=report) as backend:
        session = Session(backend, p)
        request = dict(model=MODEL, messages=messages, temperature=0, reasoning_effort="low",
                       max_tokens=args.max_tokens)
        for event in session.run(request):
            for choice in event["choices"]:
                if content := choice["delta"].get("content"):
                    print(content, end="", flush=True)
        print()
        if backend.last["finish"] == "length":
            report("Answer reached --max-tokens")
        if args.stats:
            info = backend.last
            elapsed = info["elapsed_s"] - info["first_s"]
            steps = info["completion"] - 1
            rate = round(steps / elapsed, 3) if steps > 0 and elapsed > 0 else None
            stats = dict(backend=p.backend, target=p.target, **p.layer_placement(info.get("cached_layers", 0)),
                         prompt=info["prompt"], completion=info["completion"],
                         first_s=round(info["first_s"], 3), decode_tps=rate,
                         elapsed_s=round(info["elapsed_s"], 3))
            for key in ("cached_layers", "copied_bytes", "mapped_bytes", "drafted", "accepted", "verified",
                        "prefill_rows", "prefill_passes", "prefill_s",
                        "verification_rows", "draft_block", "mlx_peak_mib", "swap_growth_mib",
                        "draft_mapped_bytes", "window_bytes", "embedding_warm_s",
                        "decode_pageins", "decode_read_bytes"):
                if key in info:
                    stats[key] = info[key]
            if args.image:
                stats.update(image_tokens=info["image_tokens"], images_encoded=info["images_encoded"])
            report(json.dumps(stats))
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
    if action=="ask":
        return ask(options)
    if action=="app":
        if sys.platform == "darwin":
            return mac_check(options)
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
