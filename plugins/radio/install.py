"""Install /radio in one existing Windows Zarya client. No user or source tree edits."""
import argparse
from pathlib import Path
import tempfile

import run


def install(prefix, upgrade=False):
    prefix = prefix.resolve(strict=True)
    lua = prefix / "lua"
    if lua.resolve(strict=True) != lua or not (prefix / "zarya.exe").is_file():
        raise ValueError("Expected an installed Zarya prefix with zarya.exe and a local lua folder")
    look = lua / "look.lua"
    if look.resolve(strict=True) != look:
        raise ValueError("Refusing to edit a linked look.lua")
    original = look.read_bytes()
    text = original.decode("utf-8").replace("\r\n", "\n")
    matches = list(run.TITLE.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected a single standard title callback in {look}")
    block = matches[0].expand(run.PULSE)
    if "vibe_pulse" in text or "vibe_last_pulse" in text:
        if block not in text or text.count("vibe_pulse") != 1:
            raise ValueError(f"Unrecognized radio integration in {look}")
        patched = original
    else:
        patched = run.patched_look([lua]).encode("utf-8")
        if b"\r\n" in original:
            patched = patched.replace(b"\n", b"\r\n")

    assets = {name: (run.BUILD / name).read_bytes() for name in ("bank.bin", "vibe.dll", "vibe.lua")}
    if (assets["vibe.lua"] != (run.BUILD.parent / "vibe.lua").read_bytes()
            or not assets["vibe.dll"].startswith(b"MZ") or not assets["bank.bin"].startswith(b"VB02")):
        raise ValueError("Inconsistent radio build. Run build.cmd first.")
    pending = {}
    for name, data in assets.items():
        path = lua / name
        same = path.exists() and path.read_bytes() == data
        if path.resolve() != path or (path.exists() and not same and not upgrade):
            raise ValueError(f"Refusing to overwrite an existing or linked file: {path}. Use --upgrade for a new radio build.")
        if not same:
            pending[path] = data
    if not pending and patched == original:
        return "Radio already installed"

    with tempfile.TemporaryDirectory(dir=lua, prefix="radio-install-") as folder:
        stage = Path(folder)
        for path, data in pending.items():
            (stage / path.name).write_bytes(data)
        if patched != original:
            (stage / look.name).write_bytes(patched)
        for path in pending:
            (stage / path.name).replace(path)
        if patched != original:
            if look.read_bytes() != original:
                raise ValueError(f"Theme changed during installation: {look}")
            (stage / look.name).replace(look)
    return "Installed /radio"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--upgrade", action="store_true", help="Replace the radio files of an earlier build")
    args = parser.parse_args()
    try:
        print(install(args.prefix, args.upgrade), "in", args.prefix.resolve())
    except (OSError, ValueError) as error:
        parser.error(str(error))
