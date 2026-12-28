-- Opt in per run. Keep the tool definitions and the control prompt unchanged.
if os.getenv("ZARYA_PREFER_EDIT") == "1" then
  zarya.rule("For a small change in an existing file, use edit with the shortest unique oldText and its replacement. Leave unrelated lines out of the call. If the file changed, read the affected lines again before retrying.")
end
