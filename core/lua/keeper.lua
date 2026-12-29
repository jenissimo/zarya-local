-- Looks at how the agent finishes: a cut or empty answer goes on, endless thinking turns into a step, and code nobody has
-- run goes back to be tried. After longer work it has to go through the request once more: agents stop with half of it
-- missing, say so openly, and have often not looked at the request since their memory was folded.
-- Many changes to the code without a run of the project's checks get a word too.
-- Also tells the model how long a slow command took. Not how long it works itself: models take that for a reason to stop early.

zarya.rule("Deliver working results early. Consider both your own actions and what the finished product will do to a user's existing data. An empty workspace says nothing about future inputs. If either can overwrite, remove or partially update stored data, "
  .. "state what must survive in preserve on the first change or Intent review and on each shell command that changes the implementation. Identify the commit point. Keep the old state recoverable until success and respect concurrent changes. "
  .. "On disposable data only, force a realistic failure after work starts but before commit. Assert the fault occurred, reopen and compare with the known prior state, then retry. "
  .. "Set preservation_check on the bash call running this test, describing the fault and assertion. Respect limits on testing and report any unverified risk.")

zarya.rule("Test efficiently without reducing coverage. Run logic cases in one process against the real implementation with fresh case state. "
  .. "Reserve separate launches for end-to-end behavior, isolation and required black-box cases. "
  .. "Run tests directly with visible exit status. For slow failures, iterate on the smallest reproducer, then run the original suite on the final revision. Reuse current passing results.")

local RETRIES = 2 -- in a row: a model that only sends empty answers would never stop otherwise
-- Tokens of thinking at a stretch. The core itself stops an answer that goes round in circles. Of eleven real thoughts longer
-- than 32 000 eight came to a step by themselves, so only what would be lost at the limit of an answer ends here.
local MOST, PUSHES = 64000, 6
local SLOW = 2 -- seconds of a command
-- One broad audit per substantial task. A fresh edit can require another
-- specific check, but running the check cannot buy another general audit.
local WORK, MAX_GAPS = 15, 2
-- A time-limited batch can reserve its last seconds for finishing. Only
-- optional rereads use this cutoff. Untried changes, jobs and /goal still apply.
local review_until = tonumber(os.getenv("ZARYA_REVIEW_UNTIL") or "")
local quick_repair = not zarya.app.attended and os.getenv("ZARYA_QUICK_REPAIR") == "1"
local stable_output = not zarya.app.attended and os.getenv("ZARYA_STABLE_OUTPUT") == "1"
local lean = quick_repair and os.getenv("ZARYA_LEAN") == "1"
local early_edit = quick_repair and os.getenv("ZARYA_EARLY_EDIT") == "1"
if quick_repair then
  zarya.rule("For a focused bug fix, trace the faulty state to its source. Treat each object named in the report as part of the contract. "
    .. "Verify the object itself under the triggering condition as well as its consumers. "
    .. "Use a small regression check and run the relevant existing tests. Keep scratch files in " .. (zarya.app.scratch or "/tmp") .. ". "
    .. "When the requested behavior is covered and the checks pass, finish with a short result.")
end
local function set(words)
  local out = {}
  for word in words:gmatch("%S+") do out[word] = true end
  return out
