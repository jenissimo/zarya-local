"""Admission plan for a single Glimmer session. MiB throughout, except the native pool (decimal MB).
Derivations and calibration in docs/MEMORY.md. Admission estimates are not guarantees.
"""
from dataclasses import dataclass, asdict, replace
import math
import os
import platform
import re
import subprocess
import sys

from .gguf import PROFILES

MIB = 1 << 20
APPLE_COPY_RESERVE_MIB = 512
TCQ_TENSOR_BYTES = 7_496_639_488
TCQ_EMBEDDING_BYTES = 588_363_776
TCQ_GPU_WEIGHTS_MIB = 1536  # Persistent output head and the active group of layers.
TCQ_DRAFT_TARGET_MIB = 1024  # One streamed layer plus the head and all scales.
MLX4_FILE_MIB = 1632
MLX4_GPU_WEIGHTS_MIB = 1435  # Selector codebooks are gathered by row on CPU.
# With a mapped target, constrain live MLX scratch separately. The system
# still needs the full 1536 MiB allowance for Metal and reclaimable pages.
MAPPED_DRAFT_PREFILL = 32
MAPPED_DRAFT_CACHE_MIB = 16
# Each 64-row MLP projection produces 19.5 MiB of FP32 partials.
# Reuse these allocations within the existing 640 MiB scratch ceiling.
MAPPED_MATRIX_CACHE_MIB = 64
# One streamed layer has 115.375 MiB of packed weights, including three
# 31.7 MiB matrices. Reuse freed buffers inside the same MLX scratch limit.
MAPPED_DRAFT_STREAM_CACHE_MIB = 160
MAPPED_DRAFT_MLX_SCRATCH_MIB = 640
TCQ_LAYERS = 52
TCQ_DRAFT_BLOCKS = (2, 4, 5, 6, 8)
TCQ_LAYER_BYTES = 120_979_456  # Exact eight trellises per layer, pinned LayerFit build.
TCQ_GROUP = 1
# On the 16 GiB M1 Pro, two full-load attempts encountered a pressure
# warning despite passing the working-set-only estimate. Require extra
# reclaimable memory for this mode, including app and file-cache activity.
TCQ_RESIDENT_MARGIN_MIB = 2048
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


def resident_available():
    """Estimate the room for one uncached load without counting any page twice."""
    stats = output("/usr/bin/vm_stat")
    page = re.search(r"page size of (\d+) bytes", stats)
    counts = dict(re.findall(r"^([^:\n]+):\s+(\d+)\.", stats, re.M))
    if not page or not {"Pages free", "File-backed pages"} <= counts.keys():
        raise ValueError("Missing macOS page counts for TCQ2 full residency")
    size = int(page[1])
    if size not in (4096, 16384):
        raise ValueError("Unexpected macOS page size")
    # vm_stat's printed free count excludes speculative pages. Do not add
    # inactive, purgeable or speculative pages to the external file count.
    return (int(counts["Pages free"]) + int(counts["File-backed pages"])) * size // MIB


def resident(p):
    """Separate admission for an MLX-owned target and CPU embedding table."""
    if p.backend != "tcq" or p.target != "TCQ2" or p.draft or p.vision_mib or p.context != 4096 or p.tcq_mapped:
        raise ValueError("Full residency requires a text-only TCQ2 plan without a drafter")
    check_apple_pressure()
    device = replace(p.device, host_free=min(p.device.host_total, resident_available()))
    peak = p.model_mib + p.embeddings_mib + p.kv_mib + p.scratch_mib
    chosen = replace(p, device=device, tcq_resident=True, peak_host_mib=peak, gpu_weights_mib=p.model_mib)
    if not chosen.fits:
        raise ValueError(f"TCQ2 resident needs {chosen.required_free_mib} MiB available "
                         f"({device.host_free} MiB estimated, {peak} MiB model and workspace)"
                         f" and {peak+p.reserve_mib} MiB total. Close heavy applications and retry.")
    return chosen


