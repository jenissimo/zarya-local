# SPDX-License-Identifier: Apache-2.0
"""Diagnostics and offline integration checks for an installed Blood client."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys

import native_setup

ROOT = Path(__file__).resolve().parents[1]
# No Cargo, legacy exe, developer worktree data or model weights. The
# reader comparisons use fixed reference data. Live comparisons run separately.
EDITOR = ("access_parity agent blocks changes compact console controls crew crew_live diff events fold gloss goal guides ignore images input language laptop live markdown network "
          "plugin_files plugin_dialog plugins hooks preview quick "
          "private_live radio reader reader_jump reader_notes rhythm roles scenes orbit fx arrival crt juice search stats steer templates terminal themes thoughts tui tui_restore workflow").split()
ENGINE = "engine_stop engine scene_engine model crew_engine worker collect safety sessions iterations recovery undo_history publication undo_parity".split()
WALL = "access approval child_life crew_wall evidence intent interrupt judge output sandbox spec workers".split()
JOBS = "jobs job_modes job_checks scene_jobs".split()


def installed(prefix):
    from onboard import native_blood
    path = prefix.resolve(strict=True)
    if not native_blood(path) or not (path / "zarya.exe").is_file():
        raise ValueError("Expected a native installation. For a legacy client run tools/project.py directly.")
    return path


def run_checks(prefix, wall):
    if sys.flags.optimize:
        raise ValueError("Run checks without -O")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("ZARYA_") and k.upper() not in ("PYTHONOPTIMIZE", "PYTHONPATH", "PYTHONHOME")}
    env["ZARYA_TEST_PREFIX"] = str(prefix)
    exe = prefix / "zarya.exe"
    if wall:
        from onboard import git_bash
        bash = git_bash()
        if not bash:
            raise ValueError("The --wall tests require sandbox-compatible Git Bash. Set ZARYA_BASH.")
        env["ZARYA_BASH"] = str(bash)
        if os.environ.get("ZARYA_TEST_BUN"):
            env["ZARYA_TEST_BUN"] = os.environ["ZARYA_TEST_BUN"]
    else:
        print("Sandbox suites are separate. Add --wall to exercise Git Bash and process isolation.", flush=True)
    python = [sys.executable, "-B", "-X", "utf8"]
    subprocess.run([*python, "-m", "unittest", "discover", "-s", "tools"],
                   cwd=ROOT, env=env, check=True, timeout=180)
    # Scripted loopback calls exercise the same custom tool protocol as
    # engine benchmarks. The fixture supplies synthetic usage and timings.
    subprocess.run([*python, "-m", "unittest", "discover", "-s", "tests", "-p", "test_bench.py"],
                   cwd=ROOT / "engine", env={**env, "ZE_BENCH_PREFIX": str(prefix)},
                   check=True, timeout=120)

    def group(names):
        for name in names:
            print(f"Running native_{name}", flush=True)
            subprocess.run([*python, ROOT / "core/test" / f"native_{name}.py", exe],
                           cwd=ROOT, env=env, check=True, timeout=240)

    # Keep the fake engine startup/stop tests sequential. Terminal and PSEC
    # fixtures use disposable directories, distinct local servers and consoles.
    with ThreadPoolExecutor(max_workers=2) as pool:
        groups = (ENGINE + (JOBS if wall else []), EDITOR + (WALL if wall else []))
        results = [pool.submit(group, names) for names in groups]
        for result in results:
            result.result()


def main(action, options):
    parser = argparse.ArgumentParser(prog=f"zarya.py {action}", allow_abbrev=False)
    parser.add_argument("--prefix", type=Path, default=ROOT / "out/zarya")
    if action == "check":
        parser.add_argument("--offline", action="store_true", help="Checks are always offline")
        parser.add_argument("--wall", action="store_true", help="Include tests requiring Git for Windows and PSEC")
    args = parser.parse_args(options)
    prefix = installed(args.prefix)
    print(f"Blood client at {prefix}", flush=True)
    if action == "doctor":
        import hardware
        subprocess.run([prefix/"zarya.exe", "--version"], check=True, timeout=15)
        print(hardware.format_report(hardware.detect(prefix)))
        return 0
    native_setup.smoke(prefix)
    if action == "check":
        run_checks(prefix, args.wall)
    return 0
