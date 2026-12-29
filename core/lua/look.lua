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

-- Keep both wordmarks under 40 cells so an 80-column header still
-- has room for the project details. The intro uses the same glyphs.
local BRAND = zarya.tr "ZARYA"
local A = { "..###..", ".#####.", ".##.##.", "##...##", "##...##", "#######", "#######", "##...##", "##...##", "##...##" }
local FONT = BRAND == "ZARYA" and {
  { "#######", "#######", ".....##", "....##.", "...##..", "..##...", ".##....", "##.....", "#######", "#######" },
  A,
  { "######.", "#######", "##...##", "##...##", "#######", "######.", "##.##..", "##..##.", "##...##", "##...##" },
  { "##...##", "##...##", ".##.##.", ".##.##.", "..###..", "..###..", "..###..", "..###..", "..###..", "..###.." },
  A,
} or {
  { ".######.", "########", "##....##", "......##", "..#####.", "..#####.", "......##", "##....##", "########", ".######." },
  { "...##...", "..####..", "..####..", ".##..##.", ".##..##.", "##....##", "########", "########", "##....##", "##....##" },
  { "#######.", "########", "##....##", "##....##", "########", "#######.", "##......", "##......", "##......", "##......" },
  { ".#######", "########", "##....##", "##....##", "########", ".#######", "..###.##", ".###..##", "###...##", "##....##" },
}
local PITCH = BRAND == "ZARYA" and 8 or 10
local LOGO, share, tr = (#FONT - 1) * PITCH + #FONT[1][1], zarya.share, zarya.tr
local function lit(x, y)
  local letter = FONT[math.floor(x / PITCH) + 1]
  local at = x % PITCH + 1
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
local KEYS = { { "edits", "/diff  /undo  /redo" }, { "modes", "F8 " .. tr "scenes" .. "  /plan  /check  /spec  /model  /theme" } }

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
    c:text(1, 3, "▰▰ " .. BRAND, gradient(3 + len(BRAND)), true)
  end
  for x = 0, c.w - 1 do
    local near = 1 - math.abs(x - c.w / 2) / (c.w / 2)
    c:put(x, 7, 0x2501, mix(mix(0x07060f, VIOLET, 0.35), ramp({ VIOLET, PINK, CORAL, AMBER }, near), near))
  end
end)

