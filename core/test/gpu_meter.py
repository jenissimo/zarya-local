# SPDX-License-Identifier: Apache-2.0
"""Read-only Windows benchmark telemetry. Call sample() at regular intervals,
then finish() in a finally block. NVML values cover the entire device. Server
memory is summed across the supplied processes before taking the sample peak.
"""
import ctypes as C
import os
from statistics import fmean
import time


MIB = 1 << 20
HANDLE, UINT = C.c_void_p, C.c_uint


class _Counters(C.Structure):
    # PROCESS_MEMORY_COUNTERS_EX. PrivateUsage is the process commit charge.
    _fields_ = [("cb", UINT), ("faults", UINT), ("peak", C.c_size_t),
                ("ws", C.c_size_t), ("quota_and_pagefile", C.c_size_t * 6),
                ("private", C.c_size_t)]


def _bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


class GpuMeter:
    def __init__(self, pids, device=0):
        self._errors = set()
        self._handles = []
        self._sensors = {}
        self._shutdown = None
        self._rows = []
        self._done = False
        unique = set(pids)
        self._pids_count = len(unique)
        if os.name == "nt":
            try:
                self._processes(unique)
            except (AttributeError, OSError):
                self._errors.add("Win32 counters unavailable")
            try:
                self._gpu(device)
            except (AttributeError, OSError):
                self._errors.add("NVML library or initialization API unavailable")
        else:
            self._errors.add("Windows required")
        self._start = time.perf_counter()

    def _processes(self, pids):
        kernel = C.WinDLL("kernel32", use_last_error=True)
        acquire = _bind(kernel, "OpenProcess", HANDLE, UINT, C.c_int, UINT)
        self._close = _bind(kernel, "CloseHandle", C.c_int, HANDLE)
        self._read = _bind(kernel, "K32GetProcessMemoryInfo", C.c_int, HANDLE, C.POINTER(_Counters), UINT)
        for pid in pids:
            handle = acquire(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if handle:
                self._handles.append(handle)
            else:
                self._errors.add(f"Win32 open process error {C.get_last_error()}")

    def _gpu(self, device):
        lib = C.CDLL("nvml.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        shutdown = _bind(lib, "nvmlShutdown", C.c_int)
        rc = _bind(lib, "nvmlInit_v2", C.c_int)()
        if rc:
            self._errors.add(f"NVML initialization error {rc}")
            return
        self._shutdown = shutdown
        gpu = HANDLE()
        rc = _bind(lib, "nvmlDeviceGetHandleByIndex_v2", C.c_int, UINT, C.POINTER(HANDLE))(device, C.byref(gpu))
        if rc:
            self._errors.add(f"NVML device error {rc}")
            return
        # nvmlMemory_t = total/free/used, nvmlUtilization_t = gpu/memory.
        for key, suffix, value, extra, convert in (
            ("vram_mib", "MemoryInfo", (C.c_uint64 * 3)(), (), lambda m: m[2] / MIB),
            ("gpu_util_pct", "UtilizationRates", (UINT * 2)(), (), lambda u: u[0]),
            ("temp_c", "Temperature", UINT(), (0,), lambda t: t.value),
            ("power_w", "PowerUsage", UINT(), (), lambda p: p.value / 1000),
            ("clock_mhz", "ClockInfo", UINT(), (1,), lambda c: c.value),  # NVML_CLOCK_SM
        ):
            try:
                fn = _bind(lib, "nvmlDeviceGet" + suffix, C.c_int, HANDLE, *(UINT for _ in extra), C.c_void_p)
                self._sensors[key] = fn, (gpu, *extra, C.byref(value)), value, convert
            except AttributeError:
                self._errors.add(f"NVML {key} unavailable")

    def _memory(self, row):
        # Missing a worker would silently underreport the sum.
        if not self._handles or len(self._handles) != self._pids_count:
            return
        m = _Counters(cb=C.sizeof(_Counters))
        ws = private = 0
        for handle in self._handles:
            if not self._read(handle, C.byref(m), m.cb):
                self._errors.add(f"Win32 memory error {C.get_last_error()}")
                return
            ws += m.ws
            private += m.private
        row.update(server_ws_mib=ws / MIB, server_private_mib=private / MIB)

    def sample(self):
        if self._done:
            raise RuntimeError("Meter already closed")
        row = dict(t_ms=round((time.perf_counter() - self._start) * 1000), vram_mib=None,
                   gpu_util_pct=None, temp_c=None, power_w=None, clock_mhz=None,
                   server_ws_mib=None, server_private_mib=None)
        for key, (fn, args, value, convert) in self._sensors.items():
            try:
                rc = fn(*args)
            except OSError:
                self._errors.add(f"NVML {key} unavailable")
                continue
            if rc:
                self._errors.add(f"NVML {key} error {rc}")
            else:
                row[key] = convert(value)
        self._memory(row)
        self._rows.append(row)
        return row

    def finish(self):
        if not self._done:
            self._done = True
            for handle in self._handles:
                self._close(handle)
            if self._shutdown:
                self._shutdown()

        def metric(key, stat):
            values = [row[key] for row in self._rows if row[key] is not None]
            return round(stat(values), 3) if values else None

        return dict(vram_min_mib=metric("vram_mib", min), vram_peak_mib=metric("vram_mib", max),
                    gpu_util_pct=metric("gpu_util_pct", fmean), temp_peak_c=metric("temp_c", max),
                    power_mean_w=metric("power_w", fmean), clock_mean_mhz=metric("clock_mhz", fmean),
                    server_ws_peak_mib=metric("server_ws_mib", max),
                    server_private_peak_mib=metric("server_private_mib", max),
                    samples=self._rows, errors=sorted(self._errors))
