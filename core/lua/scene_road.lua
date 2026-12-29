-- SPDX-License-Identifier: Apache-2.0
-- Scenes seen through glass. Two scanlines in each cell let a shallow horizon
-- move by half a row. Stars, rain, streetlights and steam stay full glyphs.
local scenes = zarya.share.scenes or {}
zarya.share.scenes = scenes
local ffi = require "ffi"
local mix, ramp, clamp, hash = zarya.mix, zarya.ramp, zarya.clamp, zarya.hash
local min, max, floor, abs, sin, cos = math.min, math.max, math.floor, math.abs, math.sin, math.cos
local function round(n) return floor(n + 0.5) end
local function surface(c, state)
  local w, h = c.w, c.h * 2
  if w ~= state.w or h ~= state.h then
    state.w, state.h = w, h
    state.pixels = ffi.new("uint32_t[?]", w * h)
  end
  return state.pixels, w, h
end
local function rect(p, w, h, x, y, width, height, color)
  for row = max(0, y), min(h, y + height) - 1 do
    for col = max(0, x), min(w, x + width) - 1 do p[row * w + col] = color end
  end
end
local function sprite(p, w, h, grid, colors, left, top, scale)
  for y, row in ipairs(grid) do
    for x = 1, #row do
      local color = colors[row:sub(x, x)]
      if color then rect(p, w, h, left + (x - 1) * scale, top + (y - 1) * scale, scale, scale, color) end
    end
  end
end
local function tri(x) return abs((x % 1) * 2 - 1) end
local function lamp_color(color, s)
  return mix(mix(color, 0x68ffd4, s.success), 0xff324f, s.error)
end

-- Highway -----------------------------------------------------------------
local SKY = { 0x0e0b31, 0x341362, 0x782575, 0xf1437b, 0xff9256 }
local SUN = { 0xfff390, 0xffb243, 0xff6e47, 0xff2183 }
local CAR = {
  "        mmmmmmmmm        ",
  "      mpwwwwwwwwwpm      ",
  "     mpgggggggggggpm     ",
  "  m mpgggggggggggggpm m  ",
  " mmmmmmmmmmmmmmmmmmmmmmm ",
  "mpvvvvvvvvvvvvvvvvvvvvvpm",
  "prooroorbgggggggbrooroorp",
  "prrrrrrrbwwwwwwwbrrrrrrrp",
  "bbbbvvvbbbcccccbbbvvvbbbb",
  " bbbdddddddddddddddddbbb ",
  " bbb                 bbb ",
}
local CAR_PALETTE = { m = 0xff52ae, p = 0x9c2298, w = 0x7867cf, g = 0x211d51, v = 0x482063,
  r = 0xff204e, o = 0xffde89, b = 0x0c0623, c = 0x68efff, d = 0x20113f }
local MINI = { "  mmmmm  ", " mvvvvvm ", "mmpppppmm", "robbcbbor", " b     b " }
local function road_center(w, depth, turn)
  return w * (0.5 + 0.055 * (1 - depth) * sin(turn + depth * 2.5))
