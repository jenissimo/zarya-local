"""Offline paired Rust/LuaJIT quality runs. No prompt or generated text in reports."""
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
import os
from pathlib import Path
import re
import statistics
import subprocess
import threading
import time

from . import MODEL
from .bench import run as run_task
from .server import Server


class Monitor:
    """Device-wide samples. NVML is optional. System swap replaces VRAM on Apple Silicon."""
    def __init__(self, device):
        self.device, self.rows = device, []
        self.stop = threading.Event()
        self.metric = "swap_mib" if device.unified else "gpu_used_mib"
        self.lib = None
        if not device.unified:
            try:
                lib = C.CDLL(str(Path(os.environ["SystemRoot"])/"System32"/"nvml.dll") if os.name=="nt"
                              else "libnvidia-ml.so.1")
                self.dev = C.c_void_p()
                if not lib.nvmlInit_v2():
                    if not lib.nvmlDeviceGetHandleByIndex_v2(device.index,C.byref(self.dev)):
                        self.lib = lib
                    else:
                        lib.nvmlShutdown()
            except (AttributeError,OSError):
                pass

    def sample(self):
        if self.lib:
            mem = (C.c_uint64*3)()
            temp,clock = C.c_uint(), C.c_uint()
            if not self.lib.nvmlDeviceGetMemoryInfo(self.dev,C.byref(mem)):
                self.lib.nvmlDeviceGetTemperature(self.dev,0,C.byref(temp))
                self.lib.nvmlDeviceGetClockInfo(self.dev,0,C.byref(clock))
                return [mem[2]//(1<<20),temp.value,clock.value]
        if self.device.unified:
            data=subprocess.check_output(["sysctl","-n","vm.swapusage"],timeout=3,text=True)
            m=re.search(r"used\s*=\s*([\d.]+)([KMG])",data)
            if not m:
                raise ValueError("swap unavailable")
            return [round(float(m[1])*{"K":1/1024,"M":1,"G":1024}[m[2]]),0,0]
        raw=subprocess.check_output(["nvidia-smi","--query-gpu=memory.used,temperature.gpu,clocks.sm",
                   "--format=csv,noheader,nounits","-i",str(self.device.index)],text=True,timeout=3)
        return [int(i) for i in raw.strip().split(",")]

    def read(self):
        try:
            self.rows.append(self.sample())
        except (ValueError,OSError,subprocess.SubprocessError):
            pass

    def collect(self):
        while not self.stop.wait(.10 if self.lib else 1):
            self.read()

    def __enter__(self):
        self.read()
        self.worker=threading.Thread(target=self.collect,daemon=True)
        self.worker.start()
        return self

    def __exit__(self,*exc):
        self.stop.set()
        self.worker.join()
        self.read()
        if self.lib:
            self.lib.nvmlShutdown()

    def report(self, start=0,end=None):
        rows=self.rows[start:end]
        out=dict(metric=self.metric,samples=len(rows))
        if rows:
            out.update(before=rows[0][0], peak=max(r[0] for r in rows), after=rows[-1][0],
                       peak_above_initial=max(r[0] for r in rows)-self.rows[0][0])
            if rows[0][1]:
                out.update(temp_max_c=max(r[1] for r in rows),median_clock_mhz=statistics.median(r[2] for r in rows))
        return out


def exercise(session, prefix, tasks, seconds, cycles, monitor, pause=None, paired=True):
    """Serve on the CUDA owner thread, run the real client on a worker. No first-turn reuse across tasks."""
    rows=[]
    # Compile the first graph outside of either arm. The first task still starts from a cleared KV.
    session.complete(dict(model=MODEL,messages=[dict(role="user",content="Say OK.")],
                          max_tokens=12,temperature=1.,reasoning_effort="xhigh"))
    with Server(session,0) as server, ThreadPoolExecutor(max_workers=1) as workers:
        server.timeout=.05
        for cycle in range(cycles):
            for i,task in enumerate(tasks):
                order = [False,True] if (cycle+i)%2==0 else [True,False]
                for reuse in (order if paired else [session.reuse]):
                    if pause and pause.exists():
                        raise InterruptedError("Stop marker present")
                    session.reuse=reuse
                    session.reset()
                    session.stats.clear()
                    start=len(monitor.rows)
                    future=workers.submit(run_task, prefix,server.server_port,MODEL,session.plan.context,task,seconds)
                    while not future.done():
                        server.handle_request()
                    result=future.result()
                    turns=session.stats[:]
                    elapsed=sum(r.get("elapsed_s",0)-r.get("first_s",0) for r in turns)
                    accepted=sum(r.get("accepted",0) for r in turns)
                    result.update(cycle=cycle,reuse=reuse,memory=monitor.report(start),
                        engine=turns,draft_accepted_per_ms=accepted/(1000*elapsed) if elapsed>0 else None)
                    rows.append(result)
                    print(task,"reuse",reuse,"pass",result["passed"],"stop",result["normal_stop"],
                          "wall",result["elapsed_s"],"cached",result["cached_tokens"],flush=True)
    return rows
