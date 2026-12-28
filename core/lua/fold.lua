-- Folds a conversation that has become too long. The model writes its notes inside the conversation, where it still sees
-- everything and the server has it in its cache, and the program carries over what needs no model.

local ASK = [=[
[zarya] The memory of this conversation is full. Everything above is about to be removed, except the last few messages. Do not call any tool now. Write the notes you will go on from: whatever is missing in them is lost, and you would have to find it out again.

The program itself keeps the user's messages word for word and the list of changed files, so leave those out.

## Where it stands
What is finished, what is half done, and the best result so far with its number and the file or command that gives it.
## Established
What you found out about the data, the code, the rules of the task and the environment. One fact per line, each with its number, name, format or example. Include what you concluded only in your thoughts.
## Tried and dropped
What did not work, with the result and the reason.
## Guesses
What you believe but have not checked.
## How to run
Commands, paths, names, access data and times that are needed again.
## Next
The next steps in order.

Write in English, and quote the user, the files and the output in their own words. Keep exact names, numbers and formats. Short lines, no retelling of who did what. When something can be read again from a file in a moment, name the file instead of copying it.]=]

local LOST = "(The notes could not be written. Look at the changed files to find out where things stand.)"
local ROOM = 45000 -- bytes for the words of the user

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
      for _, text in ipairs(zarya.fitting(asked, ROOM)) do parts[#parts + 1] = "<message>\n" .. text .. "\n</message>" end
    end
    if #changed > 0 then parts[#parts + 1] = "Files changed so far: " .. table.concat(changed, ", ") end
    parts[#parts + 1] = notes ~= "" and notes or LOST
    parts[#parts + 1] = "What stood in files is gone from your memory. Before you go on, read the ones again that the user's messages name, and the plan or specification you work from."
    return "The conversation history before this point was compacted into the following summary:\n\n<summary>\n" .. table.concat(parts, "\n\n") .. "\n</summary>"
  end,
}
