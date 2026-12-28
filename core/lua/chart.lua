-- Charts in the conversation: the tool `chart` for the model, and the picture in its card.
-- It reads data that the model has already and guesses nothing: a call that can mean two things comes back with the columns
-- that were found. The model gets a few lines of text, the user the picture, which is drawn again for every width.
-- No files, no network. Names from the data are not trusted: they lose escape sequences and controls, and have a longest size.
local floor, ceil, max, min, abs, huge = math.floor, math.ceil, math.max, math.min, math.abs, math.huge
local tr, NONE, glyphs, chars = zarya.tr, zarya.NONE, zarya.glyphs, zarya.chars
local has_ffi, ffi = pcall(require, "ffi")
local function log10(v) return math.log(v) / math.log(10) end
local function round(v) return floor(v + 0.5) end
local function clamp(v, low, high) return max(low, min(high, v)) end

local BYTES, COLUMNS, NAME, NARROW = 64 * 1024, 64, 40, 24
local BARS, LINES, PLOTS, MARKS = 24, 8, 3, 12
-- Points of a line that are kept. More cannot be seen on any screen.
local POINTS = 1024
local FORMS, WAYS = { "line", "columns", "bars", "sparks", "share" }, { "sum", "mean", "max", "min" }
local IS = {}
for _, list in ipairs { FORMS, WAYS } do for _, name in ipairs(list) do IS[name] = list end end

local function refuse(text) error(text, 0) end
local HOW = 'Send data as JSON records like [{"name":"a","value":1}] or as CSV with a header row.'

-- ---------------------------------------------------------------- text from outside
local function utf8(v)
  if v < 0x80 then return string.char(v) end
  local out, first = "", v < 0x800 and 0xc0 or v < 0x10000 and 0xe0 or 0xf0
  for _ = 1, first == 0xc0 and 1 or first == 0xe0 and 2 or 3 do out, v = string.char(0x80 + v % 64) .. out, floor(v / 64) end
  return string.char(first + v) .. out
end
local WIDE = { 0x1100, 0x115f, 0x231a, 0x231b, 0x23e9, 0x23ec, 0x2e80, 0x303e, 0x3041, 0xa4cf, 0xa960, 0xa97f, 0xac00, 0xd7a3, 0xf900, 0xfaff,
  0xfe30, 0xfe6f, 0xff00, 0xff60, 0xffe0, 0xffe6, 0x1f300, 0x1f64f, 0x1f680, 0x1f6ff, 0x1f900, 0x1f9ff, 0x20000, 0x3fffd }
-- Without a column of their own: accents that stand alone, joiners, and what turns the direction of a text.
local BARE = { 0, 0x1f, 0x7f, 0x9f, 0xad, 0xad, 0x300, 0x36f, 0x483, 0x489, 0x591, 0x5bd, 0x610, 0x61c, 0x64b, 0x65f, 0x1ab0, 0x1aff, 0x1dc0, 0x1dff,
  0x200b, 0x200f, 0x2028, 0x202e, 0x2060, 0x206f, 0x20d0, 0x20ff, 0xd800, 0xdfff, 0xfe00, 0xfe0f, 0xfeff, 0xfeff, 0xfff0, 0xfffb, 0xe0000, 0x7fffffff }
local function within(list, ch)
  for i = 1, #list, 2 do
    if ch < list[i] then return false elseif ch <= list[i + 1] then return true end
  end
  return false
end
local function columns_of(ch) return ch >= 0x1100 and within(WIDE, ch) and 2 or 1 end
local function wide(text) local n = 0; for ch in chars(text) do n = n + columns_of(ch) end; return n end

local function trim(text)
  local from, to = text:find "%S", #text
  if not from then return "" end
  while text:find("^%s", to) do to = to - 1 end
  return text:sub(from, to)
