-- Run with test.py. Exercise the actual extension environment and FFI,
-- including hot reload. The production plugin never exports its state.
assert(os.getenv("ZARYA_VIBE_OFFLINE") == "1")
local ffi = require("ffi")
local dir = assert(arg[1])
local core = dofile(assert(arg[2]))
local file = assert(io.open(dir .. "/vibe.lua", "rb"))
local source = file:read("*a") .. "\n_G.probe=s\n"
file:close()
local app = core.app
app.attended, app.private, app.system = true, false, "windows"
app.active, app.written, app.now = false, 0, 0
local function reload(folder)
  local problem = core.load("vibe.lua", source, 2, folder or dir)
  assert(not problem, problem)
end
local function run(a, expected, cmd)
  local ok, msg = core.run(cmd or "vibe",a)
  assert(ok and msg and msg:find(expected,1,true), tostring(msg))
  assert(not core.report())
  return msg
end
local function radio(a, expected)
  return run(a, expected, "radio")
end
local function emit(a,b)
  assert(core.emit(a,b) == nil)
  assert(not core.report())
  assert(not core.sent())
end
reload(dir .. "/missing")
run("night", "unavailable")
radio("", "Radio unavailable")
reload()
assert(core.always("vibe") and core.always("radio"))
assert(not probe.lib and not probe.h)
app.private = true
run("night", "unavailable")
radio("on", "Radio unavailable")
app.attended, app.private = false, false
run("press", "unavailable")
radio("techno", "Radio unavailable")
app.attended = true
app.system = "linux"
radio("synthwave", "Radio unavailable")
app.system = "windows"
emit("task","ignored")
assert(not probe.lib and not probe.h)
local buf = ffi.new("short[?]", 12000)
local silence = string.rep("\0",24000)
local function pull()
  assert(probe.offline and probe.lib.zv_pull(probe.h,buf,6000) == 1)
  return ffi.string(buf,24000)
