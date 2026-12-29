-- SPDX-License-Identifier: Apache-2.0
-- Camp and Abyss. Half cells for the silhouettes, letters for the small lights.
local scenes = zarya.share.scenes or {}
zarya.share.scenes = scenes
local hash, mix, clamp, ramp = zarya.hash, zarya.mix, zarya.clamp, zarya.ramp
local min, max, abs, sqrt = math.min, math.max, math.abs, math.sqrt
local floor, sin, cos = math.floor, math.sin, math.cos
local function round(x) return floor(x + 0.5) end

-- In the drawing buffer y runs in half rows. A vertical radius of one unit
-- spans 'a' columns in this particular font.
local function buffer(c, s)
  local p = s.state.pixels or {}
  s.state.pixels = p
  p.w, p.h, p.a = c.w, c.h * 2, s.aspect * 0.5
  return p, p.w, p.h, p.a, s.t * 0.001
end
local function dot(p, x, y, color)
  x, y = round(x), round(y)
  if x >= 0 and x < p.w and y >= 0 and y < p.h then p[y * p.w + x] = color end
end
local function line(p, x, y, u, v, color)
  local count = max(1, math.ceil(max(abs(x - u), abs(y - v))))
  for k = 0, count do dot(p, x + (u - x) * k / count, y + (v - y) * k / count, color) end
end
local function light(p, cx, cy, rx, ry, color, power)
  for y = max(0, floor(cy - ry)), min(p.h - 1, floor(cy + ry)) do
    local dy = ((y - cy) / ry) ^ 2
    for x = max(0, floor(cx - rx)), min(p.w - 1, floor(cx + rx)) do
      local k = 1 - dy - ((x - cx) / rx) ^ 2
      local i = y * p.w + x
      if k > 0 then p[i] = mix(p[i], color, power * k ^ 3) end
    end
  end
end

local SKY = {0x0c112d, 0x2f3678, 0x8d66a6, 0xff9b7c}
local FIRE = {0x942729, 0xff4825, 0xff9f32, 0xffeb86, 0xffffdf}

local function pine(p, x, base, height, ink, rim)
  local spread = 0.22 * height * p.a
  line(p, x, base - height, x, base, ink)
  for tier = 1, 5 do
    local size = height * (0.13 + tier * 0.035)
    local top = base - height * (1.15 - tier * 0.15)
    local width = spread * (0.23 + tier * 0.15)
    for j = -floor(width), floor(width) do
      local edge = abs(j) / width
      local first = top + size * (edge * 0.83 + hash(x + j, tier) * 0.16)
      local last = top + size * (0.66 + edge * 0.33)
      line(p, x + j, first, x + j, last, ink)
      if j * (p.w / 2 - x) > 0 and hash(j, x) > 0.33 then dot(p, x + j, first, rim) end
    end
  end
end

local function campsite(p, t, s)
  local heat, bass = s.heat, s.bands[1]
  local w, h, a = p.w, p.h, p.a
  local n = min(h, w / a * 0.8)
  -- Lit A-frame, its left fly in shadow, open door facing the fire.
  local tx, base = round(w * 0.32), round(h * 0.79)
  local size = max(3, round(n * 0.18))
  local wing, back = max(2, round(size * a * 0.8)), round(size * a * 1.05)
  light(p, tx, base, wing * 2.2, size * 0.5, 0xff661e, 0.36)
  line(p, tx - back, base - size, tx - back - wing * 1.6, base - 1, 0x746685)
  line(p, tx, base - size, tx + wing * 1.65, base + 1, 0xb38078)
  for j = 0, size do
    local span = round(j * wing / size)
    for x = -span - back, span do
      local tone = mix(0x7c3848, 0xe36736, (x + span + back) / back)
      if x >= -span then
        tone = mix(0xff8c38, 0xffed98, 1 - abs(x) / wing)
        if j > size * 0.28 and x >= 0 and x <= (j - size * 0.28) * wing / size * 0.6 then tone = 0x32182c end
      end
      dot(p, tx + x, base - size + j - (x < -span and 1 or 0), tone)
    end
  end
  line(p, tx - back, base - size - 1, tx, base - size - 1, 0xffaf69)
  line(p, tx, base - size, tx - wing, base, 0x652a38)
  line(p, tx - wing - back, base - 1, tx - wing, base, 0x361928)

  -- Several independent tongues with a shared radiant pool and a hot core.
  local fx, fy = round(w * 0.64), round(h * 0.86)
  local r = max(2, round(n * a * 0.093))
  local flame = max(3, n * (0.105 + 0.105 * heat + 0.035 * bass))
  local pulse = 0.75 + 0.06 * sin(t * 8) + 0.08 * sin(t * 11.2) + 0.13 * bass + 0.23 * s.pulse
  local glow = mix(mix(0xff6128, 0xffc85b, s.success), 0xfc2151, s.error)
  light(p, fx, fy, 4.1 * r, n * 0.18, glow, 0.65 * pulse)
  light(p, fx, fy - flame * 0.5, r * 2.9, flame * 1.9, glow, 0.48 * pulse)
  for j = -r, r do
    dot(p, fx + j, fy + 1 + abs(j % 2), 0x2a1421)
    dot(p, fx + j, fy + abs(j % 2), j % 3 == 0 and 0xff7e47 or 0x7c3630)
  end
  for j = 0, floor(flame * 1.3) do
    local rise = j / flame
    local lean = rise * r * (0.24 * sin(4 * t - 4 * rise) + 0.14)
    for i = -r, r do
      local u = (i - lean) / r
      local flicker = 0.14 * sin(12 * u + 4 * rise - 7 * t) + 0.12 * sin(8 * u - 6 * rise + 5 * t)
      local hot = 1.05 - rise - abs(u) * (1.1 + rise * 0.3) + flicker
      if hot > 0 then dot(p, fx + i, fy - j, ramp(FIRE, hot)) end
    end
  end
  return fx, fy, flame
