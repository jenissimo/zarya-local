-- SPDX-License-Identifier: Apache-2.0
-- Run from repository root with LuaJIT; sources are read only by this test.
local ffi = require('ffi')
local function source(path) local f = assert(io.open(path, 'rb')); local s = f:read('*a'); f:close(); return s end
local src = { core = source('core/src/core.lua') }
for _, n in ipairs { 'look', 'scenes', 'orbit', 'scene_city', 'scene_road', 'scene_nature', 'effects', 'motion', 'shows', 'crt' } do src[n] = source('core/lua/' .. n .. '.lua') end
local events = {}
local z = { app = { active=false, phase='wait', now=0 }, share={} }
function z.on(n, f) events[n] = events[n] or {}; table.insert(events[n], f) end
function z.clamp(n) return math.max(0, math.min(1, n)) end
setfenv(assert(loadstring(source('core/lua/rhythm.lua'))), {zarya=z, math=math})()
local host = assert(loadfile('core/native/scene_host.lua'))(z, src)
local function event(n, value) for _, f in ipairs(events[n] or {}) do f(value) end end
assert(host('scene', 'state', '') == 'closed')
assert(host('scene', 'open', '') == 'open')
local time = 0
local function frame(w, h)
  time = time + 100
  local result = host('frame', '', ('%d %d %d'):format(w, h, time))
  assert(#result == w*h*16, 'bad frame: '..result)
  return result
end
local f = frame(80, 25)
assert(#f == 80*25*16)
assert(host('scene', 'up', '') == 'open'); frame(80, 25)
for i = 1, 6 do assert(host('scene', 'tab', '') == 'open'); assert(frame(80, 25) ~= f) end
assert(host('scene', 'enter', '') == 'open')
assert(host('scene', 'space', '') == 'open')
local gallery = frame(80, 25)
local cells = ffi.cast('const uint32_t*', gallery)
local chars = {}
for x = 0, 79 do local c = tonumber(cells[x*4]); chars[#chars+1] = c < 128 and string.char(c) or '?' end
assert(table.concat(chars):find('SCENES', 1, true))
assert(host('scene', 'esc', '') == 'open')
assert(host('scene', 'esc', '') == 'closed')
assert(host('scene', 'orbit', '') == 'open')
frame(1, 1); frame(256, 200); frame(40, 14)
for _, bad in ipairs { '', '0 1 3', '1 201 3', '257 1 3', '1 1 -3', '1 1 2 3', '1 1 1' } do
  assert(host('frame', '', bad) == 'error', bad)
end
event('task', 'private text is never forwarded')
event('result', { name='private', args={path='secret'}, bad=true, ms=3 })
frame(80, 25)
assert(host('scene', 'reset', '') == 'closed')
assert(host('scene', 'state', '') == 'closed')
print('scene host ok')