end
radio("status", "Radio off")
radio("0", "Radio off  volume 0%")
radio("100", "Radio off  volume 100%")
radio("101", "/radio")
radio("-1", "/radio")
radio("20", "Radio off  volume 20%")
assert(not probe.lib and not probe.h)
radio("", "Radio synthwave 20%  offline  waiting for task")
assert(pull() == silence)
local original = probe.h
run("", "Vibe synthwave 20%  offline")
radio("  TeChNo ", "Radio techno 20%  offline")
run("status", "Vibe techno 20%  offline")
radio("on", "Radio techno")
radio("night", "Radio night")
radio("press", "Radio press")
radio("synthwave", "Radio synthwave")
radio("industrial", "Radio press")
radio("list", "cinematic")
radio("polka", "/radio")
run("jazz", "/vibe")
radio("jazz", "Radio jazz 20%")
radio("next", "Radio jazz")
assert(probe.track == 1)
radio("auto", "Radio auto")
assert(probe.auto and probe.style == "jazz")
radio("on", "Radio auto")
radio("phonk", "Radio phonk")
assert(not probe.auto)
radio("techno", "Radio techno")
radio("12", "Radio techno 12%")
assert(probe.h == original)
radio("", "Radio off")
assert(not probe.h)
app.active = true
assert(radio("on", "Radio techno") == "Radio techno 12%  offline")
assert(probe.phase == 1 and pull() ~= silence)
-- Query the actual DLL and draw the actual Orbit panel. Offline pulls advance
-- the player here, never in production UI code.
do
  local function meter()
    local m = {}
    emit("orbit_radio",m)
    return m.levels
  end
  local before = assert(meter())
  local moved = false
  for n = 1, 8 do
    pull()
    local level = assert(meter())
    if level ~= 0 and level ~= before then moved = true end
  end
  assert(moved)
  local folder = arg[2]:match("^(.*)[/\\]src[/\\]core.lua$") .. "/lua"
  core.tr = function(text) return text end
  core.setting = function() end
  for _,name in ipairs({"look.lua","rhythm.lua","orbit.lua","scenes.lua","scene_road.lua","scene_city.lua","scene_nature.lua"}) do
    local f = assert(io.open(folder .. "/" .. name,"rb"))
    local why = core.load(name,f:read("*a"),1,folder)
    f:close()
    assert(not why,why)
  end
  app.phase, app.fx, app.rate, app.turn = "think", "full", 0, 1
  app.model, app.effort, app.elapsed, app.limit, app.context = "Muse", "xhigh", 0, 1024, 0
  local function frame(w,h)
    core.now = core.now + 1000
    local cells = ffi.new("zarya_cell[?]", w*h)
    local active = core.show(cells,w,h)
    assert(active,core.report())
    local text,bars = {},0
    for i=0,w*h-1 do
      local ch = cells[i].ch
      text[i+1] = ch < 128 and string.char(ch) or " "
      if ch > 0x2581 and ch <= 0x2588 then bars = bars + 1 end
    end
    return table.concat(text),bars
  end
  assert(core.run("orbit",""))
  local title, bars = frame(120,38)
  assert(title:find("03 radio") and title:find("techno") and bars > 0)
  assert(frame(40,26):find("03 radio"))
  app.fx = "calm"
  local _, mini = frame(40,14)
  assert(mini > 0)
  radio("0", "Radio techno 0%")
  assert(meter()==0)
  radio("12", "Radio techno 12%")
  app.private = true
  assert(not meter() and not frame(120,38):find("03 radio"))
  app.private = false
  assert(frame(120,38):find("03 radio"))
  -- Auto previews the live style and returns to the same instruments.
  assert(core.key("enter", ""))
  assert(core.key("up", ""))
  assert(frame(120,38):find("Follow the radio"))
  assert(core.key("enter", ""))
  assert(frame(120,38):find("city"))
  radio("synthwave", "Radio synthwave")
  pull()
  assert(frame(120,38):find("highway"))
  radio("techno", "Radio techno")
  pull()
  assert(frame(120,38):find("city"))
  core.dismiss()
  core.drop("orbit.lua")
  core.drop("scenes.lua")
  core.drop("scene_city.lua")
  core.drop("scene_road.lua")
  core.drop("scene_nature.lua")
  core.drop("look.lua")
  core.key("esc")
  app.phase = nil
  print("Orbit PCM response, compact view, mute and privacy OK")
end
-- The composer reports what it plays, and follows the phase of the client.
assert(radio("status", "Radio techno 12%"):match("%d+ BPM [A-G]#?m?  %a+"))
for phase, scene in pairs({ wait=0, think=1, write=2, act=4, ask=5, fold=6 }) do
  app.phase = phase
  app.tool = phase == "act" and {mode="run"} or nil
  radio("status", "Radio techno")
  assert(probe.scene == scene)
end
app.phase, app.draft = "draft", "write"
radio("status", "Radio techno")
assert(probe.scene == 3)
app.draft = "bash"
radio("status", "Radio techno")
assert(probe.scene == 2)
app.phase, app.draft = nil, nil
for _, style in ipairs({ "synthwave", "house", "trance", "dnb", "dubstep", "lofi", "ambient", "chiptune", "phonk",
                         "jazz", "funk", "disco", "dub", "cinematic", "metal", "techno" }) do
  radio(style, "Radio " .. style)
  for i = 1, 8 do pull() end
  assert(pull() ~= silence, style)
end
app.now, app.written, app.live_tokens, app.phase = 200, 0, 0, "think"
local function tick(tokens)
  app.now, app.live_tokens = app.now + 125, app.live_tokens + tokens
  app.written = app.written + tokens
  emit("vibe_pulse")
  return pull()
