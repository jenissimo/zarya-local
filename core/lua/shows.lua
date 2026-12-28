-- Pictures above the screen: the intro, the gallery of effects /fx, the rain /matrix and the banner after a question about access.
local mix, ramp, hash, clamp, len = zarya.mix, zarya.ramp, zarya.hash, zarya.clamp, zarya.len
local ease_in, ease_out, share, tr = zarya.ease_in, zarya.ease_out, zarya.share, zarya.tr
local floor, sin, min, max, abs = math.floor, math.sin, math.min, math.max, math.abs
local ffi = require "ffi"

local INK, WHITE, CREAM, GOLD, AMBER, CORAL = 0x07060f, 0xffffff, 0xfff1d6, 0xffd45e, 0xffa53d, 0xff6b57
local PINK, VIOLET, ICE, MINT, ALERT = 0xff3d8b, 0x9a5cff, 0x6fd8ff, 0x5ef2b8, 0xff3b4f
local DAWN = { VIOLET, PINK, CORAL, AMBER, GOLD }
local ABOUT = { full = "all animations", calm = "no motion, the colors and counters stay" }

--- "full" or "calm". Everybody can see it in zarya.app.
local function level()
  local set = os.getenv "ZARYA_FX" or zarya.setting "fx"
  if set == "off" then set = "calm" end
  zarya.app.fx = ABOUT[set] and set or "full"
end
level()

local function middle(text, most)
  local all = zarya.glyphs(text)
  if #all <= most then return text end
  local head = floor((most - 1) * 0.35)
  local first = text:match("^" .. ("[%z\1-\127\194-\244][\128-\191]*"):rep(max(0, head)))
  return first .. zarya.tail(text, most - head)
end
local function center(c, y, text, color, bold, p, seed) c:reveal(floor((c.w - len(text)) / 2), y, text, p or 1, seed or 0, color, bold) end
--- The same over a picture: the row under the letters gets darker first.
local function caption(c, y, text, ...)
  local wide = len(text)
  local from = floor((c.w - wide) / 2)
  for x = from - 1, from + wide do c:tint(x, y, INK, 0.82) end
  center(c, y, text, ...)
end

-- ---------------------------------------------------------------- the scenes
local NIGHT, RISEN = { 0x04040c, 0x080818, 0x100c2a, 0x1a1140 }, { 0x090620, 0x1a0b40, 0x43155e, 0x86266c, 0xc83f70 }
local SUN = { 0xfff8c4, GOLD, AMBER, CORAL, PINK, 0xf02a86 }
local buffer, room = nil, 0
local function scan(color, y) return y % 2 == 1 and mix(color, 0, 0.13) or color end

