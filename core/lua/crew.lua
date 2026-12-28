-- Subagents: the same model with an empty memory and a role, one at a time. The roles are agents/*.md, your own ones go to
-- ~/.zarya/agents. In the head of such a file `tools` names the only tools it gets, and `gets: requests` puts what the user
-- has asked for in front of its task, word for word, so that it does not have to believe the author of the work. `gets: goal` is the same for the
-- goal of /goal, see goal.lua.
local ROOM = 45000 -- bytes for the words of the user
local FILES = 60

local roles = zarya.texts("agents")
if not roles[1] then return end
local last = zarya.state("last", {})

local names, about = {}, {}
for i, role in ipairs(roles) do
  names[i], about[i] = role.name, "- " .. role.name .. ": " .. (role.head.description or "")
end

local function requests(focus)
  local facts = zarya.facts()
  local asked, out = {}, {}
  for _, text in ipairs(facts.asked) do
    if not text:match("^/check") then asked[#asked + 1] = text end
  end
  if asked[1] then
    out[1] = "The user asked for this, word for word, the oldest request first:"
    for _, text in ipairs(zarya.fitting(asked, ROOM)) do out[#out + 1] = "<request>\n" .. text .. "\n</request>" end
    out[#out + 1] = "The author has answered all of it."
  else
    out[1] = "There is no earlier conversation about this work. Take its promises from the README, the documentation, the help text and the tests."
  end
  local files = facts.changed
  if files[1] then
    out[#out + 1] = "Files the author changed: " .. table.concat(files, ", ", 1, math.min(#files, FILES)) .. (#files > FILES and " and " .. #files - FILES .. " more" or "") .. "."
  end
  if focus ~= "" and focus ~= "everything" then out[#out + 1] = "Look at this above all: " .. focus end
  return table.concat(out, "\n\n")
end

zarya.tool {
  name = "subagent", about = "Hand a task to a subagent with an empty memory of its own",
  description = "Hand a task to a subagent and wait for its report. It works in the same folder with the same model, one at a time, and knows nothing of this conversation: the task must contain everything it needs. "
    .. "Use it when the user or an instruction asks for it, or when a search through many files would fill your own memory.\nAgents:\n" .. table.concat(about, "\n"),
  args = {
    { "agent", "string", "Which one", enum = names },
    { "task", "string", "The whole task. {previous} stands for the report of the subagent before this one, do not copy it" },
  },
  -- Not for the subagents themselves.
  main = true,
  title = "subagent", rows = -12,
  what = function(a) return tostring(a.agent) .. " · " .. tostring(a.task):gsub("%s+", " "):sub(1, 400) end,
  run = function(a)
    local role
    for _, one in ipairs(zarya.texts("agents")) do
      if one.name == a.agent then role = one end
    end
    if not role then error("There is no agent " .. tostring(a.agent) .. ". There are: " .. table.concat(names, ", "), 0) end
    local task = tostring(a.task or ""):gsub("{previous}", function() return last.report or "(there is no report before this one)" end)
    if role.head.gets == "requests" then task = requests(task) .. "\n\nCheck the finished work: try to break it, repair what breaks, and report." end
    if role.head.gets == "goal" then task = zarya.share.goal_case and zarya.share.goal_case() or requests(task) end
    local tools
    if role.head.tools then
      tools = {}
      for name in role.head.tools:gmatch("[%w_-]+") do tools[#tools + 1] = name end
    end
    local done = zarya.agent { role = role.name, system = role.text, tools = tools, task = task }
    if not done.bad then last.report = done.text end
    return done
  end,
}
