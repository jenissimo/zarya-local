---
description: "two subagents: a scout finds the code, a planner writes a plan, nothing is changed"
argument-hint: "<what to do>"
---
Have a plan made by two subagents, one after another, and change nothing:

<request>
$@
</request>

1. scout: find all code that matters for the request.
2. planner: write a plan for it. Put {previous} into the task, it stands for the report of the scout.

Give each one its task in full, because it knows nothing of this conversation. At the end show me the plan in the language of our conversation.
