-- SPDX-License-Identifier: Apache-2.0
-- One bounded VM per project turn with a goal. There are no user profiles, callbacks
-- into the terminal, session replay or executable strings in this bridge.
local events, shared, state, command, order = {}, {}, nil, nil, nil
local zarya = { share = shared, app = { attended = true } }
function zarya.state(key, value)
  assert(key == "goal" and state == nil)
  state = value
  return state
end
function zarya.on(key, handler)
  assert(not events[key])
  events[key] = handler
end
function zarya.command(name, _, handler)
  assert(name == "goal" and not command)
  command = handler
end
function zarya.texts() return {} end
function zarya.tr(text) return text end
function zarya.say() end -- The host prints the final outcome after recovery.
function zarya.send(request) order = request end

do
-- EMBED_GOAL_MODULE
end

local judge = {name = "subagent", args = {agent = "judge", task = "goal"}}
return function(op, name, data)
  if op == "begin" then
    assert(not order and data ~= "" and data ~= "off")
    command(data)
    assert(shared.goal_text() == data)
    events.task()
    return order
  end
  assert(order)
  if op == "restore" then
    assert(#data <= 6000)
    state.found = data ~= "" and data or nil
    return ""
  end
  if op == "finding" then return state.found or "" end
  if op == "allow" then return events.call(judge) or "" end
  if op == "case" then return assert(shared.goal_case()) end
  if op == "report" then
    return events.result({name = judge.name, args = judge.args, text = data, bad = name ~= "ok"}) or ""
  end
  if op == "result" then
    -- A failed write may already have replaced the destination. Use the
    -- keeper's conservative job rule for every attempted mutation.
    events.result({name = name == "mutation" and "job" or name, bad = data == "bad"})
    return ""
  end
  if op == "finish" then
    if state.reached then return "confirmed" end
    local next_step = shared.goal()
    if next_step then return "continue\n" .. next_step end
    return "unconfirmed"
  end
  error("unexpected goal operation")
end
