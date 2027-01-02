"""Single-owner native Glimmer session. C ABI from QEngine 6c62e6d (licenses/QEngine.txt).
Binding and telemetry adapted from Zarya yard/speed/{gsq_batch,round3/shapes}.py.
No installation, server process, or Python QEngine package is needed.
"""
import ctypes as C
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time

H, I, F, S, U, L = C.c_void_p, C.c_int, C.c_float, C.c_char_p, C.c_ulonglong, C.c_longlong
P = C.POINTER(I)
VOCAB = 202048
END = {200001, 200008}
MODELS = json.loads(Path(__file__).with_name("models.json").read_bytes())


@dataclass(frozen=True)
class Config:
    library: Path
    model: Path
    target: str = "INT4"
    draft: str | None = "META"
    target_path: Path | None = None
    draft_path: Path | None = None
    context: int = 8192
    pool_mb: int = 400
    index: int = 0
    vector: Path | None = None
    vector_meta: Path | None = None
    vision: bool = False
    library_sha256: str | None = None
    slots: int = 1


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_meta(folder, assistant=False, text_gsq=False):
    spec = MODELS["packed-int4-assistant" if assistant else "packed-int4"]
    for item in spec["files"]:
        name = item["name"]
        if text_gsq and name.endswith(".safetensors"):
            continue
        path = folder / name
        if path.stat().st_size != item["bytes"] or digest(path) != item["sha256"]:
            raise ValueError(f"Unexpected {name} for revision {spec['revision']}")
    return spec["revision"]


def checked_environment(cfg):
    if cfg.target not in ("IQ3_S", "IQ3_XXS", "INT4", "W2") or cfg.draft not in (None, "META", "Q4_K", "L3"):
        raise ValueError("Unsupported native combination")
    if not (4096 <= cfg.context <= 1048576 and 0 <= cfg.index < 64 and 64 <= cfg.pool_mb <= 24000):
        raise ValueError("Invalid device, context or pool size")
    if not 1 <= cfg.slots <= 16 or (cfg.slots > 1 and (cfg.vision or cfg.vector or cfg.vector_meta)):
        raise ValueError("Batched native inference supports 2–16 text-only slots without steering")
    if (cfg.target_path is None) != (cfg.target == "INT4"):
        raise ValueError("Set a GGUF target path only for GSQ")
    if not cfg.draft and cfg.draft_path:
        raise ValueError("Draft path supplied with drafting off")
    env = dict(GLIMMER_POOL_GB=str(cfg.pool_mb / 1000), GLIMMER_SLOTS=str(cfg.slots), GLIMMER_HOST_GB="0",
               GLIMMER_BG_REARM="0", QE_STEER_DEFAULT="off", CUDA_VISIBLE_DEVICES=str(cfg.index),
               CUDA_DEVICE_ORDER="PCI_BUS_ID", GLIMMER_DRAFTER="off")
    fingerprint = {"target": cfg.target, "draft": cfg.draft, "vision": cfg.vision}
    code = digest(cfg.library)
    if cfg.library_sha256 and code != cfg.library_sha256.lower():
        raise ValueError("Library checksum mismatch")
    fingerprint["library"] = code
    fingerprint["model"] = verify_meta(cfg.model, text_gsq=(cfg.target != "INT4" and not cfg.vision))
    if cfg.target == "W2":
        if cfg.vision or cfg.draft not in ("META", None):
            raise ValueError("rank26 requires text with the Meta assistant or no drafter")
        from .hybrid import verify_hybrid
        identity = verify_hybrid(cfg.target_path)
        fingerprint["weights"] = identity["sha256"]
        env["GLIMMER_W2"] = "2"
    elif cfg.target_path is not None:
        from .gguf import verify
        fingerprint["weights"] = verify(cfg.target_path, cfg.target).sha256
        env["GLIMMER_GSQ"] = str(cfg.target_path.resolve(strict=True))
    if cfg.draft == "META":
        folder = cfg.draft_path or cfg.model.with_name(cfg.model.name + "-assistant")
        fingerprint["assistant"] = verify_meta(folder, assistant=True)
        env["GLIMMER_DRAFTER"] = str(folder.resolve(strict=True))
    elif cfg.draft:
        from .gguf import verify
        if not cfg.draft_path:
            raise ValueError("Missing GGUF drafter")
        fingerprint["assistant"] = verify(cfg.draft_path, cfg.draft).sha256
        missing = cfg.model / ".no-meta-assistant"
        if os.path.lexists(missing):
            raise ValueError("Unexpected assistant path")
        env.update(GLIMMER_DRAFTER=str(missing.resolve()), GLIMMER_DRAFT_FULL_GGUF=str(cfg.draft_path.resolve(strict=True)))
    if cfg.vector:
        fingerprint["vector"] = digest(cfg.vector)
        env["QE_STEER"] = str(cfg.vector.resolve(strict=True))
        if cfg.vector_meta:
            fingerprint["metadata"] = digest(cfg.vector_meta)
            env["QE_STEER_META"] = str(cfg.vector_meta.resolve(strict=True))
    elif cfg.vector_meta:
        raise ValueError("Vector metadata requires a vector")
    return env, hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()


