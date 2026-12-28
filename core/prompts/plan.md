---
description: "look into it and show a plan first, build after a yes"
argument-hint: "<what to do>"
---
Plan this, and do not change any file before I agree:

<request>
$@
</request>

1. Read what you need to know: the files it touches, how they are used, the tests. Try things out only in /tmp.
2. Write the plan as your answer: the goal in one sentence, the steps in order with the files each one changes, how you will check the result, and what could go wrong. If there are two sensible ways, name both and recommend one.
3. Ask with ask_user whether to go on: do it, change something first, or leave it.
4. If I agree, do it step by step, check each step before the next one, and say at the end what differs from the plan.
