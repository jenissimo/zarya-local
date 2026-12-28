-- /theme: the dawn, or the whole picture in one color, by brightness, like on an old tube.
local tr, share = zarya.tr, zarya.share
local INK, CREAM, GOLD, VIOLET = 0x07060f, 0xfff1d6, 0xffd45e, 0x9a5cff

-- `tube` goes from the darkest to the brightest. Errors keep their red.
local THEMES = {
  { name = "dawn", about = "the colors of Zarya" },
  { name = "phosphor", about = "a gray tube that burns yellow", tube = { 0x0b0c08, 0x2e3022, 0x83865e, 0xd3d7a6, 0xf8fb94 } },
  { name = "green", about = "a green tube", tube = { 0x050b07, 0x0f3320, 0x2a9a58, 0x74f0a0, 0xe2ffe6 } },
  { name = "amber", about = "an amber tube", tube = { 0x0c0703, 0x3a2209, 0xad6a18, 0xffb640, 0xfff2b8 } },
  { name = "ice", about = "a blue tube", tube = { 0x050a10, 0x12304a, 0x3f86b8, 0x96d6ff, 0xf2fbff } },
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
  worn = one
  zarya.theme { tube = one.tube }
end
local key = private and "private_theme" or "theme"
local preferred = not private and os.getenv "ZARYA_THEME" or zarya.setting(key)
wear(find(preferred) or THEMES[1])
local function keep(one)
  wear(one)
  zarya.setting(key, one.name)
end

local SIGNS = zarya.glyphs ".:-=+*#%@█"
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
      for i, one in ipairs(THEMES) do
        local on, y = i == at, i + 1
        if on then
          for x = 2, c.w - 3 do c:over(x, y, 32, nil, false, CREAM) end
          c:over(c.w - 4, y, 0x25c2, INK)
        end
        c:reveal(3, y, ("%02d %s"):format(i, one.name), 1, 0, on and INK or CREAM, on)
        c:reveal(17, y, tr(one.about), 1, 0, on and INK or zarya.mix(INK, CREAM, 0.6))
      end
      for x = 0, c.w - 7 do
        local place = x / (c.w - 7)
        c:over(3 + x, c.h - 4, SIGNS[1 + math.floor(place * 9.99)], zarya.ramp({ zarya.mix(INK, VIOLET, 0.5), VIOLET, GOLD, CREAM, 0xffffff }, place), place > 0.7)
      end
      c:reveal(3, c.h - 2, tr "↑ ↓ look   Enter take it   Esc leave it as it was", 1, 0, zarya.mix(INK, CREAM, 0.6))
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

zarya.command("theme", "colors: the dawn, or one color like on an old tube", function(name)
  if name == "" then return picker() end
  local one = find(name)
  if not one then return tr "There is no such theme. /theme shows all of them" end
  keep(one)
  return tr("Theme: {}", one.name)
end, true)
