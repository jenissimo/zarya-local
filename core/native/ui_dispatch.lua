-- SPDX-License-Identifier: Apache-2.0
-- Built-in project UI only. The host provides trusted chunks and sources.
local rhythm_chunk, scene_factory, scene_sources, radio_chunk = ...
local scenes
local commands, handlers, states = {}, {}, {}
local app = { active = false, phase = "wait", now = 0 }
local zarya = { app = app, share = {} }

function zarya.clamp(value)
  return value <= 0 and 0 or value >= 1 and 1 or value
end
function zarya.command(name, about, run, always)
  if type(name) ~= "string" or type(about) ~= "string" or type(run) ~= "function" then error("invalid command") end
  commands[name] = { about = about, run = run, always = always == true }
end
function zarya.on(name, fn)
  if type(name) ~= "string" or type(fn) ~= "function" then error("invalid event") end
  handlers[name] = handlers[name] or {}
  handlers[name][#handlers[name] + 1] = fn
end
function zarya.state(name, initial)
  if type(name) ~= "string" or type(initial) ~= "table" then error("invalid state") end
  if states[name] == nil then states[name] = initial end
  return states[name]
end

-- The chunk has only the names rhythm.lua needs. In particular it cannot
-- obtain _G, package, require, ffi, io, os, a loader or a model prompt.
local env = { zarya = zarya, math = { exp = math.exp, min = math.min, max = math.max } }
local ready = false
if type(rhythm_chunk) == "function" then
  local installed = pcall(setfenv, rhythm_chunk, env)
  if installed then ready = pcall(rhythm_chunk) end
end
if not (ready and type(zarya.share.rhythm) == "table" and type(zarya.share.rhythm.phase) == "function" and type(zarya.share.rhythm.sample) == "function") then
  return function() return "error" end
end

local limit = 9007199254740991 -- largest exactly representable LuaJIT integer
local stats = zarya.state("stats", {})
local function reset()
  stats.tasks, stats.completed, stats.cancelled = 0, 0, 0
  stats.calls, stats.errors, stats.tool_ms, stats.passed = 0, 0, 0, 0
  stats.activity = { think = 0, code = 0, answer = 0, tool = 0, hold = 0 }
  stats.last_pulse, stats.peak = nil, 0
end
reset()
local function add(a, b) return math.min(limit, a + b) end
local function phase() return zarya.share.rhythm.phase(app) end

-- Count completed calls, including failures. Activity samples may arrive
-- multiple times while a single tool is running.
zarya.on("task", function() stats.tasks = add(stats.tasks, 1) end)
zarya.on("new", reset)
zarya.on("settled", function(bad)
  if bad then stats.cancelled = add(stats.cancelled, 1) else stats.completed = add(stats.completed, 1) end
end)
zarya.on("result", function(result)
  stats.calls = add(stats.calls, 1)
  if result.bad then stats.errors = add(stats.errors, 1) end
  stats.tool_ms = add(stats.tool_ms, result.ms)
end)
zarya.on("test_passed", function() stats.passed = add(stats.passed, 1) end)

zarya.command("stats", "Show local task and tool statistics", function()
  local a = stats.activity
  return string.format("Tasks: %.0f\nCompleted: %.0f\nCancelled: %.0f\nTool calls: %.0f\nTool errors: %.0f\nTool time: %.0f ms\nVerified tasks: %.0f\nPhase: %s\nActivity: think %.0f, code %.0f, answer %.0f, tool %.0f, hold %.0f\nPeak pulse: %d/1000",
    stats.tasks, stats.completed, stats.cancelled, stats.calls, stats.errors, stats.tool_ms, stats.passed, phase(), a.think, a.code, a.answer, a.tool, a.hold, stats.peak)
end)

local last_ms
local pulse_phases = { idle = true, wait = true, think = true, answer = true,
  code = true, tool = true, hold = true, fold = true, done = true }
local function scaled(value)
  return math.floor(math.max(0, math.min(1, value)) * 1000 + 0.5)
end
local function pulse(name, data)
  if not pulse_phases[name] then return "error" end
  local m, t, p = data:match("^(%d+) (%d+) (%d+)$")
  if not m or #m > 16 or #t > 10 or #p > 10 then return "error" end
  local ms, tokens, pieces = tonumber(m), tonumber(t), tonumber(p)
  if ms > limit or tokens > 1073741824 or pieces > 1073741824 or (last_ms and ms < last_ms) then return "error" end
  last_ms = ms
  app.tps = nil
  if app.active and not app.started then app.started = ms end
  if app.started then app.elapsed = ms - app.started end
  app.now, app.live_tokens, app.pieces = ms, tokens, pieces
  app.active, app.phase, app.tool, app.draft, app.loading, app.reading = true, name, nil, nil, false, false
  if name == "idle" or name == "done" then app.active = false
  elseif name == "hold" then app.phase = "ask"
  elseif name == "answer" then app.phase, app.draft = "draft", "answer"
  elseif name == "code" then app.phase, app.draft = "draft", "write"
  elseif name == "tool" then app.phase, app.tool = "act", { mode = "run" } end
  local f = zarya.share.rhythm.sample(app)
  local actual = phase()
  if actual ~= name then return "error" end
  if stats.last_pulse ~= name and stats.activity[name] then
    stats.activity[name] = add(stats.activity[name], 1)
  end
  stats.last_pulse = name
  local level, strength, success, failure = scaled(f.level), scaled(f.pulse), scaled(f.success), scaled(f.error)
  stats.peak = math.max(stats.peak, strength)
  return string.format("%s %d %d %d %d", actual, level, strength, success, failure)
end

local function emit(name, value)
  for _, fn in ipairs(handlers[name] or {}) do
    local ok = pcall(fn, value)
    if not ok then return false end
  end
  return true
end

-- The embedded player sees phase and count events only. It never receives
-- command lines, file names, prompts, generated text or project Lua paths.
local function enable_radio()
  if app.attended then return true end
  if type(radio_chunk) ~= "function" then return false end
  app.system, app.private, app.attended = "windows", false, true
  local radio = {
    app = app, share = zarya.share, state = zarya.state, command = zarya.command,
    linked_radio = true, animate = function() end,
  }
  function radio.on(name, handler)
    if name == "settled" then
      zarya.on(name, function(bad) handler(bad and "cancelled" or "done") end)
    else zarya.on(name, handler) end
  end
  local ok = pcall(setfenv(radio_chunk, setmetatable({zarya = radio}, {__index = _G})))
  if not ok then app.attended = false; return false end
  zarya.share.radio_meter = function(meter) emit("orbit_radio", meter) end
  return true
end

local tool_names = { ["0"]="tool", ["1"]="bash", ["2"]="job", ["3"]="edit", ["4"]="write" }

local function dispatch(action, name, data)
  if type(action) ~= "string" or type(name) ~= "string" or type(data) ~= "string" then return "error" end
  -- A separate binary protocol carries only masked cell positions and RGB.
  if action == "arrival" or action == "juice" then
    local rows = action == "arrival" and 100 or 202
    if not scenes or #name > 32 or #data > 256*rows*12 then return "error" end
    return scenes(action, name, data)
  end
  -- Host input is a tiny fixed protocol, never model or user-provided text.
  if #action > 16 or #name > 32 or #data > 40 then return "error" end
  if action == "terminal" and name == "open" and data == "" then
    return enable_radio() and "ok" or "error"
  end
  if action == "pulse" then
    local result = pulse(name, data)
    if result ~= "error" and app.attended then
      app.written = app.pieces
      emit("vibe_pulse")
    end
    return result
  end
  if action == "scene" or action == "frame" or action == "fx" or action == "crt" then
    if action == "fx" and name == "language" then
      if data ~= "ru" and data ~= "en" then return "error" end
      app.language = data
      if not scenes then return "ok" end
    end
    if action == "fx" and name == "restore" then
      if scenes then return "error" end
      local scene, effect = data:match("^([a-z]*) ([a-z]*)$")
      if not scene then return "error" end
      app.last_scene = scene ~= "" and scene or nil
      app.effect = effect ~= "" and effect or nil
      return "ok"
    end
    if not scenes then
      if action == "scene" and (name == "animated" or name == "juice") then
        return data == "" and "closed" or "error"
      end
      if action == "fx" and name == "take" then return "none" end
      if action == "frame" then return "error" end
      if name == "state" or name == "close" then return "closed" end
      if type(scene_factory) ~= "function" then return "error" end
      scenes = scene_factory(zarya, scene_sources)
    end
    return scenes(action, name, data)
  end
  if action == "commands" then
    if name ~= "" or data ~= "" then return "error" end
    local lines = {}
    for key, command in pairs(commands) do
      lines[#lines + 1] = "/" .. key .. "         " .. command.about
    end
    table.sort(lines)
    return table.concat(lines, "\n")
  end
  if action == "command" then
    if name == "radio" or name == "vibe" then
      if not app.attended or not data:match("^[a-zA-Z0-9]*$") then return "error" end
    elseif data ~= "" then return "error" end
    local command = commands[name]
    if not command then return "unknown" end
    local ok, result = pcall(command.run, data)
    if not ok or type(result) ~= "string" or #result == 0 or #result > 16384 then return "error" end
    return result
  end
  if action ~= "event" then return "unknown" end
  local value
  if name == "result" then
    local bad, millis = data:match("^([01]) (%d+)$")
    if not bad or #millis > 16 then return "error" end
    local n = tonumber(millis)
    if not n or n > limit then return "error" end
    value = { bad = bad == "1", ms = n, name = app.last_tool or "tool" }
    app.last_tool = nil
  elseif name == "rate" then
    if #data > 9 or not data:match("^%d+$") then return "error" end
    local tenths = tonumber(data)
    if tenths <= 0 or tenths > 100000000 then return "error" end
    app.tps = tenths / 10
    return "ok"
  elseif name == "call" then
    if not tool_names[data] then return "error" end
    app.last_tool = tool_names[data]
    value = {name = app.last_tool}
  elseif name == "reply" then
    if data ~= "0" then return "error" end
    app.turn = add(app.turn or 0, 1)
  elseif name == "settled" then
    if data ~= "0" and data ~= "1" then return "error" end
    value = data == "1"
  elseif name == "task" or name == "new" or name == "test_passed" then
    if data ~= "" then return "error" end
  else
    return "unknown"
  end
  if name == "task" or name == "new" then
    app.last_tool, app.written = nil, 0
    app.started, app.elapsed, app.tps, app.turn = nil, 0, nil, 0
    app.live_tokens, app.pieces = 0, 0
  end
  if name == "task" then
    app.active, app.phase, app.tool = true, "wait", nil
  elseif name == "new" then
    app.active, app.phase, app.tool = false, "wait", nil
  elseif name == "result" then
    -- A result marks a completed call, not an actively running tool.
    app.phase, app.tool = "act", { mode = "done" }
  elseif name == "settled" then
    app.tps, app.started = nil, nil
    app.active, app.phase, app.tool = false, value and "fail" or "done", nil
  end
  if not emit(name, value) then return "error" end
  return "ok"
end

-- Even an unexpected extension error must not throw through the host's C ABI.
return function(action, name, data)
  local ok, value = pcall(dispatch, action, name, data)
  local cap = action == "frame" and 256 * 200 * 16 or action == "juice" and 256 * 202 * 16 or 16384
  if not ok or type(value) ~= "string" or #value == 0 or #value > cap then return "error" end
  return value
end
