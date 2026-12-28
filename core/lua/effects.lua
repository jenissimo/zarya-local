-- Effects that build the logo, in the spirit of ttfx / TerminalTextEffects. Written from scratch.
-- An effect of your own: the same in a file in ~/.zarya/lua. make(glyphs, area, W, H, seed) returns how long it takes and
-- draw(c, t). Everything follows from the time alone, so a slow terminal drops frames instead of falling behind.
-- A glyph is { x, y, ch, c }, the area is { x0, y0, w, h }.
local mix, ramp, hash, clamp, cipher = zarya.mix, zarya.ramp, zarya.hash, zarya.clamp, zarya.cipher
local ease, ease_in, ease_out, glyphs_of = zarya.ease, zarya.ease_in, zarya.ease_out, zarya.glyphs
local floor, sin, cos, min, max, abs, pi = math.floor, math.sin, math.cos, math.min, math.max, math.abs, math.pi

local WHITE, CREAM, GOLD, CORAL, PINK, VIOLET = 0xffffff, 0xfff1d6, 0xffd45e, 0xff6b57, 0xff3d8b, 0x9a5cff
local ICE, MINT, ALERT = 0x6fd8ff, 0x5ef2b8, 0xff3b4f
local FULL, THICK, THIN, BAR = 0x2588, 0x2501, 0x2500, 0x2502

