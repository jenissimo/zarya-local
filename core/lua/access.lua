-- Other folders by permission. Windows keeps the commands of the agent inside the open folders, this file only asks.
local tr = zarya.tr
local refused = zarya.state("refused", {})

if zarya.app.attended then
  zarya.tool {
    name = "access", about = "Ask the user for permission to change files in another folder",
    description = "Ask the user for permission to change files in a folder outside the ones you may change. Reading needs no permission. Call it before the first change there, once for a whole folder.",
    args = {
      { "path", "string", "The folder (relative or absolute)" },
      { "why", "string", "One short sentence for the user, in the user's language: what you want to change there" },
    },
    title = "ask for access", rows = 2,
    what = function(a) return a.path end,
    run = function(a)
      local found = zarya.reach { path = a.path }
      if found.bad then return found end
      local folder = found.view
      if found.text == "open" then return { text = "You can change files in " .. folder .. " already.", view = tr "is open already" } end
      if found.text == "never" then
        return { bad = true, view = tr "this folder cannot be opened for the agent", text = "This folder can never be changed by the agent. Tell the user what has to be done there." }
      end
      local once, always = tr "for this conversation", tr "always in this project"
      local no = { bad = true, view = tr "no", text = "The user said no. Do the task without this folder, or say what you cannot do." }
      if refused[folder] then return no end
      -- The reason comes from the model, so it must not look like a part of the question.
      local why = tostring(a.why or ""):gsub("%c+", " "):sub(1, 400)
      local said = zarya.ask { text = tr("The agent asks to change files in {}\nWhy: {}", folder, why), options = { once, always, no.view } }
      if said.text ~= once and said.text ~= always then
        refused[folder] = true
        zarya.signal("access", { open = false, folder = folder })
        return no
      end
      local opened = zarya.allow { path = folder, always = said.text == always }
      if opened.bad then return opened end
      zarya.signal("access", { open = true, folder = folder })
      return { view = tr("opened {}", said.text), text = "Allowed: you can change files in " .. folder .. " from now on. Programs that already run keep their old rights: restart them." }
    end,
  }
end

local DENIED = { "Permission denied", "Access is denied", "Отказано в доступе", "WinError 5", "EPERM", "EACCES" }
zarya.on("result", function(r)
  if r.name ~= "bash" or not r.bad or not zarya.app.walled then return end
  if zarya.app.attended and not zarya.app.private and not zarya.app.crew then
    local out = r.text:lower()
    if out:find("could not resolve host", 1, true) or out:find("failed to connect to", 1, true)
        or out:find("getaddrinfo failed", 1, true) or out:find("temporary failure in name resolution", 1, true) then
      return "[zarya: Shell programs have limited network access. Use fetch with a public HTTPS URL and a short reason for a download. Respect a refusal.]"
    end
  end
  for _, sign in ipairs(DENIED) do
    if r.text:find(sign, 1, true) then
      return "[zarya: something was refused. If the path is outside " .. zarya.app.folders .. ", that is the sandbox: trying again or another tool will not help. "
        .. "The command may have done part of its work: check before you repeat it."
        .. (zarya.app.attended and " Another folder: call access." or " Nobody is here to ask: do the task without it and say so at the end.")
        .. " If the path is inside, look for another cause, such as a file in use.]"
    end
  end
end)
