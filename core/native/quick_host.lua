-- SPDX-License-Identifier: Apache-2.0
-- The native host owns /next and checks the setting before asking.
local chunk = ...
local next_step
local zarya = {}
function zarya.next(handler) next_step = handler end
function zarya.command(name) assert(name == "next") end
function zarya.setting(name) assert(name == "next"); return true end
function zarya.len(text)
  -- Blood strings are UTF-8. Count leading bytes, including ASCII.
  local _, count = text:gsub("[^\128-\191]", "")
  return count
end
setfenv(chunk, {zarya = zarya})()

return function(op, _, answer)
  if op == "ask" then return next_step.ask() end
  if op == "lines" then return table.concat(next_step.lines(answer), "\n") end
  error("unexpected next operation")
end
