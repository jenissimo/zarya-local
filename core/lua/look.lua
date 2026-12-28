-- The look of Zarya. Save this file while Zarya runs, and the screen changes at once.
local CREAM, GOLD, AMBER, CORAL = 0xfff1d6, 0xffd45e, 0xffa53d, 0xff6b57
local PINK, VIOLET, ICE, MINT, ALERT = 0xff3d8b, 0x9a5cff, 0x6fd8ff, 0x5ef2b8, 0xff3b4f
local DAWN = { VIOLET, PINK, CORAL, AMBER, GOLD }
local TEXT, MUTED, DIM, RULE = 0xf2e8dc, 0x9c90b8, 0x6f6390, 0x3a3060

zarya.theme {
  text = TEXT, dim = MUTED, head = AMBER, code = MINT, user = 0x2a1840, think = DIM, fail = ALERT, accent = PINK, rule = RULE,
  -- The background of the whole window while Zarya is open. Without it the terminal keeps its own.
  back = 0x0d0b16,
}

local mix, ramp, hash, len = zarya.mix, zarya.ramp, zarya.hash, zarya.len
local function gradient(n) return function(i) return ramp(DAWN, i / math.max(1, n - 1)) end end

local FONT = {
  { ".######.", "########", "##....##", "......##", "..#####.", "..#####.", "......##", "##....##", "########", ".######." },
  { "...##...", "..####..", "..####..", ".##..##.", ".##..##.", "##....##", "########", "########", "##....##", "##....##" },
  { "#######.", "########", "##....##", "##....##", "########", "#######.", "##......", "##......", "##......", "##......" },
  { ".#######", "########", "##....##", "##....##", "########", ".#######", "..###.##", ".###..##", "###...##", "##....##" },
}
local LOGO, share, tr = #FONT * 10 - 2, zarya.share, zarya.tr
local function lit(x, y)
  local letter = FONT[math.floor(x / 10) + 1]
  local at = x % 10 + 1
  return letter and letter[y + 1] and letter[y + 1]:sub(at, at) == "#"
