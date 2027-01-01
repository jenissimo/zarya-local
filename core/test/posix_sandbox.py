# SPDX-License-Identifier: Apache-2.0
"""Run the Linux x86-64 adapter checks locally or in an offline QEMU guest.

The guest uses an explicit trusted kernel, a temporary initramfs, no network,
no host directories or disks and unprivileged fixture processes. No install,
kernel update or elevated privileges are required on the host.
"""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time

CORE = Path(__file__).resolve().parents[1]


def build(output, *sources, static=False, defines=()):
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
                    *(["-static"] if static else []),
                    *("-D" + define for define in defines),
                    *(CORE / src for src in sources), "-o", output], check=True, timeout=60)


def guest(work, root, kernel, client=None):
    build(root / "init", "test/posix_sandbox_vm.c", static=True)
    build(root / "budget-test", "test/posix_cgroup_vm.c", static=True)
    for name in ("tmp", "dev", "etc"):
        (root / name).mkdir()
    (root / "etc/ld.so.cache").touch()
    files = [("/usr/bin/cat", "usr/bin/cat"),
             ("/lib/x86_64-linux-gnu/libc.so.6", "usr/lib/x86_64-linux-gnu/libc.so.6"),
             ("/lib64/ld-linux-x86-64.so.2", "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")]
    if client:
        build(root / "filter-test", "test/posix_filter_vm.c", static=True)
        (root / "proc").mkdir()
        (root / "fixture-home").mkdir()
        (root / "etc/passwd").write_text("tester:x:1000:1000::/fixture-home:/bin/false\n", encoding="ascii")
        files += [(client, "zarya-posix"), ("/usr/bin/wc", "usr/bin/wc")]
        for lib in ("libm.so.6", "libgcc_s.so.1"):
            files.append(("/lib/x86_64-linux-gnu/" + lib, "usr/lib/x86_64-linux-gnu/" + lib))
    for orig, dest in files:
        path = root / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(orig, path)
        path.chmod(0o755)
    (root / "usr/lib64").mkdir()
    (root / "usr/lib64/ld-linux-x86-64.so.2").symlink_to("../lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
    # cpio preserves the builder's umask. Make every synthetic trust
    # directory look like a system directory, even on a group-writable host.
    for folder in (root / "usr", root / "usr/bin", root / "usr/lib64", root / "usr/lib",
                   root / "usr/lib/x86_64-linux-gnu"):
        folder.chmod(0o755)
    for name in ("lib", "lib64"):
        (root / name).symlink_to("usr/" + name)
    archive = work / "fixture.cpio"
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    with archive.open("xb") as out:
        subprocess.run(["cpio", "-o", "-H", "newc", "--owner", "0:0", "--quiet"], cwd=root,
                       input=("\n".join(files) + "\n").encode(), stdout=out, check=True, timeout=30)
    log = work / "guest.log"
    args = ["qemu-system-x86_64", "-no-user-config", "-nodefaults", "-display", "none",
            "-monitor", "none", "-serial", "stdio", "-nic", "none", "-no-reboot",
            "-accel", "tcg", "-cpu", "max", "-m", "512", "-kernel", kernel, "-initrd", archive,
            "-append", "console=ttyS0 rdinit=/init quiet panic=-1"]
    with log.open("xb") as out, subprocess.Popen(args, cwd=work, stdin=subprocess.DEVNULL,
                                                 stdout=out, stderr=subprocess.STDOUT) as vm:
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and vm.poll() is None:
                data = log.read_bytes()
                # Wait for the entire result line before terminating QEMU.
                # Its shutdown diagnostic shares the serial log.
                complete = data[:data.rfind(b"\n") + 1].splitlines()
                if any(line in (b"ZARYA_GUEST_OK", b"ZARYA_GUEST_FAILED") for line in complete) or len(data) > 1024 * 1024:
                    break
                time.sleep(0.1)
        finally:
            if vm.poll() is None:
                vm.terminate()
                try:
                    vm.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    vm.kill()
                    vm.wait(timeout=5)
    result = log.read_text(errors="replace")
    print(result[-4096:], flush=True)
    if client and "ZARYA_FILTER_VM_OK" not in result.splitlines():
        raise SystemExit("Missing isolated project-client filter round trip")
    if "ZARYA_GUEST_OK" not in result.splitlines():
        raise SystemExit("The guest did not verify Landlock and seccomp enforcement")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, help="boot this trusted local kernel in QEMU")
    parser.add_argument("--client", type=Path, help="also exercise this trusted Linux project client inside QEMU")
    parser.add_argument("--require-landlock", action="store_true",
                        help="fail if the host can exercise only the refusal path")
    args = parser.parse_args()
    if args.client and not args.kernel:
        parser.error("--client requires --kernel")
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0:
        parser.error("run as an ordinary Linux x86-64 user")
    with tempfile.TemporaryDirectory(prefix="zarya-linux-check-") as temp:
        work = Path(temp)
        root = work / "root"
        root.mkdir()
        build(root / "sandbox", "test/posix_sandbox.c", "posix/sandbox_linux.c")
        build(root / "seccomp", "test/posix_sandbox_seccomp.c")
        build(root / "supervise", "test/posix_supervise.c", "posix/supervise_linux.c", "posix/sandbox_linux.c")
        if args.kernel:
            guest(work, root, args.kernel.resolve(strict=True), args.client.resolve(strict=True) if args.client else None)
        else:
            build(root / "supervise-stub", "test/posix_supervise.c", "posix/supervise_linux.c",
                  defines=("ZARYA_SUPERVISE_TEST_STUB",))
            subprocess.run([root / "seccomp"], check=True, timeout=15)
            subprocess.run([root / "supervise-stub"], check=True, timeout=15)
            subprocess.run([root / "supervise"], check=True, timeout=15)
            result = subprocess.run([root / "sandbox", root / "sandbox"], check=True, timeout=15,
                                    stdout=subprocess.PIPE, text=True)
            print(result.stdout, end="")
            if args.require_landlock and "enforcement not exercised" in result.stdout:
                raise SystemExit("A full test requires Landlock ABI 3 or newer")


if __name__ == "__main__":
    main()
