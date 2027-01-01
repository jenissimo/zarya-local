-- What an extension sees as `zarya`, and how one version of it takes the place of another while everything runs.
local ffi = require("ffi")
ffi.cdef [[
  typedef struct { uint32_t ch, fg, bg, attr; } zarya_cell;
  typedef struct { uint32_t at, n; float age; } zarya_letter;
]]
local floor, byte = math.floor, string.byte

local core = { app = {}, awake = 0, rest = 16, now = 0, fresh = 0 }
local modules, order, states, reports, says, sends = {}, {}, {}, {}, {}, {}
local theme = {}

local NONE = 0xff000000
--- `share` is for what extensions have for each other.
local lib = { NONE = NONE, app = core.app, share = {} }

--- The characters of a string as numbers.
local function chars(s)
  local i, n = 1, #s
  return function()
    if i > n then return end
    local a = byte(s, i)
    if a < 0x80 then i = i + 1; return a end
    local more = a >= 0xf0 and 3 or a >= 0xe0 and 2 or 1
    local v = a % (more == 3 and 8 or more == 2 and 16 or 32)
    for k = 1, more do v = v * 64 + (byte(s, i + k) or 128) % 64 end
    i = i + more + 1
    return v
  end
end
lib.chars = chars
function lib.len(s) local n = 0; for _ in chars(s) do n = n + 1 end; return n end

--- The end of a text that is too long.
function lib.tail(s, room)
  local over = lib.len(s) - room
  if over <= 0 then return s end
  return "…" .. s:gsub("[%z\1-\127\194-\244][\128-\191]*", "", over + 1)
end

function lib.mix(a, b, t)
  if t <= 0 then return a elseif t >= 1 then return b end
  local ar, ag, ab = floor(a / 65536), floor(a / 256) % 256, a % 256
  local br, bg, bb = floor(b / 65536), floor(b / 256) % 256, b % 256
  return floor(ar + (br - ar) * t) * 65536 + floor(ag + (bg - ag) * t) * 256 + floor(ab + (bb - ab) * t)
