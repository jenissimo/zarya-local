-- /orbit: the dawn from orbit, drawn with letters, and the instruments of the agent around it.
-- The cities of the night side live on the tokens of the model, and every tool at work is a satellite.
local mix, ramp, hash, clamp, len, tr, share = zarya.mix, zarya.ramp, zarya.hash, zarya.clamp, zarya.len, zarya.tr, zarya.share
local floor, sqrt, sin, cos, min, max, abs, pi = math.floor, math.sqrt, math.sin, math.cos, math.min, math.max, math.abs, math.pi
local ffi = require "ffi"

local INK, CREAM, GOLD, AMBER, CORAL = 0x07060f, 0xfff1d6, 0xffd45e, 0xffa53d, 0xff6b57
local PINK, VIOLET, ICE, MINT, ALERT = 0xff3d8b, 0x9a5cff, 0x6fd8ff, 0x5ef2b8, 0xff3b4f
local GLOW = { 0x1b1238, 0x4a2c8a, VIOLET, PINK, CORAL, AMBER, GOLD, CREAM }
local EDGE, FAINT, SOFT = mix(INK, VIOLET, 0.5), mix(INK, CREAM, 0.45), mix(INK, CREAM, 0.75)
local SIGNS = zarya.glyphs " .:-=+*#%@"
local BARS = zarya.glyphs "▁▂▃▄▅▆▇█"

local function cut(text, room)
  if len(text) <= room then return text end
  local out, n = {}, 0
  for letter in text:gmatch "[%z\1-\127\194-\244][\128-\191]*" do
    n = n + 1
    if n >= room then break end
    out[n] = letter
  end
  return table.concat(out) .. "…"
end
local function clock(ms) return ("%02d:%02d"):format(floor(ms / 60000), floor(ms / 1000) % 60) end

--- A frame like on an instrument, with its name in the upper line and something at the right end of it.
function share.panel(c, x, y, w, h, title, right)
  for i = 1, w - 2 do
    c:over(x + i, y, 0x2500, EDGE)
    c:over(x + i, y + h - 1, 0x2500, EDGE)
  end
  for i = 1, h - 2 do
    c:over(x, y + i, 0x2502, EDGE)
    c:over(x + w - 1, y + i, 0x2502, EDGE)
  end
  c:over(x, y, 0x250c, EDGE)
  c:over(x + w - 1, y, 0x2510, EDGE)
  c:over(x, y + h - 1, 0x2514, EDGE)
  c:over(x + w - 1, y + h - 1, 0x2518, EDGE)
  local after = c:reveal(x + 2, y, " " .. title .. " ", 1, 0, CREAM)
  if right and x + w - 4 - len(right) > after then c:reveal(x + w - 4 - len(right), y, " " .. right .. " ", 1, 0, FAINT) end
end

