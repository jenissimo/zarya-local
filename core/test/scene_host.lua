-- SPDX-License-Identifier: Apache-2.0
-- Run from repository root with LuaJIT; sources are read only by this test.
local ffi = require('ffi')
local function source(path) local f = assert(io.open(path, 'rb')); local s = f:read('*a'); f:close(); return s end
local src = { core = source('core/src/core.lua') }
for _, n in ipairs { 'look', 'scenes', 'orbit', 'scene_city', 'scene_road', 'scene_nature', 'effects', 'motion', 'shows', 'crt', 'juice' } do src[n] = source('core/lua/' .. n .. '.lua') end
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
local function ratio(expected)
  local raw = frame(130, 32)
  local row = ffi.cast('const zarya_cell*',raw)
  local text = {}
  for x=0,129 do
    local ch = tonumber(row[31*130+x].ch)
    text[#text+1] = ch < 128 and string.char(ch) or '?'
  end
  assert(table.concat(text):find(expected..'  ?  F8 / Esc',1,true),table.concat(text))
end
assert(host('scene','cell','10 23') == 'ok')
ratio('2.30')
assert(host('scene','cell','10 41') == 'error')
assert(host('scene','cell','0 23') == 'error')
assert(host('scene','cell','65535 65535') == 'error')
ratio('2.30')
assert(host('scene','left','') == 'open')
assert(host('scene','cell','8 16') == 'ok')
ratio('2.25')
assert(host('fx','take','orbit_cell_aspect') == '2.25')
assert(host('scene','orbit','auto') == 'open')
assert(host('fx','take','orbit_cell_aspect') == 'auto')
ratio('2.00')
assert(host('scene','cell','9 18') == 'ok')
assert(host('scene','cell','0 0') == 'ok')
ratio('2.00')
assert(host('fx','take','orbit_cell_aspect') == 'none')
frame(1, 1); frame(256, 200); frame(40, 14)
for _, bad in ipairs { '', '0 1 3', '1 201 3', '257 1 3', '1 1 -3', '1 1 2 3', '1 1 1' } do
  assert(host('frame', '', bad) == 'error', bad)
end
event('task', 'private text is never forwarded')
event('result', { name='private', args={path='secret'}, bad=true, ms=3 })
frame(80, 25)
assert(host('scene', 'reset', '') == 'closed')
assert(host('scene', 'state', '') == 'closed')

local ui = assert(loadfile('core/native/ui_dispatch.lua'))(assert(loadfile('core/lua/rhythm.lua')),
  assert(loadfile('core/native/scene_host.lua')), src)
local function mask(w,h)
  local words = ffi.new('uint32_t[?]', w*h*3)
  for i = 0,w*h-1 do
    words[i*3],words[i*3+1],words[i*3+2] = i%w == 1 and 257 or 32,0x8090aa,0x121212
  end
  return ffi.string(words, w*h*12)
end
local grid = mask(40,12)
local function reaction(kind, ms)
  local result = ui('juice', ('40 12 %d %d 5 5'):format(ms, kind), ms == 0 and grid or '')
  if result == 'idle' then return nil end
  assert(#result == 40*12*16, 'bad reaction '..kind..' at '..ms)
  return result
end
assert(ui('scene','juice','') == 'closed')
assert(ui('fx','juice',''):find('answers: off',1,true))
assert(ui('juice','40 12 0 1 5 5',grid) == 'error')
assert(ui('fx','juice','bad') == 'error')
assert(ui('fx','restore_juice','soft'):find('answers: soft',1,true))
assert(ui('fx','take','fx_juice') == 'none')
assert(ui('scene','juice','') == 'open')
local base = ffi.new('zarya_cell[?]',40*12)
for i=0,40*12-1 do base[i].ch,base[i].fg,base[i].bg = i%40==1 and 257 or 32,0x8090aa,0x121212 end
local plain = ffi.string(base,40*12*16)
assert(not reaction(4,0) and not reaction(6,0))
for _, kind in ipairs{1,2,3,5,7,8} do
  local lit = reaction(kind,0)
  assert(lit ~= plain, kind)
  for i = 0,40*12-1 do assert(lit:sub(i*16+1,i*16+4) == plain:sub(i*16+1,i*16+4)) end
end
assert(ui('fx','juice','full'):find('answers: full',1,true))
assert(ui('fx','take','fx_juice') == 'full')
assert(ui('fx','take','fx_juice') == 'none')
assert(ui('scene','reset','') == 'closed')
assert(ui('scene','juice','') == 'open')
for kind = 1,8 do
  local changed, stopped = false, false
  for ms = 0,3000,25 do
    local result = reaction(kind,ms)
    if not result then stopped = true; break end
    if result ~= plain then changed = true end
    if ms == 3000 then assert(result == plain,kind) end
  end
  assert(changed and stopped,kind)
end
assert(ui('juice','40 12 10 1 5 5','') == 'error')
assert(reaction(1,0))
assert(ui('juice','40 12 10 2 5 5','') == 'error')
assert(ui('juice','40 12 10 1 5 5',grid) == 'error')
assert(reaction(1,25))
assert(ui('juice','40 12 20 1 5 5','') == 'error')
for _, name in ipairs{'40 12 2999 8 5 5','40 12 3001 8 5 5','40 12 0 9 0 0','40 12 0 7 37 5',
                       '40 12 0 8 5 37','40 12 0 1 40 0','40 12 0 1 0 12','40 12 0 1 0 0!'} do
  assert(ui('juice',name,grid) == 'error', name)
end
assert(ui('juice','40 12 0 1 0 0','X'..grid:sub(2)) == 'error')
assert(ui('juice','40 12 0 1 0 0',grid:sub(2)) == 'error')
assert(#ui('juice','8 6 0 8 4 4', mask(8,6)) == 8*6*16)
assert(#ui('juice','256 202 0 7 252 252',mask(256,202)) == 256*202*16)
assert(ui('fx','juice','off'):find('answers: off',1,true))
assert(ui('scene','juice','') == 'closed')
print('scene host ok')
