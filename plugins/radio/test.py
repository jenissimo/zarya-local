"""Silent smoke test and 22-second previews from LuaJIT + the actual DLL."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import wave

from run import HERE, ROOT

BUILD = HERE / 'build'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--controls', action='store_true',
                    help='Test /radio and /vibe offline without WinMM calls or writing previews')
args = parser.parse_args()
if (BUILD / 'vibe.lua').read_bytes() != (HERE / 'vibe.lua').read_bytes():
    raise SystemExit("Stale build/vibe.lua. Run build.cmd first.")
# A build of the client leaves its LuaJIT in the Cargo target.
jit = os.getenv('LUAJIT') or shutil.which('luajit') or next(
    exe for target in ('target', '.lab/core-target', 'core/target') for exe in
    (ROOT / target / 'release/build').glob('mlua-sys-*/out/luajit-build/build/src/luajit.exe'))
extra = ['--controls'] if args.controls else []
subprocess.run([jit, 'test.lua', str(BUILD), str(ROOT / 'core/src/core.lua'), *extra], cwd=HERE, check=True,
               env=dict(os.environ, ZARYA_VIBE_OFFLINE='1'))
if args.controls:
    raise SystemExit(0)
import numpy as np

tracks = []
for mode in ['night', 'press']:
    path = BUILD / f'test-{mode}.pcm'
    data = path.read_bytes()
    samples = np.frombuffer(data, dtype='<i2').reshape(-1, 2)
    peak = np.max(np.abs(samples.astype(float)))
    rms = np.sqrt(np.mean((samples.astype(float)/32768)**2))
    print(f'{mode}: {len(samples)/48000:.2f}s, peak {peak}, RMS {20*np.log10(rms):.2f} dBFS')
    assert len(samples) == 48000*22 and 1500 < peak < .94*32768*.20
    assert not samples[-32000:].any() and (samples[:,0]!=samples[:,1]).any()
    with wave.open(str(path.with_suffix('.wav')), 'wb') as out:
        out.setparams((2,2,48000,0,'NONE','not compressed'))
        out.writeframes(data)
    tracks.append(samples)
    path.unlink()
assert not np.array_equal(*tracks)
