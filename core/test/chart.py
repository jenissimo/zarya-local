# SPDX-License-Identifier: Apache-2.0
"""The tool `chart` from the call of the model to the screen. What a chart looks like is checked in chart.lua."""
import json
import os
import re
import subprocess
import unittest

import console
import thoughts

SPEED = "month,tps\n2024-01,31.5\n2024-02,36\n2024-03,52.25\n2024-04,61\n"
PICTURE = re.compile("[┤└┄█\u2801-\u28ff\x01]")


def chart(screen):
    """The rows of the last chart, without the bar at their left."""
    lines = screen.splitlines()
    first = max(y for y, line in enumerate(lines) if line.startswith("▌ chart "))
    rows = []
    for line in lines[first + 1:]:
        if not line.startswith("▌"):
            break
        rows.append(line[2:])
    return rows


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class Chart(thoughts.Client):
    def test_from_the_last_result_to_the_screen(self):
        def reply(number, _body):
            if number == 1:
                yield "tool", "bash", {"command": "printf '%s'" % SPEED.replace("\n", "\\n")}
            elif number == 2:
                yield "tool", "chart", {"title": "Speed by month", "unit": "tok/s"}
            elif number == 3:
                yield "tool", "chart", {"data": "a,b,c\nx,1,2\n"}
            else:
                yield "content", "There it is."

        self.serve(reply)
        app = self.start(cols=100, rows=40)
        app.key("/build Draw the speed.\r")
        self.wait(app, lambda s: "DONE" in s and "There it is." in s, 20)
        screen = app.screen()
        self.assertIn("Which columns are y? Found: a (names), b (numbers), c (numbers).", screen)

        # The model reads text only, and what it has to send if a call was refused.
        drawn, refused = (self.requests[n]["messages"][-1]["content"] for n in (2, 3))
        self.assertIn("Read 4 rows of CSV: month (times), tps (numbers).", drawn)
        self.assertIn("tps: min 31.5 tok/s at 2024-01, max 61 tok/s at 2024-04, last 61 tok/s", drawn)
        self.assertLess(len(drawn), 400)
        self.assertNotRegex(drawn, PICTURE)
        self.assertIn('Send y, for example "b".', refused)
        tool = next(one for one in self.requests[0]["tools"] if one["function"]["name"] == "chart")
        self.assertLess(len(json.dumps(tool)), 1250)

        # Only the good one has a picture. It is drawn again for another width, and nothing is lost on the way back.
        def last(screen):
            top = screen[:screen.index("Which columns are y?")]
            return chart(top[:top.rindex("▌ chart")])

        wide = last(screen)
        self.assertIn("▌ chart Speed by month", screen)
        self.assertEqual(wide[0], "tps, tok/s")
        self.assertTrue(any("┤" in row and PICTURE.search(row) for row in wide) and any("61 tok/s" in row for row in wide), screen)
        axis = lambda rows: next(len(row) for row in rows if "└" in row)
        self.assertGreater(axis(wide), 80)
        app.resize(60, 40)
        self.wait(app, lambda s: "Which columns are y?" in s and 40 < axis(last(s)) < 60)
        self.assertIn("2024-04", "\n".join(last(app.screen())))
        app.resize(100, 40)
        self.wait(app, lambda s: "Which columns are y?" in s and last(s) == wide)

        # Open, a card tells what the model has read.
        app.key("\x0f")
        self.wait(app, "Read 4 rows of CSV")
        app.key("\x0f")
        self.wait(app, lambda s: "Read 4 rows of CSV" not in s and last(s) == wide)
        self.leave(app)

        # It comes back with the conversation.
        app = self.start(cols=100, rows=40, args=("-c",))
        self.wait(app, lambda s: "There it is." in s and last(s) == wide)
        self.leave(app)

    def test_drawing_in_ends_with_the_same_picture(self):
        def reply(number, _body):
            if number % 2:
                yield "tool", "chart", {"data": SPEED, "marks": '[{"at": "2024-03", "label": "new build"}]'}
            else:
                yield "content", "Ready."

        self.serve(reply)
        seen = {}
        for fx in ("calm", "full"):
            app = self.start(fx=fx, cols=80, rows=34)
            app.key("Draw.\r")
            self.wait(app, lambda s: "DONE" in s and "Ready." in s, 20)
            if fx == "full":
                self.wait(app, lambda s: chart(s) == seen["calm"], 5)
            seen[fx] = chart(app.screen())
            self.assertIn("a new build (2024-03)", seen[fx][-1])
            self.leave(app)

    def test_a_broken_paint_leaves_the_text(self):
        def reply(number, _body):
            if number == 1:
                yield "tool", "chart", {"data": SPEED}
            else:
                yield "content", "Ready."

        self.serve(reply)
        look = console.look()
        file = look / "chart.lua"
        text = file.read_text("utf-8")
        self.assertEqual(text.count("  paint = function(c, text, open)\n"), 1)
        file.write_text(text.replace("  paint = function(c, text, open)\n", "  paint = function(c, text, open)\n    error 'no ink'\n"), "utf-8", newline="\n")
        app = self.start(cols=90, rows=34, ZARYA_LUA=str(look))
        app.key("Draw.\r")
        self.wait(app, lambda s: "DONE" in s and "Ready." in s and "no ink" in s and "Read 4 rows of CSV" in s, 20)
        # The file is repaired while Zarya runs, and the card gets its picture.
        file.write_text(text, "utf-8", newline="\n")
        self.wait(app, lambda s: "Read 4 rows of CSV" not in s and any("┤" in row for row in chart(s)))
        self.leave(app)


class Plain(thoughts.Client):
    def test_without_a_screen_there_is_only_text(self):
        def reply(number, _body):
            if number == 1:
                yield "tool", "chart", {"data": SPEED, "form": "columns"}
            else:
                yield "content", "Ready."

        self.serve(reply)
        done = subprocess.run([str(console.EXE), "--json", "-p", "Draw."], cwd=self.work, env=self.env(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        said = done.stdout.decode("utf-8")
        result, = (one for one in map(json.loads, said.splitlines()) if one["type"] == "result")
        self.assertTrue(result["text"].startswith("Read 4 rows of CSV") and not result["bad"], result)
        self.assertNotRegex(said, PICTURE)
        self.assertNotIn("\\u0001", said)


if __name__ == "__main__":
    unittest.main()
