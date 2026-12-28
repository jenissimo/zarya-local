"""Read-only first-run hardware inventory. No model fit or driver compatibility checks."""

import argparse
import csv
import ctypes
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess

MIB = 1024 * 1024
GPU_QUERY = ("--query-gpu=index,name,memory.total,memory.free", "--format=csv,noheader,nounits")


def _read(*command):
    try:
        p = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=3, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if p.returncode == 0:
            return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _number(value):
    try:
        value = int(value)
        return value if value >= 0 else None
    except (ValueError, TypeError):
        return None


def _windows_ram():
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
            ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
            ("rest", ctypes.c_uint64 * 5),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.total // MIB, status.available // MIB
    return None, None


def _linux_ram():
    data = {}
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[2] == "kB" and fields[0] in ("MemTotal:", "MemAvailable:"):
            value = _number(fields[1])
            if value is not None:
                data[fields[0]] = value // 1024
    return data.get("MemTotal:"), data.get("MemAvailable:")


def _ram(system, arch):
    total, available, unified = None, None, None
    try:
        if system == "Windows":
            total, available = _windows_ram()
        elif system == "Linux":
            total, available = _linux_ram()
        elif system == "Darwin":
            # hw.optional.arm64 also identifies Apple Silicon under Rosetta.
            arm = _number(_read("/usr/sbin/sysctl", "-n", "hw.optional.arm64"))
            unified = True if arch == "arm64" else (None if arm is None else arm == 1)
            size = _number(_read("/usr/sbin/sysctl", "-n", "hw.memsize"))
            if size:
                total = size // MIB
    except (OSError, UnicodeError, AttributeError):
        pass
    return {"total_mib": total, "available_mib": available, "unified": unified}


def _smi_path(system):
    # Use standard driver locations. Do not execute a program in the working directory.
    if system == "Windows":
        roots = (("SystemRoot", "System32/nvidia-smi.exe"),
                 ("ProgramFiles", "NVIDIA Corporation/NVSMI/nvidia-smi.exe"))
        candidates = [Path(os.environ[key]) / suffix for key, suffix in roots if key in os.environ]
    else:
        candidates = [Path(d) / "nvidia-smi" for d in ("/usr/bin", "/usr/local/bin", "/usr/lib/wsl/lib")]
    for path in candidates:
        if path.is_absolute() and path.is_file():
            return str(path)
    return None


def _gpus(system, warnings):
    if system not in ("Linux", "Windows"):
        return []
    cards = {}
    try:
        exe = _smi_path(system)
        data = _read(exe, *GPU_QUERY) if exe else None
    except OSError:
        data = None
    partial = False
    for line in (data or "").splitlines():
        try:
            index, name, total, free = next(csv.reader([line], skipinitialspace=True, strict=True))
        except (ValueError, csv.Error, StopIteration):
            partial = True
            continue
        index, total, free = _number(index), _number(total), _number(free)
        if index is None or index in cards:
            partial = True
            continue
        if total == 0:
            total = None
        if total is not None and free is not None and free > total:
            free = None
        if total is None or free is None:
            partial = True
        if not name or not name.isprintable() or any(c in name for c in "/\\:"):
            name = "NVIDIA"
        cards[index] = {"index": index, "name": name, "total_mib": total, "free_mib": free}
    if not cards:
        warnings.append("No NVIDIA metrics available from nvidia-smi.")
    elif partial:
        warnings.append("Some NVIDIA metrics were missing or invalid.")
    return [cards[i] for i in sorted(cards)]


def _disk_free(path):
    # A proposed installation directory need not exist yet.
    try:
        if str(path).startswith(("//", "\\\\")):
            return None
        path = path.absolute()
        while True:
            try:
                return shutil.disk_usage(path).free // MIB
            except FileNotFoundError:
                if path == path.parent:
                    return None
                path = path.parent
    except (OSError, ValueError):
        return None


def _profile(ram, gpus):
    def choice(key, status, reason, index=None):
        return {"id": key, "status": status, "gpu_index": index, "reason": reason}

    # Classify a single board, allowing a small reserve in reported totals.
    for threshold, key, status in ((23, "nvidia-24gb", "candidate"), (15, "nvidia-16gb", "experimental")):
        cards = [g for g in gpus if (g["total_mib"] or 0) >= threshold * 1024]
        if cards:
            card = max(cards, key=lambda g: g["free_mib"] if g["free_mib"] is not None else -1)
            return choice(key, status, "Based on total memory of one GPU. Model fit is unverified.",
                          card["index"])
    if ram["unified"] and (ram["total_mib"] or 0) >= 16 * 1024:
        return choice("apple-silicon-16gb", "experimental",
                      "Shared memory includes macOS and applications. Local inference is unverified.")
    return choice("external", "external", "No matching hardware class detected. Use a trusted model server.")


def detect(path: Path) -> dict:
    system = platform.system()
    arch = platform.machine().lower()
    arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(arch, arch)
    warnings = []
    ram = _ram(system, arch)
    if ram["total_mib"] is None or ram["available_mib"] is None:
        warnings.append("Some RAM metrics are unavailable.")
    gpus = _gpus(system, warnings)
    free = _disk_free(path)
    if free is None:
        warnings.append("Target disk free space is unknown.")
    return {"schema": 1, "os": system, "arch": arch, "ram": ram, "gpus": gpus,
            "disk": {"free_mib": free}, "profile": _profile(ram, gpus), "warnings": warnings}


def format_report(report) -> str:
    def size(value):
        return "unknown" if value is None else f"{value:,} MiB"

    ram, profile = report["ram"], report["profile"]
    lines = [
        f"{report['os']} {report['arch']}",
        f"{'Unified memory' if ram['unified'] else 'RAM'}  {size(ram['total_mib'])} total, "
        f"{size(ram['available_mib'])} available",
    ]
    for gpu in report["gpus"]:
        lines.append(f"GPU {gpu['index']}  {gpu['name']}  {size(gpu['total_mib'])} total, "
                     f"{size(gpu['free_mib'])} free")
    device = "" if profile["gpu_index"] is None else f" on GPU {profile['gpu_index']}"
    lines.extend([f"Target disk  {size(report['disk']['free_mib'])} free",
                  f"Profile  {profile['id']} ({profile['status']}){device}", profile["reason"]])
    lines.extend("Warning  " + text for text in report["warnings"])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=Path("."), help="local installation destination")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = detect(args.path)
    print(json.dumps(report, indent=2) if args.json else format_report(report))


if __name__ == "__main__":
    main()
