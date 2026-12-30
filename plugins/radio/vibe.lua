-- Optional attended UI extension. No tools, prompts, text parsing or audio callbacks.
local ffi = require("ffi")
local app = zarya.app
local s = zarya.state("radio2", { volume=20, level=0, phase=0, code=0, track=0 })
-- Position in the list is the style number of the DLL. The first two are Classic.
local STYLES = { "night", "press", "synthwave", "techno", "house", "trance", "dnb", "dubstep", "lofi", "ambient",
                 "chiptune", "phonk", "jazz", "funk", "disco", "dub", "cinematic", "metal" }
local NUMBER = {}
for i, name in ipairs(STYLES) do NUMBER[name] = i-1 end
local ALIAS = { industrial="press", classic="night", retro="synthwave", edm="trance", drum="dnb", jungle="dnb",
                bass="dubstep", chill="lofi", calm="ambient", ["8bit"]="chiptune", chip="chiptune", drift="phonk",
                reggae="dub", epic="cinematic", orchestral="cinematic", rock="metal" }
-- app.phase of the client -> scene of the composer.
local SCENE = { wait=0, think=1, answer=2, code=3, tool=4, hold=5, fold=6 }
local LEGACY = { wait=0, think=1, write=2, draft=3, act=4, ask=5, fold=6 }
local DOING = { [0]="reading", "thinking", "answering", "coding", "tools", "waiting for you", "folding" }
local function allowed()
  return app.attended and not app.private and app.system == "windows"
end

