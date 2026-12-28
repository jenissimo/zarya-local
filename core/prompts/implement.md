---
description: "three subagents in a row: a scout finds the code, a planner writes a plan, a worker builds"
argument-hint: "<what to do>"
---
Have this done by three subagents, one after another, and leave their work to them:

<request>
$@
</request>

1. scout: find all code that matters for the request.
2. planner: write a plan for it. Put {previous} into the task, it stands for the report of the scout.
3. worker: carry out the plan. Put {previous} into the task.

Give each one its task in full, because it knows nothing of this conversation. At the end tell me in the language of our conversation what was done and what is left.
