-- From zarya: lua core/test/guard.lua. No commands are executed, even if a check fails.
local events, bash, ls, ran, listing, restored = {}, nil, 0, 0, {}, {}
zarya = {
  app = { attended = false, folders = "/tmp" },
  on = function(name, fn) events[name] = fn end,
  share = {}, state = function(_, t) return t end, rule = function() end,
  tool = function(t) if t.name == "bash" then bash = t.run end end,
  ls = function(a) assert(a.path == "."); ls = ls + 1; return listing end,
  bash = function(a) ran = ran + 1; return {text = a.command, view = a.timeout} end,
  facts = function() return {changed = restored} end,
  may_change = function(path) return path == "/tmp" or path:find("^/tmp/") ~= nil end,
}
dofile(arg[2] or "core/lua/tools.lua")
dofile(arg[1] or "core/lua/guard.lua")
local call = assert(events.call)

local total = 0
local function check(block, commands)
  for _, text in ipairs(commands) do
    local reason = call {name = "bash", args = {command = text}}
    assert((block and reason and reason:match("^Not run: ")) or (not block and not reason),
      ("%s: %s %q, got %s"):format(zarya.app.system, block and "refuse" or "allow", text, tostring(reason)))
    total = total + 1
  end
end

for _, mode in ipairs({"linux", "windows", "bare"}) do
  zarya.app.system = mode == "bare" and "windows" or mode
  zarya.app.walled = mode == "windows"
  zarya.app.folder = mode == "linux" and "/work" or "D:/Project Files"
  local root = '"' .. zarya.app.folder .. '"'
  check(true, {
    "find . -delete", "find -delete", "find . -type f -delete", "find . -name '*.mi' -delete",
    "rm -f *.mi *.mbc *.txt *.png *.wav", "rm -f *.mi", "rm -- *.txt", "rm -rf *",
    "rm ./*", "rm -f *.*", "sudo rm -f ././*.c", "/usr/bin/rm -- ./*.rs",
    "echo ok && rm *.md", "cd . && rm *.py", "cd " .. root .. " && rm *.lua",
    "cd tmp && rm " .. root .. "/*.mi", "rm " .. root .. "/*", 'rm "$PWD"/*.js',
    'rm "${PWD}"/*.txt', "rm *.o *.h", "rm *'.md'", "rm *.{png,mi}", "rm *{.js,.log}",
    "rm -f \\\n  *.MI", "echo '#'; rm *.md", "echo old#name; rm *.c",
    "rm -f *.[ch]", 'rm "$PWD"/./*.mi', 'rm "$PWD"//*.txt',
    "rm -f *.mbc *.o *.obj *.exe *.log *.png *.wav", "rm *.{o,mbc,png}",
    "rm -f *.mbc", "rm -f '*.mi' *.mbc", "rm *.{pyc,obj}",
    "rm -f *.ipynb", "rm *.schema.proto", "rm *.dart", "rm -- *.ex", "rm *.tmp.py",
    "find . -name '*.unfamiliar' -delete", "find . -iname '*.SQL' -delete",
    "cat <<EOF\nexample\nEOF\nrm *.mi", "cat <<'EOF' && rm *.txt\nhello\nEOF",
    "echo done # <<EOF\nrm *.mi\nEOF", "echo '<<DOC'; rm *.mi\nDOC",
    "rm -rf .", "rm -rf ./", "rm -rf " .. root, "echo ok; rm -r .git",
    "sudo rm -rf .git/", "find / -name x", "rg foo /d", "ls -R /", "du -sh /c/",
  })
  check(false, {
    "find . -name '*.o' -delete", "find tmp -delete", "find . -type f -empty -delete",
    "git clean -nd", "git status", "git reset file.c", "git clean -fd build/",
    "rm -f old.mi tmp.txt note.md", "rm -f tmp*.mi test_*.txt tmp_*.py",
    "rm -f *.pyc *.o *.rlib *.rmeta", "rm *.{o,pyc,rlib}", "rm -f temp.mbc",
    "rm -rf build ./tmp/*", "rm -f /tmp/*.mi", "rm -f ./test/tmp/*.txt",
    "cd tmp && rm *.mi", "mkdir -p sub/.git && cd sub && rm -rf .git",
    'rm "*.mi"', "rm '*.txt'", [[rm \*.mi]], [[rm './*'.lua]], "rm '*.mi' *.o",
    "printf 'rm -f *.mi\\n'", "echo 'rm *.mi; rm *.txt'", "echo ok # try: rm *.mi",
    "echo 1; # rm *.mi\nrm *.o", "ls *.rs *.py", "find . -name '*.mi'",
    "cat <<'E'\nrm -rf .\nfind / -name x\nE", 'cat <<"END-DOC"\nrm *.mi\nEND-DOC',
    "cat <<-EOF\n\trm *.txt\n\tEOF", "cat <<EOF\nEOF is a word\nrm *.mi\nEOF",
    "cat <<A <<B\nrm *.txt\nA\nrm *.mi\nB", "echo x > /dev/null 2>&1",
    "cat <<\\END\nrm *.mi\nEND", "rm -rf ./tmp/*.[ch]",
    'D=build; mkdir -p $D/x; rm -rf "$D/x"', "ls -R . | head -2", "git status 2>&1 | head -1",
  })
