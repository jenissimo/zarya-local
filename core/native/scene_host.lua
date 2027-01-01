-- SPDX-License-Identifier: Apache-2.0
-- Trusted built-ins only: the caller supplies all source strings. No paths or
-- project content enter this renderer. The returned frame owns its bytes.
local zarya, sources = ...
local ffi = require('ffi')
local core, opened, menu, previous_ms, matrix, loading_since
local keys = { tab = true, backtab = true, enter = true, space = true, esc = true,
  left = true, right = true, up = true, down = true, home = true }

local function build()
  if type(sources) ~= 'table' then return false end
  for _, name in ipairs { 'core', 'scenes', 'orbit', 'scene_city', 'scene_road', 'scene_nature', 'look', 'shows' } do
    if type(sources[name]) ~= 'string' or #sources[name] == 0 or #sources[name] > 1048576 then return false end
  end
  local chunk = loadstring(sources.core, '=builtin-core')
  if not chunk then return false end
  local engine = chunk()
  if type(engine) ~= 'table' then return false end
  local settings = {}
  engine.setting = function(name, value)
    if value ~= nil then settings[name] = value end
    return settings[name]
  end
  engine.tr = function(text, ...)
    local args, i = {...}, 0
    return (text:gsub('{}', function() i = i + 1; return tostring(args[i] or '') end))
  end
  local app = engine.app
  app.private, app.chat, app.attended = false, false, false
  app.folder, app.system, app.fx = '', 'windows', 'full'
  app.model, app.effort, app.phase = 'LOCAL', '', 'wait'
  app.now, app.elapsed, app.written, app.turn, app.context, app.limit = 0, 0, 0, 1, 0, 1
  app.__rhythm = zarya.share.rhythm
  local bridge = 'zarya.share.rhythm = zarya.app.__rhythm'
  if zarya.share.radio_meter then
    app.__meter = zarya.share.radio_meter
    bridge = bridge .. '\nzarya.on("orbit_radio", zarya.app.__meter)'
  end
  if engine.load('00-bridge', bridge, 0, '') then return false end
  for i, name in ipairs { 'look', 'scenes', 'scene_city', 'scene_road', 'scene_nature', 'orbit', 'shows' } do
    if engine.load(('builtin-%02d-%s'):format(i, name), sources[name], 0, '') then return false end
  end
  app.__rhythm, app.__meter = nil, nil
  core, opened, menu, matrix = engine, false, false, false
  return true
end

local function sync(ms)
  local from, app = zarya.app, core.app
  -- Only fixed, bounded, content-free fields are copied.
  app.now = ms
  app.active = from.active == true
  local phases = { wait=true, think=true, write=true, draft=true, act=true, ask=true, fold=true, done=true, fail=true, stop=true }
  app.phase = phases[from.phase] and from.phase or 'wait'
  app.draft = from.draft == 'write' and 'write' or from.draft == 'edit' and 'edit' or nil
  app.tool = type(from.tool) == 'table' and { mode = from.tool.mode == 'run' and 'run' or 'done' } or nil
  for _, key in ipairs { 'live_tokens', 'pieces', 'turn', 'elapsed' } do
    local n = from[key]
    app[key] = type(n) == 'number' and n >= 0 and n <= 1073741824 and n or 0
  end
  app.tokens = app.live_tokens
  app.tps = type(from.tps) == 'number' and from.tps > 0 and from.tps <= 10000000 and from.tps or nil
  app.written = app.pieces
end

if not build() then return function() return 'error' end end
-- The existing adapter emits only anonymized, typed observations. In particular
-- do not forward result.name/args or the original task payload to orbit.
zarya.on('task', function() core.emit('task', 'Task') end)
zarya.on('call', function()
  sync(zarya.app.now or 0)
  core.emit('call', {name='tool', args={}})
end)
zarya.on('result', function(value)
  local bad = type(value) == 'table' and value.bad == true
  local ms = type(value) == 'table' and value.ms or 0
  if type(ms) ~= 'number' or ms < 0 or ms > 9007199254740991 then ms = 0 end
  core.emit('result', {name='tool', args={}, bad=bad, seconds=ms/1000})
end)
zarya.on('settled', function() sync(zarya.app.now or 0); core.emit('settled') end)
zarya.on('new', function() build() end)

local function dispatch(action, name, data)
  if type(action) ~= 'string' or type(name) ~= 'string' or type(data) ~= 'string' then return 'error' end
  if action == 'scene' then
    if data ~= '' then return 'error' end
    if name == 'state' then return opened and 'open' or 'closed' end
    if name == 'reset' then return build() and 'closed' or 'error' end
    if name == 'close' then core.dismiss(); opened, menu = false, false; return 'closed' end
    if name == 'open' or name == 'orbit' or name == 'matrix' or name == 'matrix_load' then
      if opened then core.dismiss() end
      matrix = name == 'matrix' or name == 'matrix_load'
      loading_since = name == 'matrix_load' and true or nil
      if name == 'open' then core.emit('open_scenes') else core.run(matrix and 'matrix' or 'orbit', '') end
      opened, menu = true, false
      return 'open'
    end
    if name == 'other' and not matrix then return opened and 'open' or 'closed' end
    if not keys[name] and name ~= 'other' then return 'error' end
    if not opened then return 'closed' end
    if matrix then core.dismiss(); opened = false; return 'closed' end
    if name == 'esc' then
      if menu then core.key('esc'); menu = false else core.dismiss(); opened = false end
    elseif name == 'home' then
      core.dismiss(); core.run('orbit', ''); menu = false
    elseif name == 'backtab' then core.key('tab', nil, true)
    elseif name == 'space' then if not menu then core.key('char', ' ', false) end
    elseif (name == 'up' or name == 'down') and not menu then
      -- Unhandled keys dismiss a core.lua stage; preserve the scene here.
    else
      core.key(name, nil, false)
      if name == 'enter' then menu = not menu end
    end
    return opened and 'open' or 'closed'
  end
  if action ~= 'frame' or name ~= '' or not opened or #data > 32 then return 'error' end
  local sw, sh, sm = data:match('^(%d+) (%d+) (%d+)$')
  if not sw or #sw > 3 or #sh > 3 or #sm > 16 then return 'error' end
  local w, h, ms = tonumber(sw), tonumber(sh), tonumber(sm)
  if w < 1 or w > 256 or h < 1 or h > 200 or ms > 9007199254740991 or (previous_ms and ms < previous_ms) then return 'error' end
  previous_ms = ms
  sync(ms)
  if loading_since == true then loading_since = ms end
  core.app.loading = loading_since and {name='QEngine', seconds=(ms-loading_since)/1000} or nil
  if matrix and not core.app.active then core.app.phase = 'idle' end
  core.now = ms
  -- The original overlay requires 40x14. Render at its minimum size and
  -- crop for tiny terminals rather than asking the scene to draw negative windows.
  local cw, ch = math.max(40, w), math.max(14, h)
  local cells = ffi.new('zarya_cell[?]', cw * ch)
  if not core.show(cells, cw, ch) then opened = false; return 'error' end
  if cw == w and ch == h then return ffi.string(cells, w * h * 16) end
  local out = ffi.new('uint8_t[?]', w * h * 16)
  for y = 0, h - 1 do ffi.copy(out + y*w*16, cells + y*cw, w*16) end
  return ffi.string(out, w*h*16)
end
return function(...)
  local ok, result = pcall(dispatch, ...)
  if not ok or type(result) ~= 'string' or #result == 0 then return 'error' end
  return result
end
