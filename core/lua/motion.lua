-- What moves in the conversation: how new letters arrive, see /fx text, and the life of thoughts and cards.
-- The ideas come from ttfx / TerminalTextEffects, which play over a finished text. Here the text still grows, so everything
-- follows from the age of a letter or of an event. Written from scratch.
local mix, ramp, hash, clamp, len = zarya.mix, zarya.ramp, zarya.hash, zarya.clamp, zarya.len
local ease_out, letter, cipher, share, tr, NONE = zarya.ease_out, zarya.letter, zarya.cipher, zarya.share, zarya.tr, zarya.NONE
local floor, sin, cos, min, max, abs, pi = math.floor, math.sin, math.cos, math.min, math.max, math.abs, math.pi

local INK, WHITE, CREAM, GOLD, AMBER, CORAL = 0x07060f, 0xffffff, 0xfff1d6, 0xffd45e, 0xffa53d, 0xff6b57
local PINK, VIOLET, ICE, MINT, ALERT = 0xff3d8b, 0x9a5cff, 0x6fd8ff, 0x5ef2b8, 0xff3b4f
-- Answers are warm and thoughts are cold.
local HOT, COLD = { WHITE, 0xfff3c4, GOLD, AMBER, CORAL, PINK, VIOLET }, { WHITE, 0xd8f4ff, ICE, 0x8f8bff, VIOLET, 0x6a4fb0 }
local DAWN = { VIOLET, PINK, CORAL, AMBER, GOLD, MINT, ICE, VIOLET }
local DUST, NOISE, SMOKE = zarya.glyphs "∙·.  ", zarya.glyphs "▒░▌▐", zarya.glyphs "▓▒░"

-- What a style knows about the frame. `t` is the time, `cold` stands for thoughts, `ground` is the color of the window, and
-- `dark` the same or what comes close to it if the terminal keeps its own.
local s = {}
local function frame(t, cold, ground)
  s.t, s.cold, s.ground, s.dark = t, cold, ground, ground < NONE and ground or 0x0d0b16
end

--- A light behind a letter. A terminal with a background of its own keeps it.
local function glow(cell, color, t)
  if t < 0.03 then return end
  local under = cell.bg < NONE and cell.bg or s.ground
  if under < NONE then cell.bg = mix(under, color, t) end
end
--- The age in steps, so that not every cell changes in every frame.
local function part(age, ms) return floor(age / 45) * 45 / ms end
--- A sign on an empty cell. Letters are never covered.
local function spot(c, x, y, ch, color)
  local cell = c:cell(x, y)
  if cell and cell.ch == 32 then cell.ch, cell.fg = ch, color end
end

