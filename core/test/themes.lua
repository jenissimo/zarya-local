-- Run from the repo root with Lua 5.4 or LuaJIT. No terminal or settings file.
local current, command, panel
local saved = {}
local function noop() end
zarya = {
  app = {}, share = { panel = noop },
  tr = function(key, value) return value or key end,
  len = function(s) return select(2, s:gsub("[^\128-\191]", "")) end,
  glyphs = function() return {} end, slot = noop, title = noop,
  ramp = function(stops) return stops[1] end,
  state = function(_, initial) return initial end,
  theme = function(style) current = style end,
  command = function(name, _, fn) assert(name == "theme"); command = fn end,
  show = function(show) panel = show end,
  setting = function(key, value)
    if value then saved[key] = value end
    return saved[key]
  end,
}

local floor = math.floor
local function rgb(color)
  return floor(color / 65536), floor(color / 256) % 256, color % 256
end
function zarya.mix(a, b, t)
  local r, g, blue = rgb(a)
  local x, y, z = rgb(b)
  return floor(r + (x-r)*t)*65536 + floor(g + (y-g)*t)*256 + floor(blue + (z-blue)*t)
end
dofile("core/lua/look.lua")
local base = current

-- Match the integer lookup in screen.rs, including its unfiltered error ink.
local function shade(color)
  if not current.tube or color == (current.fail or base.fail) then return color end
  local r, g, b = rgb(color)
  local value = floor((54*r + 105*g + 20*b + 77*math.max(r,g,b)) / 256)
  local last = #current.tube - 1
  local at = value * last
  local i = math.min(floor(at / 255), last - 1)
  local left, right, p = current.tube[i+1], current.tube[i+2], at - i*255
  local function blend(scale)
    local a, z = floor(left/scale)%256, floor(right/scale)%256
    return floor((a*(255-p) + z*p) / 255)
  end
  return blend(65536)*65536 + blend(256)*256 + blend(1)
end
local function luminance(color)
  local function linear(n)
    n = n / 255
    return n <= 0.04045 and n/12.92 or ((n+0.055)/1.055)^2.4
  end
  local r, g, b = rgb(shade(color))
  return 0.2126*linear(r) + 0.7152*linear(g) + 0.0722*linear(b)
end
local function contrast(fg, bg)
  local a, b = luminance(fg), luminance(bg)
  return (math.max(a,b) + 0.05) / (math.min(a,b) + 0.05)
end
local function load_themes(private, forced)
  local getenv = os.getenv
  os.getenv = function(key) assert(key == "ZARYA_THEME"); return forced end
  zarya.app.private = private
  dofile("core/lua/themes.lua")
  os.getenv = getenv
end

load_themes(false)
assert(not current.tube)
local colors = {}
for _, name in ipairs { "arcade", "cinder", "lagoon", "orchid", "matcha", "cobalt",
    "sakura", "signal", "dune", "silver", "folio", "frost" } do
  assert(command(name) == name and saved.theme == name)
  local light = name == "folio" or name == "frost"
  assert((luminance(base.back) > luminance(base.text)) == light, name)
  assert(contrast(base.text, base.back) >= 10 and contrast(base.text, base.user) >= 7, name)
  for _, key in ipairs { "think", "dim", "accent", "head", "code", "fail" } do
    assert(contrast(current[key] or base[key], base.back) >= 4.5, name .. " " .. key)
  end
  local ink = 0x07060f
  for phase, style in pairs(zarya.share.phases) do
    assert(contrast(style[2], ink) >= 4.5, name .. " " .. phase)
  end
  assert(contrast(zarya.mix(ink, 0xfff1d6, 0.6), ink) >= 4.5, name .. " hint")
  assert(contrast(base.code, base.back) >= 4.5, name .. " inline code")
  local accent = shade(current.accent)
  assert(not colors[accent], name .. " duplicate accent")
  colors[accent] = name
end

-- The selected row must remain visible when the panel is shorter than the list.
local function selected(w, h)
  local pick
  local function reveal(_, x, y, label, _, _, _, bold)
    assert(y > 0 and y < h-1 and x + zarya.len(label) < w)
    if bold then assert(not pick); pick = label:match("^%d+ (%S+)$") end
  end
  assert(panel.frame({ w=w, h=h, reveal=reveal, over=noop, fill=noop }))
  return assert(pick)
end
local before = current
command("")
assert(selected(64, panel.h) == "frost" and selected(24, 7) == "frost")
assert(panel.key("down") and selected(42, 12) == "dawn")
assert(panel.key("left") and panel.key("up") and selected(24, 7) == "folio")
assert(current ~= before and saved.theme == "frost" and not panel.key("esc"))
panel.done()
assert(current == before)
load_themes(true, "signal")
command("")
assert(selected(64, panel.h) == "polar")
assert(panel.key("up") and panel.key("up") and not panel.key("enter"))
panel.done()
assert(saved.private_theme == "folio" and saved.theme == "frost")
load_themes(false, "green")
command("")
assert(selected(64, panel.h) == "green" and not current.fail)
print("ok", "theme contrast, preview, scroll, cancel and private settings")
