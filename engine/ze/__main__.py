"""Run one local Muse Glimmer engine. No external endpoint or model server required."""
import argparse
import contextlib
from dataclasses import replace
import json
from pathlib import Path
import sys

from . import MODEL, __version__
from . import plan, portable, native, metal
from .gguf import profile
from .measure import Monitor, exercise
from .bench import TASKS
from .server import BatchServer, Server
from .session import Session


APPLE_BACKENDS = ("cpu", "hybrid", "metal", "tcq")
TCQ_HELP = "Use --backend tcq for experimental TCQ2 inference on Apple Silicon. Images are encoded on CPU."


def gpu_layers_option(parser):
    parser.add_argument("--gpu-layers", type=int, default=0, metavar="N",
                        help="Run the first N Apple decoder layers on Metal and the rest on CPU "
                             "(default 0). Experimental, a GPU panic may reboot macOS.")


def tcq_options(parser):
    parser.add_argument("--draft-block-size", type=int, choices=plan.TCQ_DRAFT_BLOCKS,
                        help="Verification rows including the anchor for --draft MLX4 (default 4). "
                             "8 uses experimental matrix products with different FP32 rounding.")
    parser.add_argument("--tcq-cache-layers", type=int, metavar="N",
                        help="Cache up to N TCQ2 layers as memory allows (0 to 52, default 0). Text only.")
    parser.add_argument("--tcq-resident", action="store_true",
                        help="Require all TCQ2 decoder layers resident. Experimental, text only, no drafter.")
    parser.add_argument("--tcq-mapped", action="store_true",
                        help="Map TCQ2 decoder layers directly from disk. Pages may be evicted. "
                             "Experimental, text only, optional --draft MLX4.")
    parser.add_argument("--tcq-mapped-layers", type=int, metavar="N",
                        help="With --tcq-mapped, map the first N decoder layers and stream the rest "
                             f"(1 to {plan.TCQ_LAYERS}, default {plan.TCQ_LAYERS}).")
    parser.add_argument("--tcq-window", action="store_true",
                        help="Experimental direct Metal access to the remaining decoder layers, "
                             "one layer in flight. Requires a mapped prefix and MLX4.")
    parser.add_argument("--tcq-warm-embeddings", action="store_true",
                        help="With all decoder layers mapped and no drafter, read the entire input table "
                             "after the first forward pass")


def tcq_decode_options(a, vision):
    """Validate explicit Apple acceleration options before touching any weights."""
    mlx4 = a.draft == "MLX4"
    if a.tcq_window and (not mlx4 or not a.tcq_mapped or a.tcq_mapped_layers in (None, plan.TCQ_LAYERS)):
        raise ValueError("--tcq-window requires --tcq-mapped --tcq-mapped-layers 1..51 and --draft MLX4")
    if a.tcq_mapped_layers is not None:
        if a.backend != "tcq" or not a.tcq_mapped:
            raise ValueError("--tcq-mapped-layers requires --backend tcq --tcq-mapped")
        if not 1 <= a.tcq_mapped_layers <= plan.TCQ_LAYERS:
            raise ValueError(f"--tcq-mapped-layers must be between 1 and {plan.TCQ_LAYERS}")
        if a.tcq_warm_embeddings and a.tcq_mapped_layers != plan.TCQ_LAYERS:
            raise ValueError("--tcq-warm-embeddings requires all decoder layers to be mapped")
    if a.tcq_warm_embeddings and not a.tcq_mapped:
        raise ValueError("--tcq-warm-embeddings requires --tcq-mapped")
    if a.tcq_warm_embeddings and mlx4:
        raise ValueError("--tcq-warm-embeddings cannot be combined with --draft MLX4")
    if a.tcq_resident and a.tcq_mapped:
        raise ValueError("--tcq-resident and --tcq-mapped are mutually exclusive")
    if a.tcq_resident or a.tcq_mapped:
        mode = "--tcq-resident" if a.tcq_resident else "--tcq-mapped"
        if a.backend != "tcq":
            raise ValueError(f"{mode} requires --backend tcq")
        if vision or a.tcq_cache_layers is not None:
            raise ValueError(f"{mode} requires text only, without --tcq-cache-layers")
        if a.tcq_resident and a.draft not in ("auto", "off"):
            raise ValueError("--tcq-resident does not support a drafter")
    if (mlx4 or a.draft_block_size is not None or a.tcq_cache_layers is not None) and a.backend != "tcq":
        raise ValueError("--draft MLX4, --draft-block-size and --tcq-cache-layers require --backend tcq")
    if a.draft_block_size is not None and not mlx4:
        raise ValueError("--draft-block-size requires --draft MLX4")
    if a.tcq_cache_layers is not None and not 0 <= a.tcq_cache_layers <= plan.TCQ_LAYERS:
        raise ValueError(f"--tcq-cache-layers must be between 0 and {plan.TCQ_LAYERS}")
    if vision and (mlx4 or a.tcq_cache_layers is not None):
        raise ValueError("--draft MLX4 and --tcq-cache-layers require text-only input")
    options = dict(draft_block=(a.draft_block_size or 4) if mlx4 else 0,
                   tcq_cache=a.tcq_cache_layers or 0)
    if a.tcq_resident:
        options["tcq_resident"] = True
    if a.tcq_mapped:
        options["tcq_mapped"] = True
        options["tcq_window"] = a.tcq_window
        options["tcq_mapped_layers"] = a.tcq_mapped_layers or plan.TCQ_LAYERS
        options["tcq_warm_embeddings"] = a.tcq_warm_embeddings
    return options


