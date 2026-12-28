# SPDX-License-Identifier: Apache-2.0
"""Single source-tree entry point for Zarya and its local engine."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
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

  python zarya.py setup [--offline]          Build the Rust client and test without weights
  python zarya.py setup --download           Build the client and provision the selected model
  python zarya.py app [--check]              Windows first run for an installed client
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
"""


def client_env(port, context):
    # Do not inherit an unrelated endpoint, model, Lua path or saved engine.
    allow = {"ZARYA_BASH", "ZARYA_LANG", "ZARYA_HOME", "ZARYA_PROTECT",
             "ZARYA_REQUIRE_SANDBOX", "ZARYA_STREAM_TIMEOUT"}
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("ZARYA_") or k.upper() in allow}
    env.update(ZARYA_URL=f"http://127.0.0.1:{port}/v1", ZARYA_MODEL=MODEL, ZARYA_CONTEXT=str(context))
    return env


def run_client(session, prefix, args, port=0, *, cwd=None, bash=None):
    """HTTP handlers, model initialization and inference stay on one thread."""
    exe = prefix.resolve() / PROGRAM
    if not exe.is_file():
        raise ValueError("Build the client first: python zarya.py setup")
    if any(s in ("-m","--model") or s.startswith("--model=") for s in args):
        raise ValueError("This launcher controls the local model")
    with Server(session, port) as server:
        server.timeout = .15
        env = client_env(server.server_port, session.plan.context)
        if "--chat" in args:
            env.pop("ZARYA_PROTECT",None)
        if bash is not None:
            env["ZARYA_BASH"]=str(bash)
        child = subprocess.Popen([str(exe), *args],env=env,cwd=cwd)
        try:
            while child.poll() is None:
                server.handle_request()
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


def run(a, args):
    if not (a.prefix/PROGRAM).is_file():
        raise ValueError("Run python zarya.py setup before starting the local client")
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
        return run_client(session,a.prefix,args,a.port)


def main(argv):
    if not argv or argv[0] in ("-h","--help"):
        print(USAGE)
        return 0
    action,*options=argv
    if action=="app":
        import onboard
        return onboard.start(CLIENT,run_client,options)
    if action=="setup" and "--download" in options:
        # Keep a single profile selection for provisioning and interactive use.
        parsed=cli.parser().parse_args(["prepare",*options])
        paths(parsed)
        selected=select(parsed)
        code=main(["setup","--prefix",str(parsed.prefix or CLIENT)])
        if code:
            return code
        acquire_native(parsed,selected)
        return cli.run(parsed)
    if action in ("setup","check","demo","doctor","build"):
        return subprocess.call([sys.executable,"-B",str(ROOT/"tools/project.py"),action,*options])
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
        parser.set_defaults(port=0)
    a=parser.parse_args(["serve" if action=="run" else action,*options])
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