end
local function sunset(p, w, h, horizon, s, distance)
  local cx = (w - 1) * 0.5
  local ry = min(h * 0.224, 0.63 * w / s.aspect)
  local rx, cy = ry * s.aspect * 0.5, horizon - ry * 1.11
  local bass = s.bands[1]
  for y = 0, horizon - 1 do
    local sky = ramp(SKY, y / horizon)
    local dy = (y - cy) / ry
    local spacing = max(2, round(ry * 0.235))
    local height = y - round(cy - ry * 0.26)
    local stripe = height >= 0 and height % spacing < max(1, round(height * 0.11))
    local sun = ramp(SUN, (dy + 1) * 0.5)
    for x = 0, w - 1 do
      local d = ((x - cx) / rx) ^ 2 + dy * dy
      local glow = (0.4 + 0.27 * bass) / (1 + 1.6 * abs(d - 1))
      local color = mix(sky, 0xff6553, glow)
      if d < 1 then color = stripe and mix(color, 0x511257, 0.56) or sun end
      p[y * w + x] = color
    end
  end
  for x = 0, w - 1 do
    local a = abs(x / w - 0.5) * 2
    local u = x / w + distance * 0.001
    local range = 0.16 + a * 0.96
    local y0 = floor(horizon * (1 - range * (0.14 + 0.37 * tri(u * 3.1 + 0.2) + 0.13 * tri(u * 9))))
    local y1 = floor(horizon * (1 - range * (0.03 + 0.27 * tri(u * 3.9 + 0.69) + 0.11 * tri(u * 12))))
    for y = y0, horizon - 1 do p[y * w + x] = y == y0 and 0xf265ac or 0x61216e end
    for y = y1, horizon - 1 do p[y * w + x] = y == y1 and 0xa23eac or 0x31135a end
    -- A line of jagged towers with a few lit windows.
    local xx = x + floor(distance * 0.2)
    local block = floor(xx / 3)
    local roof = horizon - floor(horizon * (0.04 + (0.07 + 0.27 * a) * hash(block, 8)))
    for y = roof, horizon - 1 do
      local lit = xx % 3 ~= 0 and y > roof and hash(xx, y) > 0.8
      p[y * w + x] = lit and (block % 2 == 1 and 0xff4da1 or 0x7180ec) or 0x1a103f
    end
  end
end
local function highway(p, w, h, horizon, distance, s)
  local turn, bass = distance * 0.12, s.bands[1]
  local neon = mix(0xaf258e, 0xff74d7, bass + 0.32 * s.pulse)
  local depth = h - horizon
  for y = horizon, h - 1 do
    local q = (y - horizon + 1) / depth
    local center, half = road_center(w, q, turn), w * q * 0.58
    local z = 1.8 / (q + 0.04) + distance
    local cross = (z % 1) < min(0.26, 1.25 / (depth * q * q))
    local road = mix(0x471851, 0x0e0b23, q ^ 0.4)
    for x = 0, w - 1 do
      local k = abs(x - center) / half
      local edge = abs(k - 1) * half
      local cyan = x > center and 0x26d9ff or 0xff37a0
      local color
      if edge < 0.7 + 0.55 * q then
        color = cyan
      elseif k > 1 then
        local span = max(1, half * 0.51)
        local line = clamp(1.6 - abs(round(k / 0.51) - k / 0.51) * span) * clamp(q * 4)
        color = mix(0x180937, neon, cross and 0.62 or line * 0.56)
      else
        color = mix(road, cyan, (0.34 + 0.2 * bass) * k ^ 7)
        if abs(k - 0.34) * half < 0.4 + 0.6 * q and z % 1.65 < 0.89 then color = 0xf9acd2 end
        if k > 0.87 and k < 0.92 and cross then color = 0xffdbf0 end
      end
      p[y * w + x] = color
    end
  end
  -- Each pair of lights advances in world space before projecting to pixels.
  for i = w > 56 and 5 or 3, 0, -1 do
    local q = 1 / (1 + i * 0.92 - (distance * 0.5 % 0.92))
    local center, y = road_center(w, q, turn), horizon + round(q * depth)
    for side = -1, 1, 2 do
      local x, height = round(center + side * w * q * 0.71), round(h * 0.67 * q)
      local lamp = lamp_color(mix(side == 1 and 0x86f8ff or 0xff84d0, 0xfff5db, 0.55 * s.pulse), s)
      rect(p, w, h, x, y - height, 1, height, 0x10082b)
      rect(p, w, h, x, y - height, 1, round(height * 0.25), mix(0x301a6b, lamp, 0.65))
      rect(p, w, h, x - (side > 0 and round(w * q * 0.09) or 0), y - height, round(w * q * 0.09) + 1, 1, lamp)
    end
  end
  if s.phase == "fold" then
    -- Bright hoops recede into the tunnel while the context folds.
    for y = 0, horizon - 1 do
      for x = 0, w - 1 do
        local d = ((x / w - 0.5) * 1.7) ^ 2 + (y / horizon - 1) ^ 2
        if d > 0.014 then
          p[y * w + x] = (1.6 / d ^ 0.5 + distance) % 1 < 0.1 and neon or 0x110a2b
        end
      end
    end
  end
  for n = 1, (h < 22 and 0 or w > 45 and 2 or 1) do
    local q = 0.18 + 0.18 * ((n * 0.42 + distance * 0.036) % 1)
    local x = round(road_center(w, q, turn) + (n == 1 and 1 or -1) * q * w * 0.36)
    local y = horizon + round(q * depth)
    local wide = max(1, round(w * 0.1 * q))
    rect(p, w, h, x - wide + 1, y - 2, 2 * wide - 1, 1, 0x9e41bb)
    rect(p, w, h, x - wide, y - 1, wide * 2 + 1, 2, 0x100c31)
    rect(p, w, h, x - wide, y - 1, wide * 2 + 1, 1, 0x712157)
    for sign = -1, 1, 2 do rect(p, w, h, x + sign * wide, y - 1, 1, 1, 0xffda92) end
  end
  if w >= 54 and h >= 40 then
    local scale = max(1, floor(min(w / 73, h / 53)))
    local left, top = round(w * 0.5 - 12.5 * scale + sin(turn) * w * 0.035), h - 13 * scale
    local brake = clamp(1 - s.state.speed) * (0.29 + 0.06 * sin(s.t * 0.004))
    for y = top + 8 * scale, h - 1 do
      for x = max(0, left), min(w - 1, left + 25 * scale) do
        local a = ((x - left) / scale - 12.5) / 8
        local glow = clamp(1 - abs(abs(a) - 1)) * (0.25 + 0.27 * bass + hash(x, y) * 0.27 + brake)
        p[y * w + x] = mix(p[y * w + x], 0xe42374, glow)
      end
    end
    sprite(p, w, h, CAR, CAR_PALETTE, left, top, scale)
  else
    sprite(p, w, h, MINI, CAR_PALETTE, round(w / 2) - 4, h - 6, 1)
  end
