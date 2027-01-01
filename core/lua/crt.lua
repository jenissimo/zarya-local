-- /crt: a picture tube. A pixel shader in Windows Terminal draws it, see core/shader, and this file steers it while it runs.
-- The settings lie in the lowest bits of the colors of the first and the last row, where nobody can see them.
local tr, share, clamp, floor, min, max = zarya.tr, zarya.share, zarya.clamp, math.floor, math.min, math.max
local INK, CREAM, GOLD, CORAL, PINK, VIOLET, MINT = 0x07060f, 0xfff1d6, 0xffd45e, 0xff6b57, 0xff3d8b, 0x9a5cff, 0x5ef2b8
local SOFT, FAINT = zarya.mix(INK, CREAM, 0.7), zarya.mix(INK, CREAM, 0.3)

-- The profile in the terminal says that the shader is there, see core/shader/install.ps1.
local HERE = os.getenv "ZARYA_CRT" == "1"

-- The shader reads them in this order. Every one goes from 0 to 63.
local ORDER = {
  "bloom", "burn", "scanlines", "mask", "curve", "bezel", "vignette", "phosphor", "kind", "fringe",
  "noise", "flicker", "band", "jitter", "power", "clock_low", "clock_high", "light", "spread",
}
local REST = { power = 63, light = 32, spread = 30 }
local KINDS = { "phosphor", "green", "amber", "ice", "dawn" }
local MOTION = { { name = "off", title = "stands still" }, { name = "work", title = "while it works" }, { name = "always", title = "always" } }

