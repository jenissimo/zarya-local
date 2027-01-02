"""Cooperative scheduling of isolated native text requests on the CUDA owner thread."""
from dataclasses import dataclass, field
from queue import Empty, Full, Queue
from threading import Event, Lock
from time import perf_counter
import ctypes as C

from .glimmer import Glimmer
from .native import END, F, H, I, L, P, U, VOCAB
from .session import Session


STEP_TOKENS = 64
PREFILL_ROWS = 512


def bind(lib):
    for name, result, args in (
        ("ze_glimmer_start_isolated", I, (P, I, F, F, I, F, U)),
        ("qe_set_concurrent", None, (I,)),
        ("qe_prefill_multi", I, (P, I, I, P)),
        ("qe_start_finish_slot", I, (I,)),
        ("qe_step_batch", None, (P, I, P, P)),
        ("qe_slot_fault", I, (I, C.c_char_p, I)),
    ):
        fn = getattr(lib, name, None)
        if fn is None:
            raise RuntimeError(f"Batched inference requires a Glimmer library exposing {name}")
        fn.argtypes, fn.restype = [H, *args], result


@dataclass(eq=False)
class Request:
    ids: list[int]
    limit: int
    sampling: tuple
    penalties: tuple
    started: float = field(default_factory=perf_counter)
    batches: Queue = field(default_factory=lambda: Queue(maxsize=4))
    cancel: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    info: dict = field(default_factory=dict)
    slot: int | None = None
    emitted: int = 0
    first_s: float | None = None
    error: str | None = None


class RequestBackend:
    """The HTTP thread uses a private stream and never calls the native library."""

    def __init__(self, scheduler, disconnected):
        self.scheduler = scheduler
        self.cfg = scheduler.engine.cfg
        self.fingerprint = scheduler.engine.fingerprint
        self.disconnected = disconnected
        self.job = None
        self.last = {}

    def reset(self):
        if self.job is not None:
            self.job.cancel.set()

    def steer(self, scale):
        if scale:
            raise ValueError("Batched native inference does not support steering")

    def generate(self, ids, limit, *, temp, top_p, top_k, min_p, seed, presence, frequency, images):
        if images or not 0 < len(ids) < self.cfg.context or not 0 < limit <= self.cfg.context - len(ids):
            raise ValueError("Invalid prompt or completion length for the batched text profile")
        if not all(type(i) is int and 0 <= i < VOCAB for i in ids):
            raise ValueError("Token ID outside vocabulary")
        if not (0 <= temp <= 5 and 0 < top_p <= 1 and 0 <= top_k <= VOCAB and 0 <= min_p <= 1
                and -2 <= presence <= 2 and -2 <= frequency <= 2 and 0 <= seed < 2**64):
            raise ValueError("Invalid sampling parameters")
        job = Request(ids, limit, (temp, top_p, top_k, min_p, seed), (presence, frequency))
        self.job = job
        self.last = {"reused": 0}
        try:
            self.scheduler.submit(job)
            while True:
                try:
                    tokens = job.batches.get(timeout=.025)
                except Empty:
                    if job.done.is_set() and job.batches.empty():
                        if job.error:
                            raise RuntimeError(job.error)
                        self.last = job.info
                        return
                    if self.disconnected():
                        raise ConnectionAbortedError("HTTP peer closed")
                else:
                    yield from tokens
        finally:
            job.cancel.set()
            self.job = None