end

-- A visitor crosses the near bank once a minute, below the fire.
local function fox(p, t)
  local u = (t % 60 - 12) / 15
  if u < 0 or u > 1 or p.h < 36 or p.w < 56 then return end
  local x, y = round(p.w - (p.w + 15) * u), p.h - 4
  local step = round(sin(t * 10))
  local coat, rust, snow = 0xeb6932, 0x963735, 0xffdfbc
  line(p, x + 2, y, x + 8, y, rust)
  line(p, x + 3, y - 1, x + 7, y - 1, coat)
  for j = 0, 4 do
    local k = round(j * (0.56 + 0.17 * sin(t * 5)))
    dot(p, x + 8 + j, y - k, j > 2 and snow or coat)
    dot(p, x + 8 + j, y - 1 - k, j > 2 and snow or rust)
  end
  line(p, x + 3, y + 1, x + 3 + step, y + 2, rust)
  line(p, x + 7, y + 1, x + 7 - step, y + 2, rust)
  line(p, x + 1, y - 2, x + 3, y - 2, coat)
  dot(p, x + 3, y - 3, rust)
  dot(p, x + 2, y - 1, 0x262033)
  dot(p, x + 1, y - 1, snow)
  dot(p, x + 2, y, snow)
end

function scenes.camp(c, s)
  local p, w, h, a, t = buffer(c, s)
  local moonX, moonY = round(w * 0.64), round(h * 0.19)
  local r = min(h * 0.081, w / a * 0.067)
  local lake = floor(h * 0.5)
  for y = 0, h - 1 do
    local sky = ramp(SKY, y / lake)
    local water = mix(0x89628d, 0x23254c, (y - lake) / (h * 0.21))
    for x = 0, w - 1 do
      local color = sky
      if y >= lake then
        local u = x / w
        local ripple = sin(x * 0.37 + y * 53 + t * 1.1) + sin(x * 0.77 - t + 8 * y)
        color = mix(water, 0xf1a895, max(0, ripple) * (0.05 + 0.43 * clamp(1 - abs(x - moonX) / (r * a * 2.6))))
        if y > h * (0.70 - (u - 0.5) ^ 2 * 0.44) + ripple * 0.46 then
          color = mix(0x0b0c20, 0x272137, hash(x, y) * 0.5)
        end
      end
      p[y * w + x] = color
    end
  end
  light(p, moonX, moonY, 4.5 * r * a, 4.5 * r, 0xffb9ab, 0.31)
  for j = -floor(r), floor(r) do
    local span = round(sqrt(r * r - j * j) * a)
    line(p, moonX - span, moonY + j, moonX + span, moonY + j, mix(0xfff9da, 0xffcaa2, j / r * 0.5 + 0.5))
  end
  for x = 0, w - 1 do
    local u = x / w
    local ridge = abs(sin(8.8 * u + 0.65)) * 0.128 + abs(sin(18.3 * u - 0.35)) * 0.08
    local y = round(h * (0.255 + ridge) + hash(x, 1))
    local snow = clamp((0.38 - y / h) * 12)
    line(p, x, y, x, lake, mix(0x39386a, 0x5d5393, sin(u * 40) * 0.5 + 0.5))
    if snow > 0 then line(p, x, y, x, y + snow * h * 0.06 * hash(x, 6), 0xd9adc4) end
    local hill = round(h * (0.405 + 0.078 * sin(u * 5 - 1.2)) - 2 * hash(x, 7))
    line(p, x, hill, x, lake + round(abs(u - 0.5) ^ 2 * h * 0.32), 0x202047)
  end
  for i = 0, 8 do
    local x = (i % 2 == 0 and 0.03 or 0.97) + (hash(i, 34) - 0.5) * 0.31
    pine(p, round(w * x), h * 0.68, h * (0.27 + hash(i, 12) * 0.28), 0x141735, 0x2d2a54)
  end
  pine(p, round(w * 0.05), h * 0.93, h * 0.87, 0x070a19, 0x1b1932)
  pine(p, round(w * 0.94), h * 0.90, h * 0.80, 0x080b1c, 0x211d3b)
  for x = 0, w - 1 do
    local u = abs(x / w - 0.5) * 2
    local tip = h - 1 - h * (0.12 * u ^ 3 + 0.04) * hash(x, 64)
    line(p, x, h - 1, x + hash(x, 3) * 2 - 1, tip, 0x070818)
  end
  local fx, fy, flame = campsite(p, t, s)
  fox(p, t)
  c:pixels(p)

  for i = 1, floor(w * h * 0.009) do
    local x, y = hash(i, 2) * w, hash(i, 3) * h * 0.13
    if x > w * 0.13 and x < w * 0.87 and ((x - moonX) / a) ^ 2 + (2 * y - moonY) ^ 2 > (r + 2) ^ 2 then
      c:over(x, y, i % 7 == 0 and 43 or 46, mix(0x8276b6, 0xfff0d8, sin(t + i) * 0.5 + 0.5))
    end
  end
  -- Let the updraft carry the embers when the model is streaming. Integrate
  -- speed so changes in activity never teleport a spark.
  s.state.drift = (s.state.drift or 0) + s.dt * 0.001 * (0.14 + 0.25 * s.heat + 0.1 * s.pulse)
  for i = 1, 12 do
    local d = (hash(i, 9) + s.state.drift) % 1
    local x = fx + (sin(i + t) * 0.07 + 0.14) * d * w + sin(8 * d - t * 1.5) * d * w * 0.048
    local y = fy - d * h * 0.39 - flame * 0.65
    c:over(x, y / 2, d < 0.37 and 39 or 46, mix(0xffae54, 0x967795, clamp(d * 2.2)))
  end
  for i = 1, max(5, floor(w * 0.13)) do
    local x = w * (hash(i, 5) + sin(t * 0.6 + i) * 0.067)
    local y = h * (0.3 + 0.16 * hash(i, 7) + sin(t * 0.8 + i * 4) * 0.034)
    local k = sin(t * 2.4 + i * 5) + 0.65 * s.bands[6]
    if k > 0 then c:over(x, y, k > 0.89 and 42 or 46, mix(0x8f732e, 0xffef8a, k)) end
  end