--- The sun over a grid. `rise` moves it from below the horizon, 0, to its place, 1. `tall` is the height of the whole picture:
--- the canvas may show only the upper part of it.
local function sunrise(c, t, rise, share_of_sky, tall)
  local W, H = c.w, tall * 2
  if room < W * H then buffer, room = ffi.new("int32_t[?]", W * H), W * H end
  local px, horizon = buffer, floor(H * share_of_sky + 0.5)
  local cx, r = (W - 1) / 2, min(W * 0.21, horizon * 0.62)
  local cy = horizon + r * (1.05 - rise * 1.62)
  local reach, period = r * 1.55, max(3, r * 0.24)
  for y = 0, horizon - 1 do
    local k = y / horizon
    local sky = scan(mix(ramp(NIGHT, k), ramp(RISEN, k ^ 1.25), rise), y)
    for x = y * W, y * W + W - 1 do px[x] = sky end
    -- Cuts get wider towards the bottom of the disc and drift down.
    local depth = ((y - cy) / r + 1) / 2
    local cut = depth > 0.4 and (y - t * 0.0035) % period < (depth - 0.3) * period * 0.95
    local body = cut and mix(sky, INK, 0.45) or scan(ramp(SUN, depth * 1.2), y)
    for x = max(0, floor(cx - reach)), min(W - 1, math.ceil(cx + reach)) do
      local d = math.sqrt((x - cx) ^ 2 + (y - cy) ^ 2)
      if d < reach then
        local glow = floor((1 - (max(d, r) - r) / (reach - r)) ^ 2 * 7 + 0.5) / 7
        local air = mix(sky, 0xff8a4a, glow * 0.34 * rise)
        px[y * W + x] = d >= r + 0.5 and air or mix(air, body, r + 0.5 - d)
      end
    end
  end
  local depth, line = H - horizon, mix(0x5b3bb0, PINK, rise)
  for y = horizon, H - 1 do
    local color = scan(mix(mix(0x120a26, 0x3a1450, rise), 0x05040d, ((y - horizon) / depth) ^ 0.6), y)
    for x = y * W, y * W + W - 1 do px[x] = color end
  end
  for k = 0, 15 do
    local y = horizon + floor(depth / (0.35 + (k + 1 - t * 0.0011 % 1) * 0.62))
    if y > horizon and y < H then
      local color = mix(px[y * W], line, 0.18 + 0.62 * ((y - horizon) / depth))
      for x = y * W, y * W + W - 1 do px[x] = color end
    end
  end
  for y = horizon + 2, H - 1 do
    local k = (y - horizon) / depth
    local step, next_step, ink = 2 + k * 16, 2 + (y + 1 - horizon) / depth * 16, mix(line, ICE, k * 0.5)
    for i = 0, floor(cx / step) + 1 do
      -- Flat lines cover several pixels of a row, so they are drawn as spans and do not break.
      local from = floor(i * step + 0.5)
      local to = max(from + 1, floor(i * next_step + 0.5))
      local power = 0.72 * clamp(k * 1.7 - 0.12) / math.sqrt(to - from)
      for n = from, to - 1 do
        local left, right = floor(cx - n + 0.5), floor(cx + n + 0.5)
        if left >= 0 then px[y * W + left] = mix(px[y * W + left], ink, power) end
        if n > 0 and right < W then px[y * W + right] = mix(px[y * W + right], ink, power) end
      end
    end
  end
  for x = 0, W - 1 do
    local near = floor(clamp(1 - abs(x - cx) / (W * 0.5)) * 12 + 0.5) / 12
    px[horizon * W + x] = mix(0x3a2a70, mix(PINK, CREAM, near * rise), 0.25 + 0.75 * near * (0.3 + 0.7 * rise))
  end
  c:pixels(px)
  for i = 0, floor(W * horizon / 110) do
    local x, y = floor(hash(i, 11) * W), floor(hash(i, 12) ^ 1.4 * (horizon / 2 - 1))
    if (x - cx) ^ 2 + (y * 2 - cy) ^ 2 >= (r * 1.35) ^ 2 then
      local power = (0.55 + 0.45 * sin(t * 0.004 + i * 2.1)) * (1 - rise * (0.35 + 0.65 * (y * 2 / horizon)))
      if power > 0.12 then c:over(x, y, hash(i, 13) > 0.86 and 43 or 183, mix(0x2a2350, CREAM, power)) end
    end
  end
end

local function rain(c, t, light)
  c:fill(INK)
  local frame = floor(t / 90)
  for x = 0, c.w - 1 do
    for k = 0, 1 do
      local id = x * 7 + k * 1013
      if hash(id, 1) <= (k == 1 and 0.35 or 0.8) then
        local tail = 6 + floor(hash(id, 3) * c.h * 0.7)
        local span = c.h + tail + 6
        local head = floor((t * (0.006 + hash(id, 2) * 0.017) + hash(id, 4) * span) % span)
        for n = max(0, head - c.h + 1), min(tail, head) do
          local spot = x * 131 + head - n
          local color = n == 0 and mix(MINT, WHITE, 0.75) or mix(INK, n < 3 and MINT or 0x1fae6e, (1 - n / tail) ^ 1.5)
          c:over(x, head - n, zarya.cipher(spot, hash(spot, 5) > 0.22 and 0 or frame), mix(0, color, light), n == 0)
        end
      end
    end
  end
end

-- ---------------------------------------------------------------- the intro and the gallery
local function effect_named(name)
  for i, effect in ipairs(zarya.effects()) do
    if effect.name == name then return effect, i end
  end
