-- /goal <what has to be there>: the agent works until a judge with an empty memory agrees that it is. The judge is the role
-- agents/judge.md and gets the goal from here, word for word, so its author cannot soften it. keeper.lua asks for the judge
-- when the agent wants to finish.
local tr, share = zarya.tr, zarya.share
local LOOKS = 12 -- of the judge in one task, then it is the turn of the user
local ASKS = 3 -- in a row that the agent does not follow: it has made fewer than WORKED calls since the one before
local WORKED = 5
local STOPS = 40 -- finishes of the agent in one task, including those between looks
local INVALID = 2 -- one retry for a failed call or unreadable verdict
local FOUND = 6000 -- bytes of the last report for the next judge

local s = zarya.state("goal", {})
local function begin()
  s.looks, s.asks, s.calls, s.stops, s.invalid = 0, 0, 0, 0, 0
  s.reached, s.waiting, s.repeated = false, false, false
end
local function set(text) s.text, s.found = text, nil; begin() end

local function exhausted()
  return s.looks >= LOOKS or (s.invalid or 0) >= INVALID or s.repeated
end

local function order(text)
  local how
  for _, prompt in ipairs(zarya.texts "prompts") do
    if prompt.name == "spec" then how = prompt.path:gsub("\\", "/") end
  end
  return "<goal>\n" .. text .. "\n</goal>\n\nWork until this goal is reached. "
    .. (zarya.app.attended and "Ask the user only for what they alone can know. " or "Nobody is here to ask: decide yourself what is open. ")
    .. "When you believe that it is reached, say so. Then a judge who knows only the goal and the files tries it out, and the work is over when the judge agrees.\n\n"
    .. "The words of the user and the files they name outweigh everything you write yourself, a plan or a specification too: when yours contradicts them or leads into a dead end, change yours. "
    .. "If a way gets stuck, take another one that leads to the goal. Helpers that are thrown away later are fine."
    .. (zarya.app.attended and "\n\nIf the user picks a specification in choose_workflow, stop at reader review. Resume the goal only after approval."
        or how and "\n\nIf the goal asks for a specification, write it the way " .. how .. " describes, but then go on and build it." or "")
end

function share.goal_text() return s.text end
--- What the judge gets to read.
function share.goal_case()
  if not s.text then return end
  return "<goal>\n" .. s.text .. "\n</goal>" .. (s.found and "\n\nThe judge before you found this. See first whether it is repaired, then look at everything else too:\n<found>\n" .. s.found .. "\n</found>" or "")
end
--- What the agent hears when it wants to finish, and a word for the user.
function share.goal()
  if not s.text or s.reached then return end
  if (s.calls or 0) >= WORKED then s.asks = 0 end
  s.calls, s.stops = 0, (s.stops or 0) + 1
  if exhausted() or s.asks >= ASKS or s.stops > STOPS then
    zarya.say(tr("The goal is not reached. Looks of the judge: {}. It is your turn", s.looks))
    return
  end
  s.asks = s.asks + 1
  return 'If you know of something that the goal still lacks, go on with that now. If nothing is missing, let the judge look: call the subagent tool with the agent "judge" and the task "goal". The judge gets the goal and finds the files without your help.',
    tr "the goal is not confirmed yet"
end

-- Only the first nonempty line can give the verdict. A quote in a report, UNREACHED,
-- or a contradictory second verdict must never confirm the goal.
local function verdict(report)
  local first, evidence
  for line in report:gmatch("[^\n]+") do
    local text = line:match("^%s*(.-)%s*$")
    text = text:match("^%*%*(.-)%*%*$") or text:match("^`(.-)`$") or text
    if text ~= "" then
      if text == "REACHED" or text == "NOT REACHED" then
        if first and first ~= text then return end
        first = text
      elseif not first then
        return
      else
        evidence = true
      end
    end
  end
  if evidence then return first == "REACHED" end
end

local function excerpt(report)
  local n = math.min(#report, FOUND)
  while n > 0 and report:sub(n + 1, n + 1):find("[\128-\191]") do n = n - 1 end
  return report:sub(1, n)
end

local function judge(r)
  return r.name == "subagent" and type(r.args) == "table" and r.args.agent == "judge"
end

local unconfirmed = "[zarya: The goal is unconfirmed. Stop asking the judge and report the remaining blocker to the user.]"
local function pending()
  return share.preservation_pending and share.preservation_pending()
end
zarya.on("task", begin)
zarya.on("new", function() set(nil) end)
-- A model can call the judge directly, without ever trying to finish.
zarya.on("call", function(c)
  if not s.text or not judge(c) then return end
  if pending() then return "Data preservation is unverified. Run the preservation_check if allowed or report the blocker and finish without a verdict." end
  if s.reached then return "The current work is already confirmed. Give your final answer." end
  if exhausted() then return unconfirmed end
end)
zarya.on("result", function(r)
  if not s.text or zarya.app.crew == "judge" then return end
  if not judge(r) then
    s.calls = (s.calls or 0) + 1
    -- Even an unsuccessful shell command may have changed the checked files.
    if r.name == "bash" or r.name == "job" or (not r.bad and (r.name == "edit" or r.name == "write"
        or r.name == "fetch" and r.args and r.args.path)) then
      s.reached, s.waiting, s.repeated = false, false, false
    end
    return
  end
  if pending() or s.reached or exhausted() then return end -- a refused call
  s.looks, s.calls, s.asks = s.looks + 1, 0, 0
  local said
  if not r.bad then said = verdict(r.text) end
  if said == nil then
    s.invalid = (s.invalid or 0) + 1
    if exhausted() then return unconfirmed end
    return "[zarya: the judge gave no usable verdict with evidence. Call it once more.]"
  end
  s.reached, s.invalid = said, 0
  if said then
    zarya.say(tr "The judge: the goal is reached")
    return "[zarya: the goal is reached. Give the user your final answer.]"
  end
  local found = excerpt(r.text)
  s.repeated, s.waiting, s.found = s.waiting and found == s.found, true, found
  zarya.say(tr "The judge: the goal is not reached yet")
  if exhausted() then return unconfirmed end
  return "[zarya: the goal is not reached. Repair what the judge has found, the cause and not only the case that was shown, and look for the same fault in other places. Then finish again.]"
end)
zarya.on("settled", function(phase) if phase == "done" and s.reached then set(nil) end end)

zarya.command("goal", "work on a goal until a judge with an empty memory agrees: /goal and what has to be there, /goal off", function(text)
  text = text:gsub("^%s+", ""):gsub("%s+$", "")
  if text == "" then return s.text and tr("The goal: {}", s.text) or tr "There is no goal. /goal and what has to be there sets one" end
  if text == "off" then
    set(nil)
    return tr "The goal is gone"
  end
  set(text)
  zarya.send(order(text), "/goal " .. text)
end)