def tcq_placement(a, p):
    """Apply the requested TCQ2 placement and its admission checks."""
    if a.tcq_resident:
        return plan.resident(p)
    if a.tcq_mapped:
        return plan.mapped(p, warm_embeddings=a.tcq_warm_embeddings,
                           layers=a.tcq_mapped_layers or plan.TCQ_LAYERS, window=a.tcq_window)
    return p


def parser():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("action",choices=["plan","prepare","serve","bench"])
    p.add_argument("--backend",choices=("auto","native","cuda",*APPLE_BACKENDS),default="auto",help=TCQ_HELP)
    gpu_layers_option(p)
    tcq_options(p)
    p.add_argument("--library",type=Path,help="Trusted local Glimmer library built with native/build.py")
    p.add_argument("--library-sha256")
    p.add_argument("--model",type=Path,help="Pinned Meta INT4 directory for native Glimmer")
    p.add_argument("--target",choices=("auto","INT4","IQ3_XXS","IQ3_S","IQ2_XS","W2","TCQ2"),default="auto")
    p.add_argument("--draft",choices=("auto","off","META","L3","Q4_K","MLX4"),default="auto",
                   help="Select a drafter. MLX4 enables experimental DFlash2 for TCQ2 text only.")
    p.add_argument("--context",type=int,choices=plan.WINDOWS)
    p.add_argument("--target-path",type=Path,help="Explicit GGUF or compact rank26 directory")
    p.add_argument("--draft-path",type=Path,help="Explicit GGUF or Meta assistant directory")
    p.add_argument("--cache",type=Path,default=portable.CACHE)
    p.add_argument("--download",action="store_true",help="Permit missing model files and portable runtime downloads")
    p.add_argument("--vision",action="store_true",help="Enable local inline images (native CUDA or Apple CPU/hybrid/TCQ)")
    p.add_argument("--direct-answer",action="store_true",
                   help="Prefill Muse's answer channel on Apple Silicon for requests without tools")
    p.add_argument("--vector",type=Path)
    p.add_argument("--vector-meta",type=Path)
    p.add_argument("--device",type=int,default=0)
    p.add_argument("--port",type=int,default=18198)
    p.add_argument("--slots", type=int, default=1, metavar="N",
                   help="Serve up to 16 isolated native text requests with batched decoding")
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
                         a.vector_meta,a.vision,a.library_sha256,slots=a.slots)


def validate_tcq_options(a):
    options = tcq_decode_options(a, a.vision)
    if a.target == "TCQ2" and a.backend != "tcq":
        raise ValueError("TCQ2 requires an explicit --backend tcq")
    if a.backend == "tcq":
        if a.library or a.model or a.vector or a.vector_meta or a.library_sha256:
            raise ValueError("--backend tcq does not accept native CUDA paths")
        if a.target not in ("auto", "TCQ2") or a.target_path:
            raise ValueError("--backend tcq requires TCQ2 from the cache and does not support --target-path")
        if a.gpu_layers or a.draft not in ("auto", "off", "MLX4") or a.draft_path:
            raise ValueError("--backend tcq accepts only the cached MLX4 drafter and no --gpu-layers")
    return options


def guard_apple_execution(p, backend, args):
    if "tcq" in (p.backend, backend):
        if p.backend != backend or p.target != "TCQ2" or args.gpu_layers or p.gpu_layers:
            raise ValueError("TCQ2 execution requires an explicit --backend tcq matching the plan")
        if p.draft != ("MLX4" if args.draft == "MLX4" else None):
            raise ValueError("TCQ2 drafter must match the explicit --draft selection")
        for name in ("tcq_resident", "tcq_mapped", "tcq_warm_embeddings", "tcq_window"):
            if getattr(p, name) != getattr(args, name):
                raise ValueError(f"TCQ2 plan must match the explicit --{name.replace('_', '-')} selection")
        if args.tcq_mapped and p.tcq_mapped_layers != (args.tcq_mapped_layers or plan.TCQ_LAYERS):
            raise ValueError("TCQ2 plan must match the explicit --tcq-mapped-layers selection")
    if p.backend == "metal" and backend != "metal":
        raise ValueError("Automatic Metal execution disabled after a GPU kernel panic. "
                         "Experimental --backend metal may reboot macOS. See docs/METAL.md.")
    if p.backend == "hybrid" and (backend not in ("auto", "hybrid") or
                                  args.gpu_layers <= 0 or args.gpu_layers != p.gpu_layers):
        raise ValueError("Hybrid execution requires an explicit --gpu-layers N matching the plan")