def bind(lib):
    def api(name, result, *args):
        fn = getattr(lib, "qe_" + name)
        fn.argtypes, fn.restype = [H, *args], result
    lib.qe_create.argtypes, lib.qe_create.restype = [S, S, I, S], H
    api("destroy", None)
    api("set_sampling", None, F, F, I, F, U)
    api("set_penalty", None, F, F, P, I)
    api("set_steering_ex", I, I, F, I, I, I)
    api("start_begin", I, P, I, I, U, I, H, I, P, I)
    api("prefill_more", I, I)
    api("logits_capture", None, I, I)
    api("logits_read", I, I, I, C.POINTER(F))
    api("probe_cached", I, P, I)
    api("set_limit", None, I, I)
    api("spec_step", I, P)
    api("release", None, I)
    api("slot_info", None, I, C.POINTER(L))
    api("draft_stats", None, I, C.POINTER(L))
    api("fault_count", L)
    api("reset", None)
    api("trim", I, I, I)
    api("vision_init", I, I)
    api("vision_tokens", I, I, I)
    api("vision_submit", I, I, C.POINTER(S), P, P, C.POINTER(U))
    api("vision_work", I)
    api("vision_release", None, I)
    api("start_vision", I, P, I, I, U, I, I)
    for key in ("max_context", "num_slots", "vocab", "last_reused", "start_finish", "prefill_chunk"):
        api(key, I)
    for key, typ in (("glimmer_gsq_variant", S), ("glimmer_has_drafter", I)):
        if hasattr(lib, key):
            fn = getattr(lib, key)
            fn.argtypes, fn.restype = [H], typ


_lock = threading.Lock()