end
scenes.highway = function(c, s)
  local st = s.state
  local p, w, h = surface(c, st)
  local horizon = floor(0.57 * h)
  -- Coast into a tool call, brake for user input. The final reported TPS
  -- may still be on screen after a turn, so drive from live activity only.
  local target = s.phase == "hold" and 0 or s.phase == "tool" and 0.12 or 0.7 + 3.6 * s.heat
  st.speed = target + ((st.speed or target) - target) * math.exp(-s.dt / (target < 0.5 and 190 or 420))
  st.drive = (st.drive or 0) + s.dt * 0.001 * st.speed
  sunset(p, w, h, horizon, s, st.drive)
  highway(p, w, h, horizon, st.drive, s)
  c:pixels(p)
  if s.phase ~= "fold" then
    for i = 0, floor(w * h / 175) do
      local x, y = hash(i, 8) * (w - 1), hash(i, 17) * h * 0.13
      if abs(x - w * 0.5) > min(0.33 * w, h * 0.12 * s.aspect) then
        c:over(x, y, hash(i, 2) > 0.8 and 43 or 46, mix(0x75458a, 0xffdeed, 0.6 + 0.4 * sin(i + s.t * 0.0018)))
      end
    end
  end
end

-- Train -------------------------------------------------------------------
local CUP = {
  "   eeeeeeeee   ",
  "  eyyoooooyye  ",
  "  hrrrrrrrrrh  ",
  "  cchhhhhhhccee",
  "  cwwwwwwwccv h",
  "  cwwBwBwwbcv e",
  "  cwwBBBwwbcv e",
  "  cwwwBwwbbcee ",
  "   cccchcccv   ",
  " ekvvvvvvvvkke ",
  "  eccchhhcccv  ",
}
local CERAMIC = { h = 0xffce8a, e = 0xffefbd, r = 0x72231c, o = 0x9c401b, y = 0xff913c,
  c = 0xd39366, v = 0x7f4841, w = 0xffe1a2, b = 0x936e6a, B = 0x44486d, k = 0x3d2330 }
