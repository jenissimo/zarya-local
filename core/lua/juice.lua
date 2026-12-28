-- The whole screen answers to what happens: keys, the menu, a click, an error, the end of a task, another scene.
-- Springs, trauma and pooled sparks follow playdate-juice (MIT). Written anew for a grid of cells.
-- What never happens here: a letter is covered or comes later, the field or a question moves, or something goes on for ever.
local ffi, bit = require "ffi", require "bit"
local mix, hash, clamp, ease_out, share, tr, NONE = zarya.mix, zarya.hash, zarya.clamp, zarya.ease_out, zarya.share, zarya.tr, zarya.NONE
local floor, sin, cos, min, max, abs, sqrt, pi = math.floor, math.sin, math.cos, math.min, math.max, math.abs, math.sqrt, math.pi

local WHITE, GOLD, AMBER, CORAL = 0xffffff, 0xffd45e, 0xffa53d, 0xff6b57
local PINK, VIOLET, ICE, MINT, ALERT = 0xff3d8b, 0x9a5cff, 0x6fd8ff, 0x5ef2b8, 0xff3b4f
local DAWN = { VIOLET, PINK, CORAL, AMBER, GOLD, MINT, ICE }

-- "soft" leaves only light: nothing flies, shakes or slides.
local LEVELS = { full = true, soft = true, off = true }
local level
local function wear()
  local chosen = zarya.setting "fx_juice"
  level = LEVELS[chosen] and chosen or "full"
end
wear()

-- ---------------------------------------------------------------- the grid
local W, H, cells = 0, 0, nil
-- This frame and the last one as they came, without effects, and the one that a scene leaves.
local is, was, from, line
-- For every cell when its light goes out: letters in the field, and digits in the status and in the footer.
local lit, digit, lit_until, digit_until
local ground, dark = NONE, 0x0d0b16
local KEYS, DIGITS = 340, 460

local function size() return W * H * ffi.sizeof "zarya_cell" end
local function fit(w, h)
  if w == W and h == H then return false end
  W, H, lit_until, digit_until = w, h, 0, 0
  is, was, from = ffi.new("zarya_cell[?]", w * h), ffi.new("zarya_cell[?]", w * h), ffi.new("zarya_cell[?]", w * h)
  line, lit, digit = ffi.new("zarya_cell[?]", w), ffi.new("double[?]", w * h), ffi.new("double[?]", w * h)
  return true
end

local function glow(cell, color, t)
  if t < 0.03 then return end
  local under = cell.bg < NONE and cell.bg or ground
  if under < NONE then cell.bg = mix(under, color, t) end
end
local function tint(cell, color, t)
  if cell.fg < NONE and t > 0.02 then cell.fg = mix(cell.fg, color, t) end
end
local function blank(cell) cell.ch, cell.fg, cell.bg, cell.attr = 32, NONE, NONE, 0 end

--- Moves a row to the side. A wide character that loses one of its halves goes away.
local function shift(y, by)
  if by == 0 then return end
  local row = cells + y * W
  ffi.copy(line, row, W * ffi.sizeof "zarya_cell")
  for x = 0, W - 1 do
    local at = x - by
    if at >= 0 and at < W then row[x] = line[at] else blank(row[x]) end
  end
  if by < 0 and -by < W and line[-by].ch == 0 then blank(row[0]) end
  if by > 0 and by < W and line[W - by].ch == 0 then blank(row[W - 1]) end
end

-- ---------------------------------------------------------------- sparks
-- A fixed pool: places in columns and rows, speeds per second, `fall` pulls down. A spark waits while its age is below zero.
-- With a sign it is a letter that flies away. When a rocket ends it bursts.
local MAX = 640
local Spark = ffi.typeof "struct { double x, y, vx, vy, fall, age, life; uint32_t ch, color, boom; }"
local pool, live, dice = ffi.new(ffi.typeof("$[?]", Spark), MAX), 0, 0
local mine, stamp = {}, 0
-- One dot of braille gives eight places in a cell.
local DOTS = { [0] = 1, 2, 4, 64, 8, 16, 32, 128 }

