"""Silent Zarya + LuaJIT + DLL smoke test with the real Windows TUI."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

import run


def test_patch():
    plain = 'zarya.title(function(app)\n  return app.phase\nend)\n'
    old = run.TITLE.sub(run.OLD_PULSE, plain)
    current = run.patch(plain)
    assert run.patch(current) == run.patch(old) == current
    assert current.count("vibe_pulse") == 1 and "vibe_check_review" in current
    for custom in (plain + plain, old.replace(">= 120", ">= 200")):
        try:
            run.patch(custom)
        except ValueError:
            continue
        raise AssertionError("Replaced an unrecognized title hook")


# This extra module sorts after vibe.lua, so it observes the actual handlers'
# results without registering replacement callbacks in the music plugin.
PROBE = """
local task, pulses, moves, written, invalid = 0, 0, 0, 0, 0
local last, settled, phase
zarya.on("task", function() task = zarya.share.vibe_test.phase end)
zarya.on("vibe_pulse", function()
  local app, voice = zarya.app, zarya.share.vibe_test
  pulses = pulses + 1
  if not app.active or (last and app.now - last < 120) then invalid = invalid + 1 end
  if app.written > written and voice.count == app.written and voice.phase == 1 then
    moves = moves + 1
  end
  written, last = app.written, app.now
end)
zarya.on("settled", function(reason)
  settled, phase = reason, zarya.share.vibe_test.phase
  zarya.say("Stream settled")
end)
zarya.command("vibecheck", "Probe", function()
  return ("Probe task=%d pulses=%d moves=%d written=%d invalid=%d settled=%s phase=%d")
    :format(task, pulses, moves, written, invalid, settled, phase)
end)
"""
REPORT = re.compile(r"Probe task=(\d+) pulses=(\d+) moves=(\d+) written=(\d+) "
                    r"invalid=(\d+) settled=(\w+) phase=(\d+)")

# Observe native UI events only. The installed plugin, DLL, bank, and theme
# are loaded in place with the host's normal Lua search path.
INSTALLED_PROBE = """
local pulses, chunks, invalid, last, written = 0, 0, 0, nil, 0
zarya.on("vibe_pulse", function()
  local app = zarya.app
  if not app.active or (last and app.now - last < 120) then invalid = invalid + 1 end
  pulses = pulses + 1
  if app.written > written then chunks = chunks + 1 end
  written, last = app.written, app.now
end)
zarya.on("settled", function(reason)
  zarya.say(("Radio probe pulses=%d chunks=%d invalid=%d settled=%s")
    :format(pulses, chunks, invalid, reason))
end)
"""
INSTALLED_REPORT = re.compile(r"Radio probe pulses=(\d+) chunks=(\d+) invalid=0 settled=done")


@contextmanager
def local_stream(console):
    def answer(number, body):
        for word in "The silent test streams a short answer one piece at a time to exercise the live music controls.".split():
            yield "content", word + " "
            yield 0.08

    # console.serve returns only an address and the request list. Keep a
    # handle to close its loopback listener when run inside a test suite.
    factory = console.ThreadingHTTPServer
    server = None

    def capture(*args):
        nonlocal server
        server = factory(*args)
        return server

    with patch.object(console, "ThreadingHTTPServer", capture):
        model = console.serve(answer)
    try:
        yield model
    finally:
        server.shutdown()
        server.server_close()


def check_installed(console, home, work, exe):
    (home / "lua").mkdir(parents=True)
    (home / "lua" / "zz_radio_probe.lua").write_text(INSTALLED_PROBE, encoding="utf-8")
    assert "ZARYA_LUA" not in os.environ and os.environ["ZARYA_VIBE_OFFLINE"] == "1"
    with patch.object(console, "EXE", exe), local_stream(console) as (url, requests):
        print("Testing", exe, "with", console.__file__)
        z = console.Zarya(cwd=work, ZARYA_URL=url)
        try:
            z.ready()
            for cmd, expected in [
                ("/radio", "Radio synthwave 20%  offline  waiting for task"),
                ("/radio techno", "Radio techno 20%  offline"),
                ("/radio 12", "Radio techno 12%  offline"),
                ("/vibe status", "Vibe techno 12%  offline"),
            ]:
                z.key(cmd + "\r")
                assert z.until(expected), z.screen()
            assert not requests
            z.key("Tell me about this stream.\r")
            assert z.until("The silent test"), z.screen()
            z.key("/radio synthwave\r")
            assert z.until("Radio synthwave 12%  offline"), z.screen()
            assert z.until(INSTALLED_REPORT.search, 10), z.screen()
            report = INSTALLED_REPORT.search(z.screen())
            print(report.group())
            pulses, chunks = map(int, report.groups())
            assert pulses >= chunks >= 2 and len(requests) == 1
            z.key("/radio status\r")
            assert z.until("Radio synthwave 12%  offline  waiting for task"), z.screen()
            z.key("/radio off\r")
            assert z.until("Radio off"), z.screen()
            z.key("/exit\r")
            assert z.ended(), z.screen()
        finally:
            if z.alive():
                z.close()
                z.ended()
            z.shut()


def test_host(prefix=None, core=None):
    here = Path(__file__).resolve().parent
    core = core.resolve(strict=True) if core else run.ROOT / "core"
    with tempfile.TemporaryDirectory(prefix="zarya-vibe-test-") as tmp:
        home, work = Path(tmp) / "state", Path(tmp) / "project"
        work.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("ZARYA_")}
        env.update(ZARYA_VIBE_OFFLINE="1", ZARYA_HOME=str(home), ZARYA_LANG="en", ZARYA_FX="calm")
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "path", [
            str(here), str(core / "test"), *sys.path,
        ]):
            import console

            if prefix:
                exe = (prefix / "zarya.exe").resolve(strict=True)
                return check_installed(console, home, work, exe)

            with (run.overlay(env) as child_env, patch.object(console, "EXE", run.EXE),
                  local_stream(console) as (url, requests)):
                layers = run.lua_layers(child_env)
                assert layers[:-1] == [run.EXE.parent / "lua", home / "lua"]
                with (layers[-1] / "vibe.lua").open("a", encoding="utf-8") as plugin:
                    plugin.write("\nzarya.share.vibe_test = s\n")
                (layers[-1] / "zz_vibe_probe.lua").write_text(PROBE, encoding="utf-8")
                z = console.Zarya(cwd=work, ZARYA_LUA=child_env["ZARYA_LUA"], ZARYA_URL=url)
                try:
                    z.ready()
                    for index, cmd in enumerate(("night", "status"), 1):
                        z.key(f"/vibe {cmd}\r")
                        assert z.until(lambda s: s.count("Vibe night") == index
                                       and s.count("offline") == index), z.screen()
                    assert not requests
                    z.key("Tell me about this stream.\r")
                    assert z.until("Stream settled", 10), z.screen()
                    assert len(requests) == 1
                    z.key("/vibecheck\r")
                    assert z.until(REPORT.search), z.screen()
                    report = REPORT.search(z.screen())
                    print(report.group())
                    task, pulses, moves, written, invalid, reason, phase = report.groups()
                    assert (task, invalid, reason, phase) == ("1", "0", "done", "4")
                    assert int(pulses) >= int(moves) >= 2 and int(written) >= int(moves)
                    z.key("/vibe off\r")
                    assert z.until("Vibe off"), z.screen()
                    z.key("/exit\r")
                    assert z.ended(), z.screen()
                finally:
                    if z.alive():
                        z.close()
                        z.ended()
                    z.shut()
            assert not layers[-1].parent.exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, help="Exercise an installed /radio instead of the temporary overlay")
    parser.add_argument("--core", type=Path, help="Client source directory containing test/console.py")
    args = parser.parse_args()
    test_patch()
    test_host(args.prefix, args.core)
    if args.prefix:
        print("PASS: installed /radio via ConPTY, toggle, styles, volume, stream, status, off, exit")
    else:
        print("PASS: Zarya + LuaJIT (ConPTY), night, status, stream, off, exit, overlay removed")
