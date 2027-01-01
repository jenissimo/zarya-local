# SPDX-License-Identifier: Apache-2.0
"""Compile and render the Windows Terminal shader on the CPU with D3D11 WARP.

    python -B core/test/shader.py
"""
import ctypes as C, os, random, re, struct, time
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent
HLSL = CORE / "shader" / "zarya.hlsl"

# ---------------------------------------------------------------- the settings in the colors, the same as in crt.lua
NAMES = "bloom burn scanlines mask curve bezel vignette phosphor kind fringe noise flicker band jitter power clock_low clock_high light spread".split()
DAY = dict(zip(NAMES, [18, 26, 14, 0, 0, 0, 18, 0, 0, 0, 4, 0, 0, 0, 63, 0, 0, 32, 30]))
OFF = dict.fromkeys(NAMES, 0) | {"power": 63, "light": 32, "spread": 30}
SIGNS, FIRST = (0x2D, 0x13, 0x3A), 10


def sixes(cols, rows, back, values):
    """What the cells of the first row carry: the number of columns, then six bits in each."""
    r, g, b = back >> 16, back >> 8 & 255, back & 255
    out = [rows & 63, rows >> 6, r & 63, r >> 6 | (g & 15) << 2, g >> 4 | (b & 3) << 4, b >> 2] + [values[n] for n in NAMES]
    total = sum(out[:6]) + sum(v * (i + 1) for i, v in enumerate(out[6:]))
    return [cols, *SIGNS, *out, total & 63]


def hide(color, at, value):
    r, g, b = color >> 16, color >> 8 & 255, color & 255
    if at == 0: r, g, b = r & 0xF8 | value & 7, g & 0xF8 | value >> 3 & 7, b & 0xF0 | value >> 6 & 15
    else: r, g, b = r & 0xFC | value & 3, g & 0xFC | value >> 2 & 3, b & 0xFC | value >> 4
    return r << 16 | g << 8 | b


def read(colors):
    """The settings out of the colors of the first row, or None."""
    def six(c): return c >> 16 & 3 | (c >> 8 & 3) << 2 | (c & 3) << 4
    cols = colors[0] >> 16 & 7 | (colors[0] >> 8 & 7) << 3 | (colors[0] & 15) << 6
    v = [six(c) for c in colors[1:FIRST + len(NAMES) + 1]]
    if tuple(v[:3]) != SIGNS or len(v) < FIRST + len(NAMES): return None
    values = dict(zip(NAMES, v[FIRST - 1:]))
    back = v[5] | (v[6] & 3) << 6, v[6] >> 2 | (v[7] & 15) << 4, v[7] >> 4 | v[8] << 2
    rows = v[3] | v[4] << 6; back = back[0] << 16 | back[1] << 8 | back[2]
    return (cols, rows, back, values) if sixes(cols, rows, back, values)[-1] == v[-1] else None


# ---------------------------------------------------------------- Direct3D 11 without anything but Python
P, U, F = C.c_void_p, C.c_uint, C.c_float


def call(it, slot, *args, plain=False):
    """A method of a COM object by its number in the table."""
    types, given = [], []
    for a in args:
        if isinstance(a, tuple): types.append(a[0]); given.append(a[1])
        elif isinstance(a, int) and not isinstance(a, bool): types.append(U); given.append(a)
        elif isinstance(a, float): types.append(F); given.append(a)
        else: types.append(P); given.append(C.cast(a, P) if a is not None and not isinstance(a, P) else a)
    table = C.cast(it, C.POINTER(C.POINTER(P)))[0]
    done = C.WINFUNCTYPE(None if plain else C.c_long, P, *types)(table[slot])(it, *given)
    if not plain and done < 0: raise OSError("call %d: %08x" % (slot, done & 0xFFFFFFFF))
    return done


def blob(it):
    ask = lambda slot, kind: C.WINFUNCTYPE(kind, P)(C.cast(it, C.POINTER(C.POINTER(P)))[0][slot])(it)
    return C.string_at(ask(3, P), ask(4, C.c_size_t))


VERTEX = b"""struct O { float4 pos : SV_POSITION; float2 tex : TEXCOORD; };
O main(uint id : SV_VERTEXID) { O o; o.tex = float2(id % 2, id % 4 / 2); o.pos = float4((o.tex.x - 0.5f) * 2, -(o.tex.y - 0.5f) * 2, 0, 1); return o; }"""