-- ---------------------------------------------------------------- what happens, for the stream
local log = zarya.state("log", { lines = {}, fleet = {} })
local function note(tag, text)
  local lines = log.lines
  lines[#lines + 1] = { os.date "%H:%M:%S", tag, (text:match "%S[^\r\n]*" or ""):sub(1, 400) }
  if #lines > 200 then table.remove(lines, 1) end
end
local COLORS = { run = PINK, ok = MINT, fail = ALERT, task = GOLD, crew = ICE, ["end"] = CREAM }
local function subject(args)
  for _, key in ipairs { "path", "command", "pattern", "task", "question", "action" } do
    if type(args[key]) == "string" then return args[key] end
  end
  return ""
end
zarya.on("task", function(text) note("task", tostring(text)) end)
zarya.on("call", function(call)
  note("run", call.name .. " · " .. subject(type(call.args) == "table" and call.args or {}))
  log.fleet[#log.fleet + 1] = { seed = hash(zarya.app.now or 0, #log.lines), at = zarya.app.now or 0 }
end)
zarya.on("result", function(done)
  note(done.bad and "fail" or "ok", ("%s · %.1f s"):format(done.name, done.seconds))
  table.remove(log.fleet)
end)
zarya.on("crew", function(role) if role then note("crew", tostring(role)) end end)
zarya.on("settled", function()
  local amount = share.output(zarya.app)
  note("end", (amount and amount .. " · " or "") .. clock(zarya.app.elapsed or 0))
  log.fleet = {}
end)

-- ---------------------------------------------------------------- the planet
local MW, MH = 192, 96
local land, cloud, rows = ffi.new("float[?]", MW * MH), ffi.new("float[?]", MW * MH), 0
local function corner(x, y, z) return hash(x + y * 57, z + y * 13) end
local function noise(x, y, z)
  local X, Y, Z = floor(x), floor(y), floor(z)
  local fx, fy, fz = x - X, y - Y, z - Z
  fx, fy, fz = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy), fz * fz * (3 - 2 * fz)
  local a, b = corner(X, Y, Z), corner(X, Y + 1, Z)
  local d, e = corner(X, Y, Z + 1), corner(X, Y + 1, Z + 1)
  a, b = a + (corner(X + 1, Y, Z) - a) * fx, b + (corner(X + 1, Y + 1, Z) - b) * fx
  d, e = d + (corner(X + 1, Y, Z + 1) - d) * fx, e + (corner(X + 1, Y + 1, Z + 1) - e) * fx
  a, d = a + (b - a) * fy, d + (e - d) * fy
  return a + (d - a) * fz
end
--- Some more rows of the map, for about this many milliseconds.
local function survey(ms)
  local till = os.clock() + ms / 1000
  while rows < MH and os.clock() < till do
    local lat = (rows + 0.5) / MH * pi - pi / 2
    local y, r = sin(lat), cos(lat)
    for u = 0, MW - 1 do
      local lon = u / MW * 2 * pi
      local x, z = cos(lon) * r, sin(lon) * r
      local h = noise(x * 1.6 + 9, y * 1.6 + 4, z * 1.6 + 7) * 0.5 + noise(x * 3.4 + 5, y * 3.4 + 8, z * 3.4 + 3) * 0.28 + noise(x * 7.5 + 2, y * 7.5 + 9, z * 7.5 + 6) * 0.15
      land[rows * MW + u] = max(clamp((h - 0.47) * 16), clamp((abs(y) - 0.93) * 20))
      cloud[rows * MW + u] = clamp((noise(x * 2.6 + 31, y * 6 + 17, z * 2.6 + 23) * 0.6 + noise(x * 8 + 11, y * 14 + 41, z * 8 + 37) * 0.4 - 0.54) * 5)
    end
    rows = rows + 1
  end
end

--- What every cell of the window looks at. Only the size of the window changes it.
local shape = {}
local TILT = 0.38
local function plan(w, h)
  if shape.w == w and shape.h == h then return shape end
  local r, n = min(h * 0.37, w * 0.185), w * h
  local s = { w = w, h = h, r = r, cx = (w - 1) / 2, cy = (h - 1) / 2, x = ffi.new("float[?]", n), y = ffi.new("float[?]", n), z = ffi.new("float[?]", n), u = ffi.new("int32_t[?]", n), v = ffi.new("int32_t[?]", n) }
  for y = 0, h - 1 do
    for x = 0, w - 1 do
      local i, dx, dy = y * w + x, (x - s.cx) / (2 * r), (y - s.cy) / r
      local d = dx * dx + dy * dy
      s.x[i], s.y[i] = dx, dy
      if d <= 1 then
        local z = sqrt(1 - d)
        local across, up = dx * cos(TILT) + dy * sin(TILT), dy * cos(TILT) - dx * sin(TILT)
        s.z[i], s.u[i], s.v[i] = z, floor((math.atan2(across, z) / (2 * pi) + 1) * MW), min(MH - 1, floor((math.asin(max(-1, min(1, up))) / pi + 0.5) * MH))
      else
        s.z[i] = -sqrt(d)
      end
    end
  end
  shape = s
  return s
end

-- The optional radio reports the last played block as eight octave bands,
-- low to high. A reload, a missing plugin or a private session has no signal.
local meter, bands = {}, {}
local AURORA = { VIOLET, ICE, MINT, CREAM }
local function listen(t, app)
  meter.style, meter.levels, meter.glow = nil, nil, false
  if not app.private then zarya.signal("orbit_radio", meter) end
  if not meter.style then meter.at = nil; return end
  local dt = meter.at and t >= meter.at and t - meter.at or 1000
  meter.at = t
  local attack, release = 1 - math.exp(-dt / 24), 1 - math.exp(-dt / 155)
  local word = meter.levels
  for i = 1, 8 do
    local next, old = word % 16 / 15, bands[i] or 0
    bands[i] = old + (next - old) * (next > old and attack or release)
    word = floor(word / 16)
  end
  meter.glow = app.fx == "full" and meter.levels > 0
end

local seen = {}
local function planet(c, x0, y0, w, h, t, heat, light)
  local s = plan(w, h)
  for i = 1, #SIGNS do seen[i] = 0 end
  local turn, drift = floor(t / 260), floor(t / 190)
  -- The sun goes around in a minute and begins behind the edge.
  local a = t * 0.000105 + 2.05
  local lx, ly, lz = sin(a) * 0.96, -0.28, cos(a) * 0.96
  local behind = clamp(-lz * 3)
  local sx, sy, line = lx * 1.32, ly * 1.32, 0.5 / s.r
  for y = 0, h - 1 do
    for x = 0, w - 1 do
      local i = y * w + x
      local dx, dy, z = s.x[i], s.y[i], s.z[i]
      local b, city, aurora = 0, false, 0
      if z >= 0 then
        local v, l = s.v[i], dx * lx + dy * ly + z * lz
        if v < rows then
          local at = v * MW + (s.u[i] + turn) % MW
          local ground, veil = land[at], cloud[v * MW + (s.u[i] + drift) % MW]
          b = sqrt(clamp(l * 1.15 + 0.05)) * (0.24 + 0.4 * ground + 0.36 * veil)
          -- The sea shines where it mirrors the sun.
          if ground < 0.5 and l > 0 then b = b + max(0, (dx * lx + dy * ly + z * (lz + 1)) / sqrt(2 + 2 * lz + 0.001)) ^ 60 * 0.7 end
          if l < -0.04 and ground > 0.6 and hash(at, 5) < 0.04 + 0.2 * heat then
            city, b = true, 0.55 + 0.35 * hash(at, floor(t / 240))
          end
        end
        b = b + (1 - z) ^ 3 * clamp(l + 0.5) * 0.6
      else
        local d = -z
        if d < 1.4 then
          local k = (1.4 - d) / 0.4
          b = k * k * (clamp((dx * lx + dy * ly) / d * 0.8 + 0.12) * 0.62 + behind * 0.24)
          -- Bass lights up the limb. The spectrum shapes a second, cooler
          -- band over the dark side. Artistically independent of token heat.
          if meter.glow then
            local p = min(6.9999, max(0, (dx / d + 1) * 3.5))
            local band = floor(p) + 1
            local level = bands[band] + (bands[band + 1] - bands[band]) * (p - floor(p))
            aurora = level * clamp(1 - abs(d - 1.01 - 0.27 * level) * 11) * clamp(1 - b * 1.7)
            b = b + aurora * 0.74 + k ^ 5 * bands[1] * 0.48
          end
        end
        if behind > 0 then
          local far = (dx - sx) ^ 2 + (dy - sy) ^ 2
          b = b + behind * 0.05 / (far + 0.04)
        end
      end
      -- A flare across the lens.
      if behind > 0 and abs(dy - sy) < line and sx * sx + sy * sy > 0.9 then b = b + behind * 0.5 / (1 + abs(dx - sx) * 3.4) end
      if b > 0.03 then b = b + (hash(i, 3) - 0.5) * 0.07 end
      b = clamp(b) * light
      local sign = min(10, floor(b * 10) + 1)
      if sign > 1 then
        seen[sign] = seen[sign] + 1
        local color = city and mix(AMBER, CREAM, b - 0.3) or ramp(GLOW, b)
        if aurora > 0 then color = mix(color, ramp(AURORA, b), aurora * 1.5) end
        c:over(x0 + x, y0 + y, city and (b > 0.75 and 42 or 43) or SIGNS[sign], color, b > 0.78)
      elseif z < -1.04 and hash(i, 7) > 0.986 then
        local power = (0.35 + 0.65 * hash(i, 8)) * (0.6 + 0.4 * sin(t * 0.002 + i)) * light
        c:over(x0 + x, y0 + y, hash(i, 9) > 0.85 and 43 or 46, mix(INK, CREAM, power))
      end
    end
  end
  -- One always flies there. The others are the tools at work.
  for n = 0, min(5, #log.fleet) do
    local one = log.fleet[n] or { seed = 0.37 }
    local tilt = (one.seed * 7 % 1 - 0.5) * 1.7
    for k = 8, 0, -1 do
      local at = (t - k * 65) * 0.0011 + one.seed * 6.28
      local px, deep = cos(at) * 1.28, sin(at) * 1.28
      local py, pz = sin(tilt) * deep, cos(tilt) * deep
      if pz > 0 or px * px + py * py > 1.03 then
        c:over(x0 + s.cx + px * 2 * s.r, y0 + s.cy + py * s.r, k == 0 and 35 or k < 3 and 43 or 46, mix(INK, k == 0 and CREAM or n == 0 and ICE or PINK, (1 - k / 9) * light), k == 0)
      end
    end
  end
end

-- ---------------------------------------------------------------- the panels
local STEPS = { "wait", "think", "act", "write" }
local SAME = { draft = "act", ask = "act", fold = "wait" }
local function agent(c, x, y, w, h, app)
  share.panel(c, x, y, w, h, "02 " .. tr "agent", app.crew or nil)
  local now = SAME[app.phase] or app.phase
  for i, step in ipairs(STEPS) do
    local on = app.active and step == now
    if on then
      for n = 2, w - 3 do c:over(x + n, y + i, 32, nil, false, CREAM) end
      c:over(x + w - 5, y + i, 0x25c2, INK)
    end
    c:reveal(x + 3, y + i, cut(("%02d %s"):format(i, tr(share.phases[step][1])), w - 9), 1, 0, on and INK or FAINT, on)
  end
  for n = 1, w - 2 do c:over(x + n, y + 5, 0x2500, mix(INK, EDGE, 0.6)) end
  local amount = share.output(app)
  local info = (app.tps and share.tps(app.tps) .. " · " or "") .. (amount or clock(app.elapsed)) .. tr(" · turn {}", max(1, app.turn))
  c:reveal(x + 3, y + 6, cut(info, w - 6), 1, 0, SOFT)
  local name = tr "context"
  local part, wide = app.context / max(1, app.limit), w - 13 - len(name)
  c:reveal(x + 3, y + 7, name, 1, 0, FAINT)
  for n = 0, wide - 1 do c:over(x + 4 + len(name) + n, y + 7, 0x2501, n < part * wide and ramp({ MINT, GOLD, CORAL, ALERT }, n / wide) or EDGE) end
  c:reveal(x + w - 8, y + 7, ("%4.1f%%"):format(part * 100), 1, 0, SOFT)
end

local function spectrum(c, x, y, w, h)
  share.panel(c, x, y, w, h, "03 radio", meter.style)
  local step, bars = floor((w - 3) / 8), h - 3
  local from = x + floor((w - step * 8 + 1) / 2)
  for i = 1, 8 do
    local level = floor(bands[i] * bars * 8 + 0.5)
    for n = 0, bars - 1 do
      local part = min(8, level - n * 8)
      local color = part > 0 and ramp(GLOW, 0.25 + (n + 1) * 0.72 / bars) or EDGE
      if part > 0 or n == 0 then
        for k = 0, step - 2 do
          c:over(from + (i - 1) * step + k, y + h - 3 - n, BARS[max(1, part)], color)
        end
      end
    end
  end
  c:reveal(from, y + h - 2, "60", 1, 0, SOFT)
  c:reveal(from + 4 * step - 1, y + h - 2, "1k", 1, 0, SOFT)
  c:reveal(from + 8 * step - 5, y + h - 2, "8kHz", 1, 0, SOFT)
end

--- How much of the window every sign of the ramp takes.
local tall = {}
local function scale(c, x, y, w, h)
  if meter.style then return spectrum(c, x, y, w, h) end
  share.panel(c, x, y, w, h, "03 " .. tr "ramp", "ascii")
  local step, most = max(2, floor((w - 6) / 9)), 1
  local from, bars = x + floor((w - step * 9 + 1) / 2), h - 3
  for i = 2, #SIGNS do most = max(most, sqrt(seen[i] or 0)) end
  for i = 2, #SIGNS do
    tall[i] = (tall[i] or 0) + (sqrt(seen[i] or 0) / most - (tall[i] or 0)) * 0.15
    local eighths, color, at = floor(tall[i] * bars * 8 + 0.5), ramp(GLOW, i / #SIGNS), from + (i - 2) * step
    for n = 0, bars - 1 do
      local part = min(8, eighths - n * 8)
      if part > 0 then
        for k = 0, max(1, step - 2) - 1 do c:over(at + k, y + h - 3 - n, BARS[part], color) end
      end
    end
    c:over(at + floor((max(1, step - 2) - 1) / 2), y + h - 2, SIGNS[i], SOFT, i > 7)
  end
end

local speed = { at = 0, before = 0 }
local function signal(c, x, y, w, h, app, t)
  share.panel(c, x, y, w, h, "04 " .. tr "signal", app.tps and share.tps(app.tps) or nil)
  if t - speed.at >= 150 or t < speed.at then
    speed[#speed + 1] = max(0, app.written - speed.before)
    speed.at, speed.before = t, app.written
    if #speed > 400 then table.remove(speed, 1) end
  end
  local wide, high, most = w - 4, h - 2, 3
  for i = max(1, #speed - wide + 1), #speed do most = max(most, speed[i]) end
  for n = 0, wide - 1 do
    local eighths = floor((speed[#speed - wide + 1 + n] or 0) / most * high * 8 + 0.5)
    for k = 0, high - 1 do
      local part = min(8, eighths - k * 8)
      if part > 0 then c:over(x + 2 + n, y + h - 2 - k, BARS[part], ramp(GLOW, 0.25 + 0.7 * n / wide)) end
    end
    if eighths <= 0 then c:over(x + 2 + n, y + h - 2, BARS[1], EDGE) end
  end
end

local function stream(c, x, y, w, h)
  share.panel(c, x, y, w, h, "05 " .. tr "stream", "tty0")
  local lines = log.lines
  for n = 0, h - 3 do
    local line = lines[#lines - n]
    if not line then break end
    local fade = 1 - 0.6 * n / h
    local at = c:reveal(x + 2, y + h - 2 - n, line[1], 1, 0, mix(INK, CREAM, 0.4 * fade)) + 1
    at = c:reveal(at, y + h - 2 - n, "[" .. tr(line[2]) .. "]", 1, 0, line[2] == "fail" and ALERT or mix(INK, COLORS[line[2]] or CREAM, fade), true) + 1
    c:reveal(at, y + h - 2 - n, cut(line[3], x + w - 2 - at), 1, 0, mix(INK, CREAM, 0.85 * fade))
  end
end

zarya.command("orbit", "F8 · the dawn from orbit and the instruments of the agent, over the screen while it works", function()
  local heat, frames, began = 0, {}, nil
  zarya.show { frame = function(c, t, app)
    local W, H = c.w, c.h
    if W < 40 or H < 14 then return false end
    survey(rows == 0 and 2 or 6)
    if not began then began, speed.before = t, app.written end
    while frames[1] and frames[1] < t - 1000 do table.remove(frames, 1) end
    frames[#frames + 1] = t
    heat = heat + ((app.active and 0.25 + 0.75 * clamp(app.rate / 60) or 0.12) - heat) * 0.04
    c:fill(INK)

    local x = 1
    for _, color in ipairs { CORAL, GOLD, MINT } do c:over(x, 0, 0x25a0, color); x = x + 1 end
    local name = "zarya · orbit"
    c:reveal(floor((W - len(name)) / 2), 0, name, 1, 0, SOFT)
    local live = tr "LIVE" .. ("  %2d FPS"):format(#frames)
    c:reveal(W - len(live) - 1, 0, live, 1, 0, SOFT)
    c:over(W - len(live) - 3, 0, 0x25cf, mix(INK, GOLD, 0.45 + 0.55 * abs(sin(t * 0.003))))
    x = c:reveal(1, 1, " ЗАРЯ ", 1, 0, INK, true, CREAM)
    local time = os.date "%H:%M:%S"
    c:reveal(x + 2, 1, cut(app.model .. " · " .. app.effort, W - x - 14), 1, 0, FAINT)
    c:reveal(W - #time - 1, 1, time, 1, 0, SOFT)

    listen(t, app)
    local function window(w, h)
      share.panel(c, 0, 2, w, h, "01 " .. tr "viewport", w - 2 .. "×" .. h - 2)
      planet(c, 1, 3, w - 2, h - 2, t, heat, clamp(t / 900))
      local mini = meter.style and H < 26
      c:reveal(2, h, cut(tr("night lights {}%", floor(heat * 100 + 0.5)) .. "   " .. tr("satellites {}", #log.fleet + 1), w - (mini and 14 or 4)), 1, 0, FAINT)
      if mini then
        for i = 1, 8 do
          c:over(w - 11 + i, h, BARS[max(1, floor(bands[i] * 8 + 0.5))], ramp(GLOW, bands[i]))
        end
      end
    end
    if W >= 118 and H >= 32 then
      local side = min(48, floor(W * 0.36))
      window(W - side, H - 3)
      agent(c, W - side, 2, side, 9, app)
      scale(c, W - side, 11, side, 8)
      signal(c, W - side, 19, side, 5, app, t)
      stream(c, W - side, 24, side, H - 25)
    elseif H >= 34 then
      local half, y = floor(W / 2), H - 17
      window(W, y - 2)
      agent(c, 0, y, half, 9, app)
      scale(c, half, y, W - half, 9)
      stream(c, 0, y + 9, W, 7)
    elseif H >= 26 then
      local half = floor(W / 2)
      window(W, H - 12)
      agent(c, 0, H - 10, half, 9, app)
      scale(c, half, H - 10, W - half, 9)
    else
      window(W, H - 3)
    end

    local phase = share.phases[app.phase]
    local label = app.loading and tr "LOADING THE MODEL" or phase and tr(phase[1]) or tr "WAITING FOR A TASK"
    x = c:reveal(0, H - 1, " " .. label .. " ", 1, 0, INK, true, app.phase == "fail" and ALERT or CREAM)
    if phase then x = c:reveal(x + 1, H - 1, clock(app.elapsed), 1, 0, SOFT) end
    local way = "F8 · " .. tr "any key takes you back"
    if W - len(way) - 1 > x + 2 then c:reveal(W - len(way) - 1, H - 1, way, 1, 0, FAINT) end
    return true
  end }
end, true)
