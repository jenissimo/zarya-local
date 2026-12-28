---
description: "stand in for the user: try SPEC.md on what they would do with the thing, and repair it"
argument-hint: "<the idea in your own words>"
---
Another engineer has turned the idea below into the specification `SPEC.md`. The user will not read it, so you stand in for them. A third engineer will build from it, and what it says wrongly gets built wrongly.

<idea>
$@
</idea>

1. **Before you open `SPEC.md`.** If the idea is about files that are here, read them. Then write into `/tmp/uses.md` what you expect as this user, from the idea and from what people know of similar things:
   - every wish that is said aloud, in the user's own words;
   - at least twenty things that this user would do with the finished product in its first weeks, each with its input and the exact result. Take the usual tasks for such a thing, small and big, with features put together, with ordinary large values, and a few mistakes that people make. Work out the results with a tool where you can, not in your head.
2. **Try the specification.** Now read `SPEC.md` and go through your list. For each use follow the lines of the specification to the letter and write next to it what comes out, and by which lines. Either it is what the user expects, or it is something else, or the lines do not say. Do not wave a use through because the builder will surely do the right thing.
3. **Weigh the wishes.** For each wish: which line with a number or a check makes sure of it? Would a product that disappoints the user there still pass everything? Then the wish has no guard yet. Take the hardest thing that the idea wants and sketch in a few lines how the builder would make it with only what the specification gives. What is missing for that is a gap, although the idea does not name it.
4. **Walk the order of work.** Is the first working version really the smallest one? Does a step ask for more than the next one needs? Does a step need something that comes only later?
5. **Repair `SPEC.md`.** Where a use came out wrong or open, where a wish has no guard, where the order stumbles, change the lines, and look for other places with the same fault. When two lines contradict each other, the idea decides. Leave alone what is only different from your taste and add no feature that nobody asked for. What everyone takes for granted in such a thing, or what the idea cannot be reached without, is asked for. Keep the form of the file.

At the end say in the language of the idea what you have changed and which use or wish showed it, one line for each. Do not build the product.