local function connect()
  if not s.lib then
    ffi.cdef[[
      unsigned zv_abi(void);
      int zv_classic(void *);
      unsigned zv_max_phase(void);
      void *zv_open(int offline, unsigned seed);
      int zv_set(void *, int style, int activity, int phase, int volume);
      void zv_close(void *);
      int zv_pull(void *, short *, unsigned frames);
      void zv_scene(void *, int scene, int track, int mixtape);
      unsigned zv_now(void *);
      unsigned zv_levels(void *);
      unsigned zv_styles(void);
      unsigned zv_device_query(void);
      unsigned zv_underruns(void *);
    ]]
    local lib
    if zarya.linked_radio then
      lib = ffi.C
    else
      local dir = zarya.dir
      assert(dir and dir:match("^%a:[/\\]"), "expected an absolute local extension path")
      lib = ffi.load(dir .. "\\vibe.dll")
    end
    assert(lib.zv_abi() == 2 and lib.zv_styles() == #STYLES, "incompatible Vibe library")
    s.lib = lib
    -- Older ABI 2 builds play normally but do not expose a meter.
    local ok, levels = pcall(function() return lib.zv_levels end)
    if ok then s.levels = levels end
    -- Legacy DLLs clamp phase 5 to 4, which would finish the song.
    local found, highest = pcall(function() return lib.zv_max_phase() end)
    s.pass = found and highest >= 5
  end
  local lib = s.lib
  s.offline = os.getenv("ZARYA_VIBE_OFFLINE") == "1"
  -- Another evening, another program. Tests stay reproducible.
  local h = lib.zv_open(s.offline and 1 or 0, s.offline and 41 or os.time() % 2^31)
  assert(h ~= nil, "cannot open instrument bank or start worker")
  s.h = ffi.gc(h, function(p) lib.zv_close(p) end)
end

local function off()
  if s.h then s.lib.zv_close(ffi.gc(s.h, nil)) end
  s.tool_until, zarya.share.vibe_check_review = nil, nil
  s.h, s.style, s.level, s.phase, s.code, s.review = nil, nil, 0, 0, 0, false
end
local function send(override)
  if not s.h then return end
  if not allowed() then off(); return end
  local rhythm = zarya.share.rhythm
  local scene = override or (rhythm and SCENE[rhythm.phase(app)]) or LEGACY[app.phase] or 2
  if not rhythm and app.phase == "draft" and app.draft and app.draft ~= "write" and app.draft ~= "edit" then scene = 2 end
  if not override and scene ~= 5 and s.phase == 1 and (app.now or 0) < (s.tool_until or 0) then scene = 4 end
  s.scene = scene
  s.lib.zv_scene(s.h, scene, s.track, s.auto and 1 or 0)
  local phase = s.phase == 5 and (not s.pass or NUMBER[s.style] < 2) and 2 or s.phase
  s.code = s.lib.zv_set(s.h, NUMBER[s.style] or 0, math.floor(s.level+.5), phase, s.volume)
end
local function begin()
  if not s.h then return end
  s.tool_until, zarya.share.vibe_check_review = nil, nil
  s.last, s.count, s.until_ms = app.now or 0, app.written or 0, 0
  s.speed, s.heard = 0, s.last
  s.phase, s.level, s.review = 1, 14, false
  send(0)
end
local radio_help = "/radio [on | off | next | auto | list | status | 0-100 | " .. table.concat(STYLES, " | ") .. "]"
local KEYS = { [0]="C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" }
--- What the composer plays now, e.g. "trance 138 BPM F#m  coding".
local function playing()
  if NUMBER[s.style] < 2 or s.phase == 0 or s.phase == 4 then return "" end
  local now = tonumber(s.lib.zv_now(s.h))
  local function part(low, size) return math.floor(now / 2^low) % 2^size end
  if part(5, 8) == 0 then return "" end
  return ("  %s%d BPM %s%s  %s"):format(s.auto and STYLES[part(0, 5)+3] .. " " or "", part(5, 8), KEYS[part(13, 4)],
    part(17, 1) == 1 and "m" or "", DOING[part(18, 3)] or "")
end
local function status(radio)
  local name = radio and "Radio" or "Vibe"
  if not s.h then return name .. " off" end
  local state = ""
  if s.code ~= 0 then state = "  WinMM error " .. s.code
  elseif radio and (s.phase == 0 or s.phase == 4) then state = "  waiting for task" end
  if radio and not s.offline then
    state = state .. "  underruns " .. tonumber(s.lib.zv_underruns(s.h))
  end
  return ("%s %s %d%%  %s%s%s"):format(name, radio and s.auto and "auto" or s.style,
    s.volume, s.offline and "offline" or "live", state, radio and playing() or "")
end
local function control(args, radio)
  local mode = (args or ""):lower():match("^%s*(.-)%s*$")
  if radio then
    if mode == "" then mode = s.h and "off" or "on" end
    if mode == "list" then return "Radio styles  " .. table.concat(STYLES, ", ") end
    if mode == "next" then
      if not s.h then return "Radio off" end
      s.track = (s.track + 1) % 256
      send()
      return status(radio)
    end
    mode = ALIAS[mode] or mode
    -- A named style ends the mixtape, "on" resumes whatever played last.
    local last = s.style or s.last_style or "synthwave"
    if mode == "on" then mode = last
    elseif mode == "auto" then
      s.auto = true
      mode = NUMBER[last] > 1 and last or "synthwave"
    elseif NUMBER[mode] then s.auto = false end
  end
  if mode == "off" then off(); return status(radio) end
  local unavailable = radio and "Radio unavailable" or "Vibe unavailable"
  if not allowed() then off(); return unavailable .. " outside interactive, non-private Windows sessions" end
  if mode == "" or mode == "status" then send(); return status(radio) end
  if NUMBER[mode] and (radio or NUMBER[mode] < 2) then
    local fresh = not s.h
    if not s.h then
      local ok, why = pcall(connect)
      if not ok then return unavailable .. "  " .. tostring(why) end
    end
    if zarya.linked_radio and NUMBER[mode] < 2 and s.lib.zv_classic(s.h) == 0 then
      if fresh then off() end
      return "Classic bank.bin unavailable. Choose a procedural style such as /radio synthwave."
    end
    s.style, s.last_style = mode, mode
    if app.active and (s.phase == 0 or s.phase == 4) then begin() else send() end
  elseif mode:match("^%d+$") and tonumber(mode) <= 100 then
    s.volume = tonumber(mode)
    send()
    if radio and not s.h then return ("Radio off  volume %d%%"):format(s.volume) end
  else
    return radio and radio_help or "/vibe night | press | 0-100 | status | off"
  end
  return status(radio)
end
zarya.command("radio", "Live music for the agent  list | next | auto | 0-100 | status | off", function(args)
  return control(args, true)
end, true)
zarya.command("vibe", "Classic music  night | press | 0-100 | status | off", function(args)
  return control(args, false)
end, true)

-- Orbit requests a snapshot. No device access, composition or rendering here.
zarya.on("orbit_radio", function(meter)
  if not s.h or not s.levels or not allowed() or s.code ~= 0 then return end
  local now = tonumber(s.lib.zv_now(s.h))
  meter.style = s.auto and now ~= 0 and STYLES[now % 32 + 3] or s.style
  meter.levels = s.volume > 0 and tonumber(s.levels(s.h)) or 0
end)
zarya.on("task", begin)
zarya.on("vibe_pulse", function()
  zarya.share.vibe_check_review = nil
  if not s.h then return end
  if not allowed() then off(); return end
  if s.phase == 0 or s.phase == 4 then return end
  if app.reading and not app.active then
    s.review, s.phase, s.level = true, 1, 4
    send(5)
    zarya.animate(400, 120)
    return
  elseif s.review then
    s.review = false
    if not app.active then s.phase, s.level = 4, 0; send(); return end
  end
  local now, count = app.now or 0, app.written or 0
  local dt = now - s.last
  if dt <= 0 then return end
  local rhythm = zarya.share.rhythm
  if rhythm then
    local f = rhythm.sample(app)
    s.level = 100 * math.min(1, f.level + f.pulse * .07)
  else
    -- Standalone plugin in a client predating the shared clock.
    local rate = math.max(0, count - s.count)*1000/dt
    if rate > 0 then s.speed, s.heard = app.tps or rate, now
    elseif now - (s.heard or 0) > 500 then s.speed = 0 end
    s.level = s.level + (100*(1-math.exp(-s.speed/45)) - s.level)*(1-math.exp(-dt/950))
  end
  s.last, s.count = now, count
  if now >= s.until_ms then s.phase = 1 end
  send()
  -- The standalone project host's silent diagnostics exercise the actual
  -- renderer and meter. There is no audio worker in offline mode.
  if s.offline and zarya.linked_radio then
    s.pcm = s.pcm or ffi.new("short[?]", 1920)
    s.lib.zv_pull(s.h, s.pcm, 960)
  end
end)
-- Even a short process may finish between two screen updates.
zarya.on("call", function(call)
  if s.h and s.phase ~= 0 and s.phase ~= 4 and (call.name == "bash" or call.name == "job") then
    s.level, s.tool_until = 4, (app.now or 0) + 210
    pcall(send, 4)
  end
end)
zarya.on("test_passed", function()
  if not s.h or s.phase == 0 or s.phase == 4 then return end
  s.phase, s.until_ms = 5, (app.now or 0) + 640
  send()
end)
zarya.on("result", function(r)
  if not s.h or s.phase == 0 or s.phase == 4 then return end
  if r.bad then s.phase = 3
  elseif r.name == "edit" or r.name == "write" then s.phase = 2
  else return end
  s.until_ms = (app.now or 0) + 1600
  send()
end)
local function rest()
  s.phase, s.level, s.review = 0, 0, false
  send()
end
zarya.on("new", rest)
zarya.on("settled", function(reason)
  if reason ~= "done" then rest()
  elseif s.h and app.drafting then
    -- The reader normally opens after settled. Check the next frame in
    -- case SPEC.md was missing or could not be opened.
    zarya.share.vibe_check_review = true
    s.review, s.phase, s.level = true, 1, 4
    send(5)
  elseif s.h and s.phase ~= 0 then
    s.phase = 4
    send()
  end
end)