end
local function cut(text, most)
  if #text <= most or wide(text) <= most then return text end
  local out, used = {}, 1
  for ch in chars(text) do
    used = used + columns_of(ch)
    if used > most then break end
    out[#out + 1] = utf8(ch)
  end
  return trim(table.concat(out)) .. "…"
end
--- One line without escape sequences and signs that cannot be seen, not wider than `most`.
local function clean(text, most)
  local list, out, i, gap, used = glyphs(tostring(text or "")), {}, 1, false, 0
  while list[i] and used <= most do
    local ch = list[i]
    i = i + 1
    if ch == 0x1b or ch == 0x9b then
      local kind = ch == 0x9b and 0x5b or list[i]
      if ch == 0x1b then i = i + 1 end
      if kind == 0x5b then
        while list[i] and (list[i] < 0x40 or list[i] > 0x7e) do i = i + 1 end
        i = i + 1
      elseif kind == 0x5d or kind == 0x50 or kind == 0x58 or kind == 0x5e or kind == 0x5f then
        while list[i] and list[i] ~= 7 and list[i] ~= 0x9c and list[i] ~= 0x1b do i = i + 1 end
        i = i + (list[i] == 0x1b and 2 or 1)
      end
    elseif ch == 32 or ch >= 9 and ch <= 13 or ch == 0xa0 or ch == 0x202f or ch == 0x3000 then
      gap = out[1] ~= nil
    elseif not within(BARE, ch) then
      if gap then out[#out + 1], gap, used = " ", false, used + 1 end
      out[#out + 1], used = utf8(ch), used + columns_of(ch)
    end
  end
  return cut(table.concat(out), most)
end

local function lines_of(text)
  local out = {}
  for line in (text .. "\n"):gmatch "([^\n]*)\n" do out[#out + 1] = (line:gsub("\r$", "")) end
  return out
end

-- ---------------------------------------------------------------- JSON
local NULL = {}
--- A value of JSON. Numbers stay the text they were. A list has `list`, a record `keys` in their order and `at` with the values.
local function json(s)
  local at, value = 1, nil
  local function fail(what) error(what .. " at byte " .. at, 0) end
  local function space() at = s:find("[^ \t\r\n]", at) or #s + 1 end
  local SIGNS = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
  local function text()
    local parts, from = {}, at + 1
    while true do
      local stop = s:find('["\\]', from)
      if not stop then fail "a text without an end" end
      parts[#parts + 1] = s:sub(from, stop - 1)
      if s:sub(stop, stop) == '"' then at = stop + 1 return table.concat(parts) end
      local sign = s:sub(stop + 1, stop + 1)
      if sign == "u" then
        local v = tonumber(s:match("^%x%x%x%x", stop + 2) or fail "a broken \\u", 16)
        local low = v >= 0xd800 and v < 0xdc00 and s:match("^\\u([dD][c-fC-F]%x%x)", stop + 6)
        if low then v = 0x10000 + (v - 0xd800) * 1024 + tonumber(low, 16) - 0xdc00 end
        parts[#parts + 1], from = utf8(v >= 0xd800 and v < 0xe000 and 0xfffd or v), stop + (low and 12 or 6)
      else
        parts[#parts + 1], from = SIGNS[sign] or fail "a broken escape", stop + 2
      end
    end
  end
  function value(depth)
    space()
    local ch = s:sub(at, at)
    if ch == '"' then return text() end
    if ch == "[" or ch == "{" then
      if depth > 16 then fail "too many levels" end
      local out, close = ch == "[" and { list = {} } or { keys = {}, at = {} }, ch == "[" and "]" or "}"
      at = at + 1
      space()
      if s:sub(at, at) == close then at = at + 1 return out end
      while true do
        if out.list then
          out.list[#out.list + 1] = value(depth + 1)
        else
          space()
          if s:sub(at, at) ~= '"' then fail "a key is missing" end
          local key = text()
          space()
          if s:sub(at, at) ~= ":" then fail "a colon is missing" end
          at = at + 1
          if out.at[key] == nil then out.keys[#out.keys + 1] = key end
          out.at[key] = value(depth + 1)
        end
        space()
        local mark = s:sub(at, at)
        at = at + 1
        if mark == close then return out end
        if mark ~= "," then at = at - 1 fail "a comma is missing" end
      end
    end
    local word = s:match("^[%w+.-]+", at) or fail "no value"
    at = at + #word
    if word == "null" then return NULL end
    if word == "true" or word == "false" or word == "NaN" or word:find "^-?Infinity$" then return word end
    if not word:find "^-?%d+%.?%d*[eE]?[+-]?%d*$" or not tonumber(word) then at = at - #word fail "an unknown word" end
    return word
  end
  local out = value(1)
  space()
  if at <= #s then fail "more after the end" end
  return out
end

local function quoted(text)
  return '"' .. text:gsub('[%c"\\]', function(ch) return ("\\u%04x"):format(ch:byte()) end) .. '"'
end
local function encoded(value)
  if type(value) == "table" then
    local out = {}
    if value[1] ~= nil or next(value) == nil then
      for i = 1, #value do out[i] = encoded(value[i]) end
      return "[" .. table.concat(out, ",") .. "]"
    end
    for key, one in pairs(value) do out[#out + 1] = quoted(key) .. ":" .. encoded(one) end
    table.sort(out)
    return "{" .. table.concat(out, ",") .. "}"
  end
  if type(value) == "number" then return ("%.14g"):format(value) end
  return type(value) == "string" and quoted(value) or tostring(value)
end

-- ---------------------------------------------------------------- reading a table: { kind, names, rows }
local function records(items)
  local function cell(value, row)
    if value == NULL or value == nil then return "" end
    if type(value) == "table" then refuse("Record " .. row .. " has a list or an object inside. Send flat records.") end
    return value
  end
  if not items[1] then refuse("The data is an empty list. " .. HOW) end
  local names, places, rows = {}, {}, {}
  if type(items[1]) == "table" and items[1].list then
    for i, item in ipairs(items) do
      if type(item) ~= "table" or not item.list then refuse("The data mixes lists with something else. " .. HOW) end
      local row = {}
      for k = 1, #item.list do row[k] = cell(item.list[k], i) end
      rows[i] = row
    end
    return { kind = "JSON", names = table.remove(rows, 1), rows = rows }
  end
  for _, item in ipairs(items) do
    if type(item) ~= "table" or not item.keys then refuse("The data is a list, but not of records. " .. HOW) end
    for _, key in ipairs(item.keys) do
      if not places[key] then names[#names + 1], places[key] = key, true end
    end
    if #names > COLUMNS then return { kind = "JSON", names = names, rows = {} } end
  end
  for i, item in ipairs(items) do
    local row = {}
    for k, name in ipairs(names) do row[k] = cell(item.at[name], i) end
    rows[i] = row
  end
  return { kind = "JSON", names = names, rows = rows }
end

--- A table of Markdown, which can stand between other text.
local function marked(all)
  local function split(line)
    line = trim(line):gsub("\\|", "\1"):gsub("^|", ""):gsub("|$", "")
    local out = {}
    for cell in (line .. "|"):gmatch "([^|]*)|" do
      cell = trim(cell:gsub("\1", "|"), nil):gsub("^[*`]+", "")
      local stop = #cell
      while cell:find("^[*`]", stop) do stop = stop - 1 end
      out[#out + 1] = cell:sub(1, stop)
    end
    return out
  end
  local found
  for i = 2, #all do
    local line = all[i]
    if line:find("|", 1, true) and line:find("-", 1, true) and not line:find "[^|:%s-]" and all[i - 1]:find("|", 1, true) then
      if found then refuse "There are several tables in the data. Send one of them." end
      found = i
    end
  end
  if not found then return end
  local rows = {}
  for i = found + 1, #all do
    if not all[i]:find("|", 1, true) then break end
    rows[#rows + 1] = split(all[i])
  end
  return { kind = "Markdown", names = split(all[found - 1]), rows = rows }
end

--- CSV and its relatives, with quotes.
local function separated(text)
  local function cells(by)
    local rows, row, at, full = {}, {}, 1, false
    local function close(cell) row[#row + 1] = cell; full = full or cell:find "%S" ~= nil end
    local function line() if full then rows[#rows + 1] = row end; row, full = {}, false end
    while true do
      local quote = text:match("^[ ]*()\"", at)
      if quote then
        local parts, from = {}, quote + 1
        while true do
          local stop = text:find('"', from, true)
          if not stop then refuse("A quote has no end in row " .. #rows + 1 .. ". Send clean CSV.") end
          parts[#parts + 1] = text:sub(from, stop - 1)
          from = stop + 1
          if text:sub(from, from) ~= '"' then break end
          parts[#parts + 1], from = '"', from + 1
        end
        close(table.concat(parts))
        at = text:find("[" .. by .. "\n]", from) or #text + 1
      else
        local stop = text:find("[" .. by .. "\n]", at) or #text + 1
        close((text:sub(at, stop - 1):gsub("\r$", "")))
        at = stop
      end
      if at > #text then line() return rows end
      if text:sub(at, at) == "\n" then line() end
      at = at + 1
    end
  end
  local function even(rows)
    for _, row in ipairs(rows) do if #row ~= #rows[1] then return false end end
    return true
  end
  local head, by = text:match "^[^\n]*", nil
  if head:find "\t" then by = "\t"
  elseif head:find "," and head:find ";" then
    local comma, half = even(cells ","), even(cells ";")
    if comma == half then refuse "The header has both , and ; in it. Send CSV with one of them." end
    by = comma and "," or ";"
  else by = head:find "," and "," or head:find ";" and ";" end
  if not by then refuse("No table in the data, it begins with «" .. clean(head, 60) .. "». " .. HOW) end
  local rows = cells(by)
  return { kind = by == "\t" and "TSV" or "CSV", names = table.remove(rows, 1), rows = rows }
end

local number
local function read(text)
  text = trim(text:gsub("^\239\187\191", ""), nil)
  if text:find "^```" and text:find "```$" then text = trim(text:match "^```[^\n]*\n(.*)```$" or "") end
  if text == "" then refuse("The data is empty. " .. HOW) end
  local function parsed(body)
    if not body:find "^[%[{]" then return end
    local ok, value = pcall(json, body)
    if ok then
      if value.list then return records(value.list) end
      refuse("The data is a single object. " .. HOW)
    end
    local items = {}
    for _, line in ipairs(lines_of(body)) do
      if line:find "%S" then
        local fine, one = pcall(json, line)
        if not fine or type(one) ~= "table" or not one.keys then return nil, value end
        items[#items + 1] = one
      end
    end
    return records(items)
  end
  local out, why = parsed(text)
  if not out then
    -- A result can end with remarks like [zarya: this command took 12 s].
    local all = lines_of(text)
    while all[1] and (not all[#all]:find "%S" or all[#all]:find "^%s*%[.*%]%s*$") do all[#all] = nil end
    if not all[1] then refuse("No table in the data. " .. HOW) end
    text = table.concat(all, "\n")
    local more
    out, more = parsed(text)
    why = more or why
    if not out and why and text:find '^%s*[%[{]%s*["%[{]' then refuse("The data looks like JSON and cannot be read: " .. clean(why, 80) .. ". " .. HOW) end
    out = out or marked(all) or separated(text)
  end
  local names, rows = out.names, out.rows
  if #names > COLUMNS then refuse("The data has more than " .. COLUMNS .. " columns. Send only those for the chart.") end
  if not rows[1] then refuse "The data has a header and no rows." end
  for i, row in ipairs(rows) do
    if #row ~= #names then refuse(("Row %d has %d fields, the header has %d. Send a clean table."):format(i, #row, #names)) end
  end
  local seen, words = {}, false
  for i, name in ipairs(names) do
    words = words or not number(name, ".")
    name = clean(name, NAME)
    if name == "" then name = "column " .. i end
    if seen[name] then refuse("Two columns are called " .. name .. ". Give them different names.") end
    names[i], seen[name] = name, true
  end
  if not words then refuse "The first row has only numbers. Send a header row with the names of the columns." end
  return out
end

-- ---------------------------------------------------------------- numbers and times
-- No number and no time has more bytes. On long texts the patterns below would take their time.
local LONG = 64
local NOTHING = {}
for word in ("  - – — null none nan na n/a inf infinity"):gmatch "%S+" do NOTHING[word] = true end
NOTHING[""] = true
--- Nil: this is no number. False: there is nothing.
function number(text, point)
  text = trim(text)
  if #text > LONG then return end
  local sign, body = text:match "^([+-]?)(.*)$"
  if NOTHING[body:lower()] then return false end
  if body:sub(1, 3) == "−" then sign, body = "-", body:sub(4) end
  body = trim(body:gsub("%%$", ""), nil):gsub("\194\160", " "):gsub("\226\128\175", " ")
  local at = body:find(point == "." and "[%.eE]" or "[,eE]") or #body + 1
  local whole, rest = body:sub(1, at - 1), body:sub(at)
  if whole:find "%D" then
    -- Groups of three, or it is something else.
    local other = point == "." and "," or "."
    local head, tail = whole:match "^(%d%d?%d?)(.*)$"
    if not head then return end
    while tail ~= "" do
      local mark, three = tail:match "^([ _',.])(%d%d%d)"
      if not mark or mark == point or (mark == "," or mark == ".") and mark ~= other then return end
      head, tail = head .. three, tail:sub(5)
    end
    whole = head
  end
  local part, power = rest:match "^[.,]?(%d*)(.*)$"
  if power ~= "" and not power:find "^[eE][+-]?%d+$" or whole == "" and part == "" then return end
  local value = tonumber((whole == "" and "0" or whole) .. "." .. (part == "" and "0" or part) .. power)
  -- Far enough from the end of the range for any sum.
  if not value or value ~= value or value > 1e200 then return false end
  return sign == "-" and value > 0 and -value or value
end

local DAY = 86400
local function days(y, m, d)
  if m <= 2 then y = y - 1 end
  local era, shifted = floor(y / 400), (m + 9) % 12
  local of = y - era * 400
  return era * 146097 + of * 365 + floor(of / 4) - floor(of / 100) + floor((153 * shifted + 2) / 5) + d - 1 - 719468
end
local function date(n)
  local z = n + 719468
  local era = floor(z / 146097)
  local day = z - era * 146097
  local of = floor((day - floor(day / 1460) + floor(day / 36524) - floor(day / 146096)) / 365)
  local rest = day - (365 * of + floor(of / 4) - floor(of / 100))
  local shifted = floor((5 * rest + 2) / 153)
  local m = shifted < 10 and shifted + 3 or shifted - 9
  return era * 400 + of + (m <= 2 and 1 or 0), m, rest - floor((153 * shifted + 2) / 5) + 1
end
local function clock(text)
  local h, m, s = text:match "^(%d%d):(%d%d)$"
  if not h then h, m, s = text:match "^(%d%d):(%d%d):(%d%d%.?%d*)$" end
  h, m, s = tonumber(h), tonumber(m), tonumber(s or 0)
  if h and h < 24 and m < 60 and s < 61 then return h * 3600 + m * 60 + s end
end
--- Seconds, and whether it is only a time of the day. If the day and the month could be mixed up, it is no date.
local function time(text)
  text = trim(text)
  if #text > LONG then return end
  local at = clock(text)
  if at then return at, true end
  local y, m, d, rest = text:match "^(%d%d%d%d)[-/](%d%d)[-/](%d%d)(.*)$"
  if not y then d, m, y, rest = text:match "^(%d%d)%.(%d%d)%.(%d%d%d%d)(.*)$" end
  if not y then
    y, m = text:match "^(%d%d%d%d)-(%d%d)$"
    d, rest = 1, ""
  end
  y, m, d = tonumber(y), tonumber(m), tonumber(d)
  if not y or m < 1 or m > 12 or d < 1 or d > (m == 12 and 31 or days(y, m + 1, 1) - days(y, m, 1)) then return end
  local midnight = days(y, m, d) * DAY
  if rest == "" then return midnight, false end
  rest = trim(rest:gsub("^[Tt]", ""):gsub("UTC$", ""):gsub("Z$", ""), nil)
  local body, sign, hours, minutes = rest:match "^(.-)%s*([+-])(%d%d):?(%d*)$"
  if minutes and minutes ~= "" and #minutes ~= 2 then return end
  at = clock(body or rest)
  if not at then return end
  local shift = body and (tonumber(hours) * 3600 + (tonumber(minutes) or 0) * 60) * (sign == "-" and -1 or 1) or 0
  return midnight + at - shift, false
end

--- A remark: in English for the model, and in the language of the user. The first value decides between one and many.
local function note(text, ...) return { text, ... } end
local function filled(one)
  local text, last = one[1], one[1]:match "|([^|]*)$"
  text = last and (tostring(one[2]) == "1" and text:match "^[^|]*" or last) or text
  local i = 0
  return (text:gsub("{(%d*)}", function(place)
    if place == "" then i = i + 1 end
    return tostring(one[(tonumber(place) or i - 1) + 2])
  end))
end

--- What is in a column: numbers, times, clock (times without a date) or names.
local function column(data, i)
  local out, any = { name = data.names[i], kind = "names", values = {} }, false
  for _, row in ipairs(data.rows) do any = any or trim(row[i]) ~= "" end
  if not any then return out end
  for _, point in ipairs { ".", "," } do
    -- "80,095" alone could be 80 and a bit, next to "1,234,567" or "1,234.5" it could not.
    local values, some, percent, comma, sure, good = {}, false, true, nil, point == ",", true
    for r, row in ipairs(data.rows) do
      local value = number(row[i], point)
      if value == nil then good = false break end
      values[r] = value
      if value then
        some = true
        percent = percent and row[i]:find "%%%s*$" ~= nil
        comma = comma or row[i]:find(",", 1, true) and { trim(row[i]), value }
        sure = sure or row[i]:find ",.*[,.]" ~= nil
      end
    end
    if good and some then
      out.kind, out.values, out.percent = "numbers", values, percent
      if comma and not sure then out.note = note("{}: {} is read as {}", out.name, clean(comma[1], 20), ("%.14g"):format(comma[2])) end
      return out
    end
  end
  local kind
  for r, row in ipairs(data.rows) do
    if trim(row[i]) == "" then
      out.values[r] = false
    else
      local at, short = time(row[i])
      local one = at and (short and "clock" or "times")
      if not one or kind and kind ~= one then out.values = {} return out end
      kind, out.values[r] = one, at
    end
  end
  out.kind = kind
  return out
end

-- ---------------------------------------------------------------- numbers for people
local SIZES = { { 1e12, "T" }, { 1e9, "B" }, { 1e6, "M" }, { 1e3, "k" } }
local function trimmed(text)
  if text:find(".", 1, true) then text = text:gsub("0+$", ""):gsub("%.$", "") end
  return text == "-0" and "0" or text
end
--- A value on its own, with three or four digits that count.
local function short(value)
  local size = abs(value)
  if size == 0 then return "0" end
  if size < 1e-4 or size >= 1e15 then return ("%.2e"):format(value) end
  local by, sign = 1, ""
  for _, one in ipairs(SIZES) do
    if size >= 9999.5 and size * 1.0005 >= one[1] then by, sign = one[1], one[2] break end
  end
  local part = size / by
  return trimmed(("%." .. (part >= 1000 and 0 or part >= 100 and 1 or part >= 1 and 2 or 4) .. "f"):format(value / by)) .. sign
end
--- A number on an axis: all of them have the same digits and the same size.
local function fine(value, step, most)
  if value == 0 then return "0" end
  local function digits(by)
    for n = 0, 9 do
      local part = step / by * 10 ^ n
      if part >= 0.5 and abs(part - round(part)) < 1e-6 then return n end
    end
  end
  local by, sign = 1, ""
  for _, one in ipairs(SIZES) do
    if most >= 1e4 and most >= one[1] and (digits(one[1]) or 9) < 3 then by, sign = one[1], one[2] break end
  end
  local n = most < 1e15 and digits(by)
  return n and ("%." .. n .. "f"):format(value / by) .. sign or ("%.2e"):format(value)
end
--- A round step for about `n` parts, and the places on it.
local function nice(low, high, n)
  local raw = max((high - low) / max(1, n), 1e-290)
  local size = 10 ^ floor(log10(raw))
  for _, step in ipairs { 1, 2, 2.5, 5, 10 } do
    if raw / size <= step * 1.0001 then return size * step end
  end
  return size * 10
end
local function steps(low, high, step)
  local out, first = {}, ceil(low / step - 1e-9)
  for i = 0, 60 do
    local value = (first + i) * step
    if value > high + step * 1e-9 then break end
    out[#out + 1] = abs(value) < step * 1e-9 and 0 or value
  end
  return out
end

--- How exact a place on an axis has to be written: a month, a day, a minute or a second.
local function grain(kind, places)
  local out = 30 * DAY
  if kind ~= "times" and kind ~= "clock" then return 0 end
  for _, at in ipairs(places) do
    if at then
      local _, _, d = date(floor(at / DAY))
      out = min(out, at % 60 ~= 0 and 1 or (at % DAY ~= 0 or kind == "clock") and 60 or d ~= 1 and DAY or 30 * DAY)
    end
  end
  return out
end
local function stamp(kind, at, exact)
  if kind ~= "times" and kind ~= "clock" then return at % 1 == 0 and abs(at) < 1e9 and ("%.0f"):format(at) or short(at) end
  local y, m, d = date(floor(at / DAY))
  local s = floor(at % DAY)
  local hours = ("%02d:%02d"):format(floor(s / 3600), floor(s / 60) % 60) .. (exact < 60 and (":%02d"):format(s % 60) or "")
  if kind == "clock" then return hours end
  if exact >= 30 * DAY then return ("%04d-%02d"):format(y, m) end
  return ("%04d-%02d-%02d"):format(y, m, d) .. (exact < DAY and " " .. hours or "")
end
--- Round times between two others: a list of { at, text }. They are not finer than the data.
local function times(low, high, n, kind, exact)
  local out = {}
  for _, step in ipairs { 1, 5, 15, 30, 60, 300, 900, 1800, 3600, 10800, 21600, 43200, DAY, 2 * DAY, 5 * DAY, 7 * DAY, 14 * DAY } do
    if (high - low) / step <= n and step >= exact then
      -- Days are counted from the first one, or the weeks would begin anywhere.
      local at = step > DAY and ceil(low / DAY) * DAY or ceil(low / step) * step
      local across = date(floor(low / DAY)) ~= date(floor(high / DAY))
      while at <= high do
        local _, m, d = date(floor(at / DAY))
        local whole = kind ~= "clock" and at % DAY == 0
        out[#out + 1] = { at, whole and (across and step >= DAY and stamp("times", at, DAY) or ("%02d-%02d"):format(m, d)) or stamp("clock", at, step) }
        at = at + step
      end
      return out
    end
  end
  local function month(at) local y, m = date(floor(at / DAY)); return y * 12 + m - 1 end
  local from, to = month(low), month(high)
  for _, step in ipairs { 1, 2, 3, 6, 12, 24, 60, 120, 240, 600, 1200, 2400, 6000, 12000, 24000, 60000, 120000 } do
    if (to - from) / step <= n then
      for i = floor(from / step) * step, to, step do
        local at = days(floor(i / 12), i % 12 + 1, 1) * DAY
        if at >= low and at <= high then out[#out + 1] = { at, step >= 12 and ("%04d"):format(floor(i / 12)) or stamp("times", at, 30 * DAY) } end
      end
      return out
    end
  end
  return out
end

-- ---------------------------------------------------------------- the call
-- A chart: { form, unit, log, axis, x, names, plots = { { name, lines = { { name, x = {}, y = {} } } } }, marks = { { at, label } },
-- rest = { count, sum }, notes, said }. A missing value is false. With names on the axis x is the number of the name.
local function amount(chart, value)
  local unit = chart.unit
  if unit == "" then return short(value) elseif unit == "%" then return short(value) .. "%" end
  if unit == "$" or unit == "€" or unit == "£" then return (value < 0 and "-" or "") .. unit .. short(abs(value)) end
  return short(value) .. " " .. unit
end
local function each(chart, fn)
  for p, plot in ipairs(chart.plots) do
    for l, line in ipairs(plot.lines) do
      for i, at in ipairs(line.x) do fn(at, line.y[i], line, p, l) end
    end
  end
end
local function place(chart, at)
  if chart.axis == "names" then return chart.names[at] or "" end
  if not chart.grain then
    local all = {}
    each(chart, function(x) all[#all + 1] = x end)
    chart.grain = grain(chart.axis, all)
  end
  return stamp(chart.axis, at, chart.grain)
end
local function weight(line)
  local sum = 0
  for _, value in ipairs(line.y) do sum = sum + abs(value or 0) end
  return sum
end
local function last_of(line)
  for i = #line.y, 1, -1 do if line.y[i] then return line.y[i] end end
end
--- Many points become the lowest and the highest one of each part, and the last one, which people look for.
local function thin(line)
  local n = #line.x
  if n <= POINTS then return end
  local x, y, size = {}, {}, ceil(n / (POINTS / 2))
  local function keep(i) if i and x[#x] ~= line.x[i] then x[#x + 1], y[#y + 1] = line.x[i], line.y[i] end end
  for from = 1, n, size do
    local low, high
    for i = from, min(n, from + size - 1) do
      local value = line.y[i]
      if value then
        if not low or value < line.y[low] then low = i end
        if not high or value > line.y[high] then high = i end
      end
    end
    if low then keep(min(low, high)) keep(max(low, high)) else keep(from) end
  end
  keep(n)
  line.x, line.y = x, y
end

local function make(a, last)
  local function text(name) local value = a[name]; value = value ~= nil and trim(tostring(value)) or ""; return value ~= "" and value or nil end
  local source, from = text "data", nil
  if not source then
    if not last or not last.text then refuse("There is no earlier tool result to draw. " .. HOW) end
    if last.bad then refuse("The last tool result, of " .. last.name .. ", is an error. " .. HOW) end
    source, from = last.text, last.name
  end
  if #source > BYTES then refuse(("The data has %d KiB, the most is %d KiB. Send fewer rows, or only the columns for the chart."):format(ceil(#source / 1024), BYTES / 1024)) end
  local ok, data = pcall(read, source)
  if not ok then refuse((from and "The last tool result, of " .. from .. ", cannot be drawn. " or "") .. tostring(data)) end
  local columns = {}
  for i = 1, #data.names do columns[i] = column(data, i) end

  local function listed()
    local out = {}
    for i, one in ipairs(columns) do
      if i > 20 then out[i] = "and " .. #columns - 20 .. " more" break end
      out[i] = one.name .. " (" .. (one.kind == "clock" and "times" or one.kind) .. ")"
    end
    return table.concat(out, ", ")
  end
  local function find(name, quiet)
    name = clean(name, NAME)
    local same, count = nil, 0
    for i, one in ipairs(columns) do
      if one.name == name then return i end
      if one.name:lower() == name:lower() then same, count = i, count + 1 end
    end
    if count == 1 then return same end
    if not quiet then refuse("There is no column " .. name .. ". Found: " .. listed() .. ".") end
  end

  -- Which columns.
  local by, x, y = text "by", text "x", {}
  by, x = by and find(by), x and find(x)
  local wanted = text "y"
  if wanted then
    local all = {}
    local good, list = pcall(json, wanted)
    if good and type(list) == "table" and list.list then
      for _, name in ipairs(list.list) do all[#all + 1] = type(name) == "string" and name or refuse "y has to be names of columns." end
    elseif find(wanted, true) then all[1] = wanted
    else for name in wanted:gmatch "[^,]+" do all[#all + 1] = name end end
    local seen = {}
    for _, name in ipairs(all) do
      local i = find(name)
      if not seen[i] then y[#y + 1], seen[i] = i, true end
    end
  end
  local function free(numbers)
    local out, taken = {}, {}
    for _, i in ipairs(y) do taken[i] = true end
    for i, one in ipairs(columns) do
      if (one.kind == "numbers") == numbers and i ~= x and i ~= by and not taken[i] then out[#out + 1] = i end
    end
    return out
  end
  if not x then
    local words, numbers = free(false), free(true)
    x = #words == 1 and words[1] or #words == 0 and #numbers == 1 and y[1] and numbers[1]
    if not x then refuse("Which column is x? Found: " .. listed() .. ". Send x, the column with the names or times" .. (y[1] and "." or ", and y.")) end
  end
  if not y[1] then
    y = free(true)
    if #y ~= 1 then
      refuse((y[1] and "Which columns are y?" or "No column of numbers is left for y.") .. " Found: " .. listed() .. "."
        .. (y[1] and ' Send y, for example "' .. columns[y[1]].name .. '".' or ""))
    end
  end
  for _, i in ipairs(y) do
    if i == x or i == by or x == by then refuse "x, y and by have to be different columns." end
    if columns[i].kind ~= "numbers" then
      local what = "it has no values"
      for r, row in ipairs(data.rows) do
        if number(row[i], ".") == nil then what = "row " .. r .. " has «" .. clean(row[i], 20) .. "»" break end
      end
      refuse(columns[i].name .. " is not a column of numbers, " .. what .. ". Found: " .. listed() .. ".")
    end
  end
  if x == by then refuse "x, y and by have to be different columns." end
  if by and y[2] then refuse("by splits one y, and there are " .. #y .. ". Send one y or leave out by.") end
  local notes = {}
  if #y > PLOTS then
    notes[1] = note("{} more column is left out, {1} plots are the most|{} more columns are left out, {1} plots are the most", #y - PLOTS, PLOTS)
    while #y > PLOTS do y[#y] = nil end
  end
  for _, i in ipairs(y) do notes[#notes + 1] = columns[i].note end
  notes[#notes + 1] = columns[x].note

  -- Which form.
  local axis = columns[x].kind
  local form, combine = (text "form" or axis == "names" and "bars" or "line"):lower(), text "combine"
  combine = combine and combine:lower()
  if IS[form] ~= FORMS then refuse("There is no form " .. clean(form, 20) .. ". Send one of " .. table.concat(FORMS, ", ") .. ".") end
  if combine and IS[combine] ~= WAYS then refuse("There is no combine " .. clean(combine, 20) .. ". Send one of " .. table.concat(WAYS, ", ") .. ".") end
  local log = a.log == true or a.log == "true"
  local marks = text "marks"
  if marks then
    local good, list = pcall(json, marks)
    marks = good and type(list) == "table" and (list.list or list.keys and { list }) or nil
    for _, one in ipairs(marks or { false }) do
      if not one or not one.at or type(one.at.at) ~= "string" or type(one.at.label) ~= "string" then refuse 'Send marks as JSON: [{"at":"a value of x","label":"text"}].' end
    end
  end
  if form == "share" or form == "sparks" then
    if log then refuse(form .. " has no log scale. Use form line, columns or bars.") end
    if marks and marks[1] then refuse(form .. " has no marks. Use form line, columns or bars.") end
  end
  if by and (form == "share" or form == "columns") then refuse(form .. " cannot be split with by. Use form bars or line.") end
  if form == "share" and y[2] then refuse "share needs one y." end
  local top = a.top ~= nil and (tonumber(a.top) or 0)
  if top and not (top >= 1) then refuse "top has to be a number from 1 on." end
  top = top and floor(min(top, 1e6))

  -- Rows with the same place are put together, but only if the call says how.
  local names, known, places, nowhere = {}, {}, {}, 0
  for r, row in ipairs(data.rows) do
    if axis == "names" then
      local name = clean(row[x], NAME)
      if name ~= "" and not known[name] then names[#names + 1], known[name] = name, #names + 1 end
      places[r] = known[name] or false
    else places[r] = columns[x].values[r] end
    if not places[r] then nowhere = nowhere + 1 end
  end
  if nowhere == #places then refuse(columns[x].name .. " is empty in every row.") end
  if nowhere > 0 then notes[#notes + 1] = note("{} row has no {1} and is left out|{} rows have no {1} and are left out", nowhere, columns[x].name) end
  local chart = { form = form, log = log, axis = axis, x = columns[x].name, names = names, plots = {}, marks = {}, rest = { 0, 0 }, notes = {} }
  for _, i in ipairs(y) do
    local plot, at, empty = { name = columns[i].name, lines = {} }, {}, 0
    for r, row in ipairs(data.rows) do
      local spot = places[r]
      if spot then
        local name = by and clean(row[by], NAME) or ""
        if by and name == "" then name = "—" end
        local line = at[name]
        if not line then line = { name = name, cells = {}, x = {}, y = {} }; at[name], plot.lines[#plot.lines + 1] = line, line end
        local cell, value = line.cells[spot], columns[i].values[r]
        if not cell then
          cell = { n = 0, sum = 0, low = huge, high = -huge, rows = 0 }
          line.cells[spot], line.x[#line.x + 1] = cell, spot
        elseif not combine then
          local where = axis == "names" and names[spot] or stamp(axis, spot, grain(axis, places))
          refuse(columns[x].name .. " has " .. where .. " more than once. Send combine (sum, mean, max or min)" .. (by and "" or ", or by") .. ". Found: " .. listed() .. ".")
        end
        if value then cell.n, cell.sum, cell.low, cell.high = cell.n + 1, cell.sum + value, min(cell.low, value), max(cell.high, value) else empty = empty + 1 end
      end
    end
    if empty > 0 then notes[#notes + 1] = note("{} value of {1} is missing|{} values of {1} are missing", empty, plot.name) end
    local lines = plot.lines
    plot.lines = {}
    for _, line in ipairs(lines) do
      table.sort(line.x)
      local any = false
      for k, spot in ipairs(line.x) do
        local cell = line.cells[spot]
        any = any or cell.n > 0
        line.y[k] = cell.n > 0 and (combine == "mean" and cell.sum / cell.n or combine == "max" and cell.high or combine == "min" and cell.low or cell.sum)
      end
      line.cells = nil
      if any then plot.lines[#plot.lines + 1] = line end
    end
    if plot.lines[1] then chart.plots[#chart.plots + 1] = plot end
  end
  local plots = chart.plots
  if not plots[1] then refuse "There are no values to draw." end
  local sum = 0
  each(chart, function(_, value)
    if not value then return end
    sum = sum + value
    if log and value <= 0 then refuse("A log scale needs values above 0, and there is " .. short(value) .. ". Leave out log.") end
    if form == "share" and value < 0 then refuse "share needs parts of a whole, and there is a value below 0. Use form bars." end
  end)
  if form == "share" and sum <= 0 then refuse "share needs a sum above 0. Use form bars." end

  -- The largest stay, the rest is counted.
  local function largest(plot, most)
    local all = #plot.lines
    if all <= most and not top then return end
    for _, line in ipairs(plot.lines) do line.weight = weight(line) end
    table.sort(plot.lines, function(one, other) return one.weight > other.weight or one.weight == other.weight and one.name < other.name end)
    for _, line in ipairs(plot.lines) do line.weight = nil end
    if all <= most then return end
    while #plot.lines > most do plot.lines[#plot.lines] = nil end
    notes[#notes + 1] = note("{1} of {2} lines are drawn, those with the largest sums. {} is left out|{1} of {2} lines are drawn, those with the largest sums. {} are left out", all - most, most, all)
  end
  if form == "line" or form == "sparks" then
    for _, plot in ipairs(plots) do largest(plot, min(top or huge, form == "line" and LINES or floor(BARS / #plots))) end
  else
    if form == "bars" and #plots[1].lines > LINES then local keep = top; top = nil; largest(plots[1], LINES); top = keep end
    local sizes, at = {}, {}
    each(chart, function(spot, value, _, p)
      if not at[spot] then at[spot] = { spot, 0 }; sizes[#sizes + 1] = at[spot] end
      if p == 1 then at[spot][2] = at[spot][2] + abs(value or 0) end
    end)
    local all, most = #sizes, min(top or huge, form == "share" and LINES or form == "bars" and max(1, floor(BARS / #plots[1].lines)) or BARS)
    if form == "columns" and axis ~= "names" and all > BARS and not top then
      refuse(all .. " columns are too many, " .. BARS .. " fit. Use form line, or send fewer rows.")
    end
    local ranked = all > most or top or form == "share"
    table.sort(sizes, function(one, other) return ranked and one[2] > other[2] or (not ranked or one[2] == other[2]) and one[1] < other[1] end)
    local rest = 0
    while #sizes > most do rest = rest + sizes[#sizes][2]; sizes[#sizes] = nil end
    if all > most then
      chart.rest = { all - most, rest }
      notes[#notes + 1] = note("The {1} largest of {2} are drawn. {} with a sum of {3} is left out|The {1} largest of {2} are drawn. {} with a sum of {3} are left out", all - most, most, all, short(rest))
    end
    -- From here on every bar has a name.
    local spots, labels, order = {}, {}, {}
    for i, one in ipairs(sizes) do spots[i], order[one[1]] = one[1], i end
    local exact = grain(axis, spots)
    for i, spot in ipairs(spots) do labels[i] = axis == "names" and names[spot] or stamp(axis, spot, exact) end
    for _, plot in ipairs(plots) do
      for _, line in ipairs(plot.lines) do
        local values, lx, ly = {}, {}, {}
        for i, spot in ipairs(line.x) do if order[spot] then values[order[spot]] = line.y[i] end end
        for i = 1, #labels do if values[i] ~= nil then lx[#lx + 1], ly[#ly + 1] = i, values[i] end end
        line.x, line.y = lx, ly
      end
    end
    chart.names, chart.axis, chart.exact = labels, "names", exact
  end

  -- Marks, by the same names and times.
  if marks and #marks > MARKS then notes[#notes + 1] = note("{} mark is left out, {1} are the most|{} marks are left out, {1} are the most", #marks - MARKS, MARKS) end
  for i = 1, min(MARKS, marks and #marks or 0) do
    local spot, label, at = clean(marks[i].at.at, NAME), clean(marks[i].at.label, NAME), nil
    local value, short_time = nil, nil
    if axis == "numbers" then value = number(spot, ".") or nil
    elseif axis ~= "names" then
      value, short_time = time(spot)
      if value and short_time ~= (axis == "clock") then value = nil end
    end
    if chart.axis == "names" then
      local name = value and chart.exact and stamp(axis, value, chart.exact) or spot
      for k, one in ipairs(chart.names) do if one:lower() == name:lower() then at = k break end end
    elseif value then
      local low, high = huge, -huge
      each(chart, function(one) low, high = min(low, one), max(high, one) end)
      at = value >= low and value <= high and value or nil
    end
    if at then chart.marks[#chart.marks + 1] = { at, label } else notes[#notes + 1] = note("The mark {} has no place in the data", spot) end
  end
  chart.exact = nil

  local percent = true
  for _, i in ipairs(y) do percent = percent and columns[i].percent end
  chart.unit = clean(text "unit" or percent and "%" or "", 8)
  for _, plot in ipairs(plots) do for _, line in ipairs(plot.lines) do thin(line) end end

  -- What the model gets.
  local said, titles = { ("Read %d rows of %s: %s."):format(#data.rows, data.kind, listed()) }, {}
  for i, one in ipairs(y) do titles[i] = columns[one].name end
  said[2] = "Drew " .. form .. ": " .. table.concat(titles, ", ") .. " by " .. columns[x].name .. (by and ", split by " .. columns[by].name or "") .. "."
  for _, plot in ipairs(plots) do
    for l, line in ipairs(plot.lines) do
      if l > LINES then break end
      local low, high
      for i, value in ipairs(line.y) do
        if value then
          if not low or value < line.y[low] then low = i end
          if not high or value > line.y[high] then high = i end
        end
      end
      if low then
        said[#said + 1] = ("%s: min %s at %s, max %s at %s"):format(line.name ~= "" and line.name or plot.name, amount(chart, line.y[low]), place(chart, line.x[low]), amount(chart, line.y[high]), place(chart, line.x[high]))
          .. (chart.axis ~= "names" and ", last " .. amount(chart, last_of(line)) or "")
      end
    end
  end
  for i, one in ipairs(notes) do
    said[#said + 1] = "note: " .. filled(one) .. "."
    chart.notes[i] = tr(one[1], select(2, (table.unpack or unpack)(one)))
  end
  said[#said + 1] = "The user sees the chart, so do not repeat its values."
  chart.said = table.concat(said, "\n")
  return chart, chart.said
end

-- ---------------------------------------------------------------- in the journal
local SIGN = "\n\1"
local function saved(chart, said)
  local plots = {}
  for p, plot in ipairs(chart.plots) do
    local lines = {}
    for l, line in ipairs(plot.lines) do
      local values = {}
      -- Six digits are more than the finest dot.
      for i, value in ipairs(line.y) do values[i] = value and tonumber(("%.6g"):format(value)) end
      lines[l] = { name = line.name, x = line.x, y = values }
    end
    plots[p] = { name = plot.name, lines = lines }
  end
  return said .. SIGN .. encoded { form = chart.form, unit = chart.unit, log = chart.log, axis = chart.axis, x = chart.x, names = chart.names, plots = plots,
    marks = chart.marks, rest = chart.rest, notes = chart.notes }
end
--- The chart in the text of a card. It comes from a file, so nothing in it is trusted. Nil if it is none.
local function restored(text)
  local at = text:find(SIGN, 1, true)
  local ok, all = pcall(json, at and text:sub(at + #SIGN) or "")
  if not ok or type(all) ~= "table" or not all.at then return end
  all = all.at
  local function list(value, most)
    local out = {}
    for i, one in ipairs(type(value) == "table" and value.list or {}) do if i > most then break end; out[i] = one end
    return out
  end
  local function word(value, most) return type(value) == "string" and clean(value, most) or "" end
  local function real(value)
    value = type(value) == "string" and tonumber(value)
    return value and value == value and abs(value) < 1e250 and value or false
  end
  local chart = { form = all.form, axis = all.axis, x = word(all.x, NAME), unit = word(all.unit, 8), log = all.log == "true", names = {}, plots = {}, marks = {}, notes = {},
    said = text:sub(1, at - 1) }
  if type(chart.form) ~= "string" or IS[chart.form] ~= FORMS or not ({ names = 1, numbers = 1, times = 1, clock = 1 })[chart.axis] then return end
  local curve = chart.form == "line" or chart.form == "sparks"
  for i, name in ipairs(list(all.names, curve and BYTES or BARS)) do chart.names[i] = word(name, NAME) end
  if not curve and chart.axis ~= "names" then return end
  local function fits(spot) return spot and (chart.axis ~= "names" or chart.names[spot]) and spot end
  for _, plot in ipairs(list(all.plots, PLOTS)) do
    local lines = {}
    for _, line in ipairs(list(plot.at and plot.at.lines, chart.form == "sparks" and BARS or LINES)) do
      local one, any = { name = word(line.at and line.at.name, NAME), x = {}, y = {} }, false
      local xs, ys = list(line.at and line.at.x, POINTS * 2), list(line.at and line.at.y, POINTS * 2)
      for i = 1, #xs do
        local spot, value = fits(real(xs[i])), real(ys[i])
        if spot then one.x[#one.x + 1], one.y[#one.y + 1], any = spot, value, any or value ~= false end
        if value and value <= 0 then chart.log = false end
      end
      if any then lines[#lines + 1] = one end
    end
    if lines[1] then chart.plots[#chart.plots + 1] = { name = word(plot.at.name, NAME), lines = lines } end
  end
  if not chart.plots[1] then return end
  for _, mark in ipairs(list(all.marks, MARKS)) do
    local pair = list(mark, 2)
    local spot = fits(real(pair[1]))
    if spot then chart.marks[#chart.marks + 1] = { spot, word(pair[2], NAME) } end
  end
  local rest = list(all.rest, 2)
  chart.rest = { max(0, floor(min(real(rest[1]) or 0, 1e6))), max(0, real(rest[2]) or 0) }
  for i, one in ipairs(list(all.notes, 16)) do chart.notes[i] = word(one, 300) end
  return chart
end

-- ---------------------------------------------------------------- drawing
-- Every line of a plot has a sign of its own, so that nobody needs the colors.
local DOTS, FILLS, UP, RIGHT = glyphs "●■▲◆○□△◇", glyphs "█▓▒░", glyphs "▁▂▃▄▅▆▇█", glyphs "▏▎▍▌▋▊▉█"
local FULL, BIT = 0x2588, { [0] = 1, 8, 2, 16, 4, 32, 64, 128 }
local color, ink = {}, {}
--- Takes the colors of the theme. With NO_COLOR all lines have the same one.
local function dress()
  for _, name in ipairs { "text", "dim", "head", "code", "think", "accent", "rule" } do color[name] = zarya.color(name) or NONE end
  local function mix(a, b) return a < NONE and b < NONE and zarya.mix(a, b, 0.5) or a end
  ink = { color.accent, color.code, color.head, mix(color.think, color.text), color.text, mix(color.code, color.head), mix(color.accent, color.head), mix(color.code, color.think) }
  if (os.getenv "NO_COLOR" or "") ~= "" then for i = 1, LINES do ink[i] = color.text end end
end
local function write(c, x, y, text, fg, bold)
  for ch in chars(text) do
    c:put(x, y, ch, fg, bold)
    local w = columns_of(ch)
    if w == 2 then c:put(x + 1, y, 0, fg, bold) end
    x = x + w
  end
  return x
end
--- Words in as many rows as they need. Returns the row after them.
local function wrap(c, y, text, fg, bold, indent)
  local x = 0
  for word in text:gmatch "%S+" do
    word = cut(word, c.w - (indent or 0))
    local w = wide(word)
    if x > 0 and x + 1 + w > c.w then x, y = indent or 0, y + 1 elseif x > 0 then x = x + 1 end
    x = write(c, x, y, word, fg, bold)
  end
  return x > 0 and y + 1 or y
end
--- Things side by side, each a list of { text, color, bold }, in as many rows as they need.
local function flow(c, y, items)
  local x = 0
  for _, item in ipairs(items) do
    local w = 0
    for _, part in ipairs(item) do w = w + wide(part[1]) end
    if x > 0 and x + 3 + w > c.w then x, y = 0, y + 1 elseif x > 0 then x = x + 3 end
    for _, part in ipairs(item) do x = write(c, x, y, cut(part[1], max(1, c.w - x)), part[2], part[3]) end
  end
  return items[1] and y + 1 or y
end
local function legend(c, y, plot)
  local items = {}
  for i, line in ipairs(plot.lines) do items[i] = { { utf8(DOTS[i]) .. " ", ink[i] }, { line.name, color.text } } end
  return flow(c, y, items)
end
local function caption(c, y, chart, plot, more)
  local text = chart.axis == "numbers" and chart.x ~= "" and tr("{0} by {1}", plot.name, chart.x) or plot.name
  if chart.unit ~= "" and chart.unit:lower() ~= plot.name:lower() then text = text .. ", " .. chart.unit end
  if chart.log then text = text .. ", " .. tr "log scale" end
  write(c, 0, y, cut(text .. (more or ""), c.w), color.dim)
  return y + 1
end
local function longest(list, fn) local n = 0; for _, one in ipairs(list) do n = max(n, wide(fn and fn(one) or one)) end; return n end
local function letter(i) return 0x60 + i end

--- { low, high, ticks = { { value, text } }, zero = rows below zero, part = fn(value) }. `whole` begins at zero, as everything
--- with an area has to.
local function scale(chart, plot, h, whole)
  local low, high = huge, -huge
  for _, line in ipairs(plot.lines) do
    for _, value in ipairs(line.y) do if value then low, high = min(low, value), max(high, value) end end
  end
  local s = { ticks = {}, zero = 0 }
  function s.part(value)
    if chart.log then value = log10(value) end
    return clamp((value - s.low) / (s.high - s.low), 0, 1)
  end
  if chart.log then
    s.low, s.high = floor(log10(low) + 1e-9), ceil(log10(high) - 1e-9)
    if s.high <= s.low then s.high = s.low + 1 end
    local every = max(1, ceil((s.high - s.low) / max(2, floor(h / 2))))
    for at = s.low, s.high, every do s.ticks[#s.ticks + 1] = { at, short(10 ^ at) } end
    return s
  end
  -- Close to zero it is better to see zero.
  if whole or low > 0 and low < high * 0.4 then low = min(low, 0) end
  if whole or high < 0 and high > low * 0.4 then high = max(high, 0) end
  if max(abs(low), abs(high)) < 1e-250 then low, high = whole and 0 or -1, 1 end
  if high - low <= max(abs(low), abs(high)) * 1e-9 then low, high = low - abs(low) * 0.1, high + abs(high) * 0.1 end
  local step = nice(low, high, clamp(floor(h / 3), 2, 5))
  low, high = floor(low / step + 1e-9) * step, ceil(high / step - 1e-9) * step
  if whole and low < 0 and h > 1 then
    -- Zero lies between two rows.
    s.zero = high <= 0 and h or clamp(round(-low / (high - low) * h), 1, h - 1)
    local row = max(-low / s.zero, s.zero < h and high / (h - s.zero) or 0)
    low, high = -row * s.zero, row * (h - s.zero)
  end
  s.low, s.high = low, high
  for _, value in ipairs(steps(low, high, step)) do s.ticks[#s.ticks + 1] = { value, fine(value, step, max(abs(low), abs(high))) } end
  return s
end
--- The axis with its numbers, and thin lines behind everything. What is `flat` stands on the axis, so the lowest number does
--- too, and the lines lie on the edges between rows, where the columns end. Returns the column of the axis.
local function frame(c, y, s, h, room, flat)
  local gutter = longest(s.ticks, function(one) return one[2] end) + 1
  room = room(gutter)
  for i = 0, h - 1 do c:put(gutter, y + i, 0x2502, color.rule) end
  local last = -1
  for i = #s.ticks, 1, -1 do
    local tick = s.ticks[i]
    local row = clamp(round((1 - (tick[1] - s.low) / (s.high - s.low)) * h - (flat and 0 or 0.5)), 0, h - 1)
    if flat and i == 1 then
      if last < h - 1 then write(c, gutter - 1 - wide(tick[2]), y + h, tick[2], color.dim) end
    elseif row > last then
      last = row
      write(c, gutter - 1 - wide(tick[2]), y + row, tick[2], color.dim)
      if not flat then c:put(gutter, y + row, 0x2524, color.rule) end
      for x = 1, room do c:put(gutter + x, y + row, flat and 0x2594 or 0x2504, color.rule) end
    end
  end
  c:put(gutter, y + h, 0x2514, color.rule)
  for x = 1, room do c:put(gutter + x, y + h, 0x2500, color.rule) end
  return gutter, room
end
--- The names below an axis: { column, text }. If not all have room, every second or third one stands there.
local function below(c, y, start, room, labels)
  local gap, most = huge, longest(labels, function(one) return one[2] end)
  for i = 2, #labels do gap = min(gap, labels[i][1] - labels[i - 1][1]) end
  local every, free = max(1, ceil((most + 1) / max(1, gap))), 0
  for i = 1, #labels, every do
    local x, text = labels[i][1], labels[i][2]
    local w = wide(text)
    local from = max(0, min(start + x - floor(w / 2), c.w - w))
    if from >= free and x < room then
      c:put(start + x, y, 0x252c, color.rule)
      free = write(c, from, y + 1, text, color.dim) + 1
    end
  end
  return y + 2
end
--- A thin line with a letter for each mark. What it stands for is written below.
local function lay_marks(c, y, h, chart, at)
  local taken = {}
  for i, mark in ipairs(chart.marks) do
    local x = at(mark[1])
    for row = 1, h - 1 do
      local cell = c:cell(x, y + row)
      if cell and (cell.ch == 32 or cell.ch == 0x2504) then c:put(x, y + row, 0x250a, color.dim) end
    end
    while taken[x] do x = x + 1 end
    taken[x] = true
    c:put(x, y, letter(i), color.accent, true)
  end
end

local function curves(c, y, chart, plot)
  local h = #chart.plots > 1 and 8 or c.w >= 140 and 14 or c.w >= 80 and 12 or 10
  local many = plot.lines[2] ~= nil or plot.lines[1].name ~= ""
  local top = y
  y = y + 1
  local s = scale(chart, plot, h, false)
  -- The names stand where the lines end, if there is room for them.
  local labels = {}
  for i, line in ipairs(plot.lines) do labels[i] = many and line.name or amount(chart, last_of(line)) end
  local side = min(longest(labels), floor(c.w / 4)) + (many and 4 or 2)
  local ends = c.w >= 48
  if many and not ends then y = legend(c, y, plot) end
  local gutter, room = frame(c, y, s, h, function(gutter) return c.w - gutter - 1 - (ends and side or 0) end)
  local low, high = huge, -huge
  each(chart, function(x) low, high = min(low, x), max(high, x) end)
  local function across(x) return high > low and round((x - low) / (high - low) * (room * 2 - 1)) or room end

  local tips = {}
  for l, line in ipairs(plot.lines) do
    -- Every line on its own, so that its sign can be put on it, then over the others.
    local dots = has_ffi and ffi.new("uint8_t[?]", room * h) or setmetatable({}, { __index = function() return 0 end })
    local bx, by, tx, ty, count = nil, nil, 0, 0, 0
    for i, x in ipairs(line.x) do
      local value = line.y[i]
      if value then
        local px, py = across(x), round((1 - s.part(value)) * (h * 4 - 1))
        if not bx then bx, by = px, py end
        local n = max(1, abs(px - bx), abs(py - by))
        for k = 0, n do
          local dx, dy = round(bx + (px - bx) * k / n), round(by + (py - by) * k / n)
          tx, ty = min(room - 1, floor(dx / 2)), min(h - 1, floor(dy / 4))
          local at, bit = ty * room + tx, BIT[dy % 4 * 2 + dx % 2]
          if floor(dots[at] / bit) % 2 == 0 then dots[at] = dots[at] + bit end
        end
        bx, by, count = px, py, count + 1
      else bx = nil end
    end
    for at = 0, room * h - 1 do
      if dots[at] > 0 then c:put(gutter + 1 + at % room, y + floor(at / room), 0x2800 + dots[at], ink[l]) end
    end
    if many or count == 1 then
      for part = 0, 2 do
        local x = min(room - 1, floor((part * #plot.lines + l - 0.5) * room / (3 * #plot.lines)))
        for row = 0, h - 1 do
          if dots[row * room + x] > 0 then c:put(gutter + 1 + x, y + row, DOTS[l], ink[l]) break end
        end
      end
      c:put(gutter + 1 + tx, y + ty, DOTS[l], ink[l])
    end
    tips[l] = { ty, l, ty }
  end
  if ends then
    -- Each label in a row of its own, as near to its line as it gets.
    local at = {}
    for _, tip in ipairs(tips) do at[tip[1]] = (at[tip[1]] or 0) + 1 end
    table.sort(tips, function(a, b) return a[1] < b[1] or a[1] == b[1] and a[2] < b[2] end)
    for i = 2, #tips do tips[i][1] = max(tips[i][1], tips[i - 1][1] + 1) end
    local limit = h
    for i = #tips, 1, -1 do tips[i][1] = min(tips[i][1], limit - 1); limit = tips[i][1] end
    for _, tip in ipairs(tips) do
      local x = gutter + room + 2
      -- Next to the end of its line the sign is there already, unless two lines end there.
      local moved = many and (tip[1] ~= tip[3] or at[tip[3]] > 1)
      if moved then c:put(x, y + tip[1], DOTS[tip[2]], ink[tip[2]]) end
      write(c, x + (moved and 2 or 0), y + tip[1], cut(labels[tip[2]], side - (many and 4 or 2)), many and color.text or ink[1])
    end
  end
  lay_marks(c, y, h, chart, function(at) return gutter + 1 + floor(across(at) / 2) end)

  local under = {}
  if chart.axis == "names" then
    for i = low, high do under[#under + 1] = { i, cut(chart.names[i] or "", 16) } end
  elseif chart.axis == "numbers" then
    local step = nice(low, high, clamp(floor(room / 10), 2, 10))
    for _, value in ipairs(high > low and steps(low, high, step) or {}) do
      under[#under + 1] = { value, abs(high) < 1e6 and value % 1 == 0 and ("%.0f"):format(value) or fine(value, step, max(abs(low), abs(high))) }
    end
  else
    place(chart, low)
    under = times(low, high, clamp(floor(room / 12), 2, 10), chart.axis, chart.grain)
  end
  if #under < 2 then
    -- Only the ends then. A day that both share stands above.
    local short_time = chart.axis == "times" and chart.grain < DAY and high > low and floor(low / DAY) == floor(high / DAY)
    local function edge(at) return { at, short_time and stamp("clock", at, chart.grain) or place(chart, at) } end
    under = high > low and { edge(low), edge(high) } or { edge(low) }
  end
  -- The day or the year, if the axis does not tell it.
  local more
  if chart.axis == "times" and not under[1][2]:find "^%d%d%d%d" then
    local day = stamp("times", low, DAY)
    more = ", " .. (floor(low / DAY) == floor(high / DAY) and day or day:sub(1, 4))
  end
  caption(c, top, chart, plot, more)
  for _, one in ipairs(under) do one[1] = floor(across(one[1]) / 2) end
  return below(c, y + h, gutter + 1, room, under)
end

local function columns(c, y, chart, plot, p)
  y = caption(c, y, chart, plot)
  local h, line, n = #chart.plots > 1 and 7 or 10, plot.lines[1], #chart.names
  local s, slot = scale(chart, plot, h, true), 1
  -- The numbers above the columns need a row too.
  y = y + 1
  local gutter, room = frame(c, y, s, h, function(gutter) slot = clamp(floor((c.w - gutter - 1) / n), 1, 12); return min(slot * n, c.w - gutter - 1) end, true)
  local thick = slot > 2 and slot - 1 or 1
  for i, at in ipairs(line.x) do
    local value, x = line.y[i], gutter + 1 + (at - 1) * slot
    if value then
      local size, top = (s.part(value) * h - s.zero) * 8, y + h - s.zero
      if size >= 0 then
        size = max(value ~= 0 and 1 or 0, round(size))
        for row = 0, ceil(size / 8) - 1 do
          top = y + h - s.zero - 1 - row
          for k = 0, thick - 1 do c:put(x + k, top, UP[min(8, size - row * 8)], ink[p]) end
        end
        local text = short(value)
        if wide(text) < slot then write(c, x + floor((thick - wide(text)) / 2), top - 1, text, color.dim) end
      else
        -- There are only halves that hang from above.
        size = max(1, round(-size / 4))
        for row = 0, ceil(size / 2) - 1 do
          for k = 0, thick - 1 do c:put(x + k, y + h - s.zero + row, size - row * 2 > 1 and FULL or 0x2580, ink[p]) end
        end
      end
    end
  end
  lay_marks(c, y - 1, 1, chart, function(at) return gutter + 1 + (at - 1) * slot + floor(thick / 2) end)
  local under = {}
  for i, name in ipairs(chart.names) do under[i] = { (i - 1) * slot + floor(thick / 2), cut(name, max(8, slot - 1)) } end
  return below(c, y + h, gutter + 1, room, under)
end

local function bars(c, y, chart, plot, p)
  y = caption(c, y, chart, plot)
  local split = plot.lines[2] ~= nil or plot.lines[1].name ~= ""
  if split then y = legend(c, y, plot) end
  local s, marks, at = scale(chart, plot, 0, true), {}, {}
  for _, mark in ipairs(chart.marks) do marks[mark[1]] = (marks[mark[1]] and marks[mark[1]] .. ", " or "") .. mark[2] end
  local side, aside, below_zero = 1, 0, false
  for l, line in ipairs(plot.lines) do
    at[l] = {}
    for i, spot in ipairs(line.x) do
      at[l][spot] = line.y[i]
      if line.y[i] then side, below_zero = max(side, wide(amount(chart, line.y[i]))), below_zero or line.y[i] < 0 end
    end
  end
  for _, text in pairs(marks) do aside = max(aside, min(wide(text), floor(c.w / 4))) end
  local named = min(longest(chart.names), floor(c.w * 0.4) - 2)
  local start = named + 1 + (split and 2 or 0)
  local room = c.w - start - side - 2 - (aside > 0 and aside + 3 or 0)
  if aside > 0 and room < 12 then room, aside = room + aside + 3, 0 end
  room = max(4, room)
  local zero = chart.log and 0 or s.part(0)
  local left = below_zero and clamp(round(zero * room), 1, room) or 0
  for i, name in ipairs(chart.names) do
    for l = 1, #plot.lines do
      local fg, value = ink[split and l or p], at[l][i]
      if l == 1 then
        name = cut(name, named)
        write(c, named - wide(name), y, name, color.text)
      end
      if split then c:put(named + 1, y, DOTS[l], fg) end
      c:put(start + left, y, 0x2502, color.rule)
      local stop = start + left + 1
      if value and value >= 0 then
        local size = max(value ~= 0 and 1 or 0, round((s.part(value) - zero) / max(1e-9, 1 - zero) * (room - left) * 8))
        for x = 0, ceil(size / 8) - 1 do c:put(stop + x, y, RIGHT[min(8, size - x * 8)], fg) end
        stop = stop + ceil(size / 8)
      elseif value then
        local size = max(1, round((zero - s.part(value)) / max(1e-9, zero) * left * 2))
        for x = 0, min(left, ceil(size / 2)) - 1 do c:put(start + left - 1 - x, y, size - x * 2 > 1 and FULL or 0x2590, fg) end
      end
      stop = write(c, stop + 1, y, cut(value and amount(chart, value) or "—", max(1, c.w - stop - 1)), value and color.text or color.dim)
      if l == 1 and marks[i] and aside > 0 then write(c, stop + 1, y, "◂ " .. cut(marks[i], aside), color.accent) end
      y = y + 1
    end
  end
  if aside == 0 then
    for i, name in ipairs(chart.names) do if marks[i] then y = wrap(c, y, "◂ " .. name .. ": " .. marks[i], color.accent, false, 2) end end
  end
  if chart.log then
    write(c, 0, y, cut(tr("the bars begin at {}", amount(chart, 10 ^ s.low)), c.w), color.dim)
    y = y + 1
  end
  return y
end

local function sparks(c, y, chart)
  local all, low, high = {}, huge, -huge
  each(chart, function(x) low, high = min(low, x), max(high, x) end)
  for p, plot in ipairs(chart.plots) do
    for _, line in ipairs(plot.lines) do
      local least, most = huge, -huge
      for _, value in ipairs(line.y) do if value then least, most = min(least, value), max(most, value) end end
      all[#all + 1] = { name = line.name ~= "" and line.name or plot.name, line = line, p = p, low = least, high = most,
        last = amount(chart, last_of(line)), range = short(least) .. "…" .. short(most) }
    end
  end
  local named = min(longest(all, function(one) return one.name end), floor(c.w / 3))
  local last, range = longest(all, function(one) return one.last end), longest(all, function(one) return one.range end) + 2
  if c.w < named + last + range + 24 then range = 0 end
  local room = max(4, c.w - named - last - range - 2)
  y = wrap(c, y, tr "Every row has a scale of its own. The number is the last value.", color.dim)
  for _, one in ipairs(all) do
    local line, sums, counts = one.line, {}, {}
    for i, x in ipairs(line.x) do
      if line.y[i] then
        local at = high > low and round((x - low) / (high - low) * (room - 1)) or 0
        sums[at], counts[at] = (sums[at] or 0) + line.y[i], (counts[at] or 0) + 1
      end
    end
    write(c, 0, y, cut(one.name, named), color.text)
    local level
    for x = 0, room - 1 do
      if sums[x] then level = 1 + round((one.high > one.low and (sums[x] / counts[x] - one.low) / (one.high - one.low) or 0.5) * 7)
      -- Between points that are far from each other it stays where it was.
      elseif #line.x >= room then level = nil end
      if level then c:put(named + 1 + x, y, UP[clamp(level, 1, 8)], ink[one.p]) end
    end
    write(c, named + 2 + room, y, one.last, color.text)
    if range > 0 then write(c, named + 4 + room + last, y, one.range, color.dim) end
    y = y + 1
  end
  return y
end

local function share(c, y, chart)
  y = caption(c, y, chart, chart.plots[1])
  local parts, sum, before, line = {}, 0, 0, chart.plots[1].lines[1]
  for i, at in ipairs(line.x) do if line.y[i] then parts[#parts + 1] = { chart.names[at], max(0, line.y[i]) } end end
  if chart.rest[1] > 0 then parts[#parts + 1] = { tr("{} other|{} others", chart.rest[1]), chart.rest[2] } end
  for _, part in ipairs(parts) do sum = sum + part[2] end
  sum = max(sum, 1e-300)
  local named = min(longest(parts, function(one) return one[1] end), floor(c.w / 2))
  for i, part in ipairs(parts) do
    local fill, fg = FILLS[(i - 1) % #FILLS + 1], ink[i] or color.dim
    local from = round(before / sum * c.w)
    before = before + part[2]
    for x = from, min(c.w, round(before / sum * c.w)) - 1 do c:put(x, y, fill, fg) end
    c:put(0, y + i, fill, fg)
    c:put(1, y + i, fill, fg)
    write(c, 3, y + i, cut(part[1], named), color.text)
    write(c, named + 5, y + i, ("%5.1f%%"):format(part[2] / sum * 100), color.text, true)
    write(c, named + 13, y + i, cut(amount(chart, part[2]), max(1, c.w - named - 13)), color.dim)
  end
  return y + 1 + #parts
end

--- Draws the chart into a canvas. Returns the rows it takes. `open` adds what the model was told.
local function draw(c, chart, open)
  dress()
  if c.w < NARROW then return wrap(c, 0, tr("The chart needs {} columns", NARROW), color.dim) end
  -- The title stands in the head of the card.
  local y = 0
  if chart.form == "sparks" then y = sparks(c, y, chart)
  elseif chart.form == "share" then y = share(c, y, chart)
  else
    for p, plot in ipairs(chart.plots) do y = (chart.form == "line" and curves or chart.form == "columns" and columns or bars)(c, y, chart, plot, p) end
  end
  if chart.marks[1] and chart.form ~= "bars" then
    local items = {}
    for i, mark in ipairs(chart.marks) do items[i] = { { utf8(letter(i)) .. " ", color.accent, true }, { mark[2] .. " (" .. place(chart, mark[1]) .. ")", color.dim } } end
    y = flow(c, y, items)
  end
  for _, one in ipairs(chart.notes) do y = wrap(c, y, "· " .. one, color.dim, false, 2) end
  if open then
    y = y + 1
    for _, line in ipairs(lines_of(chart.said)) do y = wrap(c, y, clean(line, 2000), color.dim, false, 2) end
  end
  return y
end

-- ---------------------------------------------------------------- the tool
-- For the tests in test/chart.lua.
zarya.share.chart = { make = make, saved = saved, restored = restored, draw = draw, clean = clean, number = number, time = time }

-- With a small window every tool costs too much.
local window = tonumber(os.getenv "ZARYA_CONTEXT")
if window and window > 0 and window <= 8192 then return end

local before = zarya.state("before", {})
zarya.on("result", function(r) if r.name ~= "chart" then before.last = { name = tostring(r.name), text = r.text, bad = r.bad } end end)
zarya.on("new", function() before.last = nil end)

zarya.tool {
  name = "chart", about = "Show the user a chart of numbers you already have",
  description = "Draw one chart in the user's terminal: numbers over time or across names. You get back a short summary.",
  args = {
    { "data", "string?", "JSON records, CSV, TSV or markdown table. Omit to draw the previous tool result" },
    { "x", "string?", "Column with times or names" },
    { "y", "string?", "Columns with numbers, comma-separated" },
    { "by", "string?", "Column that splits y into lines" },
    { "form", "string?", enum = FORMS },
    { "title", "string?" },
    { "unit", "string?" },
    { "top", "number?", "Keep the N largest" },
    { "log", "boolean?" },
    { "marks", "string?", '[{"at":"2024-05","label":"release"}]' },
    { "combine", "string?", "For rows with the same x", enum = WAYS },
  },
  main = true,
  title = "chart", rows = 8,
  what = function(a) return clean(a.title or a.y or a.form or "", 80) end,
  run = function(a)
    local ok, chart, said = pcall(make, a, before.last)
    if not ok then return { text = tostring(chart), bad = true } end
    return { text = said, view = saved(chart, said) }
  end,
  paint = function(c, text, open)
    -- A card from an old file that cannot be drawn is shown as text.
    local ok, rows = pcall(function()
      local chart = restored(text)
      return chart and draw(c, chart, open)
    end)
    return ok and rows or nil
  end,
}