local SMALL_CUP = { " eyyye  ", "hrrrrrhe", "cwwwwc e", "cwBBwcee", " cccc   ", "eeeeee  " }
local WOOD = { 0x482329, 0xb35832, 0x8b3e2a, 0x371b26, 0x1b1121 }
local function pine(p, w, h, x, base, size, color)
  rect(p, w, h, x, base - size, 1, size, color)
  for j = 1, 3 do
    local top, height = base - size + floor(size * (j - 1) * 0.21), floor(size * 0.41)
    for y = 1, height do
      local wide = floor(y * (0.31 + j * 0.09))
      rect(p, w, h, x - wide, top + y, wide * 2 + 1, 1, color)
    end
  end
end
local function country(p, w, h, s, st)
  local daylight, d = st.daylight, st.travel
  local sky, horizon = mix(0x121831, 0x385d83, daylight), mix(0x796391, 0xffc690, daylight)
  local ridge, hills = mix(0x38355e, 0x686d92, daylight), mix(0x212844, 0x344f70, daylight)
  local forest, black = mix(0x131a34, 0x1e3551, daylight), 0x0b1324
  local water = mix(0x37426d, 0x7295b1, daylight)
  local bank, sill = floor(h * 0.51), floor(h * 0.84)
  local cx, cy = round(w * 0.34), round(h * 0.207)
  local r = min(h * 0.092, w * 0.23 / s.aspect)
  local sun = mix(0xebeeff, 0xffe4aa, daylight)
  for y = 0, bank - 1 do
    local color = mix(sky, horizon, y / bank)
    for x = 0, w - 1 do
      local dx, dy = (x - cx) * 2 / (s.aspect * r), (y - cy) / r
      local dist = dx * dx + dy * dy
      local cloud = sin(y * 2.4 + sin(x * 0.07 + d * 0.004)) + sin(y * 1.1 + x * 0.03)
      local glow = mix(color, sun, 0.7 / (1 + dist * 0.48))
      p[y * w + x] = mix(dist < 1 and sun or glow, ridge, 0.22 * clamp(cloud * 0.83))
    end
  end
  for y = bank, sill - 1 do
    local color = mix(water, forest, (y - bank) / (sill - bank))
    for x = 0, w - 1 do
      local flicker = hash(floor(x * 0.36 + sin(y * 6 + s.t * 0.0016)), y)
      local beam = clamp(1 - abs(x - cx) / (r * 1.5 + (y - bank) * 0.45))
      p[y * w + x] = mix(color, sun, flicker * (0.12 + 0.51 * beam))
    end
  end
  -- The far ridge, opposite shore and lakeside cabins move at different rates.
  for x = 0, w - 1 do
    local a = x / w + d * 0.00024
    local b = x / w + d * 0.00047
    local y0 = round(h * (0.34 - 0.09 * tri(a * 2.24) - 0.035 * tri(a * 4.9) + 0.045 * sin(a * 13 - 2.7)))
    local y1 = round(h * (0.415 + 0.041 * sin(b * 8.2) - 0.071 * tri(b * 2.9 + 0.22)))
    rect(p, w, h, x, y0, 1, bank - y0, ridge)
    if y0 < h * 0.245 then rect(p, w, h, x, y0, 1, 1 + floor(hash(x, 1) * 2), mix(horizon, ridge, 0.57)) end
    rect(p, w, h, x, y1, 1, bank - y1, hills)
    local xx = x + floor(d * 0.09)
    local shore = round(h * (0.447 + 0.012 * sin(xx * 0.15) + hash(xx, 3) * 0.034))
    rect(p, w, h, x, shore, 1, bank - shore + 1, forest)
  end
  local spacing = max(21, floor(w * 0.45))
  local lamp = lamp_color(mix(0xf49c43, 0xfff5b7, 0.65 * s.bands[4] + 0.6 * s.pulse), s)
  for n = 0, 2 + floor(w / spacing) do
    local id = floor(d * 0.12 / spacing) + n
    local left = n * spacing - floor(d * 0.12 % spacing) - 7
    for j = 1, 3 do
      local x, size = left + j * 7, 2 + floor(hash(id, j) * 3)
      rect(p, w, h, x, bank - size, 5, size, hills)
      rect(p, w, h, x - 1, bank - size - 1, 7, 1, forest)
      rect(p, w, h, x + 1, bank - size - 2, 3, 1, forest)
      rect(p, w, h, x + 1, bank - 2, 1, 1, lamp)
      rect(p, w, h, x + 3, bank - 2, 1, 1, lamp)
      for y = bank + 1, bank + floor(h * 0.1) do
        if hash(y, id + j) > 0.39 then
          rect(p, w, h, x + 1 + round(sin(s.t * 0.002 + y * 13)), y, 2, 1, mix(water, lamp, 0.47))
        end
      end
    end
  end
  for x = 0, w - 1 do
    local edge = round(h * (0.75 + 0.04 * sin((x + d * 0.4) * 0.08)))
    rect(p, w, h, x, edge, 1, sill - edge, forest)
  end
  for n = -1, floor(w / 6) + 2 do
    local id = floor(d * 0.4 / 6) + n
    local x = 6 * n - floor(d * 0.4 % 6)
    local size = round(h * (0.12 + 0.38 * hash(id, 17) ^ 2))
    pine(p, w, h, x, sill, size, black)
  end
  -- Catenary and dark poles pass closest to the glass.
  local gap, wire = max(50, round(w * 0.97)), max(2, round(h * 0.055))
  for n = -1, 2 do
    local pole = n * gap - floor(d % gap) + round(w * 0.84)
    rect(p, w, h, pole, 0, 2, sill, black)
    rect(p, w, h, pole - 3, wire + 1, 8, 1, black)
    for x = 0, gap - 1 do
      local y = wire + round(h * 0.038 * sin(x * math.pi / gap))
      rect(p, w, h, pole + x, y, 1, 1, forest)
    end
  end