end
function lib.ramp(stops, t)
  local at = math.max(0, math.min(1, t)) * (#stops - 1)
  local i = math.min(#stops - 2, floor(at))
  return lib.mix(stops[i + 1], stops[i + 2], at - i)
end
function lib.hash(a, b)
  local v = math.sin(a * 12.9898 + (b or 0) * 78.233) * 43758.5453
  return v - floor(v)
end

function lib.clamp(t) return t <= 0 and 0 or t >= 1 and 1 or t end
function lib.ease_out(t) return 1 - (1 - lib.clamp(t)) ^ 3 end
function lib.ease_in(t) return lib.clamp(t) ^ 3 end
function lib.ease(t)
  t = lib.clamp(t)
  return t < 0.5 and 4 * t * t * t or 1 - (2 - 2 * t) ^ 3 / 2
end
--- The characters of a string as a list of numbers.
function lib.glyphs(s) local out = {}; for ch in chars(s) do out[#out + 1] = ch end; return out end
-- All of them take one column.
local CIPHER = lib.glyphs "ΔΞΨΩΣΛΠФЖЮЩЯЭ§¤ø±÷×¬∂∑√∞≈≠╳╬╪┼ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ"
--- A sign in the place of a letter that is not solved yet.
function lib.cipher(a, frame) return CIPHER[floor(lib.hash(a, frame) * #CIPHER) + 1] end
--- A letter or a digit that takes one column.
function lib.letter(ch) return ch >= 0x30 and ch <= 0x39 or ch >= 0x41 and ch <= 0x5a or ch >= 0x61 and ch <= 0x7a or ch >= 0xc0 and ch < 0x1100 end

-- A part of the screen. Rows outside of it are cut off, so a header can be scrolled half away.
local Canvas = {}
Canvas.__index = Canvas
--- A clipped view with its own origin. Only valid during the current frame.
function Canvas:window(x, y, w, h)
  assert(x >= 0 and y >= 0 and w >= 0 and h >= 0 and x + w <= self.w and y + h <= self.h)
  return setmetatable({ cells = self.cells, stride = self.stride, x = self.x + x, y = self.y + y,
    w = w, h = h, top = self.top, bottom = self.bottom }, Canvas)
end
function Canvas:put(x, y, ch, fg, bold, bg)
  local row = self.y + y
  if x < 0 or x >= self.w or y < 0 or y >= self.h or row < self.top or row >= self.bottom then return end
  local c = self.cells[row * self.stride + self.x + x]
  c.ch, c.fg, c.bg, c.attr = ch, fg or NONE, bg or NONE, bold and 1 or 0
end
--- Returns the column after the text. `fg` can be a function of the place in the text.
function Canvas:text(x, y, s, fg, bold, bg)
  local i = 0
  for ch in chars(s) do
    self:put(x, y, ch, type(fg) == "function" and fg(i) or fg, bold, bg)
    x, i = x + 1, i + 1
  end
  return x
end
--- The cell of the screen at this place, if there is one: ch, fg, bg, attr.
function Canvas:cell(x, y)
  x, y = floor(x + 0.5), floor(y + 0.5)
  local row = self.y + y
  if x < 0 or x >= self.w or y < 0 or y >= self.h or row < self.top or row >= self.bottom then return end
  return self.cells[row * self.stride + self.x + x]
end
--- In "chat": the letters that have just come, the newest one first. Every step gives the cell, its column and row, the number
--- of the letter in the text and its age in milliseconds.
function Canvas:fresh()
  local list, count, i = core.fresh > 0 and ffi.cast("zarya_letter*", core.letters), core.fresh, -1
  local cells, stride = self.cells, self.stride
  return function()
    i = i + 1
    if i >= count then return end
    local one = list[i]
    local at = one.at
    return cells[at], at % stride, floor(at / stride), one.n, one.age
  end
end
--- In "chat": the column and the row where the next letter will be, if one is expected.
function Canvas:pen() return core.pen_x, core.pen_y end
--- Like put, but what lies behind stays, and the place can be a fraction.
function Canvas:over(x, y, ch, fg, bold, bg)
  local c = self:cell(x, y)
  if not c then return end
  c.ch, c.fg, c.attr = ch, fg or NONE, bold and 1 or 0
  if bg then c.bg = bg end
end
--- Text that is being solved: `p` goes from 0 to 1. Returns the column after it.
function Canvas:reveal(x, y, s, p, seed, fg, bold, bg)
  local n, i, frame = p < 1 and lib.len(s) or 1, 0, floor(core.now / 55)
  for ch in chars(s) do
    if p < 1 and lib.letter(ch) and p < i / n * 0.65 + lib.hash(i, seed) * 0.35 then ch = lib.cipher(i + seed, frame) end
    self:over(x, y, ch, type(fg) == "function" and fg(i) or fg, bold, bg)
    x, i = x + 1, i + 1
  end
  return x
end
--- Moves the colors of a cell towards another one.
function Canvas:tint(x, y, color, t)
  local c = self:cell(x, y)
  if not c then return end
  if c.fg < NONE then c.fg = lib.mix(c.fg, color, t) end
  if c.bg < NONE then c.bg = lib.mix(c.bg, color, t) end
end
function Canvas:fill(color)
  for y = 0, self.h - 1 do
    for x = 0, self.w - 1 do self:put(x, y, 32, NONE, false, color) end
  end
end
--- Two pixels in every cell, one above the other. `px` has rows of `w`, from zero.
function Canvas:pixels(px)
  local w = self.w
  for y = 0, self.h - 1 do
    for x = 0, w - 1 do
      local top, low = px[y * 2 * w + x], px[(y * 2 + 1) * w + x]
      if top == low then self:put(x, y, 32, NONE, false, low) else self:put(x, y, 0x2580, top, false, low) end
    end
  end
end
local DOTS = { { 1, 2, 4, 64 }, { 8, 16, 32, 128 } }
--- A thin line. `color` gets the place on it, from 0 to 1.
function Canvas:line(x0, y0, x1, y1, color)
  local steps, last, bits = math.ceil(math.max(math.abs(x1 - x0) * 2, math.abs(y1 - y0) * 4, 1)), nil, 0
  for n = 0, steps do
    local k = n / steps
    local px, py = floor((x0 + (x1 - x0) * k) * 2 + 0.5), floor((y0 + (y1 - y0) * k) * 4 + 0.5)
    local x, y = floor(px / 2), floor(py / 4)
    if last ~= x * 4096 + y then last, bits = x * 4096 + y, 0 end
    local dot = DOTS[px % 2 + 1][py % 4 + 1]
    if bits % (dot * 2) < dot then bits = bits + dot end
    self:over(x, y, 0x2800 + bits, color(k), true)
  end
end
local canvas = setmetatable({}, Canvas)

-- The picture above everything else. A new one takes the place of the old one.
local stage

-- Our own tools. A tool in Lua hands them over to the thread of the agent and sleeps until they are done.
local natives = {}
for _, name in ipairs { "read", "bash", "edit", "write", "grep", "find", "ls", "job", "ask", "workflow", "reach", "allow", "agent", "facts", "fetch" } do
  local function native(args)
    if not coroutine.running() then error("zarya." .. name .. " works only while a tool runs", 2) end
    return coroutine.yield(name, args or {})
  end
  lib[name], natives[native] = native, name
end

--- What the user has said so far and the files the agent has changed: { asked, changed }.
local facts = lib.facts
function lib.facts()
  local said, out = facts(), { asked = {}, changed = {} }
  for text in said.text:gmatch("[^%z]+") do out.asked[#out.asked + 1] = text end
  for path in (said.view or ""):gmatch("[^\n]+") do out.changed[#out.changed + 1] = path end
  return out
end

local function short(text, bytes)
  if #text <= bytes then return text end
  -- Not in the middle of a letter.
  while bytes > 0 and byte(text, bytes + 1) >= 0x80 and byte(text, bytes + 1) < 0xC0 do bytes = bytes - 1 end
  return text:sub(1, bytes)
end
--- As many requests as fit into so many bytes. The first one usually holds the task itself, and the last ones change it.
function lib.fitting(asked, room)
  local first = short(asked[1], room / 2)
  local from = #asked + 1
  room = room - #first
  while from > 2 and #asked[from - 1] <= room do
    from = from - 1
    room = room - #asked[from]
  end
  local out = { first }
  if from > 2 then out[2] = "(" .. from - 2 .. " requests are left out here)" end
  for i = from, #asked do out[#out + 1] = asked[i] end
  return out
end

-- What would go around the sandbox by accident is not there.
local safe = {
  os = { time = os.time, clock = os.clock, date = os.date, difftime = os.difftime, getenv = os.getenv },
  io = setmetatable({}, { __index = function(_, name) error("no io." .. name .. " in an extension: use zarya.read, zarya.write or zarya.bash inside a tool", 2) end }),
}

local ESCAPES = { ['"'] = '\\"', ["\\"] = "\\\\", ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t" }
local function quoted(s)
  return '"' .. s:gsub('[%c"\\]', function(c) return ESCAPES[c] or ("\\u%04x"):format(byte(c)) end) .. '"'
end
--- By hand, because the order is part of what the model reads.
local function schema(args)
  local need, props = {}, {}
  for _, arg in ipairs(args) do
    local name, kind, about = arg[1], arg[2], arg[3]
    if type(name) ~= "string" or type(kind) ~= "string" then error("an argument is { name, type, description }", 0) end
    local optional = kind:sub(-1) == "?"
    if optional then kind = kind:sub(1, -2) else need[#need + 1] = quoted(name) end
    local out = { '"type":' .. quoted(kind) }
    if arg.enum then
      local all = {}
      for i, value in ipairs(arg.enum) do all[i] = quoted(value) end
      out[#out + 1] = '"enum":[' .. table.concat(all, ",") .. "]"
    end
    if arg.items then out[#out + 1] = '"items":' .. (type(arg.items) == "string" and '{"type":' .. quoted(arg.items) .. "}" or schema(arg.items)) end
    if about then out[#out + 1] = '"description":' .. quoted(about) end
    props[#props + 1] = quoted(name) .. ":{" .. table.concat(out, ",") .. "}"
  end
  return '{"type":"object",' .. (need[1] and '"required":[' .. table.concat(need, ",") .. "]," or "") .. '"properties":{' .. table.concat(props, ",") .. "}}"
end

local function report(module, text) reports[#reports + 1] = module.name .. ": " .. text end
function core.report() return table.remove(reports, 1) end
--- A note for the user in the conversation.
function lib.say(text) says[#says + 1] = tostring(text) end
function core.said() return table.remove(says, 1) end

--- A task for the agent, after a command. The user sees `shown` in the conversation.
function lib.send(text, shown) sends[#sends + 1] = { tostring(text), tostring(shown or text) } end
function core.sent()
  local one = table.remove(sends, 1)
  if one then return one[1], one[2] end
end

--- What the user has chosen, kept between two starts. With a value it changes it.
function lib.setting(name, ...) return core.setting(name, ...) end
function lib.blood_tools() return core.blood_tools == true end

--- The files prompts/*.md, agents/*.md or skills/*/SKILL.md, ours and those in ~/.zarya: { name, path, head, text }.
function lib.texts(kind)
  local out = {}
  for i, one in ipairs(core.texts(kind)) do
    local top, rest = one.source:gsub("\r\n", "\n"):match("^%-%-%-\n(.-)\n%-%-%-\n(.*)$")
    local head = {}
    for line in (top or ""):gmatch("[^\n]+") do
      local key, value = line:match("^([%w_-]+):%s*(.-)%s*$")
      if key then head[key] = value:match('^"(.*)"$') or value:match("^'(.*)'$") or value end
    end
    out[i] = { name = one.name, path = one.path, head = head, text = (rest or one.source):gsub("^%s+", ""):gsub("%s+$", "") }
  end
  return out
end

--- Every effect there is, see z.effect.
function lib.effects()
  local out = {}
  for _, name in ipairs(order) do
    for _, effect in ipairs(modules[name].effects) do out[#out + 1] = effect end
  end
  return out
end
--- A text in the language of the user: the source has it in English, lang/ru.json in Russian. The places {} take the values,
--- "{} file|{} files" has forms for one and many. What the core shows by itself, such as titles of tools, needs no call.
function lib.tr(text, ...) return core.tr(text, ...) end
--- An event for the other extensions.
function lib.signal(event, value) core.emit(event, value) end

--- Puts Markdown documents before the user when the task is over, the first one on top. `paths` is one path or a list,
--- `remarks` a list of { quote, text, options }. Returns the quotes that are not in them, or nothing and the reason.
function lib.open(paths, remarks)
  if not core.open then return nil, "there is no screen" end
  return core.open(type(paths) == "table" and paths or { paths }, remarks or {})
end

--- Whether the agent may change this file.
function lib.may_change(path) return not core.may_change or core.may_change(path) end

local function dress()
  theme = {}
  for _, name in ipairs(order) do
    for key, color in pairs(modules[name].theme or {}) do theme[key] = color end
  end
  core.looks = (core.looks or 0) + 1
end

local function api(module)
  -- `dir` is the folder of the extension.
  local z = setmetatable({ dir = module.dir }, { __index = lib })
  --- Events: "open" at the start, with true if a new conversation begins, "new" after /new, "task", "call", "result", "finish", "settled", and "crew" when a subagent begins, with its role, and when it
  --- ends, with false. "click" comes with the place { x, y }, and "edge" with 1 or -1 when there is nothing more to scroll to
  --- above or below. What the function returns goes to the model:
  --- after "call" as the reason why it is refused, after "result" as a note, after "finish" as something to go on with.
  function z.on(event, fn) module.events[event] = fn end
  --- A line in the rules for the model.
  function z.rule(text) module.rules[#module.rules + 1] = text end
  --- A tool for the model, see lua/tools.lua.
  function z.tool(tool)
    if type(tool.name) ~= "string" or not tool.name:match("^[%w_-]+$") then error("a tool needs a name of letters, digits, _ and -", 2) end
    if type(tool.description) ~= "string" or type(tool.run) ~= "function" then error("the tool " .. tool.name .. " needs a description and run", 2) end
    tool.json = '{"type":"function","function":{"name":' .. quoted(tool.name) .. ',"description":' .. quoted(tool.description) .. ',"parameters":' .. schema(tool.args or {}) .. "}}"
    module.tools[#module.tools + 1] = tool
  end
  --- A server of models: where it is, what it has, how to start and stop it. See lua/servers.lua.
  function z.server(server)
    if type(server.address) ~= "string" or type(server.models) ~= "table" then error("a server needs an address and models", 2) end
    for _, model in ipairs(server.models) do
      if type(model.id) ~= "string" then error("a model needs an id", 2) end
    end
    module.servers[#module.servers + 1] = server
  end
  --- Takes a tool away from the model.
  function z.without(name) module.without[name] = true end
  --- Builds the whole text for the model out of `tools`, a list of { name, about }, and `rules`.
  function z.prompt(fn) module.prompt = fn end
  --- So many tokens the model may think at a stretch without writing or calling anything. Then "finish" comes with "thoughts"
  --- as the reason, see lua/keeper.lua. An answer that only repeats itself ends at once, with "loop".
  function z.thoughts(most) module.thoughts = most end
  --- How a conversation that has become too long is folded, see lua/fold.lua.
  function z.fold(how) module.fold = how end
  --- `always` lets it run while the agent works. Such a command may not start a task.
  function z.command(name, about, fn, always) module.commands[name] = { about = about, run = fn, always = always } end
  --- For commands that come and go: the function returns a list of { name, about, hint, run }. A hint like <idea> means that
  --- the command needs words after it, [idea] that it can have them.
  function z.commands(fn) module.offers = fn end
  --- Suggestions for the next message, see lua/next.lua.
  function z.next(how) module.next = how end
  --- slot: "header", "status" or "footer". `height` is a number or a function of the width.
  --- "rule" is the line above the field, "chat" lies over the conversation that is drawn already, and "last" over the whole
  --- finished picture. Their heights do not count. In "chat" there are c:fresh(), c:pen() and app.marks, see lua/motion.lua.
  --- "screen" lies over all of these parts, before the theme gets its colors, and app.place tells where they are: `view` rows of
  --- conversation, then the menu or the question, the status in the row `low`, a line, `field` rows and so on. See lua/juice.lua.
  function z.slot(name, height, draw) module.slots[name] = { height = height, draw = draw } end
  --- `tube` is a list of colors from dark to bright: everything is shown in them then, by its brightness.
  function z.theme(colors)
    module.theme = colors
    if modules[module.name] == module then dress() end
  end
  --- The reader of documents and the answers in the chat: { colors, sizes, signs, keys }, each by name, see reader/src/look.rs.
  function z.reader(how)
    module.reader = how
    if modules[module.name] == module then dress() end
  end
  --- A table that outlives the reload of the file.
  function z.state(name, initial)
    local key = module.name .. "/" .. name
    if states[key] == nil then states[key] = initial end
    return states[key]
  end
  --- Go on drawing for so many milliseconds, with a frame in `every` milliseconds.
  function z.animate(ms, every)
    core.awake = math.max(core.awake, core.now + ms)
    core.rest = math.min(core.rest, every or 16)
  end
  --- A picture above everything else: { frame, key, w, h, quiet, done }. `frame(c, t, app)` gets its age in milliseconds and
  --- returns true as long as it goes on. `key(name, char, shift)` returns true if the key was for the picture, any other one closes it.
  --- `w` and `h` up to 1 are a share of the screen. A quiet one leaves the keyboard to the field.
  --- `pass_chars` lets the editor receive an unhandled character even with a key handler.
  function z.show(show)
    -- A transient banner (e.g. after folder access) must not replace the
    -- interactive screen that was suspended for the question.
    if show.quiet and stage and not stage.show.quiet then return end
    stage = { show = show, module = module }
    z.animate(100)
  end
  --- An effect for the logo: { name, about, make }, see lua/effects.lua.
  function z.effect(effect) module.effects[#module.effects + 1] = effect end
  --- What the window is called: a function that gets `app`.
  function z.title(fn) module.title = fn end
  return z
end

local function settle()
  order = {}
  for name in pairs(modules) do order[#order + 1] = name end
  -- What the user has added comes after ours and so wins.
  table.sort(order, function(a, b)
    local la, lb = modules[a].layer, modules[b].layer
    if la ~= lb then return la < lb end
    -- The model reads the basic tools before the others.
    if (a == "tools.lua") ~= (b == "tools.lua") then return a == "tools.lua" end
    return a < b
  end)
  dress()
end
function core.color(name) return theme[name] end
--- A color of the look by its name, such as "text", "dim", "code" or "accent". Nothing if the look has none.
lib.color = core.color
function core.reading()
  local out = { colors = {}, sizes = {}, signs = {}, keys = {} }
  for _, name in ipairs(order) do
    for kind, all in pairs(out) do
      for key, value in pairs((modules[name].reader or {})[kind] or {}) do all[key] = value end
    end
  end
  return out
end

--- Takes the new version, or returns why it cannot be used. The old one stays then.
function core.load(name, source, layer, dir)
  local chunk, why = loadstring(source, "@" .. name)
  if not chunk then return why end
  local module = { name = name, events = {}, commands = {}, slots = {}, rules = {}, tools = {}, without = {}, servers = {}, effects = {}, layer = layer, dir = dir }
  setfenv(chunk, setmetatable({ zarya = api(module), os = safe.os, io = safe.io }, { __index = _G }))
  local ok, failed = pcall(chunk)
  if not ok then return tostring(failed) end
  local old = modules[name]
  if old then old.old = nil end
  module.old = old
  modules[name] = module
  settle()
end
function core.drop(name) modules[name] = nil; settle() end

--- A version that breaks while it works gives its place back to the one before it.
local function guard(module, fn, ...)
  local ok, result = pcall(fn, ...)
  if ok then return true, result end
  if module.old and modules[module.name] == module then
    modules[module.name] = module.old
    report(module, lib.tr("{} (went back to the version before)", tostring(result)))
  else
    module.events, module.slots, module.commands, module.rules, module.prompt = {}, {}, {}, {}, nil
    module.tools, module.without, module.fold, module.next, module.offers = {}, {}, nil, nil, nil
    module.thoughts = nil
    module.effects, module.title, module.reader = {}, nil, nil
    report(module, lib.tr("{} (the extension is off)", tostring(result)))
  end
  settle()
  return false
end

local function slot(name)
  for i = #order, 1, -1 do
    local module = modules[order[i]]
    if module.slots[name] then return module, module.slots[name] end
  end
end
function core.height(name, w)
  local module, s = slot(name)
  if not s then return 0 end
  if type(s.height) == "number" then return s.height end
  local ok, h = guard(module, s.height, w)
  return ok and h or 0
end
function core.draw(name, cells, stride, x, y, w, h, top, bottom)
  local module, s = slot(name)
  if not s then return end
  local c = canvas
  c.cells, c.stride, c.x, c.y, c.w, c.h, c.top, c.bottom = ffi.cast("zarya_cell*", cells), stride, x, y, w, h, top, bottom
  guard(module, s.draw, c, core.app)
end

local above = setmetatable({}, Canvas)
local function finish()
  local over = stage
  stage = nil
  -- One more frame shows what lies below.
  core.awake, core.rest = math.max(core.awake, core.now + 100), 1
  if over.show.done then guard(over.module, over.show.done) end
end
function core.dismiss()
  if stage then finish() end
end
--- Draws the picture. Returns whether the keyboard is its own.
function core.show(cells, w, h)
  if not stage then return false end
  local one, show, c = stage, stage.show, above
  one.since = one.since or core.now
  local function size(want, room) return not want and room or want <= 1 and floor(room * want) or math.min(room, want) end
  c.w, c.h = size(show.w, w), size(show.h, h)
  c.cells, c.stride, c.x, c.y, c.top, c.bottom = ffi.cast("zarya_cell*", cells), w, floor((w - c.w) / 2), floor((h - c.h) / 2), 0, h
  local ok, on = guard(one.module, show.frame, c, core.now - one.since, core.app)
  if stage ~= one then return false end
  if not (ok and on) then finish() return false end
  core.awake, core.rest = math.max(core.awake, core.now + 100), math.min(core.rest, 33)
  return not show.quiet
end
--- Whether the picture has taken this key. What was typed over it still goes to the field.
function core.key(name, char, shift)
  if not stage or stage.show.quiet then return false end
  local show = stage.show
  if show.key then
    local ok, on = guard(stage.module, show.key, name, char, shift)
    if ok and on then return true end
  end
  finish()
  return name ~= "other" and (name ~= "char" or (show.key ~= nil and not show.pass_chars))
end
function core.title()
  for i = #order, 1, -1 do
    local module = modules[order[i]]
    if module.title then
      local ok, text = guard(module, module.title, core.app)
      return ok and text and tostring(text):gsub("%c", " ") or nil
    end
  end
end

function core.emit(event, value)
  local said = {}
  for _, name in ipairs(order) do
    local module = modules[name]
    if module and module.events[event] then
      local ok, text = guard(module, module.events[event], value)
      if not ok and event == "call" then return "Not run: tool policy failed in " .. name end
      if ok and text then said[#said + 1] = tostring(text) end
    end
  end
  return said[1] and table.concat(said, "\n")
end
--- The tools that count: a later one takes the place of an earlier one of the same name.
local function tools()
  local all, at, gone, out = {}, {}, {}, {}
  for _, name in ipairs(order) do
    for _, tool in ipairs(modules[name].tools) do
      at[tool.name] = at[tool.name] or #all + 1
      all[at[tool.name]] = { tool = tool, module = modules[name] }
    end
    for tool in pairs(modules[name].without) do gone[tool] = true end
  end
  for _, one in ipairs(all) do
    if not gone[one.tool.name] then out[#out + 1] = one; out[one.tool.name] = one end
  end
  return out
end
--- What the server gets.
function core.tools(list)
  local out = {}
  for i, one in ipairs(list or tools()) do out[i] = one.tool.json end
  return "[" .. table.concat(out, ",") .. "]"
end

--- What the user has added comes first.
function core.servers()
  local out = {}
  for i = #order, 1, -1 do
    for _, server in ipairs(modules[order[i]].servers) do out[#out + 1] = server end
  end
  return out
end

--- Title, subject and rows of the card for a call.
function core.card(name, args)
  local one = tools()[name]
  if not one then return name, "", 6 end
  local tool = one.tool
  local function get(field)
    local value = tool[field]
    if type(value) ~= "function" then return value end
    local ok, said = pcall(value, args)
    if ok then return said end
    -- Arguments that make no sense are the fault of the model. The tool itself will say so.
    return nil
  end
  return lib.tr(tostring(get("title") or name)), tostring(get("what") or ""), tonumber(tool.rows) or 6
end

-- A tool can draw its result into its card, see lua/tools.lua.
local sheet = setmetatable({}, Canvas)
function core.paints(name)
  local one = tools()[name]
  return one ~= nil and type(one.tool.paint) == "function"
end
--- Returns the rows that it takes, or nothing if the card shows the text as it is.
function core.paint(name, text, open, cells, w, h)
  local one = tools()[name]
  if not one or not one.tool.paint then return end
  local c = sheet
  c.cells, c.stride, c.x, c.y, c.w, c.h, c.top, c.bottom = ffi.cast("zarya_cell*", cells), w, 0, 0, w, h, 0, h
  local ok, rows = pcall(one.tool.paint, c, text, open)
  if ok then return tonumber(rows) end
  -- The tool itself still works. Once is enough, every new width would say it again.
  if not one.tool.blamed then
    one.tool.blamed = true
    report(one.module, tostring(rows))
  end
end

-- One call at a time, but a subagent works inside of one.
local work, worker, outer
--- Goes on with the tool. Returns "last" and one of our own tools if its result is the whole answer, "do", a tool and its
--- arguments if the tool in Lua waits for it, or "done" and the result.
function core.go(value)
  local ok, a, b = coroutine.resume(work, value)
  if not ok then
    report(worker.module, worker.tool.name .. ": " .. tostring(a))
    return "done", { text = tostring(a), bad = true }
  end
  if coroutine.status(work) == "suspended" then
    if a == "bash" and not core.guard_ready() then return "done", {bad = true, text = "Not run: guard.lua is unavailable."} end
    return "do", a, b
  end
  if type(a) ~= "table" then a = { text = a == nil and "" or tostring(a) } end
  return "done", a
end
function core.guard_ready()
  local policy = modules["guard.lua"]
  return policy and policy.events.call and lib.share.check_cleanup
end
function core.act(name, args)
  worker = tools()[name]
  -- A model knows tools from elsewhere and tries them.
  if outer and not outer.tools[name] then worker = nil end
  if not worker then return "done", { text = "Tool " .. name .. " not found", bad = true } end
  local run = worker.tool.run
  if natives[run] == "bash" and not core.guard_ready() then return "done", {bad = true, text = "Not run: guard.lua is unavailable."} end
  if natives[run] then return "last", natives[run] end
  work = coroutine.create(run)
  return core.go(args)
end

function core.prompt(only)
  local list, rules, build = {}, {}, nil
  for i, one in ipairs(only or tools()) do
    list[i] = { name = one.tool.name, about = one.tool.about or one.tool.description:match("^[^\n]*") }
    for _, rule in ipairs(one.tool.rules or {}) do rules[#rules + 1] = rule end
  end
  for _, name in ipairs(order) do
    local module = modules[name]
    for _, rule in ipairs(module.rules) do rules[#rules + 1] = rule end
    if module.prompt then build = module end
  end
  if not build then return end
  local _, text = guard(build, build.prompt, list, rules)
  return text
end
--- A subagent begins. Returns what it is told and its tools: all but those for the main agent, or only the named ones.
function core.hire(role, system, names)
  outer = { work, worker, tools = {} }
  local wanted, list = names and {}, {}
  for _, name in ipairs(names or {}) do wanted[name] = true end
  for _, one in ipairs(tools()) do
    if not one.tool.main and (not wanted or wanted[one.tool.name]) then
      list[#list + 1] = one
      outer.tools[one.tool.name] = true
    end
  end
  core.app.crew = role
  core.emit("crew", role)
  return (core.prompt(list) or "") .. "\n\n<role>\n" .. system .. "\n</role>", core.tools(list)
end
function core.fired()
  if outer then work, worker = outer[1], outer[2] end
  outer, core.app.crew = nil, nil
  core.emit("crew", false)
end

function core.thoughts()
  for i = #order, 1, -1 do
    if modules[order[i]].thoughts then return modules[order[i]].thoughts end
  end
end

local function folder()
  for i = #order, 1, -1 do
    if modules[order[i]].fold then return modules[order[i]] end
  end
end
function core.fold(hint)
  local module = folder()
  if not module then return end
  local how = module.fold
  local ok, ask = guard(module, how.ask, hint)
  if ok then return tostring(ask), how.reserve, how.keep, how.notes end
end
function core.folded(asked, changed, notes)
  local module = folder()
  if not module then return end
  local ok, text = guard(module, module.fold.text, asked, changed, notes)
  return ok and tostring(text) or nil
end
--- Returns whether there is such a command, and what it wants to say.
function core.run(name, args)
  for _, m in ipairs(order) do
    local module = modules[m]
    if module.commands[name] then
      local _, said = guard(module, module.commands[name].run, args)
      return true, said and tostring(said)
    end
  end
  for i = #order, 1, -1 do
    local module = modules[order[i]]
    local ok, all = false, nil
    if module.offers then ok, all = guard(module, module.offers) end
    for _, one in ipairs(ok and all or {}) do
      if one.name == name then
        if args == "" and (one.hint or ""):sub(1, 1) == "<" then return true, "/" .. name .. " " .. lib.tr(one.hint) end
        local _, said = guard(module, one.run, args)
        return true, said and tostring(said)
      end
    end
  end
  return false
end
--- Whether the command can run while the agent works.
function core.always(name)
  for _, m in ipairs(order) do
    local command = modules[m].commands[name]
    if command then return command.always == true end
  end
  return false
end
--- Every command as name, what it is for, and whether it needs words after it.
function core.commands()
  local out = {}
  for _, m in ipairs(order) do
    local module = modules[m]
    local names = {}
    for name in pairs(module.commands) do names[#names + 1] = name end
    table.sort(names)
    for _, name in ipairs(names) do out[#out + 1] = { name, lib.tr(tostring(module.commands[name].about or "")), false } end
    if module.offers then
      local ok, all = guard(module, module.offers)
      for _, one in ipairs(ok and all or {}) do out[#out + 1] = { one.name, lib.tr(tostring(one.about or "")), (one.hint or ""):sub(1, 1) == "<" } end
    end
  end
  return out
end

local function nexts()
  for i = #order, 1, -1 do
    if modules[order[i]].next then return modules[order[i]] end
  end
end
--- What to ask the model after its answer, if anything.
function core.next()
  local module = nexts()
  if not module then return end
  local ok, ask = guard(module, module.next.ask)
  return ok and ask or nil
end
function core.steps(answer)
  local module = nexts()
  if not module then return {} end
  local ok, lines = guard(module, module.next.lines, answer)
  return ok and lines or {}
end
return core
