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
local failed = assert(loadfile("core/native/ui_dispatch.lua"))(function() error("no") end)
assert(failed("command", "stats", "") == "error")
print("ui dispatcher ok")