-- "day" is what the shader shows by itself too, so the two have to stay the same: test/shader.py looks at that.
local PRESETS = {
  { name = "day", title = "for the whole day", look = { bloom = 18, burn = 26, scanlines = 14, vignette = 18, noise = 4 } },
  { name = "phosphor", title = "gray that burns yellow", look = { bloom = 30, burn = 44, scanlines = 18, vignette = 28, phosphor = 63, kind = 0, noise = 8, spread = 38 } },
  { name = "green", title = "an old terminal", look = { bloom = 30, burn = 36, scanlines = 26, vignette = 30, phosphor = 63, kind = 1, noise = 8, curve = 16, bezel = 24 } },
  { name = "amber", title = "an old terminal at night", look = { bloom = 30, burn = 36, scanlines = 26, vignette = 30, phosphor = 63, kind = 2, noise = 8, curve = 16, bezel = 24 } },
  { name = "dawn", title = "violet that burns gold", look = { bloom = 32, burn = 40, scanlines = 16, vignette = 30, phosphor = 56, kind = 4, noise = 6, spread = 40 } },
  { name = "arcade", title = "everything at once", motion = "work", look = { bloom = 28, burn = 38, scanlines = 30, mask = 16, curve = 30, bezel = 44, vignette = 28, fringe = 14, noise = 12, flicker = 10, band = 20, jitter = 5, spread = 34 } },
  { name = "off", title = "only the terminal", look = {} },
}
local EFFECTS = {
  bloom = { title = "glow" }, spread = { title = "glow reach" }, burn = { title = "burns to white" }, light = { title = "brightness" },
  noise = { title = "grain" }, flicker = { title = "flicker" }, band = { title = "rolling band" }, jitter = { title = "jitter" }, motion = { title = "motion", list = MOTION },
  scanlines = { title = "scanlines" }, mask = { title = "shadow mask" }, curve = { title = "curved glass" }, bezel = { title = "tube frame" },
  vignette = { title = "dark corners" }, fringe = { title = "color fringe" },
  phosphor = { title = "one color" }, kind = { title = "which color", list = KINDS }, warm = { title = "warms up at the start" },
}
local PARTS = {
  { x = 2, y = 4, title = "light", "bloom", "spread", "burn", "light" },
  { x = 2, y = 10, title = "signal", "noise", "flicker", "band", "jitter", "motion" },
  { x = 38, y = 4, title = "glass", "scanlines", "mask", "curve", "bezel", "vignette", "fringe" },
  { x = 38, y = 12, title = "tube", "phosphor", "kind", "warm" },
}
local LIST = {}
for n, part in ipairs(PARTS) do
  for i, key in ipairs(part) do LIST[#LIST + 1] = { key = key, x = part.x + 2, y = part.y + i, right = n > 2 } end
end

-- ---------------------------------------------------------------- what is chosen
local set
local function preset(name)
  for i, one in ipairs(PRESETS) do
    if one.name == name then return one, i end
  end
end
local function wear(one)
  local values = {}
  for _, key in ipairs(ORDER) do values[key] = one.look[key] or REST[key] or 0 end
  set = { preset = one.name, values = values, off = {}, motion = one.motion or "off", warm = set and set.warm or false }
end
wear(PRESETS[1])
do
  local kept = zarya.setting "crt"
  if type(kept) == "table" then
    wear(preset(kept.preset) or PRESETS[1])
    set.preset, set.warm = tostring(kept.preset or "own"), kept.warm == true
    for _, one in ipairs(MOTION) do
      if one.name == kept.motion then set.motion = one.name end
    end
    for key, value in pairs(type(kept.values) == "table" and kept.values or {}) do
      if EFFECTS[key] and set.values[key] and type(value) == "number" then set.values[key] = max(0, min(63, floor(value))) end
    end
    for key in tostring(kept.off or ""):gmatch "%a+" do set.off[key] = true end
    set.values.kind = min(set.values.kind, #KINDS - 1)
  end
end
local function keep()
  local values, off = {}, {}
  for key in pairs(EFFECTS) do values[key] = set.values[key] end
  for key in pairs(set.off) do off[#off + 1] = key end
  table.sort(off)
  zarya.setting("crt", { preset = set.preset, values = values, off = table.concat(off, " "), motion = set.motion, warm = set.warm })
end
local function level(key) return set.off[key] and 0 or set.values[key] end

-- ---------------------------------------------------------------- to the shader
local run = zarya.state("run", { live = 0, clock = 0, last = 0, shown = {} })
local function stirs() return level "noise" + level "flicker" + level "band" + level "jitter" > 0 end

--- What the shader gets now: the way to a new choice is a slide, and what moves goes to sleep softly.
local function now(app)
  local t, out = app.now, {}
  local dt = max(0, min(t - run.last, 100))
  run.last = t
  local moves = app.fx ~= "calm" and stirs() and (set.motion == "always" or set.motion == "work" and app.active)
  run.live = moves and min(1, run.live + dt / 500) or max(0, run.live - dt / 500)
  if run.live > 0 or moves then
    run.clock = floor(t * 0.03) % 4096
    zarya.animate(100, 33)
  end
  for _, key in ipairs(ORDER) do
    local want, seen = level(key), run.shown[key]
    if key == "flicker" or key == "band" or key == "jitter" then want = want * run.live end
    if not app.crt_static and seen and seen ~= want and key ~= "kind" then
      local step = max(dt * 0.16, 0.5)
      want = seen < want and min(want, seen + step) or max(want, seen - step)
      if want ~= level(key) then zarya.animate(60, 16) end
    end
    run.shown[key] = want
    out[key] = floor(want + 0.5)
  end
  out.power, out.clock_low, out.clock_high = 63, run.clock % 64, floor(run.clock / 64)
  if app.crt_static then run.warm = nil end
  if run.warm then
    out.power = floor(63 * clamp((t - run.warm) / 800))
    if out.power < 63 then zarya.animate(100, 16) else run.warm = nil end
  end
  return out
end

local function hide(color, at, v)
  local r, g, b = floor(color / 65536), floor(color / 256) % 256, color % 256
  if at == 0 then
    r, g, b = r - r % 8 + v % 8, g - g % 8 + floor(v / 8) % 8, b - b % 16 + floor(v / 64)
  else
    r, g, b = r - r % 4 + v % 4, g - g % 4 + floor(v / 4) % 4, b - b % 4 + floor(v / 16)
  end
  return r * 65536 + g * 256 + b
end

-- The last thing in every frame, over all the others.
zarya.slot("last", 0, function(c, app)
  if not HERE or c.w < #ORDER + 11 or c.w > 1023 then return end
  local values, back = now(app), app.ground or 0x0d0b16
  local r, g, b = floor(back / 65536), floor(back / 256) % 256, back % 256
  local six = { c.h % 64, floor(c.h / 64), r % 64, floor(r / 64) + g % 16 * 4, floor(g / 16) + b % 4 * 16, floor(b / 4) }
  local sum = 0
  for i = 1, 6 do sum = sum + six[i] end
  for i, key in ipairs(ORDER) do
    six[6 + i] = values[key]
    sum = sum + values[key] * i
  end
  six[#six + 1] = sum % 64
  local all = { c.w, 0x2d, 0x13, 0x3a, unpack(six) }
  for _, y in ipairs { 0, c.h - 1 } do
    for i, v in ipairs(all) do
      local cell = c:cell(i - 1, y)
      cell.bg = hide(cell.bg < zarya.NONE and cell.bg or back, i - 1, v)
      -- A block covers the place that the shader looks at.
      if cell.ch >= 0x2580 and cell.ch <= 0x259f and cell.fg < zarya.NONE then cell.fg = hide(cell.fg, i - 1, v) end
    end
  end
end)

zarya.on("open", function()
  if HERE and set.warm and zarya.app.fx ~= "calm" then run.warm = zarya.app.now or 0 end
end)

-- ---------------------------------------------------------------- the panel
local function choose(one)
  local dark = set.preset == "off"
  wear(one)
  -- Out of the dark it is switched on like a real one.
  if dark and one.name ~= "off" and zarya.app.fx ~= "calm" then run.warm = zarya.app.now end
end
local function turn(key, by)
  if key == "warm" then
    set.warm = not set.warm
    return
  elseif key == "motion" then
    local at = 1
    for i, one in ipairs(MOTION) do
      if one.name == set.motion then at = i end
    end
    set.motion = MOTION[(at - 1 + by) % #MOTION + 1].name
  elseif key == "kind" then
    set.values.kind = (set.values.kind + by) % #KINDS
    if level "phosphor" == 0 then set.values.phosphor, set.off.phosphor = 63, nil end
  else
    set.values[key], set.off[key] = max(0, min(63, set.values[key] + by * 3)), nil
  end
  set.preset = "own"
end
local function toggle(key)
  if EFFECTS[key].list or key == "warm" then return turn(key, 1) end
  if set.off[key] then
    set.off[key] = nil
  elseif set.values[key] == 0 then
    set.values[key] = 24
  else
    set.off[key] = true
  end
  set.preset = "own"
end

local function row(c, one, chosen)
  local key, x, y = one.key, one.x, one.y
  local effect, on = EFFECTS[key], nil
  local paper = chosen and CREAM or nil
  local ink, soft, faint = chosen and INK or CREAM, chosen and INK or SOFT, chosen and zarya.mix(CREAM, INK, 0.45) or FAINT
  if chosen then
    for i = -1, 31 do c:over(x + i, y, 32, INK, false, CREAM) end
  end
  if effect.list then
    local said
    if key == "kind" then
      said, on = KINDS[set.values.kind + 1], level "phosphor" > 0
    else
      for _, m in ipairs(MOTION) do
        if m.name == set.motion then said, on = tr(m.title), m.name ~= "off" end
      end
    end
    c:reveal(x + 30 - zarya.len(said), y, said, 1, 0, on and (chosen and INK or GOLD) or faint, chosen, paper)
  elseif key == "warm" then
    on = set.warm
  else
    local v = level(key)
    on = v > 0
    local full = key == "light" and 32 or 63
    c:reveal(x + 27, y, ("%3d"):format(floor((set.off[key] and set.values[key] or v) * 100 / full + 0.5)), 1, 0, on and soft or faint, false, paper)
    for i = 0, 7 do
      local lit = (set.values[key] / 63) * 8 > i + 0.25
      c:over(x + 18 + i, y, lit and 0x2501 or 0x2500, lit and on and (chosen and INK or zarya.ramp({ VIOLET, PINK, CORAL, GOLD }, i / 7)) or faint, false, paper)
    end
  end
  c:over(x, y, on and 0x25a0 or 0x25a1, on and (chosen and INK or MINT) or faint, false, paper)
  c:reveal(x + 2, y, tr(effect.title), 1, 0, on and ink or (chosen and INK or SOFT), chosen, paper)
end

local SIGNS = zarya.glyphs ".:-=+*#%@█"
local function panel()
  local at, box = 1, share.panel or function() end
  zarya.show {
    w = 75, h = 23,
    done = keep,
    frame = function(c)
      if c.w < 75 or c.h < 23 then return false end
      c:fill(INK)
      local one, n = preset(set.preset)
      box(c, 0, 0, c.w, c.h, "01 " .. tr "picture tube", one and tr(one.title) or tr "your own")
      local x = 3
      for i, p in ipairs(PRESETS) do
        local on = i == n
        x = c:reveal(x, 2, (" %d %s "):format(i, p.name), 1, 0, on and INK or SOFT, on, on and CREAM or nil) + 1
      end
      for i, part in ipairs(PARTS) do box(c, part.x, part.y, 35, #part + 2, ("%02d "):format(i + 1) .. tr(part.title)) end
      for i, item in ipairs(LIST) do row(c, item, i == at) end
      for i = 0, c.w - 7 do
        local place = i / (c.w - 7)
        c:over(3 + i, 18, SIGNS[1 + floor(place * 9.99)], zarya.ramp({ zarya.mix(INK, VIOLET, 0.5), VIOLET, PINK, GOLD, CREAM, 0xffffff }, place), place > 0.7)
      end
      local moves = stirs() and set.motion ~= "off"
      c:reveal(3, 19, not moves and tr "draws a frame only when something changes" or set.motion == "work" and tr "draws 30 frames a second while the agent works" or tr "draws 30 frames a second all the time", 1, 0, moves and GOLD or MINT)
      c:reveal(3, 21, tr "↑↓ Tab choose   ←→ strength   Space on, off   1-7 preset   Esc close", 1, 0, SOFT)
      return true
    end,
    key = function(name, char)
      local item = LIST[at]
      if name == "up" then at = (at - 2) % #LIST + 1
      elseif name == "down" then at = at % #LIST + 1
      elseif name == "tab" then
        -- The same height in the other column.
        local best
        for i, other in ipairs(LIST) do
          if other.right ~= item.right and (not best or math.abs(other.y - item.y) < math.abs(LIST[best].y - item.y)) then best = i end
        end
        at = best
      elseif name == "left" then turn(item.key, -1)
      elseif name == "right" then turn(item.key, 1)
      elseif name == "enter" or char == " " then toggle(item.key)
      elseif char and PRESETS[tonumber(char) or 0] then choose(PRESETS[tonumber(char)])
      else return name == "char" end
      return true
    end,
  }
end

zarya.command("crt", "the picture tube: glow, scanlines, glass. /crt day, phosphor, arcade, off", function(name)
  if not HERE then return tr "The tube is drawn by Windows Terminal in the profile Zarya. core/shader/install.ps1 adds it" end
  if name == "" then return panel() end
  local one = preset(name)
  if not one then return tr "There is no such preset. /crt shows all of them" end
  choose(one)
  keep()
  return tr("Picture tube: {}", one.name)
end, true)