@contextmanager
def open_native(cfg):
    if not _lock.acquire(blocking=False):
        raise RuntimeError("One CUDA session per process")
    with ExitStack() as stack:
        stack.callback(_lock.release)
        env, fingerprint = checked_environment(cfg)
        # Native code consults these at runtime, including during decode.
        for key in set(env) | {k for k in os.environ if k.startswith(("GLIMMER_", "QE_", "FLASH_"))}:
            if key in os.environ:
                stack.callback(os.environ.__setitem__, key, os.environ.pop(key))
            else:
                stack.callback(os.environ.pop, key, None)
        os.environ.update(env)
        path = cfg.library.resolve(strict=True)
        if os.name == "nt":
            cuda = Path(os.getenv("CUDA_PATH_V13_0") or os.getenv("CUDA_PATH") or "C:/Program Files/NVIDIA GPU Computing Toolkit/CUDA/v13.0")
            for folder in (path.parent, cuda / "bin/x64", cuda / "bin"):
                if folder.is_dir():
                    stack.enter_context(os.add_dll_directory(str(folder)))
        begin = time.perf_counter()
        lib = C.CDLL(str(path))
        bind(lib)
        # Verification can last seconds. A second workload may have started in the meantime.
        from .plan import detect, estimate, mib, native_pool_mb
        device = detect(cfg.index)
        if hasattr(lib, "ze_cuda_archs"):
            lib.ze_cuda_archs.restype = S
            if lib.ze_abi() != 1 or device.arch not in lib.ze_cuda_archs().decode().split(","):
                raise RuntimeError("Native ABI or device architecture does not match")
        plan = estimate(device, "native", cfg.target, cfg.draft, cfg.context, cfg.vision)
        if cfg.slots > 1 and cfg.pool_mb < native_pool_mb(cfg.context, cfg.draft, cfg.slots):
            raise ValueError("KV pool is too small for the requested slots")
        additional_kv = max(0, mib(cfg.pool_mb * 10**6) - plan.kv_mib)
        if not plan.fits or plan.peak_device_mib + additional_kv > device.gpu_free:
            raise RuntimeError("Insufficient free memory after file verification")
        folder = cfg.target_path if cfg.target == "W2" else cfg.model
        handle = lib.qe_create(os.fsencode(folder.resolve()), b"0", cfg.context, None)
        if not handle:
            raise RuntimeError("Native Glimmer could not start")
        stack.callback(lib.qe_destroy, handle)
        session = Native(lib, handle, cfg, fingerprint)
        session.load_s = time.perf_counter() - begin
        stack.callback(setattr, session, "h", None)
        yield session


