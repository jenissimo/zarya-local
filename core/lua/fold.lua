-- Folds a conversation that has become too long. The model writes its notes inside the conversation, where it still sees
-- everything and the server has it in its cache, and the program carries over what needs no model.

local ASK = [=[
[zarya] The memory of this conversation is full. Write brief handoff notes now. No tools.
Keep verified facts, exact names and numbers, work done, failures, pending checks and the next step.
Include the next unread line for large files. Omit secrets and verbatim output. The client keeps user requests and changed paths.]=]

zarya.fold {
  -- Tokens. It folds when less than `reserve` is free: room for a long answer and for the notes with the thinking about them.
  reserve = 50000,
  notes = 16384,
  -- So much of the end stays as it is.
  keep = 20000,
  ask = function(hint) return hint and ASK .. "\n\nThe user wants the notes to mind this: " .. hint or ASK end,
  text = function(asked, changed, notes)
    local parts = {}
    if #asked > 0 then
      parts[1] = "The user's messages, word for word, the oldest first:"
      -- Rust checks the complete replacement before committing it.
      for _, text in ipairs(asked) do parts[#parts + 1] = "<message>\n" .. text .. "\n</message>" end
    end
    if #changed > 0 then parts[#parts + 1] = "Files changed so far: " .. table.concat(changed, ", ") end
    parts[#parts + 1] = notes
    parts[#parts + 1] = "Continue from the notes. If something is missing, read only the relevant lines with offset and limit."
    return "The conversation history before this point was compacted into the following summary:\n\n<summary>\n" .. table.concat(parts, "\n\n") .. "\n</summary>"
  end,
}
