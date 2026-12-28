-- Documents for the user: the tool show_document, and a document that opens by itself when the task was to write it.
-- The reader is the crate ../reader. Its colors, signs and keys: zarya.reader { colors = {}, sizes = {}, signs = {}, keys = {} }.
if not zarya.app.attended then return end

local MOST = 7
local function document(path) return path:lower():match "%.md$" or path:lower():match "%.markdown$" end
local s = zarya.state("made", {})

--- The files of a call. Some models give one path where a list is asked for.
local function files(a)
  local out = {}
  for _, path in ipairs(type(a.paths) == "table" and a.paths or { a.paths or a.path }) do out[#out + 1] = (tostring(path):gsub("^@", "")) end
  return out
end

zarya.tool {
  name = "show_document", about = "Open finished documents for the user, with remarks pinned to places in them",
  description = "Open finished Markdown documents for the user as soon as your turn is over, several at once if they belong together. Up to " .. MOST .. " remarks can be pinned to places in them, and the user answers right there.",
  args = {
    { "paths", "array", "The Markdown files, first the one to read first", items = "string" },
    { "remarks", "array?", "Only the places where the user may want something else", items = {
      { "quote", "string", "A few words of the place, exactly as they stand in one of the files" },
      { "text", "string", "One or two sentences to the user, in their language: a choice you made for them, a doubt, a question" },
      { "options", "array?", "For a question: two to four short answers to choose from", items = "string" },
    } },
  },
  rules = { "Call show_document once, as your last tool call, when the result of the task is a document that the user should read: a specification, a plan, a report, an article. "
    .. "A README or notes that you only brought up to date do not need show_document." },
  main = true,
  title = "show", rows = 0,
  what = function(a) return table.concat(files(a), ", ") .. (type(a.remarks) == "table" and a.remarks[1] and " · " .. zarya.tr("{} remark|{} remarks", #a.remarks) or "") end,
  run = function(a)
    local paths = files(a)
    if zarya.app.drafting and (#paths ~= 1 or paths[1] ~= "SPEC.md") then
      error("During review show only SPEC.md, using its project-relative name.", 0)
    end
    if not paths[1] then error("Name the files in paths", 0) end
    for _, path in ipairs(paths) do
      if not document(path) then error(path .. " is not a Markdown file", 0) end
    end
    local remarks = {}
    for i, one in ipairs(type(a.remarks) == "table" and a.remarks or {}) do
      if i <= MOST and type(one) == "table" then remarks[#remarks + 1] = one end
    end
    local lost, why = zarya.open(paths, remarks)
    if not lost then error(why, 0) end
    s.shown = true
    local out = { table.concat(paths, ", ") .. (paths[2] and " open" or " opens") .. " for the user when you finish." }
    if lost[1] then
      out[2] = "These quotes are not there, so their remarks have no place: «" .. table.concat(lost, "», «") .. "». Call show_document once more with the exact words, for these only."
    end
    if #remarks < #(a.remarks or {}) then out[#out + 1] = "Only the first " .. MOST .. " remarks were taken." end
    out[#out + 1] = "Finish with two or three sentences about " .. (paths[2] and "the documents" or "the document") .. ". They stand above the text, so do not repeat the remarks there."
    return table.concat(out, " ")
  end,
}

-- A model can forget to show what it has made.
local function begin() s.shown, s.made, s.other = false, {}, false end
if type(s.made) ~= "table" then begin() end
zarya.on("task", begin)
zarya.on("result", function(done)
  if done.bad or done.name ~= "write" and done.name ~= "edit" then return end
  local path = type(done.args) == "table" and done.args.path
  if type(path) ~= "string" then return end
  if not document(path) then
    s.other = true
  elseif done.name == "write" then
    for _, one in ipairs(s.made) do
      if one == path then return end
    end
    s.made[#s.made + 1] = path
  end
end)
zarya.on("settled", function(phase)
  if not zarya.app.drafting and phase == "done" and s.made[1] and not s.other and not s.shown and not zarya.app.reading and zarya.setting "gloss" ~= "hand" then zarya.open(s.made) end
  begin()
end)
