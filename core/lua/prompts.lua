-- /name sends the text of prompts/name.md, /skill:name that of skills/name/SKILL.md. Your own ones go to ~/.zarya/prompts and
-- ~/.zarya/skills. In a prompt $@ is what stands after the command, $1 its first word, ${@:-text} has a text for the case of none.
local function fill(text, args)
  local words = {}
  for word in args:gmatch("%S+") do words[#words + 1] = word end
  text = text:gsub("%${@:%-(.-)}", function(usual) return args == "" and usual or "\1" end)
  text = text:gsub("%$@", "\1"):gsub("%$ARGUMENTS", "\1"):gsub("%$(%d)", function(n) return words[tonumber(n)] or "" end)
  return (text:gsub("\1", function() return args end))
end

local function said(name, args) return "/" .. name .. (args ~= "" and " " .. args or "") end

zarya.commands(function()
  local out = {}
  for _, prompt in ipairs(zarya.texts("prompts")) do
    out[#out + 1] = {
      name = prompt.name, about = prompt.head.description, hint = prompt.head["argument-hint"],
      run = function(args) zarya.send(fill(prompt.text, args), said(prompt.name, args)) end,
    }
  end
  for _, skill in ipairs(zarya.texts("skills")) do
    local name = "skill:" .. skill.name
    out[#out + 1] = {
      name = name, about = skill.head.description,
      run = function(args)
        local folder = skill.path:gsub("[/\\][^/\\]*$", "")
        zarya.send(("<skill name=\"%s\" folder=\"%s\">\n%s\n</skill>%s"):format(skill.name, folder, skill.text, args ~= "" and "\n\n" .. args or ""), said(name, args))
      end,
    }
  end
  return out
end)
