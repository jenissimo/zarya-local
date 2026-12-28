"""Admission plan for a single Glimmer session. MiB throughout, except the native pool (decimal MB).
Derivations and calibration in docs/MEMORY.md. Admission estimates are not guarantees.
"""
from dataclasses import dataclass, asdict
import math
import os
import platform
import re
import subprocess
import sys

from .gguf import PROFILES

MIB = 1 << 20
PAGE_BYTES = 64*17024  # native/src/models/glimmer/attention_plan.h
NATIVE = {"INT4", "IQ3_XXS", "IQ3_S", "W2"}
WINDOWS = (4096, 8192, 16384, 32768, 65536, 131072, 262144)


@dataclass(frozen=True)
class Device:
    name: str
    host_total: int
    host_free: int
    gpu_total: int = 0
    gpu_free: int = 0
    arch: str = ""
    index: int = 0
    unified: bool = False


def output(*cmd):
    return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=8).strip()


def _apple_available(stats):
    # vm_stat subtracts speculative pages from "Pages free" before printing them.
    match = re.search(r"page size of (\d+) bytes", stats)
    pages = dict(re.findall(r"^([^:\n]+):\s+(\d+)\.", stats, re.M))
    if not match or not {"Pages free", "Pages inactive", "Pages speculative"} <= pages.keys():
        raise ValueError("Cannot parse macOS vm_stat")
    page = int(match[1])
    if page <= 0 or page & (page - 1):
        raise ValueError("Invalid macOS page size")
    # This is an optimistic estimate of reclaimable pages. File-backed and
    # purgeable pages overlap these queues and should not be added again.
    reclaimable = sum(int(pages[k]) for k in ("Pages free", "Pages inactive", "Pages speculative"))
    return reclaimable * page // MIB


