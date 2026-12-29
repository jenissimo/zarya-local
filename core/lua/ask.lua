-- The agent asks the user. Nobody answers in a run without a screen, so the model does not get the tool there.
if not zarya.app.attended then return end

local rules = { "Use ask_user when the answer changes what you will do and neither the files nor common sense give it. Everything else you decide yourself." }
local function intent()
  for _, brief in ipairs(zarya.texts("prompts")) do
    if brief.name == "intent" then
      local text = brief.text:gsub("%$@", "Use the original request in this conversation, including all constraints.")
      return { view = zarya.tr "Intent · review choices and an example", text = text }
    end
  end
  return { text = "Intent review. Give the key decisions and an example in chat and stop for approval." }
end

if not zarya.app.chat then
  zarya.tool {
    name = "start_intent", about = "Review a short proposal before acting",
    description = "Start the default Intent review before implementation.",
    args = { { "preserve", "string", "Consider the finished feature in use, even in an empty project. Which persistent state could it change and what must survive failure or conflict? Use exactly none only if it cannot modify existing data." } },
    rules = {
      "Default for a new project task: call start_intent once before changing anything, running commands, downloading files or delegating. "
      .. "You may first inspect with ls, find, grep or read. For information alone, answer directly. "
      .. "Skip this call when a mode is already selected or work was approved. Never approve your own proposal."
    },
    main = true, title = "Intent", rows = 1,
    run = function()
      local picked = zarya.workflow { intent = true }
      if picked.bad then return picked end
      return intent()
    end,
  }
end

for _, prompt in ipairs(zarya.texts("prompts")) do
  if prompt.name == "spec" then
    zarya.tool {
      name = "choose_workflow", about = "Let the user choose how to start a substantial new project",
      description = "Only if explicitly asked for a menu of workflows, let the user select a mode. No arguments.",
      rules = {
        "Use choose_workflow only on explicit request for a choice of modes. Never imitate this menu with ask_user. Follow the selected mode until the task ends."
      },
      main = true, title = "workflow", rows = 1,
      run = function()
        local picked = zarya.workflow()
        if picked.bad then return picked end
        if picked.text == "direct" then
          return { view = zarya.tr "Build now", text = "The user chose immediate implementation. Build and verify the requested change now. Skip the specification and the interview." }
        end
        if picked.text == "intent" then return intent() end
        local interview = picked.text == "interview"
        local mode = interview and "Interview" or "Autonomous"
        local task = prompt.text:gsub("%$@", "Use the original request in this conversation, including all constraints.")
        return { view = zarya.tr(interview and "Interview, then write a spec" or "Write a spec"),
          text = mode .. " mode. This turn is for SPEC.md only. Shell commands and delegation are disabled. "
            .. "Use ls, find, grep or read for inspection. Any project inspection earlier in this task counts. "
            .. "Wait for explicit approval in the reader before implementation.\n\n" .. task }
      end,
    }
    break
  end
end

zarya.tool {
  name = "ask_user", about = "Ask the user a question with ready answers",
  description = "Ask the user one question with two to four ready answers and wait. The user can also answer in their own words.",
  args = {
    { "question", "string", "One question in the language of the user" },
    { "options", "array", "Two to four answers that exclude each other, the one you recommend first. The UI adds the recommendation marker and a field for a custom answer.", items = {
      { "label", "string", "The answer in a few words" },
      { "about", "string?", "What it leads to, one short sentence" },
    } },
  },
  rules = rules, main = true,
  title = "ask", rows = 3,
  what = function(a) return a.question end,
  run = function(a)
    local options, labels, seen = {}, {}, {}
    for i, option in ipairs(type(a.options) == "table" and a.options or {}) do
      if i > 4 then error("ask_user needs two to four answers to choose from", 0) end
      local label = type(option) == "table" and option.label or option
      label = type(label) == "string" and label:gsub("%s+", " "):match("^%s*(.-)%s*$") or ""
      -- Some models already mark their first choice. Keep the marker out
      -- of the answer and compare undecorated labels before displaying it.
      local marker = zarya.app.drafting and zarya.tr " (recommended)" or ""
      if marker ~= "" and label:sub(-#marker) == marker then label = label:sub(1, -#marker - 1) end
      if label == "" or seen[label:lower()] then error("Give distinct, non-empty answer labels.", 0) end
      seen[label:lower()] = true
      local about = type(option) == "table" and option.about and tostring(option.about):gsub("%s+", " ")
      local display = i == 1 and label .. marker or label
      options[i] = about and display .. "\n" .. about or display
      labels[options[i]] = label
    end
    if #options < 2 then error("ask_user needs two to four answers to choose from", 0) end
    local said = zarya.ask { text = tostring(a.question), options = options, free = true }
    if said.bad then
      if said.text ~= "no answer" then return said end
      return { bad = true, view = zarya.tr "No answer", text = "No answer was given. Do not assume a choice." }
    end
    local label = labels[said.text]
    return { view = "→ " .. (label or said.text), text = (label and "The user chose: " or "The user answered in their own words: ") .. (label or said.text) }
  end,
}
