"""Zarya in a hidden console: what is on the screen, how fast, at what cost. Only the standard library."""
import atexit, codecs, ctypes as C, json, os, re, shutil, subprocess, sys, tempfile, threading, time, unicodedata
from ctypes import wintypes as W
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent
EXE = Path(os.environ.get("ZARYA_EXE", CORE.parent / "target/release" /
                          ("zarya.exe" if os.name == "nt" else "zarya")))
# On Linux only the parts without a screen work, for agent.py.
k = C.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
# The snapshots and permissions of the tests are not those of the user.
if "ZARYA_HOME" not in os.environ:
    os.environ["ZARYA_HOME"] = tempfile.mkdtemp(prefix="zarya-home-"); atexit.register(shutil.rmtree, os.environ["ZARYA_HOME"], True)
os.environ.setdefault("ZARYA_LANG", "ru")  # the tests look for Russian words, lang.py for English ones


class COORD(C.Structure): _fields_ = [("X", C.c_short), ("Y", C.c_short)]
class SI(C.Structure): _fields_ = [("cb", W.DWORD), ("a", W.LPWSTR), ("b", W.LPWSTR), ("c", W.LPWSTR)] + [("n%d" % i, W.DWORD) for i in range(8)] + [("w", W.WORD), ("r", W.WORD), ("p", C.c_void_p), ("i", W.HANDLE), ("o", W.HANDLE), ("e", W.HANDLE)]
class SIX(C.Structure): _fields_ = [("si", SI), ("attrs", C.c_void_p)]
class PROC(C.Structure): _fields_ = [("proc", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]
class Counters(C.Structure): _fields_ = [("cb", W.DWORD), ("faults", W.DWORD)] + [(n, C.c_size_t) for n in ("peakws", "ws", "a", "b", "c", "d", "page", "peakpage", "private")]


class Grid:
    """As much of a terminal as Zarya needs. Every cell is (character, color, background, bold)."""
    def __init__(s, cols, rows):
        s.cols, s.rows, s.y, s.x, s.rest, s.style = cols, rows, 0, 0, "", (None, None, False)
        s.g = [[(" ", *s.style)] * cols for _ in range(rows)]

    def feed(s, t):
        t = s.rest + t; s.rest = ""; i = 0
        while i < len(t):
            c = t[i]
            if c == "\x1b":
                m = re.compile(r"\x1b(?:\[([?>=<]?)([\d;:]*)([ -/]*)([@-~])|[\]_P^][^\x07\x1b]*(?:\x07|\x1b\\)|[()][\w]|[=>78cDEHM])").match(t, i)
                if not m:
                    if len(t) - i < 4000: s.rest = t[i:]; return
                    i += 1; continue
                i = m.end()
                if not m[4] or m[1]: continue
                n = [int(v or 0) for v in re.split("[;:]", m[2])]; a = n[0] or 1; f = m[4]; blank = (" ", None, s.style[1], False)
                if f in "Hf": s.y = min(a, s.rows) - 1; s.x = min((n[1] if len(n) > 1 else 1) or 1, s.cols) - 1
                elif f == "A": s.y = max(0, s.y - a)
                elif f == "B": s.y = min(s.rows - 1, s.y + a)
                elif f == "C": s.x = min(s.cols - 1, s.x + a)
                elif f == "D": s.x = max(0, s.x - a)
                elif f == "G": s.x = min(a, s.cols) - 1
                elif f == "d": s.y = min(a, s.rows) - 1
                elif f == "X": s.g[s.y][s.x:s.x + a] = [blank] * len(s.g[s.y][s.x:s.x + a])
                elif f == "K": lo, hi = {0: (s.x, s.cols), 1: (0, s.x + 1), 2: (0, s.cols)}[n[0]]; s.g[s.y][lo:hi] = [blank] * (hi - lo)
                elif f == "J":
                    if n[0] == 0: s.g[s.y][s.x:] = [blank] * (s.cols - s.x); s.g[s.y + 1:] = [[blank] * s.cols for _ in range(s.rows - s.y - 1)]
                    else: s.g = [[blank] * s.cols for _ in range(s.rows)]
                elif f == "m":
                    fg, bg, bold = s.style; j = 0
                    while j < len(n):
                        v = n[j]
                        if v == 0: fg, bg, bold = None, None, False
                        elif v in (1, 22): bold = v == 1
                        elif v in (38, 48) and n[j + 1:j + 2] == [2]:
                            color = "#%02x%02x%02x" % tuple(n[j + 2:j + 5]); j += 4
                            if v == 38: fg = color
                            else: bg = color
                        elif v == 39: fg = None
                        elif v == 49: bg = None
                        j += 1
                    s.style = (fg, bg, bold)
                continue
            i += 1
            if c == "\r": s.x = 0
            elif c == "\n":
                s.y += 1
                if s.y == s.rows: s.g.pop(0); s.g.append([(" ", None, None, False)] * s.cols); s.y -= 1
            elif c == "\b": s.x = max(0, s.x - 1)
            elif c >= " ":
                if s.x >= s.cols: s.x = 0; s.y = min(s.rows - 1, s.y + 1)
                # A wide character takes two cells, the second one is empty. Half of one that is written over goes away.
                row = s.g[s.y]; n = min(2 if unicodedata.east_asian_width(c) in "WF" else 1, s.cols - s.x)
                if row[s.x][0] == "" and s.x > 0: row[s.x - 1] = (" ", *row[s.x - 1][1:])
                if s.x + n < s.cols and row[s.x + n][0] == "": row[s.x + n] = (" ", *row[s.x + n][1:])
                row[s.x:s.x + n] = [(c, *s.style), ("", *s.style)][:n]; s.x += n


class Zarya:
    def __init__(self, cols=110, rows=40, cwd=None, args=(), **env):
        self.grid, self.heard, self.first = Grid(cols, rows), threading.Condition(), None
        self.bytes = 0
        ir, iw, orr, ow = (W.HANDLE() for _ in range(4))
        assert k.CreatePipe(C.byref(ir), C.byref(iw), None, 0) and k.CreatePipe(C.byref(orr), C.byref(ow), None, 0)
        self.iw, self.orr, con = iw, orr, C.c_void_p()
        k.CreatePseudoConsole.argtypes = [COORD, W.HANDLE, W.HANDLE, W.DWORD, C.POINTER(C.c_void_p)]
        assert k.CreatePseudoConsole(COORD(cols, rows), ir, ow, 0, C.byref(con)) == 0
        self.con = con; size = C.c_size_t(); k.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size)); self.keep = C.create_string_buffer(size.value)
        assert k.InitializeProcThreadAttributeList(self.keep, 1, 0, C.byref(size))
        k.UpdateProcThreadAttribute.argtypes = [C.c_void_p, W.DWORD, C.c_size_t, C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p]
        assert k.UpdateProcThreadAttribute(self.keep, 0, 0x20016, con, C.sizeof(C.c_void_p), None, None)
        si = SIX(); si.si.cb = C.sizeof(SIX); si.si.n7 = 0x100; si.attrs = C.cast(self.keep, C.c_void_p); self.pi = PROC()
        # The pictures would only be in the way, except in shows.py.
        whole = {"ZARYA_FX": "calm", **os.environ, **{key: str(v) for key, v in env.items()}}
        block = C.create_unicode_buffer("".join("%s=%s\0" % x for x in whole.items()) + "\0")
        self.began = time.perf_counter()
        assert k.CreateProcessW(None, C.create_unicode_buffer(subprocess.list2cmdline([str(EXE), *args])), None, None, False, 0x80400, block, str(cwd or CORE), C.byref(si), C.byref(self.pi)), C.get_last_error()
        # ConPTY owns its copies. Keeping the creator's write handle open
        # would prevent the output reader from ever receiving EOF.
        k.CloseHandle(ir)
        k.CloseHandle(ow)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        dec = codecs.getincrementaldecoder("utf-8")("replace"); buf = C.create_string_buffer(65536); n = W.DWORD()
        while k.ReadFile(self.orr, buf, 65536, C.byref(n), None) and n.value:
            with self.heard:
                self.first = self.first or time.perf_counter(); self.bytes += n.value
                self.grid.feed(dec.decode(buf.raw[:n.value])); self.heard.notify_all()

    def key(self, text):
        n = W.DWORD(); data = text.encode(); k.WriteFile(self.iw, data, len(data), C.byref(n), None)

    def show(self): return "\n".join("".join(c[0] for c in r).rstrip() for r in self.grid.g)
    def screen(self):
        with self.heard: return self.show()

    def until(self, what, limit=5.0):
        """Waits for a text, or for a function of the screen to hold."""
        holds = what if callable(what) else lambda s: what in s
        end = time.perf_counter() + limit
        with self.heard:
            while not holds(self.show()):
                left = end - time.perf_counter()
                if left <= 0: return False
                self.heard.wait(left)
        return True

    def ready(self, limit=15):
        """Milliseconds until a typed character is on the screen."""
        while time.perf_counter() - self.began < limit:
            self.key("ѣ")  # no word has it any more
            if self.until("ѣ", .01):
                took = (time.perf_counter() - self.began) * 1000; time.sleep(.05); self.key("\x7f" * 60); self.until(lambda s: "ѣ" not in s); return took
        raise AssertionError("does not take keys:\n" + self.screen())

    def lags(self, text="ABCDEFGHIJKLMNOPQRSTUVWX"):
        """Milliseconds from every key to the screen."""
        out = []
        for c in text:
            seen = self.screen().count(c); t = time.perf_counter(); self.key(c)
            assert self.until(lambda s: s.count(c) > seen, 1), c
            out.append((time.perf_counter() - t) * 1000); time.sleep(.03)
        return out

    def resize(self, cols, rows):
        with self.heard: self.grid = Grid(cols, rows)
        k.ResizePseudoConsole.argtypes = [C.c_void_p, COORD]; k.ResizePseudoConsole(self.con, COORD(cols, rows))

    def memory(self):
        m = Counters(); m.cb = C.sizeof(m); k.K32GetProcessMemoryInfo.argtypes = [W.HANDLE, C.c_void_p, W.DWORD]
        assert k.K32GetProcessMemoryInfo(self.pi.proc, C.byref(m), m.cb); return m.ws / 2**20

    def cpu(self):
        t = [C.c_ulonglong() for _ in range(4)]; k.GetProcessTimes(self.pi.proc, *[C.byref(x) for x in t]); return (t[2].value + t[3].value) / 1e7

    def alive(self): return k.WaitForSingleObject(self.pi.proc, 0) != 0
    def ended(self, limit=3000): return k.WaitForSingleObject(self.pi.proc, limit) == 0
    def close(self): k.TerminateProcess(self.pi.proc, 0)
    def shut(self): k.ClosePseudoConsole.argtypes = [C.c_void_p]; k.ClosePseudoConsole(self.con)  # as if the window was closed

    def html(self):
        esc = {"&": "&amp;", "<": "&lt;", " ": "&nbsp;"}
        rows = "".join("<div>%s</div>" % "".join("<i style='color:%s;background:%s;font-weight:%d'>%s</i>" % (f or "#f2e8dc", b or "none", 700 if bold else 400, esc.get(c, c)) for c, f, b, bold in r) for r in self.grid.g)
        return "<meta charset=utf-8><style>body{margin:0;background:#0d0a1a;font:16px/20px 'Cascadia Mono'}div{white-space:nowrap;height:20px}i{font-style:normal;display:inline-block;width:9.4px;height:20px}</style>" + rows

    def picture(self, path):
        path = Path(path).resolve(); page = path.with_suffix(".html"); page.write_text(self.html(), encoding="utf-8")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            subprocess.run([r"C:\Program Files\Google\Chrome\Application\chrome.exe", "--headless=new", "--disable-gpu", "--hide-scrollbars", "--window-size=%d,%d" % (self.grid.cols * 9.4 + 4, self.grid.rows * 20), "--user-data-dir=" + profile, "--screenshot=" + str(path), page.as_uri()], capture_output=True, timeout=40)


