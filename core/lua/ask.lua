-- The agent asks the user. Nobody answers in a run without a screen, so the model does not get the tool there.
if not zarya.app.attended then return end

local rules = { "Use ask_user when the answer changes what you will do and neither the files nor common sense give it. Everything else you decide yourself." }
for _, prompt in ipairs(zarya.texts("prompts")) do
  if prompt.name == "spec" then
    rules[2] = "When the user asks for something new that leaves many decisions open, and there is no specification of it, ask once with ask_user before you write anything: first a specification, or build it right away. "
      .. "For a small thing, a repair or a change to what exists do not ask that. If they want the specification, read " .. prompt.path .. " and follow it with their request as the idea."
  end
end

zarya.tool {
  name = "ask_user", about = "Ask the user a question with ready answers",
  description = "Ask the user one question with two to four ready answers and wait. The user can also answer in their own words.",
  args = {
    { "question", "string", "One question in the language of the user" },
    { "options", "array", "Two to four answers that exclude each other, the one you recommend first. The user always gets a field for an own answer as well", items = {
      { "label", "string", "The answer in a few words" },
      { "about", "string?", "What it leads to, one short sentence" },
    } },
  },
  rules = rules, main = true,
  title = "ask", rows = 3,
  what = function(a) return a.question end,
  run = function(a)
    local options, labels = {}, {}
    for i, option in ipairs(type(a.options) == "table" and a.options or {}) do
      if i > 6 then break end
      local label = tostring(type(option) == "table" and option.label or option):gsub("%s+", " ")
      local about = type(option) == "table" and option.about and tostring(option.about):gsub("%s+", " ")
      options[i] = about and label .. "\n" .. about or label
      labels[options[i]] = label
    end
    if not options[1] then error("ask_user needs at least two answers to choose from", 0) end
    local said = zarya.ask { text = tostring(a.question), options = options, free = true }
    if said.bad then
      return { view = zarya.tr "no answer, it decides itself", text = "The user closed the question without an answer. Take the answer that you recommend, go on, and say at the end which one you took." }
    end
    local label = labels[said.text]
    return { view = "→ " .. (label or said.text), text = (label and "The user chose: " or "The user answered in their own words: ") .. (label or said.text) }
  end,
}