-- ---------------------------------------------------------------- how letters arrive
-- { name, about, keep, each, over }: `keep` is how long a letter is fresh, `each` draws one of them, `over` what comes with
-- the place `x`, `y` of the next one. `idle` is how long nothing has come.
local STYLES = {
  {
    name = "ember", about = "white-hot letters cool down to their color", keep = 900,
    each = function(_, cell, _, _, _, age)
      local k = part(age, 900)
      if k >= 1 then return end
      local heat = ramp(s.cold and COLD or HOT, k * 1.2)
      cell.fg = mix(heat, cell.fg, k * k)
      glow(cell, ramp(s.cold and COLD or HOT, 0.3 + k * 0.9), floor((1 - k) ^ 3 * 12 + 0.5) / 12 * 0.34)
    end,
  },
  {
    name = "laser", about = "a beam burns the letters in, sparks fly", keep = 1100,
    each = function(_, cell, _, _, _, age)
      local k = part(age, 1100)
      if k >= 1 then return end
      local heat = ramp({ WHITE, GOLD, AMBER, CORAL, 0x8a2f3a }, k)
      cell.fg = mix(heat, cell.fg, k ^ 3)
      glow(cell, CORAL, (1 - k) ^ 4 * 0.4)
    end,
    over = function(c, x, y, idle)
      if idle > 260 then return end
      for i = 1, min(y, 11) do
        local power = (1 - i / 12) * (0.75 + 0.25 * sin(s.t / 23 + i))
        spot(c, x + i, y - i, 0x2571, mix(s.dark, s.cold and ICE or PINK, power * 0.8))
        c:tint(x + i, y - i, s.cold and ICE or PINK, power * 0.6)
      end
      for i = 0, 6 do
        local born = floor(s.t / 60) - i
        local k = (s.t - born * 60) / 420
        local far, high = (hash(born, 1) - 0.4) * 22, 1 + hash(born, 2) * 3
        spot(c, x + far * k, y - sin(k * pi) * high, k < 0.4 and 0x2a or 0xb7, mix(s.dark, ramp({ WHITE, GOLD, CORAL }, k), 1 - k))
      end
    end,
  },
  {
    name = "decrypt", about = "a cipher is broken letter by letter", keep = 760,
    each = function(_, cell, _, _, n, age)
      local lock = 80 + hash(n, 7) * 380
      if age < lock then
        local frame = floor(s.t / 50)
        if letter(cell.ch) then cell.ch = cipher(n, frame) end
        cell.fg = mix(s.cold and ICE or MINT, INK, hash(n, frame + 9) * 0.55)
      else
        cell.fg = mix(WHITE, cell.fg, part(age - lock, 280))
      end
    end,
  },
  {
    name = "rain", about = "letters fall out of the digital rain", keep = 800,
    each = function(c, cell, x, y, n, age)
      local lock, frame = 60 + hash(n, 3) * 240, floor(s.t / 60)
      if age < lock then
        if letter(cell.ch) then cell.ch = cipher(n, frame) end
        cell.fg = mix(MINT, WHITE, 0.6)
        if hash(n, 4) < 0.4 then
          for i = 1, 4 do
            local power = (1 - i / 5) * (1 - age / lock)
            c:tint(x, y - i, MINT, power * 0.7)
            spot(c, x, y - i, cipher(n + i, frame), mix(s.dark, 0x1fae6e, power))
          end
        end
      else
        cell.fg = mix(MINT, cell.fg, part(age - lock, 480))
      end
    end,
  },
  {
    name = "beams", about = "beams along the row and the column light the letters", keep = 700,
    each = function(_, cell, _, _, _, age) cell.fg = mix(WHITE, cell.fg, part(age, 700)) end,
    over = function(c, x, y, idle)
      local color, power = s.cold and VIOLET or AMBER, clamp(1 - idle / 700)
      for i = 1, min(x, 44) do
        local cell = c:cell(x - i, y)
        if cell then glow(cell, color, floor((1 - i / 45) ^ 2 * 10) / 10 * 0.5 * power) end
      end
      for i = 1, min(y, 9) do
        local cell = c:cell(x, y - i)
        if cell then glow(cell, color, (1 - i / 10) ^ 2 * 0.5 * power) end
        c:tint(x, y - i, WHITE, (1 - i / 10) * 0.5 * power)
      end
    end,
  },
  {
    name = "wave", about = "the colors of the dawn run through the text", keep = 1400,
    each = function(_, cell, _, _, n, age)
      -- Coarse steps: this one is long, and a color of its own for every cell in every frame is a lot of output.
      local k = floor(age / 140) / 10
      if k >= 1 then return end
      local place = floor((n * 0.02 - s.t * 0.0005) * 20) / 20 % 1
      cell.fg = mix(ramp(DAWN, place), cell.fg, k * k)
      glow(cell, ramp(DAWN, place), (1 - k) ^ 2 * 0.16)
    end,
  },
  {
    name = "tape", about = "a chewed tape finds its tracking", keep = 620,
    each = function(_, cell, _, _, n, age)
      local k, frame = part(age, 620), floor(s.t / 55)
      if k >= 1 then return end
      if letter(cell.ch) and hash(n, frame) < 0.3 * (1 - k) ^ 3 then cell.ch = NOISE[floor(hash(n, frame + 5) * #NOISE) + 1] end
      cell.fg = mix((n + frame) % 2 == 0 and PINK or ICE, cell.fg, 0.25 + 0.75 * k)
    end,
    over = function(c, x, y, idle)
      if idle > 300 then return end
      for i = 1, 9 do
        if hash(i, floor(s.t / 55)) < 0.45 - i * 0.04 then spot(c, x + i, y, 0x2591, mix(s.dark, i % 2 == 0 and PINK or ICE, 0.6 - i * 0.05)) end
      end
    end,
  },
  {
    name = "smoke", about = "letters come out of the smoke", keep = 1200,
    each = function(_, cell, _, _, n, age)
      local k = part(age, 1200)
      if k >= 1 then return end
      if age < 60 + hash(n, 2) * 130 and letter(cell.ch) then cell.ch = SMOKE[1 + min(2, floor(age / 65))] end
      local gray = mix(0x5a5078, 0xb9aed6, hash(floor(n / 3), floor(s.t / 160)))
      cell.fg = mix(gray, cell.fg, k)
      glow(cell, gray, (1 - k) ^ 2 * 0.3 * hash(floor(n / 5), 8))
    end,
  },
  {
    name = "repair", about = "some letters come out wrong and get corrected", keep = 760,
    each = function(_, cell, _, _, n, age)
      local wrong = letter(cell.ch) and hash(n, 6) < 0.16
      local lock = 220 + hash(n, 7) * 260
      if not wrong then
        cell.fg = mix(WHITE, cell.fg, part(age, 300))
      elseif age < lock then
        cell.ch, cell.fg = 0x61 + floor(hash(n, 8) * 26), ALERT
      elseif age < lock + 70 then
        cell.ch, cell.fg = 0x2593, MINT
      else
        cell.fg = mix(MINT, cell.fg, part(age - lock - 70, 220))
      end
    end,
  },
  {
    name = "slide", about = "letters fly in from the right", keep = 520,
    each = function(c, cell, x, y, _, age)
      local own = cell.fg
      cell.fg = mix(s.cold and ICE or GOLD, own, part(age, 520))
      if age < 170 and letter(cell.ch) then
        local ch = cell.ch
        cell.ch = 32
        c:over(min(c.w - 1, x + floor((1 - age / 170) ^ 2 * 16)), y, ch, mix(s.dark, cell.fg, 0.35 + 0.65 * age / 170))
      end
    end,
  },
  {
    name = "fade", about = "letters come to light, nothing else moves", keep = 420, calm = true,
    each = function(_, cell, _, _, _, age) cell.fg = mix(s.dark, cell.fg, 0.2 + 0.8 * ease_out(part(age, 420))) end,
  },
  { name = "plain", about = "letters are there as soon as they come", keep = 0 },
}

local function named(name)
  for i, one in ipairs(STYLES) do
    if one.name == name then return one, i end
  end
end
local style
local function wear()
  local chosen = zarya.setting "fx_text"
  style = named(chosen) or chosen == "random" and STYLES[floor(hash(zarya.app.now or os.time(), 5) * (#STYLES - 2)) + 1] or STYLES[1]
end
wear()
zarya.on("task", function() if zarya.setting "fx_text" == "random" then wear() end end)

--- The new letters in one style. `fresh` gives them like c:fresh(). The head waits at `x`, `y`.
local function arrive(c, how, fresh, x, y)
  local idle
  for cell, cx, cy, n, age in fresh do
    idle = idle or age
    if age < how.keep then how.each(c, cell, cx, cy, n, age) end
  end
  if not x or how.keep == 0 then return end
  idle = idle or 1000
  if how.over then how.over(c, x, y, idle) end
  if how.calm then return end
  -- It burns while letters come, and breathes while it waits for them.
  local power = idle < 200 and 1 or 0.35 + 0.35 * sin(s.t / 190)
  spot(c, x, y, 0x258c, mix(s.dark, mix(s.cold and VIOLET or AMBER, WHITE, idle < 200 and 0.5 or 0), power))
end

-- ---------------------------------------------------------------- thoughts, cards and messages
--- Changes every cell of some rows: fn(cell, x, row).
local function rows(c, mark, from, fn)
  for row = max(from, -mark.y), min(mark.rows, c.h - mark.y) - 1 do
    for x = 0, c.w - 1 do
      local cell = c:cell(x, mark.y + row)
      if cell then fn(cell, x, row) end
    end
  end
end
--- A light that crosses the rows at an angle. It runs `ms`, `wide` columns of it are lit.
local function gleam(c, mark, ms, wide, color, front, back)
  local far = mark.age / ms * (c.w + wide + mark.rows * 2)
  for row = max(0, -mark.y), min(mark.rows, c.h - mark.y) - 1 do
    local at = floor(far - row * 2)
    for x = max(0, at - wide), min(c.w - 1, at) do
      local cell, t = c:cell(x, mark.y + row), sin((at - x) / wide * pi)
      if cell then
        if cell.fg < NONE then cell.fg = mix(cell.fg, WHITE, t * front) end
        glow(cell, color, t * back)
      end
    end
  end
end

local EVENTS = {
  --- The light in the head of a thought runs with the speed of the model.
  think = function(c, mark, clock)
    local at = (clock * 24) % 64 - 8
    for x = 1, min(c.w - 1, 56) do
      local cell = c:cell(x, mark.y)
      if cell and cell.ch > 32 then
        cell.fg = mix(mix(cell.fg, VIOLET, 0.45), WHITE, clamp(1 - abs(x - at) / 7) ^ 2 * 0.9)
      end
    end
  end,
  --- A tool at work: its bar glows from the top to the bottom.
  run = function(c, mark, clock)
    for row = 0, mark.rows - 1 do
      local cell = c:cell(0, mark.y + row)
      if cell then cell.fg = mix(PINK, GOLD, floor((0.5 + 0.5 * sin(clock * 5 - row * 0.9)) * 8) / 8) end
    end
  end,
  card = function(c, mark)
    local p = mark.age / 420
    if p >= 1 then return end
    for x = 2, c.w - 1 do
      local cell = c:cell(x, mark.y)
      if cell and p < min(1, x / 60) * 0.6 + hash(x, 5) * 0.4 then
        if letter(cell.ch) then cell.ch = cipher(x, floor(s.t / 50)) end
        cell.fg = mix(PINK, cell.fg, p)
      end
    end
  end,
  done = function(c, mark)
    local k, color = clamp(mark.age / 1100), mark.bad and ALERT or MINT
    if mark.bad then
      local power = (0.5 + 0.5 * cos(mark.age * 0.021)) * (1 - k) * 0.26
      rows(c, mark, 0, function(cell) glow(cell, color, power) end)
    elseif mark.age < 620 then
      gleam(c, mark, 620, 18, color, 0.5, 0.3)
    end
    for row = 0, mark.rows - 1 do
      local cell = c:cell(0, mark.y + row)
      if cell then cell.fg = mix(color, cell.fg, k * k) end
    end
  end,
  --- What a tool has drawn into its card comes from the left to the right, behind a bright edge.
  picture = function(c, mark)
    local far = 2 + ease_out(mark.age / 800) * (c.w + 6)
    if mark.age < 800 then
      rows(c, mark, 1, function(cell, x)
        if x < 2 or cell.ch == 32 then return end
        if x > far then cell.ch = 32 elseif x > far - 6 and cell.fg < NONE then cell.fg = mix(WHITE, cell.fg, (far - x) / 6) end
      end)
    end
    rows(c, mark, 0, function(cell, x) if x == 0 then cell.fg = mix(MINT, cell.fg, clamp(mark.age / 1100) ^ 2) end end)
  end,
  said = function(c, mark) if mark.age < 620 then gleam(c, mark, 620, 22, PINK, 0.4, 0.34) end end,
  answered = function(c, mark) if mark.age < 900 then gleam(c, mark, 900, 16, GOLD, 0.7, 0.1) end end,
  --- What folds crumbles to dust, and only its head is left.
  fold = function(c, mark)
    local k = clamp(mark.age / 260)
    rows(c, mark, 1, function(cell, x, row)
      if letter(cell.ch) and hash(x + row * 131, 2) < k * 1.4 then cell.ch = DUST[floor(hash(x, row) * #DUST) + 1] end
      if cell.fg < NONE and s.ground < NONE then cell.fg = mix(cell.fg, s.ground, k * 0.8) end
    end)
    rows(c, { y = mark.y, rows = 1 }, 0, function(cell) if cell.fg < NONE then cell.fg = mix(WHITE, cell.fg, k) end end)
  end,
  unfold = function(c, mark)
    rows(c, mark, 1, function(cell, x, row)
      local k = clamp((mark.age - row * 9 - x * 0.6) / 110)
      if k < 1 and cell.fg < NONE and s.ground < NONE then cell.fg = mix(s.dark, mix(ICE, cell.fg, k), k) end
    end)
  end,
}
EVENTS.peek = EVENTS.think
local FADE = { 0.66, 0.4, 0.16 }

zarya.slot("chat", 0, function(c, app)
  local full = app.fx == "full"
  zarya.app.flow = full and style.keep > 0 and style.keep or nil
  frame(app.now, app.phase == "think", app.ground or 0x0d0b16)
  local clock, marks = share.pulse and share.pulse.clock or app.now / 1000, app.marks or {}
  for _, mark in ipairs(marks) do
    -- The older rows of a thought sink into the dark. That is no motion, so it is there in any case.
    if mark.what == "peek" and mark.more and s.ground < NONE then
      for i, t in ipairs(FADE) do
        rows(c, { y = mark.y + i, rows = 1 }, 0, function(cell) if cell.fg < NONE then cell.fg = mix(cell.fg, s.ground, t) end end)
      end
    end
  end
  if not full then return end
  local x, y = c:pen()
  if marks[1] or x then zarya.animate(60, 33) end
  local fresh = c:fresh()
  arrive(c, style, fresh, x, y)
  for _, mark in ipairs(marks) do
    local event = EVENTS[mark.what]
    if event then event(c, mark, clock) end
  end
end)

-- ---------------------------------------------------------------- /fx text
local function take(name)
  zarya.setting("fx_text", name)
  wear()
  return name == "random" and tr "Letters: another style for every task" or tr("Letters: {}", name)
end

local function picker()
  local _, at = named(style.name)
  local since, now = 0, 0
  local function step(by) at, since = (at - 1 + by) % #STYLES + 1, now end
  zarya.show {
    w = 76, h = #STYLES + 9,
    frame = function(c, t, app)
      now = t
      local one, W = STYLES[at], c.w - 8
      local text = zarya.glyphs(tr "The answer comes letter by letter. This is how it looks: `cargo test` is green, 42 checks have passed, and the last words are on their way.")
      c:fill(INK)
      share.panel(c, 0, 0, c.w, c.h, "01 " .. tr "letters", ("%d/%d"):format(at, #STYLES))
      for i, other in ipairs(STYLES) do
        local on = i == at
        if on then
          for x = 2, c.w - 3 do c:over(x, i + 1, 32, nil, false, CREAM) end
        end
        c:reveal(3, i + 1, ("%02d %s"):format(i, other.name), 1, 0, on and INK or CREAM, on)
        c:reveal(17, i + 1, tr(other.about), 1, 0, on and INK or mix(INK, CREAM, 0.6))
      end
      -- 80 letters in a second, over and over.
      local age, top = t - since, c.h - 6
      if age > #text / 0.08 + 1600 then since, age = t, 0 end
      local shown = min(#text, one.keep > 0 and floor(age * 0.08) or floor(age * 0.08 / 12) * 12)
      for i = 0, shown - 1 do c:over(4 + i % W, top + floor(i / W), text[i + 1], CREAM) end
      frame(app.now, false, INK)
      local i = shown
      if one.keep > 0 then
        arrive(c, one, function()
          i = i - 1
          if i < 0 then return end
          local x, y = 4 + i % W, top + floor(i / W)
          return c:cell(x, y), x, y, i, age - i / 0.08
        end, shown < #text and 4 + shown % W or nil, top + floor(shown / W))
      end
      c:reveal(3, c.h - 2, tr "↑ ↓ look   Enter take it   R another one for every task   Esc close", 1, 0, mix(INK, CREAM, 0.6))
      return true
    end,
    key = function(name, char)
      if name == "down" or name == "right" or name == "tab" then step(1) return true end
      if name == "up" or name == "left" then step(-1) return true end
      if name == "enter" then take(STYLES[at].name) elseif char == "r" or char == "R" or char == "к" or char == "К" then take "random" end
      return false
    end,
  }
end

--- `/fx text`: a list to look at, or the style with this name.
function share.text_style(name)
  if name == "" then return picker() end
  if name ~= "random" and not named(name) then return tr "There is no such style. /fx text shows all of them" end
  return take(name)
end
