---
description: "review key decisions and a concrete example before building"
argument-hint: "<task>"
---
Intent review. Before implementation, give the user a short proposal in their language. Inspect relevant files if helpful. Only ls, find, grep and read are available. Do not write files, call ask_user, choose a workflow, run commands or delegate.

<request>
$@
</request>

State the observable result. Surface up to three consequential choices the request leaves open, your recommended defaults and their consequences. If everything is settled, skip the choices. Show one concrete example with its expected outcome that would expose a misunderstanding. Give one sentence on how you will verify the result.

Imagine the finished feature running on existing user data. If it changes stored state, include what must survive interruption or conflict and how to verify this safely. Consider failure during the change itself, even after successful validation or backup.

Aim for one short screen, about 100 words. No implementation plan or code dump. End the turn here. The terminal handles approval and revisions.
