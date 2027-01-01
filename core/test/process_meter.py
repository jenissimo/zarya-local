# SPDX-License-Identifier: Apache-2.0
"""Measure one Windows x64 Popen and observed descendants, without changing jobs.

Call sample() while the client runs, then finish() after poll() reports exit.
The caller owns the main handle. Its lifetime WS and private commit peaks,
CPU times and I/O counters survive exit. I/O includes pipes and devices.
PeakPagefileUsage measures committed private memory, not bytes on disk.
sampled_peak_private_bytes is the separate maximum of live PrivateUsage.

Each tree sample sums readings taken in succession, so small timing skew is
possible. WS can double count shared pages. Thread and handle peaks are
sampled, too. A child born and gone between samples or
whose ancestry was never observed can be missed. Child CPU includes observed
processes only, through exit or the last observation. No children are waited
on or terminated. diagnostics counts unavailable readings by stage and code.

One reusable SystemBasicProcessInformation buffer (at most 64 MiB) per meter.
Older Windows versions fall back to the slower SystemProcessInformation.
No per-process calls for unrelated processes, no image names or arguments
decoded. History uses one small dict per sample (3,000 per minute at 20 ms).
Only active children need handles. Sample timestamps are relative to Meter().
"""
from collections import Counter
import ctypes as c
import struct
import subprocess
import sys
import time


class _Memory(c.Structure):
    # PROCESS_MEMORY_COUNTERS_EX, psapi.h
    _fields_ = [("size", c.c_uint32), ("faults", c.c_uint32),
                ("peak_ws", c.c_size_t), ("ws", c.c_size_t),
                ("pool", c.c_size_t * 4), ("pagefile", c.c_size_t),
                ("peak_commit", c.c_size_t), ("private", c.c_size_t)]


class _IO(c.Structure):
    _fields_ = [(k, c.c_uint64) for k in
                ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]


def _bind(lib, name, result, *args):
    f = getattr(lib, name)
    f.argtypes = args
    f.restype = result
    return f


_SUPPORTED = sys.platform == "win32" and c.sizeof(c.c_void_p) == 8
if _SUPPORTED:
    _k = c.WinDLL("kernel32", use_last_error=True)
    _nt = c.WinDLL("ntdll")
    _ptr, _u32 = c.c_void_p, c.c_uint32
    _memory = _bind(_k, "K32GetProcessMemoryInfo", c.c_int, _ptr, c.POINTER(_Memory), _u32)
    _times = _bind(_k, "GetProcessTimes", c.c_int, _ptr, *([c.POINTER(c.c_uint64)] * 4))
    _io = _bind(_k, "GetProcessIoCounters", c.c_int, _ptr, c.POINTER(_IO))
    _handles = _bind(_k, "GetProcessHandleCount", c.c_int, _ptr, c.POINTER(_u32))
    _open = _bind(_k, "OpenProcess", _ptr, _u32, c.c_int, _u32)
    _close = _bind(_k, "CloseHandle", c.c_int, _ptr)
    _wait = _bind(_k, "WaitForSingleObject", _u32, _ptr, _u32)
    _query = _bind(_nt, "NtQuerySystemInformation", _u32, _u32, _ptr, _u32, c.POINTER(_u32))
    if hasattr(_k, "PssCaptureSnapshot"):
        _capture = _bind(_k, "PssCaptureSnapshot", _u32, _ptr, _u32, _u32, c.POINTER(_ptr))
        _inspect = _bind(_k, "PssQuerySnapshot", _u32, _ptr, _u32, _ptr, _u32)
        _free = _bind(_k, "PssFreeSnapshot", _u32, _ptr, _ptr)


def _process_times(handle):
    birth, end, kernel, user = (c.c_uint64() for _ in range(4))
    if not _times(handle, c.byref(birth), c.byref(end), c.byref(kernel), c.byref(user)):
        raise c.WinError(c.get_last_error())
    return birth.value, user.value, kernel.value


# winternl.h x64 headers. Skip names and any thread arrays via NextEntryOffset.
# Key by (PID, sequence number) or (PID, creation time) to detect PID reuse.
_BASIC = struct.Struct("<I4xQQQ")
_HEADER = struct.Struct("<II24xQ40xQQ")
_MAX_BUFFER = 64 << 20


