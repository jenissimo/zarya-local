"""Build and check the Glimmer-only library with MSVC and CUDA, without loading a model."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


SOURCE = Path(__file__).resolve().parent
API = """qe_create qe_destroy qe_max_context qe_set_sampling qe_set_penalty qe_start3
qe_step_batch qe_spec_step qe_reset qe_release qe_slot_info qe_slot_fault
qe_probe_cached qe_last_reused qe_trim qe_logits_capture qe_logits_read
qe_vision_init qe_vision_submit qe_start_vision qe_set_steering_ex qe_draft_stats
qe_w2_storage qe_w2_stats glimmer_gsq_variant glimmer_has_drafter""".split()


def msvc():
    env = os.environ.copy()
    if env.get("VSCMD_ARG_TGT_ARCH") == "x64" and shutil.which("cl"):
        return env
    where = Path(env["PROGRAMFILES(X86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    vs = subprocess.check_output([where, "-latest", "-version", "[17.0,18.0)", "-products", "*", "-requires",
                                  "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                  "-property", "installationPath", "-utf8"]).decode("utf-8-sig").strip()
    if not vs:
        raise RuntimeError("Install Visual Studio 2022 with the C++ x64 tools and Windows SDK.")
    env["ZE_DEV_CMD"] = str(Path(vs) / "Common7/Tools/VsDevCmd.bat")
    lines = subprocess.check_output(
        'cmd.exe /d /u /c call "%ZE_DEV_CMD%" -arch=x64 -host_arch=x64 -no_logo >nul && set',
        env=env).decode("utf-16-le")
    for line in lines.splitlines():
        key, sep, value = line.partition("=")
        if key and sep:
            env[key.upper()] = value
    return env


def inspect_dll(dll, expected):
    lib = ctypes.CDLL(str(dll))
    lib.ze_abi.argtypes, lib.ze_abi.restype = [], ctypes.c_int
    lib.ze_cuda_archs.argtypes, lib.ze_cuda_archs.restype = [], ctypes.c_char_p
    arches = lib.ze_cuda_archs().decode("ascii").split(",")
    if lib.ze_abi() != 1 or arches != expected:
        raise RuntimeError(f"Unexpected ABI or CUDA target list {arches}")
    for name in API:
        getattr(lib, name)
    return {"abi": 1, "cuda_archs": arches, "exports_checked": len(API) + 2,
            "sha256": hashlib.sha256(dll.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", default="86,89", choices=["86", "89", "86,89"])
    parser.add_argument("--build", type=Path, help="Separate CMake output directory")
    parser.add_argument("--cuda", type=Path, help="CUDA toolkit root (default CUDA_PATH_V13_0)")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--ggml-include", type=Path)
    parser.add_argument("--ggml-library", type=Path)
    parser.add_argument("--model", type=Path, help="Optional trusted IQ3_S or IQ3_XXS file for CPU tests")
    parser.add_argument("--draft", action="append", type=Path, help="L3 or Q4_K for CPU tests (repeatable)")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This backend requires 64-bit Windows.")
    if bool(args.ggml_include) != bool(args.ggml_library):
        parser.error("Pass --ggml-include and --ggml-library together.")
    if args.jobs < 1:
        parser.error("Choose a positive job count.")
    if not args.cuda and not os.environ.get("CUDA_PATH_V13_0"):
        parser.error("Install CUDA 13.0 or set --cuda.")
    toolkit = (args.cuda or Path(os.environ["CUDA_PATH_V13_0"])).resolve(strict=True)
    nvcc = (toolkit / "bin/nvcc.exe").resolve(strict=True)
    env = msvc()
    env["CUDA_PATH"] = str(toolkit)
    env["PATH"] = str(toolkit / "bin") + os.pathsep + env["PATH"]
    build = (args.build or SOURCE / ".build" / ("sm" + args.arch.replace(",", "_"))).resolve()
    if build == SOURCE:
        parser.error("Choose a build directory separate from native sources.")
    build.mkdir(parents=True, exist_ok=True)
    # CUDA 13.0 may generate an unquoted redirection into TEMP. Use a separate
    # compiler temp directory even if the requested build path contains spaces.
    base = build if " " not in str(build) else Path(tempfile.gettempdir())
    if " " in str(base):
        parser.error("Use a build directory without spaces for nvcc 13.0.")
    tmp = base / "ze-nvcc"
    tmp.mkdir(exist_ok=True)
    env["TEMP"] = env["TMP"] = str(tmp)
    arches = args.arch.split(",")
    cmake = ["cmake", "-S", SOURCE, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
             "-DCMAKE_TRY_COMPILE_CONFIGURATION=Release", "-DCMAKE_MSVC_DEBUG_INFORMATION_FORMAT=Embedded",
             f"-DCMAKE_CUDA_COMPILER={nvcc.as_posix()}", "-DCMAKE_CUDA_ARCHITECTURES=" + ";".join(arches)]
    targets = ["zarya_glimmer", "glimmer_gguf_unit", "draft_unit", "glimmer_run"]
    if args.ggml_include:
        cmake += ["-DGGML_INCLUDE=" + str(args.ggml_include.resolve(strict=True)),
                  "-DGGML_LIBRARY=" + str(args.ggml_library.resolve(strict=True))]
        targets.append("gsq_product")
    else:
        cmake += ["-UGGML_INCLUDE", "-UGGML_LIBRARY"]

    def run(*command):
        # On Windows subprocess executable search does not honor a custom
        # child's PATH until after the child process has started.
        tool = shutil.which(str(command[0]), path=env["PATH"])
        if not tool:
            raise FileNotFoundError(command[0])
        subprocess.run([tool, *command[1:]], env=env, check=True)

    run(*cmake)
    run("cmake", "--build", build, "--target", *targets, "-j", str(args.jobs))
    run("ctest", "--test-dir", build, "--output-on-failure")
    if args.model:
        run(build / "glimmer_gguf_unit.exe", args.model)
        if args.ggml_include:
            run(build / "gsq_product.exe", "--cpu", args.model)
    if args.draft:
        run(build / "draft_unit.exe", *args.draft)
    stage = build / "install"
    run("cmake", "--install", build, "--prefix", stage)
    for source in (SOURCE / "LICENSE.QEngine", SOURCE / "src/models/glimmer/kernels/gsq_LICENSE.txt",
                   SOURCE.parent / "LICENSE", SOURCE / "ORIGINS.md", SOURCE / "upstream.json"):
        if source.read_bytes() != (stage / source.name).read_bytes():
            raise RuntimeError(f"Missing or altered source notice {source.name}")
    with os.add_dll_directory(str(toolkit / "bin")):
        report = inspect_dll(stage / "zarya_glimmer.dll", arches)
    print(json.dumps(report, indent=2))
    print(stage / "zarya_glimmer.dll")


if __name__ == "__main__":
    main()
