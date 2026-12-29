-- SPDX-License-Identifier: Apache-2.0
-- Two views of the machine: a city built by the agent, and a small demo reel.
local scenes = zarya.share.scenes or {}
zarya.share.scenes = scenes
local floor, ceil, abs, min, max = math.floor, math.ceil, math.abs, math.min, math.max
local sin, cos, sqrt, pi, atan2 = math.sin, math.cos, math.sqrt, math.pi, math.atan2
local mix, ramp, clamp, hash = zarya.mix, zarya.ramp, zarya.clamp, zarya.hash

-- City. Project the streets and buildings onto a grid of half-height blocks.
local sky = { 0x0d1032, 0x382966, 0xb14b87, 0xff9a65 }
local neon = { 0x70fff0, 0xff727e, 0x66bdff, 0xffc258, 0xb996ff, 0xfb71cd }
local function skyline(p, w, horizon, aspect, t, bass)
  local mx, my = floor(w * 0.74), floor(horizon * 0.46)
  local radius = max(2, (floor(min(w * 0.115 / aspect, horizon * 0.34)) + 0.4) * aspect)
  for y = 0, horizon - 1 do
    local row, color = y * w, ramp(sky, y / horizon)
    local dy = (y - my) * aspect / radius
    local thin = y > my and (y - my) % 4 == 0
    for x = 0, w - 1 do
      local dx = (x - mx) / radius
      local d = dx * dx + dy * dy
      local halo = (0.24 + bass * 0.14) / (1 + d)
      p[row + x] = d < 1 and not thin and mix(0xfff7cd, 0xff8368, dy * 0.62 + 0.38)
        or mix(color, 0xff7c75, halo)
    end
  end
  -- Two layers of silhouette punctuated by distant lights.
  for layer = 1, 2 do
    local x = 0
    while x < w do
      local seed = hash(x, layer)
      local size = floor(seed * layer * 2) + 2
      local up = floor((0.06 + hash(x, layer + 9) * 0.36) * horizon / layer)
      local wall = layer == 1 and 0x58346e or 0x27204f
      for i = 0, min(w - x - 1, size - 1) do
        for j = 1, up do
          local on = i < size - 1 and hash(x + i, j) > 0.86
          p[(horizon - j) * w + x + i] = on and 0xd57998 or wall
        end
      end
      if up > 4 then
        p[(horizon - up - 1) * w + x] = wall
        if sin(t * 2 + seed * 16) > 0 then p[(horizon - up - 2) * w + x] = 0xff7296 end
      end
      x = x + size
    end
  end
end

local function streets(p, w, h, origin, u, v, t, beat)
  for y = origin, h - 1 do
    local b = (y - origin) / v
    for x = 0, w - 1 do
      local a = (x - floor(w / 2)) / u
      local i, j = (a + b) * 0.5, (b - a) * 0.5
      local di, dj = abs(i % 1 - 0.5), abs(j % 1 - 0.5)
      local road = min(di, dj)
      local level, color
      if di < dj then
        level, color = (j + t * 0.86 + floor(i) * 0.2) % 1.65, 0xff789b
      else
        level, color = (i - t * 0.72 + floor(j) * 0.25) % 1.8, 0x75ffff
      end
      p[y * w + x] = road < 0.08 and mix(0x271b47, color, clamp(1 - level * 2.6) * (0.86 + beat * 0.14))
        or road <= 0.12 and 0x100e2a or road < 0.2 and 0x383876 or 0x1d1a41
    end
  end
end