end
check(true, {"rm -rf ../out", 'rm -rf "$NOPE/x"', "touch ~/outside.txt", "git config --global user.name x"})
zarya.app.system, zarya.app.folder, zarya.app.walled = "macos", "/Users/test/project", false
check(true, {"touch /Users/test/outside.txt", "echo bad > /Users/test/outside.txt", "git config --global user.name y"})
check(false, {"touch /tmp/check.txt", "echo ok > /dev/null", "bash check.sh"})
zarya.app.system, zarya.app.folder = "windows", "D:/Project Files"
check(true, {'# D=build\nrm -rf "$D/x"', 'cat <<E\nD=build\nE\nrm -rf "$D/x"'})
assert(not call {name = "write", args = {command = "rm *.mi"}})
assert(ls == 0 and ran == 0)

local function dry(cmd, allowed, listed)
  local before, calls = ls, ran
  local args = {command=cmd, timeout=17}
  local refusal = call {name="bash", args=args}
  assert(before == ls and calls == ran, "call hook must not execute tools")
  local result = not refusal and bash(args)
  if allowed then
    assert(result and not result.bad and result.text == cmd and result.view == 17, refusal or cmd)
  else
    assert(refusal or result.bad, cmd)
  end
  assert(ls == before + (listed and 1 or 0) and ran == calls + (allowed and 1 or 0), cmd)
  total = total + 1
  return refusal or result.text
end

