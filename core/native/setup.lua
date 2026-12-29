-- SPDX-License-Identifier: Apache-2.0
-- The build embeds the same tool descriptions in this adapter and the wire schema.
local configure, model, effort, limit = ...
local app = {
  model = model, model_id = model, folder = ".", guides = {}, anywhere = true,
  effort = effort ~= "" and effort or "xhigh", max_tokens = limit,
}
local rules, build = {}
local api = {
  app = app,
  texts = function() return {} end,
  rule = function(value) rules[#rules + 1] = value end,
  prompt = function(fn) build = fn end,
}
setfenv(configure, { zarya = api, ipairs = ipairs, table = { concat = table.concat } })
configure()
api.rule("Inspect only the current project using relative paths. You have no shell, write access, external network or permission prompts.")
api.rule("Combine independent inspections in one answer. Once you have evidence, answer the user and cite relevant files and lines. Report any limits on coverage.")
local prompt = assert(build)(tools, rules)
local system = "You are Zarya, a read-only coding assistant. Help users understand their project.\n\n"
  .. assert(prompt:match("(<tools>.*)"))
assert(type(app.effort) == "string" and app.effort:match("^[%w_-]+$"))
assert(type(app.max_tokens) == "number" and app.max_tokens >= 1 and app.max_tokens <= limit)
assert(app.max_tokens == math.floor(app.max_tokens))
return system, app.effort, app.max_tokens
