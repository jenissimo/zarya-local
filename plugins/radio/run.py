"""Start Zarya with a temporary, opt-in LuaJIT music extension (Windows)."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = next((p for p in HERE.parents if (p / "core/src/core.lua").is_file()), HERE)
EXE = Path(os.environ.get("ZARYA_EXE") or ROOT / "out/zarya/zarya.exe")
BUILD = HERE / "build"
TITLE = re.compile(r"^([ \t]*zarya\.title\(function\(app\))[ \t]*$", re.MULTILINE)
OLD_PULSE = r"""local vibe_last_pulse = -120
\g<1>
  if app.active and app.now - vibe_last_pulse >= 120 then
    vibe_last_pulse = app.now
    zarya.signal('vibe_pulse')
  end"""
PULSE = r"""local vibe_last_pulse, vibe_reading = -120, false
\g<1>
  local reading = app.reading and not app.active or false
  if reading ~= vibe_reading or zarya.share.vibe_check_review or
      (app.active or reading) and app.now - vibe_last_pulse >= 120 then
    vibe_reading, vibe_last_pulse = reading, app.now
    zarya.signal('vibe_pulse')
  end"""


def lua_layers(env):
    """Mirror main.rs and Windows split_paths, including quoted semicolons."""
    if "ZARYA_LUA" not in env:
        home = Path(env.get("ZARYA_HOME", Path.home() / ".zarya"))
        return [EXE.parent / "lua", home / "lua"]
    layers, part, quoted = [], "", False
    for c in env["ZARYA_LUA"] + ";":
        if c == '"':
            quoted = not quoted
        elif c == ";" and not quoted:
            if part:  # read_dir("") fails in the host, never substitute cwd
                layers.append(Path(part))
            part = ""
        else:
            part += c
    if quoted:
        raise ValueError("Unclosed quote in ZARYA_LUA")
    return layers


def patched_look(layers):
    # ext.rs lets the last directory with the same file name win.
    for layer in reversed(layers):
        look = layer / "look.lua"
        if look.is_file():
            return patch(look.read_text(encoding="utf-8"))
    raise ValueError("No look.lua in Zarya's Lua directories")


def patch(text):
    matches = list(TITLE.finditer(text))
    if len(matches) != 1:
        raise ValueError("Expected one zarya.title(function(app) in look.lua")
    old, new = (matches[0].expand(block) for block in (OLD_PULSE, PULSE))
    if "vibe_pulse" not in text and "vibe_last_pulse" not in text:
        return TITLE.sub(PULSE, text)
    if text.count("vibe_pulse") == 1 and (old in text or new in text):
        return text.replace(old, new)
    raise ValueError("Unrecognized radio integration in look.lua")


def layer_name(path):
    name = str(path)
    return f'"{name}"' if ";" in name else name


@contextmanager
def overlay(env):
    """Make the last Lua layer private to this invocation and its lifetime."""
    layers = lua_layers(env)
    look = patched_look(layers)
    # Live Lua is trusted code. Use a system-protected location, outside the
    # agent's project and writable TEMP. Isolate sibling lang, skills, etc. too.
    local = Path(env["LOCALAPPDATA"]).resolve(strict=True)
    if any(local.is_relative_to(p.resolve()) for p in (Path.cwd(), Path(tempfile.gettempdir()))):
        raise ValueError("LOCALAPPDATA must be outside the project and TEMP")
    with tempfile.TemporaryDirectory(prefix="zarya-vibe-", dir=local) as root:
        lua = Path(root) / "lua"
        lua.mkdir()
        for name in ("vibe.lua", "vibe.dll", "bank.bin"):
            if not (BUILD / name).is_file():
                raise FileNotFoundError(f"Missing {name}. Run {BUILD.parent / 'build.cmd'} first.")
            shutil.copyfile(BUILD / name, lua / name)
        (lua / "look.lua").write_text(look, encoding="utf-8", newline="\n")
        paths = env.get("ZARYA_LUA", ";".join(map(layer_name, layers)))
        yield {**env, "ZARYA_LUA": paths + ";" + layer_name(lua)}


def main():
    try:
        with overlay(os.environ) as env:
            with subprocess.Popen([EXE, *sys.argv[1:]], env=env) as child:
                while True:
                    try:
                        return child.wait()
                    except KeyboardInterrupt:
                        # Both processes share the console. Leave Ctrl+C to
                        # Zarya and keep the DLL in place until it exits.
                        continue
    except (KeyError, OSError, ValueError) as error:
        print(f"Vibe launcher failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
