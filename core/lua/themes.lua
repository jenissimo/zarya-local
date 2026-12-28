-- /theme: apply the same palette to the chat, reader and Lua artwork.
local tr, share = zarya.tr, zarya.share
local INK, CREAM, GOLD, VIOLET = 0x07060f, 0xfff1d6, 0xffd45e, 0x9a5cff

-- Tube indexes colors by the brightness of the original pixel. The first
-- six stops cover shadows through comments, the next two muted text,
-- then accent, headings, code, body text and highlights. A gray input
-- samples the ramp at exactly that byte. Errors bypass it in screen.rs.
local function palette(name, about, tube, fail)
  return { name = name, about = about, style = { tube = tube, fail = fail,
    dim = 0x959595, accent = 0xaaaaaa, head = 0xbfbfbf, code = 0xd4d4d4 } }
end

local THEMES = {
  { name = "dawn", about = "the colors of Zarya" },
  { name = "phosphor", about = "a gray tube that burns yellow", tube = { 0x0b0c08, 0x2e3022, 0x83865e, 0xd3d7a6, 0xf8fb94 } },
  { name = "green", about = "a green tube", tube = { 0x050b07, 0x0f3320, 0x2a9a58, 0x74f0a0, 0xe2ffe6 } },
  { name = "amber", about = "an amber tube", tube = { 0x0c0703, 0x3a2209, 0xad6a18, 0xffb640, 0xfff2b8 } },
  { name = "ice", about = "a blue tube", tube = { 0x050a10, 0x12304a, 0x3f86b8, 0x96d6ff, 0xf2fbff } },
  palette("arcade", "neon pink and electric blue", {
    0x090720, 0x100d2d, 0x241c4a, 0x483676, 0x69559b, 0x9683c4, 0xb09adf, 0xcab9f8,
    0xff61bc, 0xada1ff, 0x4ee6ff, 0xf0eaff, 0xfff7ff }),
  palette("cinder", "embers and brass on charcoal", {
    0x0e0c0b, 0x191514, 0x302421, 0x604039, 0x84574a, 0xb78674, 0xc99b8a, 0xe6bfa8,
    0xff825a, 0xffb14d, 0xe4cc7b, 0xf7e6d7, 0xfff8e4 }),
  palette("lagoon", "turquoise and coral over deep water", {
    0x020f19, 0x041b25, 0x0c3039, 0x1c515d, 0x32707b, 0x6198a0, 0x82b5bd, 0x9dcdd3,
    0x30dbc9, 0xff967b, 0x7af0dc, 0xdaf4ef, 0xf1fffd }),
  palette("orchid", "lilac and apricot on plum", {
    0x170d1c, 0x211328, 0x392143, 0x613d68, 0x82598c, 0xab83b1, 0xc8a2cc, 0xdec2df,
    0xd799ff, 0xff8fc6, 0xffc995, 0xf5e5f4, 0xfff6ed }),
  palette("matcha", "tea leaves and lime on moss", {
    0x0c1009, 0x131d10, 0x24331d, 0x435838, 0x61754c, 0x889d73, 0xa4b690, 0xb8caa6,
    0xc9ef64, 0xf0c37f, 0x85e5ac, 0xe6f1d9, 0xf5ffec }),
  palette("cobalt", "cornflower blue and lemon on ink", {
    0x080f22, 0x101c38, 0x182f57, 0x2c4e85, 0x426aa2, 0x7996c1, 0x9bb2d9, 0xb4c7eb,
    0x83a6ff, 0xffe365, 0x8dc9ff, 0xe6efff, 0xfcfeff }),
  palette("sakura", "cherry blossom and jade", {
    0x170c12, 0x21121a, 0x3a202c, 0x643a4d, 0x88566c, 0xb98398, 0xca9cab, 0xe7bbc9,
    0xff91ad, 0xffb8c5, 0x82dfc0, 0xf9e7ea, 0xfff8ef }),
  palette("signal", "signal orange on midnight black", {
    0x000000, 0x000000, 0x1e2022, 0x3f4346, 0x585d61, 0x8a9398, 0xa4aeb3, 0xc5cdd0,
    0xff712b, 0xffac40, 0xffdc8d, 0xfafaf7, 0xffffff }),
  palette("dune", "copper and oasis blue on sand", {
    0x17120e, 0x211a14, 0x382a1e, 0x5f4934, 0x786443, 0xb4926f, 0xc6aa86, 0xdac2a2,
    0xf59662, 0xeaca88, 0x75d9e1, 0xf2e6d0, 0xfff7df }),
  palette("silver", "silver and graphite", {
    0x101112, 0x17181b, 0x292c30, 0x42474d, 0x656b70, 0x888f98, 0x9da5af, 0xb2b9c1,
    0xe1e5eb, 0xf3f4f5, 0xbac9d5, 0xe4e7ea, 0xffffff }),
  palette("folio", "sepia and teal on warm paper", {
    0xfffaed, 0xf9f2df, 0xe8dec7, 0xc8b99d, 0x978970, 0x766853, 0x655d50, 0x5b544a,
    0x9e3c15, 0x713f26, 0x00625e, 0x302d26, 0x1c1611 }, 0xa81e31),
  palette("frost", "indigo and blue on porcelain", {
    0xf6faff, 0xedf3fa, 0xdce5f3, 0xb1c4dd, 0x8194ad, 0x5d6c85, 0x505f79, 0x465777,
    0x563caa, 0x204ca1, 0x006288, 0x202b41, 0x11172e }, 0xb21839),
}

