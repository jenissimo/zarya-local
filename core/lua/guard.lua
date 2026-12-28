-- Stops the commands that nobody wants, before they start. A net for accidents: what holds for certain is the sandbox.

local function set(words)
  local out = {}
  for word in words:gmatch("%S+") do out[word] = true end
  return out
end
local LEADS = set "sudo time command exec nohup env xargs then do else if while !"
local REMOVES = set "rm rmdir unlink shred mv del rd"
local DELETES = set "rm unlink shred del"
-- Unknown formats, media, data and files without an extension can all be
-- irreplaceable inputs. Keep only narrow compiler-cache exceptions, in sync
-- with risk.rs. A suffix with multiple meanings (e.g. OBJ) is not a cache.
local BUILD_OUTPUT = set "o pyc rlib rmeta"
local WRITES = set "rm rmdir unlink shred mv del rd touch mkdir tee truncate chmod"
local REMOVING = { "rmtree%s*%(", "unlink%w*%s*%(", "os%.remove", "rmSync", "rmdir%w*%s*%(", "%.rm%s*%(" }

--- The commands of a line as lists of words, without the quotes.
local function commands(line)
  local out, words, docs, word, quote, glob = {}, {}, {}
  local visible, from = {}, 1
  local function finish()
    if word then
      words[#words + 1] = word
      if glob then
        words.globs = words.globs or {}
        words.globs[word] = true
      end
    end
    word, glob = nil, nil
  end
  local function close()
    finish()
    if #words > 0 then out[#out + 1] = words end
    words = {}
  end
  local i = 1
  while i <= #line do
    local ch = line:sub(i, i)
    if quote then
      if ch == quote then quote = nil else word = word .. ch end
    elseif ch == "'" or ch == '"' then
      quote, word = ch, word or ""
    elseif ch == "\\" and line:sub(i + 1, i + 1) == "\n" then
      i = i + 1
    elseif ch == "\\" and line:sub(i + 1, i + 1):match("[*?%[#; \t]") then
      i = i + 1
      word = (word or "") .. line:sub(i, i)
    elseif ch == "#" and not word then
      visible[#visible + 1] = line:sub(from, i - 1)
      i = (line:find("\n", i, true) or #line + 1) - 1
      from = i + 1
    elseif ch == "<" and line:sub(i - 1, i - 1) ~= "<" and line:sub(i, i + 1) == "<<" then
      -- Only the body is data. Commands after the delimiter on the header still run.
      local dash, _, tag, after = line:match("^<<(%-?)[ \t]*\\?(['\"]?)([%w_.%-]+)%2()", i)
      if tag then
        finish()
        docs[#docs + 1] = { tag = tag, tabs = dash == "-" }
        i = after - 1
      else
        word = (word or "") .. ch
      end
    elseif ch:match("[;|&\n()`]") then
      close()
      if ch == "\n" and #docs > 0 then
        visible[#visible + 1] = line:sub(from, i)
        for _, doc in ipairs(docs) do
          while i < #line do
            local after = line:find("\n", i + 1, true) or #line + 1
            local body = line:sub(i + 1, after - 1):gsub("\r$", "")
            i = after
            if (doc.tabs and body:gsub("^\t+", "") or body) == doc.tag then break end
          end
        end
        docs, from = {}, i + 1
      end
    elseif ch == ">" then
      -- The target of a redirect, marked so that nothing else looks like it.
      if word and word:match("^%d$") then word = nil end
      finish()
      while line:sub(i + 1, i + 1):match("[>|]") do i = i + 1 end
      if line:sub(i + 1, i + 1) == "&" then i = i + 1 end
      while line:sub(i + 1, i + 1):match("[ \t]") do i = i + 1 end
      word = "\0"
    elseif ch:match("%s") then
      finish()
    else
      if ch == "*" or ch == "?" or ch == "[" then glob = true end
      word = (word or "") .. ch
    end
    i = i + 1
  end
  close()
  visible[#visible + 1] = line:sub(from)
  return out, table.concat(visible)
end

local function drive(path) return path:match("^/%*?$") or path:match("^/%a/?%*?$") or path:match("^%a:[/\\]*%*?$") end
local function absolute(path) return path:match("^/") or path:match("^%a:[/\\]") or path:match("^~") or path:match("^%.%.") end
local function clean(path) return (path:gsub("\\", "/"):gsub("^/(%a)/", "%1:/"):gsub("^/(%a)$", "%1:"):gsub("/+$", ""):gsub("^%./", ""):lower()) end

local function refuse(what, path)
  return "Not run: this command would " .. what .. " " .. path .. ". Nothing was done. "
end

-- Catch broad cleanup in the project root. A specific basename and
-- cleaning inside a separate build directory remain possible.
local function rootfile(path, home, moved)
  local dir = clean(path):gsub("/+", "/"):gsub("/%./", "/"):match("^(.*)/[^/]+$")
  if dir ~= home and (moved or (dir and dir ~= "." and dir ~= "$pwd" and dir ~= "${pwd}")) then return end
  return path:match("([^/\\]+)/*$")
end

local function broad(file)
  file = file:lower()
  if file:match("^%*+$") or file == "*.*" then return true end
  local list = file:match("^%*+%.?{([^{}]+)}$")
  if list then
    for item in list:gmatch("[^,]+") do
      if not BUILD_OUTPUT[item:gsub("^%.", "")] then return true end
    end
    return false
  end
  local ext = file:match("^%*+%.(.+)$")
  return ext and not BUILD_OUTPUT[ext]
end

local function key(file) return zarya.app.system == "windows" and file:lower() or file end
local function material(file)
  return file:sub(-1) ~= "/" and not BUILD_OUTPUT[file:lower():match("%.([^.]+)$")]
end
local state = zarya.state("cleanup", {known = {}})
local function remember(path)
  local file = type(path) == "string" and rootfile(path, clean(zarya.app.folder), false)
  if file and material(file) then state.known[key(file)] = file end
end
zarya.on("new", function() state.known, state.plan = {}, nil end)
zarya.on("result", function(r)
  if not r.bad and (r.name == "write" or r.name == "edit") then remember(r.args.path) end
end)

-- Only root project files can trigger a directory check. Simple
-- shell wildcards are matched in Lua, never expanded by executing a command.
local function candidate(plan, file, glob)
  file = key(file)
  if not glob then
    if material(file) and not plan.named[file] then
      plan.named[file], plan.count = true, plan.count + 1
    end
    return
  end
  local function add(mask)
    if not material(mask) then return end
    local pattern, stars = mask:gsub("([^%w*?])", "%%%1"):gsub("%*+", ".*")
    if stars > 3 or #plan.masks >= 32 or mask:find("%[") then plan.uncertain = true; return end
    plan.masks[#plan.masks + 1] = "^" .. pattern:gsub("%?", ".") .. "$"
  end
  local left, items, right = file:gsub("%[ch%]", "{c,h}"):match("^(.-){([^{}]+)}([^{}]*)$")
  if not items then return add(file) end
  for item in items:gmatch("[^,]+") do add(left .. item .. right) end
end

local function matches(plan, file)
  local name = key(file)
  if plan.named[name] then return true end
  for _, mask in ipairs(plan.masks) do
    if (name:sub(1,1) ~= "." or mask:sub(2,3) == "%.") and name:match(mask) then return true end
  end
end

local function warning(reason, files, rewrite)
  local more = #files > 5 and ", ..." or ""
  if #files > 0 then
    table.sort(files)
    reason = reason .. " Files at risk: " .. table.concat(files, ", ", 1, math.min(5, #files)):gsub("%c", "?") .. more .. "."
  end
  if rewrite then return reason .. " Inspect the intended changes and edit only the exact named files." end
  return reason .. " Keep the project inputs. Remove one named disposable file or clean only a dedicated output directory."
end

-- In-place scripts and their options are data. Check only unquoted
-- filename patterns, separately from removals in the same shell request.
local function rewrites(plan, name, words, home, moved)
  if not words.globs or (name ~= "sed" and name ~= "perl" and name ~= "truncate") then return end
  local inplace, script, skip, options = false, name == "truncate", false, true
  for i = 2, #words do
    local arg = words[i]
    if skip then
      skip = false
    elseif options and arg == "--" then
      options = false
    elseif options and arg:sub(1, 1) == "-" then
      if name == "truncate" then
        skip = arg == "-s" or arg == "--size" or arg == "-r" or arg == "--reference"
        inplace = inplace or skip or arg:match("^%-[sr].") or arg:match("^%-%-size=") or arg:match("^%-%-reference=")
      else
        local program = name == "sed" and arg:match("^%-[nEzrsu]*[ef](.*)$")
          or name == "perl" and arg:match("^%-[pna0wu]*[eE](.*)$")
        if program or arg == "--expression" or arg == "--file" then
          script, skip = true, not program or program == ""
        elseif arg:match("^%-%-expression=") or arg:match("^%-%-file=") then
          script = true
        elseif arg:match("^%-[nEzrsupaw0]*i") or arg == "--in-place" or arg:match("^%-%-in%-place=") then
          inplace = true
        end
      end
    elseif arg:sub(1, 1) ~= "\0" then
      if not script then
        script = true
      elseif inplace and words.globs[arg] then
        local file = rootfile(arg, home, moved)
        if file then
          plan.edit = plan.edit or {masks = {}, named = {}, count = 0, rewrite = true}
          candidate(plan.edit, file, true)
        end
      end
    end
  end
end

local function check(command, plan, argv)
  -- Linux benchmarks have a container. A native macOS shell runs as the user.
  local bare = (zarya.app.system == "windows" or zarya.app.system == "macos") and not zarya.app.walled
  local home, moved = clean(zarya.app.folder), false
  local parsed, text
  if argv then
    -- No shell tokenization. Some Windows utilities expand masks themselves.
    if type(argv) ~= "table" then return "Not run: argv must be an array of strings." end
    local words = {globs = {}}
    for i, word in ipairs(argv) do
      if type(word) ~= "string" then return "Not run: argv must contain only strings." end
      words[i] = word
      if zarya.app.system == "windows" and word:find("[*?%[]") then words.globs[word] = true end
    end
    parsed, text = {words}, command
  else
    parsed, text = commands(command)
  end
  for _, words in ipairs(parsed) do
    while words[1] and (words[1]:match("^[%w_]+=") or LEADS[words[1]]) do table.remove(words, 1) end
    local name = (words[1] or ""):match("[^/\\]*$"):lower():gsub("%.exe$", "")
    local paths, flags, targets = {}, "", {}
    for i = 2, #words do
      local word = words[i]
      if word:sub(1, 1) == "\0" then targets[#targets + 1] = word:sub(2)
      elseif word:sub(1, 1) == "-" then flags = flags .. " " .. word
      else paths[#paths + 1] = word end
    end
    local deep = flags:match(" %-%a*[rR]") or flags:match("recursive")

    -- A walk over a whole drive takes tens of minutes.
    local from = name == "find" and not flags:match("maxdepth") and paths[1]
      or (name == "rg" or name == "fd" or name == "grep" and deep) and paths[2]
      or (name == "du" or name == "tree" or (name == "ls" or name == "dir") and deep) and paths[1]
    if from and drive(from) then
      return "Not run: this would walk over the whole drive " .. from .. " and take tens of minutes. Name the folder it can be in, or look only two or three levels deep with find -maxdepth 3."
    end

    if name == "cd" or name == "pushd" then
      local to = clean(paths[1] or "")
      if to ~= "." and to ~= "$pwd" and to ~= "${pwd}" then moved = to ~= home end
    end
    rewrites(plan, name, words, home, moved)
    if name == "find" and not moved then
      local spec = table.concat(words, " ", 2):gsub("^%./? ", ""):gsub("^%-maxdepth 1 ", ""):gsub("^%-type f ", "")
      local mask = spec:match("^%-i?name (%S+) %-delete$")
      if spec == "-delete" or (mask and broad(mask)) then
        return warning("Not run: find would delete across the project root.", {})
      end
    end
    if REMOVES[name] then
      for i, path in ipairs(paths) do
        local at = clean(path)
        local file = DELETES[name] and rootfile(path, home, moved)
        if file then
          local glob = words.globs and words.globs[path]
          candidate(plan, file, glob)
          if glob and broad(file) then
            local files = {}
            for _, known in pairs(state.known) do
              if matches(plan, known) then files[#files + 1] = known end
            end
            return warning(refuse("delete project files matching", path), files)
          end
        end
        local whole = at == home or not moved and (at == "." or at == "") and path ~= ""
        local git = at == home .. "/.git" or not moved and at == ".git"
        if (whole or git) and not (name == "mv" and i == #paths) then
          return refuse("remove", whole and "the whole project" or ".git with the whole history") .. "/undo could not bring it back. If the user needs exactly this, tell them the command."
        end
      end
    end

    -- Without the sandbox the text is all there is to go by.
    if bare then
      if WRITES[name] then for _, path in ipairs(paths) do targets[#targets + 1] = path end end
      if name == "cp" or name == "ln" or name == "install" then targets[#targets + 1] = paths[#paths] end
      if name == "find" and (flags:match("%-delete") or flags:match("%-exec")) then targets[#targets + 1] = paths[1] end
      if name == "git" and flags:match("%-%-global") and paths[1] == "config" and #paths > 2 then return refuse("change", "the git settings of the user") end
      if name == "rm" and deep then
        for _, path in ipairs(paths) do
          local var = path:match("^%$(%b{})[/\\]") or path:match("^%$([%w_]+)[/\\]")
          if var and not var:find(":?", 1, true) and not text:find(var:gsub("[{}]", "") .. "=", 1, true) then
            return refuse("remove a folder outside the project if the variable is empty:", path) .. 'Write the path out, or use "${DIR:?}/...".'
          end
        end
      end
      for _, path in ipairs(targets) do
        if absolute(path) and not path:match("^/dev/") and not path:find("$", 1, true) and not zarya.may_change((path:gsub("[/\\]?%*.*$", ""))) then
          return refuse("change", path .. ", outside the folders you may change (" .. zarya.app.folders .. ")") .. (zarya.app.attended and "To ask the user, call access." or "Do the task without it and say so at the end.")
        end
      end
    end
  end
  if bare then
    for _, sign in ipairs(REMOVING) do
      if command:find(sign) then
        for _, path in command:gmatch("(['\"])(%a:[/\\][^'\"\n]*)%1") do
          if not zarya.may_change((path:gsub("\\\\", "\\"))) then return refuse("remove", path .. ", outside the folders you may change") end
        end
      end
    end
  end
end

local function risky(plan)
  return plan and (plan.uncertain or plan.masks[1] or plan.count >= 3)
end

zarya.on("call", function(c)
  local command = c.name == "bash" and type(c.args) == "table" and c.args.command
  state.plan = nil
  if type(command) ~= "string" then return end
  local plan = {command = command, masks = {}, named = {}, count = 0}
  local reason = check(command, plan, c.args.argv)
  if not reason and (risky(plan) or risky(plan.edit)) then state.plan = plan end
  return reason
end)

local function inspect(plan, listing)
  if not risky(plan) then return end
  if plan.uncertain or not listing or listing.bad or not listing.text or listing.text:find("limit reached", 1, true) then
    local kind = plan.rewrite and "in-place edit" or "removal"
    return warning("Not run: cannot verify the complete set of " .. kind .. " targets.", {}, plan.rewrite)
  end
  local files = {}
  for file in listing.text:gmatch("[^\n]+") do
    if material(file) and matches(plan, file) then files[#files + 1] = file end
  end
  if #files == 1 and not state.known[key(files[1])] then
    for _, path in ipairs(zarya.facts().changed) do remember(path) end
  end
  if #files > 1 or (#files == 1 and state.known[key(files[1])]) then
    local why = plan.rewrite and "this command would edit project files in place." or "this cleanup would remove project work."
    return warning("Not run: " .. why, files, plan.rewrite)
  end
end

-- A hook cannot yield. Only the corresponding bash tool may ask the
-- sandbox to list the working directory, just before running the command.
function zarya.share.check_cleanup(command)
  local plan = state.plan
  state.plan = nil
  if not plan or plan.command ~= command then return end
  local listing = not plan.uncertain and zarya.ls {path = ".", limit = 2000}
  return inspect(plan, listing) or inspect(plan.edit, listing)
end
