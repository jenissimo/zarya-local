-- Exercise the terminal status without a network, a model or a settings file.
-- Run from the repository root with Lua 5.4 or LuaJIT.
local status, ru
local function noop() end
local function glyphs(s)
  local a = {}
  for ch in s:gmatch("[^\128-\191][\128-\191]*") do a[#a + 1] = ch end
  return a
end
local translations = {
  ["{} B"] = "{} Б", ["{} KiB"] = "{} КиБ", ["{} MiB"] = "{} МиБ",
  ["{}/s"] = "{}/с", ["≈{} left"] = "осталось ≈{}", ["no data for {}s"] = "нет данных {} с",
}
zarya = {
  share = {}, theme = noop, title = noop, animate = noop, glyphs = glyphs,
  len = function(s) return #glyphs(s) end,
  tail = function(s, n)
    local a = glyphs(s)
    if #a <= n then return s end
    return "…" .. table.concat(a, "", #a - n + 2)
  end,
  tr = function(key, arg) return ((ru and translations[key] or key):gsub("{}", tostring(arg))) end,
  slot = function(name, _, draw) if name == "status" then status = draw end end,
  state = function(_, initial) return initial end,
  ramp = function(colors, p) return colors[1 + math.floor(p * (#colors - 1))] end,
  mix = function(a, b, t) return math.floor(a + (b - a) * t) end,
}
dofile("core/lua/look.lua")

local MiB = 1024 * 1024
local tool = { mode = "run", name = "fetch", file = "каталог/мои-данные.zip", ms = 17000, download = true,
               bytes = 50 * MiB, total = 120 * MiB, speed = 2 * MiB, quiet = 0 }
local app = { phase = "act", fx = "full", now = 17000, tool = tool }
local function frame(w)
  local row, ink = {}, {}
  local c = { w = w }
  function c:put(x, y, ch, color)
    assert(y == 0 and x >= 0 and x < w and not row[x + 1], ("bad cell %d,%d width %d"):format(x, y, w))
    row[x + 1] = ch == 32 and " " or ch
    ink[x + 1] = color
  end
  function c:text(x, y, s, color)
    for _, ch in ipairs(glyphs(s)) do self:put(x, y, ch, color); x = x + 1 end
    return x
  end
  status(c, app)
  for j = 1, w do row[j], ink[j] = row[j] or " ", ink[j] or 0 end
  return table.concat(row), table.concat(ink, ",")
end
local function has(s, text) return s:find(text, 1, true) ~= nil end
local function check(text, ...)
  for _, part in ipairs { ... } do assert(has(text, part), part .. " missing in " .. text) end
end
local wide = frame(120)
check(wide, "FETCH", "00:17", "мои-данные.zip", "█", "41%", "50.0 MiB / 120.0 MiB", "2.0 MiB/s", "≈00:35 left")
check(frame(32), "50/120MiB")
check(frame(16), "FETCH", "00:17", "41%")
check(frame(24), "███▎") -- 41.6% of 8 cells, rounded down to eighths
assert(not has(wide, "каталог"))
app.private = true
assert(not has(frame(120), ".zip"))
app.private = false
for _, russian in ipairs { false, true } do
  ru = russian
  for _, mode in ipairs { "run", "done", "fail" } do
    tool.mode = mode
    for w = 0, 160 do
      tool.total = 120 * MiB
      local line = frame(w)
      if w >= 5 then check(line, "00:17") end
      if w >= 10 then check(line, "41%") end
      if w >= 16 then check(line, "FETCH") end
      if w >= 24 then check(line, "█") end
      tool.total = 0
      line = frame(w)
      assert(not has(line, "%") and not has(line, "█") and not has(line, "≈"), line)
      if w >= 24 then check(line, "50.0") end
    end
  end
end
ru, tool.mode, tool.total = false, "run", 120 * MiB
tool.bytes = tool.total - 1
check(frame(120), "99%")
tool.bytes = 50 * MiB
tool.quiet = 4000
check(frame(92), "no data for 4s", "41%")
assert(not has(frame(100), "MiB/s") and not has(frame(100), "left"))
tool.quiet, tool.bytes = 0, tool.total
for _, mode in ipairs { "run", "fail", "done" } do
  tool.mode = mode
  local line = frame(96)
  check(line, mode == "done" and "100%" or "99%")
  assert(has(line, "100%") == (mode == "done"))
end
tool.mode, tool.total, tool.bytes = "run", 0, 0
check(frame(90), "waiting for result")
app.fx = "calm"
tool.bytes, tool.total = 511, 1024
local a, b = frame(90)
check(a, "49%", "511 B / 1.0 KiB", "█")
check(frame(35), "511B/1KiB")
tool.ms = tool.ms + 500
local c, d = frame(90)
assert(a == c and b == d, "calm status must not animate")
tool.total = 0
local u = frame(90)
tool.ms = tool.ms + 250
assert(u == frame(90) and not has(u, "%") and not has(u, "█"))
app.fx = "full"
tool.ms = 6000500
check(frame(16), "100:00", "511 B")
local spinning = frame(90)
tool.ms = tool.ms + 200
assert(spinning ~= frame(90), "unknown size needs a moving indicator in full mode")
tool.mode, tool.bytes, tool.total = "done", 520, 510
assert(not has(frame(90), "%"), "mismatched length is not a completion percentage")
tool.mode, tool.bytes, tool.total, tool.download = "run", 42, 0, false
local preview = frame(90)
assert(not has(preview, "42") and not has(preview, "%"), "a text preview is not transfer data")
print("ok", "download status, widths, colors, clocks, known and unknown sizes")