-- Reserve lots near one another for files from the same directory. The
-- procedural lower storeys keep empty districts alive on a fresh project.
local function lots(w, h, u, v, origin, buildings)
  local places, capacity = {}, 0
  for row = 0, floor((h - origin) / v) + 1 do
    for col = -(floor(w / (2 * u)) + 2), floor(w / (2 * u)) + 2 do
      local x = floor(w / 2) + (col * 2 + row % 2) * u
      if x + u > 0 and x - u < w then
        local y = origin + row * v
        local visible = x >= 1 and x < w - 1 and y < h + v
        places[#places + 1] = { x = x, y = y, key = row * 179 + col, visible = visible }
        if visible then capacity = capacity + 1 end
      end
    end
  end
  -- In a small viewport prefer recently touched files, but keep surviving
  -- lots in project order so a read alone cannot reshuffle the skyline.
  local order = {}
  for i = 1, #buildings do order[i] = i end
  if #order > capacity then
    table.sort(order, function(a, b)
      local x, y = buildings[a].at, buildings[b].at
      return x > y or x == y and a > b
    end)
    for i = #order, capacity + 1, -1 do order[i] = nil end
    table.sort(order)
  end
  for _, i in ipairs(order) do
    local b = buildings[i]
    local cx = (0.17 + 0.66 * hash(b.district, 2)) * w
    local cy = origin + (h - origin) * (0.2 + 0.62 * hash(b.district, 3))
    local best, cost
    for j, place in ipairs(places) do
      if place.visible and not place.file then
        local d = ((place.x - cx) / u) ^ 2 + ((place.y - cy) / v) ^ 2 + hash(j, b.id)
        if not cost or d < cost then best, cost = place, d end
      end
    end
    if not best then break end
    best.file = b
  end
  return places
end

local function tower(p, w, h, u, v, lot, s, t)
  local x, y, file = lot.x, lot.y, lot.file
  local seed = file and floor(file.id) or lot.key
  local style = hash(seed, 17)
  if not file and style < 0.18 then return end
  local group = file and floor(file.district) or lot.key
  local age = file and max(0, s.app.now - file.at) or 10000
  local recent = clamp(1 - age / 2700)
  local rise = file and min(0.25, sqrt(file.writes) * 0.07) or 0
  local height = floor(h * (0.035 + style ^ 2 * 0.32 + rise) * (1.24 - y / h * 0.56))
  if file then height = max(4, height) end
  local width = max(2, floor(u * (0.56 + hash(seed, 7) * 0.2)))
  local top = max(v + 2, y - height)
  local accent = neon[1 + group % #neon]
  local color = file and file.failed and 0xff2445 or mix(accent, 0xfffee9, recent * 0.75)
  local energy = s.bands[1 + seed % 8]
  local active = recent * 0.45 + energy * 0.12 + s.heat * 0.11
  local windows = 0.22 + active + (file and min(0.22, file.reads * 0.04) or 0)
  local roof = mix(0x44366e, color, 0.15 + active * 0.45)
  local trim = mix(0x5c437c, color, 0.52 + active + s.pulse * 0.26)
  trim = mix(mix(trim, 0x80ffd0, s.success * 0.78), 0xff4561, s.error * 0.78)
  for d = max(-width, -x), min(width, w - x - 1) do
    local side = d < 0
    local depth = floor((width - abs(d)) * v / u + 0.5)
    local wall = mix(side and 0x130e2c or 0x251e48, color, active * 0.18)
    for py = top - depth, min(h - 1, y + depth) do
      local k = py - top - depth
      local paint = wall
      if k < 0 then
        paint = py == top - depth and trim or roof
      elseif k == 0 then
        paint = style > 0.6 and trim or 0x45336b
      elseif d == 0 or abs(d) == width then
        paint = d == width and style > 0.7 and trim or 0x12122d
      elseif k % 2 == 0 and (abs(d) % 3 ~= 0 or style > 0.84) then
        local light = hash(seed + floor(d / 2), k)
        local on = light < windows or (recent > 0 and abs(py - top - height * (1 - recent)) < 1.5)
        if on then paint = mix(wall, color, (side and 0.49 or 0.82) + recent * 0.4)
        else paint = side and 0x261e42 or 0x393362 end
      end
      p[py * w + x + d] = paint
    end
  end
  if style > 0.64 or file then
    local antenna = min(top, 2 + floor(height * 0.22))
    for i = 0, antenna - 1 do
      local py = top - i
      if py < h then p[py * w + x] = 0x20183a end
    end
    if top - antenna < h then
      local power = max(s.error, recent, clamp(sin(t * 3 + seed) * 3 - 2))
      p[(top - antenna) * w + x] = mix(0x703864, s.error > 0 and 0xff283c or 0xffdec0, power)
    end
  end
end

scenes.city = function(c, s)
  local w, h, t = c.w, 2 * c.h, s.t * 0.001
  local u = max(4, min(floor(w / 6), floor(h * s.aspect * 0.083)))
  local v = max(2, floor(u / s.aspect + 0.5))
  local origin = floor(h * 0.49)
  local state, files = s.state, s.buildings
  if state.w ~= w or state.h ~= h or state.u ~= u or state.v ~= v or state.count ~= #files
    or state.results ~= s.results or state.files ~= files then
    state.lots = lots(w, h, u, v, origin, files)
    state.w, state.h, state.u, state.v = w, h, u, v
    state.count, state.results, state.files = #files, s.results, files
    state.pixels = state.pixels or {}
  end
  local p = state.pixels
  -- Street traffic and the shuttles accelerate together, independently
  -- of the slow skyline clock.
  state.traffic = (state.traffic or 0) + s.dt * 0.001 * (0.44 + s.heat * 1.15)
  skyline(p, w, origin, s.aspect / 2, t, s.bands[1])
  streets(p, w, h, origin, u, v, state.traffic, s.bands[1])
  for _, lot in ipairs(state.lots) do tower(p, w, h, u, v, lot, s, t) end
  c:pixels(p)
  for i = 1, floor(w / 5) do
    local k = hash(i, 37)
    local x, y = floor(k * w), floor(hash(i, 23) * origin * 0.22)
    if abs(k - 0.74) > 0.13 then
      c:over(x, y, i % 6 == 0 and 43 or 46, mix(0x705c96, 0xffebcf, sin(t * 2 + i) * 0.5 + 0.5))
    end
  end
  for i = 1, min(6, 1 + s.crew) do
    local k = (state.traffic * (0.07 + i * 0.022) + i * 0.37) % 1
    local x = (w + 14) * (i % 2 == 1 and k or 1 - k) - 7
    local y = (h * 0.14 + h * 0.07 * (i % 3) + sin(i + t) * 1.5)
    local color = i == 1 and 0xffb577 or 0x62fff7
    c:reveal(x, y, i % 2 == 1 and "..=>>" or "<<=..", 1, 0, color, true)
  end
end

-- Demo. The stars and the tube use physical coordinates. A unit along x
-- spans the same number of pixels as a unit along y, even on tall fonts.
local ink, spark = 0x08071e, 0xffefd6
local levels = zarya.glyphs " .:-=+*x8#%@"
local function palette(...)
  local colors, lut = { ... }, {}
  for i = 0, 127 do
    local hue = ramp(colors, i / 127)
    lut[i] = { mix(ink, hue, 0.4), mix(hue, 0xffffff, 0.28) }
  end
  return lut
end
local chrome = palette(0x161037, 0x5032ac, 0xfe398c, 0xff9028, 0xffed92, 0xeaffff)
local ice = palette(0x0a1038, 0x1239b3, 0x00c1f0, 0x77ffc3, 0xfffcd7)
local candy = palette(0x231052, 0x8130ec, 0xfa4996, 0xff994f, 0xfff2a1, 0x44e0ec, 0x231052)
local function shade(c, x, y, lut, light, hue)
  local i = floor(clamp(light) * (#levels - 1) + 0.5)
  local color = lut[floor(clamp(hue or light) * 127)]
  c:put(x, y, levels[i + 1], color[2], light > 0.75, color[1])
end

-- Sphere tracing an orthographic torus avoids holes on the bright rim at
-- low resolutions. The gradient of the tube gives the lighting normal.
local function donut(c, i, j, x, y, f)
  local depth = 1 - x * x - y * y
  if depth > 0 then
    local u, r = x * f.ca + y * f.sa, y * f.ca - x * f.sa
    local z = sqrt(depth)
    local radius = 0.284 + f.bass * 0.046
    for _ = 1, 17 do
      local v, h = r * f.ct - z * f.st, r * f.st + z * f.ct
      local ring = max(0.00001, sqrt(u * u + v * v))
      local d = sqrt((ring - 0.64) ^ 2 + h * h) - radius
      if d < 0.004 then
        local unit = (1 - 0.64 / ring) / radius
        local a, b = u * unit, v * unit
        local l, nz = b * f.ct + h / radius * f.st, h / radius * f.ct - b * f.st
        local nx, ny = a * f.ca - l * f.sa, l * f.ca + a * f.sa
        local shine = max(0, nz * 0.78 - ny * 0.49 - nx * 0.38)
        local edge = (1 - clamp(nz)) ^ 2
        local stripes = 0.5 + 0.5 * cos(atan2(v, u) * 16 - f.t * 2 + atan2(h, ring - 0.64) * 3)
        local light = 0.18 + edge * 0.56 + stripes * 0.18 + shine * 0.38 + shine ^ 12 * 0.55
        shade(c, i, j, nx + ny * 0.4 < 0 and chrome or ice, light)
        return
      end
      z = z - d
      if z < -1 then break end
    end
  end
  local wave = abs(y - 0.23 * sin(3 * x + f.t * 2) - 0.14 * cos(x * 2 - f.t * 3))
  local light = clamp(1 - wave * 3) ^ 3
  local star = hash(i, j) > 0.972
  local color = star and mix(0x6650be, spark, 0.45 + 0.45 * cos(f.t * 3 + i)) or 0x956eff
  c:put(i, j, star and (i % 4 == 1 and 43 or 46) or light > 0.6 and 61 or 32, color, false, mix(ink, 0x422080, light))
end

local function tunnel(c, i, j, x, y, f)
  x, y = x - 0.28 * cos(f.t), y - 0.26 * sin(f.t * 1.5)
  local r = max(0.001, sqrt(x * x + y * y))
  local a, b = 6 * atan2(y, x) / pi + 0.72 * sin(f.t) + 0.8 / r, 2.2 / r + f.t * 2.3
  local tile = (floor(a) + floor(b)) % 2
  local glow = clamp(1 - 10 * min(a % 1, b % 1))
  local power = clamp(r * 1.1) * (0.15 + 0.42 * tile + 0.5 * glow + f.bass * 0.16)
  shade(c, i, j, floor(a / 2) % 2 == 0 and chrome or ice, power)
end

local function plasma(c, i, j, x, y, f)
  local t = f.t
  local curl = sin(x * 4 + t) + cos(y * 5 - 2 * t)
  local pulse = sin(sqrt((x - f.ca) ^ 2 + (y - f.sa) ^ 2) * 5 + t * 2)
  local heat = 0.5 + 0.48 * sin(curl + pulse + sin((x + y) * 3 + t) + f.bass)
  shade(c, i, j, candy, 0.16 + 0.8 * heat, (heat * 0.74 + t * 0.12) % 1)
end

local function roto(c, i, j, x, y, f)
  local k = 1.32 + 0.68 * sin(f.t * 1.6) + f.bass * 0.2
  local u = (x * f.ca + y * f.sa) * k + f.t * 0.5
  local v = (y * f.ca - x * f.sa) * k + f.t
  local a, b = abs(u % 1 - 0.5), abs(v % 1 - 0.5)
  local alt = (floor(u) + floor(v)) % 2 == 1
  local outline = a + b < 0.32 or max(a, b) > 0.43
  local light = outline and 0.83 or 0.42 - min(a, b)
  shade(c, i, j, alt and ice or chrome, light * clamp(1.3 - y * y * 0.5))
end

local function blobs(c, i, j, x, y, f)
  local field = 0
  for _, ball in ipairs(f.balls) do
    local dx, dy = x - ball[1], y - ball[2]
    field = field + ball[3] / (0.02 + dx * dx + dy * dy)
  end
  local edge = clamp(1 - abs(field - 1) * 2)
  local light = edge * 0.6 + clamp(field - 0.55) * (0.48 + sin(field * 4) * 0.14)
  shade(c, i, j, ice, light, light + f.bass * 0.1)
end

local embers = palette(0x08071e, 0x5f1232, 0xd42c20, 0xff6c17, 0xffde54, 0xfff2cb)
local function fire(c, i, j, x, y, f)
  local light = f.coals[j * c.w + i]
  shade(c, i, j, embers, light)
end

-- Ignite a new row below the viewport and advect the heat upwards.
local function burn(c, f)
  local w, h, tick = c.w, c.h, floor(f.t * 22)
  if f.fire_w ~= w or f.fire_h ~= h then
    f.coals, f.fire_w, f.fire_h, f.tick = {}, w, h, tick - 1
    for row = 0, h do
      for i = 0, w - 1 do f.coals[row * w + i] = row / h * hash(i, 1) end
    end
  end
  local p = f.coals
  for step = max(tick - 2, f.tick + 1), tick do
    for i = 0, w - 1 do p[w * h + i] = 0.69 + 0.46 * hash(step, i) + f.bass * 0.25 end
    for row = 0, h - 1 do
      local wind = floor(1.2 * sin(row * 0.3 + step * 0.17) + 0.5)
      for i = 0, w - 1 do
        local loss = hash(i + step, row - step)
        local below = (row + 1) * w + (i + wind + floor(loss * 3) - 1) % w
        p[row * w + i] = max(0, 0.86 * p[below] + 0.14 * p[(row + 1) * w + i] - (loss ^ 3 * 5 + 0.1) / h)
      end
    end
  end
  f.tick = tick
end

local alpine = palette(0x101834, 0x194858, 0x36b583, 0x83f7bc, 0xffefdf)
local function mountains(c, i, j, x, y, f)
  local light = f.terrain[j * c.w + i]
  if light then shade(c, i, j, alpine, light)
  else shade(c, i, j, candy, 0.15 + 0.55 * j / c.h, 0.95 - 1.3 * j / c.h) end
end

-- Project columns of a moving height map front to back. The first span
-- that covers a row hides all more distant voxels on that ray.
local function fly(c, f, aspect)
  local w, h = c.w, c.h
  f.terrain = f.terrain or {}
  for i = 0, w - 1 do
    local slope, bottom = (i - w * 0.5) / (h * aspect), h
    local depth = 0.52
    while depth < 14 and bottom > 0 do
      local x, z = slope * depth * 1.7 + f.ca * 0.43, depth + f.t * 1.35
      local valley = clamp(abs(x + 0.3 * sin(z)) * 0.4)
      local ridge = 1.6 + 0.64 * cos(x * 2 + z) + 0.5 * sin(3 * x - z) + 0.16 * sin(x * 7 + z * 3)
      local high = valley * ridge + 0.06 * sin(3 * z + x * 2)
      local top = max(0, floor(h * (0.36 + (1.2 - high * 0.77) / depth)))
      local sun = 0.34 + 0.1 * sin(x * 2 + z) - 0.14 * cos(3 * x - z)
      while bottom > top do
        bottom = bottom - 1
        f.terrain[bottom * w + i] = sun + high * 0.28 - 0.018 * depth
      end
      depth = depth * 1.075
    end
    for j = 0, bottom - 1 do f.terrain[j * w + i] = nil end
  end
end

local reel = { donut, tunnel, plasma, roto, blobs, fire, mountains }
scenes.demo = function(c, s)
  local f, reel_time = s.state, s.t * 0.001
  -- Keep the cuts on their own clock. Vary the motion inside each effect
  -- and let token attacks add a small kick even when the radio is off.
  local t = (f.t or 0) + s.dt * 0.001 * (0.59 + s.heat * 0.78)
  local bass = (s.bands[1] + s.bands[2]) * 0.5
  local n = floor(reel_time / 6)
  -- A strong attack in the last half-second cues the next part early.
  if reel_time % 6 > 5.5 and bass > (f.prev_bass or 0) + 0.08 and n >= (f.part or 0) then
    f.start, f.part = reel_time, n + 1
  elseif n > (f.part or 0) then
    f.start, f.part = n * 6, n
  end
  f.t, f.prev_bass, f.bass = t, bass, clamp(bass + 0.24 * s.pulse)
  local tilt = 0.73 + 0.6 * sin(t * 1.3)
  f.ct, f.st, f.ca, f.sa = cos(tilt), sin(tilt), cos(t * 0.83), sin(t * 0.83)
  local part = f.part or 0
  local draw, last = reel[1 + part % #reel], reel[1 + (part - 1) % #reel]
  local wipe = f.start and clamp((reel_time - f.start) * 1.7) or 1
  if draw == fire or wipe < 1 and last == fire then burn(c, f) end
  if draw == mountains or wipe < 1 and last == mountains then fly(c, f, s.aspect) end
  if draw == blobs or wipe < 1 and last == blobs then
    f.balls = f.balls or { {}, {}, {}, {}, {} }
    for i, ball in ipairs(f.balls) do
      ball[1], ball[2] = cos(t * 0.91 + i * 4.7), 0.66 * sin(t * (i * 0.18 + 0.82) + i)
      ball[3] = 0.057 + s.bands[i] * 0.034
    end
  end
  local radius = min(c.h, c.w / s.aspect) * 0.5
  local response = max(s.success, s.error)
  local tint = s.error > s.success and 0xff4267 or 0x53ffbd
  for j = 0, c.h - 1 do
    local y = (j + 0.5 - c.h * 0.5) / radius
    local rim = 0.32 * response * clamp(1 - min(j, c.h - 1 - j) / (0.12 * c.h))
    local boundary = (wipe * 1.3 - 0.3 * j / c.h) * c.w
    for i = 0, c.w - 1 do
      local x = (i + 0.5 - c.w * 0.5) / (radius * s.aspect)
      if i < boundary then draw(c, i, j, x, y, f)
      else last(c, i, j, x, y, f) end
      if rim > 0 then c:tint(i, j, tint, rim) end
    end
  end
end