def config(a,p):
    options = validate_tcq_options(a)
    if a.action != "prepare" or "tcq" in (p.backend, a.backend):
        guard_apple_execution(p, a.backend, a)
    if a.direct_answer and p.backend not in APPLE_BACKENDS:
        raise ValueError("--direct-answer requires an Apple Silicon backend")
    if p.backend=="native":
        return native_config(a,p)
    if a.library or a.model or a.vector or a.vector_meta or a.library_sha256:
        raise ValueError("Native paths were supplied for a portable backend")
    if p.backend in APPLE_BACKENDS:
        if (p.draft and p.backend != "tcq") or a.draft_path:
            raise ValueError("Apple Silicon supports only the cached TCQ2 MLX4 drafter")
        return metal.Config(target=p.target,context=p.context,cache=a.cache,
                            target_path=a.target_path,index=a.device,backend=p.backend,vision=a.vision,
                            direct_answer=a.direct_answer,gpu_layers=p.gpu_layers,**options)
    return portable.Config(p.backend,p.target,p.draft,p.context,a.device,MODEL,a.cache,
                           target_path=a.target_path,draft_path=a.draft_path)


def guard(p):
    d=plan.detect(p.device.index)
    if (d.arch,d.name)!=(p.device.arch,p.device.name) or not replace(p,device=d).fits:
        raise RuntimeError("Available memory or hardware changed. Replan before loading.")


def run(a):
    options = validate_tcq_options(a)
    if a.device<0 or a.device>63 or not (1<=a.cycles<=50 and 1<=a.seconds<=3600):
        raise ValueError("Invalid device, cycle count or time limit")
    if not 1 <= a.slots <= 16 or (a.slots > 1 and (
        a.action != "serve" or a.backend != "native" or a.vision or a.vector or a.vector_meta
    )):
        raise ValueError("--slots 2..16 requires native serve with text and no steering")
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
                  context=a.context,vision=a.vision,native_available=bool(a.library and a.model),
                  gpu_layers=a.gpu_layers)
    p = tcq_placement(a, p)
    if a.slots > 1:
        pool = plan.native_pool_mb(p.context, p.draft, a.slots)
        kv = plan.mib(pool * 10**6)
        p = replace(p, pool_mb=pool, kv_mib=kv, peak_device_mib=p.peak_device_mib + kv - p.kv_mib)
        if not p.fits:
            raise ValueError("Insufficient free memory for the requested native slots")
    details = p.json(draft_block=options.get("draft_block", 0))
    if a.slots > 1:
        details["slots"] = a.slots
    if p.backend == "tcq":
        details.update(options)
        if options["tcq_cache"]:
            details["tcq_weight_limit_mib"] = p.tcq_weight_limit_mib
        mode = " (resident)" if p.tcq_resident else ""
        if p.tcq_mapped:
            mode = f" ({p.tcq_mapped_layers}/{plan.TCQ_LAYERS} layers mapped)"
            if p.tcq_window:
                mode = f" ({p.tcq_mapped_layers} persistent layers, remaining layers windowed)"
        print(f"Experimental TCQ2 inference on Apple Silicon{mode}.", file=sys.stderr, flush=True)
    print(json.dumps(details,ensure_ascii=False,indent=2),flush=True)
    if a.action=="plan":
        return 0
    cfg=config(a,p)
    if a.action=="prepare":
        if p.backend=="native":
            native.checked_environment(cfg)
        elif p.backend in APPLE_BACKENDS:
            metal.prepare(cfg,download=a.download)
        else:
            portable.prepare(cfg,download=a.download)
        print("Files verified, no inference performed.")
        return 0
    if p.backend=="native":
        manager=native.open_native(cfg)
    elif p.backend in APPLE_BACKENDS:
        manager=metal.open_apple(cfg,download=a.download)
    else:
        manager=portable.serve(cfg,download=a.download,before_start=lambda:guard(p))
    with (Monitor(device) if a.action=="bench" else contextlib.nullcontext()) as monitor:
        with manager as backend:
            if a.slots > 1:
                from .batch import Scheduler
                with BatchServer(Scheduler(backend, p), a.port) as server:
                    print(json.dumps(server.health()), flush=True)
                    print(f"Zarya Engine {__version__}  http://127.0.0.1:{server.server_port}/v1", flush=True)
                    server.run_on_owner_thread()
                return 0
            session=Session(backend,p,reuse=not a.no_reuse)
            print(json.dumps(session.describe()),flush=True)
            if a.action=="serve":
                with Server(session,a.port) as server:
                    print(f"Zarya Engine {__version__}  http://127.0.0.1:{server.server_port}/v1",flush=True)
                    server.serve_forever()
                return 0
            ready=len(monitor.rows)
            rows=exercise(session,a.prefix,a.task or TASKS,a.seconds,a.cycles,monitor,a.pause,not a.single)
            report=dict(engine_version=__version__,plan=details,load_s=backend.load_s,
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