end
local function chosen()
  local all = zarya.effects()
  return effect_named(zarya.setting "effect") or all[floor(hash(os.time(), 17) * #all) + 1]
end

--- The logo in the middle, with the effect that builds it.
local function play(effect, W, H, big, top, seed)
  local mark = share.logo(big)
  local dx, dy, glyphs = floor((W - mark.w) / 2), top(mark.h), {}
  for i, g in ipairs(mark.glyphs) do glyphs[i] = { x = g.x + dx, y = g.y + dy, ch = g.ch, c = g.c } end
  local made = effect.make(glyphs, { x0 = dx, y0 = dy, w = mark.w, h = mark.h }, W, H, seed)
  return { ms = made.ms, draw = made.draw, glyphs = glyphs, bottom = dy + mark.h }
end
--- The cells around the letters. They get darker, so that the letters can be read over the sun.
local function shade(glyphs)
  local seen, out = {}, {}
  for _, g in ipairs(glyphs) do
    for dy = -1, 1 do
      for dx = -1, 1 do
        local key = (g.y + dy) * 4096 + g.x + dx
        if not seen[key] then seen[key] = true; out[#out + 1] = { g.x + dx, g.y + dy } end
      end
    end
  end
  return out
end

local function facts(app)
  local out = {
    { "core", "Rust + LuaJIT " .. app.version },
    { "model", app.model .. " · " .. app.effort },
    { "context", tr("{}k tokens", floor(app.limit / 1000)) },
    { "project", app.chat and tr "just a chat" or app.folder },
    { "backups", tr "before every task, /undo brings the files back" },
  }
  if app.private then out[#out + 1] = { "history", tr "local chat log off" } end
  return out
end

local HORIZON = 0.6
--- Night with the boot log, then the sun wipes the log away. Later on the same day only the sun, and faster.
local function intro(short)
  local SUN_AT = short and 0 or 950
  local LOGO_AT = SUN_AT + 380
  local effect, seed, size, show, dark = chosen(), os.time() % 100000, nil, nil, nil
  zarya.show {
    -- The header under it builds its logo when it comes to light.
    done = function() share.risen = zarya.app.now end,
    frame = function(c, t, app)
      local W, H = c.w, c.h
      if W < 50 or H < 14 or not effect then return false end
      t = short and t * 1.4 or t
      if size ~= W * 4096 + H then
        size = W * 4096 + H
        show = play(effect, W, H, W >= 92 and H >= 30, function(h) return max(1, min(H - h - 3, math.ceil(H * HORIZON) + 1)) end, seed)
        dark = shade(show.glyphs)
      end
      -- At the end the picture folds up and uncovers the screen.
      local over = LOGO_AT + show.ms + 620
      local left = t > over and floor(H * (1 - ease_in((t - over) / 420)) + 0.5) or H
      if left <= 1 then return false end
      c.h = left
      local rise = short and 0.72 + 0.28 * ease_out(t / 1400) or ease_out((t - SUN_AT) / 1900)
      sunrise(c, t, rise, HORIZON, H)
      local power = 0.6 * clamp((t - LOGO_AT) / 500)
      for _, at in ipairs(dark) do c:tint(at[1], at[2], INK, power) end
      if t >= LOGO_AT then show.draw(c, t - LOGO_AT) end

      local night = short and 0 or 1 - clamp((t - SUN_AT - 150) / 420)
      for i, fact in ipairs(facts(app)) do
        local age = t - 95 - i * 75
        if age >= 0 and night > 0 and i + 1 < H * HORIZON then
          local function fade(color) return mix(0x1a0b40, color, night) end
          local name = tr(fact[1])
          c:reveal(c:reveal(3, i, name, 1, 0, fade(mix(INK, ICE, 0.85))) + 1, i, ("·"):rep(max(2, 13 - len(name))), 1, 0, fade(mix(INK, ICE, 0.35)))
          -- The way out is a cipher as well.
          c:reveal(18, i, middle(fact[2], W - 24), min(age / 360, night * 1.6), i * 50, fade(mix(MINT, CREAM, clamp((age - 260) / 300))))
        end
      end
      if t > LOGO_AT + 500 and show.bottom + 1 < H - 1 then
        local age = t - LOGO_AT - 500
        caption(c, show.bottom + 1, tr "L O C A L   A G E N T", mix(INK, CREAM, clamp(age / 300)), true, age / 800, 9)
      end
      if t > 600 then caption(c, H - 1, tr "just type", mix(INK, CREAM, 0.5 * clamp((t - 600) / 500))) end

      -- The tube gets warm: a bright line opens into the picture.
      if t < 260 then
        local open, mid = ease_out((t - 70) / 190) * (H / 2 + 1), (H - 1) / 2
        for y = 0, H - 1 do
          if abs(y - mid) > open then
            for x = 0, W - 1 do c:over(x, y, 32, nil, false, 0x020206) end
          end
        end
        local wide = t < 70 and t / 70 * (W / 2) or W / 2
        for side = -1, 1, 2 do
          for x = math.ceil(W / 2 - wide), W / 2 + wide - 1 do c:over(x, mid + side * open, 0x2501, mix(WHITE, ICE, abs(x - W / 2) / (W / 2))) end
        end
      end
      if left < H then
        for x = 0, W - 1 do c:over(x, left - 1, 0x2501, ramp(DAWN, x / W), true, INK) end
      end
      return true
    end,
  }
end

zarya.on("open", function(fresh)
  if not fresh or zarya.app.fx ~= "full" then return end
  local today = os.date "%Y-%m-%d"
  local seen = zarya.setting "intro" == today
  if not seen then zarya.setting("intro", today) end
  intro(seen)
end)

local function gallery()
  local all, since, now, show = zarya.effects(), 0, 0, nil
  local _, at = effect_named(zarya.setting "effect")
  at = at or 1
  local function step(by) at, since, show = (at - 1 + by) % #all + 1, now, nil end
  local function take(name)
    zarya.setting("effect", name)
    zarya.say(name == "random" and tr "Intro: a random one every time" or tr("Intro: {}", name))
  end
  zarya.show {
    w = 0.86, h = 20,
    frame = function(c, t)
      now = t
      local W, H, effect = c.w, c.h, all[at]
      show = show or play(effect, W, H - 4, W >= 84 and H >= 18, function(h) return floor((H - 4 - h) / 2) + 1 end, floor(t))
      c:fill(INK)
      -- The effect stays above the caption.
      c.h = H - 4
      if t - since > show.ms + 1100 then step(0) else show.draw(c, t - since) end
      c.h = H
      for x = 0, W - 1 do
        c:over(x, 0, 0x2501, ramp(DAWN, x / W))
        c:over(x, H - 1, 0x2501, ramp(DAWN, 1 - x / W))
        c:over(x, H - 4, 0x2500, 0x2c2450)
      end
      local x = c:reveal(3, H - 3, ("%02d/%d  %s"):format(at, #all, effect.name:upper()), (t - since) / 420, at, CREAM, true)
      c:reveal(x + 3, H - 3, tr(effect.about), (t - since) / 520, at + 9, mix(INK, CREAM, 0.65))
      c:reveal(3, H - 2, middle(tr "← → next   Enter take it   R a random one every time   Esc close", W - 6), 1, 0, mix(INK, ICE, 0.7))
      return true
    end,
    key = function(name, char)
      if name == "right" or name == "down" or name == "tab" then step(1) return true end
      if name == "left" or name == "up" then step(-1) return true end
      if name == "enter" then take(all[at].name) elseif char == "r" or char == "R" or char == "к" or char == "К" then take "random" end
      return false
    end,
  }
end

zarya.command("fx", "effects: a gallery of intros, /fx text how letters arrive, /fx juice how the screen answers, /fx calm takes the motion away, /fx full brings it back", function(name)
  local style = (name .. " "):match "^text (.*)$"
  if style and share.text_style then return share.text_style((style:gsub("%s+", ""))) end
  local juice = (name .. " "):match "^juice (.*)$"
  if juice and share.juice then return share.juice((juice:gsub("%s+", ""))) end
  if name == "off" then name = "calm" end
  if ABOUT[name] then
    zarya.setting("fx", name)
    level()
    return tr("Effects: {}. Colors and the look are in {}", tr(ABOUT[name]), zarya.dir .. "\\look.lua")
  end
  if name == "" then gallery() return end
  if name ~= "random" and not effect_named(name) then return tr "There is no such effect. /fx shows all of them" end
  zarya.setting("effect", name)
  intro(true)
end, true)

-- ---------------------------------------------------------------- the rain
local function clock(ms) return ("%02d:%02d"):format(floor(ms / 60000), floor(ms / 1000) % 60) end

zarya.command("matrix", "digital rain over the screen while the agent works", function()
  local was, since = nil, 0
  zarya.show { frame = function(c, t, app)
    -- A question must not wait behind it.
    if app.phase == "ask" then return false end
    local phase = share.phases[app.phase]
    local label, note = tr "WAITING FOR A TASK", tr "any key takes you back"
    if app.loading then
      label, note = tr "LOADING THE MODEL", app.loading.name .. "  " .. clock(app.loading.seconds * 1000)
    elseif phase then
      local amount = share.output(app)
      label, note = tr(phase[1]), (app.tps and share.tps(app.tps) .. " · " or "") .. clock(app.elapsed)
        .. tr(" · turn {}", max(1, app.turn)) .. (amount and " · " .. amount or "")
    end
    if was ~= label then was, since = label, t end
    rain(c, t + 9000, clamp(t / 700) * 0.85)
    local over = phase and not app.active
    local w = min(c.w - 4, max(34, len(note) + 8))
    local x0, y0 = floor((c.w - w) / 2), floor(c.h / 2) - 2
    local edge = over and ramp(DAWN, (sin(t * 0.003) + 1) / 2) or mix(INK, MINT, 0.6)
    for y = 0, 4 do
      for x = 0, w - 1 do c:over(x0 + x, y0 + y, (y == 0 or y == 4) and 0x2500 or (x == 0 or x == w - 1) and 0x2502 or 32, edge, false, INK) end
    end
    center(c, y0 + 1, label, over and CREAM or MINT, true, (t - since) / 600, 3)
    center(c, y0 + 3, middle(note, w - 4), mix(INK, CREAM, 0.7))
    return true
  end }
end, true)

-- ---------------------------------------------------------------- the banner
zarya.on("access", function(said)
  if zarya.app.fx ~= "full" then return end
  local color, text = said.open and MINT or ALERT, said.open and tr "A C C E S S   G R A N T E D" or tr "A C C E S S   D E N I E D"
  local EDGE = { mix(0, color, 0.3), color, mix(0, color, 0.3) }
  zarya.show { w = 58, h = 7, quiet = true, frame = function(c, t)
    if t > 2300 then return false end
    local half, mid, frame = floor(c.w / 2 * ease_out(t / 220) * (1 - ease_in((t - 2060) / 240)) + 0.5), floor(c.w / 2), floor(t / 60)
    local flash = said.open and 0 or clamp(1 - t / 700) * (frame % 2)
    local back = mix(mix(INK, color, 0.09), color, flash * 0.3)
    for y = 0, c.h - 1 do
      for x = max(0, mid - half), min(c.w - 1, mid + half) do
        if y == 0 or y == c.h - 1 then
          c:over(x, y, 0x2501, ramp(EDGE, x / c.w), true, back)
        else
          c:over(x, y, hash(x + y * 97, frame) < 0.05 * clamp(1 - t / 900) and 0x2592 or 32, mix(0, color, 0.5), false, back)
        end
      end
    end
    if t < 150 or half < 27 then return true end
    local slip = not said.open and t < 900 and hash(frame, 1) < 0.5 and floor((hash(frame, 2) - 0.5) * 6 + 0.5) or 0
    local x = floor((c.w - len(text)) / 2)
    if slip ~= 0 then
      c:reveal(x + slip - 1, 2, text, 1, 0, mix(0, PINK, 0.8), true)
      c:reveal(x + slip + 1, 2, text, 1, 0, mix(0, ICE, 0.8), true)
    end
    c:reveal(x + slip, 2, text, (t - 150) / 650, 4, mix(WHITE, color, clamp((t - 500) / 500)), true)
    center(c, 4, middle(said.folder, c.w - 6), CREAM, false, (t - 420) / 500, 8)
    return true
  end }
end)