end

-- ---------------------------------------------------------------- Abyss
local WATER = {0x067a94, 0x0c476a, 0x0d234d, 0x080b27, 0x030716}
local HULL = {0xffec92, 0xffae2d, 0xe97217, 0x85351e, 0x2a1824}

local function whale(p, t)
  local w, a = p.w, p.a
  local cx, cy = w * (0.26 + 0.75 * sin(0.051 * t)), p.h * (0.17 + 0.03 * cos(t * 0.37))
  local length = min(w * 0.41, p.h * a * 0.87)
  local ink = 0x09334f
  for j = 0, floor(length) do
    local u = j / length
    local radius = sqrt(u * (1 - u)) * (1 - u) * length / a * 0.28
    local y = cy + (u * u * 0.07 * sin(t + 4 * u) - 0.05 * u) * length / a
    if u <= 0.86 then line(p, cx + j, y - radius, cx + j, y + radius, ink) end
    if u < 0.31 then dot(p, cx + j, y + radius, 0x114465) end
    if u > 0.33 and u < 0.52 then
      local k = (u - 0.33) / 0.19
      line(p, cx + j, y + (0.075 + k * 0.12) * length / a, cx + j, y + 0.192 * k * length / a, ink)
    elseif u > 0.86 then
      local k = (u - 0.86) / 0.14
      local height = (1 - k) * length / a * 0.05
      for side = -1, 1, 2 do
        local fin = y + side * k * length / a * 0.125
        line(p, cx + j, fin - height, cx + j, fin + height, ink)
      end
    end
  end