def compile_shader(path=None, source=None, target="ps_5_0"):
    """As BackendD3D::_recreateCustomShader in Windows Terminal 1.25: main, optimization 3, no defines."""
    d3d = C.WinDLL("d3dcompiler_47"); code, said = P(), P(); flags = 1 << 4 | 1 << 15
    if path: hr = d3d.D3DCompileFromFile(C.c_wchar_p(str(path)), None, P(1), b"main", target.encode(), U(flags), U(0), C.byref(code), C.byref(said))
    else: hr = d3d.D3DCompile(source, C.c_size_t(len(source)), None, None, None, b"main", target.encode(), U(flags), U(0), C.byref(code), C.byref(said))
    if hr < 0: raise SyntaxError(blob(said).decode(errors="replace") if said else "%08x" % (hr & 0xFFFFFFFF))
    return blob(code)


def listing(code):
    text = P(); d3d = C.WinDLL("d3dcompiler_47")
    d3d.D3DDisassemble.argtypes = [C.c_char_p, C.c_size_t, U, C.c_char_p, P]
    assert d3d.D3DDisassemble(code, len(code), 0, None, C.byref(text)) >= 0
    return blob(text).decode(errors="replace")


class Texture(C.Structure): _fields_ = [(n, U) for n in "w h mips array format samples quality usage bind cpu misc".split()]
class Buffer(C.Structure): _fields_ = [(n, U) for n in "bytes usage bind cpu misc stride".split()]
class Sampler(C.Structure): _fields_ = [("filter", U), ("u", U), ("v", U), ("w", U), ("bias", F), ("aniso", U), ("compare", U), ("border", F * 4), ("low", F), ("high", F)]
class Data(C.Structure): _fields_ = [("p", P), ("pitch", U), ("slice", U)]
class View(C.Structure): _fields_ = [(n, F) for n in "x y w h near far".split()]


class Tube:
    """The pass that Windows Terminal draws over its own picture."""
    def __init__(self, code):
        self.dev, self.ctx, level = P(), P(), U()
        # 5 is WARP, the graphics card on the processor.
        hr = C.WinDLL("d3d11").D3D11CreateDevice(None, 5, None, 0, None, 0, 7, C.byref(self.dev), C.byref(level), C.byref(self.ctx))
        assert hr >= 0, "%08x" % (hr & 0xFFFFFFFF)
        vertex = compile_shader(source=VERTEX, target="vs_5_0"); self.vs, self.ps, self.cb, self.sampler = P(), P(), P(), P()
        call(self.dev, 12, C.c_char_p(vertex), (C.c_size_t, len(vertex)), None, C.byref(self.vs))
        call(self.dev, 15, C.c_char_p(code), (C.c_size_t, len(code)), None, C.byref(self.ps))
        call(self.dev, 3, C.byref(Buffer(32, 0, 4, 0, 0, 0)), None, C.byref(self.cb))
        # Linear, and black without alpha outside.
        call(self.dev, 23, C.byref(Sampler(0x15, 4, 4, 4, 0, 1, 8, (F * 4)(), 0, 3.4e38)), C.byref(self.sampler))

    def close(self):
        for it in (self.vs, self.ps, self.cb, self.sampler, self.ctx, self.dev): call(it, 2, plain=True)

    def draw(self, bgra, w, h, resolution=None, scale=1.0, at=1.0):
        """The picture after the shader."""
        made = []
        def new(slot, *args): it = P(); call(self.dev, slot, *args, C.byref(it)); made.append(it); return it
        keep = C.create_string_buffer(bytes(bgra), len(bgra))
        source = new(5, C.byref(Texture(w, h, 1, 1, 87, 1, 0, 0, 8 | 32, 0, 0)), C.byref(Data(C.cast(keep, P), w * 4, 0)))
        target = new(5, C.byref(Texture(w, h, 1, 1, 87, 1, 0, 0, 32, 0, 0)), None)
        seen, drawn = new(7, source, None), new(9, target, None)
        constants = struct.pack("8f", at, scale, *(resolution or (w, h)), 0, 0, 0, 0)
        x = self.ctx; one = lambda it: C.byref(P(it.value))
        call(x, 48, self.cb, 0, None, C.c_char_p(constants), 0, 0, plain=True)
        call(x, 33, 1, one(drawn), None, plain=True); call(x, 44, 1, C.byref(View(0, 0, w, h, 0, 1)), plain=True)
        call(x, 24, 5, plain=True); call(x, 11, self.vs, None, 0, plain=True); call(x, 9, self.ps, None, 0, plain=True)
        call(x, 16, 0, 1, one(self.cb), plain=True); call(x, 8, 0, 1, one(seen), plain=True); call(x, 10, 0, 1, one(self.sampler), plain=True)
        try:
            call(x, 13, 4, 0, plain=True)
            copy = new(5, C.byref(Texture(w, h, 1, 1, 87, 1, 0, 3, 0, 0x20000, 0)), None); call(x, 47, copy, target, plain=True)
            got = Data(); call(x, 14, copy, 0, 1, 0, C.byref(got)); rows = [C.string_at(got.p + y * got.pitch, w * 4) for y in range(h)]
            call(x, 15, copy, 0, plain=True); return b"".join(rows)
        finally:
            for it in made: call(it, 2, plain=True)