end
local function shade(x, y) return ramp({ CREAM, GOLD, CORAL, PINK, VIOLET }, 0.08 + y / 9 * 0.78 + x / LOGO * 0.1) end
--- The logo as a list of { x, y, ch, c }, twice as big for the intro.
function share.logo(big)
  local out = {}
  for y = 0, 9, big and 1 or 2 do
    for x = 0, LOGO - 1 do
      local top, low = lit(x, y), lit(x, y + 1)
      if big and top then
        for dx = 0, 1 do out[#out + 1] = { x = x * 2 + dx, y = y, ch = 0x2588, c = shade(x, y) } end
      elseif not big and (top or low) then
        out[#out + 1] = { x = x, y = y / 2, ch = top and low and 0x2588 or top and 0x2580 or 0x2584, c = shade(x, y) }
      end
    end
  end
  return { w = big and LOGO * 2 or LOGO, h = big and 10 or 5, glyphs = out }
end
local MARK, SOLVE = share.logo(false), 700

local function base(path) return path:match("[^/\\]+$") or path end
local KEYS = { { "edits", "/diff  /undo  /redo" }, { "modes", "/plan  /check  /spec  /model  /orbit  /theme" } }

zarya.slot("header", 8, function(c, app)
  -- It starts when it comes to light.
  local age = app.fx == "full" and app.now - (share.risen or 0) or 1e9
  if age < SOLVE + 400 then zarya.animate(50, 33) end
  if c.w >= LOGO + 4 then
    for _, g in ipairs(MARK.glyphs) do
      local ch, color, done = g.ch, g.c, g.x / LOGO * 300 + hash(g.x, g.y) * (SOLVE - 300)
      if age < done then
        ch, color = 0x2591 + math.floor(hash(g.x + g.y * 99, math.floor(age / 50)) * 3), mix(VIOLET, 0x07060f, 0.4)
      else
        color = mix(0xffffff, color, (age - done) / 300)
      end
      c:put(2 + g.x, 1 + g.y, ch, color)
    end
    local x = LOGO + 6
    if c.w - x > 34 then
      local guides = {}
      for i, one in ipairs(app.guides or {}) do guides[i] = base(one.path) end
      local title = app.private and tr "PRIVATE CHAT" or tr "LOCAL AGENT"
      c:text(c:reveal(x, 1, title, age / 420, 1, CREAM, true), 1, " · " .. tr("own core {}", app.version), DIM)
      local rows = {
        { app.chat and "chat" or "project", app.folder },
        app.private and { "history", tr "local chat log off" } or guides[1] and { "rules", table.concat(guides, ", ") } or { "backups", tr "before every task" },
        KEYS[1], KEYS[2],
      }
      for i, row in ipairs(rows) do
        c:text(x, i + 1, tr(row[1]), DIM)
        c:reveal(x + 9, i + 1, zarya.tail(row[2], c.w - x - 10), (age - i * 90) / 520, i * 40, i > 2 and ICE or TEXT)
      end
    end
  else
    c:text(1, 3, "▰▰ ЗАРЯ", gradient(7), true)
  end
  for x = 0, c.w - 1 do
    local near = 1 - math.abs(x - c.w / 2) / (c.w / 2)
    c:put(x, 7, 0x2501, mix(mix(0x07060f, VIOLET, 0.35), ramp({ VIOLET, PINK, CORAL, AMBER }, near), near))
  end
end)

local PHASE = {
  wait = { "READING THE CONTEXT", ICE, "reading" }, think = { "THINKING", VIOLET, "thinking" }, write = { "ANSWERING", AMBER, "answering" },
  draft = { "WRITING", GOLD, "writing" }, act = { "WORKING", PINK, "working" }, ask = { "WAITING FOR YOU", GOLD, "waiting for you" }, fold = { "FOLDING THE MEMORY", GOLD, "folding the memory" },
  done = { "DONE", MINT, "done" }, stop = { "STOPPED", CORAL, "stopped" }, fail = { "ERROR", ALERT, "error" },
}
share.phases = PHASE

zarya.title(function(app)
  local name = app.chat and tr "chat" or base(app.folder)
  if app.private then name = app.chat and tr "PRIVATE CHAT" or tr "PRIVATE" .. " · " .. name end
  if app.loading then return "◐ " .. tr("loading {}", app.loading.name) .. " · " .. name end
  local phase = PHASE[app.phase]
  if not phase then return tr "Zarya" .. " · " .. name end
  return (app.phase == "ask" and "? " or app.active and "◐ " or "● ") .. (app.crew or tr(phase[3])) .. " · " .. name
end)

local DRAFT = { write = "WRITING A FILE", edit = "WRITING AN EDIT", bash = "WRITING A COMMAND" }
local function clock(ms) return ("%02d:%02d"):format(math.floor(ms / 60000), math.floor(ms / 1000) % 60) end

--- One line for a model on its way: how full the card is, or the time it needs when nobody can tell.
local function loading(c, app)
  zarya.animate(60, 33)
  local load = app.loading
  local x = c:text(1, 0, " " .. (load.unload and tr "UNLOADING THE OLD ONE" or tr "LOADING") .. " ", 0x07060f, true, mix(GOLD, 0xffffff, (math.sin(app.now / 260) + 1) * 0.18))
  x = c:text(x + 1, 0, (load.unload and "→ " or "") .. load.name, TEXT)
  local gb = load.whole > 0 and tr("VRAM {} of {} GB", ("%.1f"):format(load.used / 2 ^ 30), ("%.0f"):format(load.whole / 2 ^ 30)) .. " · " or ""
  local time = clock(load.seconds * 1000) .. " · " .. tr("usually {}", clock(load.usual * 1000))
  if c.w - len(time) - len(gb) - 2 < x + 10 then gb = "" end
  local right = c.w - len(time) - len(gb) - 1
  if right < x + 2 then return end
  c:text(c:text(right, 0, gb, GOLD), 0, time, MUTED)
  local wide, past = right - x - 4, load.seconds / math.max(1, load.usual)
  local part = load.whole > 0 and load.used / load.whole or past < 1 and 0.92 * past or 1 - 0.08 * math.exp(1 - past)
  local head = (app.now / 1400) % 1.4 - 0.2
  for i = 0, wide - 1 do
    local place = i / wide
    c:put(x + 2 + i, 0, 0x2501, mix(place < part and ramp(DAWN, place) or RULE, 0xffffff, 0.6 * math.max(0, 1 - math.abs(place - head) * 9)))
  end
end

local shown = zarya.state("shown", { at = 0 })
zarya.slot("status", 1, function(c, app)
  if app.loading then return loading(c, app) end
  if shown.phase ~= app.phase then shown.phase, shown.at = app.phase, app.now end
  local solved = app.fx == "full" and (app.now - shown.at) / 320 or 1
  if solved < 1 then zarya.animate(50, 33) end
  local phase = PHASE[app.phase]
  if not phase then return end
  local color = phase[2]
  if app.active then
    zarya.animate(120, 50)
    color = mix(color, 0xffffff, (math.sin(app.now / 260) + 1) * 0.18)
  end
  local label = " " .. tr(app.phase == "draft" and DRAFT[app.draft] or phase[1]) .. " "
  local x = c:reveal(1, 0, label, solved, 2, app.active and 0x07060f or color, true, app.active and color or nil)
  if app.crew then x = c:text(x + 1, 0, app.crew, TEXT) end
  local turn = app.turn > 1 and tr(" · turn {}", app.turn) or ""
  local queue = app.queued > 0 and tr(" · {} waiting", app.queued) or ""
  local right = clock(app.elapsed) .. turn .. queue .. " · " .. tr("{} tok", app.written) .. (app.rate > 0 and " · " .. tr("{} tok/s", ("%.0f"):format(app.rate)) or "")
  c:text(math.max(x + 1, c.w - len(right) - 1), 0, right, MUTED)
end)

--- How fast the model has been writing, on the line above the field. A light runs along it while nothing comes.
local pulse = zarya.state("pulse", { list = {}, at = 0, before = 0 })
local BARS = zarya.glyphs "▁▂▃▄▅▆▇█"
zarya.slot("rule", 1, function(c, app)
  if not app.active or app.fx ~= "full" then return end
  zarya.animate(120, 33)
  local list = pulse.list
  if app.now - pulse.at >= 120 then
    if app.elapsed < 200 then list = {}; pulse.list = list end
    list[#list + 1] = math.max(0, app.written - pulse.before)
    pulse.at, pulse.before = app.now, app.written
    if #list > 1000 then table.remove(list, 1) end
  end
  local peak, still = 2, true
  for i = math.max(1, #list - c.w + 1), #list do
    peak = math.max(peak, list[i])
    if i > #list - 6 and list[i] > 0 then still = false end
  end
  local swing = c.w * 2 - 2
  local at = math.floor(app.now / 16) % swing
  local comet, color = at < c.w and at or swing - at, (PHASE[app.phase] or PHASE.wait)[2]
  for x = 0, c.w - 1 do
    local v, place = list[#list - c.w + 1 + x] or 0, x / c.w
    local tone = v > 0 and mix(RULE, ramp(DAWN, place), 0.25 + 0.75 * place) or RULE
    if still then tone = mix(tone, color, zarya.clamp(1 - math.abs(x - comet) / 9)) end
    c:put(x, 0, BARS[v > 0 and math.max(2, math.floor(math.min(1, v / peak) * 7 + 0.5) + 1) or 1], tone)
  end
end)

--- The newest letters of an answer are a cipher for a moment.
local fresh = zarya.state("fresh", { written = 0, at = 0 })
zarya.slot("chat", 0, function(c, app)
  if not app.active or app.fx ~= "full" or app.back > 0 or app.phase ~= "write" and app.phase ~= "think" then return end
  if fresh.written ~= app.written then fresh.written, fresh.at = app.written, app.now end
  local left = math.min(14, app.rate * 0.4) * (1 - (app.now - fresh.at) / 260)
  local frame = math.floor(app.now / 55)
  for y = c.h - 1, math.max(0, c.h - 5), -1 do
    for x = c.w - 1, 0, -1 do
      local cell = c:cell(x, y)
      if left <= 0 or not cell then return end
      if zarya.letter(cell.ch) then
        if hash(x + y * 300, 3) < left / 12 then cell.ch = zarya.cipher(x + y * 300, frame) end
        left = left - 1
      end
    end
  end
end)

zarya.slot("footer", 1, function(c, app)
  local x = 1
  if app.private then
    x = c:text(x, 0, " " .. tr "PRIVATE" .. " ", 0x07060f, true, MINT) + 1
  end
  x = c:text(x, 0, "ЗАРЯ", gradient(4), true)
  x = c:text(x, 0, " │ ", DIM)
  x = c:text(x, 0, app.model, TEXT)
  if c.w >= 90 then x = c:text(x, 0, " " .. app.effort, MUTED) end
  if app.walled ~= nil and c.w >= 80 then
    local warning = app.private and ALERT or CORAL
    x = c:text(c:text(x, 0, " │ ", DIM), 0, app.walled and tr "sandbox" or tr "no sandbox", app.walled and MINT or warning)
    if (app.more or 0) > 0 then x = c:text(x, 0, tr(" +{} folder| +{} folders", app.more), MUTED) end
  end
  local goal = zarya.share.goal_text and zarya.share.goal_text()
  if goal and c.w >= 110 then
    x = c:text(c:text(x, 0, " │ ", DIM), 0, tr "goal" .. " ", MUTED)
    local letters = zarya.glyphs((goal:gsub("%s+", " ")))
    for i = 1, math.min(#letters, 24) do c:put(x, 0, i == 24 and #letters > 24 and 0x2026 or letters[i], GOLD); x = x + 1 end
  end
  if app.branch and c.w >= 100 and #app.branch < 40 then x = c:text(c:text(x, 0, " │ ", DIM), 0, "⎇ " .. app.branch, MUTED) end
  local after = x + 2
  local cells, part = c.w >= 96 and 14 or 8, app.context / app.limit
  local text = " " .. tr("{}% of {}k", ("%.1f"):format(part * 100), math.floor(app.limit / 1000))
  x = c.w - cells - len(text) - 11
  if x < after then return end
  x = c:text(x, 0, tr "context" .. " ", DIM)
  for i = 0, cells - 1 do
    c:put(x + i, 0, 0x2501, i < math.max(app.context > 0 and 1 or 0, math.floor(part * cells + 0.5)) and ramp({ MINT, GOLD, CORAL, ALERT }, i / (cells - 1)) or RULE)
  end
  c:text(x + cells, 0, text, MUTED)
end)
