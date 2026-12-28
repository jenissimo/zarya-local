"""Measure the actual stereo DLL offline. No device is opened."""
import argparse
import ctypes as c
from pathlib import Path
import shutil
import struct
import tempfile
import _ctypes
import numpy as np

RATE = 48000
BUILD = Path(__file__).resolve().parent / "build"


def render(path, style=0, frames=RATE*12, block=960):
    lib = c.CDLL(str(path.resolve()))
    lib.zv_open.argtypes, lib.zv_open.restype = [c.c_int, c.c_uint], c.c_void_p
    lib.zv_set.argtypes = [c.c_void_p] + [c.c_int]*4
    lib.zv_pull.argtypes = [c.c_void_p, c.c_void_p, c.c_uint]
    lib.zv_close.argtypes, lib.zv_close.restype = [c.c_void_p], None
    samples = np.empty((frames, 2), np.int16)
    voice = lib.zv_open(1, 41)
    try:
        assert voice and lib.zv_set(voice, style, 100, 2, 100) == 0
        for i in range(0, frames, block):
            assert lib.zv_pull(voice, samples.ctypes.data + 4*i, min(block, frames-i))
    finally:
        if voice:
            lib.zv_close(voice)
        _ctypes.FreeLibrary(lib._handle)
    return samples.astype(float)/32768


def distortion(path):
    # Isolate a steady test signal through the real score, mix and gain.
    # Delays are multiples of the oscillator period, so all pads add in phase.
    sine = np.sin(2*np.pi*np.arange(RATE)/64)
    header = bytearray(struct.pack("<4sII", b"VB02", RATE, 92))
    pcm = bytearray()
    for i in range(92):
        signal = np.rint(sine*26000).astype("<i2") if 27 <= i < 41 else np.zeros(1, "<i2")
        header.extend(struct.pack("<IIf", len(signal), 1, 1.0))
        pcm.extend(signal.tobytes())
    with tempfile.TemporaryDirectory() as folder:
        dll = Path(folder)/"vibe.dll"
        shutil.copyfile(path, dll)
        dll.with_name("bank.bin").write_bytes(header + pcm)
        y = render(dll, frames=24000)[16000:24000, 0].reshape(-1, 64)
    # Fit gain cycle by cycle to exclude slow changes in the envelope.
    x = sine[:64]
    clean = ((y @ x)/(x @ x))[:, None] * x
    assert np.max(abs(y)) > .25
    return 10*np.log10(np.mean((y-clean)**2)/np.mean(clean**2))


def check(path, enforce):
    db = distortion(path)
    print(path, "750 Hz residual %.2f dB" % db)
    if enforce:
        assert db < -70
    for style in [0, 1]:
        x = render(path, style)
        assert np.array_equal(x, render(path, style, block=7163))
        peak = abs(x).max()
        print("style %d peak %.3f RMS %.2f dBFS" %
              (style, peak, 10*np.log10(np.mean(x*x))))
        assert .25 < peak < .94
        if not style:
            i = 27*7500
            jump = abs(x[i]-x[i-1]).max()
            print("kick onset jump %.6f FS" % jump)
            if enforce:
                assert jump < .015
    if enforce:
        for style in range(2, 18):
            x = render(path, style, RATE*8)
            assert np.array_equal(x, render(path, style, RATE*8, block=7163)), style
            assert .2 < abs(x).max() < .87, style
        print("16 live styles: peak and block size OK")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--baseline", type=Path)
    p.add_argument("--dll", type=Path, default=BUILD/"vibe.dll")
    opts = p.parse_args()
    if opts.baseline:
        check(opts.baseline, False)
    check(opts.dll, True)
