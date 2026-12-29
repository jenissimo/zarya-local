-- SPDX-License-Identifier: Apache-2.0
-- Run from core with LuaJIT. Inspect the rendered cells, not the projection math.
local ffi = require "ffi"
local root = ORBIT_ROOT or "."
local core = dofile(root .. "/src/core.lua")
local app, settings = core.app, {}
core.tr = function(text) return text end
core.setting = function(name, ...)
  if select("#", ...) > 0 then settings[name] = ... end
  return settings[name]
end
app.attended, app.private, app.system = true, false, "windows"
app.folder = "C:/sandbox/scene-test"
app.model, app.effort, app.phase, app.fx = "Muse", "xhigh", "think", "full"
app.active, app.written, app.turn, app.rate = true, 0, 1, 0
app.elapsed, app.now, app.limit, app.context = 0, 0, 1024, 0
for _, name in ipairs { "look.lua", "rhythm.lua", "orbit.lua", "scenes.lua", "scene_nature.lua", "scene_city.lua", "scene_road.lua" } do
  local file = assert(io.open(root .. "/lua/" .. name, "rb"))
  local why = core.load(name, file:read("*a"), 1, "lua")
  file:close()
  assert(not why, why)
end

local function open(arg)
  core.dismiss()
  local ok, message = core.run("orbit", arg)
  assert(ok and not message, message)
end

local function disk(w, h, aspect)
  local cells = ffi.new("zarya_cell[?]", w * h)
  -- Let the opening fade complete before measuring.
  for n = 1, 3 do
    core.now = core.now + 1000
    app.now, app.elapsed = core.now, core.now
    local shown = core.show(cells, w, h)
    local problem = core.report()
    assert(shown and not problem, problem or "Orbit did not open")
  end
  local function at(x, y) return cells[y * w + x] end
  -- Locate the actual viewport by its corners on both wide and stacked layouts.
  local top, right, bottom
  for y = 0, h - 1 do
    if at(0, y).ch == 0x250c then top = y end
    if top and at(0, y).ch == 0x2514 then bottom = y; break end
  end
  assert(top and bottom, "Missing viewport")
  for x = 1, w - 1 do
    if at(x, top).ch == 0x2510 then right = x; break end
  end
  assert(right, "Missing right edge")
  local cx, cy = math.floor(right / 2), math.floor((top + bottom) / 2)
  local sky = at(1, top + 1).bg
  -- The atmospheric glow, stars and satellites are foreground glyphs.
  local width, height = 0, 0
  for x = 1, right - 1 do
    if at(x, cy).bg ~= sky then width = width + 1 end
  end
  for y = top + 1, bottom - 2 do -- omit the caption
    if at(cx, y).bg ~= sky then height = height + 1 end
  end
  local msg = ("%dx%d, cell aspect %.2f, disk %dx%d cells"):format(w, h, aspect, width, height)
  assert(width > 3 and height > 3 and at(cx, cy).bg ~= sky, msg)
  -- Integer diameters can each differ from the ideal by one cell.
  assert(math.abs(width - height * aspect) <= 1 + aspect, msg)
  return width
end

open("")
local initial = disk(128, 36, 2)
open("10x23")
local wide = disk(128, 36, 2.3)
assert(wide > initial, "New cell dimensions ignored at the same terminal size")
open("2.3")
assert(disk(128, 36, 2.3) == wide, "Decimal and pixel dimensions disagree")
for _ = 1, 6 do assert(core.key("left", "")) end
assert(disk(128, 36, 2) == initial, "Left arrow did not narrow the disk")
for _ = 1, 6 do assert(core.key("right", "")) end
assert(disk(128, 36, 2.3) == wide, "Right arrow did not restore the disk")
assert(not core.key("char", "q"), "Orbit swallowed a typed character")
open("")
assert(disk(128, 36, 2.3) == wide, "Lost manual calibration on reopen")
disk(40, 14, 2.3)
disk(40, 44, 2.3)
disk(96, 30, 2.3)
disk(180, 52, 2.3)
app.cell_aspect = 1.8
open("auto")
disk(128, 36, 1.8)
app.cell_aspect = 2.3
disk(128, 36, 2.3)
core.dismiss()
for _, invalid in ipairs { "0x2", "2x0", "-1", "9", "invalid" } do
  local ok, message = core.run("orbit", invalid)
  assert(ok and message, "Accepted invalid aspect " .. invalid)
  assert(not core.report())
end
print("ok", "Orbit disk geometry, calibration, reset and resize")

local function event(name, data)
  assert(not core.emit(name, data))
  assert(not core.report())
