---
description: "turn an idea into SPEC.md: decisions, examples and acceptance checks"
argument-hint: "<the idea in your own words>"
---
Draft `SPEC.md` for a builder who sees only that file. Do not implement, call choose_workflow, run commands or delegate. Inspect relevant project files with ls, find, grep or read. Change only the root SPEC.md.

<idea>
$@
</idea>

Default to autonomous mode. Fill gaps with simple decisions consistent with the project.
Only if the host selects interview mode, inspect the project first (prior inspection on this task counts). Before drafting, use ask_user for one to four consequential choices, one at a time in the user's language. Offer two to four distinct options with tradeoffs, recommended first. Adapt to free text, skip settled questions and confirm the key assumption once if all is settled. Record answers in the spec. On revision use earlier answers and reader feedback without restarting the interview.

Draft promptly. For a small bounded change aim for one screen (roughly 150–250 words). Expand to cover interacting features, high risks or requests for detail. Never drop requirements to fit. Keep the file readable in one read call. Write in English, preserving original names and examples. State the product language as requested, otherwise English for developer tools and the user's language for other products.

For changes to stored data, include the point where changes become visible, the state that must survive failure or conflict, and a safe way to test it.

Cover three things in the file.

1. **Contract.** Deliverables, explicit constraints, observable behavior, decisions, edges and errors. Quantify relevant limits when supported. For complex work include milestones, compatibility and recovery where applicable. Avoid invented targets, extra features and internal design unless required.
2. **Scenarios.** Pair a concrete input or event with its observable result. Cover success and important failures. One example can demonstrate several requirements. Give exact input and expected output in separate blocks when formatting matters. Preserve significant whitespace and line breaks so a builder can replay the example verbatim.
3. **Verification plan.** Specify both layers where applicable. For logic exercise real production functions in one process with fresh state per case. For algorithms require reproducible generated or exhaustive small cases against an independent reference or invariant. For boundaries specify representative successes and failures through real public interfaces. Keep required black-box checks and isolation. For visuals request a picture or readable dump. Give one command to build as needed and run the full suite, plus a focused way to reproduce failures when supported. Plan regression tests for missed defects and a full rerun on the final revision.

Immediately after writing or editing, read the entire latest SPEC.md with read. Also read it again when returned for revision even if unchanged. In one pass check every requirement and answer against the draft, replay the literal example, check for contradictions and verify the plan covers both applicable test layers. Repair concrete gaps using exact text from the read, then reread. Skip repeated critiques and lists of findings.

Briefly summarize the plan and corrections in chat in the user's language. Use show_document for the final SPEC.md when available. Leave margins empty except for genuine open questions only the user can answer. Attach each to an exact quote and ask directly in the user's language, ending with a question mark. Wait for approval.