# ---------------------------------------------------------------- a screen as the terminal hands it to the shader
def paint(cols, rows, cw, ch, values=None, back=0x0D0B16, more=(0, 0), told=None, text=True, seed=1, rows_told=None):
    """Cells without a color of their own have alpha 0. Letters are strokes, some of them half bright, as a font leaves them."""
    w, h = cols * cw + more[0], rows * ch + more[1]; dice = random.Random(seed); px = bytearray(w * h * 4); rows_told = (0, rows - 1) if rows_told is None else rows_told
    def put(x, y, color, alpha=1.0):
        i = (y * w + x) * 4; old = px[i:i + 4]
        px[i:i + 4] = bytes(round(new * alpha + o * (1 - alpha)) for new, o in zip((color & 255, color >> 8 & 255, color >> 16, 255), old))
    if values is not None:
        for at, value in enumerate(sixes(*(told or (cols, rows)), back, values)):
            if at < cols:
                for row in rows_told:
                    for y in range(row * ch, row * ch + ch):
                        for x in range(at * cw, at * cw + cw): put(x, y, hide(back, at, value))
    if text:
        for row in range(0, rows):
            for col in range(0, cols):
                if dice.random() < 0.3: continue
                color = dice.choice((0xFFF1D6, 0x8A7FB0, 0xFFD45E, 0x6FD8FF, 0xFF3D8B))
                # Letters never reach the very first line of pixels of a cell.
                for y in range(ch // 4, ch - ch // 4):
                    for x in {cw // 4, cw - 1 - cw // 4}: put(col * cw + x, row * ch + y, color, dice.choice((1.0, 0.5)))
    return bytes(px), w, h


def flat(bgra, back=0x0D0B16):
    """Without the shader: the background of the window shines through."""
    b = bytes((back & 255, back >> 8 & 255, back >> 16)); out = bytearray(bgra)
    for i in range(0, len(out), 4):
        if out[i + 3] < 255:
            for k in range(3): out[i + k] = min(255, round(out[i + k] + b[k] * (1 - out[i + 3] / 255)))
        out[i + 3] = 255
    return bytes(out)


def far(a, b): return max(abs(x - y) for x, y in zip(a, b))
def mean(bgra, channel): return sum(bgra[channel::4]) / (len(bgra) // 4)


def same_everywhere():
    """The order of the settings and the preset `day` stand in three files, because the shader has to look right without Zarya too."""
    shader = [float(v) for v in re.search(r"DAY\[COUNT\] = \{(.*?)\}", HLSL.read_text(encoding="utf-8")).group(1).split(",")]
    assert shader == [DAY[n] for n in NAMES], "DAY in zarya.hlsl differs from the one here"
    lua = HLSL.parent.parent / "lua" / "crt.lua"
    text = lua.read_text(encoding="utf-8"); pairs = lambda s: {k: int(v) for k, v in re.findall(r"(\w+) = (\d+)", s)}
    order = re.findall(r'"(\w+)"', re.search(r"local ORDER = \{(.*?)\n\}", text, re.S).group(1)); assert order == list(NAMES), "another order in crt.lua"
    day = pairs(re.search(r"local REST = \{(.*?)\}", text).group(1)) | pairs(re.search(r'name = "day".*?look = \{(.*?)\}', text).group(1))
    assert dict.fromkeys(NAMES, 0) | day == DAY, "the preset day in crt.lua differs from the shader"
    print("Zarya and the shader mean the same by every setting")


def main():
    same_everywhere()
    began = time.perf_counter(); code = compile_shader(HLSL); took = time.perf_counter() - began
    asm = listing(code); steps = int(asm.split("Approximately ")[1].split()[0])
    print("compiled in %d ms, %d instructions, %d bytes" % (took * 1000, steps, len(code)))
    assert took < 3, "the terminal shows nothing while it compiles"
    # Windows Terminal asks the same thing by reflection: a used Time means drawing without a pause.
    line = next(l for l in asm.splitlines() if " Time;" in l)
    assert "[unused]" in line, "Time is used, so the terminal would draw all the time"
    for target in ("ps_4_0", "ps_4_1"): compile_shader(HLSL, target=target)
    print("also compiles for old graphics cards")

    tube = Tube(code); shown = 0
    # Everything off has to give back exactly the picture of the terminal. That holds only if every cell was found.
    for cw, ch, scale, cols, rows, more in ((9, 19, 1.0, 60, 6, (4, 7)), (7, 15, 1.0, 81, 5, (0, 0)), (8, 16, 1.0, 40, 4, (3, 1)), (11, 24, 1.25, 47, 4, (10, 23)), (14, 28, 1.5, 33, 3, (13, 0)), (18, 37, 2.0, 30, 3, (1, 36)), (5, 11, 1.0, 330, 3, (2, 2)), (27, 56, 3.0, 31, 3, (0, 5))):
        px, w, h = paint(cols, rows, cw, ch, OFF, more=more); out = tube.draw(px, w, h, (cols * cw, rows * ch), scale); same = flat(paint(cols, rows, cw, ch, None, more=more)[0]); line = w * ch * 4
        middle, ends = slice(line, line * (rows - 1)), (slice(0, line), slice(line * (rows - 1), None))
        assert far(out[middle], same[middle]) <= 1, "cells of %dx%d: not the same picture, differs by %d" % (cw, ch, far(out[middle], same[middle]))
        # The cells with the settings lose their marks, and nothing else.
        assert all(far(out[part], same[part]) <= 16 for part in ends), "cells of %dx%d: the first or the last row differs" % (cw, ch)
        for only in (0, rows - 1): assert far(tube.draw(paint(cols, rows, cw, ch, OFF, more=more, rows_told=(only,))[0], w, h, (cols * cw, rows * ch), scale)[middle], same[middle]) <= 1, "one row of marks is enough"
        lost = tube.draw(paint(cols, rows, cw, ch, None, more=more)[0], w, h, (cols * cw, rows * ch), scale)
        assert far(lost, out) > 20, "without the signs the preset DAY has to show"; shown += 1
    print("reads its settings in cells of %d sizes, whatever lies beside them" % shown)

    # The same picture with DAY said and with nothing said: a frame without signs may not flash.
    said, w, h = paint(60, 8, 9, 19, DAY); silent = paint(60, 8, 9, 19, None)[0]
    a, b = tube.draw(said, w, h), tube.draw(silent, w, h); line = w * 19 * 4
    assert far(a[line:-line], b[line:-line]) <= 5 and far(a, b) <= 20, (far(a[line:-line], b[line:-line]), far(a, b)); print("without signs it looks the same as the default")

    # The window grows and Zarya has not answered yet: the old number of columns stands there.
    held = 0
    for grown in range(60, 80):
        px, w, h = paint(grown, 4, 9, 19, OFF, told=(60, 4), rows_told=(0,)); out = tube.draw(px, w, h); middle = slice(w * 76, w * 76 * 3)
        if far(out[middle], flat(px)[middle]) > 1: break
        held = grown - 60
    print("a window that grew by %d of 60 columns keeps its look until Zarya draws again" % held)

    # Seen without the shader nobody notices the cells.
    worst = max(abs((hide(color, at, value) >> s & 255) - (color >> s & 255)) for color in (0, 0xFFFFFF, 0x0D0B16, 0x2B1A40, 0xFFD45E) for at in (1, 5) for value in range(64) for s in (0, 8, 16))
    assert worst <= 3; print("a color changes by %d of 255 at most" % worst)
    for cols, rows, back in ((60, 8, 0x0D0B16), (1023, 300, 0xFFFFFF), (30, 1, 0)):
        for _ in range(50):
            values = {n: random.randrange(64) for n in NAMES}
            assert read([hide(random.randrange(1 << 24), at, v) for at, v in enumerate(sixes(cols, rows, back, values))]) == (cols, rows, back, values)

    # Every effect does something, and nothing turns into black or into a white sheet.
    px, w, h = paint(60, 8, 9, 19, OFF); plain = tube.draw(px, w, h)
    for name in NAMES:
        if name in ("kind", "clock_low", "clock_high", "spread"): continue
        values = OFF | {name: 20 if name == "power" else 50}; out = tube.draw(paint(60, 8, 9, 19, values)[0], w, h)
        assert far(out, plain) > 3, name; light = [mean(out, k) for k in range(3)]
        assert 4 < sum(light) / 3 < 150, (name, light)
    for kind, order in enumerate(("gr", "gr", "rg", "bg", "rg")):
        out = tube.draw(paint(60, 8, 9, 19, OFF | {"phosphor": 63, "kind": kind})[0], w, h); tone = dict(zip("bgr", (mean(out, k) for k in range(3))))
        assert tone[order[0]] > tone[order[1]] * 1.02, (kind, tone)
    print("all effects work, in %d phosphors" % (kind + 1))

    a, b = (tube.draw(paint(60, 8, 9, 19, DAY | {"noise": 30, "flicker": 30, "band": 30, "jitter": 30, "clock_low": c})[0], w, h) for c in (1, 2))
    assert far(a, b) > 3; print("the clock of Zarya moves the picture")
    tube.close(); print("all is well")


if __name__ == "__main__":
    if os.name != "nt": raise SystemExit("Requires Windows and Direct3D 11 WARP")
    C.windll.kernel32.SetPriorityClass(P(-1), 0x4000)
    main()