end
for i=1,12 do tick(15) end
local think = probe.level
assert(think > 25 and think < 65)
app.phase, app.draft = "draft", "write"
for i=1,12 do tick(40) end
assert(probe.scene == 3 and probe.level > think + 20)
emit("call", {name="bash"})
assert(probe.scene == 4 and probe.level == 4)
tick(0)
assert(probe.scene == 4)
tick(0)
assert(probe.scene == 3)
app.phase, app.tool = "act", {mode="run"}
for i=1,8 do tick(0) end
assert(probe.level < 6)
emit("result", {name="bash", bad=false})
assert(probe.phase == 1)
emit("test_passed", true)
assert(probe.pass and probe.phase == 5)
for i=1,7 do tick(0) end
assert(probe.phase == 1)
app.drafting = true
emit("settled","done")
app.active, app.reading = false, true
for i=1,145 do tick(0) end
assert(probe.scene == 5 and probe.phase == 1 and tick(0) ~= silence)
app.reading, app.drafting = false, false
tick(0)
assert(probe.phase == 4)
app.active, app.tool, app.phase = true, nil, "think"
emit("task", "resume")
tick(12)
assert(probe.phase == 1 and probe.scene == 1)
app.drafting = true
emit("settled","done")
app.active, app.reading = false, false
tick(0)
assert(probe.phase == 4, "A failed reader open left review music running")
app.active, app.drafting = true, false
reload()
radio("status", "Radio techno 12%")
run("off", "Vibe off")
assert(not probe.h)
local gone = {}
emit("orbit_radio", gone)
assert(not gone.style and not gone.levels)
run("night", "Vibe night 12%")
radio("20", "Radio night 20%")
radio("off", "Radio off")
assert(not probe.h)
app.active, app.written, app.now = false, 0, 0
print("Radio toggle, aliases, playback state, reload and privacy checks OK (offline)")
if arg[3] == "--controls" then return end
for _, style in ipairs({"night","press"}) do
  run(style,"Vibe "..style.." 20%  offline")
  assert(pull()==silence)
  local track = assert(io.open(dir .. "/test-" .. style .. ".pcm","wb"))
  emit("task", "not stored")
  app.active, app.phase, app.draft, app.live_tokens = true, "draft", "edit", 0
  assert(probe.phase==1)
  for i=1,144 do
    if i==40 then
      emit("result",{name="edit", bad=false})
      assert(probe.phase==2)
    end
    if i==55 then assert(probe.phase==1) end
    if i==66 then
      emit("result",{name="bash", bad=true})
      assert(probe.phase==3)
    end
    if i==71 then
      local h=probe.h
      reload()
      collectgarbage("collect")
      assert(probe.h==h)
    end
    if i==99 then
      emit("finish","self-check")
      assert(probe.phase==1)
    end
    app.now=app.now+125
    if i>16 and i<86 or i>110 then app.written=app.written+22; app.live_tokens=app.live_tokens+22 end
    emit("vibe_pulse")
    if i==85 then assert(probe.level>80) end
    if i==110 then assert(probe.level<13) end
    track:write(pull())
  end
  emit("settled","done")
  assert(probe.phase==4)
  app.active = false
  for i=1,32 do track:write(pull()) end
  track:close()
  assert(pull()==silence)
  app.active = true
  emit("task")
  assert(pull()~=silence)
  run("12", "12%")
  run("920", "/vibe")
  run("20", "20%")
  emit("settled","stop")
  for i=1,4 do pull() end
  assert(pull()==silence)
  emit("task")
  emit("settled","fail")
  assert(probe.phase==0)
  emit("task")
  emit("new")
  assert(probe.phase==0)
  run("off","Vibe off")
  assert(not probe.h)
  run(style, "offline")
  assert(probe.phase==1)
  app.private = true
  app.now = app.now+150
  emit("vibe_pulse")
  assert(not probe.h)
  app.active, app.private = false, false
end
-- WAVE_FORMAT_QUERY checks format support without submitting audio.
print("WinMM format query (0 = supported)",probe.lib.zv_device_query())
-- Real worker startup and idle shutdown only, never start playback.
for i=1,10 do
  local h=probe.lib.zv_open(0,41)
  assert(h~=nil and probe.lib.zv_pull(h,buf,1)==0)
  probe.lib.zv_close(h)
end
print("LuaJIT events, silence, reload, controls and idle worker OK")
