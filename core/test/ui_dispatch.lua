-- SPDX-License-Identifier: Apache-2.0
-- Run from the repository root using LuaJIT 2.1 (Lua 5.1 setfenv semantics).
local adapter = assert(loadfile("core/native/ui_dispatch.lua"))
local rhythm = assert(loadfile("core/lua/rhythm.lua"))
local dispatch = adapter(rhythm)
assert(type(dispatch) == "function")
assert(dispatch("commands", "", ""):find("/stats", 1, true))
assert(dispatch("command", "unknown", "") == "unknown")
assert(dispatch("event", "task", "") == "ok")
assert(dispatch("event", "result", "1 123") == "ok")
assert(dispatch("event", "result", "0 7") == "ok")
assert(dispatch("event", "test_passed", "") == "ok")
assert(dispatch("event", "settled", "0") == "ok")
local report = dispatch("command", "stats", "")
for _, expected in ipairs { "Tasks: 1", "Completed: 1", "Cancelled: 0", "Tool calls: 2", "Tool errors: 1",
                            "Tool time: 130 ms", "Verified tasks: 1", "Phase: done" } do
  assert(report:find(expected, 1, true), expected .. ": " .. report)
end
for _, bad in ipairs { "", "1", "2 0", "1 -1", "1 1.0", "1 1 2", " 1 1", "1 1\n", "1 9007199254740992" } do
  assert(dispatch("event", "result", bad) == "error", bad)
end
assert(dispatch("event", "task", "user text") == "error")
assert(dispatch("event", "settled", "2") == "error")
assert(dispatch("event", "other", "") == "unknown")
assert(dispatch("command", "stats", "unexpected") == "error")
assert(dispatch("event", "new", "") == "ok")
assert(dispatch("command", "stats", ""):find("Tasks: 0", 1, true))
assert(dispatch("event", "task", "") == "ok")
assert(dispatch("event", "settled", "1") == "ok")
assert(dispatch("command", "stats", ""):find("Cancelled: 1", 1, true))
local live = adapter(assert(loadfile("core/lua/rhythm.lua")))
local function sample(name, data)
  local s = live("pulse", name, data)
  local phase, a, b, c, d = s:match("^(%a+) (%d+) (%d+) (%d+) (%d+)$")
  assert(phase == name, s)
  for _, n in ipairs { a, b, c, d } do assert(tonumber(n) <= 1000) end
  return tonumber(a), tonumber(b), tonumber(c), tonumber(d)
end
sample("idle", "0 0 0")
for _, phase in ipairs { "wait", "think", "answer", "code", "tool", "hold", "fold", "done" } do
  sample(phase, "1 0 0")
end
local activity = live("command", "stats", "")
assert(activity:find("Activity: think 1, code 1, answer 1, tool 1, hold 1", 1, true))
assert(live("event", "new", "") == "ok")
sample("think", "100 0 0")
assert(live("event", "call", "0") == "ok")
assert(live("event", "call", "not an argument") == "error")
assert(live("event", "reply", "0") == "ok")
assert(live("event", "rate", "1865") == "ok")
for _, bad in ipairs { "", "0", "-1", "1.0", "1 2", "100000001" } do
  assert(live("event", "rate", bad) == "error")
end
sample("think", "200 100 1") -- first telemetry counter establishes a baseline
local _, burst = sample("think", "300 300 2")
assert(burst > 0)
assert(live("command", "stats", ""):find("Peak pulse: " .. burst .. "/1000", 1, true))
local _, stall = sample("think", "1500 300 2")
assert(stall < burst)
local _, noise = sample("think", "1600 1 3") -- counter regression resets the rate
assert(noise == 0)
assert(live("event", "result", "1 3") == "ok")
local _, _, _, failure = sample("think", "1601 1 3")
assert(failure > 0)
assert(live("event", "test_passed", "") == "ok")
local _, _, success = sample("think", "1602 1 3")
assert(success > 0)
for _, bad in ipairs { "", "1 2", "1 2 3 4", "-1 2 3", "1 +2 3", "1 2 3\n", "1601 1 3", "9007199254740992 0 0", "1602 1073741825 0", "1602 0 1073741825" } do
  assert(live("pulse", "think", bad) == "error", bad)
end
assert(live("pulse", "unknown", "1602 0 0") == "error")
sample("idle", "9007199254740991 1073741824 1073741824")
assert(live("event", "new", "") == "ok")
local reset_report = live("command", "stats", "")
assert(reset_report:find("Activity: think 0, code 0, answer 0, tool 0, hold 0", 1, true))
assert(reset_report:find("Peak pulse: 0/1000", 1, true))
assert(live("pulse", "idle", "1 0 0") == "error") -- time remains monotonic across new
local failed = assert(loadfile("core/native/ui_dispatch.lua"))(function() error("no") end)
assert(failed("command", "stats", "") == "error")
print("ui dispatcher ok")