class Meter:
    def __init__(self, proc: subprocess.Popen):
        if not _SUPPORTED:
            raise OSError("process_meter requires 64-bit Windows Python")
        self._start = time.perf_counter_ns()
        self._proc = proc
        self._handle = int(proc._handle)
        self._root = None
        self._birth = _process_times(self._handle)[0]
        self._basic = hasattr(_k, "PssCaptureSnapshot")
        self._buf = c.create_string_buffer(128 << 10)
        self._active = {}
        self._seen = set()
        self._child_user = self._child_kernel = self._child_final = 0
        self._threads = self._handles = self._private = 0
        self._tree_ws = self._tree_private = 0
        self._cost_ns = 0
        self._errors = Counter()
        self._samples = []
        self._result = None

    def _snapshot(self):
        length = _u32()
        while True:
            status = _query(252 if self._basic else 5, self._buf, len(self._buf), c.byref(length))
            if not status:
                break
            if self._basic and status in (0xC0000003, 0xC0000002):  # invalid class or unimplemented
                self._basic = False
                continue
            size = max(len(self._buf) * 2, length.value)
            if status != 0xC0000004 or size > _MAX_BUFFER:  # STATUS_INFO_LENGTH_MISMATCH
                self._errors[f"snapshot:0x{status:08x}"] += 1
                return None
            self._buf = c.create_string_buffer(size)
        rows, children = set(), {}
        at = 0
        minimum = _BASIC.size if self._basic else _HEADER.size
        while at + minimum <= length.value <= len(self._buf):
            if self._basic:
                step, pid, parent, identity = _BASIC.unpack_from(self._buf, at)
            else:
                step, threads, identity, pid, parent = _HEADER.unpack_from(self._buf, at)
                if pid == self._proc.pid:
                    self._threads = max(self._threads, threads)
            if pid:
                key = (pid, identity)
                if pid == self._proc.pid and self._root is None:
                    self._root = key
                rows.add(key)
                children.setdefault(parent, []).append(key)
            if not step:
                return rows, children
            if step < minimum:
                break
            at += step
        self._errors["snapshot:invalid_layout"] += 1
        return None

    def _count_threads(self):
        # PSS_CAPTURE_THREADS only. No VM clone, thread contexts or handle data.
        snapshot, info = _ptr(), (_u32 * 2)()
        code = _capture(self._handle, 0x80, 0, c.byref(snapshot))
        if not code:
            try:
                code = _inspect(snapshot, 5, c.byref(info), c.sizeof(info))  # PSS_QUERY_THREAD_INFORMATION
                if not code:
                    self._threads = max(self._threads, info[0])
            finally:
                error = _free(-1, snapshot)  # snapshot belongs to the measuring process
                if error:
                    self._errors[f"thread_free:{error}"] += 1
        if code and self._proc.poll() is None:
            self._errors[f"thread_count:{code}"] += 1

    def _child_handle(self, key):
        handle = _open(0x1000 | 0x100000, False, key[0])  # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        if not handle:
            self._errors[f"child_open:{c.get_last_error()}"] += 1
            return None
        try:
            birth = _process_times(handle)[0]
            if birth >= self._birth and (self._basic or birth == key[1]):
                return handle
            self._errors["child_open:identity_changed"] += 1
        except OSError as exc:
            self._errors[f"child_times:{exc.winerror}"] += 1
        _close(handle)
        return None

    def _retire(self, key):
        handle = self._active.pop(key)
        if handle:
            try:
                state = _wait(handle, 0)
                if state == 258:
                    self._errors["child_still_running"] += 1
                elif state:
                    self._errors[f"child_wait:{c.get_last_error()}"] += 1
                _, user, kernel = _process_times(handle)
                self._child_final += int(state == 0)
                self._child_user += user
                self._child_kernel += kernel
            except OSError as exc:
                self._errors[f"child_times:{exc.winerror}"] += 1
            finally:
                _close(handle)

    def _tree(self, memory):
        snapshot = self._snapshot()
        if snapshot is None:
            return memory.ws, memory.private
        rows, children = snapshot
        if self._root not in rows:
            if self._proc.poll() is None:
                self._errors["snapshot:missing_root"] += 1
            return memory.ws, memory.private
        ws, private = memory.ws, memory.private
        # Keep following previously observed descendants after their parents exit.
        for key in list(self._active):
            if key not in rows:
                self._retire(key)
        pending = [self._root, *self._active]
        visited = set()
        while pending:
            key = pending.pop()
            if key in visited:
                continue
            visited.add(key)
            pid, identity = key
            pending.extend(child for child in children.get(pid, ()) if child[1] >= identity)
            if key == self._root:
                continue
            if key not in self._active:
                if key in self._seen:
                    self._errors["child_reappeared"] += 1
                    continue
                self._seen.add(key)
                self._active[key] = self._child_handle(key)
            handle = self._active[key]
            if handle:
                try:
                    child = self._read_memory(handle)
                    ws += child.ws
                    private += child.private
                except OSError as exc:
                    self._errors[f"child_memory:{exc.winerror}"] += 1
        return ws, private

    @staticmethod
    def _read_memory(handle):
        mem = _Memory(c.sizeof(_Memory))
        if not _memory(handle, c.byref(mem), mem.size):
            raise c.WinError(c.get_last_error())
        return mem

    def sample(self):
        if self._result is not None:
            raise RuntimeError("meter already finished")
        now = time.perf_counter_ns()
        mem = self._read_memory(self._handle)
        count = _u32()
        if _handles(self._handle, c.byref(count)):
            self._handles = max(self._handles, count.value)
        else:
            self._errors[f"handles:{c.get_last_error()}"] += 1
        self._private = max(self._private, mem.private)
        tree_ws, tree_private = self._tree(mem)
        if self._basic:
            self._count_threads()
        self._tree_ws = max(self._tree_ws, tree_ws)
        self._tree_private = max(self._tree_private, tree_private)
        self._samples.append(dict(ms=round((now - self._start) / 1e6, 3), ws_bytes=mem.ws,
                                  private_bytes=mem.private, tree_ws_bytes=tree_ws,
                                  tree_private_bytes=tree_private))
        self._cost_ns += time.perf_counter_ns() - now

    def finish(self):
        if self._result is not None:
            return self._result
        if self._proc.poll() is None:
            raise RuntimeError("finish() requires a terminated process")
        for key in list(self._active):
            self._retire(key)
        mem = self._read_memory(self._handle)
        _, user, kernel = _process_times(self._handle)
        io = _IO()
        if not _io(self._handle, c.byref(io)):
            raise c.WinError(c.get_last_error())
        self._result = dict(
            peak_ws_bytes=mem.peak_ws, peak_private_bytes=mem.peak_commit,
            sampled_peak_private_bytes=self._private, cpu_user_ms=user / 10000, cpu_kernel_ms=kernel / 10000,
            read_bytes=io.read_bytes, write_bytes=io.write_bytes, read_ops=io.read_ops, write_ops=io.write_ops,
            peak_tree_ws_bytes=self._tree_ws, peak_tree_private_bytes=self._tree_private,
            peak_threads=self._threads, peak_handles=self._handles, children_seen=len(self._seen),
            child_cpu_user_ms=self._child_user / 10000, child_cpu_kernel_ms=self._child_kernel / 10000,
            children_final_cpu=self._child_final, sample_wall_ms=round(self._cost_ns / 1e6, 3),
            snapshot_kind="basic" if self._basic else "full",
            diagnostics=dict(self._errors), samples=self._samples,
        )
        return self._result

    def __del__(self):
        # A benchmark may abort before finish(), e.g. on a test timeout.
        for handle in getattr(self, "_active", {}).values():
            if handle:
                _close(handle)


