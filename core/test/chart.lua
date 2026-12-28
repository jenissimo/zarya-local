-- Tests of chart.lua without a screen. Run from the folder core with LuaJIT or Lua 5.4, `cargo test` runs them too.
-- With --show and a width it prints the pictures instead.
local floor, byte = math.floor, string.byte
local function chars(s)
  local i = 1
  return function()
    if i > #s then return end
    local a = byte(s, i)
    local more = a < 0x80 and 0 or a >= 0xf0 and 3 or a >= 0xe0 and 2 or 1
    local v = more == 0 and a or a % (more == 3 and 8 or more == 2 and 16 or 32)
    for k = 1, more do v = v * 64 + (byte(s, i + k) or 128) % 64 end
    i = i + more + 1
    return v
  end
end
local function utf8(v)
  if v < 0x80 then return string.char(v) end
  local out, first = "", v < 0x800 and 0xc0 or v < 0x10000 and 0xe0 or 0xf0
  for _ = 1, first == 0xc0 and 1 or first == 0xe0 and 2 or 3 do out, v = string.char(0x80 + v % 64) .. out, floor(v / 64) end
  return string.char(first + v) .. out
end

local COLORS = { text = 1, dim = 2, head = 3, code = 4, think = 5, accent = 6, rule = 7, fail = 8 }
local events, states, tool = {}, {}, nil
zarya = {
  NONE = 0xff000000, share = {}, chars = chars, app = {},
  glyphs = function(s) local out = {}; for ch in chars(s) do out[#out + 1] = ch end; return out end,
  color = function(name) return COLORS[name] end,
  mix = function(a, b) return a * 100 + b end,
  tr = function(text, ...)
    local values, i = { ... }, 0
    text = text:match "|([^|]*)$" and tostring(values[1]) ~= "1" and text:match "|([^|]*)$" or text:match "^[^|]*"
    return (text:gsub("{(%d*)}", function(place) if place == "" then i = i + 1 end; return tostring(values[(tonumber(place) or i - 1) + 1]) end))
  end,
  on = function(event, fn) events[event] = fn end,
  state = function(name, initial) states[name] = states[name] or initial; return states[name] end,
  tool = function(t) tool = t end,
}
dofile(CHART or "lua/chart.lua")
local chart = zarya.share.chart

local function has(text, part) return text:find(part, 1, true) ~= nil end
local function call(args, last)
  local ok, one, said = pcall(chart.make, args, last)
  assert(ok, "refused: " .. tostring(one))
  return one, said
end
local function refused(args, part, last)
  local ok, why = pcall(chart.make, args, last)
  assert(not ok, "it was not refused: " .. part)
  assert(not tostring(why):find "chart%.lua:%d", "an error of the code: " .. tostring(why))
  assert(has(why, part), ("expected «%s», got «%s»"):format(part, why))
  return why
end
--- The rows of a chart as text, and whether something was put outside.
local function picture(one, w, open)
  local cells, out, outside = {}, {}, false
  local c = { w = w, h = 400 }
  function c:put(x, y, ch, fg)
    if x < 0 or x >= w or y < 0 or y >= 400 or x % 1 ~= 0 or y % 1 ~= 0 then outside = true return end
    cells[y * w + x] = { ch = ch, fg = fg }
  end
  function c:cell(x, y) return cells[y * w + x] or x >= 0 and x < w and { ch = 32 } or nil end
  local rows = chart.draw(c, one, open)
  for y = 0, rows - 1 do
    local row = {}
    for x = 0, w - 1 do
      local cell = cells[y * w + x]
      if not cell or cell.ch ~= 0 then row[#row + 1] = utf8(cell and cell.ch or 32) end
    end
    out[y + 1] = table.concat(row):gsub("%s+$", "")
  end
  return out, outside, cells
end
local function shown(one, w, open) local rows = picture(one, w, open); return table.concat(rows, "\n") end

local MONTHS = '[{"month":"2024-01","tps":31.5,"build":"old"},{"month":"2024-02","tps":36,"build":"old"},{"month":"2024-03","tps":52.25,"build":"new"},{"month":"2024-04","tps":61,"build":"new"}]'
local SPLIT = "day,server,ms\n2024-05-01,a,120\n2024-05-02,a,131\n2024-05-03,a,\n2024-05-04,a,90\n2024-05-01,b,60\n2024-05-02,b,62\n2024-05-03,b,58\n2024-05-04,b,71\n"
local SIZES = "| file | size |\n|---|---:|\n| `app.rs` | 80,095 |\n| chat.rs | 33,083 |\n| ext.rs | 22,179 |\n"
local WEEK = "day;done;failed\nMon;4;1\nTue;7;0\nWed;-3;2\nThu;9;1\n"
local SHARE = '{"name":"weights","gb":21.5}\n{"name":"cache","gb":6}\n{"name":"free","gb":4.5}'
local function many(n, fn) local out = {}; for i = 1, n do out[i] = fn(i) end; return table.concat(out, "\n") end

local PICTURES = {
  { "line", { data = MONTHS, y = "tps", x = "month", title = "Speed by month", unit = "tok/s", marks = '[{"at":"2024-03","label":"new build"}]' } },
  { "line, split", { data = SPLIT, by = "server", title = "Latency", unit = "ms" } },
  { "line, two plots", { data = "t,cpu,ram\n" .. many(60, function(i) return ("2024-05-01 %02d:%02d,%.2f,%d"):format(floor(i / 4) + 6, i % 4 * 15, 40 + 30 * math.sin(i / 6), 8000 + i * 90) end), y = "cpu,ram" } },
  { "bars", { data = SIZES, title = "Largest files", unit = "B", marks = '[{"at":"chat.rs","label":"this one"}]' } },
  { "bars, below zero", { data = WEEK, y = "done, failed" } },
  { "bars, split", { data = "lang,year,share\nRust,2023,12\nRust,2024,17\nLua,2023,4\nLua,2024,3\nPython,2023,51\nPython,2024,49\n", x = "lang", y = "share", by = "year", unit = "%" } },
  { "columns", { data = WEEK, y = "done", form = "columns" } },
  { "columns, times", { data = "m,n\n" .. many(18, function(i) return ("%d-%02d,%d"):format(2023 + floor((i - 1) / 12), (i - 1) % 12 + 1, i * i * 37) end), form = "columns" } },
  { "share", { data = SHARE, form = "share", unit = "GB" } },
  { "sparks", { data = SPLIT, by = "server", form = "sparks", unit = "ms" } },
  { "log", { data = "n,time\n1,0.002\n10,0.04\n100,1.7\n1000,95\n10000,8200\n", x = "n", log = true } },
}
if arg and arg[1] == "--show" then
  for _, one in ipairs(PICTURES) do
    print("== " .. one[1] .. " ==")
    print(shown((call(one[2])), tonumber(arg[2]) or 100))
  end
  return
end

local total, failed = 0, {}
local function test(name, fn)
  events.new()
  local ok, why = pcall(fn)
  if ok then total = total + 1 else failed[#failed + 1] = name .. ": " .. tostring(why) end
end

test("every format gives the same rows", function()
  local csv = "name,value\nalpha,1\nbeta,2.5\n"
  for kind, text in pairs {
    CSV = csv, TSV = csv:gsub(",", "\t"), Markdown = "Here it is:\n\n| name | value |\n|:--|--:|\n| alpha | 1 |\n| **beta** | 2.5 |\n\nThat is all.",
    JSON = '[{"name":"alpha","value":1},{"name":"beta","value":2.5}]',
  } do
    local one, said = call { data = text }
    assert(one.form == "bars" and table.concat(one.names, " ") == "alpha beta", kind)
    assert(one.plots[1].lines[1].y[1] == 1 and one.plots[1].lines[1].y[2] == 2.5, kind)
    assert(has(said, "Read 2 rows of " .. kind .. ": name (names), value (numbers)."), said)
  end
  for _, text in ipairs { '[["name","value"],["alpha",1],["beta",2.5]]', '{"name":"alpha","value":1}\n{"name":"beta","value":2.5}', "```csv\n" .. csv .. "```", "name;value\nalpha;1\nbeta;2,5\n",
    csv .. "\n[zarya: this command took 2 s]\n", "\239\187\191" .. csv:gsub("\n", "\r\n") } do
    assert(call({ data = text }).plots[1].lines[1].y[2] == 2.5, text)
  end
end)
test("quotes in CSV", function()
  local one = call { data = 'name,value\n"a, ""b""",1\n"two\nlines",2\n' }
  assert(one.names[1] == 'a, "b"' and one.names[2] == "two lines")
  refused({ data = 'name,value\n"a,1\n' }, "A quote has no end")
end)
test("JSON with everything that can be in it", function()
  local fine = call { data = '[ {"n":"\\u0416\\ud83d\\ude80\\n\\"x\\"", "v": -1.5e2 }, {"v": null, "n": "b"} ]' }
  assert(fine.names[1] == 'Ж🚀 "x"' and fine.plots[1].lines[1].y[1] == -150, fine.names[1])
  for _, bad in ipairs { "[1,", '[{"a":1}', '[{"a":1}] x', '[{"a":01x}]', '[{"a":"\\q"}]', ("["):rep(5000) } do
    local ok, why = pcall(chart.make, { data = bad })
    assert(not ok and not tostring(why):find "chart%.lua:%d", bad:sub(1, 20) .. " " .. tostring(why))
  end
  refused({ data = '{"a":1,"b":2}' }, "single object")
  refused({ data = '[{"a":{"b":1}}]' }, "Record 1 has a list or an object inside")
  refused({ data = "[1,2,3]" }, "not of records")
end)
test("numbers", function()
  for text, value in pairs { ["1"] = 1, ["-2.5"] = -2.5, ["+3"] = 3, ["1,234,567.5"] = 1234567.5, ["12 000"] = 12000, ["1\194\160000"] = 1000, ["5e3"] = 5000, ["40%"] = 40, ["−7"] = -7, [".5"] = 0.5 } do
    assert(chart.number(text, ".") == value, text)
  end
  for _, text in ipairs { "", "-", "NaN", "inf", "-Infinity", "null", "n/a", "1e999", "—" } do assert(chart.number(text, ".") == false, text) end
  for _, text in ipairs { "abc", "1.2.3", "1,23", "12,34,567", "0x10", "1 2", "$5", "2024-01-01", "1e", "." } do assert(chart.number(text, ".") == nil, text) end
  assert(chart.number("1.234,5", ",") == 1234.5)
  -- Only what could mean something else is worth a remark.
  local _, said = call { data = SIZES }
  assert(has(said, "note: size: 80,095 is read as 80095."), said)
  for _, data in ipairs { "a;b\nx;1,5\ny;2,125\n", 'a,b\nx,"1,500"\ny,"2,000,000"\n', 'a,b\nx,"1,500"\ny,"2,000.5"\n' } do
    _, said = call { data = data }
    assert(not has(said, "note:"), said)
  end
end)
test("times", function()
  assert(chart.time "1970-01-02" == 86400 and chart.time "2024-02-29" == 1709164800 and chart.time "29.02.2024" == 1709164800)
  assert(chart.time "2024-02-29T12:30:05Z" == 1709164800 + 45005 and chart.time "2024-02-29 12:00+02:00" == 1709164800 + 36000)
  assert(chart.time "2024-02" == 1706745600 and select(2, chart.time "23:59") == true)
  for _, text in ipairs { "2023-02-29", "2024-13-01", "02/03/2024", "25:00", "May", "2024-01-01 noon", "2024" } do assert(chart.time(text) == nil, text) end
end)
test("the columns are found if there is only one way", function()
  local one = call { data = MONTHS, y = "tps", x = "month" }
  assert(one.form == "line" and one.axis == "times")
  local why = refused({ data = MONTHS }, "Which column is x?")
  assert(has(why, "Found: build (names), month (times), tps (numbers).") or has(why, "Found: month (times), tps (numbers), build (names)."), why)
  refused({ data = "a,b,c\nx,1,2\ny,3,4\n" }, 'Which columns are y? Found: a (names), b (numbers), c (numbers). Send y, for example "b".')
  refused({ data = "a,b\nx,y\nz,w\n", x = "a" }, "No column of numbers is left for y")
  refused({ data = WEEK, y = "nothing" }, "There is no column nothing. Found: day (names), done (numbers), failed (numbers).")
  refused({ data = WEEK, y = "day", x = "done" }, "day is not a column of numbers, row 1 has «Mon»")
  refused({ data = WEEK, y = "done", x = "done" }, "different columns")
  assert(#call({ data = WEEK, y = '["done","failed","done"]' }).plots == 2)
  assert(#call({ data = WEEK, y = "Done, FAILED" }).plots == 2)
end)
test("what cannot be read is refused with a way out", function()
  refused({}, "There is no earlier tool result")
  refused({ data = " \n " }, "no earlier tool result")
  refused({ data = "total 12 files" }, "No table in the data, it begins with «total 12 files»")
  refused({ data = "a,b\n" }, "a header and no rows")
  refused({ data = "a,b\n1\n" }, "Row 1 has 1 fields, the header has 2")
  refused({ data = "1,2\n3,4\n" }, "The first row has only numbers")
  refused({ data = "a,a\nx,1\n" }, "Two columns are called a")
  refused({ data = "a;b,c\nx;1,2\n" }, "both , and ;")
  refused({ data = "|a|b|\n|-|-|\n|x|1|\n\n|a|b|\n|-|-|\n|x|1|\n" }, "several tables")
  refused({ data = ("a,b\n" .. ("x,1\n"):rep(20000)) }, "the most is 64 KiB")
  refused({ data = ("c,"):rep(70) .. "d\n" }, "more than 64 columns")
  refused({ data = "a,b\nx,\ny,nan\n", x = "a", y = "b" }, "b is not a column of numbers, it has no values")
end)
test("arguments that do not go together", function()
  refused({ data = WEEK, y = "done", form = "pie" }, "There is no form pie. Send one of line, columns, bars, sparks, share.")
  refused({ data = WEEK, y = "done", combine = "median" }, "There is no combine median")
  refused({ data = WEEK, y = "done", form = "share" }, "a value below 0")
  refused({ data = SPLIT, form = "share", by = "server" }, "cannot be split")
  refused({ data = WEEK, y = "failed", log = true }, "A log scale needs values above 0, and there is 0")
  refused({ data = WEEK, y = "done", top = 0 }, "top has to be")
  refused({ data = WEEK, y = "done", marks = "Wed" }, "Send marks as JSON")
  refused({ data = SHARE, form = "share", marks = '[{"at":"cache","label":"x"}]' }, "no marks")
  refused({ data = SPLIT, y = "ms", x = "day" }, "day has 2024-05-01 more than once. Send combine (sum, mean, max or min), or by.")
end)
test("rows with the same x are put together as asked", function()
  local data = "k,v\na,1\nb,5\na,3\na,\n"
  for how, value in pairs { sum = 4, mean = 2, max = 3, min = 1 } do
    local one = call { data = data, combine = how }
    assert(one.plots[1].lines[1].y[1] == value, how)
  end
end)
test("the largest stay and the rest is counted", function()
  local one, said = call { data = "k,v\n" .. many(30, function(i) return "n" .. i .. "," .. i end) }
  assert(#one.names == 24 and one.names[1] == "n30" and one.rest[1] == 6)
  assert(has(said, "note: The 24 largest of 30 are drawn. 6 with a sum of 21 are left out."), said)
  one, said = call { data = "t,k,v\n" .. many(40, function(i) return ("2024-01-%02d,k%d,%d"):format(i % 4 + 1, i % 10, i) end), by = "k", combine = "sum" }
  assert(#one.plots[1].lines == 8 and has(said, "note: 8 of 10 lines are drawn, those with the largest sums. 2 are left out."), said)
  one, said = call { data = "k,a,b,c,d\nx,1,2,3,4\ny,1,2,3,4\n", y = "a,b,c,d" }
  assert(#one.plots == 3 and has(said, "note: 1 more column is left out, 3 plots are the most."), said)
  one = call { data = WEEK, y = "done", top = 2 }
  assert(table.concat(one.names, " ") == "Thu Tue")
  refused({ data = "t,v\n" .. many(30, function(i) return ("2024-01-%02d,1"):format(i) end), form = "columns" }, "30 columns are too many, 24 fit")
  one = call { data = SHARE, form = "share", top = 1 }
  assert(has(shown(one, 60), "2 others") and has(shown(one, 60), "67.2%"), shown(one, 60))
end)
test("a long line keeps its lowest, its highest and its last point", function()
  local one = call { data = "t,v\n" .. many(5000, function(i) return i .. "," .. (i == 777 and 900 or i == 4001 and -900 or i % 7) end), x = "t", y = "v" }
  local line, low, high = one.plots[1].lines[1], 0, 0
  for _, value in ipairs(line.y) do low, high = math.min(low, value), math.max(high, value) end
  assert(#line.x <= 1026 and low == -900 and high == 900 and line.x[#line.x] == 5000, #line.x)
end)
test("marks", function()
  local one, said = call { data = MONTHS, x = "month", y = "tps", marks = '{"at":"2024-03","label":"new build"}' }
  assert(has(shown(one, 80), "a new build (2024-03)"))
  one, said = call { data = MONTHS, x = "month", y = "tps", marks = '[{"at":"2030-01","label":"later"}]' }
  assert(not one.marks[1] and has(said, "note: The mark 2030-01 has no place in the data."))
  one, said = call { data = "k,v\n" .. many(20, function(i) return "n" .. i .. ",1" end), marks = "[" .. ('{"at":"n1","label":"x"},'):rep(13) .. '{"at":"n2","label":"x"}]' }
  assert(#one.marks == 12 and has(said, "2 marks are left out"))
end)
test("nothing from the data reaches the terminal as a command", function()
  local bad = "\27[31mred\27[0m\27]0;title\7 \27]8;;http://x\27\\link \194\155" .. "2J\226\128\174abc\226\128\139\0\8\r"
  assert(chart.clean(bad, 80) == "red link abc", chart.clean(bad, 80))
  assert(chart.clean("a\n\t b", 80) == "a b" and chart.clean(("x"):rep(99), 10) == ("x"):rep(9) .. "…" and chart.clean("日本語", 5) == "日本…")
  assert(chart.clean("\27[", 9) == "" and chart.clean("\27]", 9) == "" and chart.clean("\27", 9) == "" and chart.clean("\240\159", 9))
  local text = '[{"\\u001b[2Jname":"\\u001b]0;evil\\u0007one\\u202e","value":1},{"\\u001b[2Jname":"two","value":2}]'
  local one, said = call { data = text, unit = "\27[1mu", marks = '[{"at":"two","label":"\\u001b[7mhey"}]' }
  local rows = shown(one, 80, true) .. said .. chart.saved(one, said)
  assert(not rows:gsub("\n\1", ""):find "[%z\1-\9\11-\31\127]", "a control")
  assert(not has(rows, "\226\128\174") and has(rows, "hey") and has(rows, "one"))
  assert(not refused({ data = "\27[31mhello\27[0m" }, "No table"):find "\27")
end)
test("values that are no numbers for a scale", function()
  local _, said = call { data = "k,v\na,NaN\nb,inf\nc,\nd,1e999\ne,3\n" }
  assert(has(said, "note: 4 values of v are missing."), said)
  for _, values in ipairs { { 0, 0 }, { 5, 5 }, { -5, -5 }, { 1e-300, 2e-300 }, { 1e199, -1e199 }, { -1, 0 }, { 1e15, 1e15 + 1 }, { 0.1, 0.1 + 1e-15 } } do
    for _, form in ipairs { "line", "columns", "bars", "sparks" } do
      local one = call { data = ("k,v\na,%.17g\nb,%.17g\n"):format(values[1], values[2]), form = form }
      local rows, outside = picture(one, 60)
      assert(not outside and #rows > 2 and not has(table.concat(rows), "nan"), form .. " " .. values[1] .. "\n" .. table.concat(rows, "\n"))
    end
  end
  local one = call { data = "t,v\n2024-01-05,5\n" }
  assert(has(shown(one, 60), "●") and has(shown(one, 60), "2024-01-05"), shown(one, 60))
end)
test("nothing in 64 KiB holds up the screen", function()
  local function fill(before, what, after) return before .. what:rep(floor((65000 - #before - #after) / #what)) .. after end
  local slow = {}
  for name, data in pairs {
    rows = "t,v\n" .. many(8000, function(i) return i .. "," .. i % 97 end), names = "k,v\n" .. many(6000, function(i) return "n" .. i .. ",1" end),
    groups = "t,k,v\n" .. many(5000, function(i) return i .. ",k" .. i .. ",1" end), spaces = fill("a,b\n2024-01-01T1", " ", "x,1\n"), stars = fill("|a|b|\n|-|-|\n|", "*", "x|1|"),
    lists = fill("", "[", ""), object = fill('{"a":1', "\n", '}'), quotes = fill('a,b\n', '""', ",1\n"), brackets = fill("a,b\n[", "]", "x"), escapes = fill("a,b\n", "\27]", ",1\n"),
    digits = fill("a,b\nx,", "1", "\n"), commas = fill("a,b\nx;", "1,000", "\n"), records = "[" .. ("{\"a\":\"x\",\"b\":1},"):rep(3500) .. "{\"a\":\"y\",\"b\":2}]",
  } do
    local since = os.clock()
    local ok, one, said = pcall(chart.make, { data = data, by = name == "groups" and "k" or nil, x = (name == "rows" or name == "groups") and "t" or nil, y = name == "rows" and "v" or nil, combine = "sum" })
    if ok then picture(assert(chart.restored(chart.saved(one, said))), 160) else assert(not tostring(one):find "chart%.lua:%d", one) end
    local took = os.clock() - since
    if TIMES then print(("%-9s %5.0f ms  %s"):format(name, took * 1000, ok and "drawn" or tostring(one):sub(1, 90))) end
    if took > 1.5 then slow[#slow + 1] = name .. " " .. took end
  end
  assert(not slow[1], table.concat(slow, ", "))
end)
test("every picture fits at every width", function()
  for _, one in ipairs(PICTURES) do
    local c, said = call(one[2])
    for w = 3, 200 do
      for _, open in ipairs { false, true } do
        local rows, outside = picture(c, w, open)
        assert(not outside, one[1] .. " draws outside of " .. w)
        assert(#rows < 120 and (w >= 24 or has(rows[1], "The")), one[1] .. " at " .. w)
      end
    end
    -- The names of the lines and of the bars are there as words, not only as colors.
    for _, w in ipairs { 60, 100, 160 } do
      local text = shown(c, w)
      for _, plot in ipairs(c.plots) do for _, line in ipairs(plot.lines) do assert(has(text, line.name), one[1] .. " " .. w .. " " .. line.name) end end
      assert(not has(text, said) and has(shown(c, w, true), "Read "))
    end
  end
end)
test("lines differ by their signs, with NO_COLOR they have one color", function()
  -- Two lines that end in one place do not lend each other their signs.
  local both = shown((call { data = "t,k,v\n1,a,1\n2,a,5\n1,b,9\n2,b,5\n", x = "t", y = "v", by = "k" }), 100)
  assert(has(both, "■ ● a\n") and has(both, "  ■ b\n"), both)
  local one = call { data = SPLIT, by = "server" }
  -- Exercise both palettes even when the caller already exports NO_COLOR.
  local getenv = os.getenv
  os.getenv = function(name) return name == "NO_COLOR" and "" or getenv(name) end
  local rows, _, cells = picture(one, 100)
  os.getenv = function(name) return name == "NO_COLOR" and "1" or getenv(name) end
  local _, _, plain = picture(one, 100)
  os.getenv = getenv
  local text = table.concat(rows, "\n")
  assert(has(text, "● a") and has(text, "■ b"), text)
  local function inks(list) local out, n = {}, 0; for _, cell in pairs(list) do if cell.ch > 0x2800 and cell.ch < 0x2900 and not out[cell.fg] then out[cell.fg], n = true, n + 1 end end; return n end
  assert(inks(cells) == 2 and inks(plain) == 1, inks(cells) .. " " .. inks(plain))
end)
test("values land where they belong", function()
  local one = call { data = "k,v\na,10\nb,5\nc,0\nd,-10\n" }
  local rows = picture(one, 80)
  local function length(row) return select(2, rows[row]:gsub("█", "")) end
  assert(math.abs(length(2) - 2 * length(3)) <= 1 and length(4) == 0 and math.abs(length(5) - length(2)) <= 1, table.concat(rows, "\n"))
  one = call { data = SHARE, form = "share" }
  assert(has(shown(one, 64), "67.2%") and has(shown(one, 64), "14.1%"))
  assert(select(2, picture(one, 64)[2]:gsub("█", "")) == 43)
  rows = picture((call { data = WEEK, y = "done", form = "columns", top = 2 }), 60)
  assert(has(table.concat(rows, "\n"), "\n 0 └"), table.concat(rows, "\n"))
  -- A column ends on the line of its value, also beside columns below zero.
  for _, data in ipairs { "k,v\na,10\nb,20\n", "k,v\na,20\nb,40\nc,-20\n" } do
    rows = picture((call { data = data, form = "columns" }), 60)
    local label, hit = data:match "a,(%d+)", false
    for i, row in ipairs(rows) do hit = hit or row:find("^ *" .. label .. " │█") and row:find "▔" and rows[i - 1]:find "^ *│ " end
    assert(hit, table.concat(rows, "\n"))
  end
  -- What the axis does not tell stands above: the day, the year or the name of the numbers.
  assert(has(shown((call { data = SPLIT, by = "server" }), 100), "ms, 2024\n"))
  assert(has(shown((call { data = "t,v\n2024-05-01 10:00,1\n2024-05-01 12:00,2\n" }), 100), "v, 2024-05-01\n"))
  assert(has(shown((call { data = "t,v\n2024-05-01 10:07,1\n2024-05-01 10:09,2\n" }), 24), "10:07"))
  assert(has(shown((call { data = "n,v\n1,1\n2,2\n", x = "n" }), 100), "v by n\n"))
  -- A straight line is straight: from the lower left to the upper right.
  rows = picture((call { data = "x,y\n0,0\n10,10\n", x = "x", y = "y" }), 60)
  assert(rows[2]:find "⡠" or rows[2]:find "⠔" or rows[2]:find "⠊", rows[2])
end)
test("from the journal it comes back as it was, and nothing in it is trusted", function()
  for _, one in ipairs(PICTURES) do
    local c, said = call(one[2])
    local back = assert(chart.restored(chart.saved(c, said)), one[1])
    assert(back.said == said and shown(back, 100, true) == shown(c, 100, true), one[1])
  end
  assert(not chart.restored "just text" and not chart.restored "a\n\1{" and not chart.restored "a\n\1[]" and not chart.restored 'a\n\1{"form":"line"}')
  local evil = '\n\1{"form":"bars","axis":"names","names":["\\u001b[2Ja","b"],"plots":[{"name":7,"lines":[{"name":"x","x":[1,2,99,"z"],"y":[1,1e999,3,4]},5]},{}],"marks":[[99,"far"],[1]],"rest":[-5,"no"],"notes":[{},"\\u001bcfine"],"log":true}'
  local one = assert(chart.restored(evil))
  local rows, outside = picture(one, 60)
  assert(not outside and not table.concat(rows):find "%c", table.concat(rows, "\n"))
end)
test("the tool takes the result before it, and says short things to the model", function()
  assert(tool.name == "chart" and tool.main)
  local none = tool.run {}
  assert(none.bad and has(none.text, "no earlier tool result"))
  events.result { name = "bash", text = SIZES, bad = false }
  local done = tool.run { title = "Files" }
  assert(not done.bad and #done.text < 700 and has(done.text, "app.rs") and not has(done.text, "█") and not has(done.text, "\1"), done.text)
  events.result { name = "chart", text = done.text }
  assert(not tool.run({}).bad)
  events.result { name = "bash", text = "boom", bad = true }
  assert(has(tool.run({}).text, "The last tool result, of bash, is an error"))
  events.result { name = "read", text = "fn main() {}", bad = false }
  assert(has(tool.run({}).text, "The last tool result, of read, cannot be drawn. No table"))
  events.new()
  assert(tool.run({}).bad)
  assert(tool.paint({ w = 60, h = 20 }, "no chart") == nil)
  assert(tool.what { title = "\27[31mx" } == "x" and tool.what {} == "")
end)
if failed[1] then error(table.concat(failed, "\n"), 0) end
print(total .. " checks passed")
