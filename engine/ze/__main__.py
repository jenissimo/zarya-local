"""Run one local Muse Glimmer engine. No external endpoint or model server required."""
import argparse
import contextlib
from dataclasses import replace
import json
from pathlib import Path
import sys

from . import MODEL, __version__
from . import plan, portable, native
from .gguf import profile
from .measure import Monitor, exercise
from .bench import TASKS
from .server import Server
from .session import Session


def parser():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("action",choices=["plan","prepare","serve","bench"])
    p.add_argument("--backend",choices=("auto","native","cuda","metal"),default="auto")
    p.add_argument("--library",type=Path,help="Trusted local Glimmer library built with native/build.py")
    p.add_argument("--library-sha256")
    p.add_argument("--model",type=Path,help="Pinned Meta INT4 directory for native Glimmer")
    p.add_argument("--target",choices=("auto","INT4","IQ3_XXS","IQ3_S","IQ2_XS","W2"),default="auto")
    p.add_argument("--draft",choices=("auto","off","META","L3","Q4_K"),default="auto")
    p.add_argument("--context",type=int,choices=plan.WINDOWS)
    p.add_argument("--target-path",type=Path,help="Explicit GGUF or compact rank26 directory")
    p.add_argument("--draft-path",type=Path,help="Explicit GGUF or Meta assistant directory")
    p.add_argument("--cache",type=Path,default=portable.CACHE)
    p.add_argument("--download",action="store_true",help="Permit missing public GGUFs and portable runtime downloads")
    p.add_argument("--vision",action="store_true",help="Enable local inline images (native only)")
    p.add_argument("--vector",type=Path)
    p.add_argument("--vector-meta",type=Path)
    p.add_argument("--device",type=int,default=0)
    p.add_argument("--port",type=int,default=18198)
    p.add_argument("--no-reuse",action="store_true")
    p.add_argument("--prefix",type=Path,help="Installed Zarya folder with zarya.exe or zarya")
    p.add_argument("--task",action="append",choices=TASKS)
    p.add_argument("--cycles",type=int,default=1)
    p.add_argument("--single",action="store_true",help="One arm instead of testing both prefix policies")
    p.add_argument("--seconds",type=int,default=120)
    p.add_argument("--out",type=Path,help="Write a new benchmark report")
    p.add_argument("--pause",type=Path,help="Stop before the next task if this marker exists")
    return p


def native_config(a, p):
    if not a.model or not a.library:
        raise ValueError("Choose --model and --library for native Glimmer")
    if p.target=="W2" and not a.target_path:
        raise ValueError("Supply a verified rank26 directory as --target-path")
    if p.target=="INT4" and a.target_path or not p.draft and a.draft_path:
        raise ValueError("Unexpected weights path")
    def get(key,path):
        if not path and key in ("IQ3_S","IQ3_XXS","Q4_K","L3"):
            return portable.models.acquire(a.cache/"gguf",profile(key),download=a.download)
        return path
    return native.Config(a.library,a.model,p.target,p.draft,get(p.target,a.target_path),
                         get(p.draft,a.draft_path),p.context,p.pool_mb,a.device,a.vector,
                         a.vector_meta,a.vision,a.library_sha256)


def config(a,p):
    if p.backend=="native":
        return native_config(a,p)
    if a.library or a.model or a.vector or a.vector_meta or a.library_sha256:
        raise ValueError("Native paths were supplied for a portable backend")
    return portable.Config(p.backend,p.target,p.draft,p.context,a.device,MODEL,a.cache,
                           target_path=a.target_path,draft_path=a.draft_path)


def guard(p):
    d=plan.detect(p.device.index)
    if (d.arch,d.name)!=(p.device.arch,p.device.name) or not replace(p,device=d).fits:
        raise RuntimeError("Available memory or hardware changed. Replan before loading.")


def run(a):
    if a.device<0 or a.device>63 or not (1<=a.cycles<=50 and 1<=a.seconds<=3600):
        raise ValueError("Invalid device, cycle count or time limit")
    if a.action=="bench":
        if not a.prefix or not a.out or a.out.exists() or not a.out.parent.is_dir():
            raise ValueError("Use --prefix and a new --out path under an existing directory")
        if not a.single and a.no_reuse:
            raise ValueError("Paired runs test both settings. Use --single with --no-reuse")
    if a.pause and a.pause.exists():
        raise InterruptedError("Stop marker present")
    if a.draft_path and a.draft in ("auto","off"):
        raise ValueError("Specify --draft for a draft path")
    if a.target_path and a.target=="auto":
        raise ValueError("Specify --target for a target path")
    device=plan.detect(a.device)
    p=plan.choose(device,backend=a.backend,target=a.target,draft=None if a.draft=="off" else a.draft,
                  context=a.context,vision=a.vision,native_available=bool(a.library and a.model))
    print(json.dumps(p.json(),ensure_ascii=False,indent=2),flush=True)
    if a.action=="plan":
        return 0
    cfg=config(a,p)
    if a.action=="prepare":
        if p.backend=="native":
            native.checked_environment(cfg)
        else:
            portable.prepare(cfg,download=a.download)
        print("Files verified, no inference performed.")
        return 0
    if p.backend=="native":
        manager=native.open_native(cfg)
    else:
        manager=portable.serve(cfg,download=a.download,before_start=lambda:guard(p))
    with (Monitor(device) if a.action=="bench" else contextlib.nullcontext()) as monitor:
        with manager as backend:
            session=Session(backend,p,reuse=not a.no_reuse)
            print(json.dumps(session.describe()),flush=True)
            if a.action=="serve":
                with Server(session,a.port) as server:
                    print(f"Zarya Engine {__version__}  http://127.0.0.1:{server.server_port}/v1",flush=True)
                    server.serve_forever()
                return 0
            ready=len(monitor.rows)
            rows=exercise(session,a.prefix,a.task or TASKS,a.seconds,a.cycles,monitor,a.pause,not a.single)
            report=dict(engine_version=__version__,plan=p.json(),load_s=backend.load_s,
                        identity=session.identity,load_memory=monitor.report(0,ready),runs=rows)
    report["memory"]=monitor.report()
    with a.out.open("x",encoding="utf8") as f:
        json.dump(report,f,indent=2,allow_nan=False)
        f.write("\n")
    print(json.dumps(report["memory"]))
    return 0 if all(row["passed"] for row in rows) else 1


if __name__=="__main__":
    try:
        sys.exit(run(parser().parse_args()))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,ValueError,RuntimeError) as error:
        sys.exit(str(error))
