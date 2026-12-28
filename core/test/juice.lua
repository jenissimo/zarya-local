-- Tests of juice.lua without a screen. Run from the folder core with LuaJIT, `cargo test` runs them too.
-- With --bench it tells how long a frame takes.
local ffi = require "ffi"
pcall(ffi.cdef, "typedef struct { uint32_t ch, fg, bg, attr; } zarya_cell;")
local floor, byte, NONE = math.floor, string.byte, 0xff000000

local function glyphs(s)
  local out, i = {}, 1
  while i <= #s do
    local a = byte(s, i)
    local more = a < 0x80 and 0 or a >= 0xf0 and 3 or a >= 0xe0 and 2 or 1
    local v = more == 0 and a or a % (more == 3 and 8 or more == 2 and 16 or 32)
    for k = 1, more do v = v * 64 + byte(s, i + k) % 64 end
    out[#out + 1], i = v, i + more + 1
  end
  return out
end
local function wide(ch) return ch >= 0x2e80 and ch < 0xa000 end

local slot, events, settings, awake = nil, {}, {}, 0
local app = { fx = "full", phase = "think", marks = {}, now = 0, elapsed = 0 }
local function clamp(t) return t <= 0 and 0 or t >= 1 and 1 or t end
zarya = {
  NONE = NONE, app = app, share = {}, clamp = clamp, glyphs = glyphs,
  ease_out = function(t) return 1 - (1 - clamp(t)) ^ 3 end,
  hash = function(a, b) local v = math.sin(a * 12.9898 + (b or 0) * 78.233) * 43758.5453; return v - floor(v) end,
  mix = function(a, b, t)
    if t <= 0 then return a elseif t >= 1 then return b end
    local function part(k) local x, y = floor(a / k) % 256, floor(b / k) % 256; return floor(x + (y - x) * t) * k end
    return part(65536) + part(256) + part(1)
  end,
  tr = function(text, value) return (text:gsub("{}", tostring(value))) end,
  color = function(name) return name == "back" and 0x0d0b16 or nil end,
  setting = function(name, ...) if select("#", ...) > 0 then settings[name] = ... end return settings[name] end,
  on = function(event, fn) events[event] = fn end,
  slot = function(_, _, fn) slot = fn end,
  animate = function(ms) awake = app.now + ms end,
}
dofile(JUICE or "lua/juice.lua")

local W, H = 60, 24
local cells, plain
--- The rows of a chat: text, then the menu or a question, the status, a line, the field, a line, the footer.
local function screen(o)
  W, H = o.w or 60, o.h or 24
  local typed, asks = o.typed or "", o.asks or {}
  local low = H - 5
  local rows = {
    [low] = o.status or " THINKING   12:34 · 100 tok", [low + 1] = ("─"):rep(W), [low + 2] = "  " .. (typed == "" and "describe the task" or typed),
    [low + 3] = ("─"):rep(W), [low + 4] = " ZARYA  12.5% of 100k",
  }
  for y = 0, low - 1 do rows[y] = o.text and o.text(y) or y % 3 == 0 and "" or (" row %d 空中 of the conversation, привет"):format(y) end
  for i, ask in ipairs(asks) do rows[low - #asks + i - 1] = ask end
  cells, plain = ffi.new("zarya_cell[?]", W * H), {}
  for y = 0, H - 1 do
    local x = 0
    for i = y * W, y * W + W - 1 do cells[i].ch, cells[i].fg, cells[i].bg = 32, NONE, NONE end
    for _, ch in ipairs(glyphs(rows[y])) do
      local n = wide(ch) and 2 or 1
      if x + n > W then break end
      local c = cells[y * W + x]
      c.ch, c.fg = ch, 0x808080
      if n == 2 then cells[y * W + x + 1] = c; cells[y * W + x + 1].ch = 0 end
      x = x + n
    end
  end
  for i = 0, W * H - 1 do plain[i] = { cells[i].ch, cells[i].fg, cells[i].bg } end
  if o.reader then return nil end
  local length = #glyphs(typed)
  return { view = low - #asks, low = low, field = 1, x = 2 + length, y = low + 2, length = length, question = o.question and 1 or 0, menu = o.menu and 1 or 0 }
end
local function whole()
  for y = 0, H - 1 do
    for x = 0, W - 1 do
      local ch, right = cells[y * W + x].ch, x < W - 1 and cells[y * W + x + 1].ch
      assert(not wide(ch) or right == 0, ("a wide character without its half at %d, %d"):format(x, y))
      assert(ch ~= 0 or x > 0 and wide(cells[y * W + x - 1].ch), ("half of a character at %d, %d"):format(x, y))
    end
  end
end
--- Draws a frame `ms` later. Returns whether it goes on.
local function frame(ms, o)
  app.now = app.now + ms
  app.place = screen(o)
  awake = 0
  slot({ cells = cells, w = W, h = H }, app)
  whole()
  return awake > app.now
end
local function same(from, to, letters)
  for at = from * W, to * W - 1 do
    local c, p = cells[at], plain[at]
    if c.ch ~= p[1] or not letters and (c.fg ~= p[2] or c.bg ~= p[3]) then return false end
  end
  return true
end
--- No letter of the text has gone, whatever has come to the empty places.
local function kept(from, to)
  for at = from * W, to * W - 1 do
    if plain[at][1] ~= 32 and plain[at][1] ~= cells[at].ch then return false end
    -- A gap between two words stays a gap.
    if plain[at][1] == 32 and at > 0 and plain[at - 1][1] ~= 32 and plain[at + 1][1] ~= 32 and cells[at].ch ~= 32 then return false end
  end
  return true
end
--- Goes on until all stands still. `check` sees every frame.
local function settle(o, check)
  local n = 0
  while frame(25, o) do
    n = n + 1
    if check then check(n) end
    assert(n < 200, "it does not come to an end")
  end
  return n
end
local function start(o)
  app.fx, app.phase, app.marks = "calm", "think", {}
  frame(25, o or {})
  app.fx = "full"
  frame(25, o or {})
end
local function still() assert(same(0, H), "something is left when all stands still") end

local LOW, done = 19, 0
local function test(_, run) run(); done = done + 1 end

if arg and arg[1] == "--bench" then
  local o = { w = 200, h = 60 }
  start(o)
  local worst, all, n, clock = 0, 0, 0, os.clock
  for i = 1, 160 do
    app.now, app.place, app.elapsed = app.now + 25, screen(o), 900000
    if i % 40 == 1 then events.edge(1); events.click { x = 90, y = 20 }; app.phase = i % 80 == 1 and "fail" or "done" end
    if i % 40 == 5 then events.new() end
    local from = clock()
    slot({ cells = cells, w = W, h = H }, app)
    local ms = (clock() - from) * 1000
    worst, all, n = math.max(worst, ms), all + ms, n + 1
  end
  print(("200x60: %.2f ms on average, %.2f at worst"):format(all / n, worst))
  return
end

test("nothing happens by itself", function()
  start()
  still()
  for _ = 1, 5 do assert(not frame(500, {})); still() end
end)

test("a typed letter is there at once and only shines", function()
  start()
  for i, typed in ipairs { "п", "пр", "при" } do
    assert(frame(60, { typed = typed }))
    assert(same(LOW + 2, LOW + 3, true), "the field was changed")
    local new = cells[(LOW + 2) * W + 1 + i]
    assert(new.fg ~= 0x808080 and new.bg ~= NONE, "it does not shine")
  end
  settle({ typed = "при" }, function() assert(same(LOW + 2, LOW + 3, true)) end)
  still()
end)

test("a long pasted text shines in a wave", function()
  start()
  local typed = ("word "):rep(9)
  frame(25, { typed = typed })
  local function shines(x) return cells[(LOW + 2) * W + x].bg ~= NONE end
  assert(shines(2) and not shines(40))
  for _ = 1, 11 do frame(25, { typed = typed }) end
  assert(shines(40) and not shines(2))
  settle { typed = typed }
  still()
end)

test("what is sent flies off, and covers nothing", function()
  start()
  frame(25, { typed = "fix the tests" })
  local flew = false
  frame(25, {})
  settle({}, function() flew = flew or not same(0, LOW, true); assert(kept(0, LOW + 1) and same(LOW + 2, LOW + 3, true)) end)
  still()
  assert(flew)
  -- The same with a light touch: nothing flies.
  assert(zarya.share.juice "soft":find "soft")
  start()
  frame(25, { typed = "fix the tests" })
  frame(25, {})
  settle({}, function() assert(same(0, H, true)) end)
  still()
  assert(zarya.share.juice "nonsense":find "full, soft, off")
  zarya.share.juice "full"
end)

test("a long task ends with fireworks, a short one with a few sparks", function()
  local seen = {}
  for i, ms in ipairs { 1000, 900000 } do
    start()
    app.phase, app.elapsed, seen[i] = "done", ms, 0
    settle({}, function()
      assert(kept(0, H) and same(LOW + 1, H, true))
      local n = 0
      for at = 0, LOW * W - 1 do if cells[at].ch ~= plain[at][1] then n = n + 1 end end
      seen[i] = math.max(seen[i], n)
    end)
    still()
  end
  assert(seen[1] > 0 and seen[2] > seen[1] * 2, seen[1] .. " " .. seen[2])
end)

test("an error shakes its card, and nothing else", function()
  start()
  app.marks = { { what = "done", bad = true, age = 10, y = 4, rows = 3 } }
  local moved = false
  frame(25, {})
  app.marks = {}
  settle({}, function()
    moved = moved or not same(4, 7, true)
    assert(same(0, 4) and same(7, H))
  end)
  still()
  assert(moved)
end)

test("a failure shakes the conversation, but neither the field nor a question", function()
  local o = { typed = "wait", question = true, asks = { "▌ May I?", "▌ ▸ 1  yes", "▌   2  no", "" } }
  start(o)
  app.phase = "fail"
  local moved = false
  settle(o, function() moved = moved or not same(0, LOW - 4, true); assert(same(LOW - 4, H, true)) end)
  assert(moved and same(0, LOW - 4))
end)

test("the letters of a question are in their places from the first frame on", function()
  start()
  local rows = { "▌ May I run rm?", "▌   1  yes", "▌   2  no", "" }
  local o = { question = true, asks = rows }
  app.phase, app.elapsed = "done", 900000
  frame(25, {})
  frame(300, {})
  assert(frame(25, o) and same(LOW - 4, H, true))
  for _ = 1, 60 do frame(25, o); assert(same(LOW - 4, H, true)) end
  rows[3] = "▌ ▸ 2  no"
  frame(25, o)
  assert(cells[(LOW - 2) * W + 4].bg ~= NONE, "the choice has no light")
  for _ = 1, 30 do frame(25, o); assert(same(LOW - 4, H, true)) end
  assert(cells[(LOW - 3) * W + 4].bg == NONE and cells[(LOW - 2) * W + 4].bg ~= NONE)
end)

test("the bar of the menu goes to the choice and stays", function()
  start()
  local function menu(at)
    local rows = {}
    for i = 1, 5 do rows[i] = (" %s /command%d   what it does"):format(i == at and "▸" or " ", i) end
    return { typed = "/", menu = true, asks = rows }
  end
  local top = LOW - 5
  local function light(i) return cells[(top + i - 1) * W + 4].bg ~= NONE end
  frame(25, menu(1))
  assert(not same(top, LOW, true), "the rows do not slide in")
  for _ = 1, 40 do frame(25, menu(1)) end
  assert(same(top, LOW, true) and light(1) and not light(2))
  frame(25, menu(4))
  local between = false
  for _ = 1, 5 do frame(25, menu(4)); between = between or light(2) or light(3) end
  assert(between, "it jumps")
  for _ = 1, 40 do frame(25, menu(4)) end
  assert(light(4) and not light(3) and not light(5) and same(top, LOW, true))
  assert(not frame(25, menu(4)), "it goes on for ever")
  frame(25, { typed = "/" })
  settle { typed = "/" }
  still()
end)

test("the scenes open into each other", function()
  start()
  local document = { reader = true, text = function(y) return ("page 空中空中 %d"):format(y):rep(3) end }
  frame(25, document)
  local both = false
  settle(document, function() both = both or not same(0, H, true) end)
  still()
  assert(both)
  frame(25, {})
  settle({}, function() assert(same(LOW, H, true)) end)
  still()
  -- A new conversation: the old one melts, and one can write at once.
  events.new()
  local empty = { typed = "x", text = function() return "" end }
  frame(25, empty)
  assert(not same(0, LOW, true))
  settle(empty, function() assert(same(LOW + 1, H, true)) end)
  still()
end)

test("a click and the end of the scroll leave the letters alone", function()
  start()
  events.click { x = 10, y = 5 }
  assert(frame(25, {}) and not same(3, 8) and same(0, H, true))
  events.edge(1)
  frame(25, {})
  assert(cells[30].bg ~= NONE and same(0, H, true))
  events.edge(-1)
  frame(25, {})
  assert(cells[(LOW - 1) * W + 30].bg ~= NONE)
  settle({}, function() assert(same(0, H, true)) end)
  still()
end)

test("a new digit flashes, in its place", function()
  start()
  frame(25, { status = " THINKING   12:35 · 100 tok" })
  assert(cells[LOW * W + 16].fg ~= 0x808080 and cells[LOW * W + 15].fg == 0x808080 and same(0, H, true))
  settle { status = " THINKING   12:35 · 100 tok" }
  still()
end)

test("other sizes, calm, and more than fits into the pool", function()
  for _, size in ipairs { { 8, 6 }, { 7, 30 }, { 9, 7 }, { 200, 60 }, { 60, 24 } } do
    local o = { w = size[1], h = size[2], typed = "abc" }
    app.fx, app.phase = "full", "think"
    frame(25, o)
    app.phase, app.elapsed = "done", 1e7
    events.click { x = 500, y = 500 }
    events.edge(1)
    frame(25, o)
    app.phase = "fail"
    o.typed = ""
    for _ = 1, 20 do frame(25, o) end
  end
  start()
  for i = 1, 60 do
    app.phase, app.elapsed = i % 2 == 0 and "done" or "think", 1e7
    frame(25, {})
  end
  settle {}
  still()
  app.fx = "calm"
  app.phase = "fail"
  events.click { x = 3, y = 3 }
  events.new()
  frame(25, { typed = "q" })
  still()
  assert(awake == 0)
  app.fx = "full"
  frame(25, { typed = "q" })
  still()
end)

print(done .. " checks passed")