end
local function picture(w, h, title)
  local n = w * h
  local cells = ffi.new("zarya_cell[?]", n + 2)
  cells[0].ch, cells[n+1].ch = 999, 998
  core.now = core.now + 50
  app.now, app.elapsed = core.now, core.now
  local on = core.show(cells + 1, w, h)
  local report = core.report()
  assert(on and not report, report or "Scene dismissed")
  assert(cells[0].ch == 999 and cells[n+1].ch == 998)
  local row, text = {}, {}
  for i = 1, n do
    local cp = cells[i].ch
    assert(cp >= 32 and cp <= 0x10ffff, "Invalid glyph")
    row[#row+1] = cp < 128 and string.char(cp) or " "
    if i % w == 0 then text[#text+1] = table.concat(row); row = {} end
  end
  if title then assert(text[1]:find(title, 1, true), text[1] .. " missing " .. title) end
  return ffi.string(cells, ffi.sizeof(cells)), text
end
local function key(name, char, shift)
  assert(core.key(name, char or "", shift), name)
  assert(not core.report())
end
local function restart()
  core.dismiss()
  event("open_scenes", true)
end
restart()
local function file(name, path, bad)
  local call = { name = name, args = { path = path }, bad = bad, seconds = 0.5 }
  event("call", call)
  event("result", call)
end
file("write", "./src/Example.rs")
file("read", "C:/sandbox/scene-test/src/example.rs")
file("edit", "src/example.rs", true)
assert(settings.scene_cities == nil, "City saved before selection")
local names = { "orbit", "highway", "train", "city", "abyss", "demo", "camp" }
for i, name in ipairs(names) do
  if i > 1 then key("tab") end
  local _, rows = picture(128, 36, name)
  assert(rows[3]:find("viewport") and rows[3]:find("agent"), "Damaged panel")
  key("char", " ")
  local start = picture(80, 31)
  for step = 1, 10 do picture(80, 31) end
  local later = picture(80, 31)
  assert(start ~= later, "Frozen scene " .. name)
  key("char", " ")
  picture(40, 14, name)
  picture(65, 26, name)
  key("enter")
  picture(40, 14, "SCENES")
  key("down")
  picture(96, 28, "SCENES")
  key("esc")
  picture(120, 40, name)
end
local buildings = settings.scene_cities[1][2]
assert(#buildings == 1 and #buildings[1] == 4)
for _, count in ipairs(buildings[1]) do assert(type(count) == "number") end
assert(buildings[1][3] == 1 and buildings[1][4] == 1)
key("tab")
picture(128,36,"orbit")
key("tab", "", true)
restart()
picture(128,36,"camp")
key("enter")
key("down")
picture(128,36,"SCENES")
assert(settings.last_scene == "camp", "Preview saved on browse")
key("enter")
picture(128,36,"orbit")
assert(settings.last_scene == "auto")
assert(not core.load("mock.lua", [[
  zarya.on("orbit_radio", function(meter)
    meter.style, meter.levels = zarya.app.station, 0x12345678
  end)
]], 1, "lua"))
app.station = "synthwave"
picture(128,36,"highway")
app.station = "lofi"
picture(128,36,"train")
app.private = true
picture(128,36,"orbit")
key("tab")
file("write", "secret")
event("settled", "done")
assert(settings.last_scene == "auto" and #buildings == 1)
assert(not core.key("char", "q"))
print("ok", "Scene gallery, fullscreen, live previews, private settings, project and radio")

assert(not core.load("probe.lua", [[
  zarya.on("measure", function(out)
    local r = zarya.share.rhythm
    local f = r.sample(zarya.app)
    local level, speed = f.level, f.speed
    assert(r.sample(zarya.app).level == level and f.speed == speed)
    for k,v in pairs(f) do out[k] = v end
  end)
]], 1, "lua"))
local function flow(tokens, pieces, frames)
  local out = {}
  for _ = 1, frames or 1 do
    app.now = app.now + 50
    app.live_tokens = app.live_tokens + tokens
    app.pieces = app.pieces + (pieces or 0)
    event("measure", out)
  end
  return out
end
app.private, app.active, app.reading, app.phase = false, true, false, "think"
app.live_tokens, app.pieces, app.tps, app.rate = 0, 0, 999, 999
event("task", "test")
local think = flow(8, 1, 32)
assert(think.phase == "think" and think.level > .3 and think.level < .55)
app.phase, app.draft = "draft", "edit"
local code = flow(17, 1, 32)
assert(code.phase == "code" and code.level > .8 and code.pulse > 0)
assert(flow(0, 100, 40).level < .14, "Stale TPS or fragments kept the decoder busy")
app.phase, app.tool = "act", {mode="run"}
local tool = flow(0, 0, 15)
assert(tool.phase == "tool" and tool.level < .05 and tool.pulse == 0)
app.tool = nil
assert(flow(0).phase == "wait")
event("test_passed", true)
assert(flow(0).success > .9)
event("result", {name="bash", bad=true, seconds=1})
local bad = flow(0)
assert(bad.error > .9 and bad.success == 0 and flow(0, 0, 30).error == 0)
app.phase, app.active, app.reading = "done", false, true
assert(flow(0).phase == "hold")
app.reading = false
assert(flow(0).phase == "done")
app.phase, app.active, app.live_tokens, app.pieces = "think", true, 0, 0
assert(flow(0).pulse == 0 and flow(0, 3, 30).level > .3)
assert(flow(1500).pulse == 0, "Late counter produced a false burst")
print("ok", "Shared token rhythm, stalls, tool results, review and fallback")
