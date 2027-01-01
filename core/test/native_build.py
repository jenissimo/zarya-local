# SPDX-License-Identifier: Apache-2.0
"""Shared source staging for disposable native client builds."""
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parents[2]


def copy_sources(destination):
    # Keep only inputs staged by the official builder, without a .git tree,
    # caches or a previously built executable.
    for name in ("blood", "windows", "standalone", "native", "lua", "lang", "prompts", "skills", "agents", "vendor"):
        shutil.copytree(ROOT / "core" / name, destination / "core" / name)
    (destination / "reader").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "reader" / "blood", destination / "reader" / "blood")
    (destination / "core" / "src").mkdir()
    shutil.copy2(ROOT / "core/src/core.lua", destination / "core/src")
    radio = destination / "plugins/radio"
    radio.mkdir(parents=True)
    for pattern in ("*.c", "*.h", "vibe.lua"):
        for path in (ROOT / "plugins/radio").glob(pattern):
            shutil.copy2(path, radio)
    (destination / "tools").mkdir()
    for script in (ROOT / "tools").glob("*.py"):
        shutil.copy2(script, destination / "tools" / script.name)
    for name in ("LICENSE", "THIRD_PARTY.md", "SECURITY.md"):
        shutil.copy2(ROOT / name, destination / name)
    shutil.copytree(ROOT / "LICENSES", destination / "LICENSES")