def serve(answer, *, cleanup=None):
    """A model by script: `answer(number, body)` yields (kind, text), ("tool", name, arguments) or a number of seconds to wait. Returns the address and the requests."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *_): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); asked.append(body)
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
            def out(data):
                data = ("data: " + (data if isinstance(data, str) else json.dumps(data)) + "\n\n").encode(); self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data)); self.wfile.flush()
            pieces = calls = 0; tokens = 1000; finished = False
            completion, timing = None, {}
            try:
                for piece in answer(len(asked), body):
                    if isinstance(piece, (int, float)): time.sleep(piece); continue
                    if piece[0] == "context": tokens = piece[1]; continue
                    if piece[0] == "metrics":
                        completion, timing = piece[1], {"timings": piece[2]}
                        continue
                    pieces += 1
                    if piece[0] == "error": out({"error": {"message": piece[1], "code": piece[2]}}); break
                    if piece[0] == "break": self.wfile.flush(); self.connection.shutdown(2); return
                    if piece[0] == "finish":
                        finished = True
                        out({"choices": [{"index": 0, "delta": {}, "finish_reason": piece[1]}]}); continue
                    if piece[0] == "tool":
                        # In two halves, the way servers send it.
                        said = piece[2] if isinstance(piece[2], str) else json.dumps(piece[2], ensure_ascii=False); half = len(said) // 2; calls += 1
                        out({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": calls - 1, "id": "call_%d_%d" % (len(asked), calls), "type": "function", "function": {"name": piece[1], "arguments": said[:half]}}]}}]})
                        out({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": calls - 1, "function": {"arguments": said[half:]}}]}}]}); continue
                    out({"choices": [{"index": 0, "delta": {piece[0]: piece[1]}}]})
                if not finished:
                    out({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]})
                out({"choices": [], "usage": {"prompt_tokens": tokens, "completion_tokens": pieces if completion is None else completion}, **timing})
                out("[DONE]"); self.wfile.write(b"0\r\n\r\n")
            except OSError: body["cut"] = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler); server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, args=(0.02 if cleanup else 0.5,), daemon=True)
    thread.start()
    if cleanup is not None:
        cleanup.callback(thread.join)
        cleanup.callback(server.server_close)
        cleanup.callback(server.shutdown)
    return "127.0.0.1:%d/v1" % server.server_port, asked


def look():
    """An own copy of the extensions, to be changed while Zarya runs."""
    room = Path(tempfile.mkdtemp(prefix="zarya-look-")); [shutil.copytree(CORE / d, room / d) for d in ("lua", "prompts", "skills", "agents", "lang")]; return room / "lua"