-- Private tabs start in their own palette even when the regular theme was
-- forced by ZARYA_THEME. A manual choice lasts only in this private process.
local private = zarya.app.private
if private then
  table.insert(THEMES, 1, { name = "polar", about = "polar lights for private chats",
    tube = { 0x040d19, 0x10253e, 0x284d72, 0x527fad, 0x63b9d1, 0x53e2cb, 0xa4fbe3, 0xeffff8 } })
end

local function find(name)
  for i, one in ipairs(THEMES) do
    if one.name == name then return one, i end
  end
end
local worn
local function wear(one)
  if worn == one then return end
  worn = one
  zarya.theme(one.style or { tube = one.tube })
end
local key = private and "private_theme" or "theme"
local preferred = not private and os.getenv "ZARYA_THEME" or zarya.setting(key)
wear(find(preferred) or THEMES[1])
local function keep(one)
  wear(one)
  zarya.setting(key, one.name)
end

local SIGNS = zarya.glyphs ".:-=+*#%@█"
local function samples(c, y)
  -- Send the original inks through the active Tube exactly once.
  local style = worn.style or {}
  local chips = { style.dim or 0x9c90b8, style.accent or 0xff3d8b, style.head or 0xffa53d,
    style.code or 0x5ef2b8, 0xf2e8dc, style.fail or 0xff3b4f }
  local wide = c.w - 7
  if c.w >= 36 then
    wide = wide - 3 * #chips - 1
    for i, ink in ipairs(chips) do
      local x = wide + 2 + i * 3
      c:over(x, y, 0x2588, ink)
      c:over(x + 1, y, 0x2588, ink)
    end
  end
  local stops = { zarya.mix(INK, VIOLET, 0.5), VIOLET, GOLD, CREAM, 0xffffff }
  for x = 0, wide do
    local place = x / math.max(1, wide)
    c:over(3 + x, y, SIGNS[1 + math.floor(place * 9.99)], zarya.ramp(stops, place), place > 0.7)
  end
end

local function picker()
  local before, taken = worn, false
  local _, at = find(worn.name)
  local function step(by)
    at = (at - 1 + by) % #THEMES + 1
    wear(THEMES[at])
  end
  zarya.show {
    w = 64, h = #THEMES + 7,
    done = function() if not taken then wear(before) end end,
    frame = function(c)
      c:fill(INK)
      share.panel(c, 0, 0, c.w, c.h, "01 " .. tr "theme", ("%d/%d"):format(at, #THEMES))
      local compact = c.h < 10
      local rows = math.max(1, c.h - (compact and 3 or 7))
      local first = math.max(1, math.min(at - math.floor(rows / 2), #THEMES - rows + 1))
      for i = first, math.min(#THEMES, first + rows - 1) do
        local one, on, y = THEMES[i], i == at, i - first + (compact and 1 or 2)
        if on then
          for x = 2, c.w - 3 do c:over(x, y, 32, nil, false, CREAM) end
          c:over(c.w - 4, y, 0x25c2, INK)
        end
        c:reveal(3, y, ("%02d %s"):format(i, one.name), 1, 0, on and INK or CREAM, on)
        local about = tr(one.about)
        if zarya.len(about) <= c.w - 22 then
          c:reveal(17, y, about, 1, 0, on and INK or zarya.mix(INK, CREAM, 0.6))
        end
      end
      if not compact then samples(c, c.h - 4) end
      local hint = tr "↑ ↓ look   Enter take it   Esc leave it as it was"
      if zarya.len(hint) > c.w - 6 then hint = "↑ ↓   Enter   Esc" end
      if c.h >= 4 then c:reveal(3, c.h - 2, hint, 1, 0, zarya.mix(INK, CREAM, 0.6)) end
      return true
    end,
    key = function(name)
      if name == "down" or name == "right" or name == "tab" then step(1) return true end
      if name == "up" or name == "left" then step(-1) return true end
      if name == "enter" then
        taken = true
        keep(THEMES[at])
      end
      return false
    end,
  }
end

zarya.command("theme", "preview and choose a color palette", function(name)
  if name == "" then return picker() end
  local one = find(name)
  if not one then return tr "There is no such theme. /theme shows all of them" end
  keep(one)
  return tr("Theme: {}", one.name)
end, true)