end

local function submarine(p, x, y, r)
  local a = p.a
  local nose, stern = x + round(r * a * 1.75), x - round(r * a * 1.8)
  local top = y - r
  line(p, x, top, x, top - r * 1.15, 0xf48838)
  line(p, x, top - r * 1.15, x + a * 0.46 * r, top - r * 1.15, 0xffec82)
  dot(p, x + a * 0.46 * r, top - r * 1.15, 0xff5157)
  for j = 0, floor(r * 0.62) do
    line(p, x - r * a * 0.6, top - j, x + r * a * 0.45, top - j, j == 1 and 0x463c3e or 0xda681b)
  end
  line(p, stern, y - r, stern + r * a, y, 0xf58923)
  line(p, stern, y + r, stern + r * a, y, 0xa44720)
  line(p, stern - 1, y, x, y, 0xb24a24)
  line(p, stern - 2, y - r * 0.62, stern - 2, y + r * 0.62, 0x558899)
  for j = -r, r do
    local chord = round(a * (0.6 * r + sqrt(r * r - j * j) * 1.15))
    line(p, x - chord, y + j, x + chord, y + j, ramp(HULL, 0.5 + 0.5 * j / r))
  end
  local count = r * a >= 2 and 1 or 0
  for id = -count, count do
    local cx = x + round(r * a * id)
    local rr = max(1, round(r * 0.38))
    for j = -rr, rr do
      local chord = round(a * sqrt((rr + 0.15) ^ 2 - j * j))
      line(p, cx - chord, y + j, cx + chord, y + j, 0x271f35)
    end
    dot(p, cx, y, 0x8ceded)
    if rr > 1 then
      dot(p, cx + 1, y, 0x1590ac)
      dot(p, cx, y - 1, 0xfffbd2)
    end
  end
  dot(p, nose, y, 0xfff9b8)
  light(p, nose + 1, y, r * a * 1.5, r * 1.25, 0xfff4bf, 0.55)
end

local function jelly(p, x, y, r, t, power, color)
  local a = p.a
  local bell = r * (0.86 + 0.1 * sin(t * 2) + power * 0.18)
  local shine = mix(color, 0xe1fffa, power * 0.45)
  light(p, x, y, 2.4 * a * r, r * 2.8, color, 0.27 + 0.24 * power)
  for j = -2, 2 do
    local length = bell * (2.3 + 0.65 * sin(j * 21 + 0.4))
    for i = 1, floor(length) do
      local q = i / length
      local drift = sin(i * 0.5 - t * 2 + j * 0.7) * (q * 0.22 + 0.08) - q * 0.3
      local tx = x + bell * a * (j * 0.34 + drift)
      dot(p, tx, y + i, mix(shine, 0x172047, 0.18 + q * 0.8))
    end
  end
  for j = -floor(bell * a), floor(bell * a) do
    local u = j / (bell * a)
    local height = bell * sqrt(1 - u * u)
    local endY = y + cos(9 * u) * r * 0.105
    line(p, x + j, y - height, x + j, endY, mix(0x38388c, shine, 0.34 + 0.28 * cos(10 * u)))
    dot(p, x + j, y - height, mix(shine, 0xffffff, 0.6))
    dot(p, x + j, endY, shine)
  end
end