end
local PROSE = set ".md .markdown .txt .rst .log .csv"
-- Commands that look at files or move them, but never run the code.
local PASSIVE = set [[cd ls dir cat head tail less more wc grep egrep fgrep rg find fd sed awk sort uniq cut tr tee echo printf pwd which where type
  file stat du df tree rm rmdir mkdir mv cp touch chmod ln git diff cmp date true false test [ export set unset source . sleep ps kill taskkill
  tasklist clear xxd od md5sum sha256sum basename dirname realpath exit for case esac then else fi do done]]
local LEADS = set "time env then do else if while !"
-- Changes to the code without a run of its checks. Of 70 real runs 8 came so far, all of them long builds that broke again
-- what had worked. The short tasks stay below.
local LOOSE = 20
local CHECKS = set "test tests check checks verify spec specs bench fuzz smoke validate pytest unittest ctest jest vitest testthat rspec"
local BUILDS = set "build make cmake gcc clang cl rustc javac tsc"
local INFO = set "--help -h --version -V --collect-only --co --no-run --list --dry-run"

local s = zarya.state("task", {})
local function begin(request)
  s.pushes = 0; s.retries, s.untried, s.asked = 0, {}, {}
  s.steps, s.audited, s.did = 0, false, false; s.circling = false; s.loose, s.checks = 0, false
  s.revision, s.gaps, s.reminded, s.pending, s.seen = 0, 0, nil, {}, {}
  s.test_first, s.red, s.hinted, s.reported = false, false, false, false
  s.failed_checks, s.build_failed, s.focus_hint, s.full_hint = {}, false, false, false
  s.baseline_note, s.argv_hint = false, false
  s.preservation = { revision = 0, reminders = 0 }
  local words = tostring(request or ""):lower()
  s.literal = words:find("function_calls", 1, true) or words:find("tool_call", 1, true) or words:find("xml", 1, true)
  s.markup_retry = false
  s.repaired, s.passed, s.before_edit, s.lean_hint = false, false, 0, false
end
if not s.preservation then begin() end

zarya.thoughts(MOST)
zarya.on("task", begin)
local parent = s
function zarya.share.preservation_pending()
  local p = parent.preservation
  return p.required and not p.checked
end

zarya.on("crew", function(role)
  -- A helper's commands cannot verify the parent's last change or spend its review.
  if role then
    s = { helper = true }
    begin()
  else
    local helper = s
    s = parent
    if helper ~= parent and helper.preservation.revision > 0 then
      local p = s.preservation
      p.revision, p.checked = p.revision + 1, false
      p.required = p.required or helper.preservation.required
    end
    if helper ~= parent and helper.did then
      s.did, s.passed, s.red, s.revision = true, false, false, s.revision + 1
      s.repaired = s.repaired or helper.repaired
      s.build_failed = s.build_failed or helper.build_failed
      for cmd in pairs(helper.failed_checks) do s.failed_checks[cmd] = true end
      for path in pairs(helper.untried) do s.untried[path] = true end
    end
  end
end)

--- The end of a text, not in the middle of a letter.
local function ending(text, bytes)
  if #text <= bytes then return text end
  return (text:sub(-bytes):gsub("^[\128-\191]+", ""))
end

local function base(path) return (path:match("[^/\\]+$") or path) end

--- A file that is no part of the project: tried out and thrown away.
local function aside(path)
  path = path:gsub("\\", "/"):lower()
  local home = (zarya.app.folder or ""):gsub("\\", "/"):gsub("/+$", ""):lower()
  if home ~= "" and path:sub(1, #home + 1) == home .. "/" then return false end
  if zarya.app.scratch then
    local scratch = zarya.app.scratch:gsub("/+$", ""):lower()
    if path:sub(1, #scratch + 1) == scratch .. "/" then return true end
  end
  return path:find "^/tmp/" or path:find("/appdata/local/temp/", 1, true)
end

--- Does the path or word belong to the checks of the project?
local function checks(path)
  if aside(path) then return false end
  local home = (zarya.app.folder or ""):gsub("\\", "/")
  path = path:gsub("\\", "/")
  if home ~= "" and path:sub(1, #home + 1):lower() == home:lower() .. "/" then path = path:sub(#home + 2) end
  path = path:gsub("(%l)(%u)", "%1 %2")
  for word in path:lower():gmatch "%a+" do
    if CHECKS[word] then return true end
  end
  return false
end

--- Does the command run anything? And does it run a check?
local function tries(command, argv)
  local runs, checked, built = false, false, false
  local function inspect(words)
    local i = 1
    while words[i] and (words[i]:match("^[%w_]+=") or LEADS[words[i]] or words[i] == "timeout") do
      if words[i] == "timeout" then
        i = i + 1
        while words[i] and words[i]:match("^%-") do i = i + (words[i]:match("^%-[ks]$") and 2 or 1) end
      end
      i = i + 1
    end
    local word = words[i]
    local name = word and base(word):lower():gsub("%.exe$", "")
    local info = words[i+1] == "list" or words[i+1] == "help"
    for k = i+1, #words do info = info or INFO[words[k]] end
    if not info and (word == '""' or name and (argv or name:match("^[%w_.%[%-]+$")) and not name:match("^%d") and not PASSIVE[name]) then
      runs = true
      built = built or BUILDS[name] or BUILDS[words[i+1]]
      for k = i, #words do checked = checked or checks(words[k]) end
    end
  end
  if argv then
    if type(argv) ~= "table" then return false end
    for _, word in ipairs(argv) do if type(word) ~= "string" then return false end end
    inspect(argv)
  else
    -- What stands in a heredoc or in quotes is not a command.
    command = command:gsub("<<%-?%s*(['\"]?)([%w_]+)%1(.-)\n%s*%2%f[^%w_]", "")
    command = command:gsub("'[^']*'", '""'):gsub('"[^"]*"', '""')
    for part in command:gmatch("[^&|;\n(){}]+") do
      local words = {}
      for word in part:gsub("^%s*#.*", ""):gmatch("%S+") do words[#words + 1] = word end
      inspect(words)
    end
  end
  return runs, checked, built
end

-- Inspect the real output even when a pipeline hides the exit status.
-- unittest prints a traceback for assertion failures as well as errors.
local function cases(out)
  local pass, named = false, false
  for line in out:gmatch("[^\n]+") do
    if line:match("^not ok %d+") then return "failed" end
    local title = line:match("^ok %d+ %- (.+)") or line:match("^✔ (.+)")
    if title then
      title = title:gsub("%s+%([%d.]+m?s%)$", "")
      if not title:match("%.[%w_+-]+$") and not title:match(" # skip") and not title:match(" # todo") then named = true end
    end
    local counts = line:match("^#%s+(.+)$") or line:match("^ℹ%s+(.+)$")
    if counts then
      if counts:match("^fail [1-9]") or counts:match("^cancelled [1-9]") then return "failed" end
      if counts:match("^tests 0$") or counts:match("^pass 0$") then return "empty" end
      if counts:match("^pass [1-9]") then pass = true end
    end
  end
  -- Node reports a successful file load for a file with no test cases.
  if pass then return named and "passed" or "empty" end
end

local function verdict(text, bad, direct_ok)
  local out = "\n" .. text:gsub("\27%[[%d;]*m", ""):gsub("\r", ""):lower()
  if not direct_ok and (out:find("\nerror:") or out:find("\n%s*error collecting ") or out:find(" %.%.%. error%s")
      or out:find("errors=[1-9]") or out:find("%f[%d][1-9]%d* errors?%f[%A]")) then return "error" end
  if not direct_ok and (out:find("\nfail:") or out:find("\nfailed ") or out:find("\nfailed\n") or out:find(" %.%.%. fail%s")
      or out:find("test result: failed") or out:find("%f[%d][1-9]%d* failed%f[%A]")) then return "failed" end
  if not direct_ok and out:find("traceback %(most recent call last%)") then return "error" end
  if out:find("no tests ran") or out:find("no tests collected") or out:find("collected 0 items")
      or out:find("no tests found") or out:find("ran 0 tests?%f[%A]") then return "empty" end
  if bad then return "failed" end
  for count, skipped in out:gmatch("ran (%d+) tests? in [^\n]*\n%s*ok %(skipped=(%d+)%)") do
    if tonumber(skipped) >= tonumber(count) then return "empty" end
  end
  if out:find("\n# ",1,true) or out:find("\nℹ ",1,true) or out:find("\nnot ok ",1,true) then
    local reported = cases(out)
    if reported then return reported end
  end
  if out:find("%f[%d][1-9]%d* passed%f[%A]") or out:find("ran [1-9]%d* tests? in [^\n]*\n%s*ok%f[%A]")
      or out:find("%f[%d][1-9]%d* tests? passed%f[%A]") or out:find("%f[%d][1-9]%d* checks? passed%f[%A]")
      or out:find("100%% tests passed, 0 tests failed out of [1-9]") then return "passed" end
  if out:find("%f[%d]0 passed%f[%A]") or out:find("[no test files]",1,true) and not out:find("\nok%s") then return "empty" end
  return "unknown"
end

-- Only an equivalent command or the full suite for the same runner can
-- discharge a known test failure. A successful unrelated filter proves little.
local function runner(command, failed)
  -- Keep selectors, working directory and flags intact. Normalize the
  -- common stderr merge and simple output windows only.
  local source = command:gsub("%s+2>&1%f[%D]", " "):gsub("%s+$", "")
  local before = source:match("^([^;&|\n]+)%s*|%s*tail%f[%W][%s%d%-n]*$")
  if failed then
    -- A direct rerun can resolve a truncated failure. A prefix of the
    -- output can never prove that the rest of the run passed.
    -- A presentation pipeline can also end in a separate status display.
    local first, view = source:match("^([^;&|\n]+)%s*|%s*(%a+)%f[%W]")
    if view == "head" or view == "tail" then before = first end
  end
  return (before or source):gsub("%s+$", "")
end

local function covers(previous, current)
  previous, current = runner(previous, true), runner(current, false)
  if previous == current then return true end
  if previous:find("[;&|\n]") or current:find("[;&|\n]") then return false end
  local cmd = " " .. current:gsub("%s+", " ") .. " "
  if cmd:find(" %-k") or cmd:find(" %-p ") or cmd:find(" %-%-pattern") or cmd:find("::",1,true) then return false end
  local function same_runner(name)
    local pattern = "^(.-)%f[%w]" .. name .. "%f[%W]"
    local prefix = previous:match(pattern)
    return prefix and current:match(pattern) == prefix
  end
  if same_runner("unittest") then
    return cmd:match(" unittest discover [%-qv ]*$") or cmd:match(" unittest [%-qv ]*$")
  end
  if same_runner("pytest") then
    local rest = cmd:match(" pytest (.*)")
    return rest and rest:gsub("%-[qvsx]+ ", ""):match("^%s*$")
  end
  return previous:match("^cargo test [^%-]") and cmd:match("^ cargo test %s*$")
end

-- Track the declared failure test independently of suite names, file types and
-- normal green runs. Only the latest tagged invocation may settle this check.
local function nonempty(value)
  return type(value) == "string" and value:find("%S") ~= nil
end

local function preservation(r)
  local p, a = s.preservation, r.args or {}
  local change = r.name == "write" or r.name == "edit" or r.name == "fetch" and a.path
  local assessed = (change or r.name == "bash" or r.name == "start_intent") and nonempty(a.preserve)
  local declared = assessed and a.preserve:lower():match("^%s*(.-)%s*$") ~= "none"
  local test = r.name == "bash" and nonempty(a.preservation_check)
  if declared or test then p.required = true end
  if (change and not r.bad) or (declared and r.name == "bash") then
    p.revision, p.checked = p.revision + 1, false
  end
  local probe
  if test then
    p.latest, p.checked = s.steps, false
    probe = s.steps
  end
  return probe, declared and r.name == "bash" and not test
end

-- A trailing command can hide the status of a failed test. Quoted snippets
-- and literal argv members are data. Prefer a single invocation or a script.
local function masked(command)
  local bare = command:gsub("'[^']*'", ""):gsub('"[^"]*"', ""):gsub("2>&1", ""):gsub("&&", "")
  return bare:find("[|;&\n]") ~= nil
end

local function observe(r, run, notes)
  if not run then return end
  -- Count only time spent waiting for this invocation, including job polls.
  run.waited = (run.waited or 0) + (r.seconds or 0)
  if type(r.running) == "number" then
    run.order = s.steps
    s.pending[r.running] = run
    return
  end
  if run.ignored or run.revision ~= s.revision then return end
  local p = s.preservation
  if run.probe and p.latest == run.probe and p.revision == run.data_revision then
    local status = verdict(r.text, r.bad, false)
    local skipped = status == "unknown" and r.text:lower():find("%f[%d][1-9]%d* skipped%f[%A]")
    p.checked = not r.bad and r.exit == 0 and not run.masked and not skipped and (status == "passed" or status == "unknown")
    for _, job in pairs(s.pending) do
      if job.modifying then p.checked = false end
    end
  end
  local result = verdict(r.text, r.bad, r.exit == 0 and not run.filtered)
  local suite = run.checked or result == "passed" or r.text:find("FAILED (", 1, true) ~= nil
    or (r.bad and (r.text:find("%f[%d][1-9]%d* tests? failed%f[%A]") or r.text:find("%f[%d][1-9]%d* checks? failed%f[%A]")))
  if suite then s.loose, s.checks = 0, true end
  if not s.did and not suite then return end
  if s.test_first and not s.repaired and suite then
    s.red = result == "failed" and (r.text:find("FAIL:", 1, true) or r.text:find("failures=[1-9]")
      or r.text:find("AssertionError", 1, true)) ~= nil
    if not s.hinted and (result == "error" or result == "empty" or (run.filtered and result == "unknown")) then
      s.hinted = true
      if result == "error" then
        notes[#notes+1] = "[zarya: The original run contains an unexpected error. A test aborted before its assertion. Your next step is to inspect the ERROR cases in the NEW tests before changing production code. "
          .. "Make the expected outcome explicit. Compare the returned value or actual exception type to the required outcome. An unexpected exception must give a precise assertion failure with details. "
          .. "Keep the same inputs and coverage. Never swallow an exception or relax an expectation. Rerun the new tests on the original now. Verify assertion failures with zero execution errors, then implement the fix.]"
      else
        notes[#notes+1] = "[zarya: The original run was empty or truncated. Run the new tests alone without a pipe and verify why they fail before changing the implementation.]"
      end
    end
  end
  if result == "error" or result == "failed" or result == "empty" then
    s.passed = false
    if suite then
      -- A failing reproducer must not replace the original failed selection.
      if result ~= "empty" or not next(s.failed_checks) then s.failed_checks[run.command] = true end
      if not s.focus_hint and not stable_output and (s.repaired or not s.test_first) and run.waited >= SLOW
          and r.bad and not run.filtered and result ~= "empty" and not r.text:match("^Not run:") then
        s.focus_hint = true
        notes[#notes+1] = "[zarya: This check was slow. If supported, select just the failing case or use a minimal reproducer while fixing it. "
          .. "Keep the assertions and coverage. Once fixed, rerun the original suite on the final version if allowed.]"
      end
    elseif run.built then
      s.build_failed = true
    end
  elseif suite or run.built then
    if result == "passed" then
      for cmd in pairs(s.failed_checks) do
        if covers(cmd, run.command) then s.failed_checks[cmd] = nil end
      end
      if s.focus_hint and not s.full_hint and next(s.failed_checks) then
        s.full_hint = true
        notes[#notes+1] = "[zarya: This pass leaves an earlier check unresolved. Rerun the original failed selection on the final version if allowed.]"
      end
    end
    if not run.filtered or result == "passed" then
      s.build_failed = false
      if not next(s.failed_checks) then s.untried = {} end
    end
    s.passed = s.repaired and not s.helper and result == "passed" and not next(s.failed_checks)
  elseif not s.build_failed and not next(s.failed_checks) then
    s.untried = {}
  end
end

--- The code was changed so often now, and only the agent's own eye has seen what became of it.
local function loose(path)
  if checks(path) then
    s.checks = true
    return
  end
  if aside(path) then return end
  s.loose = (s.loose or 0) + 1
  -- Not yet with a user at the screen, who may be the one that looks.
  if zarya.app.attended or s.loose % LOOSE > 0 then return end
  if s.checks then
    zarya.say(zarya.tr("{} changes to the code since the checks were run, I remind the agent of them", s.loose))
    return ("[zarya: %d changes to the code since the checks of the project were last run. Run all of them now, before the next change, and see whether something broke that had worked.]"):format(s.loose)
  end
  zarya.say(zarya.tr("{} changes to the code and no check that can be run again, I ask the agent to make one", s.loose))
  return ("[zarya: %d changes to the code by now, and no check was run that can be run again. Each further change may break what already works, and you would not see it. "):format(s.loose)
    .. "Before the next change: if the project has tests, run them. If not, make them now, as one command that lies in the project, builds it, runs what already works and compares with the right result. "
    .. "Begin small, with the examples of the task. The right result comes from the task or is worked out by hand, never copied from what the program prints. Then run that command after every change.]"
end

-- The same call with the same result, over and over: at temperature 0 the model does not get out of that by itself. One
-- of 65 real runs did it 238 times in a row until it was stopped, in the others no call came three times without a change between.
-- Here it only gets a word about it, for calls that are part of something. When that does not help the core sends "circle".
local SAME, BACK = 3, 12
local function flat(value)
  if type(value) ~= "table" then return tostring(value) end
  local parts = {}
  for k, v in pairs(value) do parts[#parts + 1] = tostring(k) .. "=" .. flat(v) end
  table.sort(parts)
  return "{" .. table.concat(parts, "\1") .. "}"
end
local function again(r)
  s.seen = s.seen or {}
  if not r.bad and (r.name == "edit" or r.name == "write" or r.name == "fetch" and r.args and r.args.path) then
    s.seen = {}
    return
  end
  if r.name == "job" then return end
  local key, times = r.name .. flat(r.args) .. "\2" .. r.text:gsub("Full output: [^%]]*", ""), 1
  for _, one in ipairs(s.seen) do
    if one == key then times = times + 1 end
  end
  s.seen[#s.seen + 1] = key
  if #s.seen > BACK then table.remove(s.seen, 1) end
  if times < SAME then return end
  if times == SAME then zarya.say(zarya.tr("The agent gets the same from the same call for the third time, I tell it so")) end
  return ("[zarya: this very call has given this very result %s times now. Once more will show nothing new. Say in one sentence what the result tells you, "
    .. "then do something else: ask another question of the program, look at another place, or take another way to the goal.]"):format(times > BACK and "more than " .. BACK or times)
end

-- A word under a result is not heard by a model that is caught: in a real run it read it 470 times and went on without a
-- thought. Said by itself, with the repeats gone from the memory, it mostly helps at once. But one run came back into the
-- same circle 20 times, each time with the same explanation. So the next word is another one, and from the third on the core
-- folds the memory before it.
zarya.on("circle", function(c)
  s.circling = true
  local steps = #c.steps == 1 and "the same step" or "the same " .. #c.steps .. " steps"
  if c.again == 1 then
    zarya.say(zarya.tr("The agent has done the same {} times over, I take the repeats out of its memory and ask it to think", c.times))
    return ("You went round in circles: %s, %d times over, %s. The repeats are gone from your memory, one copy stands above. Doing it once more is pointless.\n\n")
        :format(steps, c.times, c.same and "always with the same result" or "and what was different in the results has not brought you further")
      .. "First write in plain words: what you wanted to find out, what these results show, and three different things that could be the cause. "
      .. "Then take the likeliest one and test it with a step that you have not made yet: change something, or let the program show you a value. "
      .. "If you were only waiting for something that needs its time, wait with the job tool."
  end
  local other = "Take another road now: make the smallest input that still shows the fault and look only at that, or write the piece that you suspect anew in a simpler way, or leave it and go on with another part of the task. "
    .. "Say in one sentence which of these you take, and take it at once."
  if c.again == 2 then
    zarya.say(zarya.tr "The agent is back in the same circle, I ask it to take another road")
    return "You were told that you go round in circles, wrote down what could be the cause, and went back to " .. steps .. ". So that explanation was wrong, or it cannot be tested like this. "
      .. "Everything that these steps can show stands above.\n\n" .. other
  end
  zarya.say(zarya.tr("The agent is in the same circle for the {}. time, I fold its memory and ask it to take another road", c.again))
  return "Your memory was folded because you came back into the same circle again and again. These steps have shown all that they can, do not make them again:\n- "
    .. table.concat(c.steps, "\n- ") .. "\n\nWhat you believed about the cause was wrong. " .. other
end)

zarya.on("result", function(r)
  s.pushes, s.retries, s.steps, s.circling = 0, 0, (s.steps or 0) + 1, false
  local probe, modifying = preservation(r)
  local notes = {}
  if lean and not s.helper and not s.repaired and not s.lean_hint
      and r.name == "read" and not r.bad and #r.text >= 12000 then
    s.lean_hint = true
    notes[#notes + 1] = "[zarya: Trace the failing state change in the code above. Once the cause is clear, edit now. "
      .. "If uncertain, run one targeted probe. Keep reasoning concise. Verify the reported case and related behavior after the fix.]"
  end
  if r.bad or r.name == "job" or r.name == "subagent" then
    s.passed = false
  end
  if r.name == "edit" or r.name == "write" or r.name == "fetch" and r.args and r.args.path then
    local path = tostring(r.args and r.args.path or "")
    if not r.bad and path ~= "" and not aside(path) and not PROSE[(path:match("%.[^./\\]*$") or ""):lower()] then
      s.did, s.passed, s.revision = true, false, s.revision + 1
      s.untried[base(path)] = true
      if checks(path) then
        s.test_first, s.red = not s.repaired, false
      else
        s.repaired = true
      end
      notes[1] = loose(path)
      if s.test_first and not s.baseline_note and not s.helper then
        s.baseline_note = true
        notes[#notes+1] = "[zarya: For a regression fix, run the new test on the original implementation now if allowed. Check the failing assertion against the requirement. Keep the output summary and rerun the same test after the fix.]"
      end
    end
  elseif r.name == "bash" then
    local command = tostring(r.args and r.args.command or "")
    local argv = r.args and r.args.argv
    if zarya.app.system == "windows" and not argv and not s.argv_hint
        and (r.text:lower():find('\\"%a:[\\/][^\r\n"]-%.exe\\"') or r.bad and r.text:lower():find("cl.exe: command not found", 1, true)) then
      s.argv_hint = true
      notes[#notes+1] = '[zarya: For Windows programs call bash with argv only, one literal argument per entry. Example {"argv":["cl.exe","/nologo","source file.c","/Fe:demo.exe"]}. MSVC x64 is auto-detected. Check for partial outputs before retrying.]'
    end
    local runs, checked, built = tries(command, argv)
    local masks_exit = probe and not argv and masked(command)
    if masks_exit then
      notes[#notes+1] = "[zarya: Preservation check not counted. A pipeline or a later shell command can hide the test's exit status. "
        .. "Do not repeat this compound command or change the real data. If safe, run one standalone test on disposable data with preservation_check. "
        .. "The test must fail on any missed assertion. Otherwise report the limitation.]"
    end
    if runs or r.running then
      observe(r, { checked = checked, built = built, revision = s.revision, command = command, ignored = not runs,
        probe = probe, data_revision = s.preservation.revision, modifying = modifying,
        masked = masks_exit,
        filtered = not argv and command:find("|", 1, true) ~= nil }, notes)
    end
    if quick_repair and runs then
      if lean and checked and s.passed then
        notes[#notes + 1] = "[zarya: If the requested behavior is verified, finish briefly. Only investigate remaining gaps.]"
      end
      if early_edit and not s.helper and not s.repaired and not r.running then
        s.before_edit = (s.before_edit or 0) + 1
        if s.before_edit == 2 then
          notes[#notes + 1] = "[zarya: If the logs and source already identify the defect, make the smallest complete repair now. "
            .. "Use the next run to verify the change. If the cause is unclear, isolate the missing fact first.]"
        end
      end
    end
  elseif r.name == "job" then
    local id = tonumber((r.args or {}).id)
    -- Shell::follow moves a still-running job to the back after each poll.
    -- The default job is the most recently returned one, even for stale runs.
    if not id then
      for key, pending in pairs(s.pending) do
        if not id or pending.order > s.pending[id].order then id = key end
      end
    end
    if id and s.pending[id] then
      local run = s.pending[id]
      s.pending[id] = nil
      if run.modifying and not r.running then
        local p = s.preservation
        p.revision, p.checked = p.revision + 1, false
      end
      if (r.args or {}).action ~= "stop" then observe(r, run, notes) end
    end
  end

  local p = s.preservation
  -- A proposal may have assessed only the workspace. Reconsider the actual
  -- implementation once. This adds no turn or mandatory test for pure work.
  if not p.hinted and not r.bad and not zarya.app.drafting and (r.name == "edit" or r.name == "write") then
    p.hinted = true
    if p.required then
      notes[#notes+1] = "[zarya: Include a repeatable failure test if allowed. Interrupt the real update on disposable state after partial progress, confirm the fault, reopen and compare with the original, then retry. Set preservation_check on the bash test invocation.]"
    elseif zarya.app.attended and not s.helper then
      notes[#notes+1] = "[zarya: Reassess the implementation in use. Could it change existing persistent state, even if this project began empty? If so, declare preserve on your next change. Trace what survives interruption between the first side effect and commit. Force that failure on disposable data if allowed, verify the original state and retry. Tag the test run with preservation_check. Otherwise continue normally.]"
    end
  end
  -- A command that goes on in the background has its time in its own note.
  if not stable_output and r.name == "bash" and r.seconds >= SLOW and not r.running then
    notes[#notes + 1] = (r.seconds < 10 and "[zarya: this command took %.1f s]" or "[zarya: this command took %.0f s]"):format(r.seconds)
  end
  notes[#notes + 1] = again(r)
  if #notes > 0 then return table.concat(notes, "\n") end
end)

-- Some completions put an invocation in message.content instead of tool_calls.
-- Never parse arguments or execute that text. A whole, otherwise empty envelope
-- gets one chance to use a structured call. Quotes and examples stay literal.
local function envelope(text)
  local prefix, body = text:match("^<([%a][%w_%-]*:)function_calls>%s*(.-)%s*</%1function_calls>$")
  if prefix then
    return body:find("<"..prefix.."invoke ", 1, true) == 1 and body:find("</"..prefix.."invoke>", 1, true)
  end
  return text:match("^<tool_call>%s*<function=[%w_.%-]+>.*</function>%s*</tool_call>$")
end

zarya.on("finish", function(f)
  if f.finish == "stop" and not s.literal and not s.markup_retry and envelope(f.text) then
    s.markup_retry = true
    zarya.say(zarya.tr "A tool call arrived as text. Nothing ran. I ask the agent to retry once.")
    return "Your last reply contained only tool markup in plain text. No tool was run. If you still need the operation, send one structured tool call with the exact tool name and separate arguments. If the user wants literal markup, give it as the answer."
  end
  if f.finish == "thoughts" and (s.pushes or 0) < PUSHES then
    s.pushes = (s.pushes or 0) + 1
    -- Fewer than MOST when the context was nearly full.
    local spent = math.floor(#f.think / 3400 + .5) * 1000
    zarya.say(zarya.tr("{} tokens of thinking without a step, I ask the agent to act", spent))
    return (s.pushes == 1 and "You have been thinking for about %d tokens without doing anything" or "Again about %d tokens of thinking and nothing done"):format(spent)
      .. ", so you were stopped there. Nothing is lost, your thoughts stand below. Do not go through them again. "
      .. "Take the simplest way that you have found so far, even if it is not the best one, "
      .. "and make the next step now, with a tool call: write the first version, or a small program that tries, searches or measures what you were working out in your head. "
      .. "What it shows is worth more than another thought. If nothing has to be done, give your answer now."
      .. "\n\n<thoughts>\n" .. f.think .. "\n</thoughts>"
  end
  if f.finish == "loop" and (s.pushes or 0) < PUSHES then
    s.pushes = (s.pushes or 0) + 1
    zarya.say(zarya.tr("The agent goes round in circles («{}»), I stop it there and ask it to go on", (ending(f.looped, 40):gsub("%s+", " "))))
    return "Your last answer began to repeat itself without end, so it was stopped, and no tool call in it was run. It ended like this:\n<end>\n" .. f.looped .. "\n</end>\n"
      .. "Do not go on with that. What has to be done many times belongs into a loop or a small script and is never written out. If you were going over the same thoughts again, let a program or a trial decide. "
      .. "Take the next step now, in another way than the one that led there."
      .. (f.text == "" and f.think:find "%S" and "\n\nYour thoughts before that:\n<thoughts>\n" .. ending(f.think, 60000) .. "\n</thoughts>" or "")
  end
  local cut = f.finish == "length" or f.finish == "loop"
  if cut or f.text == "" then
    if s.retries >= RETRIES then return end
    s.retries = s.retries + 1
    -- The server of Muse shows a call only when it is complete, so circles in one are not seen while they are written.
    local unseen = f.written - (#f.think + #f.text) / 3
    if cut and unseen > 40000 then
      zarya.say(zarya.tr("A tool call of {} tokens did not come to an end, I ask the agent for another way", math.floor(unseen / 1000) * 1000))
      return ("Your last answer was a tool call that did not end within %d tokens, so it was stopped and not run. No call needs that many: most likely you wrote the same thing again and again, such as one option of a command. "):format(f.written)
        .. "Do not write that call again. Repetition belongs into a loop, a count or a small script file that you run. A really big file is written in parts, with one call for each. "
        .. "Take the next step now, in another way."
        .. (#f.think > 2000 and "\n\n[Your thinking before that call ended with: " .. ending(f.think, 12000) .. "]" or "")
    end
    if cut then
      zarya.say(zarya.tr "The answer was cut off at its limit, I ask the agent to go on")
      return ("Your last answer was cut off at the limit of %d tokens, so it is incomplete and a tool call in it was not run. Go on with the task. "):format(f.written)
        .. "Write a big file in parts: the first part with one call, then append the rest with the next ones."
        .. (#f.think > 2000 and "\n\n[Your thinking in that answer ended with: " .. ending(f.think, 12000) .. "]" or "")
    end
    zarya.say(zarya.tr "An empty answer, I ask the agent to go on")
    local lost = f.think:find("<tool_call", 1, true) or f.think:find("<function=", 1, true)
    return "Your last reply had no text and no tool call, so nothing happened."
      .. (lost and " A tool call written inside the thinking is not run." or "")
      .. " Go on from where you stopped: make the next tool call or give the final answer."
  end
  s.retries = 0
  if s.circling then
    s.circling = false
    return "Good. Now take that step, with a tool call. If the task is done, give your final answer."
  end

  local asks, notes, left = {}, {}, {}
  -- The host checks the draft and its read-back. Product checks and the
  -- goal judge resume only once the user has accepted the document.
  if zarya.app.drafting then return end
  for _, job in ipairs(f.running) do
    if not s.asked[job.id] then
      s.asked[job.id] = true
      left[#left + 1] = ("job %d (%s)"):format(job.id, job.command)
    end
  end
  if #left > 0 then
    asks[#asks + 1] = "Still running: " .. table.concat(left, ", ") .. ". Stop it with the job tool, or leave it if the user needs it, like a server or an open window, and say so in your answer."
    notes[#notes + 1] = zarya.tr "a command still runs"
  end
  local files = {}
  for name in pairs(s.untried) do files[#files + 1] = name end
  local problem = s.did and (s.build_failed or next(s.failed_checks))
  local gap = problem or #files > 0
  if gap and s.reminded ~= s.revision and s.gaps < MAX_GAPS and #f.running == 0 then
    s.reminded, s.gaps = s.revision, s.gaps + 1
    if problem then
      asks[#asks+1] = "A relevant check failed or ran no tests. Inspect that result. After repairs, rerun the original failed selection with visible status. A narrower pass covers only its own cases. "
        .. "Respect the user's limits. If this was expected, unrelated, or blocked, explain exactly what remains unverified and finish. Do not retry unchanged work."
      notes[#notes+1] = zarya.tr "a check failed or ran no tests"
    else
      table.sort(files)
      local names = table.concat(files, ", ", 1, math.min(#files, 5))
      asks[#asks+1] = names .. " changed after the last command you ran that could verify them. Run a relevant check on this version if allowed. "
        .. "If blocked or the user asked not to run it, inspect the change and report the limitation. Avoid unrelated improvements."
      notes[#notes+1] = zarya.tr("the last change has not been tried: {}", names)
    end
  end
  local p = s.preservation
  local unverified = p.required and not p.checked
  if unverified and not s.helper and #f.running == 0 and p.reminded ~= p.revision and p.reminders < MAX_GAPS then
    p.reminded, p.reminders = p.revision, p.reminders + 1
    asks[#asks+1] = "Check data preservation on this revision if allowed. Use disposable data. Force a failure partway through the real operation before commit, confirm it fired, reopen and compare the old state, then retry. "
      .. "Collect any modifying jobs first. Run one standalone test directly with bash, setting preservation_check to the fault and expected state. "
      .. "A pipeline or a sequence of shell commands cannot certify the result. If blocked or prohibited, report the unverified risk and finish. Never risk real data."
    notes[#notes+1] = zarya.tr "data preservation needs a failure test"
  end
  gap = gap or unverified
  local share = zarya.share
  if share.goal_text and share.goal_text() then
    if #asks == 0 and not unverified and not s.helper then asks[1], notes[1] = share.goal() end
  elseif not s.helper and s.steps >= WORK and s.did and not s.audited and #f.running == 0
      and not (s.passed and (quick_repair or s.red) and f.finish == "stop" and not gap)
      and (not gap or #asks > 0)
      and (not review_until or os.time() < review_until) then
    s.audited = true
    asks[#asks+1] = "Go back to what the user asked for. Do one final check against the original requirements and examples. Reuse existing evidence. "
      .. "For any unverified example, check the exact interface, argument order and expected output the user specified, within their permissions. "
      .. "Only repair concrete gaps. Preserve what works. Stop once the requirements are met or the remaining checks are blocked. "
      .. "Do not reopen scope or chase a better score without an unmet target. Summarize the checks and any limitation briefly."
    notes[#notes + 1] = zarya.tr "go through the request point by point"
  end
  if #asks == 0 then
    if unverified and not p.reported and not s.helper then
      p.reported, s.reported = true, true
      zarya.say(zarya.tr "Data preservation is unverified.")
    elseif gap and not s.reported and not s.helper then
      s.reported = true
      zarya.say(zarya.tr "Verification is incomplete. Check the last changes and test output.")
    end
    return
  end
  zarya.say(zarya.tr("I send the agent back to work: {}", table.concat(notes, ", ")))
  return "Before you finish. " .. table.concat(asks, "\n")
end)
