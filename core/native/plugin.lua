-- SPDX-License-Identifier: Apache-2.0
-- Only this adapter receives the host environment. The configuration
-- directory is trusted user code, separate from the project and UI VM.
local safe_strings = {
  byte = string.byte, char = string.char, sub = string.sub, len = string.len,
  upper = string.upper, lower = string.lower, reverse = string.reverse,
  find = function(s, v, i)
    assert(type(s) == "string" and type(v) == "string" and #v <= 4096 and #s * #v <= 4194304)
    return string.find(s, v, i, true)
  end,
  rep = function(s, count)
    assert(type(s) == "string" and type(count) == "number" and count >= 0
        and count <= 1048576 and count * #s <= 1048576)
    return string.rep(s, count)
  end,
}
-- Method syntax such as ("..."):dump() must see the same restricted set.
debug.setmetatable("", { __index = safe_strings })
local function copy(t)
  local v = {}
  for k, item in pairs(t) do v[k] = item end
  return v
end
-- Keep a single call into a C library bounded even for sparse Lua tables.
local safe_table = {
  insert = function(t, ...)
    assert(type(t) == "table" and #t < 65536)
    if select("#", ...) == 2 then
      local at = ...
      assert(type(at) == "number" and at >= 1 and at <= #t + 1 and at == math.floor(at))
    end
    return table.insert(t, ...)
  end,
  remove = function(t, at)
    assert(type(t) == "table" and #t <= 65536)
    assert(at == nil or (type(at) == "number" and at >= 1 and at <= #t and at == math.floor(at)))
    return table.remove(t, at)
  end,
  concat = function(t, sep, first, last)
    assert(type(t) == "table" and #t <= 65536)
    first, last = first or 1, last or #t
    assert(type(first) == "number" and first >= 1 and first <= #t + 1)
    assert(type(last) == "number" and last >= 0 and last <= #t)
    return table.concat(t, sep or "", first, last)
  end,
}
local function quote(s)
  assert(type(s) == "string")
  return '"' .. string.gsub(s, '[%c"\\]', function(c)
    if c == '"' or c == '\\' then return '\\' .. c end
    return string.format("\\u%04x", string.byte(c))
  end) .. '"'
end
local function finite(x)
  return type(x) == "number" and x > -math.huge and x < math.huge
end
local function encode(v, depth)
  assert(depth < 12)
  if type(v) == "string" then return quote(v) end
  if type(v) == "boolean" then return tostring(v) end
  if finite(v) then return string.format("%.17g", v) end
  assert(type(v) == "table")
  local parts, count = {}, 0
  for k, item in pairs(v) do
    count = count + 1
    assert(count <= 1024)
    if #v > 0 then
      assert(type(k) == "number" and k >= 1 and k <= #v and k == math.floor(k))
      parts[k] = encode(item, depth + 1)
    else
      parts[count] = quote(k) .. ":" .. encode(item, depth + 1)
    end
  end
  if #v > 0 then
    assert(count == #v)
    return "[" .. table.concat(parts, ",") .. "]"
  end
  table.sort(parts)
  return "{" .. table.concat(parts, ",") .. "}"
end

local tools, order, rules, build, sealed = {}, {}, {}, nil, false
local reserved = {}
for _, name in ipairs {
  "read", "ls", "find", "grep", "edit", "write", "ask", "ask_user", "fetch", "job", "bash",
  "subagent", "agent", "workflow", "allow", "reach", "facts", "start_intent", "choose_workflow"
} do reserved[name] = true end
local function identifier(s)
  return type(s) == "string" and #s <= 64 and string.match(s, "^[A-Za-z_][A-Za-z0-9_-]*$")
end
local function list(items, limit)
  assert(type(items) == "table" and #items <= limit)
  local n = 0
  for k in pairs(items) do
    assert(type(k) == "number" and k >= 1 and k <= #items and k == math.floor(k))
    n = n + 1
  end
  assert(n == #items)
  return items
end
local kinds = { string = true, number = true, integer = true, boolean = true }
local function schema(args, depth)
  assert(depth < 6)
  local def = { type = "object", properties = {}, additionalProperties = false }
  local required = {}
  for _, arg in ipairs(list(args, 32)) do
    local key, kind, about = arg[1], arg[2], arg[3]
    assert(identifier(key) and not def.properties[key] and type(kind) == "string")
    if string.sub(kind, -1) == "?" then kind = string.sub(kind, 1, -2)
    else required[#required+1] = key end
    local field = { type = kind }
    if kind == "array" then
      if kinds[arg.items] then field.items = { type = arg.items }
      else field.items = schema(arg.items, depth + 1) end
    elseif kind == "object" then field = schema(arg.items, depth + 1)
    else assert(kinds[kind] and not arg.items) end
    if about ~= nil then assert(type(about) == "string" and #about <= 2048); field.description = about end
    if arg.enum then
      assert(kind == "string" and #list(arg.enum, 64) > 0)
      field.enum = {}
      for i, value in ipairs(arg.enum) do
        assert(type(value) == "string")
        field.enum[i] = value
      end
    end
    def.properties[key] = field
  end
  if #required > 0 then def.required = required end
  return def
end

local function rule(s)
  assert(not sealed and #rules < 128 and type(s) == "string" and #s <= 4096)
  rules[#rules+1] = s
end
local function register(t)
  assert(not sealed and #order < 32 and type(t) == "table")
  assert(identifier(t.name) and not reserved[t.name] and not tools[t.name])
  assert(type(t.description) == "string" and #t.description > 0 and #t.description <= 4096)
  assert(type(t.run) == "function")
  local def = { name = t.name, description = t.description, parameters = schema(t.args or {}, 0) }
  for _, item in ipairs(list(t.rules or {}, 32)) do rule(item) end
  order[#order+1] = t.name
  tools[t.name] = { def = def, run = t.run }
end
-- A module owns one handler per event, in profile load order. Arguments
-- are trees decoded by the adapter. Never give a hook the live tool args.
local modules, active = {}, nil
local events = {task=true, call=true, result=true, finish=true, settled=true}
local function snapshot(value)
  if type(value) ~= "table" then return value end
  local out = {}
  for k,v in pairs(value) do out[k] = snapshot(v) end
  return out
end
local function emit(event, value)
  local notes = {}
  for _,handlers in ipairs(modules) do
    if handlers[event] then
      local note = handlers[event](snapshot(value))
      if type(note) == "string" and string.find(note, "%S") then notes[#notes+1] = note end
    end
  end
  return table.concat(notes, "\n")
end
local function environment()
  local handlers = {}
  modules[#modules+1] = handlers
  local api = { tool = register, rule = rule, prompt = function(f)
    assert(not sealed and type(f) == "function")
    build = f
  end }
  api.on = function(event, f)
    assert(not sealed and events[event] and type(f) == "function")
    handlers[event] = f
  end
  for _, name in ipairs { "read", "ls", "find", "grep", "write", "edit" } do
    local op = name
    api[name] = function(args)
      assert(sealed and coroutine.running())
      return coroutine.yield(op, args or {})
    end
  end
  return {
    zarya = api, type = type, tostring = tostring, tonumber = tonumber, assert = assert,
    error = error, ipairs = ipairs, pairs = pairs, next = next, select = select,
    string = copy(safe_strings),
    table = copy(safe_table),
    math = { min = math.min, max = math.max, floor = math.floor, ceil = math.ceil, abs = math.abs },
  }
end

-- The host parses JSON and sends typed length-prefixed values. No code
-- generation, JSON re-parsing, or evaluation of model text is involved.
local function arguments(data, def)
  local pos = 1
  local function token()
    local stop = assert(string.find(data, ":", pos, true))
    local n = assert(tonumber(string.sub(data, pos, stop-1)))
    pos = stop+1
    return n
  end
  local function bytes()
    local n = token()
    local value = string.sub(data, pos, pos+n-1)
    pos = pos+n
    assert(#value == n)
    return value
  end
  local function take(spec)
    local tag = string.sub(data, pos, pos)
    pos = pos+1
    local t = spec.type
    if tag == "s" and t == "string" then
      local value = bytes()
      if spec.enum then
        for _, option in ipairs(spec.enum) do if value == option then return value end end
        error("enum")
      end
      return value
    end
    if tag == "n" and (t == "integer" or t == "number") then
      local value = tonumber(bytes())
      assert(finite(value) and (t ~= "integer" or (value == math.floor(value) and math.abs(value) <= 9007199254740991)))
      return value
    end
    if (tag == "t" or tag == "f") and t == "boolean" then return tag == "t" end
    if tag == "a" and t == "array" then
      local v = {}
      for i=1,token() do v[i] = take(spec.items) end
      return v
    end
    assert(tag == "m" and t == "object")
    local v = {}
    for i=1,token() do
      local key = bytes()
      assert(v[key] == nil)
      v[key] = take(assert(spec.properties[key]))
    end
    for _, name in ipairs(spec.required or {}) do assert(v[name] ~= nil) end
    return v
  end
  local value = take(def)
  assert(pos == #data + 1)
  return value
end

local pending, running = {}, nil
local function advance(value)
  local ok, result, args = coroutine.resume(running, value)
  if not ok then error("tool failed") end
  if coroutine.status(running) == "suspended" then
    return result .. "\n" .. encode(args, 0)
  end
  running = nil
  if type(result) ~= "table" then result = { text = result == nil and "" or tostring(result) } end
  assert(type(result.text) == "string" and #result.text <= 65536)
  -- Only the actual reply object from this yield can identify a read.
  -- Blood separately checks its bytes and adds the authoritative path.
  if not result.bad and result == value then return "direct\n" .. result.text end
  return (result.bad and "bad\n" or "ok\n") .. result.text
end
return function(op, name, data)
  if op == "load" then
    assert(not sealed)
    setfenv(data, environment())()
    return ""
  elseif op == "schema" then
    assert(not sealed and #order > 0)
    sealed = true
    local schema = {}
    for i, key in ipairs(order) do schema[i] = { type = "function", ["function"] = tools[key].def } end
    return encode(schema, 0)
  elseif op == "prompt" then
    local list = {}
    for i, key in ipairs(order) do list[i] = { name = key, about = tools[key].def.description } end
    if not build then return table.concat(rules, "\n") end
    return build(list, copy(rules))
  elseif op == "task" or op == "settled" then
    emit(op, data)
    return ""
  elseif op == "final" then
    return emit("finish", {text=data, finish=name, running={}})
  elseif op == "before" then
    assert(not running and not active and pending[1][1] == name)
    active = {name=name, args=pending[1][2]}
    return emit("call", active)
  elseif op == "outcome" then
    assert(not running and active)
    local value = active
    active = nil
    value.seconds = assert(tonumber(name))
    value.bad = data:sub(1,1) == "1"
    value.text = data:sub(2)
    return emit("result", value)
  elseif op == "check" then
    assert(not running and #pending < 32)
    local tool = assert(tools[name])
    pending[#pending+1] = {name, arguments(data, tool.def.parameters)}
    return ""
  elseif op == "skip" then
    -- Keep validation and dispatch in lockstep when the operator has
    -- superseded a pending tool. Never start the old coroutine.
    assert(not running and table.remove(pending, 1)[1] == name)
    return ""
  elseif op == "run" then
    assert(not running)
    local entry = table.remove(pending, 1)
    assert(name == entry[1])
    running = coroutine.create(tools[name].run)
    return advance(active and snapshot(entry[2]) or entry[2])
  elseif op == "reply" then
    assert(running)
    return advance({text=data, bad=name == "bad"})
  elseif op == "finish" then
    -- A draft write must be the terminal operation. Prove the continuation
    -- returns its unmodified reply before the host commits anything.
    assert(running)
    local token = {}
    local ok, value = coroutine.resume(running, token)
    assert(ok and coroutine.status(running) == "dead" and value == token and next(token) == nil)
    running = nil
    return ""
  end
  error("invalid adapter action")
end