if __name__ == "__main__":
    # No file output, external services or shell. A process can exit between
    # samples, so check lifetime counters even with zero samples.
    with subprocess.Popen([sys.executable, "-B", "-c", "x = bytearray(12 << 20)"]) as process:
        meter = Meter(process)
        process.wait(timeout=10)
        assert process.returncode == 0
        result = meter.finish()
        assert result["peak_ws_bytes"] >= 12 << 20 and result["peak_private_bytes"] >= 12 << 20
        assert not result["samples"] and result["children_seen"] == 0

    leaf = "import time; x = bytearray(16 << 20); sum(range(2000000)); time.sleep(.25)"
    parent = ("import subprocess,sys,threading,time; "
              "threading.Thread(target=time.sleep,args=(.35,)).start(); "
              f"subprocess.run([sys.executable, '-B', '-c', {leaf!r}], check=True); "
              "time.sleep(.1)")
    with subprocess.Popen([sys.executable, "-B", "-c", parent]) as process:
        meter = Meter(process)
        while process.poll() is None:
            meter.sample()
            time.sleep(.02)
        result = meter.finish()
        assert process.returncode == 0 and meter.finish() is result
        assert result["peak_threads"] >= 2 and result["peak_handles"] > 0
        assert result["children_seen"] == result["children_final_cpu"] == 1, result["diagnostics"]
        assert result["peak_tree_private_bytes"] >= result["sampled_peak_private_bytes"] + (12 << 20)
        assert result["child_cpu_user_ms"] + result["child_cpu_kernel_ms"] > 0
        assert not result["diagnostics"], result["diagnostics"]
        print("process meter OK", len(result["samples"]), "samples in", result["sample_wall_ms"], "ms")