end

local function platform(p, w, h, offset, s)
  local roof, foot = floor(h * 0.36), floor(h * 0.8)
  local x, width = round(w * offset), round(w * 0.72)
  rect(p, w, h, x, foot, width, h - foot, 0x1b1a2c)
  rect(p, w, h, x, foot, width, 1, 0xd59157)
  rect(p, w, h, x, roof - 2, width, 2, 0x141329)
  rect(p, w, h, x, roof, width, 1, lamp_color(0xf69747, s))
  for i = x + 3, x + width - 5, 14 do
    rect(p, w, h, i, roof, 2, foot - roof, 0x1e1b2b)
    rect(p, w, h, i + 4, roof, 1, 2, 0x392036)
    rect(p, w, h, i + 3, roof + 2, 3, 1, 0xff9f44)
    rect(p, w, h, i + 4, roof + 3, 1, 1, 0xffeaa3)
  end
end

-- An express on the adjacent track, seen for just a few seconds each minute.
local function express(p, w, h, t)
  local step = max(26, round(w * 0.66))
  local top, height = floor(h * 0.37), floor(h * 0.46)
  for n = 0, 5 do
    local x = w - round(t * w * 1.6) + n * step
    if x < w and x + step > 0 then
      rect(p, w, h, x, top, step - 1, height, 0x18273d)
      rect(p, w, h, x, top + 1, step - 1, 1, 0x7795a7)
      rect(p, w, h, x, top + height - 3, step - 1, 2, 0x9f3733)
      for j = 0, floor((step - 9) / 8) do
        local y = top + floor(height * 0.24)
        local color = hash(n, j) > 0.17 and 0xf8ba71 or 0x304560
        rect(p, w, h, x + j * 8 + 3, y, 6, floor(height * 0.34), color)
        rect(p, w, h, x + j * 8 + 5, y, 1, floor(height * 0.34), 0x51404a)
      end
    end
  end
end

