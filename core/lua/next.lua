-- After an answer: up to three messages the user may want to send next, each on one key.
-- Only for a model that can answer without thinking and without reading the conversation again, see `quick` in servers.lua.
local MOST = 3

local ASK = ([[[zarya] The user has your last answer on the screen and decides what to do next. Do not call a tool. Write up to %d messages the user may want to send you now, the most useful one first, one per line and nothing else.

Each line is an order to you, in the language of the user and in their manner, at most 12 words, and names the exact file, test or thing it is about. If your last answer asks the user something, write the likely answers to it. Otherwise good ones are: try what has not been tried yet, repair a weakness you know of, the next part of what the user is after. Leave out what is already done and what fits any project. One good line is better than three. If nothing useful is left, write only: nothing]]):format(MOST)

zarya.next {
  ask = function() return zarya.setting("next") ~= false and ASK or nil end,
  --- The model may still number its lines or put them in quotes.
  lines = function(answer)
    local out, seen = {}, {}
    for line in answer:gmatch("[^\n]+") do
      line = line:gsub("^%s+", ""):gsub("%s+$", ""):gsub("^[-*•]%s+", ""):gsub("^%d[.)]%s+", ""):gsub('^["\'`](.*)["\'`]$', "%1"):gsub("^«(.*)»$", "%1")
      if #line > 2 and zarya.len(line) <= 200 and not line:lower():match("^nothing%W*$") and line:sub(1, 3) ~= "```" and not seen[line] and #out < MOST then
        out[#out + 1], seen[line] = line, true
      end
    end
    return out
  end,
}

zarya.command("next", "suggestions for the next step after an answer: on or off", function()
  local on = zarya.setting("next") == false
  zarya.setting("next", on)
  return on and zarya.tr "Suggestions are on: up to three lines after an answer, Alt+1..3 sends one" or zarya.tr "Suggestions are off"
end)