class Scheduler:
    def __init__(self, engine, plan):
        engine.check()
        self.engine, self.plan = engine, plan
        self.lib, self.handle = engine.lib, engine.h
        bind(self.lib)
        self.lib.qe_set_concurrent(self.handle, 1)
        self.capacity = engine.cfg.slots
        self.incoming = Queue(maxsize=self.capacity * 2)
        self.active = {}
        self.closing = Event()
        self.admission = Lock()
        self.completed = 0
        self.formatter = Glimmer(engine.cfg.model)

    def new_session(self, disconnected):
        return Session(RequestBackend(self, disconnected), self.plan, reuse=False, formatter=self.formatter)

    def submit(self, job):
        with self.admission:
            if self.closing.is_set():
                raise RuntimeError("Batch scheduler is closed")
            try:
                self.incoming.put_nowait(job)
            except Full:
                raise RuntimeError("Batch queue is full") from None

    def finish(self, job, reason, error=None):
        if job.slot is not None:
            self.active.pop(job.slot)
            self.lib.qe_release(self.handle, job.slot)
        job.error = error
        job.info.update(prompt=len(job.ids), completion=job.emitted, reused=0,
                        first_s=job.first_s, elapsed_s=perf_counter() - job.started, finish=reason)
        if reason in ("length", "stop"):
            self.completed += 1
        job.done.set()

    def admit(self, job):
        if job.cancel.is_set():
            self.finish(job, "cancelled")
            return
        ids = (I * len(job.ids))(*job.ids)
        slot = self.lib.ze_glimmer_start_isolated(self.handle, ids, len(ids), *job.sampling)
        if slot < 0:
            self.finish(job, "error", "Native batch admission failed")
            return
        if slot >= self.capacity or slot in self.active:
            raise RuntimeError("Unexpected native slot ownership")
        job.slot = slot
        self.active[slot] = job
        if any(job.penalties):
            # The atomic start selected this slot as current for the penalty call.
            self.lib.qe_set_penalty(self.handle, *job.penalties, None, 0)

    def emit(self, job, tokens):
        if not tokens or len(tokens) > job.limit - job.emitted or any(not 0 <= token < VOCAB for token in tokens):
            self.finish(job, "error", "Invalid native batch output")
            return
        reason = None
        for i, token in enumerate(tokens):
            if token in END:
                tokens = tokens[:i + 1]
                reason = "stop"
                break
        job.emitted += len(tokens)
        if reason is None and job.emitted == job.limit:
            reason = "length"
        if reason:
            stats = (L * 5)()
            self.lib.qe_draft_stats(self.handle, job.slot, stats)
            job.info.update(verified=stats[0], drafted=stats[1], accepted=stats[2],
                            lookup=stats[3], lookup_kept=stats[4])
        else:
            self.lib.qe_set_limit(self.handle, job.slot, job.limit - job.emitted)
        job.batches.put_nowait(tokens)
        if reason:
            self.finish(job, reason)

    def prefill(self, jobs):
        slots = (I * len(jobs))(*(job.slot for job in jobs))
        ready = (I * len(jobs))()
        progress = self.lib.qe_prefill_multi(self.handle, slots, len(jobs), PREFILL_ROWS, ready) > 0
        for job, state in zip(jobs, ready, strict=True):
            if state < 0:
                self.finish(job, "error", "Native batch prefill failed")
            elif state == 1:
                token = self.lib.qe_start_finish_slot(self.handle, job.slot)
                if token < 0 or self.lib.qe_last_reused(self.handle) != 0:
                    self.finish(job, "error", "Isolated slot failed to start without reuse")
                else:
                    job.first_s = perf_counter() - job.started
                    self.emit(job, [token])
        return progress or any(ready)

    def step(self, jobs):
        n = len(jobs)
        slots = (I * n)(*(job.slot for job in jobs))
        output, counts = (I * (n * STEP_TOKENS))(), (I * n)()
        self.lib.qe_step_batch(self.handle, slots, n, output, counts)
        detail = C.create_string_buffer(512)
        for i, (job, count) in enumerate(zip(jobs, counts, strict=True)):
            if self.lib.qe_slot_fault(self.handle, job.slot, detail, len(detail)) or not 1 <= count <= STEP_TOKENS:
                self.finish(job, "error", "Native batch decode failed")
            else:
                start = i * STEP_TOKENS
                self.emit(job, output[start:start + count])

    def tick(self):
        self.engine.check()
        for job in tuple(self.active.values()):
            if job.cancel.is_set():
                self.finish(job, "cancelled")
        # Bound admissions per tick even if clients submit and disconnect rapidly.
        room = self.capacity - len(self.active)
        for _ in range(room):
            try:
                job = self.incoming.get(timeout=.025 if not self.active else 0)
            except Empty:
                break
            self.admit(job)
        pending = [job for job in self.active.values() if job.first_s is None]
        running = [job for job in self.active.values() if job.first_s is not None and not job.batches.full()]
        advanced = self.prefill(pending) if pending else False
        if running:
            self.step(running)
        elif self.active and not advanced:
            # A text prefill with no runnable peer cannot make progress later.
            for job in pending:
                self.finish(job, "error", "Native batch prefill stalled")
            if not pending:
                self.closing.wait(.005)

    def close(self):
        with self.admission:
            self.closing.set()
        for job in tuple(self.active.values()):
            self.finish(job, "error", "Batch scheduler is closed")
        while True:
            try:
                job = self.incoming.get_nowait()
            except Empty:
                break
            self.finish(job, "error", "Batch scheduler is closed")