local PHASE = {
  wait = { "READING THE CONTEXT", ICE, "reading" }, think = { "THINKING", VIOLET, "thinking" }, write = { "ANSWERING", AMBER, "answering" },
  draft = { "WRITING", GOLD, "writing" }, act = { "WORKING", PINK, "working" }, ask = { "WAITING FOR YOU", CREAM, "waiting for you" }, fold = { "FOLDING THE MEMORY", GOLD, "folding the memory" },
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

local function size(n)
  if n >= 1048576 then return tr("{} MiB", ("%.1f"):format(n / 1048576)) end
  if n >= 1024 then return tr("{} KiB", ("%.1f"):format(n / 1024)) end
  return tr("{} B", ("%.0f"):format(n))
end

function share.tps(n)
  return (n < 10 and "%.1f TPS" or "%.0f TPS"):format(n)
end

function share.output(app)
  if app.active and (app.live_tokens or 0) == 0 and (app.pieces or 0) > 0 then
    return tr("{} chunk|{} chunks", app.pieces)
  end
  if (app.tokens or 0) > 0 then return tr("{} tok", app.tokens) end
end

-- Drafts count generated tool tokens when available, otherwise argument bytes.
-- Running tools report a preview. For fetch it is a GET status, not the payload.
local TOOL = { draft = { "drafting", GOLD }, run = { "running", PINK },
               done = { "done", MINT }, fail = { "error", ALERT } }
local SPIN = { "◐", "◓", "◑", "◒" }

-- A real transfer carries byte counts from the HTTP client. Keep the clock
-- and percentage first when space runs out. Never guess a missing length.
local EIGHTHS = zarya.glyphs "▏▎▍▌▋▊▉█"
local function download(c, app, t)
  local running, done = t.mode == "run", t.mode == "done"
  local active = running and app.fx == "full"
  local quiet = running and t.quiet >= 3000
  if running then zarya.animate(300, active and 100 or 250) end

  local part = t.total > 0 and t.bytes <= t.total and t.bytes / t.total
  local percent = part and ("%d%%"):format(math.min(done and 100 or 99, math.floor(100 * t.bytes / t.total)))
  local amount = size(t.bytes)
  local function compact(s) return (s:gsub("%.0 ", " "):gsub(" ", "")) end
  local file = not app.private and t.file ~= "" and base(t.file)
  local elapsed = clock(t.ms)
  local gap, pad = c.w >= 66 and 2 or 1, c.w >= 48 and 1 or 0
  local label = pad > 0 and " FETCH " or "FETCH"
  local keep = percent and 4 or t.bytes > 0 and len(compact(amount)) or 0
  local room = c.w - 2 * pad - len(elapsed) - 1 - (keep > 0 and keep + gap or 0)
  if room < len(label) then label = "↓" end
  local x = pad
  if room >= len(label) then x = c:text(x, 0, label, 0x07060f, true, TOOL[t.mode][2]) + 1 end
  if c.w < len(elapsed) then return end
  x = c:text(x, 0, elapsed, MINT, true)

  local right, metrics = c.w - pad, {}
  local function add(text, color, reserve)
    local n = len(text) + gap
    if right - x < n + (reserve or 0) then return false end
    metrics[#metrics + 1] = { text, color }
    right = right - n
    return true
  end

  local track = part and 6 + gap or 0
  if percent then
    add(percent, done and MINT or GOLD)
    local total = size(t.total)
    if not add(amount .. " / " .. total, CREAM, track) then
      -- Share a unit in a narrow window only when both use that unit.
      local a, u = amount:match("^(%S+) (.+)$")
      local first = u and total:match("^%S+ (.+)$") == u and a:gsub("%.0$", "") or compact(amount)
      local pair = first .. "/" .. compact(total)
      if not add(pair, CREAM, track) then add(compact(amount), CREAM, track) end
    end
  elseif t.bytes > 0 then
    if not add(amount, CREAM) then add(compact(amount), CREAM) end
  end
  if not running then
    add(tr(TOOL[t.mode][1]), TOOL[t.mode][2], track)
  elseif quiet then
    local age = math.floor(t.quiet / 1000)
    if not add(tr("no data for {}s", age), AMBER, track) then add(tr("…{}s", age), AMBER, track) end
  elseif t.speed >= 1 and t.bytes > 0 then
    if add(tr("{}/s", size(t.speed)), ICE, track) and part and part < 1 then
      local left = math.ceil((t.total - t.bytes) / t.speed)
      if left < 6000 then add(tr("≈{} left", clock(1000 * left)), MUTED, (file and 28 or 14) + gap) end
    end
  elseif t.bytes == 0 and not part then
    add(tr("waiting for result"), MUTED)
  end

  if not part and active and not quiet and right > x + gap then
    x = c:text(x + gap, 0, SPIN[math.floor(t.ms / 200) % #SPIN + 1], PINK)
  end
  local room_for_name = right - x - gap - (part and 12 + gap or 0)
  if file and room_for_name >= 8 then
    x = c:text(x + gap, 0, zarya.tail(file, math.min(36, room_for_name)), TEXT)
  end
  if part then
    local wide = math.min(right - x - gap, 48)
    if wide >= 5 then
      -- Show the final eighth only after both the transfer and the save succeed.
      local filled = math.min(math.floor(part * wide * 8), wide * 8 - (done and 0 or 1))
      for i = 0, wide - 1 do
        local units = math.min(8, filled - i * 8)
        local ink = units > 0 and ramp(DAWN, i / (wide - 1)) or nil
        if active and not quiet and units > 0 and units < 8 then
          ink = mix(ink, CREAM, 0.4 + 0.3 * math.sin(t.ms / 180))
        end
        c:put(x + gap + i, 0, EIGHTHS[units] or 32, ink, false, RULE)
      end
    end
  end
  for i, one in ipairs(metrics) do right = c:text(right + gap, 0, one[1], one[2], i == 1) end
end

local function tool_status(c, app, t)
  if t.download and t.mode ~= "draft" then return download(c, app, t) end
  local mode = TOOL[t.mode]
  local drafting = t.mode == "draft"
  local running = t.mode == "run"
  -- Schedule even if the terminal fits only the clock. Calm mode still ticks.
  if running or drafting then zarya.animate(280, 200) end
  local tokens = drafting and t.draft_tokens > 0
  local amount = tokens and tr("{} tok", t.draft_tokens) or size(t.bytes)
  if not drafting and (t.bytes == 0 or t.name == "fetch") then amount = "" end
  local quiet = (drafting or (running and t.bytes > 0)) and t.quiet > 3000
  local elapsed = clock(t.ms)
  local speed = drafting and app.tps
  if not speed and tokens and t.tokens == 0 and t.token_rate and t.quiet < 1000 and t.speed > 0 then
    speed = t.speed
  end
  local rate = speed and share.tps(speed)
  local name = t.name:upper()
  local pad = c.w >= 24 and " " or ""
  local gap = c.w >= 42 and "  " or " "
  local left = len(pad)
  -- Some backends know only the byte size and the reply-wide token count.
  if drafting and not tokens and t.tokens > 0 then
    local both = amount .. " · " .. tr("{} tok", t.tokens)
    if len(both) + len(name) + 4 * left + 3 * len(gap) + len(elapsed) + len(rate or "") <= c.w then amount = both end
  end
  -- Reserve the current call's clock or the draft's TPS before optional metrics.
  local room = c.w - 4 * left - (running and len(elapsed) + 1 or 0)
  if rate then room = room - len(rate) - len(gap) end
  if amount ~= "" and room - len(amount) - len(gap) >= math.min(5, #name) then
    room = room - len(amount) - len(gap)
  else
    amount = ""
  end
  if running and room < 2 then
    c:text(0, 0, elapsed, MINT, true)
    return
  end
  room = math.min(18, room)
  if #name > room then name = name:sub(1, math.max(1, room - 1)) .. "…" end
  local label = pad .. name .. pad
  local x = c:text(left, 0, label, 0x07060f, true, mode[2])
  if running then x = c:text(x + 1, 0, elapsed, MINT, true) end
  local right = c.w - left
  local function metric(value, color)
    local at = right - len(value)
    if at < x + len(gap) + len(amount) + (amount ~= "" and len(gap) or 0) then return false end
    c:text(at, 0, value, color)
    right = at - len(gap)
    return true
  end
  if quiet then
    local age = math.floor(t.quiet / 1000)
    if not metric(tr("no data for {}s", age), AMBER) then metric(tr("…{}s", age), AMBER) end
    if drafting then metric(elapsed, MUTED) end
  elseif drafting then
    if rate then metric(rate, MINT) end
    metric(elapsed, MUTED)
    if not rate and not t.token_rate and t.quiet < 1000 and t.speed >= 1 then
      metric(tr("{}/s", size(t.speed)), MINT)
    end
  end
  right = right - len(amount)
  if right <= x then return end
  c:text(right, 0, amount, CREAM, true)
  local state = running and t.bytes == 0 and tr("waiting for result") or tr(mode[1])
  if running and app.fx == "full" and x + 4 <= right then
    x = c:text(x + 1, 0, SPIN[math.floor(t.ms / 200) % #SPIN + 1], mode[2])
  end
  if x + len(state) + 2 <= right then x = c:text(x + 1, 0, state, mode[2]) end
  if not app.private and t.file ~= "" and right - x >= 9 then
    c:text(x + 1, 0, zarya.tail(base(t.file), right - x - 3), TEXT)
  end
end

local shown = zarya.state("shown", { at = 0 })
zarya.slot("status", 1, function(c, app)
  if app.loading then return loading(c, app) end
  if shown.phase ~= app.phase then shown.from, shown.phase, shown.at = shown.color, app.phase, app.now end
  local tool = app.tool
  if tool and ((app.phase == "draft" and tool.mode == "draft") or (app.phase == "act" and tool.mode ~= "draft")) then
    return tool_status(c, app, tool)
  end
  local solved = app.fx == "full" and (app.now - shown.at) / 320 or 1
  if solved < 1 then zarya.animate(50, 33) end
  local phase = PHASE[app.phase]
  if not phase then return end
  -- One color flows into the next.
  local color = solved < 1 and shown.from and mix(shown.from, phase[2], solved) or phase[2]
  shown.color = color
  if app.active then
    zarya.animate(120, 50)
    if app.fx == "full" then color = mix(color, 0xffffff, (math.sin(app.now / 260) + 1) * 0.18) end
  end
  local label = " " .. tr(app.phase == "draft" and DRAFT[app.draft] or phase[1]) .. " "
  local x = c:reveal(1, 0, label, solved, 2, app.active and 0x07060f or color, true, app.active and color or nil)
  if app.tps then
    local rate = share.tps(app.tps)
    if x + len(rate) + 2 <= c.w then x = c:text(x + 1, 0, rate, MINT, true) end
  end
  local right = clock(app.elapsed)
  local function add(text)
    if x + len(right) + len(text) + 5 <= c.w then right = right .. " · " .. text end
  end
  if (app.tool_failed or 0) > 0 then add(tr("errors {}", app.tool_failed)) end
  if (app.tool_count or 0) > 0 then add(tr("calls {}", app.tool_count)) end
  if app.queued > 0 then add(tr("{} waiting", app.queued)) end
  local amount = share.output(app)
  if amount then add(amount) end
  if app.turn > 1 then add(tr("turn {}", app.turn)) end
  local at = c.w - len(right) - 1
  if app.crew and at - x > 5 then c:text(x + 1, 0, zarya.tail(app.crew, at - x - 2), TEXT) end
  if at > x then c:text(at, 0, right, MUTED) end
end)

--- The pulse of the agent, on the line above the field. Every phase moves in its own way and in its own color, one flows into
--- the next, and the speed of the model drives them. They return the light at a place `p` from 0 to 1. `t` is a clock that
--- runs faster with more tokens, `x` the column, `age` the milliseconds since the phase began.
local sin, cos, abs, floor, min, max, clamp = math.sin, math.cos, math.abs, math.floor, math.min, math.max, zarya.clamp
local MOTION = {
  -- Reads: a light runs along the line, again and again.
  wait = function(p, t) local d = (t * 0.5 - p) % 1.3; return d < 0.45 and (1 - d / 0.45) ^ 2 or 0 end,
  -- Thinks: two slow waves go through each other.
  think = function(p, t) return (0.5 + 0.5 * sin(p * 11 + t * 1.9)) * (0.5 + 0.5 * sin(p * 6.3 - t * 1.3)) end,
  -- Answers: narrow crests hurry to the right.
  write = function(p, t) return (0.5 + 0.5 * sin(p * 25 - t * 6)) ^ 4 end,
  -- Writes a file or a command: dashes march in step.
  draft = function(_, t, x) return (x - floor(t * 12)) % 10 < 5 and 0.85 or 0.08 end,
  -- A tool runs: a light goes from edge to edge and back.
  act = function(p, t) return max(0, 1 - abs(p - abs(t * 0.7 % 2 - 1)) * 5) ^ 1.5 end,
  -- Waits for the user: all of it breathes, most of all in the middle.
  ask = function(p, _, _, age) return (0.5 - 0.5 * cos(age * 0.0042)) * (1 - abs(p - 0.5) * 1.4) end,
  -- Folds the memory: waves run from the edges to the middle.
  fold = function(p, t) return (0.5 + 0.5 * sin(abs(p - 0.5) * 30 + t * 5)) ^ 3 end,
  -- The ends: one ring runs outwards, one falls inwards, or it flashes.
  done = function(p, _, _, age) return max(0, 1 - abs(abs(p - 0.5) * 2 - age / 620) * 4) * clamp(1.7 - age / 620) end,
  stop = function(p, _, _, age) return max(0, 1 - abs(abs(p - 0.5) * 2 - 1 + age / 700) * 4) * clamp(1.3 - age / 700) end,
  fail = function(_, _, _, age) return (0.5 + 0.5 * cos(age * 0.021)) * clamp(1 - age / 900) end,
  -- Nothing to do: a slow breath, and after a while it sleeps.
  rest = function(p, _, _, age) return max(0, 1 - abs(p - 0.5) * 2.6) * (0.5 - 0.5 * cos(age * 0.0021)) * 0.8 * clamp((45000 - age) / 3000) end,
}
local SPEAKS, ENDS = { think = true, write = true, draft = true }, { done = true, stop = true, fail = true }
local BARS = zarya.glyphs "▁▂▃▄▅▆▇█"
-- Other extensions can read `name`, `energy` from 0 to 1, and `clock`.
local beat = zarya.state("beat", { list = {}, at = 0, before = 0, clock = 0, energy = 0, tick = 0, since = 0, name = "rest", last = "rest" })
share.pulse = beat
local function hue(name) return name == "rest" and mix(VIOLET, ICE, 0.3) or PHASE[name][2] end

zarya.slot("rule", 1, function(c, app)
  if c.w < 2 or app.fx ~= "full" then return end
  local now, phase = app.now, app.phase
  local raw = app.active and (MOTION[phase] and not ENDS[phase] and phase or "wait") or ENDS[phase] and phase or "rest"
  if beat.raw ~= raw then beat.raw, beat.turned = raw, now end
  local name = ENDS[raw] and now - beat.turned > 1200 and "rest" or raw
  if beat.name ~= name then beat.last, beat.name, beat.since = beat.name, name, now end
  local age, passed = now - beat.since, min(100, now - beat.tick)
  beat.tick = now
  local flow = share.rhythm and share.rhythm.sample(app)
  local wanted = not app.active and 0 or flow and flow.level or SPEAKS[name] and clamp(0.15 + app.rate / 70) or 0.3
  beat.energy = beat.energy + (wanted - beat.energy) * (1 - math.exp(-passed / 350))
  beat.clock = beat.clock + passed / 1000 * (0.6 + 1.6 * beat.energy)

  -- What was written and in which phase, one bar for every 120 milliseconds. At the end the bars sink.
  local list = beat.list
  if app.active and now - beat.at >= 120 then
    if app.elapsed < 200 then list = {}; beat.list = list end
    local amount = flow and (flow.speed * .12) or max(0, app.written - beat.before)
    list[#list + 1] = { SPEAKS[name] and amount or 0, hue(name) }
    beat.at, beat.before = now, app.written
    if #list > 1000 then table.remove(list, 1) end
  end
  local sink = app.active and 1 or clamp(1 - (now - beat.turned) / 800)
  if sink == 0 and name == "rest" and age > 45000 then return end
  zarya.animate(150, name == "rest" and age > 1500 and 90 or 33)
  local peak = 2
  for i = max(1, #list - c.w + 1), #list do peak = max(peak, list[i][1]) end
  local color, before, blend = hue(name), hue(beat.last), zarya.ease(age / 420)
  local move, moved, power = MOTION[name], MOTION[beat.last], SPEAKS[name] and 0.5 + 0.5 * beat.energy or 0.9
  for x = 0, c.w - 1 do
    local p, one = x / (c.w - 1), sink > 0 and list[#list - c.w + 1 + x]
    local v = one and one[1] / peak * sink or 0
    local tone = v > 0 and mix(RULE, one[2], (0.3 + 0.55 * p) * sink) or RULE
    if blend < 1 then tone = mix(tone, before, moved(p, beat.clock, x, age + 9000) * (1 - blend) * 0.9) end
    -- In steps, so that not every cell changes in every frame.
    local light = floor(move(p, beat.clock, x, age) * power * blend * 14 + 0.5) / 14
    tone = mix(mix(tone, color, light), 0xffffff, light ^ 4 * 0.35)
    c:put(x, 0, sink == 0 and 0x2500 or BARS[v > 0 and max(2, floor(min(1, v) * 7 + 0.5) + 1) or 1], tone)
  end
end)

zarya.slot("footer", 1, function(c, app)
  local x = 1
  if app.private then
    x = c:text(x, 0, " " .. tr "PRIVATE" .. " ", 0x07060f, true, MINT) + 1
  end
  x = c:text(x, 0, BRAND, gradient(len(BRAND)), true)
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
