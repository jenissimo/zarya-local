---
description: "turn an idea into SPEC.md: decisions, promises with numbers and tools that check them"
argument-hint: "<the idea in your own words>"
---
Turn this idea into a specification, `SPEC.md`. Write no code of the product yet.

<idea>
$@
</idea>

Someone who knows neither the idea nor this conversation will build from `SPEC.md` alone. Others will judge the result by what a user of such a thing expects. Whatever the file leaves open, the builder guesses. Whatever it says wrongly gets built wrongly.

The mode is autonomous unless the host explicitly selects interview mode. Do not call choose_workflow while drafting.

**Interview mode only.** Examine the project with ls, find, grep or read if you have not already done so during this task. Check for existing decisions. Before writing, use ask_user for one to four consequential choices about the user experience, scope or acceptance criteria. Ask one at a time in the user's language. Give two to four distinct options with concrete tradeoffs, the recommended one first. Adjust to each reply, including free text. Skip questions answered by the project or earlier replies. If everything seems settled, confirm the most consequential assumption once. Record the decisions in the specification. When revising a written draft use the reader comments and the answers already given.

In autonomous mode resolve open choices yourself. During interactive review, shell commands and subagents are disabled. Inspect with ls, find, grep and read. Only the root SPEC.md can be written or edited. Keep it concise enough to read in one call.

Work in this order.

1. **What is asked.** Everything the idea says is fixed, its examples too: go through them piece by piece and note what each piece shows. If the idea is about files that are here, read them. Then answer for yourself: what does the user want to hold in their hands, and what would make them say "not that" although nothing is broken?
2. **What is open.** Walk through the life of the thing: how it is started, every kind of input, every kind of value or state, every two features that can meet, the exact look of every result. Then the edges: nothing, one, very many, very deep, the same twice, itself inside itself, malformed, missing. At each place ask whether two good builders would do the same. Where they would not, decide. Take what people know from similar things, and the simpler of two equal ways. Respect all interview answers and choose the remaining details yourself.
3. **What nobody says aloud.** People do not ask for it and are angry when it is missing: it never crashes or hangs, whatever it is given. A mistake of the user is answered with what is wrong and where. Long work does not eat the memory. It is fast enough on a real load. Give each of these a number that can be measured.
4. **How the builder finds their own mistakes.** Design two to four tools for this very product, to be built before or together with it. For each: which mistake it catches that a look at the result misses, the command, what it prints, when to run it. They need a source of truth that is not the product itself: answers worked out by hand from this specification, a slow and simple second version, rules that hold for every input, the same thing done in two ways. Random inputs find what nobody thinks of, when a failure is then cut down to a few lines. The numbers of point 3 need something that measures them. What is meant for the eye needs a picture or a dump that the builder can read. One command builds everything and runs all of them, and says in a few lines what is broken.
5. **The order of work.** First the workplace: where the files lie, the build, the tools of point 4 with their one command, and whatever else spares the builder the same work by hand. At this point the command runs and reports that everything is still missing. Then the smallest version that works from end to end, then what is added, and what has to pass after each step. A step says what has to work, not by which means: the builder may take any road there, helpers that are thrown away later included. A part that only leads to the product and is then done with gets no more promises than the next step needs of it. Between two steps the builder looks back, and `SPEC.md` has to tell them so: which mistake did the checks let through, what was looked for by hand, which commands were typed again and again? Each answer becomes a check or a script in the workplace before the next step begins.

`SPEC.md` holds the thing in two sentences, its behaviour by topic with short examples and their exact results, the limits with their numbers, the tools, the order of work, and last the choices that you made for the user. One fact per line, exact words, no reasons unless the builder needs them. Leave out what every good builder does anyway, and how it works inside unless the user can notice it. One to three pages are usual.

Write `SPEC.md` in English, whatever the language of the idea: it is for the builder. Keep the user's own names and examples as they are, and where a translation could lose something, put their words next to it. In which language the product speaks to its user is a separate decision. What programmers use, like a compiler, a library or a command line tool, speaks English. Everything else speaks the language of the idea. If the idea says otherwise, that counts. Name the language in the file.

When it is written, read it as the builder. Work out every example of the idea by your rules alone and write its result down line by line, value by value, before you look at the one that the idea shows. Where the two differ, a rule is wrong. Repair what contradicts itself and what can still be read in two ways.

Then read the specification once more, as if another engineer had written it. Before you open it, read the idea and write down for yourself what this user wants, what they will do with it on an ordinary day, and which of their wishes they said aloud. Then read `SPEC.md` three times.

1. **As the user.** Picture a builder who follows every line to the letter, always in the cheapest way, and does nothing beyond it. What does the user hold in their hands? Where does it disappoint them, get in the way of ordinary use, or lack what they showed or take for granted? A wish they said aloud weighs most: would a product that fails it still pass every number in the specification? Hold the numbers against what the user could take today instead, and measure that when you can.
2. **As the builder.** Where do you have to guess? Which two lines cannot both be true? Take the features in pairs and the values to their extremes and follow the lines word by word: what happens then?
3. **As the mistake.** Which mistakes are the easiest to make in this product and the hardest to see? Look for each of them in the tools and the tests that the specification plans. Which one passes them all?

Write the findings down first, at most ten, the worst first. For each one: the words of the specification or "missing", an example of what goes wrong, and the line you would write there. A choice that is only different is not a finding, and neither is style or a feature that nobody asked for. If only three things matter, write three. Take each finding back to the idea and decide. Where it is right, repair the specification, and look for other places with the same fault. Where a repair would bring in what the user did not ask for, leave it.

Immediately after writing SPEC.md, read it in full with the read tool. Use the exact text from that read when editing. Check the actual text against the request, interview decisions, and measurable acceptance criteria. Repair any remaining gaps and read the final version again.

At the end tell me, in the language of the idea, what will be built and what the second reading found. Use show_document for the final SPEC.md when available. Leave the margins empty unless there is a genuine unresolved question only I can answer. Address each such question directly to me in the language of my original request (Russian for a Russian request), end with a question mark and attach it to the relevant quote. Do not leave yourself notes, restate decisions or ask about choices already settled in the interview. Put your own review findings in the chat summary. Do not start to build it.