def mapped(p, *, warm_embeddings=False, layers=TCQ_LAYERS, window=False):
    """Allow for Metal to pin every dense projection, even with no copy."""
    if (p.backend != "tcq" or p.target != "TCQ2" or p.draft not in (None, "MLX4") or p.vision_mib
            or p.context != 4096 or p.tcq_resident):
        raise ValueError("Mapped weights require text-only TCQ2 with no assistant or MLX4")
    if type(layers) is not int or not 1 <= layers <= TCQ_LAYERS or (warm_embeddings and layers != TCQ_LAYERS):
        raise ValueError("Use 1 to 52 mapped layers and all 52 for embedding warm-up")
    if type(window) is not bool or (window and (p.draft != "MLX4" or layers == TCQ_LAYERS)):
        raise ValueError("TCQ2 window requires a mapped prefix and MLX4")
    if p.draft and (warm_embeddings or p.draft_mib != MLX4_FILE_MIB
                    or p.kv_mib != _portable_kv(p.context, p.draft)):
        raise ValueError("Mapped DFlash2 needs its full weight and KV budget without embedding warm-up")
    check_apple_pressure()
    device = replace(p.device, host_free=min(p.device.host_total, resident_available()))
    # Retain the original conservative physical footprint even when mapped.
    # Reserve two suffix layers for either temporary copies or shared views.
    released = max(0, TCQ_LAYERS - layers - 2) * TCQ_LAYER_BYTES // MIB
    chosen = replace(p, device=device, tcq_mapped=True,
                     tcq_mapped_layers=layers, tcq_window=window,
                     gpu_weights_mib=p.model_mib - released + (MLX4_GPU_WEIGHTS_MIB if p.draft else 0),
                     tcq_warm_embeddings=warm_embeddings)
    if not chosen.fits:
        raise ValueError(f"Mapped TCQ2 needs {chosen.required_free_mib} MiB available "
                         f"({device.host_free} MiB estimated) and "
                         f"{chosen.peak_host_mib + chosen.reserve_mib} MiB total")
    return chosen


def check_apple_pressure():
    """Check macOS pressure before admitting a session and between Metal batches."""
    try:
        pressure = output("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level")
    except (OSError, subprocess.SubprocessError):
        return  # Some releases expose only the vm_stat estimates.
    if pressure in ("2", "4"):
        raise ValueError("macOS reports elevated memory pressure. Close heavy applications and retry.")


def detect(index=0):
    if type(index) is not int or not 0 <= index < 64:
        raise ValueError("Invalid GPU index")
    if sys.platform == "darwin":
        if platform.machine() != "arm64" or index:
            raise ValueError("Use a native Apple Silicon process and device 0")
        total = int(output("/usr/sbin/sysctl", "-n", "hw.memsize")) // MIB
        available = _apple_available(output("/usr/bin/vm_stat"))
        check_apple_pressure()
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


def hybrid_weights_mib(target, context, gpu_layers):
    """Budget the copied Metal prefix, including the handoff to the CPU."""
    if target != "IQ2_XS" or type(context) is not int or context != 4096:
        raise ValueError("Hybrid inference requires IQ2_XS with a 4096-token context")
    if type(gpu_layers) is not int or not 1 <= gpu_layers <= 20:
        raise ValueError("Hybrid inference requires 1 to 20 GPU layers")
    spec = PROFILES[target]
    prefixes = tuple(f"blk.{i}." for i in range(gpu_layers))
    size = sum(t.nbytes for t in spec.tensors if t.name.startswith(prefixes))
    # Muse normalizes the next layer's input at the end of the preceding layer.
    size += spec.tensor(f"blk.{gpu_layers}.attn_norm.weight").nbytes
    return mib(size) + 1  # Allow for alignment of the copied buffers.


def _weights(target, native):
    """Return device weights, host embedding and transient staging in MiB."""
    if target == "TCQ2":
        # Only the input table is gathered on CPU. The head counts as model weights.
        return mib(TCQ_TENSOR_BYTES - TCQ_EMBEDDING_BYTES), mib(TCQ_EMBEDDING_BYTES), 0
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