def detect(index=0):
    if type(index) is not int or not 0 <= index < 64:
        raise ValueError("Invalid GPU index")
    if sys.platform == "darwin":
        if platform.machine() != "arm64" or index:
            raise ValueError("Use a native Apple Silicon process and device 0")
        total = int(output("/usr/sbin/sysctl", "-n", "hw.memsize")) // MIB
        available = _apple_available(output("/usr/bin/vm_stat"))
        try:
            pressure = output("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level")
        except (OSError, subprocess.SubprocessError):
            pressure = None  # Not exposed on all releases. Still check the memory estimates.
        if pressure in ("2", "4"):
            raise ValueError("macOS reports elevated memory pressure. Close heavy applications and retry.")
        return Device(output("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"), total,
                      min(total, available), unified=True)
    if os.name == "nt":
        import ctypes as c
        class Memory(c.Structure):
            _fields_ = [("length",c.c_uint32),("load",c.c_uint32)] + [
                (k,c.c_uint64) for k in ("total","free","page","free_page","virt","free_virt","more")]
        mem = Memory()
        mem.length = c.sizeof(mem)
        if not c.windll.kernel32.GlobalMemoryStatusEx(c.byref(mem)):
            raise c.WinError()
        total, free = mem.total//MIB, mem.free//MIB
    else:
        with open("/proc/meminfo") as f:
            values = {k: int(v.split()[0])//1024 for k,v in (l.split(":",1) for l in f)}
        total, free = values["MemTotal"], values["MemAvailable"]
    query = "--query-gpu=index,name,memory.total,memory.free,compute_cap"
    raw = output("nvidia-smi", query, "--format=csv,noheader,nounits", "-i", str(index))
    num,name,gpu,available,cc = [part.strip() for part in raw.split(",")]
    if int(num) != index or not 0 <= int(available) <= int(gpu):
        raise ValueError("Inconsistent nvidia-smi device or memory reading")
    return Device(name,total,free,int(gpu),int(available),cc.replace(".",""),int(num))


def mib(n):
    return (n + MIB - 1) // MIB


def _weights(target, native):
    """Return device weights, host embedding and transient staging in MiB."""
    # Packed INT4 and rank26 share the same Glimmer dimensions as the GGUFs.
    packed = target in ("INT4", "W2")
    spec = PROFILES["IQ3_XXS" if packed else target]
    table = spec.tensor("token_embd.weight")
    if not native:
        return mib(spec.tensor_bytes - table.nbytes), mib(table.nbytes), 0

    def matrix(t):
        if not packed:
            return t.nbytes
        k, n = t.shape
        return n * (k // 2 + 4 * (k // 256))  # 2 half values per group

    # load.cuh and load_gsq.cuh store an fp32 bound per output row,
    # plus 4 residual gains per layer and the final normalization.
    total = (4 * 52 + 1) * 6656 * 4
    for t in spec.tensors:
        if len(t.shape) == 2 and t.name != table.name:
            total += matrix(t) + 4 * t.shape[1]
    staging = 96  # Packer, also constructed after the 32 MiB GSQ upload stage
    if target == "W2":
        compact_bytes = 68530176
        total -= 26 * compact_bytes
        staging += mib(2 * compact_bytes)  # at most one old W4 gate/up pair
    return mib(total), mib(matrix(table)), staging


def _portable_kv(context, draft):
    # b13502 llama-kv-cache-iswa.cpp. One slot, 256-token microbatch, no --swa-full.
    # K and V are both fp16. Each accepted context is a multiple of 256.
    sliding = min(context, 2048 + 256)
    row = 2 * 128 * 2
    return mib(row * (13 * context * 2 + 39 * sliding * 2 + (5 * sliding * 8 if draft else 0)))


@dataclass(frozen=True)
class Plan:
    device: Device
    backend: str
    target: str
    draft: str | None
    context: int
    pool_mb: int
    model_mib: int
    embeddings_mib: int
    draft_mib: int
    selector_mib: int
    kv_mib: int
    scratch_mib: int
    conversion_mib: int
    vision_mib: int
    reserve_mib: int
    peak_device_mib: int
    peak_host_mib: int
    reasons: tuple[str, ...] = ()

    def json(self):
        return asdict(self)

    @property
    def fits(self):
        d = self.device
        return self.peak_host_mib <= d.host_free and (
            self.peak_device_mib <= d.gpu_free if not d.unified
            else self.peak_host_mib + self.reserve_mib <= d.host_total)


def estimate(device,backend,target,draft,context,vision=False,reasons=()):
    if type(context) is not int or context not in WINDOWS:
        raise ValueError(f"Choose a context in {WINDOWS}")
    if backend not in ("native","cuda","metal") or (backend=="metal") != device.unified:
        raise ValueError("Backend does not match memory architecture")
    if backend == "native" and (target not in NATIVE or device.arch not in ("86","89")):
        raise ValueError("Native profile requires sm86 or sm89 and supported weights")
    if backend != "native" and (target not in {"IQ2_XS","IQ3_S","IQ3_XXS"} or vision):
        raise ValueError("Portable profile expects a text GGUF")
    if draft not in (None,"META","Q4_K","L3") or (draft and backend=="metal") or (draft=="META" and backend!="native"):
        raise ValueError("Unsupported assistant")
    if target == "W2" and (vision or draft not in (None,"META")):
        raise ValueError("Experimental rank26 is text only, with a Meta assistant or none")
    model, emb, conversion = _weights(target, backend == "native")
    camera = 1950 if vision else 0
    if backend=="native":
        helper = {None:0,"META":1316,"L3":770,"Q4_K":1503}[draft]
        selector = 198 if draft else 0
        if draft in ("L3", "Q4_K"):
            conversion += 16  # temporary GSQ buffer for GGUF drafter projection packing
        # One card, 2 KV heads. One page per window ring, 2 pages per 512 tokens.
        min_pool = PAGE_BYTES*((118 if draft else 78)+2*(math.ceil(context/512)+2))
        pool = max(400,math.ceil((min_pool+96*MIB)/1e6))
        kv = mib(pool*10**6)
        # Calibrated against whole-device peak minus baseline. Includes runtime overhead.
        scratch = 2752 if target in ("INT4","W2") else 1900
        if target == "INT4" and draft in ("L3", "Q4_K"):
            scratch += 19  # GGUF assistant cannot borrow native GSQ scratch on INT4
    else:
        helper = mib(PROFILES[draft].tensor_bytes) if draft else 0
        selector,pool = 0,0
        kv = _portable_kv(context, draft)
        scratch = 640 if device.unified else 1472
    # A layer being repacked is gone before full scratch + KV become live.
    resident = model + helper + camera
    peak = resident + max(conversion, scratch + kv)
    if device.unified:
        reserve = 3072
        gpu, host = 0, peak + emb + selector
    else:
        reserve = 512
        gpu, host = peak + reserve, emb + selector + 2048 + (1728 if vision else 0)
        if backend == "cuda":
            gpu = max(gpu, (13440 if draft else 12544) + (256 if context>8192 else 0))
    return Plan(device,backend,target,draft,context,pool,model,emb,helper,selector,kv,
                scratch,conversion,camera,reserve,gpu,host,tuple(reasons))


def choose(device, *, backend="auto", target="auto", draft="auto", context=None,
           vision=False, native_available=False):
    """Explicit settings are never silently downgraded. Auto tries profiles in order."""
    if backend=="auto":
        backend = "metal" if device.unified else "native" if native_available and device.arch in ("86","89") else "cuda"
    if target=="auto":
        if device.unified:
            target = "IQ2_XS"
        elif backend=="native" and device.gpu_total>=22000:
            target = "INT4"
        else:
            target = "IQ3_XXS"
    if context is None:
        requested = 4096 if device.unified else (32768 if backend=="native" and device.gpu_total>=22000 else 8192)
        windows = [n for n in reversed(WINDOWS) if n<=requested]
    else:
        windows = [context]
    if draft=="auto":
        drafts = [None] if device.unified else ["META" if target in ("INT4","W2") else "L3", None]
    else:
        drafts = [draft]
    reasons = []
    for assistant in drafts:
        for window in windows:
            p = estimate(device, backend, target, assistant, window, vision, reasons)
            if p.fits:
                return p
            reasons.append(f"{target}/{assistant or 'off'}/{window} needs ~{p.peak_host_mib} MiB RAM"
                           + (f" + reserved system space ({p.reserve_mib} MiB total reserve)" if device.unified
                              else f" and ~{p.peak_device_mib} MiB VRAM"))
    raise ValueError(f"Free RAM {device.host_free} MiB, VRAM {device.gpu_free} MiB. " + ". ".join(reasons))
