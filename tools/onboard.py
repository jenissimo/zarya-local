# SPDX-License-Identifier: Apache-2.0
"""Interactive Windows entry point. No network access before a positive choice."""
from pathlib import Path
import os
import platform
import stat
import subprocess
import sys

from ze import MODEL, __main__ as cli, gguf, plan, portable
from ze.runtime import assets
from ze.session import Session

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT.parent if (ROOT.parent/"runtime/python.exe").is_file() else ROOT
GIB = 1024 ** 3


def text(en, ru):
    return ru if os.getenv("ZARYA_LANG", "").lower().startswith("ru") else en


def choose_language():
    if "ZARYA_LANG" not in os.environ:
        import ctypes
        if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3ff == 0x19:
            os.environ["ZARYA_LANG"] = "ru"


def agree(prompt):
    return input(prompt + " " + text("[y/N] ", "[д/Н] ")).strip().lower() in {"y","yes","д","да"}


def git_bash():
    configured = os.getenv("ZARYA_BASH")
    if configured:
        path = Path(configured)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Check ZARYA_BASH. Expected an absolute path to Git Bash.")
        return path
    paths = [Path.home()/".zarya/git"]
    for key in ("ProgramFiles","ProgramFiles(x86)","LOCALAPPDATA"):
        if base := os.getenv(key):
            paths.extend((Path(base)/"Git", Path(base)/"Programs/Git"))
    return next((p/"bin/bash.exe" for p in paths if (p/"bin/bash.exe").is_file()),None)


def inventory(cfg):
    """Estimate missing downloads. Full content verification belongs to portable.serve."""
    cache = cfg.cache
    assets._status(cache)
    assets._status(cache/"gguf")
    needed = [(cache/a.name,a.size) for a in assets.ASSETS[cfg.backend]]
    for key in (cfg.target,cfg.draft):
        if key:
            spec = gguf.PROFILES[key]
            needed.append((cache/"gguf"/spec.filename,spec.size))
    missing = 0
    for path,length in needed:
        info = assets._status(path)
        if not info:
            missing += length
        elif not stat.S_ISREG(info.st_mode) or info.st_size != length:
            raise ValueError(f"Unexpected cache entry. Check {path}")
    installed = assets._status(cache/("llama-b13502-"+cfg.backend))
    extra = 0 if installed else assets.INSTALL_BYTES[cfg.backend]
    if missing + extra:
        assets._space(cache,missing+extra)
    return missing


def destination(cache):
    print(text("\nEnter a trusted project directory, or press Enter for a new chat.",
               "\nУкажи путь к доверенному проекту или нажми Enter для нового чата."))
    print(text("The agent can run local commands. Recovery is limited. Type q to quit.",
               "Агент может выполнять локальные команды. Откат ограничен. Для выхода введи q."))
    while True:
        answer = input("> ").strip().strip('"')
        if not answer:
            return None
        if answer.lower() == "q":
            raise EOFError
        folder = Path(answer).expanduser()
        if folder.is_absolute() and folder.is_dir():
            folder = folder.resolve()
            if (folder != Path(folder.anchor) and folder != Path.home()
                    and not folder.is_relative_to(INSTALL)
                    and not folder.is_relative_to(cache.resolve())):
                return folder
        print(text("Use an absolute path to a project outside Zarya and its cache.",
                   "Укажи полный путь к папке проекта за пределами Зари и её кеша."))


def ask_git():
    bash = git_bash()
    if bash:
        return bash
    print(text("Project commands need Git Bash. PortableGit installs in ~/.zarya/git.",
               "Для команд проекта нужен Git Bash. PortableGit установится в ~/.zarya/git."))
    if not agree(text("Download and install PortableGit from GitHub (about 66 MB)?",
                      "Скачать и установить PortableGit с GitHub (около 66 МБ)?")):
        raise EOFError
    shell = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([shell,"-NoProfile","-NonInteractive","-File",ROOT/"core/get-git.ps1"],check=True)
    bash = git_bash()
    if not bash:
        raise ValueError("Install Git for Windows and start Zarya again.")
    return bash


def launch(prefix, client, cfg, profile, check):
    missing = inventory(cfg)
    device = profile.device
    print(f"\n  ZARYA     /     Muse Glimmer 1.5\n\n  {device.name}")
    print(f"  VRAM   {device.gpu_free:,} / {device.gpu_total:,} MiB     "
          f"RAM   {device.host_free:,} / {device.host_total:,} MiB")
    print(f"  CUDA   {cfg.target}    DFlash2 {cfg.draft or 'off'}    {cfg.context:,} tokens")
    print(f"  {text('Cache','Кеш')}   {cfg.cache}")
    print(f"  {text('Download','Скачать')}   {missing/GIB:.2f} {text('GiB','ГиБ')}",flush=True)
    if check:
        print(text("Hardware check only. No downloads or inference.",
                   "Проверено только оборудование. Загрузок и запуска модели не было."))
        return 0
    try:
        folder = destination(cfg.cache)
        if missing:
            print(text("The runtime comes from GitHub and the weights from Hugging Face.",
                       "Движок загрузится с GitHub, веса с Hugging Face."))
            print(text("See app/engine/THIRD_PARTY.md for sources and terms.",
                       "Источники и условия указаны в app/engine/THIRD_PARTY.md."))
            if not agree(text("Download these files and start Glimmer?",
                              "Скачать эти файлы и запустить Glimmer?")):
                return 0
        bash = ask_git() if folder is not None else git_bash()
        args = ["--protect"] if folder is not None else ["--chat"]
        if folder is not None and any((folder / name).is_file() for name in ("AGENTS.md", "CLAUDE.md")):
            if agree(text("Trust this folder's AGENTS.md or CLAUDE.md for this session?",
                          "Доверять инструкциям AGENTS.md или CLAUDE.md в этой папке на время сеанса?")):
                args.append("--trust-project")
        print(text("Verifying files and loading the model…","Проверяю файлы и загружаю модель…"),flush=True)
        with portable.serve(cfg,download=bool(missing),before_start=lambda:cli.guard(profile)) as backend:
            return client(Session(backend,profile),prefix,args,cwd=folder,bash=bash)
    except EOFError:
        return 0


def start(prefix, client, options):
    if options not in ([],["--check"]):
        raise ValueError("Usage: Zarya.exe [--check]")
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64","x86_64"):
        raise ValueError("Windows x64 only. For macOS see docs/UNIFIED.md.")
    choose_language()
    if not (prefix/"zarya.exe").is_file() or not (prefix/"lua/look.lua").is_file():
        raise ValueError("Extract the complete Zarya archive or build the client first.")
    try:
        device = plan.detect()
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValueError(text("Check the NVIDIA driver and nvidia-smi. This build requires CUDA 12.4.",
                              "Проверь драйвер NVIDIA и nvidia-smi. Нужна поддержка CUDA 12.4.")) from exc
    try:
        profile = plan.choose(device,backend="cuda")
    except ValueError as exc:
        raise ValueError(text("Free up GPU and system memory, then try again.",
                              "Освободи видеопамять и оперативную память и повтори запуск.")+
                         f" RAM {device.host_free:,} MiB, VRAM {device.gpu_free:,} MiB.") from exc
    cfg = portable.Config("cuda",profile.target,profile.draft,profile.context,device.index,MODEL)
    return launch(prefix,client,cfg,profile,bool(options))
