-- SPDX-License-Identifier: Apache-2.0
-- Trusted built-ins only: the caller supplies all source strings. No paths or
-- project content enter this renderer. The returned frame owns its bytes.
local zarya, sources = ...
local ffi = require('ffi')
local core, opened, menu, previous_ms, matrix, loading_since
local prefs = {effect=zarya.app.effect, last_scene=zarya.app.last_scene}
local changes, fx = {}, nil
local header_cells
local keys = { tab = true, backtab = true, enter = true, space = true, esc = true,
  left = true, right = true, up = true, down = true, home = true }

-- Fixed order, 35 ASCII bytes. The high bit of each seven-bit value mutes
-- a control without losing its strength. Never deserialize Lua source.
local presets = { [0]='own', 'day','phosphor','green','amber','dawn','arcade','off' }
local controls = { 'bloom','burn','scanlines','mask','curve','bezel','vignette','phosphor',
  'kind','fringe','noise','flicker','band','jitter','light','spread' }
local modes = { [0]='off', 'work', 'always' }
local function pack_crt(p)
  local preset, mode, disabled = 0, 0, {}
  for i,v in ipairs(presets) do if p.preset == v then preset = i end end
  for i,v in ipairs(modes) do if p.motion == v then mode = i end end
  for k in p.off:gmatch('%a+') do disabled[k] = true end
  local out = {preset, p.warm and 1 or 0, mode}
  for _,k in ipairs(controls) do out[#out+1] = ('%02x'):format(p.values[k] + (disabled[k] and 64 or 0)) end
  return table.concat(out)
end
local function unpack_crt(data)
  if #data ~= 35 or not data:match('^[0-7][01][012][0-9a-f]+$') then return end
  local p = {preset=presets[tonumber(data:sub(1,1))], warm=data:sub(2,2)=='1',
    motion=modes[tonumber(data:sub(3,3))], values={}, off=''}
  for i,k in ipairs(controls) do
    local value = tonumber(data:sub(2*i+2,2*i+3),16)
    if value >= 128 or (k == 'kind' and value%64 > 4) then return end
    p.values[k] = value%64
    if value >= 64 then p.off = p.off..' '..k end
  end
  return p
end

local function build()
  if type(sources) ~= 'table' then return false end
  local modules = { 'look', 'scenes', 'scene_city', 'scene_road', 'scene_nature', 'orbit', 'effects', 'motion', 'shows', 'crt' }
  if type(sources.core) ~= 'string' or #sources.core == 0 or #sources.core > 1048576 then return false end
  for _, name in ipairs(modules) do
    if type(sources[name]) ~= 'string' or #sources[name] == 0 or #sources[name] > 1048576 then return false end
  end
  local chunk = loadstring(sources.core, '=builtin-core')
  if not chunk then return false end
  local engine = chunk()
  if type(engine) ~= 'table' then return false end
  local settings = {effect=prefs.effect, last_scene=prefs.last_scene, fx_text=prefs.fx_text}
  settings.crt = prefs.crt
  engine.setting = function(name, value)
    if name == 'crt' and value ~= nil then prefs.crt, changes.crt = value, pack_crt(value) end
    if value ~= nil then settings[name] = value end
    if value ~= nil and (name == 'last_scene' or name == 'effect' or name == 'fx_text') then
      prefs[name], changes[name] = value, value
    end
    return settings[name]
  end
  engine.tr = function(text, ...)
    if zarya.app.language == 'ru' and sources.ru then text = sources.ru[text] or text end
    local args, i = {...}, 0
    return (text:gsub('{}', function() i = i + 1; return tostring(args[i] or '') end))
  end
  local app = engine.app
  app.private, app.chat, app.attended = false, false, false
  app.folder, app.system, app.fx = '', 'windows', 'full'
  app.version = ''
  app.model, app.effort, app.phase = 'LOCAL', '', 'wait'
  app.now, app.elapsed, app.written, app.turn, app.context, app.limit = 0, 0, 0, 1, 0, 1
  app.__rhythm = zarya.share.rhythm
  local bridge = 'zarya.share.rhythm = zarya.app.__rhythm'
  if zarya.share.radio_meter then
    app.__meter = zarya.share.radio_meter
    bridge = bridge .. '\nzarya.on("orbit_radio", zarya.app.__meter)'
  end
  if engine.load('00-bridge', bridge, 0, '') then return false end
  for i, name in ipairs(modules) do
    if engine.load(('builtin-%02d-%s'):format(i, name), sources[name], 0, '') then return false end
  end
  app.__rhythm, app.__meter = nil, nil
  core, opened, menu, matrix = engine, false, false, false
  loading_since, fx = nil, nil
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

-- A letter is a column reference, never a character from the conversation.
-- Copy the bounded mask before interpreting it as aligned native integers.
local function arrival(name, data)
  local w, h, age = name:match('^(%d+) (%d+) (%d+)$')
  w, h, age = tonumber(w), tonumber(h), tonumber(age)
  if not w or w < 1 or w > 256 or h < 1 or h > 100 or age > 1500 or
     #data ~= 12*w*h or opened or not prefs.fx_text or prefs.fx_text == 'plain' then return 'error' end
  local input = ffi.new('uint32_t[?]', w*h*3)
  ffi.copy(input, data, #data)
  local cells = ffi.new('zarya_cell[?]', w*h)
  local fresh = ffi.new('zarya_letter[?]', w*h)
  local n = 0
  for i = 0, w*h-1 do
    local code = input[i*3]
    if code ~= 0 and code ~= 32 then
      if code ~= 256+i%w and code ~= 0x1800+i%w then return 'error' end
      fresh[n].at, fresh[n].n, fresh[n].age = i, n, age
      n = n+1
    end
    cells[i].ch, cells[i].fg, cells[i].bg = code, input[i*3+1], input[i*3+2]
  end
  if n == 0 then return 'error' end
  local now, mode, phase = core.app.now, core.app.fx, core.app.phase
  core.app.now, core.app.fx, core.app.phase, core.app.flow = age, 'full', 'done', nil
  local last = fresh[n-1].at
  if last%w+1 < w then core.pen_x, core.pen_y = last%w+1, math.floor(last/w) end
  core.fresh, core.letters = n, fresh
  core.draw('chat', cells, w, 0, 0, w, h, 0, h)
  core.app.now, core.app.fx, core.app.phase = now, mode, phase
  core.pen_x, core.pen_y = nil, nil
  core.fresh, core.letters = 0, nil
  if not core.app.flow or age >= core.app.flow then return 'error' end
  return ffi.string(cells, w*h*16)
end

local function dispatch(action, name, data)
  if type(action) ~= 'string' or type(name) ~= 'string' or type(data) ~= 'string' then return 'error' end
  if action == 'arrival' then return arrival(name, data) end
  if action == 'crt' then
    if opened or os.getenv('ZARYA_CRT') ~= '1' then return 'error' end
    if name == 'restore' then
      local value = unpack_crt(data)
      if not value then return 'error' end
      prefs.crt = value
      return build() and 'ok' or 'error'
    end
    if name == 'header' then
      local w,h,b = data:match('^(%d+) (%d+) (%d+)$')
      w,h,b = tonumber(w),tonumber(h),tonumber(b)
      if not w or w < 30 or w > 256 or h < 4 or h > 203 or b > 0xffffff then return 'error' end
      -- Allocate once for this optional profile. The header renderer only
      -- modifies low color bits, which it overwrites on every draw.
      header_cells = header_cells or ffi.new('zarya_cell[?]', 256*203)
      local cells = header_cells
      local app = core.app
      app.ground, app.crt_static = b, true
      core.draw('last', cells, w, 0, 0, w, h, 0, h)
      app.crt_static = nil
      return ffi.string(cells, 30*16)
    end
    if name ~= 'preset' or (data ~= '' and not data:match('^[a-z]+$')) then return 'error' end
    local ok,message = core.run('crt', data)
    if not ok then return 'error' end
    if message then return message end
    fx, opened = 'crt', true
    return 'open'
  end
  if action == 'fx' then
    if name == 'take' and (data == 'effect' or data == 'last_scene' or data == 'fx_text' or data == 'crt') then
      local value = changes[data]
      changes[data] = nil
      return value or 'none'
    end
    if opened then return 'error' end
    if name == 'language' then return build() and 'ok' or 'error' end
    if name == 'text' or name == 'restore_text' then
      if data ~= '' and not data:match('^[a-z]+$') then return 'error' end
      local ok, message = core.run('fx', 'text '..data)
      if not ok then return 'error' end
      if data ~= '' then
        if prefs.fx_text ~= data then return 'error' end
        if name == 'restore_text' then changes.fx_text = nil end
        return message or 'ok'
      end
      fx, opened, menu, matrix, loading_since = 'gallery', true, false, false, nil
      return 'open'
    end
    if name ~= 'open' and name ~= 'startup' then return 'error' end
    if data ~= '' and (not data:match('^[a-z]+$') or data == 'calm' or data == 'full' or data == 'off') then return 'error' end
    local ok, message = core.run('fx', data)
    if not ok or message then return 'error' end
    if name == 'startup' then changes.effect = nil end
    fx = data == '' and 'gallery' or 'intro'
    opened, menu, matrix, loading_since = true, false, false, nil
    return 'open'
  end
  if action == 'scene' then
    if name:match('^[1-7]$') and fx ~= 'crt' then name = 'other' end
    if data ~= '' then return 'error' end
    if name == 'state' then return opened and 'open' or 'closed' end
    if name == 'animated' then return prefs.fx_text and prefs.fx_text ~= 'plain' and 'open' or 'closed' end
    if name == 'intro' then return opened and fx == 'intro' and 'open' or 'closed' end
    if name == 'reset' then return build() and 'closed' or 'error' end
    if name == 'close' then core.dismiss(); opened, menu = false, false; return 'closed' end
    if name == 'open' or name == 'orbit' or name == 'matrix' or name == 'matrix_load' then
      if opened then core.dismiss() end
      fx = nil
      matrix = name == 'matrix' or name == 'matrix_load'
      loading_since = name == 'matrix_load' and true or nil
      if name == 'open' then core.emit('open_scenes') else core.run(matrix and 'matrix' or 'orbit', '') end
      opened, menu = true, false
      return 'open'
    end
    if opened and fx then
      if fx == 'crt' and name ~= 'esc' then
        if name:match('^[1-7]$') then core.key('char', name)
        elseif name == 'space' then core.key('char',' ')
        elseif name == 'backtab' then core.key('tab')
        elseif keys[name] and name ~= 'home' then core.key(name) end
        return 'open'
      end
      if fx == 'gallery' then
        if name == 'backtab' then name = 'left' end
        if name == 'left' or name == 'right' or name == 'up' or name == 'down' or name == 'tab' then
          core.key(name)
          return 'open'
        end
        if name == 'enter' then core.key('enter')
        elseif name == 'random' then core.key('char', 'r') end
        core.said()
      end
      core.dismiss()
      opened, fx = false, nil
      return 'closed'
    end
    if (name == 'other' or name == 'random') and not matrix then return opened and 'open' or 'closed' end
    if name == 'random' then name = 'other' end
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
  if fx == 'crt' then cw, ch = math.max(75,w), math.max(23,h) end
  local cells = ffi.new('zarya_cell[?]', cw * ch)
  if not core.show(cells, cw, ch) then opened = false; return 'error' end
  if cw == w and ch == h then core.draw('last', cells, w, 0, 0, w, h, 0, h) end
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