local function carriage(p, w, h)
  local sill, ledge = floor(h * 0.84), floor(h * 0.89)
  local scale = max(1, floor(min(h / 47, w / 70)))
  local left = round(w * 0.73 - 7.5 * scale)
  for x = 0, w - 1 do
    local corner = min(x, w - 1 - x)
    local trim = 2 + max(0, 4 - corner)
    rect(p, w, h, x, 0, 1, trim, 0x261525)
    rect(p, w, h, x, trim - 1, 1, 1, 0x673032)
    rect(p, w, h, x, sill - (trim - 2), 1, trim, 0x201420)
    for y = sill, h - 1 do
      local a = (y - sill) / (h - sill)
      local color = ramp(WOOD, a)
      local warmth = clamp(1 - abs(x / w - 0.75) * 1.85)
      local grain = hash(y, floor((x + y * 5) / 14))
      p[y * w + x] = mix(color, 0xffac58, warmth * (0.1 + grain * 0.19))
    end
  end
  for side = 0, 1 do
    local x, step = (w - 1) * side, 1 - 2 * side
    rect(p, w, h, x, 0, 1, h, 0x461f2c)
    rect(p, w, h, x + step, 1, 1, sill, 0x8e4433)
    rect(p, w, h, x + 2 * step, 2, 1, sill - 2, 0x211223)
  end
  if h >= 32 then
    local top = ledge - 8 * scale
    rect(p, w, h, left - 2, top + 10 * scale, 16 * scale, 1, 0x58252a)
    sprite(p, w, h, CUP, CERAMIC, left, top, scale)
    return left + 7 * scale, top
  end
  sprite(p, w, h, SMALL_CUP, CERAMIC, left + 3, ledge - 5, 1)
  return left + 6, ledge - 5
end

scenes.train = function(c, s)
  local st = s.state
  local p, w, h = surface(c, st)
  if not st.clock or s.t - st.clock > 60000 then
    local date = os.date("*t")
    st.daylight = clamp(0.1 - 1.35 * cos((date.hour + date.min / 60) * math.pi / 12))
    st.clock = s.t
  end
  -- Dwell during execution, not after each result. Quick tools are small
  -- stations we pass without stopping. Rain and steam have their own clock.
  local waiting = s.phase == "tool" or s.phase == "hold" or s.phase == "done"
  if waiting and not st.stop then st.stop = 0 end
  local age = st.stop
  if age then
    if waiting and age <= 1 then age = min(1, age + s.dt / 850)
    else age = age + s.dt / 620 end
    if age >= 2 then age = nil end
    st.stop = age
  end
  local target = waiting and 0 or 10 + s.heat * 25
  st.speed = target + ((st.speed or target) - target) * math.exp(-s.dt / (waiting and 180 or 410))
  st.travel = (st.travel or 0) + st.speed * s.dt * 0.001
  country(p, w, h, s, st)
  if age then
    platform(p, w, h, 0.09 + (1 - age) * abs(1 - age), s)
  else
    local oncoming = s.t * 0.001 % 47 - 19
    if oncoming >= 0 and oncoming <= 4 then express(p, w, h, oncoming) end
  end
  local cx, top = carriage(p, w, h)
  c:pixels(p)
  -- Slow rivulets on the carriage window, bright at their bottom edge.
  for i = 0, floor(w * h / 128) do
    local progress = (hash(i, 8) + s.t * (0.000021 + 0.00013 * hash(i, 33))) % 1
    local x = 4 + hash(i, 9) * (w - 9) + 0.41 * sin(13 * progress + i)
    local y = 1 + progress * (h * 0.388 - 1)
    if abs(x - cx) > 8 or y < top / 2 - 1 then
      local bright = 0.73 * sin(progress * math.pi)
      local color = mix(0x4e617f, 0xd6eeff, bright)
      c:over(x, y, i % 5 == 0 and 47 or i % 3 == 0 and 44 or 46, color)
      if i % 4 == 0 and y > 2.6 then c:over(x, y - 1, 39, color) end
    end
  end
  for i = 0, (h >= 32 and 2 or 0) do
    local a = (s.t * 0.00052 + i * 0.3) % 1
    local x = cx - 1 + sin(a * 6 + i) * 1.8
    c:over(x, top / 2 - 1 - a * min(4, h * 0.09), i % 2 == 0 and 41 or 40, mix(0xffedc4, 0x808299, a))
  end
end