for _, mode in ipairs({"linux", "windows", "bare"}) do
  zarya.app.system = mode == "bare" and "windows" or mode
  zarya.app.walled = mode == "windows"
  zarya.app.folder = mode == "linux" and "/work" or "D:/Project Files"
  events.new()
  restored = {}
  listing = {text = "compiler.mi\nconsole.mi\nchristmas.mi\ncat.mbc\nold.c\nold.h\ntmp.txt\nfolder.c/\n.history.mi"}
  for _, cmd in ipairs({"rm -f *.o *.pyc *.rlib", "rm -f *.{o,pyc}", "rm -f old.c old.h",
      "rm -r build/*", "rm tmp/c*.mi", "cd tmp && rm c*.mi", "echo 'rm c*.mi'",
      "rm 'c*.mi'", "cat <<DOC\nrm c*.mi\nDOC", "git status", "echo ok"}) do dry(cmd, true, false) end
  local blocked = dry("rm -f ./c*.mi *.o", false, true)
  assert(blocked:find("christmas.mi, compiler.mi, console.mi", 1, true) and not blocked:find("cat.mbc", 1, true))
  assert(dry("rm old.c old.h tmp.txt", false, true):find("old.c, old.h, tmp.txt", 1, true))
  dry("rm old.c absent.h foo.txt", true, true)
  dry("rm con*.mi", true, true)
  for _, cmd in ipairs({"sed -i 's/~/=/g' *.mi", "perl -pi -e 's/x/y/g' c*.mi", "truncate -s 0 *.mi",
      "sed -Ei.bak 's/x/y/g' ./*.mi", "sed --in-place -e 's/x/y/g' -e 's/y/z/g' -- *.mi",
      "perl -i.bak -pe 's/x/y/g' *.mi", "truncate --size=0 *.mi", "rm ghost*.c; sed -i 's/x/y/' c*.mi"}) do
    local why = dry(cmd, false, true)
    assert(why:find("edit project files in place",1,true) and not why:lower():find("remove",1,true))
    assert(why:find("christmas.mi, compiler.mi, console.mi",1,true))
  end
  for _, cmd in ipairs({"sed 's/x/y/g' *.mi", "sed -n 's/-i/x/p' *.mi", "sed -e '-i' *.mi",
      "perl -pe 's/x/y/g' *.mi", "perl -e '-i' *.mi", "truncate --help *.mi",
      "sed -i 's/~/=/g' compiler.mi console.mi christmas.mi", "perl -pi -e 's/*.mi/x/' compiler.mi",
      "truncate -s 0 compiler.mi", "sed -i '*.mi' console.mi", "sed -i -e '*.mi' console.mi",
      "sed -i *.mi console.mi", "perl -pi -e *.mi console.mi", "sed -i 's/a/b/' '*.mi'",
      "sed -i 's/a/b/' tmp/*.mi", "truncate -s 0 *.o", "cd tmp && perl -pi -e 's/x/y/' *.mi",
      "echo \"sed -i 's/a/b/' *.mi\"", "cat <<END\nsed -i 's/x/y/' *.mi\nEND"}) do dry(cmd, true, false) end
  dry("sed -i 's/~/=/g' con*.mi", true, true)
  events.result {name="write",args={path="console.mi"},bad=true}
  dry("rm con*.mi", true, true)
  events.result {name="write",args={path="./console.mi"}}
  dry("sed -i 's/~/=/g' con*.mi", false, true)
  dry("sed -i 's/~/=/g' console.mi", true, false)
  events.result {name="edit",args={path=zarya.app.folder .. "/compiler.mi"}}
  events.result {name="edit",args={path="src/other.mi"}}
  local hard = dry("rm -f *.mi *.txt", false, false)
  assert(hard:find("compiler.mi, console.mi",1,true) and not hard:find("other.mi",1,true))
  dry("rm con*.mi", false, true)
  dry("rm -f compiler.mi", true, false)
  events.new()
  dry("rm con*.mi", true, true)
  restored = {"console.mi"}
  dry("rm con*.mi", false, true)
  listing = {bad=true, text="Cannot read directory"}
  dry("rm c*.mi", false, true)
  assert(dry("truncate -s 0 *.mi", false, true):find("in-place edit targets",1,true))
  listing = {text="abc.c\n\n[50.0KB limit reached]"}
  dry("rm a*.c", false, true)
  listing = {text="(empty directory)"}
  dry("rm *.o c*.mi", true, true)

  -- The same operations should get the same decisions for code, source
  -- assets, fixtures, and languages introduced after this harness shipped.
  for _, suffix in ipairs({"dart", "proto", "scala", "hs", "ex", "ipynb", "test.tsx",
      "swift", "py", "sql", "rs", "c", "go", "sh", "obj", "pdb", "mbc", "png", "unknown42"}) do
    events.new()
    restored = {}
    local a, b = "data1." .. suffix, "data2." .. suffix
    listing = {text=a .. "\n" .. b}
    dry("rm -f *." .. suffix, false, false)
    dry("rm data*." .. suffix, false, true)
    dry("sed -i 's/old/new/' *." .. suffix, false, true)
    dry("truncate -s 0 data*." .. suffix, false, true)
    dry("rm -f tmp/*." .. suffix, true, false)
    dry("rm -f " .. a, true, false)
    listing = {text=a}
    events.result {name="write",args={path=a}}
    dry("rm data*." .. suffix, false, true)
  end
  events.new()
  listing = {text="Makefile\nLICENSE\nDockerfile"}
  dry("rm Makefile LICENSE Dockerfile", false, true)
  dry("rm -f scratch", true, false)
  events.result {name="edit",args={path="Makefile"}}
  dry("rm Make*", false, true)
end
print("guard: " .. total .. " command checks passed")
