"""Packs pele for the program: python -I vendor/pack.py. Standard library only. build.rs checks what comes out."""
import hashlib
import lzma
from pathlib import Path

here = Path(__file__).parent / "pele"
raw = (here / "ascii.js").read_bytes()
# The plain LZMA stream without a header: lc 3, lp 0, pb 0. src/lzma.rs knows only these.
packed = lzma.compress(raw, lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "preset": 9 | lzma.PRESET_EXTREME, "lc": 3, "lp": 0, "pb": 0, "dict_size": 1 << 20}])
(here / "ascii.js.lzma").write_bytes(packed)
print(len(raw), "->", len(packed), hashlib.sha256(raw).hexdigest())