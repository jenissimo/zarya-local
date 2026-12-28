---
description: "a fresh look at the finished work: a checker tries to break it, fixes it and reports"
argument-hint: "[what to look at]"
---
Call the subagent tool once, with agent "checker" and this task: ${@:-everything}

The checker gets my requests and the list of changed files by itself, so add nothing about them. Do not check or change anything yourself. When it returns, tell me in the language of our conversation what was broken, what was fixed and what is still broken.
