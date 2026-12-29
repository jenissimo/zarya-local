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
app.model, app.effort, app.phase, app.fx = "Muse", "xhigh", "think", "full"
app.active, app.written, app.turn, app.rate = true, 0, 1, 0
app.elapsed, app.now, app.limit, app.context = 0, 0, 1024, 0
for _, name in ipairs { "look.lua", "orbit.lua" } do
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