function scenes.abyss(c, s)
  local p, w, h, a, t = buffer(c, s)
  local depth = clamp((s.app.context or 0) / max(1, s.app.limit or 1))
  local r = max(2, round(min(h * 0.071, w / a * 0.053)))
  local sx = round(w * (0.24 + sin(t * 0.45) * 0.025))
  local sy = round(h * (0.54 + sin(t * 0.59) * 0.044))
  local lamp = sx + round(r * a * 1.75)
  local slope = 0.17 * sin(t * 0.56)
  local state = s.state
  local beam = mix(mix(0xc8fff5, 0x54ffc3, s.success), 0xff6c84, s.error)
  local power = 0.51 + s.heat * 0.33 + s.pulse * 0.16
  if state.calls and state.calls ~= s.calls then state.echo = t end
  state.calls = s.calls
  local age = state.echo and t - state.echo or 3
  local ping = age >= 0 and age < 2
  for y = 0, h - 1 do
    local v = y / h
    local base = ramp(WATER, v + 0.25 * depth)
    local intensity = (1 - v) ^ 3 * (0.67 - depth * 0.58)
    for x = 0, w - 1 do
      local u = (x / w - 0.3) / (1 + v)
      local rays = (0.5 + 0.24 * sin(u * 53 - t * 0.26) + 0.26 * sin(u * 29 + sin(t * 0.5))) ^ 3
      local color = mix(base, 0x6cfff8, intensity * rays)
      local dx, dy = (x - lamp) / a, y - sy
      if dx > 0 then
        local cone = 1 - abs(dy - slope * dx) / (r * 0.45 + dx * 0.29)
        if cone > 0 then
          color = mix(color, beam, sqrt(cone) * (1 - (x - lamp) / w) ^ 3 * power)
        end
      end
      if ping then
        local ring = abs(sqrt(dx * dx + dy * dy) - w / a * age * 0.48)
        if ring < 1.3 then color = mix(color, 0x5bffe6, (1 - ring / 1.3) * (1 - age * 0.5)) end
      end
      p[y * w + x] = color
    end
  end
  whale(p, t)
  -- Two ridges of basalt with small colonies of branching coral.
  for x = 0, w - 1 do
    local u = x / w
    local y = h * (0.91 - 1.23 * (u - 0.5) ^ 2 + 0.045 * sin(29 * u)) + 2 * hash(x, 8)
    line(p, x, y, x, h - 1, 0x091631)
    local ledge = h * (0.98 - 0.86 * (u - 0.5) ^ 2 + 0.037 * sin(19 * u + 5)) - 2 * hash(x, 2)
    if hash(x, 3) < 0.12 then
      local len = (0.05 + hash(x, 28) * 0.1) * h
      local tint = mix(0x48328c, 0xb83d9c, hash(x, 19))
      line(p, x, ledge, x, ledge - len, tint)
      for j = 1, 3 do
        local tip = x + (-1) ^ j * len * a * 0.28
        line(p, x, ledge - len * (j - 1) / 4, tip, ledge - len * j / 4, tint)
        dot(p, tip, ledge - len * j / 4, mix(tint, 0xff91bb, s.bands[j + 3]))
      end
    end
    line(p, x, ledge, x, h - 1, 0x04071c)
  end
  submarine(p, sx, sy, r)
  jelly(p, w * (0.90 + 0.02 * cos(t * 0.45)), h * (0.26 + 0.045 * sin(t * 0.56)), r * 0.86, t + 1, s.bands[4], 0xff70ca)
  jelly(p, w * (0.72 + 0.03 * sin(t * 0.4)), h * (0.43 + 0.04 * cos(t * 0.51)), r * 1.45, t, s.bands[1], 0x46f9ff)
  jelly(p, w * (0.59 + 0.05 * sin(t * 0.31)), h * (0.67 + 0.05 * cos(t * 0.68)), r * 0.73, t + 3, s.bands[7], 0xb9a8ff)
  c:pixels(p)
  for i = 1, floor(w * h / 78) do
    local x = (hash(i, 3) * w - t * (0.62 + hash(i, 4))) % w
    local y = (hash(i, 9) * h - t * 0.77) % h
    local index = round(y * 0.5) * 2 * w + round(x)
    -- A dot consumes both half cells. Keep it away from sharp silhouettes.
    local top, low = p[index], p[index + w]
    if y < 0.8 * h and x < w - 1 and low and abs(top - low) < 0x050000
        and abs(floor(top / 256) % 256 - floor(low / 256) % 256) < 12 then
      c:over(x, y * 0.5, 46, mix(0x2f6583, 0x90e7f4, hash(i, 10)))
    end
  end
  state.wake = (state.wake or 0) + s.dt * 0.001 * (0.17 + 0.4 * s.heat)
  for i = 1, 8 do
    local q = (state.wake + hash(i, 8)) % 1
    local x = sx - 2.3 * a * r - w * q * 0.23 + sin(i + 6 * q)
    c:over(x, (sy - q * q * h * 0.29) / 2, i % 3 == 0 and 111 or 46, mix(0xb0eef9, 0x275378, q))
  end
end