def native_pool_mb(context, draft, slots=1):
    # Two KV heads. One page per window ring and two pages per 512 tokens.
    pages = (118 if draft else 78) + 2 * (math.ceil(context / 512) + 2)
    return max(400, math.ceil((PAGE_BYTES * pages * slots + 96 * MIB) / 1e6))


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
    gpu_layers: int = 0
    gpu_weights_mib: int = 0
    tcq_resident: bool = False
    tcq_mapped: bool = False
    tcq_mapped_layers: int = TCQ_LAYERS
    tcq_warm_embeddings: bool = False
    tcq_window: bool = False

    def layer_placement(self, cached=0):
        if self.tcq_window:
            return dict(streamed_gpu_layers=0, mapped_gpu_layers=self.tcq_mapped_layers,
                        window_gpu_layers=TCQ_LAYERS - self.tcq_mapped_layers, layers_per_group=1)
        if self.tcq_mapped:
            return dict(streamed_gpu_layers=TCQ_LAYERS - self.tcq_mapped_layers,
                        mapped_gpu_layers=self.tcq_mapped_layers, layers_per_group=1)
        if self.tcq_resident:
            return dict(streamed_gpu_layers=0, resident_gpu_layers=TCQ_LAYERS, layers_per_group=1)
        if self.backend == "tcq":
            return dict(streamed_gpu_layers=TCQ_LAYERS - cached, layers_per_group=TCQ_GROUP)
        if self.backend == "hybrid":
            return dict(gpu_layers=self.gpu_layers)
        return {}

    def mapped_draft_cache_mib(self, draft_block=0):
        if self.tcq_window and draft_block == 8:
            return MAPPED_MATRIX_CACHE_MIB
        if self.tcq_mapped_layers < TCQ_LAYERS and not self.tcq_window:
            return MAPPED_DRAFT_STREAM_CACHE_MIB
        return MAPPED_DRAFT_CACHE_MIB

    def json(self, *, draft_block=0):
        result = {**asdict(self), **self.layer_placement()}
        if self.tcq_mapped:
            result["required_free_mib"] = self.required_free_mib
            if self.draft:
                result["prefill_step"] = mapped_prefill(draft_block, self.tcq_window)
                result["mlx_cache_mib"] = self.mapped_draft_cache_mib(draft_block)
        else:
            result.pop("tcq_mapped_layers")
        return result

    @property
    def tcq_weight_limit_mib(self):
        """Optional residency must fit even if every mapped page is still present."""
        if self.backend != "tcq":
            raise ValueError("Expected a TCQ2 plan")
        room = self.device.host_total - self.reserve_mib - self.peak_host_mib
        return min(self.device.host_total // 5, self.gpu_weights_mib + room)

    @property
    def required_free_mib(self):
        if self.tcq_resident:
            return self.peak_host_mib + TCQ_RESIDENT_MARGIN_MIB
        if self.backend not in ("cpu", "hybrid", "tcq"):
            return self.peak_host_mib
        # macOS can reclaim the read-only CPU mapping. The Metal copies
        # remain live during vision, so budget them alongside both towers.
        workspace = self.scratch_mib + self.kv_mib + self.vision_mib
        if self.tcq_warm_embeddings:
            workspace += self.embeddings_mib
        if self.backend in ("hybrid", "tcq"):
            workspace += self.gpu_weights_mib + APPLE_COPY_RESERVE_MIB
        return workspace

    @property
    def fits(self):
        d = self.device
        if self.backend == "hybrid" and self.gpu_weights_mib > d.host_total // 4:
            return False
        return self.required_free_mib <= d.host_free and (
            self.peak_device_mib <= d.gpu_free if not d.unified
            else self.peak_host_mib + self.reserve_mib <= d.host_total)


def mapped_prefill(draft_block, window):
    # Two 32-row stripes share one layer traversal and one window handoff.
    return 64 if window and draft_block == 8 else MAPPED_DRAFT_PREFILL


def estimate(device,backend,target,draft,context,vision=False,reasons=(),gpu_layers=0):
    if type(context) is not int or context not in WINDOWS:
        raise ValueError(f"Choose a context in {WINDOWS}")
    if type(gpu_layers) is not int or (gpu_layers and backend != "hybrid"):
        raise ValueError("GPU layer count must be an integer and requires the hybrid backend when nonzero")
    cpu = backend in ("cpu", "hybrid")
    apple = backend in ("cpu", "hybrid", "metal", "tcq")
    if (not apple and backend not in ("native", "cuda")) or apple != device.unified:
        raise ValueError("Backend does not match memory architecture")
    gpu_weights = hybrid_weights_mib(target, context, gpu_layers) if backend == "hybrid" else 0
    if backend == "tcq":
        if target != "TCQ2" or context != 4096 or draft not in (None, "MLX4"):
            raise ValueError("TCQ requires TCQ2, 4096 tokens and either no assistant or MLX4")
        if draft and vision:
            raise ValueError("MLX4 requires a text-only TCQ2 session")
        gpu_weights = TCQ_DRAFT_TARGET_MIB + MLX4_GPU_WEIGHTS_MIB if draft else TCQ_GPU_WEIGHTS_MIB
    elif backend == "native":
        if target not in NATIVE or device.arch not in ("86","89"):
            raise ValueError("Native profile requires sm86 or sm89 and supported weights")
    elif target not in {"IQ2_XS","IQ3_S","IQ3_XXS"} or (vision and not cpu):
        raise ValueError("This profile expects a supported text GGUF")
    if backend != "tcq" and (draft not in (None, "META", "Q4_K", "L3") or
                             (draft and device.unified) or (draft == "META" and backend != "native")):
        raise ValueError("Unsupported assistant")
    if target == "W2" and (vision or draft not in (None,"META")):
        raise ValueError("Experimental rank26 is text only, with a Meta assistant or none")
    model, emb, conversion = _weights(target, backend == "native")
    camera = (mib(2055298080) if apple else 1950) if vision else 0
    if backend=="native":
        helper = {None:0,"META":1316,"L3":770,"Q4_K":1503}[draft]
        selector = 198 if draft else 0
        if draft in ("L3", "Q4_K"):
            conversion += 16  # temporary GSQ buffer for GGUF drafter projection packing
        pool = native_pool_mb(context, draft)
        kv = mib(pool*10**6)
        # Calibrated against whole-device peak minus baseline. Includes runtime overhead.
        scratch = 2752 if target in ("INT4","W2") else 1900
        if target == "INT4" and draft in ("L3", "Q4_K"):
            scratch += 19  # GGUF assistant cannot borrow native GSQ scratch on INT4
    else:
        if draft == "MLX4":
            # Count the full mapped file even while most of it has a live MLX copy.
            helper = MLX4_FILE_MIB
        else:
            helper = mib(PROFILES[draft].tensor_bytes) if draft else 0
        selector,pool = 0,0
        kv = _portable_kv(context, draft)
        scratch = 1536 if cpu or backend == "tcq" else 640 if device.unified else 1472
    # A layer being repacked is gone before full scratch + KV become live.
    resident = model + helper + camera
    peak = resident + max(conversion, scratch + kv)
    if device.unified:
        reserve = 3072
        gpu, host = 0, peak + emb + selector
        if cpu:
            # Vision is evaluated before the dense text pass. Both GGUFs
            # are file-backed. The Metal prefix replaces the corresponding
            # pageable weights in this full-model estimate.
            host = max(model + emb, camera) + scratch + kv
        elif backend == "tcq":
            # Keep the full CPU projector in the peak alongside MLX copies and mapped weights.
            host += gpu_weights
    else:
        reserve = 512
        gpu, host = peak + reserve, emb + selector + 2048 + (1728 if vision else 0)
        if backend == "cuda":
            gpu = max(gpu, (13440 if draft else 12544) + (256 if context>8192 else 0))
    return Plan(device,backend,target,draft,context,pool,model,emb,helper,selector,kv,
                scratch,conversion,camera,reserve,gpu,host,tuple(reasons),gpu_layers,gpu_weights)


def choose(device, *, backend="auto", target="auto", draft="auto", context=None,
           vision=False, native_available=False, gpu_layers=0):
    """Explicit settings are never silently downgraded. Auto tries profiles in order."""
    if backend == "auto" and gpu_layers:
        backend = "hybrid"
    if backend=="auto":
        backend = "cpu" if device.unified else "native" if native_available and device.arch in ("86","89") else "cuda"
    if target=="auto":
        if backend == "tcq":
            target = "TCQ2"
        elif device.unified:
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
            p = estimate(device, backend, target, assistant, window, vision, reasons, gpu_layers)
            if p.fits:
                return p
            if backend == "tcq":
                raise ValueError(
                    f"{target} needs {p.required_free_mib} MiB free RAM ({device.host_free} MiB available), "
                    f"including {p.gpu_weights_mib} MiB for live weight copies "
                    f"and {APPLE_COPY_RESERVE_MIB} MiB extra headroom. "
                    f"Requires {p.peak_host_mib + p.reserve_mib} MiB total RAM with system reserve "
                    f"({device.host_total} MiB installed)."
                )
            if backend == "hybrid":
                raise ValueError(
                    f"Hybrid {target} with {gpu_layers} GPU layers needs {p.required_free_mib} MiB free RAM "
                    f"({device.host_free} MiB available), including {p.gpu_weights_mib} MiB of Metal weights "
                    f"(limit {device.host_total // 4} MiB) and {APPLE_COPY_RESERVE_MIB} MiB extra headroom. "
                    f"Requires {p.peak_host_mib + p.reserve_mib} MiB total RAM with system reserve "
                    f"({device.host_total} MiB installed). Reduce GPU layers or use CPU."
                )
            reasons.append(f"{target}/{assistant or 'off'}/{window} needs ~{p.peak_host_mib} MiB RAM"
                           + (f" + reserved system space ({p.reserve_mib} MiB total reserve)" if device.unified
                              else f" and ~{p.peak_device_mib} MiB VRAM"))
    raise ValueError(f"Free RAM {device.host_free} MiB, VRAM {device.gpu_free} MiB. " + ". ".join(reasons))
