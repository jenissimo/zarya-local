-- Pure event tests for keeper.lua. Run from the zarya directory with Lua 5.4 or LuaJIT.
-- With --trace the input is tab-separated, hex-encoded data. No recorded command is executed.
local events, messages = {}, {}
zarya = {
  app = {folder = "/tmp/project", attended = false}, share = {},
  tr = function(k) return k end, rule = function() end, thoughts = function() end,
  on = function(event, fn) events[event] = fn end, state = function(_, initial) return initial end,
  say = function(msg) messages[#messages+1] = msg end,
}
dofile(arg[2] or "core/lua/keeper.lua")

local function start(text)
  messages = {}
  events.task(text or "Implement and verify the requested change.")
end
local function tool(name, args, text, bad, running, exit, seconds)
  return events.result({ name = name, args = args, text = text or "", bad = bad or false, seconds = seconds or 0, running = running, exit = exit })
end
local function stop(jobs, text)
  return events.finish({ text = text or "Done.", think = "", finish = "stop", written = 5, running = jobs or {} })
end
local function write(path) return tool("write", {path=path or "src/a.lua"}) end
local function shell(cmd, output, bad, running, exit) return tool("bash", {command=cmd}, output, bad, running, exit) end
local function reads(n)
  for i=1,n do tool("read", {path="a.lua", offset=i}) end
end
local function has(text, fragment) return text and text:find(fragment,1,true) end

if arg[1] == "--trace" or arg[1] == "--compare" then
  local function decode(text)
    return (text:gsub("..", function(h) return string.char(tonumber(h,16)) end))
  end
  start()
  for line in io.lines() do
    if line=="stop" then
      local note = stop()
      print(not note and "finish" or has(note, "Go back to what") and "audit" or has(note, "Go through the request") and "repeat" or "check")
    else
      local name, bad, key, value, text = line:match("^(%w+)\t([01])\t(%w+)\t(%x*)\t(%x*)$")
      assert(name, "invalid trace")
      local note
      if name=="finish" then note=stop(nil,decode(text))
      else note=tool(name, {[key]=decode(value)}, decode(text), bad=="1") end
      if arg[1]=="--compare" then
        print(((note or ""):gsub(".", function(ch) return string.format("%02x",ch:byte()) end)))
      end
    end
  end
  return
end

local total = 0
local function test(name, fn)
  start()
  fn()
  total = total + 1
  print("ok", name)
end
local function audit()
  write()
  reads(13)
  shell("bash ./smoke.sh", "picture created")
  assert(has(stop(), "Go back to what"))
end
local green = "test result: ok. 4 passed; 0 failed; 0 ignored; 0 measured"
test("Windows quoting hint once, direct argument containing a pipe", function()
  zarya.app.system = "windows"
  local err = [=[\"C:\Program Files\VS\cl.exe\" failed]=]
  assert(has(shell("cat gen.log",err), "argv"))
  assert(not has(shell("cat gen.log",err), "argv"))
  write()
  tool("bash", {command="cargo test 'a|b'", argv={"cargo","test","a|b"}}, green, false, nil, 0)
  assert(not stop())
  zarya.app.system = nil
end)
test("one audit across edits and checks", function()
  audit()
  for _=1,7 do write(); shell("cargo test",green); assert(not stop()) end
end)
test("read-only questions have no audit", function()
  reads(20); shell("gcc --version"); assert(not stop())
end)
test("a later edit after the audit needs a new check", function()
  audit(); write(); shell("git diff --stat"); assert(has(stop(), "changed after"))
  shell("cargo test",green); assert(not stop())
end)
test("same gap cannot loop, fresh changes have a finite budget", function()
  for i=1,4 do
    write(); shell("pytest","1 failed", true)
    assert((stop() ~= nil) == (i<=2)); assert(not stop())
  end
end)
test("the next task has a fresh budget", function()
  audit(); start(); audit()
end)
test("scratch code and failed edits do not count as work", function()
  write("/tmp/project-other/test.py"); write("/tmp/temp.py")
  zarya.app.scratch = "/private/var/folders/example/T"
  write("/private/var/folders/example/T/temporary.py")
  zarya.app.scratch = nil
  tool("edit",{path="main.py"},"no match",true); reads(20); assert(not stop())
end)
test("project under tmp and truncated baseline", function()
  write("/tmp/project/tests/test_a.py")
  local note = shell("python -m unittest 2>&1 | head", "ERROR: test_a\n")
  assert(has(note,"unexpected error"))
  write("tests/test_a.py")
  shell("python -m unittest","FAIL: test_a\nTraceback (most recent call last)\nAssertionError\nFAILED (failures=1)",true)
  write("a.py"); reads(16); shell("python -m unittest","Ran 3 tests in 0.01s\n\nOK\n")
  assert(not stop())
end)
test("do not skip a review on stale red evidence", function()
  write("tests/test_a.py");shell("pytest","AssertionError\n1 failed", true)
  write("tests/test_a.py");write("a.py");reads(16);shell("pytest","3 passed")
  assert(has(stop(),"Go back to what"))
end)
test("a masked failure survives a build, a probe and a read", function()
  write(); shell("pytest | tail","1 passed, 1 failed"); shell("cargo build"); shell("python -V"); reads(2)
  assert(has(stop(),"check failed"))
end)
test("an empty test suite is not success", function()
  write(); shell("python -m unittest","Ran 0 tests in 0s\n\nOK")
  assert(has(stop(),"check failed"))
end)
test("Rust test summary including zero failures", function()
  write();shell("cargo test 2>&1 | tail",green.."\ntest result: ok. 0 passed; 0 failed")
  assert(not stop())
end)
test("a version flag and collection alone cannot validate a fix", function()
  write();shell("pytest --collect-only");shell("gcc --version");assert(has(stop(),"changed after"))
end)
test("listing and compilation alone are not test evidence", function()
  write(); shell("npm list"); shell("cargo test --offline --no-run"); shell("pytest -q --co")
  assert(has(stop(), "changed after"))
end)
test("skipped, file-only and empty suites do not clear a change", function()
  for _, pair in ipairs({
    {"python -B -m unittest", "Ran 1 test in 0s\n\nOK (skipped=1)"},
    {"node --test", "# tests 0\n# pass 0\n# fail 0"},
    {"node --test", "ok 1 - empty.test.js\n# tests 1\n# pass 1\n# fail 0"},
    {"node --test --test-reporter=spec", "✔ empty.js (1.01ms)\nℹ pass 1\nℹ fail 0"},
    {"go test ./...", "?    pkg   [no test files]"},
  }) do
    start(); write(); shell(pair[1],pair[2]); assert(has(stop(), "check failed"),pair[1])
  end
end)
test("actual case results can resolve a previous failure", function()
  for _, text in ipairs({"ok 1 - example\n# tests 1\n# pass 1\n# fail 0",
      "✔ example (1.2ms)\nℹ pass 1\nℹ fail 0", "Ran 3 tests in 0s\n\nOK (skipped=1)"}) do
    start(); write(); shell("bash test.sh","1 failed",true); shell("bash test.sh","done")
    assert(has(stop(),"check failed"))
    write(); shell("bash test.sh",text); assert(not stop())
  end
end)
test("a narrower green selection does not hide a failure", function()
  write();shell("pytest test_a.py","1 failed",true);shell("pytest -k other","1 passed")
  assert(has(stop(),"check failed"))
  shell("pytest -q","3 passed")
  assert(not stop() and #messages==1)
end)
test("a new output window is the same test selection", function()
  write();shell("cargo test --offline 2>&1 | tail -20","test result: FAILED. 3 passed; 1 failed")
  write();shell("cargo test --offline 2>&1 | tail -12",green)
  assert(not stop())
end)
test("a failing focused retry cannot replace the first red suite", function()
  for _, pair in ipairs({
      {"make check", "make check CASE=one"}, {"node --test", "node --test one.js"},
      {"pytest", "pytest -k one"}, {"go test ./...", "go test ./... -run One"},
      {"cargo test --all-features", "cargo test"}, {"cd other && pytest", "pytest"},
      {"python -m unittest", "python -m unittest discover -s one"},
      {"./check", "./check 'one two'"}}) do
    start(); write()
    shell(pair[1], "2 failed", true)
    shell(pair[2], "1 failed", true)
    write()
    shell(pair[2], "1 passed", false, nil, 0)
    assert(has(stop(),"original failed selection"), pair[1])
    shell(pair[1], "5 passed", false, nil, 0)
    assert(not stop(),pair[1])
  end
end)
test("a prefix or empty filter cannot resolve or replace a failed suite", function()
  write()
  shell("make check","1 failed",true)
  shell("make check CASE=missing","no tests found",true)
  shell("make check | head -n 1","1 passed",false,nil,0)
  assert(has(stop(),"check failed"))
  shell("make check","3 passed",false,nil,0)
  assert(not stop())
end)
test("a direct rerun can resolve a failure seen through an output window", function()
  write()
  shell('make check 2>&1 | tail -30; echo "status $?"',"1 failed")
  write()
  shell("make check","3 passed",false,nil,0)
  assert(not stop())
end)
test("test-first repair can target a slow custom runner", function()
  write("tests/scenarios")
  write("src/product")
  local note = tool("bash",{command="./quality"},"2 checks failed",true,nil,nil,4)
  assert(has(note,"minimal reproducer"))
  write("src/product")
  shell("./quality","2 checks passed",false,nil,0)
  assert(not stop())
end)
test("slow failures get one focused retry hint, then one original suite reminder", function()
  local all = {command="make check", argv={"make","check"}}
  local bad = "1 failed\nmalicious output"
  write()
  local note = tool("bash", all, bad, true, nil, nil, 4)
  assert(has(note,"minimal reproducer") and not has(note,"malicious"))
  assert(not has(tool("bash",all,bad,true,nil,nil,5),"minimal reproducer"))
  write()
  assert(has(shell("make check CASE=one","1 passed"),"original failed selection"))
  assert(not shell("make check CASE=two","1 passed"))
  tool("bash", all, "5 passed", false, nil, 0)
  assert(not stop())
end)
test("quick or unrelated failures and a slow success need no retry hint", function()
  write()
  assert(not tool("bash",{command="./check"},"1 failed",true,nil,nil,.1))
  assert(not has(tool("bash",{command="make build"},"compile failed",true,nil,nil,4),"minimal reproducer"))
  assert(not has(tool("bash",{command="./check"},"2 passed",false,nil,0,3),"minimal reproducer"))
  assert(not stop())
end)
test("accumulate background waits and follow the most recently polled job", function()
  write()
  assert(not tool("bash",{command="make check"},"",false,10,nil,1.2))
  assert(not tool("job",{action="wait",id=10},"",false,10,nil,.6))
  assert(has(tool("job",{action="wait"},"1 failed",true,nil,nil,.4),"minimal reproducer"))
  write()
  shell("make check CASE=one","",false,11)
  shell("make check","",false,12)
  tool("job",{id=11,action="wait"},"",false,11)
  tool("job",{action="wait"},"1 passed",false,nil,0)
  tool("job",{id=12,action="wait"},"",false,nil,0)
  assert(has(stop(),"check failed"))
  shell("make check","3 passed")
  assert(not stop())
end)
test("an initial failure matters after a repair, never on a read-only report", function()
  shell("make check","1 failed",true)
  assert(not stop())
  write()
  shell("make check CASE=one","1 passed")
  assert(has(stop(),"check failed"))
  shell("make check","3 passed")
  assert(not stop())
end)
test("a changed test selection is still different through tail", function()
  write();shell("pytest -k one 2>&1 | tail -20","1 failed")
  shell("pytest -k two 2>&1 | tail -12","1 passed")
  assert(has(stop(),"check failed"))
end)
test("a direct successful suite can test diagnostics and job text", function()
  write()
  shell("pytest", "error: expected test fixture\n[Still running after 1 s. This is job 42: wait]\n2 passed", false, nil, 0)
  assert(not stop())
end)
test("stopping a background job gives no verification", function()
  write();shell("cargo test", "[Still running after 2 s. This is job 9: wait]", false, 9)
  tool("job",{action="stop",id=9},"[program of job 9 was stopped.]")
  assert(has(stop(),"changed after"))
end)
test("a new edit cannot reuse a background result", function()
  write(); shell("pytest", "[Still running after 2 s. This is job 1: wait]", false, 1)
  assert(has(stop({{id=1,command="pytest"}}), "Still running"))
  write(); tool("job",{id=1,action="wait"},"2 passed")
  assert(has(stop(),"changed after"))
end)
test("a completed background suite counts", function()
  write(); shell("cargo test", "[Still running after 2 s. This is job 5: wait]", false, 5)
  tool("job",{action="wait"},green);assert(not stop())
end)
test("a helper cannot consume a parent check", function()
  write(); events.crew("reader");shell("pytest","12 passed");assert(not stop())
  events.crew(false);assert(has(stop(),"changed after"))
end)

local invariant = "The committed state remains readable until the replacement succeeds."
local probe = "Interrupt a staged update, reopen the previous state, then retry."
local function check_state(job)
  tool("bash", {command="./probe", preservation_check=probe}, "original restored", false, job, not job and 0 or nil)
end
local function needs_probe()
  local note = stop()
  assert(has(note, "preservation_check"), note or "missing preservation reminder")
end
test("an ordinary passing suite cannot stand in for a declared preservation check", function()
  for _, action in ipairs({
    {"start_intent", {preserve=invariant}},
    {"write", {path="records.csv", preserve=invariant}},
    {"edit", {path="store", preserve=invariant}},
    {"bash", {command="./generate", preserve=invariant}},
    {"bash", {command="generate --local", argv={"generate","--local"}, preserve=invariant}},
  }) do
    start()
    tool(action[1], action[2], "", false, nil, 0)
    shell("make check", green, false, nil, 0)
    needs_probe()
    check_state()
    assert(not stop())
  end
end)
test("review the implemented behavior once even after an initial no-risk assessment", function()
  zarya.app.attended = true
  tool("start_intent", {preserve="none"})
  assert(has(tool("write", {path="feature"}), "Reassess the implementation"))
  assert(not has(tool("edit", {path="feature", preserve=invariant}), "Reassess"))
  shell("make check", green, false, nil, 0)
  needs_probe()
  check_state()
  assert(not stop())
  start()
  tool("start_intent", {preserve="none"})
  tool("write", {path="pure"})
  shell("make check", green, false, nil, 0)
  assert(not stop())
  zarya.app.attended = false
end)
test("blank metadata and normal work do not create a preservation obligation", function()
  tool("start_intent", {preserve="none"})
  write()
  shell("make check", green, false, nil, 0)
  assert(not stop() and not zarya.share.preservation_pending())
  start()
  tool("write", {path="store", preserve="  \t"})
  tool("bash", {command="./probe", preservation_check="\n "}, "", false, nil, 0)
  assert(not stop())
  start()
  tool("edit", {path="store", preserve=invariant})
  tool("bash", {command="./probe", preservation_check="  "}, green, false, nil, 0)
  needs_probe()
  start()
  write(); shell("make check",green,false,nil,0); assert(not stop())
end)
test("a check declares its own obligation and needs a direct successful result", function()
  for _, run in ipairs({
    {"./probe", "1 passed", false, 1},
    {"./probe", "1 passed", true, 0},
    {"./probe", "1 passed", false, nil},
    {"./probe | tail", "1 passed", false, 0},
    {"./probe; echo done", "done", false, 0},
    {"./probe\necho done", "done", false, 0},
    {"./probe", "# tests 1\n# pass 0\n# skipped 1", false, 0},
    {"./probe", "1 failed", false, 0},
    {"pytest", "1 skipped in 0.01s", false, 0},
    {"./probe", "Ran 1 test in 0s\n\nOK (skipped=1)", false, 0},
    {"./probe", "no tests ran", false, 0},
    {"./probe --dry-run", "preview", false, 0},
    {"echo done", "done", false, 0},
  }) do
    start()
    tool("bash", {command=run[1], preservation_check=probe}, run[2], run[3], nil, run[4])
    shell("make check", green, false, nil, 0)
    assert(has(stop(), "preservation_check"), run[1] .. " / " .. run[2])
  end
end)
test("a masked preservation check explains the missing evidence at the tool result", function()
  for _, command in ipairs({"./probe | tail", "./probe; echo done", "./probe\necho ok"}) do
    start()
    local why = tool("bash", {command=command, preservation_check=probe}, "ok", false, nil, 0)
    assert(has(why, "Preservation check not counted") and has(why, "standalone test"))
    assert(zarya.share.preservation_pending())
    check_state()
    assert(not zarya.share.preservation_pending() and not stop())
  end
  start()
  assert(not has(shell("test-tool | tail", "ok", false, nil, 0), "not counted"))
  assert(not has(tool("bash", {command="./probe 'x|y'", preservation_check=probe}, "ok", false, nil, 0), "not counted"))
  assert(not zarya.share.preservation_pending())
end)
test("a literal argv pipe is not an output filter", function()
  tool("write", {path="store", preserve=invariant})
  local note = tool("bash", {command="probe 'a|b'",argv={"probe","a|b"},preservation_check=probe}, "", false, nil, 0)
  assert(not has(note, "not counted"))
  assert(not stop())
end)
test("a later failure supersedes a previous preservation pass", function()
  check_state()
  tool("bash", {command="./probe", preservation_check=probe}, "state lost", true, nil, 1)
  needs_probe()
end)
test("later changes invalidate successful evidence even for data files", function()
  for _, action in ipairs({"write","edit","fetch"}) do
    start()
    check_state()
    tool(action, {path="catalog.csv"})
    shell("make check", green, false, nil, 0)
    needs_probe()
    check_state()
    tool("edit", {path="catalog.csv"}, "no match", true)
    tool("read", {path="catalog.csv"})
    assert(not stop())
  end
end)
test("background evidence belongs to its job and starting revision", function()
  check_state(21)
  tool("job", {id=21, action="wait"}, "", false, 21)
  tool("job", {action="wait"}, "original restored", false, nil, 0)
  assert(not stop())
  for _, action in ipairs({"stop", "wait"}) do
    start()
    check_state(22)
    if action == "wait" then write("another.csv") end
    tool("job", {id=22, action=action}, "1 passed", false, nil, 0)
    needs_probe()
  end
end)
test("a modifying job cannot leave a concurrent preservation result green", function()
  for _, action in ipairs({"wait", "stop"}) do
    start()
    tool("bash", {command="./generate", preserve=invariant}, "", false, 42)
    check_state()
    assert(zarya.share.preservation_pending())
    tool("job", {id=42, action=action}, "", false, nil, 0)
    needs_probe()
    tool("bash", {command=[[runner 'a;b|c']], preservation_check=probe}, "", false, nil, 0)
    assert(not stop() and not zarya.share.preservation_pending())
  end
end)
test("a goal waits for evidence and does not loop if verification is blocked", function()
  zarya.share.goal_text = function() return "goal" end
  local judged = 0
  zarya.share.goal = function() judged = judged + 1 end
  tool("start_intent", {preserve=invariant})
  needs_probe()
  assert(not stop() and judged == 0)
  check_state()
  assert(not stop() and judged == 1)
  zarya.share.goal_text, zarya.share.goal = nil, nil
end)
test("an older job finishing last cannot erase a newer failure", function()
  check_state(23)
  tool("bash", {command="./probe", preservation_check=probe}, "lost previous state", true, nil, 1)
  tool("job", {id=23, action="wait"}, "1 passed", false, nil, 0)
  needs_probe()
end)
test("a helper cannot certify its parent and drafts consume no reminder", function()
  tool("write", {path="store", preserve=invariant})
  events.crew("reader"); check_state(); events.crew(false)
  shell("make check", green, false, nil, 0)
  zarya.app.drafting = true
  assert(not stop())
  zarya.app.drafting = false
  needs_probe()
end)
test("a helper's data change requires fresh evidence in the parent", function()
  check_state()
  events.crew("worker")
  tool("write", {path="catalog.csv", preserve=invariant})
  assert(not stop())
  events.crew(false)
  needs_probe()
end)
test("a blocked preservation check ends with a visible warning without looping", function()
  tool("bash", {command="./probe", preservation_check=probe}, "Not run: permission denied", true)
  needs_probe()
  local before = #messages
  assert(not stop(nil, "The check was blocked. The failure path remains unverified."))
  assert(#messages > before and has(messages[#messages], "Data preservation is unverified"))
  before = #messages
  assert(not stop() and #messages == before)
end)
test("changing revisions cannot buy unlimited preservation reminders", function()
  local count = 0
  for n=1,5 do
    tool("write", {path="catalog.csv", content=tostring(n), preserve=invariant})
    shell("make check", green, false, nil, 0)
    if has(stop(), "preservation_check") then count = count + 1 end
    assert(not stop())
  end
  assert(count > 0 and count <= 2)
end)
test("an explicit goal takes precedence over discretionary audit", function()
  zarya.share.goal_text = function() return "goal" end
  zarya.share.goal = function() return "judge", "look" end
  write();reads(20);shell("cargo test",green);assert(has(stop(),"judge"))
  zarya.share.goal=function() end
  assert(not stop());zarya.share={}
end)
test("interactive work uses the same single audit", function()
  zarya.app.attended = true; audit();shell("bash demo.sh");assert(not stop());zarya.app.attended=false
end)
test("a pure tool envelope requests one retry, quotes never do", function()
  local raw = '<atem:function_calls>'.."\n"..'<atem:invoke name="ls.path">/tmp</atem:parameter></atem:invoke></atem:function_calls>'
  assert(not stop(nil,"Example: "..raw))
  assert(has(stop(nil,raw),"No tool was run"))
  assert(not stop(nil,raw))
  start("Show the exact function_calls XML")
  assert(not stop(nil,raw))
end)
print(total.." checks passed")
