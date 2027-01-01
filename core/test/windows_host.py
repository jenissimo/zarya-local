# SPDX-License-Identifier: Apache-2.0
"""Native Windows Blood client. Require PSEC by default and stop a whole job on timeout."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from console import serve


def exercise(exe, work, home, env, step):
    def answer(n, _body):
        if n == 1:
            return [("tool", "bash", step)]
        return [("content", "Finished.")]

    url, _requests = serve(answer)
    home.mkdir()
    process = subprocess.run(
        [exe, "--json", "-p", "Check a synthetic fixture."], stdin=subprocess.DEVNULL,
        capture_output=True, timeout=20, cwd=work,
        env=dict(env, ZARYA_HOME=str(home), ZARYA_LANG="en", ZARYA_URL=url, ZARYA_RISK_JUDGE="0"))
    assert process.returncode == 0, process.stderr[-400:]
    results = [e for e in map(json.loads, process.stdout.splitlines()) if e["type"] == "result"]
    assert len(results) == 1, results
    return results[0]


def main(exe):
    with tempfile.TemporaryDirectory(prefix="zarya native host ") as temp:
        root = Path(temp).resolve()
        work = root / "project"
        work.mkdir()
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("ZARYA_") or k.upper() == "ZARYA_BASH"}
        env.update(TMP=temp, TEMP=temp, TMPDIR=temp)
        # Missing compatible Bash means no policy can be probed. An otherwise
        # valid direct command must not accidentally run outside the sandbox.
        wc = exe.parent / "blood-bin" / "bwc.exe"
        assert wc.is_file()
        (work / "test.txt").write_bytes(b"first\nsecond\n")
        result = exercise(exe, work, root / "denied", dict(env, ZARYA_BASH=str(root / "absent.exe")),
                          {"argv": [str(wc), "-l", "test.txt"]})
        assert result["bad"] and "PSEC" in result["text"], result

        # Prove that the descendant started. After the timeout even the
        # grandchild must be gone before it can write its delayed marker.
        env.update(ZARYA_REQUIRE_SANDBOX="1")
        result = exercise(exe, work, root / "timed", env, {
            "command": "(printf started > begun.txt; sleep 2; printf late > late.txt) & wait",
            "timeout": 0.75})
        assert (work / "begun.txt").read_bytes() == b"started", result
        assert result["bad"] and "tim" in result["text"].lower(), result
        time.sleep(2.1)
        assert not (work / "late.txt").exists()
        print("PASS missing PSEC refused and timed-out child tree stopped")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit("Usage on Windows: python -B core/test/windows_host.py PATH_TO_NATIVE_ZARYA_EXE")
    main(Path(sys.argv[1]).resolve(strict=True))