local function dimmed(c, k) return mix(0, c, k) end
local function pick(list, v) return list[min(#list, floor(v * #list) + 1)] end
local function burst(t) return t >= 1 and 1 or 1 - 2 ^ (-10 * clamp(t)) end
--- A glyph in its place that cools down.
local function settle(c, g, age, hot, cool) c:over(g.x, g.y, g.ch, mix(hot or WHITE, g.c, age / (cool or 280)), true) end

zarya.effect {
  name = "decrypt", about = "a cipher is broken letter by letter",
  make = function(glyphs, a, _, _, seed)
    local GREENS = { 0x1f8f62, 0x35c98b, MINT }
    return { ms = 1750, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local solve = 640 + hash(i, seed + 1) * 820
        if t >= solve then
          settle(c, g, t - solve)
        elseif t >= (g.x - a.x0) / a.w * 420 + hash(i, seed) * 180 then
          c:over(g.x, g.y, cipher(i, floor(t / 55)), pick(GREENS, hash(i, floor(t / 110))))
        end
      end
    end }
  end,
}

zarya.effect {
  name = "matrix", about = "digital rain leaves the letters behind",
  make = function(glyphs, a, _, H, seed)
    local cols = {}
    for x = a.x0 - 8, a.x0 + a.w + 7 do cols[x] = { start = hash(x, seed) * 650, speed = H / (520 + hash(x, seed + 1) * 480), tail = 5 + hash(x, seed + 2) * H * 0.5 } end
    return { ms = 2250, draw = function(c, t)
      for x = a.x0 - 8, a.x0 + a.w + 7 do
        local col = cols[x]
        local head = floor((t - col.start) * col.speed)
        for n = 0, col.tail do
          local y = head - n
          if y >= 0 and y < H then
            c:over(x, y, cipher(x * 97 + y, n < 2 and floor(t / 60) or 0), n == 0 and WHITE or dimmed(MINT, max(0, 1 - n / col.tail) ^ 1.6), n == 0)
          end
        end
      end
      for i, g in ipairs(glyphs) do
        local col = cols[g.x]
        local pass = col.start + g.y / col.speed
        local solve = pass + 90 + hash(i, seed) * 420
        if t >= solve then settle(c, g, t - solve, MINT, 380) elseif t >= pass then c:over(g.x, g.y, cipher(i, floor(t / 60)), MINT, true) end
      end
    end }
  end,
}

zarya.effect {
  name = "beams", about = "beams run along the rows and columns",
  make = function(glyphs, a, _, _, seed)
    local rows, cols, TAIL, FALL = {}, {}, { WHITE, ICE, 0x24508a }, { WHITE, PINK }
    for y = a.y0, a.y0 + a.h - 1 do rows[y] = { start = hash(y, seed) * 480, ms = 380 + hash(y, seed + 1) * 260, dir = hash(y, seed + 2) > 0.5 and 1 or -1 } end
    for x = a.x0, a.x0 + a.w - 1 do cols[x] = { start = 260 + hash(x, seed + 3) * 720, ms = 240 + hash(x, seed + 4) * 160, dir = hash(x, seed + 5) > 0.5 and 1 or -1 } end
    local function along(k, dir) return dir > 0 and k or 1 - k end
    return { ms = 2100, draw = function(c, t)
      for _, g in ipairs(glyphs) do
        local row, col = rows[g.y], cols[g.x]
        local on = min(row.start + along((g.x - a.x0) / a.w, row.dir) * row.ms, col.start + along((g.y - a.y0) / a.h, col.dir) * col.ms)
        local full = 1260 + (g.x - a.x0 + (g.y - a.y0) * 2) / (a.w + a.h * 2) * 460
        if t >= full then settle(c, g, t - full, WHITE, 340) elseif t >= on then c:over(g.x, g.y, g.ch, mix(WHITE, dimmed(g.c, 0.34), (t - on) / 360)) end
      end
      for y, b in pairs(rows) do
        local k = (t - b.start) / b.ms
        if k >= 0 and k <= 1.25 then
          for n = 0, 8 do
            local x = a.x0 + along(k, b.dir) * a.w - n * b.dir
            if x >= a.x0 - 6 and x <= a.x0 + a.w + 6 then c:over(x, y, n < 2 and THICK or THIN, ramp(TAIL, n / 8), n < 2) end
          end
        end
      end
      for x, b in pairs(cols) do
        local k = (t - b.start) / b.ms
        if k >= 0 and k <= 1.2 then
          for n = 0, 2 do c:over(x, a.y0 + along(k, b.dir) * a.h - n * b.dir, BAR, ramp(FALL, n / 2)) end
        end
      end
    end }
  end,
}

zarya.effect {
  name = "vhstape", about = "a chewed tape finds its tracking",
  make = function(glyphs, a, _, H, seed)
    local SNOW, NOISE = glyphs_of "░▒▓", glyphs_of "─░▒▓"
    return { ms = 1800, draw = function(c, t)
      local frame, chaos = floor(t / 60), t < 1300 and 0.62 * (1 - t / 1450) or 0
      local function slip(g) return hash(g.y * 31 + seed, frame) < chaos and floor((hash(g.y, frame + 9) - 0.5) * 16 + 0.5) or 0 end
      for _, g in ipairs(glyphs) do
        local clean, off = 1250 + (g.y - a.y0) * 34, slip(g)
        if t >= clean then
          settle(c, g, t - clean, CREAM, 200)
        elseif off ~= 0 then
          c:over(g.x + off - 2, g.y, g.ch, dimmed(ALERT, 0.8))
          c:over(g.x + off + 2, g.y, g.ch, dimmed(ICE, 0.8))
        end
      end
      for i, g in ipairs(glyphs) do
        if t < 1250 + (g.y - a.y0) * 34 then
          local off, snow = slip(g), t > 720 and t < 980 and hash(i, frame) < 0.55
          c:over(g.x + off, g.y, snow and pick(SNOW, hash(i, frame + 1)) or g.ch, snow and 0x9a93ad or mix(g.c, 0x8c86a0, off ~= 0 and 0.1 or 0.45))
        end
      end
      if t >= 1250 then return end
      local band = floor(t / 11 % (H + 4))
      for x = a.x0 - 10, a.x0 + a.w + 9 do
        for n = 0, 1 do
          if hash(x, frame + n) < 0.6 then c:over(x, band - n, pick(NOISE, hash(x, frame + 3)), mix(0x4a4560, WHITE, hash(x, frame + 5) * 0.7)) end
        end
      end
    end }
  end,
}

zarya.effect {
  name = "synthgrid", about = "a neon grid fills up block by block",
  make = function(glyphs, a, _, _, seed)
    local WIDE, tall, SHADES = 13, max(3, math.ceil(a.h / 2)), glyphs_of "░▒▓"
    return { ms = 2050, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local p = (t - 330 - hash(floor((g.x - a.x0) / WIDE) * 31 + floor((g.y - a.y0) / tall), seed) * 760) / 520
        local at = hash(i, seed + 1)
        if p >= at then settle(c, g, (p - at) * 520, WHITE, 260) elseif p >= 0 then c:over(g.x, g.y, pick(SHADES, hash(i, floor(t / 70))), mix(VIOLET, PINK, hash(i, 7))) end
      end
      local grow = ease(t / 420) * (1 - ease((t - 1650) / 360))
      if grow <= 0 then return end
      local x0, x1, y0, y1 = a.x0 - 3, a.x0 + a.w + 2, a.y0 - 1, a.y0 + a.h
      for n = 0, (x1 - x0) * grow do
        local color = mix(PINK, ICE, n / (x1 - x0))
        c:over(x0 + n, y0, THIN, color)
        c:over(x1 - n, y1, THIN, color)
      end
      for k = 0, floor((x1 - x0) / WIDE) do
        for n = 0, (y1 - y0) * grow do
          local y = k % 2 == 1 and y1 - n or y0 + n
          local inner = y > y0 and y < y1
          if not inner or t <= 330 + hash(k, seed) * 700 then c:over(x0 + k * WIDE, y, inner and BAR or 0x253c, mix(VIOLET, PINK, n / (y1 - y0))) end
        end
      end
    end }
  end,
}

zarya.effect {
  name = "burn", about = "fire climbs from the bottom to the top",
  make = function(glyphs, a, _, _, seed)
    local FLAME, HEAT = glyphs_of "'.▖▙█▜▀▝.", { WHITE, 0xfff36b, 0xffa51f, 0xfe650d, 0xb3200c, 0x4a0a08 }
    return { ms = 2300, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local age = t - (a.y0 + a.h - 1 - g.y) / a.h * 880 - hash(g.x, seed) * 260 - hash(i, seed) * 70
        if age >= 630 then
          settle(c, g, age - 630, 0xff4a14, 620)
        elseif age >= 0 then
          c:over(g.x, g.y, FLAME[floor(age / 70) + 1], ramp(HEAT, age / 630))
          if age < 260 and hash(i, floor(t / 70)) > 0.72 then c:over(g.x, g.y - 1 - floor(age / 130), 39, ramp(HEAT, 0.2 + age / 500)) end
        end
      end
    end }
  end,
}

zarya.effect {
  name = "laseretch", about = "a laser burns the letters, sparks fly",
  make = function(glyphs, a, W, _, seed)
    local TIME, SPARKS, COOL, HOT = 1420, glyphs_of "*+.,'", { WHITE, GOLD, CORAL, 0x5a1610 }, { WHITE, 0xffe680, 0xff7b00, 0 }
    local function hit(t) return a.x0 + a.w * clamp(t / TIME), a.y0 + min(a.h - 1, abs(t / 38 % (a.h * 2) - a.h)) end
    return { ms = 2150, draw = function(c, t)
      for _, g in ipairs(glyphs) do
        local age = t - (g.x - a.x0) / a.w * TIME - hash(g.y, seed) * 60
        HOT[4] = g.c
        if age >= 0 then c:over(g.x, g.y, g.ch, ramp(HOT, age / 640), true) end
      end
      for k = 0, 33 do
        local born = k / 34 * TIME
        local age = t - born
        if age >= 0 and age <= 560 then
          local x, y = hit(born)
          c:over(x + (hash(k, seed) - 0.6) * 0.055 * age, y - 0.012 * age * hash(k, seed + 1) + 0.000045 * age * age, pick(SPARKS, age / 560), ramp(COOL, age / 560))
        end
      end
      if t >= TIME then return end
      local x, y = hit(t)
      c:line(min(W - 2, a.x0 + a.w + 22), 0, x, y, function(k) return mix(PINK, WHITE, k * (0.6 + 0.4 * sin(k * 40 - t * 0.05))) end)
      c:over(x, y, FULL, WHITE, true)
    end }
  end,
}

zarya.effect {
  name = "blackhole", about = "stars fall into a hole and burst into the word",
  make = function(glyphs, a, W, H, seed)
    local cx, cy = a.x0 + a.w / 2, a.y0 + a.h / 2
    local HOT, STARS, FAR, RING, EDGE = { WHITE, GOLD, PINK, VIOLET }, glyphs_of "··•*+", { ICE, VIOLET, PINK }, glyphs_of "░▒▓█", { VIOLET, PINK, WHITE }
    return { ms = 2500, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local star = pick(STARS, hash(i, 5))
        if t < 1180 then
          local p = ease_in((t - 320 - hash(i, seed + 2) * 220) / 620)
          local born = clamp(t / 300 - hash(i, 9) * 0.6)
          if p < 1 and born > 0 then
            local dx, dy, turn = (hash(i, seed) * W - cx) * (1 - p), (hash(i, seed + 1) * H - cy) * 2 * (1 - p), p * 3.4
            c:over(cx + dx * cos(turn) - dy * sin(turn), cy + (dx * sin(turn) + dy * cos(turn)) / 2, star, mix(dimmed(CREAM, 0.25 + 0.5 * born), pick(FAR, hash(i, 6)), p))
          end
        else
          local angle, reach = hash(i, seed + 3) * pi * 2, (0.25 + hash(i, seed + 4) * 0.75) * W * 0.46
          local out, home = ease_out((t - 1180) / 420), ease((t - 1560 - hash(i, seed + 5) * 180) / 620)
          local x, y = cx + cos(angle) * reach * out, cy + sin(angle) * reach * out / 2
          local near = home > 0.75
          c:over(x + (g.x - x) * home, y + (g.y - y) * home, near and g.ch or star, near and mix(WHITE, g.c, (home - 0.75) * 4) or ramp(HOT, hash(i, 8) * 0.6 + out * 0.4), near)
        end
      end
      if t > 420 and t < 1230 then
        local size = t < 1040 and 1.2 + ease_out((t - 420) / 500) * 2.6 or 3.8 * (1 - ease_in((t - 1040) / 170))
        for k = 0, 39 do
          local angle = k / 40 * pi * 2 + t * 0.006
          c:over(cx + cos(angle) * size * 2, cy + sin(angle) * size, pick(RING, hash(k, floor(t / 60))), ramp(EDGE, (sin(angle * 2 + t * 0.01) + 1) / 2))
        end
      end
      if t > 1160 and t < 1290 then
        for x = 0, W - 1 do c:over(x, cy, THICK, mix(WHITE, PINK, abs(x - cx) / (W / 2)), true) end
      end
    end }
  end,
}

zarya.effect {
  name = "unstable", about = "the word shakes, tears apart and comes together",
  make = function(glyphs, a, W, H, seed)
    local cx, cy = W / 2, H / 2
    return { ms = 2000, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local from = pick(glyphs, hash(i, seed))
        if t < 560 then
          local force, frame = (t / 560) ^ 2 * 2.4, floor(t / 45)
          c:over(from.x + (hash(i, frame) - 0.5) * force * 2, from.y + (hash(i, frame + 7) - 0.5) * force, g.ch, mix(dimmed(g.c, 0.5), ALERT, t / 560))
        else
          local angle = hash(i, seed + 1) * pi * 2
          local dx, dy = cos(angle), sin(angle)
          local far = min(abs(cx / (dx == 0 and 1e-6 or dx)), abs(cy * 2 / (dy == 0 and 1e-6 or dy))) * 0.97
          local out, home = burst((t - 560) / 360), ease((t - 1000 - hash(i, seed + 2) * 220) / 640)
          local x, y = from.x + (cx + dx * far - from.x) * out, from.y + (cy + dy * far / 2 - from.y) * out
          c:over(x + (g.x - x) * home, y + (g.y - y) * home, g.ch, home > 0 and mix(CORAL, g.c, home) or mix(WHITE, ALERT, out), home > 0.95)
        end
      end
    end }
  end,
}

zarya.effect {
  name = "slice", about = "rows fly in from both sides",
  make = function(glyphs, a, W, _, seed)
    return { ms = 1200, draw = function(c, t)
      for ghost = 2, 0, -1 do
        for _, g in ipairs(glyphs) do
          local p = burst((t - ghost * 34 - hash(g.y, seed) * 180) / 820)
          if p > 0 and (ghost == 0 or p <= 0.995) then
            local side = (g.y - a.y0) % 2 == 1 and 1 or -1
            c:over(g.x + side * W * (1 - p), g.y, g.ch, ghost > 0 and dimmed(ghost == 1 and ICE or PINK, 0.55) or mix(WHITE, g.c, p ^ 6), ghost == 0)
          end
        end
      end
    end }
  end,
}

zarya.effect {
  name = "spotlights", about = "searchlights look for the word in the dark",
  make = function(glyphs, a, _, _, seed)
    local cx, cy, turn = a.x0 + a.w / 2, a.y0 + a.h / 2, hash(seed, 1) * 6
    return { ms = 2250, draw = function(c, t)
      local meet, open = ease((t - 1250) / 420), ease_in((t - 1640) / 520)
      local radius, lights = 7 + a.w * 0.07 + open * a.w * 1.3, {}
      for k = 0, 2 do
        lights[k + 1] = { cx + sin(t * (0.0021 + k * 0.0006) + k * 2.2 + turn) * a.w * 0.56 * (1 - meet), cy + cos(t * (0.0032 + k * 0.0005) + k * 1.7 + turn) * a.h * 0.7 * (1 - meet) }
      end
      for _, g in ipairs(glyphs) do
        local power = 0
        for k = 1, 3 do
          local dx, dy = g.x - lights[k][1], (g.y - lights[k][2]) * 2
          power = max(power, 1 - math.sqrt(dx * dx + dy * dy) / radius)
        end
        local lit, core = clamp(power * 2.2), clamp((power - 0.55) * 2) * (1 - open)
        c:over(g.x, g.y, g.ch, mix(mix(dimmed(g.c, 0.13 * clamp(t / 250)), g.c, lit), WHITE, core * 0.7), lit > 0.5)
      end
    end }
  end,
}

zarya.effect {
  name = "pour", about = "letters pour down and bounce",
  make = function(glyphs, a, _, _, seed)
    local DROP = glyphs_of "·:|"
    return { ms = 1900, draw = function(c, t)
      for i, g in ipairs(glyphs) do
        local k = (t - (a.y0 + a.h - 1 - g.y) * 760 / a.h - hash(i, seed) * 260) / 480
        if k >= 1 then
          settle(c, g, (k - 1) * 480, WHITE, 240)
        elseif k >= 0 then
          local fall = k < 0.72 and (k / 0.72) ^ 2 or 1 - sin(clamp((k - 0.72) / 0.28) * pi) * 0.07
          c:over(g.x, -1 + (g.y + 1) * fall, k < 0.72 and pick(DROP, k) or g.ch, mix(ICE, g.c, k))
        end
      end
    end }
  end,
}
