-- SPDX-License-Identifier: Apache-2.0
-- Keyboard scene selector, frame clock and agent activity shared by the F8 views.
local share, app, tr, len = zarya.share, zarya.app, zarya.tr, zarya.len
local min, max, floor = math.min, math.max, math.floor
local INK, PAPER, DIM = 0x07060f, 0xfff1d6, 0xa098c3
local scenes = share.scenes or {}
share.scenes = scenes

local list = {
  { "orbit",   0xffac66, "Sunrise from orbit" },
  { "highway", 0xff65ad, "Neon highway" },
  { "train",   0x9ac7fc, "Window seat" },
  { "city",    0x69ffe2, "Project skyline" },
  { "abyss",   0x5dbaff, "Deep water" },
  { "demo",    0xbb92ff, "Demoscene" },
  { "camp",    0xff825a, "By the fire" },
  { "auto",    0xffda66, "Follow the radio" },
}
local index = {}
for i, item in ipairs(list) do index[item[1]] = i end
local pairing = {
  night = "train", press = "city", synthwave = "highway", techno = "city",
  house = "city", trance = "demo", dnb = "demo", dubstep = "abyss",
  lofi = "train", ambient = "camp", chiptune = "demo", phonk = "highway",
  jazz = "train", funk = "city", disco = "demo", dub = "abyss", cinematic = "orbit", metal = "highway"
}

-- Keep a bounded model of buildings. Never walk the project or save filenames.
local stats = zarya.state("activity", { calls = 0, results = 0, buildings = {} })
local function code(text)
  local n = 5381
  for i = 1, #text do n = (n * 33 + text:byte(i)) % 4294967296 end
  return n
end
local function normal(path)
  path = path:gsub("\\", "/"):gsub("^%./", "")
  if app.system == "windows" then path = path:lower() end
  return path
end
local LIMIT = 64
local function find(id)
  for _, block in ipairs(stats.buildings) do
    if block.id == id then return block end
  end