local function chance() dice = dice % 9973 + 1; return hash(dice, 3) end
local function spark(x, y, vx, vy, fall, life, color, wait, ch, boom)
  if live >= MAX then return end
  local p = pool[live]
  live = live + 1
  p.x, p.y, p.vx, p.vy, p.fall, p.age, p.life, p.ch, p.color, p.boom = x, y, vx, vy, fall, -(wait or 0), life, ch or 0, color, boom or 0
end
--- A ring of sparks. A row is as high as two columns are wide.
local function burst(x, y, n, speed, life, color, wait)
  for i = 1, n do
    local angle, v = (i + chance()) / n * 2 * pi, speed * (0.35 + 0.65 * chance())
    spark(x, y, cos(angle) * v * 2, sin(angle) * v, 7, life * (0.6 + 0.4 * chance()), color or DAWN[floor(chance() * #DAWN) + 1], wait)
  end
end

--- A light in the place where a rocket bursts.
local flashes = {}
local function flare(now, bottom)
  for i = #flashes, 1, -1 do
    local one = flashes[i]
    local k = 1 - (now - one.at) / 300
    if k <= 0 then
      table.remove(flashes, i)
    else
      for y = max(0, floor(one.y - 5)), min(bottom, floor(one.y + 5)) do
        for x = max(0, floor(one.x - 10)), min(W - 1, floor(one.x + 10)) do
          local dx, dy = (x + 0.5 - one.x) / 10, (y + 0.5 - one.y) / 5
          glow(cells[y * W + x], one.color, k * k * 0.55 * max(0, 1 - dx * dx - dy * dy))
        end
      end
    end
  end
  return #flashes > 0
end

--- Whether nothing is written here and next to it: a spark between two words would look like a letter of them.
local function free(at, x)
  return is[at].ch == 32 and (x == 0 or is[at - 1].ch == 32) and (x == W - 1 or is[at + 1].ch == 32)
end

--- Sparks are seen in the rows down to `bottom`, and only where nothing is written.
local function fly(now, dt, bottom)
  local i, step = 0, dt / 1000
  stamp = stamp + 1
  while i < live do
    local p = pool[i]
    p.age = p.age + dt
    if p.age >= p.life then
      local x, y, boom, color = p.x, p.y, p.boom, p.color
      live = live - 1
      if i < live then pool[i] = pool[live] end
      if boom > 0 then
        flashes[#flashes + 1] = { x = x, y = y, at = now, color = color }
        -- One ring in the color of the rocket, and a smaller one in all colors.
        burst(x, y, boom, 10, 1150, color)
        burst(x, y, floor(boom / 2), 5, 800)
      end
    else
      if p.age > 0 then
        p.vy = p.vy + p.fall * step
        p.x, p.y = p.x + p.vx * step, p.y + p.vy * step
        if p.boom > 0 then spark(p.x, p.y + 0.5, (chance() - 0.5) * 3, 1, 3, 240 + 160 * chance(), p.color) end
        local x, y = floor(p.x), floor(p.y)
        if x >= 0 and x < W and y >= 0 and y <= bottom and free(y * W + x, x) then
          local at, k = y * W + x, p.age / p.life
          local cell, color = cells[at], k < 0.25 and mix(WHITE, p.color, k / 0.25) or mix(p.color, dark, max(0, k - 0.5) / 0.5)
          if p.ch > 0 then
            if cell.ch == 32 then cell.ch, cell.fg, cell.attr = p.ch, color, 0 end
          elseif cell.ch == 32 or mine[at] == stamp then
            local dot = DOTS[floor((p.x - x) * 2) * 4 + floor((p.y - y) * 4)]
            cell.ch = bit.bor(mine[at] == stamp and cell.ch or 0x2800, dot)
            cell.fg, cell.attr, mine[at] = color, 0, stamp
          end
        end
      end
      i = i + 1
    end
  end
  return live > 0
end

-- ---------------------------------------------------------------- trauma
-- Events add to it, it goes down evenly, and its square moves the rows: hard at first, then gone at once.
local shake = { trauma = 0, y = 0, rows = 0, at = -1e9 }
local function hit(amount, y, rows, now)
  shake.trauma, shake.y, shake.rows, shake.at = min(1, shake.trauma + amount), y, rows, now
end
local function wander(t)
  local i = floor(t)
  local f = t - i
  return (hash(i, 71) + (hash(i + 1, 71) - hash(i, 71)) * f * f * (3 - 2 * f)) * 2 - 1
end
local function tremble(now, dt, view)
  if shake.trauma <= 0 then return false end
  local by = 6 * shake.trauma ^ 2 * wander(now / 34)
  by = by < 0 and -floor(0.5 - by) or floor(by + 0.5)
  for y = max(0, shake.y), min(view, shake.y + shake.rows) - 1 do shift(y, by) end
  shake.trauma = max(0, shake.trauma - dt / 430)
  return true
end

-- ---------------------------------------------------------------- another scene
-- The last frame of the old one stays over the new one and opens up. `bottom` rows of it: what lies below is there at once.
local scene = { at = 0, ms = 1 }
local function leave(kind, ms, now)
  ffi.copy(from, was, size())
  scene.kind, scene.at, scene.ms, scene.seed = kind, now, ms, floor(now) % 997
end
local function scenes(now, bottom)
  if not scene.kind then return false end
  local t = (now - scene.at) / scene.ms
  if t >= 1 then scene.kind = nil return false end
  local melt, open = scene.kind == "melt", scene.kind == "open"
  local cx, cy, k = W / 2, bottom / 2, t * t * (3 - 2 * t) * 1.12
  local reach = sqrt(cx * cx + cy * cy * 4)
  for y = 0, bottom - 1 do
    -- `prev` is the place in the old frame that the cell to the left came from.
    local prev
    for x = 0, W - 1 do
      local at, old, edge = y * W + x, nil, 0
      if melt then
        local column = floor(x / 2)
        local late = 0.2 * hash(floor(column / 4), scene.seed) + 0.14 * hash(column, scene.seed)
        local fall = floor(clamp((t - late) / 0.66) ^ 2 * (bottom + 1))
        if y >= fall then old = at - fall * W end
        edge = fall > 0 and clamp(1 - abs(y - fall) / 2) or 0
      else
        local dx, dy = x - cx, (y - cy) * 2
        local far = sqrt(dx * dx + dy * dy) / reach
        local ring = open and k or 1.06 - k
        if open == (far >= ring) then old = at end
        edge = clamp(1 - abs(far - ring) * 16)
      end
      -- Half of a wide character is no character.
      if prev and old ~= prev + 1 and from[prev + 1].ch == 0 then blank(cells[at - 1]) end
      if old then
        if not prev and x > 0 and cells[at].ch == 0 then blank(cells[at - 1]) end
        local cut = from[old].ch == 0 and prev ~= old - 1
        cells[at] = from[old]
        if cut then blank(cells[at]) end
      elseif prev and cells[at].ch == 0 then
        blank(cells[at])
      end
      if edge > 0 then
        tint(cells[at], WHITE, edge * 0.8)
        glow(cells[at], melt and PINK or VIOLET, edge * 0.55)
      end
      prev = old
    end
  end
  return true
end

-- ---------------------------------------------------------------- the field
local keys = { at = -1e9, combo = 0 }
local waves = {}
local function wave(x, now, power, color)
  if #waves >= 10 then table.remove(waves, 1) end
  waves[#waves + 1] = { x = x, at = now, power = power, color = color }
end
--- The faster the keys, the hotter they are.
local function heat() return clamp(keys.combo / 28) end
local function warm() local h = heat(); return h < 0.5 and mix(VIOLET, PINK, h * 2) or mix(PINK, GOLD, h * 2 - 1) end

--- What was in the field flies off, letter by letter.
local function launch(q)
  local first = was[(q.low + 2) * W + 2].ch
  local color = first == 47 and ICE or first == 33 and GOLD or PINK
  for y = q.low + 2, min(H, q.low + 2 + q.field) - 1 do
    for x = 2, W - 2 do
      local cell = was[y * W + x]
      if cell.ch > 32 and was[y * W + x + 1].ch ~= 0 then
        spark(x, y - 2, (chance() - 0.5) * 9, -16 - 14 * chance(), 10, 380 + 260 * chance(), color, x * 1.6 + 30 * chance(), cell.ch)
      end
    end
  end
  return color
end

local function field(p, q, now)
  local n = p.length - q.length
  if n == 0 then return end
  local full, room, top = level == "full", W - 4, p.low + 2
  local at = (p.y - top) * room + p.x - 2
  if n > 0 then
    local start = max(0, at - n)
    local pause = n > 3 and min(9, 280 / (at - start + 1)) or 0
    for i = start, at - 1 do
      local place = (top + floor(i / room)) * W + 2 + i % room
      if place < W * H then lit[place] = now + (i - start) * pause + KEYS end
    end
    lit_until = max(lit_until, now + (at - start) * pause + KEYS)
    keys.combo = now - keys.at < 420 and min(40, keys.combo + 1) or 1
    keys.at = now
    local hot = heat()
    wave(p.x - 1, now, n > 3 and 1 or 0.35 + 0.5 * hot, warm())
    if full and hot > 0.3 then
      for _ = 1, 1 + floor(hot * 3) do
        spark(p.x - 0.5, p.low + 0.9, (chance() - 0.5) * 18, -7 - 9 * chance(), 20, 300 + 300 * chance(), warm())
      end
    end
  elseif p.length == 0 and n < -1 then
    keys.combo = 0
    wave(p.x, now, 1, full and launch(q) or PINK)
  else
    keys.combo = max(0, keys.combo - 3)
    wave(p.x, now, 0.3, CORAL)
    if not full then return end
    for i = at, at - max(n, -24) - 1 do
      local place = (q.low + 2 + floor(i / room)) * W + 2 + i % room
      local cell = place < W * H - 1 and was[place]
      if cell and cell.ch > 32 and was[place + 1].ch ~= 0 then
        spark(2 + i % room, p.low - 0.1, (chance() - 0.5) * 10, -6 - 5 * chance(), 16, 420, CORAL, 0, cell.ch)
      end
    end
  end
end

--- The light on fresh letters, and the waves along the lines above and below them.
local function shine(p, now)
  local busy = false
  if now < lit_until then
    busy = true
    local color = warm()
    for at = (p.low + 2) * W, min(H, p.low + 2 + p.field) * W - 1 do
      local left = lit[at] - now
      if left > 0 and left <= KEYS then
        local k = 1 - left / KEYS
        tint(cells[at], mix(WHITE, color, k), (1 - k) ^ 0.7)
        glow(cells[at], color, (1 - k) ^ 2 * 0.5)
      end
    end
  end
  for i = #waves, 1, -1 do
    local one = waves[i]
    local age = now - one.at
    if age > 560 then
      table.remove(waves, i)
    else
      busy = true
      for low = 0, 1 do
        local y = p.low + 1 + low * (1 + p.field)
        for side = -1, 1, 2 do
          for near = -2, 2 do
            local x = floor(one.x + side * age * 0.1 + near + 0.5)
            if x >= 0 and x < W and y < H then tint(cells[y * W + x], one.color, one.power * (1 - age / 560) * (1 - abs(near) / 3)) end
          end
        end
      end
    end
  end
  return busy
end

--- A digit that has changed flashes.
local function count(p, q, now)
  local same = q and q.low == p.low and q.field == p.field
  for low = 0, 1 do
    local y = p.low + low * (3 + p.field)
    for at = y * W, min(H, y + 1) * W - 1 do
      local new, old = is[at].ch, was[at].ch
      if new >= 48 and new <= 57 then
        if same and new ~= old and old >= 48 and old <= 57 then digit[at], digit_until = now + DIGITS, now + DIGITS end
        local left = digit[at] - now
        if left > 0 then tint(cells[at], WHITE, left / DIGITS * 0.75) end
      end
    end
  end
  return now < digit_until
end

-- ---------------------------------------------------------------- the menu and questions
-- A bar of light follows the choice on a spring. Rows of the menu slide in, those of a question are where they are at once.
local bar = { y = 0, v = 0, since = 0, open = 0, top = 0 }
local function follow(target, dt)
  local w = 2 / 60
  local x = w * dt
  local drop, gap = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x), bar.y - target
  local push = (bar.v + w * gap) * dt
  bar.v, bar.y = (bar.v - w * push) * drop, target + (gap + push) * drop
  if abs(bar.y - target) < 0.02 then bar.y, bar.v = target, 0 end
end
local function choose(p, now, dt)
  local kind = p.question == 1 and "question" or p.menu == 1 and "menu" or nil
  if bar.kind == "question" and not kind and bar.at and level == "full" then burst(4, min(bar.top + bar.y, p.view - 1), 14, 6, 520, MINT) end
  if kind ~= bar.kind then bar.kind, bar.at, bar.open = kind, nil, now end
  if not kind then return false end
  bar.top = p.view
  local at, wide = nil, 0
  for y = p.view, p.low - 1 do
    for x = 1, 3 do
      if not at and cells[y * W + x].ch == 0x25b8 then at = y - p.view end
    end
    for x = W - 1, wide, -1 do
      if cells[y * W + x].ch ~= 32 then wide = x break end
    end
  end
  local busy = false
  if kind == "menu" and level == "full" and now - bar.open < 420 then
    busy = true
    for y = p.view, p.low - 1 do
      local k = ease_out((now - bar.open - (y - p.view) * 24) / 170)
      if k < 1 then
        shift(y, floor((1 - k) * 14 + 0.5))
        for x = 0, W - 1 do tint(cells[y * W + x], dark, (1 - k) * 0.6) end
      end
    end
  end
  if not at then bar.at = nil return busy end
  -- Its height counts from the top of the menu, which itself moves while the list gets shorter.
  if not bar.at then bar.y, bar.v = at, 0 end
  if bar.at ~= at then bar.at, bar.since = at, now end
  follow(at, dt)
  local grow = 0.35 + 0.65 * ease_out((now - bar.since) / 150)
  local far = min(W - 1, floor((wide + 2) * grow + 0.5))
  local hot = clamp(1 - (now - bar.since) / 260)
  for y = p.view, p.low - 1 do
    local part = 1 - abs(y - p.view - bar.y)
    if part > 0.04 then
      for x = 0, far do
        local cell = cells[y * W + x]
        glow(cell, PINK, part * (0.2 + 0.14 * x / max(1, far) + 0.2 * hot))
        if hot > 0 and part > 0.5 then tint(cell, WHITE, hot * 0.7) end
      end
    end
  end
  return busy or bar.y ~= at or hot > 0 or grow < 1
end

-- ---------------------------------------------------------------- a click, the end of the scroll, the end of a task
local heard = {}
zarya.on("click", function(at) heard.click = at end)
zarya.on("edge", function(side) heard.edge = side end)
zarya.on("new", function() heard.new = true end)

local ring, rim = { at = -1e9 }, { at = -1e9, power = 0, side = 1 }
local function echo(p, now)
  local busy, age = false, now - ring.at
  if age < 380 then
    busy = true
    local r, k = 1 + age * 0.045, 1 - age / 380
    for y = max(0, floor(ring.y - r / 2 - 1)), min(H - 1, floor(ring.y + r / 2 + 1)) do
      for x = max(0, floor(ring.x - r - 2)), min(W - 1, floor(ring.x + r + 2)) do
        local dx, dy = x - ring.x, (y - ring.y) * 2
        local near = 1 - abs(sqrt(dx * dx + dy * dy) - r) / 1.7
        if near > 0 then
          tint(cells[y * W + x], WHITE, near * k * 0.7)
          glow(cells[y * W + x], ICE, near * k * 0.32)
        end
      end
    end
  end
  local left = rim.power * (1 - (now - rim.at) / 360)
  if left > 0 then
    busy = true
    for i = 0, min(3, p.view) - 1 do
      local y = rim.side > 0 and i or p.view - 1 - i
      for x = 0, W - 1 do
        local arch = 1 - ((x - W / 2) / (W / 2)) ^ 2
        glow(cells[y * W + x], mix(PINK, VIOLET, i / 2), left * arch * (1 - i / 3) * 0.5)
      end
    end
  end
  return busy
end

--- The longer the work was, the more there is to see.
local function party(p, ms)
  local seconds, mid = ms / 1000, W / 2
  if seconds < 30 then
    local n = seconds < 4 and 10 or 26
    for i = 1, n do
      spark(mid + (i / n - 0.5) * W * 0.5, p.low + 0.5, (chance() - 0.5) * 16, -9 - 11 * chance(), 14, 520 + 420 * chance(), i % 3 == 0 and GOLD or MINT, abs(i / n - 0.5) * 260)
    end
    return
  end
  for i = 1, min(7, 3 + floor(math.log(seconds / 30) / math.log(2))) do
    local life, up = 420 + 160 * chance(), p.view * (0.45 + 0.45 * chance())
    -- It stops just where it bursts.
    local speed = 2 * up / life * 1000
    spark(W * (0.14 + 0.72 * chance()), p.low, (chance() - 0.5) * 10, -speed, speed / life * 1000, life, DAWN[i % #DAWN + 1], (i - 1) * 210, nil, 44)
  end
end

local alarm = -1e9
local function alert(p, now)
  local k = 1 - (now - alarm) / 620
  if k <= 0 then return false end
  local deep = min(5, floor(W / 8))
  for y = 0, p.view - 1 do
    for x = 0, deep do
      local t = k * (1 - x / (deep + 1)) * 0.5
      glow(cells[y * W + x], ALERT, t)
      glow(cells[y * W + W - 1 - x], ALERT, t)
    end
  end
  return true
end

-- ---------------------------------------------------------------- one frame
local last = {}
local function forget()
  W, H, live, heard, last, waves, flashes = 0, 0, 0, {}, {}, {}, {}
  scene.kind, bar.kind, bar.at, shake.trauma, rim.power, ring.at, alarm = nil, nil, nil, 0, 0, -1e9, -1e9
end

zarya.slot("screen", 0, function(c, app)
  if app.fx ~= "full" or level == "off" or c.w < 8 or c.h < 6 then
    if W > 0 then forget() end
    return
  end
  if c.w ~= W or c.h ~= H then forget() end
  local now, p, q, full = app.now, app.place, last.place, level == "full"
  local first = fit(c.w, c.h)
  cells = c.cells
  ground = zarya.color "back" or NONE
  dark = ground < NONE and ground or 0x0d0b16
  local dt = min(50, now - (last.now or now))
  ffi.copy(is, cells, size())

  local busy, name = false, p and "chat" or "reader"
  if not first and full then
    if last.name ~= name then leave(p and "close" or "open", 280, now) elseif heard.new and p then leave("melt", 560, now) end
  end
  if p then
    if q then
      if q.low ~= p.low then ffi.fill(lit, ffi.sizeof "double" * W * H) end
      field(p, q, now)
    end
    if heard.click then ring.x, ring.y, ring.at = heard.click.x, heard.click.y, now end
    if heard.edge then rim.power, rim.side, rim.at = min(1, max(0, rim.power * (1 - (now - rim.at) / 360)) + 0.4), heard.edge, now end
    if last.phase and last.phase ~= app.phase then
      if app.phase == "done" and full then
        party(p, app.elapsed or 0)
      elseif app.phase == "fail" then
        alarm = now
        if full then hit(1, 0, p.view, now) end
      elseif app.phase == "stop" and full then
        hit(0.55, 0, p.view, now)
      end
    end
    for _, mark in ipairs(full and app.marks or {}) do
      if mark.what == "done" and mark.bad and mark.age < 120 and now - shake.at > 400 then hit(0.75, mark.y, mark.rows, now) end
    end
    -- From here on all is drawn. What moves rows comes before what lies over them.
    busy = tremble(now, dt, p.view) or busy
    busy = count(p, q, now) or busy
    busy = choose(p, now, dt) or busy
    busy = shine(p, now) or busy
    busy = alert(p, now) or busy
    busy = echo(p, now) or busy
    busy = flare(now, p.view - 1) or busy
    busy = fly(now, dt, (p.question == 1 or p.menu == 1) and p.view - 1 or p.low) or busy
  else
    live, flashes = 0, {}
  end
  busy = scenes(now, p and p.view or H) or busy

  heard, last.now, last.name, last.place, last.phase = {}, now, name, p, app.phase
  is, was = was, is
  if busy then zarya.animate(60, 25) end
end)

--- `/fx juice`: how much of it there is.
function share.juice(name)
  if LEVELS[name] then
    zarya.setting("fx_juice", name)
    wear()
  elseif name ~= "" then
    return tr("It can be: {}", "full, soft, off")
  end
  return tr("The screen answers: {}. /fx juice full, soft or off", level)
end
