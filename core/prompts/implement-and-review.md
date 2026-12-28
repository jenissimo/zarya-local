---
description: "three subagents in a row: a worker builds, a reviewer reads, the worker fixes"
argument-hint: "<what to do>"
---
Have this done by subagents, one after another, and leave their work to them:

<request>
$@
</request>

1. worker: do what the request says.
2. reviewer: review the changes. Put {previous} into the task, it stands for the report of the worker.
3. worker: repair what the review found. Put {previous} into the task.

Give each one its task in full, because it knows nothing of this conversation. At the end tell me in the language of our conversation what was done and what is left.