end
local project = not app.private and not app.chat and app.attended and app.folder and code(normal(app.folder))
local function save()
  if not project or app.private or not stats.visited or not stats.dirty then return end
  local packed = {}
  for _, b in ipairs(stats.buildings) do
    packed[#packed + 1] = { b.id, b.district, b.reads, b.writes }
  end
  local saved = { { project, packed } }
  local old = zarya.setting("scene_cities")
  if type(old) == "table" then
    for _, item in ipairs(old) do
      if #saved == 4 then break end
      if type(item) == "table" and item[1] ~= project then saved[#saved + 1] = item end
    end
  end
  zarya.setting("scene_cities", saved)
  stats.dirty = false
end
local function restore()
  if stats.restored or not project or app.private then return end
  stats.restored = true
  local data = zarya.setting("scene_cities")
  if type(data) ~= "table" then return end
  for _, item in ipairs(data) do
    if type(item) == "table" and item[1] == project and type(item[2]) == "table" then
      for i = min(#item[2], LIMIT), 1, -1 do
        local row = item[2][i]
        if type(row) == "table" and type(row[1]) == "number" and type(row[2]) == "number" then
          local b = find(row[1])
          if not b and #stats.buildings < LIMIT then
            b = { id = row[1], district = row[2], reads = 0, writes = 0, at = -1e6, failed = false }
            table.insert(stats.buildings, 1, b)
          end
          if b then
            b.reads = b.reads + max(0, tonumber(row[3]) or 0)
            b.writes = b.writes + max(0, tonumber(row[4]) or 0)
          end
        end
      end
      break
    end
  end
end
zarya.on("call", function() stats.calls = stats.calls + 1 end)
zarya.on("result", function(done)
  stats.results = stats.results + 1
  local path = type(done.args) == "table" and done.args.path
  local read = done.name == "read"
  if app.private or not app.attended or type(path) ~= "string" or path == "" or #path > 4096
     or not (read or done.name == "edit" or done.name == "write" or done.name == "fetch") then return end
  path = normal(path)
  local prefix = normal(app.folder or ""):gsub("/$", "") .. "/"
  if path:sub(1, #prefix) == prefix then path = path:sub(#prefix + 1) end
  local id = code(path)
  local b = find(id)
  if not b then
    if done.bad then return end
    if #stats.buildings >= LIMIT then table.remove(stats.buildings, 1) end
    b = { id = id, district = code(path:match("^(.*)/") or ""), reads = 0, writes = 0 }
    stats.buildings[#stats.buildings + 1] = b
  end
  b.at, b.failed = app.now or 0, not not done.bad
  if not done.bad then
    if read then b.reads = b.reads + 1 else b.writes = b.writes + 1 end
    stats.dirty = true
  end
end)
zarya.on("settled", save)

local last = not app.private and index[zarya.setting("last_scene")] or 1
local player = {}
player.__index = player
local function select_scene(p, n)
  p.choice, p.menu = n, nil
  if n ~= last then
    last = n
    if not app.private then zarya.setting("last_scene", list[n][1]) end
  end
end
function share.scene_player(orbit)
  local p = setmetatable({ memory = {}, bands = {} }, player)
  select_scene(p, orbit and 1 or last)
  return p
end
function player:key(name, char, shift)
  if name == "enter" then
    if self.menu then select_scene(self, self.menu) else self.menu = self.choice end
    return true
  end
  if name == "esc" and self.menu then self.menu = nil; return true end
  if name == "char" and char == " " and not self.menu then self.full = not self.full; return true end
  local delta
  if name == "tab" then delta = shift and -1 or 1
  elseif self.menu then
    if name == "up" or name == "left" then delta = -1
    elseif name == "down" or name == "right" then delta = 1 end
  end
  if not delta then return end
  if self.menu then
    self.menu = (self.menu - 1 + delta) % #list + 1
  else
    -- Auto is a preference in the gallery, not a duplicate eighth animation.
    local base = self.choice == #list and (self.actual or 1) or self.choice
    select_scene(self, (base - 1 + delta) % (#list - 1) + 1)
  end
  return true
end

function player:update(t, activity, aspect, style, signal, tools)
  local selected = self.menu or self.choice
  local name = list[selected][1]
  self.auto = name == "auto"
  if self.auto then name = pairing[style] or "orbit" end
  if not scenes[name] then name = "orbit" end
  self.actual, self.name = index[name], name
  self.color = list[self.actual][2]
  if name == "city" then
    restore()
    if not self.menu and not stats.visited then stats.visited = true; save() end
  end
  local memory = self.memory[name]
  if not memory then
    memory = { state = {}, t = 0 }
    self.memory[name] = memory
  end
  -- Suspend a scene's clock during prompts and while another scene is visible.
  self.dt = self.previous == name and min(100, max(0, t - self.before)) or 0
  memory.t = memory.t + self.dt
  self.before, self.previous, self.age = t, name, t
  self.t, self.state, self.app, self.aspect, self.heat = memory.t, memory.state, app, aspect, activity.level
  self.phase, self.pulse = activity.phase, app.fx == "full" and activity.pulse or 0
  self.success, self.error = activity.success, activity.error
  self.calls, self.results, self.tools, self.crew = stats.calls, stats.results, tools, app.crew and 1 or 0
  self.buildings, self.style = stats.buildings, style
  for i = 1, 8 do self.bands[i] = signal and signal[i] or 0 end
end
function player:draw(c)
  scenes[self.name](c, self)
end
function player:gallery(c)
  local w, h = c.w, c.h
  local n, color = self.menu, list[self.menu][2]
  local wide = w >= 68
  local head = tr "SCENES"
  local detail = tr(list[n][3])
  if self.auto then detail = detail .. " · " .. (self.style or tr "radio off") end
  c:reveal(1, 0, " " .. head .. " ", 1, 0, INK, true, color)
  c:reveal(w - 8, 0, ("%02d / %02d"):format(n, #list), 1, 0, PAPER)
  if wide then
    local step = h >= 23 and 2 or 1
    local top = floor((h - (#list - 1) * step) / 2)
    for i, item in ipairs(list) do
      local y, on = top + (i - 1) * step, n == i
      local label = (" %02d   %-9s "):format(i, item[1])
      c:text(1, y, label, on and INK or item[2], on, on and color or INK)
      if i == self.choice then c:over(18, y, 0x25c2, PAPER) end
    end
    c:text(21, 0, detail, PAPER, true)
    self:draw(c:window(21, 2, w - 22, h - 4))
  else
    c:text(2 + len(head) + 2, 0, list[n][1], PAPER, true)
    self:draw(c:window(0, 1, w, h - 3))
    c:text(1, h - 2, detail, color)
  end
  c:text(1, h - 1, tr "↑↓ browse   Enter select   Esc back", DIM)
end