class Native:
    def __init__(self, lib, handle, cfg, fingerprint):
        self.lib, self.h, self.cfg, self.fingerprint = lib, handle, cfg, fingerprint
        self.owner = threading.get_ident()
        self.context = lib.qe_max_context(handle)
        if lib.qe_vocab(handle) != VOCAB or lib.qe_num_slots(handle) != cfg.slots:
            raise RuntimeError("Native vocabulary or number of Glimmer slots differs from the configuration")
        variant = lib.glimmer_gsq_variant(handle) if hasattr(lib, "glimmer_gsq_variant") else None
        if (variant or b"INT4").decode() != ("INT4" if cfg.target == "W2" else cfg.target):
            raise RuntimeError("Native target does not match the selected profile")
        if cfg.target == "W2":
            from .hybrid import MASK
            lib.qe_w2_storage.argtypes = [H, C.POINTER(U), I]
            storage = (U * 5)()
            if lib.qe_w2_storage(handle, storage, 5) != 26 or list(storage) != [MASK,1781784576,0,3563569152,2]:
                raise RuntimeError("Compact W2 storage mismatch")
        self.has_draft = bool(lib.glimmer_has_drafter(handle)) if hasattr(lib, "glimmer_has_drafter") else None
        if self.has_draft is not None and self.has_draft != bool(cfg.draft):
            raise RuntimeError("Drafter fallback detected. Choose a smaller profile explicitly.")
        if self.context != cfg.context:
            raise RuntimeError(f"Context reduced to {self.context}. Replan with a smaller window.")
        if cfg.vision and lib.qe_vision_init(handle, 1024) != 1:
            raise RuntimeError("Missing Glimmer vision tower")
        self.last = {}
        self.scale = 0.0

    def check(self):
        if not self.h or threading.get_ident() != self.owner:
            raise RuntimeError("Closed or foreign CUDA session")

    def reset(self):
        self.check()
        self.lib.qe_reset(self.h)

    def steer(self, scale):
        self.check()
        if not math.isfinite(scale) or abs(scale) > 4 or (scale and not self.cfg.vector):
            raise ValueError("Invalid steering scale or missing vector")
        if self.scale != scale:
            self.reset()
            if self.lib.qe_set_steering_ex(self.h, 0 if scale else -1, scale or 1., 1, 1, 51):
                raise ValueError("Steering selection failed")
            self.scale = scale

    def slot(self):
        self.check()
        a = (L * 6)()
        self.lib.qe_slot_info(self.h, 0, a)
        return list(a)

    def probe(self, ids):
        self.check()
        return self.lib.qe_probe_cached(self.h, (I * len(ids))(*ids), len(ids))

    def generate(self, ids, limit, *, temp=0., top_p=1., top_k=0, min_p=0., seed=0,
                 presence=0., frequency=0., capture=False, images=None, trace=False):
        self.check()
        if self.cfg.slots != 1:
            raise RuntimeError("Use the batch scheduler for a multi-slot engine")
        count = len(ids)
        if not 0 < count < self.context or not 0 < limit <= self.context - count:
            raise ValueError("Invalid prompt or completion length for context")
        if not all(isinstance(i, int) and (0 <= i < VOCAB or
                   (images and 1 << 30 <= i < 1 << 31)) for i in ids):
            raise ValueError("Token ID outside vocabulary")
        if not (0 <= temp <= 5 and 0 < top_p <= 1 and 0 <= top_k <= VOCAB and 0 <= min_p <= 1
                and -2 <= presence <= 2 and -2 <= frequency <= 2 and 0 <= seed < 2**64):
            raise ValueError("Invalid sampling parameters")
        lib, h = self.lib, self.h
        lib.qe_set_sampling(h, temp, top_p, top_k, min_p, seed)
        inp = (I * count)(*ids)
        begin = time.perf_counter()
        self.last = info = {"prompt": count, "completion": 0, "finish": "cancelled"}
        initial_faults = lib.qe_fault_count(h)
        if images:
            if not self.cfg.vision:
                raise ValueError("Vision disabled")
            from .vision import submit
            job = submit(self, images)
            try:
                slot = lib.qe_start_vision(h, inp, count, 0, 0, -1, job)
            except BaseException:
                lib.qe_vision_release(h, job)
                raise
        else:
            slot = lib.qe_start_begin(h, inp, count, 0, 0, -1, None, 0, None, 0)
        try:
            if slot != 0:
                raise RuntimeError(f"Unexpected prefill slot {slot}")
            if presence or frequency:
                lib.qe_set_penalty(h, presence, frequency, None, 0)
            if capture:
                lib.qe_logits_capture(h, slot, 1)
            while (state := lib.qe_prefill_more(h, 2048)) == 0:
                if images:
                    lib.qe_vision_work(h)
            if state != 1 or (token := lib.qe_start_finish(h)) < 0:
                raise RuntimeError("Prompt computation failed")
            info.update(first_s=time.perf_counter()-begin, reused=lib.qe_last_reused(h))
            if capture:
                row = (F * VOCAB)()
                if lib.qe_logits_read(h, slot, 0, row) != VOCAB or not all(map(math.isfinite, row)):
                    raise RuntimeError("Missing or invalid logits")
                info.update(logits=hashlib.sha256(row).hexdigest(), top=max(range(VOCAB), key=row.__getitem__))
            if trace:
                info["steps"] = []
                info["kv_prompt"] = self.slot()[2]
            out = (I * 64)()
            batch = [token]
            while True:
                for tok in batch:
                    if not 0 <= tok < VOCAB:
                        raise RuntimeError("Invalid generated ID")
                    info["completion"] += 1
                    if tok in END:
                        info["finish"] = "stop"
                    elif info["completion"] == limit:
                        info["finish"] = "length"
                    yield tok
                    if info["finish"] != "cancelled":
                        return
                left = limit - info["completion"]
                lib.qe_set_limit(h, slot, left)
                n = lib.qe_spec_step(h, out)
                if not 1 <= n <= 64 or lib.qe_fault_count(h) != initial_faults:
                    raise RuntimeError("Decode fault")
                if trace:
                    info["steps"].append([n, self.slot()[2]])
                batch = out[:n]
        finally:
            if slot == 0:
                stats = (L * 5)()
                lib.qe_draft_stats(h, slot, stats)
                info.update(elapsed_s=time.perf_counter()-begin, verified=stats[0], drafted=stats[1],
                            accepted=stats[2], lookup=stats[3], lookup_kept=stats[4], kv=self.slot()[2])
                lib.qe_release(h, slot)
            if images:
                lib.qe_vision_release(h, job)
            if info["finish"] == "cancelled":
                self.reset()
