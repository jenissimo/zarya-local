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
        return { bad = true, view = tr "this folder cannot be opened for the agent", text = "Zarya policy forbids opening this folder. No program ran. Use a permitted workspace location if it meets the request. Do not retry the denied access." }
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
