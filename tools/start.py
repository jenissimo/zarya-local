"""Run the installed client with the saved loopback profile, from the current project."""
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

BASE = Path(__file__).resolve().parent
NAME = "local-model.json"


def valid_int(n, limit):
    return type(n) is int and 0 < n <= limit


def choose(rows, requested=None, cap=None):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Unexpected model list")
    rows = [row for row in rows if requested is None or row.get("id") == requested]
    if len(rows) != 1:
        raise ValueError("Select one available model with --model ID")
    model = rows[0].get("id")
    if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._:/+-]{0,255}", model):
        raise ValueError("Unexpected model ID")
    if cap is not None and not valid_int(cap, 2**31-1):
        raise ValueError("Invalid context limit")
    limit = rows[0].get("max_model_len")
    if limit is not None and not valid_int(limit, 2**31-1):
        raise ValueError("Invalid server context limit")
    if limit is None and cap is None:
        raise ValueError("The server did not report a limit. Supply --context TOKENS")
    context = min(n for n in (limit, cap, 262144) if n is not None)
    if context < 4096:
        raise ValueError("Setup expects at least 4096 tokens for instructions, tools and output. "
                         "Use the executable directly for smaller custom tool sets.")
    return {"model": model, "context": context}


def discover(port, model=None, context=None):
    if not valid_int(port, 65535):
        raise ValueError("Expected a loopback port between 1 and 65535")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/v1/models", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Loopback /v1/models returned HTTP {response.status}")
        body = response.read(65537)
        if len(body)>65536:
            raise ValueError("Oversize model list")
        listing = json.loads(body)
        if not isinstance(listing, dict):
            raise ValueError("Unexpected server response")
        return {"port":port, **choose(listing.get("data"), model, context)}
    finally:
        conn.close()


def save(prefix, profile):
    path = prefix / NAME
    if path.exists():
        if json.loads(path.read_bytes()) != profile:
            raise ValueError("Existing profile differs. Use a new prefix or move local-model.json aside")
        return
    with path.open("x", encoding="utf8", newline="\n") as f:
        json.dump(profile, f, indent=2)
        f.write("\n")


def client_path(prefix, *, reference=False):
    if os.name == "nt":
        exe = prefix / "zarya.exe"
        if not reference:
            marker = prefix / "native-blood.txt"
            expected = b"zarya-blood-v1\n"
            try:
                info = marker.lstat()
            except FileNotFoundError:
                raise ValueError("Missing Blood client marker") from None
            if (not stat.S_ISREG(info.st_mode) or info.st_size != len(expected)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or marker.read_bytes() != expected):
                raise ValueError("Invalid Blood client marker")
        return exe
    return prefix / ("zarya" if reference else "zarya-posix")


def launch(*, reference=False):
    if any(arg in ("-m","--model") for arg in sys.argv[1:]):
        raise ValueError("This launcher uses the configured ID. Run zarya directly for another model")
    exe = client_path(BASE, reference=reference)
    if exe.is_symlink():
        raise ValueError("Refusing a linked client")
    if not exe.is_file():
        raise ValueError("Missing reference client" if reference else "Missing installed Blood client")
    profile = json.loads((BASE / NAME).read_bytes())
    if not isinstance(profile, dict) or set(profile) != {"port","model","context"}:
        raise ValueError("Missing or malformed local-model.json")
    live = discover(**profile)
    model = live["model"]
    inherited = {k:v for k,v in os.environ.items()
                 if not k.upper().startswith("ZARYA_") or k.upper() in ("ZARYA_BASH","ZARYA_LANG","ZARYA_HOME","ZARYA_PROTECT",
                                                       "ZARYA_REQUIRE_SANDBOX","ZARYA_STREAM_TIMEOUT","ZARYA_NO_SESSION")}
    env = {**inherited, "ZARYA_URL": f"http://127.0.0.1:{live['port']}/v1",
           "ZARYA_MODEL": model, "ZARYA_CONTEXT": str(live["context"])}
    if not reference and os.name == "nt":
        value = os.environ.get("ZARYA_TUI", "1")
        env["ZARYA_TUI"] = value if value in ("0", "1") else "1"
    return subprocess.call([exe, *sys.argv[1:]], env=env)


if __name__ == "__main__":
    try:
        sys.exit(launch())
    except (OSError, ValueError, http.client.HTTPException) as error:
        sys.exit(f"Local model unavailable. Check the trusted server and saved profile. {error}")

