"""Scripted completions against the real headless client, Lua hooks and Bash."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from console import CORE, EXE, serve


def write(path, text):
    return ("tool", "write", {"path": path, "content": text})


def bash(command):
    return ("tool", "bash", {"command": command})


class Verification(unittest.TestCase):
    def test_intent_needs_an_operator_before_any_completion(self):
        url, requests = serve(lambda *_: [write("early.txt", "should not run")])
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "project"
            work.mkdir()
            env = {k:v for k,v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
            env.update(ZARYA_URL=url, ZARYA_LANG="en", ZARYA_LUA=str(CORE/"lua"), ZARYA_HOME=str(Path(root)/"home"))
            for task in ("/intent Make a list", "-"):
                proc = subprocess.run([str(EXE), "--json", "-p", task], input=b"  /intent\nMake a list",
                                      cwd=work, env=env, capture_output=True, timeout=10)
                self.assertEqual(proc.returncode, 2)
                self.assertIn(b"/intent requires an interactive terminal", proc.stderr)
            self.assertFalse(requests)
            self.assertFalse((work / "early.txt").exists())

    def test_short_context_caps_the_actual_request(self):
        def respond(i, body):
            if i == 1:
                return [("tool", "read", {"path": "readme.txt"}), ("context", 6200)]
            return [("content", "Done.")]
        url, requests = serve(respond)
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "project"
            work.mkdir()
            (work / "readme.txt").write_text("hi")
            env = {k:v for k,v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
            env.update(ZARYA_URL=url, ZARYA_CONTEXT="8192", ZARYA_LUA=str(CORE/"lua"),
                       ZARYA_HOME=str(Path(root)/"home"))
            proc = subprocess.run([str(EXE), "--json", "--private", "-p", "Read the file."],
                                  cwd=work, env=env, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
            self.assertEqual(len(requests), 2)
            self.assertTrue(1 < requests[0]["max_tokens"] < 8192)
            self.assertTrue(1 < requests[1]["max_tokens"] < 8192 - 6200)

    def test_summary_for_large_read_in_a_short_window(self):
        def respond(i, body):
            if i == 1:
                # The assistant turn alone exceeds the protected tail.
                return [("reasoning_content", "read " * 720), ("tool", "read", {"path": "readme.txt"}), ("context", 6200)]
            if i == 2:
                return [("content", "Keep the last line."), ("context", 7400)]
            return [("content", "Done.")]
        url, requests = serve(respond)
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "project"
            work.mkdir()
            (work / "readme.txt").write_text("first " + "word " * 2400 + " last", encoding="utf8")
            env = {k:v for k,v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
            env.update(ZARYA_URL=url, ZARYA_CONTEXT="8192", ZARYA_LUA=str(CORE/"lua"),
                       ZARYA_HOME=str(Path(root)/"home"))
            proc = subprocess.run([str(EXE), "--json", "--private", "-p", "Read the file."],
                                  cwd=work, env=env, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
            self.assertEqual(len(requests), 3)
            fold = requests[1]
            self.assertTrue(0 < fold["max_tokens"] < 1024)
            tool = next(row["content"] for row in fold["messages"] if row["role"]=="tool")
            self.assertIn("Output shortened", tool)
            self.assertIn("first", tool)
            self.assertIn("last", tool)
            self.assertIn("Keep the last line.", requests[2]["messages"][1]["content"])
            self.assertEqual([r["reasoning_effort"] for r in requests], ["xhigh", "low", "xhigh"])

    def short_run(self, window, answer, expected=0):
        url, requests = serve(answer)
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "project"
            work.mkdir()
            (work / "guide.txt").write_bytes(b"".join(
                f"Row{n:04} ".encode() + b"abc " * 23 + b"\n" for n in range(1, 311)))
            env = {k:v for k,v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
            env.update(ZARYA_URL=url, ZARYA_CONTEXT=str(window), ZARYA_LUA=str(CORE/"lua"),
                       ZARYA_HOME=str(Path(root)/"home"), ZARYA_LANG="en")
            proc = subprocess.run([str(EXE), "--json", "--private", "-p", "Read guide.txt. Remember task R17."],
                                  cwd=work, env=env, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, expected, proc.stderr[-500:])
            events = [json.loads(line) for line in proc.stdout.splitlines() if line]
            return requests, events

    def test_adaptive_result_budget_and_full_ui(self):
        for window, used, count in ((4096, 3400, 1), (8192, 3100, 1), (8192, 3100, 3), (32768, 3100, 1)):
            with self.subTest(window=window, batch=count):
                def answer(i, body):
                    if i == 1:
                        return [("tool", "read", {"path":"guide.txt", "offset":n+1})
                                for n in range(count)] + [("context", used)]
                    return [("content", "Done.")]
                requests, events = self.short_run(window, answer)
                self.assertEqual(len(requests), 2)
                results = [e["text"] for e in events if e["type"] == "result"]
                self.assertEqual(len(results), count)
                pages = [row for row in requests[1]["messages"] if row["role"] == "tool"]
                self.assertEqual(len(pages), count)
                estimated = sum(len(json.dumps(page).encode()) // 3 for page in pages)
                self.assertLess(used + estimated + requests[1]["max_tokens"], window)
                for n, page in enumerate(pages):
                    self.assertIn("Row0310", results[n])
                    lines = page["content"].splitlines()
                    self.assertTrue(lines[0].startswith(f"Row{n+1:04}"))
                    if window < 32768:
                        self.assertIn(f"offset={n + len(lines)} ", lines[-1])
                        self.assertEqual(lines[:-1], results[n].splitlines()[:len(lines)-1])
                    else:
                        self.assertEqual(page["content"], results[n])

    def test_shortened_read_cannot_overwrite_unseen_lines(self):
        def answer(i, body):
            if i == 1:
                return [("tool", "read", {"path":"guide.txt"}), ("context", 3100)]
            if i == 2:
                return [write("guide.txt", "only a preview")]
            return [("content", "No overwrite.")]
        _, events = self.short_run(8192, answer)
        self.assertEqual([e["bad"] for e in events if e["type"] == "result"], [False, True])

    def test_a_4k_summary_can_borrow_space_from_schemas(self):
        def answer(i, body):
            if i == 1:
                return [("reasoning_content", "abc " * 350), ("tool", "read", {"path":"guide.txt"}), ("context", 3800)]
            if i == 2:
                return [("content", "Continue with the unread lines.")]
            return [("content", "Done.")]
        requests, events = self.short_run(4096, answer)
        self.assertEqual(len(requests), 3)
        self.assertNotIn("tools", requests[1])
        self.assertEqual(requests[0]["tools"], requests[2]["tools"])
        self.assertIn("Row0001", str(requests[1]["messages"]))
        self.assertIn("Continue with the unread lines.", str(requests[2]["messages"]))
        self.assertEqual([e["notes"] for e in events if e["type"] == "fold"], ["Continue with the unread lines."])

    def test_length_at_32k_preserves_the_read(self):
        def answer(i, body):
            if i == 1:
                return [("reasoning_content", "abc " * 3300), ("tool", "read", {"path":"guide.txt"}), ("context", 25000)]
            if body["reasoning_effort"] == "low":
                return [("content", "Unfinished draft"), ("finish", "length")]
            return [("content", "Done.")]
        requests, _ = self.short_run(32768, answer)
        self.assertEqual(len(requests), 3)
        self.assertIn("Row0001", str(requests[-1]["messages"]))
        self.assertNotIn("Unfinished draft", str(requests[-1]["messages"]))

    @staticmethod
    def long_read(offset=1):
        return [("reasoning_content", "read " * 720), ("tool", "read", {"path":"guide.txt", "offset":offset}),
                ("context", 6200)]

    def test_incomplete_notes_never_replace_the_conversation(self):
        for failure in ("length", "partial", "cutoff", "disconnect", "recover", "oversize"):
            with self.subTest(failure=failure):
                def answer(i, body):
                    if i == 1:
                        return self.long_read()
                    if body.get("reasoning_effort") == "low" and i <= 3:
                        if failure == "recover" and i == 3:
                            return [("content", "Resume at Row0050.")]
                        if failure in ("recover", "disconnect"):
                            return [("content", "BROKEN"), ("break",)]
                        if failure == "oversize":
                            return [("content", "oversize " * 1900)]
                        if failure == "cutoff":
                            return [("reasoning_content", "reasoning " * 200), ("content", "BROKEN")]
                        if failure == "partial":
                            return [("content", "BROKEN"), ("finish", "length")]
                        return [("reasoning_content", "thinking"), ("finish", "length")]
                    return [("content", "Done.")]
                requests, events = self.short_run(8192, answer)
                self.assertEqual(len(requests), 4 if failure in ("disconnect", "recover") else 3)
                self.assertEqual(requests[1]["reasoning_effort"], "low")
                last = requests[-1]["messages"]
                self.assertIn("R17", str(last))
                self.assertNotIn("BROKEN", str(last))
                self.assertNotIn("could not be written", str(last))
                folds = [e["notes"] for e in events if e["type"] == "fold"]
                if failure == "recover":
                    self.assertIn("Resume at Row0050.", str(last))
                    self.assertEqual(folds, ["Resume at Row0050."])
                else:
                    self.assertEqual(folds, [""])
                    self.assertIn("Row0001", str(last))
                    self.assertEqual(next(m for m in last if m["role"] == "assistant")["tool_calls"][0]["id"],
                                     next(m for m in last if m["role"] == "tool")["tool_call_id"])

    def test_repeated_calls_across_folds_stop_but_paging_continues(self):
        for paging in (False, True):
            with self.subTest(paging=paging):
                turns = 0
                def answer(i, body):
                    nonlocal turns
                    if body["reasoning_effort"] == "low":
                        return [("content", "Task in progress.")]
                    turns += 1
                    if turns > 10:
                        return [("content", "All done.")]
                    return self.long_read(turns if paging else 1)
                _, events = self.short_run(8192, answer, expected=0 if paging else 1)
                self.assertGreaterEqual(sum(e["type"] == "fold" for e in events), 2)
                if paging:
                    self.assertEqual(turns, 11)
                else:
                    self.assertLess(turns, 10)
                    self.assertIn("without progress", events[-1]["trouble"])

    def test_mixed_revisits_across_folds_distinguish_fresh_ranges(self):
        for stalled, offsets in ((True, [1, 2, 1, 0, 2, 2, 1, 0, 1, 2, 0, 1]),
                                 (False, [1, 2, 1, 0, 2, 4, 1, 5, 0, 6, 1, 7])):
            with self.subTest(stalled=stalled):
                turns = 0
                def answer(i, body):
                    nonlocal turns
                    if body["reasoning_effort"] == "low":
                        return [("content", "The lookup is in progress.")]
                    if turns >= len(offsets):
                        return [("content", "Done.")]
                    offset = offsets[turns]
                    turns += 1
                    call = self.long_read(offset)
                    if not offset:
                        call[1] = ("tool", "grep", {"path":"guide.txt", "pattern":"Row0002"})
                    return call
                _, events = self.short_run(8192, answer, expected=1 if stalled else 0)
                self.assertGreaterEqual(sum(e["type"] == "fold" for e in events), 3)
                if stalled:
                    self.assertLess(turns, len(offsets))
                    self.assertIn("without progress", events[-1]["trouble"])
                else:
                    self.assertEqual(turns, len(offsets))

    def run_case(self, prompt, files, turns, *, python_env=None):
        def respond(i, _body):
            # If a review unexpectedly loops, let it end and fail the count below.
            return turns[i - 1] if i <= len(turns) else [("content", "Nothing changed.")]

        with tempfile.TemporaryDirectory(prefix="zarya-verification-") as root:
            work = Path(root) / "work"
            work.mkdir()
            for name, content in files.items():
                path = work / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(content.encode("utf-8"))
            url, requests = serve(respond)
            env = {k: v for k, v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
            if python_env is not None:
                env = {k: v for k, v in env.items() if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")}
                env.update(python_env)
            env.update(ZARYA_URL=url, ZARYA_LUA=str(CORE / "lua"), ZARYA_HOME=str(Path(root) / "home"))
            proc = subprocess.run([str(EXE), "--json", "--private", "-p", prompt],
                                  cwd=work, env=env, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
            events = [json.loads(line) for line in proc.stdout.splitlines() if line]
            self.assertEqual(events[-1]["type"], "end")
            self.assertIsNone(events[-1]["trouble"])
            messages = [req["messages"][-1] for req in requests]
            self.assertEqual(len(messages), len(turns),
                             [(m["role"], m["content"][:160]) for m in messages])
            return messages, [event for event in events if event["type"] == "result"]

    @unittest.skipUnless(os.name == "nt", "Windows pipe encoding")
    def test_nested_python_pipes_are_utf8_in_bash_and_argv(self):
        # The inner pipe is decoded by the test runner before Zarya sees it.
        script = r'''import subprocess, sys
text = "Ошибка · 試験 🌅"
cmd = [sys.executable, "-c", "import sys; print(sys.argv[1]); print(sys.argv[1], file=sys.stderr)", text]
raw = subprocess.run(cmd, capture_output=True, check=True)
assert raw.stderr.strip() == text.encode("utf-8"), (sys.stdout.encoding, raw.stderr)
for options in ({"encoding": "utf-8"}, {"text": True}):
    child = subprocess.run(cmd, capture_output=True, check=True, **options)
    assert child.stdout.strip() == child.stderr.strip() == text
print(text)
'''
        direct = ("tool", "bash", {"argv": [sys.executable, "probe.py"]})
        for config in ({}, {"PYTHONIOENCODING": "utf-8"}):
            with self.subTest(config=config):
                _, results = self.run_case("Read the diagnostic.", {"probe.py": script},
                    [[direct], [bash("python probe.py")], [("content", "Read.")]], python_env=config)
                self.assertEqual(len(results), 2)
                for result in results:
                    self.assertFalse(result["bad"], result["text"])
                    self.assertIn("Ошибка · 試験 🌅", result["text"])

    @unittest.skipUnless(os.name == "nt", "Windows pipe encoding")
    def test_explicit_python_encoding_is_preserved(self):
        script = """import os, sys
print(os.environ.get('PYTHONUTF8', 'unset'), sys.stdout.encoding)
"""
        for config, expected in (({"PYTHONUTF8": "0"}, "0 "),
                                 ({"PYTHONIOENCODING": "cp1251:strict"}, "unset cp1251")):
            with self.subTest(config=config):
                probe = ("tool", "bash", {"argv": [sys.executable, "-c", script]})
                _, results = self.run_case("Check the environment.", {},
                    [[probe], [("content", "Read.")]], python_env=config)
                self.assertFalse(results[0]["bad"], results[0]["text"])
                self.assertIn(expected, results[0]["text"])

    def test_preservation_against_a_real_interrupted_update(self):
        # Exercise the actual argv path. Only the disposable workspace contains this data.
        product = """from pathlib import Path
def update(chunks):
    dst = Path("committed")
    stage = dst.with_suffix(".stage")
    with stage.open("wb") as out:
        for chunk in chunks:
            out.write(chunk)
    stage.replace(dst)
"""
        probe = """from pathlib import Path
from runpy import run_path
update = run_path("product.py")["update"]
dst = Path("committed")
dst.write_bytes(b"previous")
class Interrupted(Exception):
    pass
def chunks():
    yield b"partial"
    raise Interrupted()
try:
    update(chunks())
except Interrupted:
    assert dst.read_bytes() == b"previous", "lost previous state"
else:
    raise AssertionError("fault never reached the caller")
update([b"new", b" state"])
assert dst.read_bytes() == b"new state"
print("reopened previous state and retried")
"""
        marker = "The last committed contents remain readable after an interrupted update."
        happy = """from runpy import run_path
from pathlib import Path
run_path("product.py")["update"]([b"first"])
assert Path("committed").read_bytes() == b"first"
print("1 check passed")
"""
        script = ("tool", "bash", {"argv": [sys.executable, "-I", "probe.py"],
                                   "preservation_check": "Interrupt after one chunk, reopen and compare, then retry."})
        messages, results = self.run_case(
            "Implement the update operation.", {"probe.py": probe},
            [[("tool", "write", {"path": "product.py", "content": product, "preserve": marker})],
             [("tool", "bash", {"argv": [sys.executable, "-I", "-c", happy]})],
             [("content", "The normal update passed.")],
             [script],
             [("content", "An interrupted update kept the previous state. The retry passed.")]],
        )
        self.assertEqual([r["bad"] for r in results], [False, False, False])
        self.assertIn("preservation_check", messages[3]["content"])
        self.assertEqual(results[-1]["exit"], 0)
        self.assertIn("reopened previous state and retried", results[-1]["text"])

    def test_failed_preservation_check_can_be_repaired_and_retried(self):
        probe = """set -eu
printf previous > committed
status=0
bash product.sh interrupt || status=$?
test "$status" = 17
if ! grep -qx previous committed; then echo 'lost previous state'; exit 1; fi
bash product.sh retry
grep -qx complete committed
echo '1 check passed'
"""
        product = """set -eu
printf partial > committed
if [ "$1" = interrupt ]; then exit 17; fi
printf complete > staged
mv staged committed
"""
        script = ("tool", "bash", {"command": "bash probe.sh",
                                   "preservation_check": "Interrupt the first write and verify the previous state."})
        messages, results = self.run_case(
            "Verify the update and repair any data loss.", {"probe.sh": probe, "product.sh": product},
            [[script], [("content", "The first attempt failed.")],
             [("tool", "edit", {"path": "product.sh", "preserve": "Keep the previous version on interruption.",
                                "edits": [{"oldText": "printf partial > committed", "newText": "printf partial > staged"}]})],
             [script], [("content", "Verified preservation after repair.")]],
        )
        self.assertEqual([r["bad"] for r in results], [True, False, False])
        self.assertIn("lost previous state", results[0]["text"])
        self.assertIn("preservation_check", messages[2]["content"])
        self.assertIn("1 check passed", results[-1]["text"])

    def test_unexpected_error_in_truncated_baseline_then_red_and_green(self):
        # Head hides the exit status and the unittest summary, as in a real run.
        runner = r"""if grep -q 'x = 1' x.py; then
    printf '.\nRan 1 test in 0.01s\nOK\n'
    exit 0
elif grep -q 'x + 1' tests/test_x.py; then
    printf 'E\nERROR: test_x (test_x.Test.test_x)\nTypeError\nRan 1 test in 0.01s\nFAILED (errors=1)\n'
else
    printf 'F\nFAIL: test_x (test_x.Test.test_x)\nAssertionError\nRan 1 test in 0.01s\nFAILED (failures=1)\n'
fi
exit 1
"""
        test = "import unittest\nfrom x import x\nclass Test(unittest.TestCase):\n    def test_x(self):\n"
        messages, results = self.run_case(
            "Исправь x, добавь регрессионный тест и проверь его на исходной и исправленной версии.",
            {"x.py": "x = None\n", "test.sh": runner},
            [
                [write("tests/test_x.py", test + "        self.assertEqual(x + 1, 2)\n")],
                [bash("bash test.sh 2>&1 | head -n 2")],
                [write("tests/test_x.py", test + "        self.assertEqual(x, 1)\n")],
                [bash("bash test.sh")],
                [("tool", "edit", {"path":"x.py", "edits":[{"oldText":"x = None", "newText":"x = 1"}]})],
                [bash("bash test.sh")],
                [("content", "The regression failed on the original version and passes after the fix.")],
            ],
        )
        self.assertEqual([r["bad"] for r in results], [False, False, False, True, False, False])
        self.assertIn("ERROR: test_x", results[1]["text"])
        self.assertNotIn("FAILED (errors=", results[1]["text"])
        self.assertIn("unexpected error", messages[2]["content"].lower())
        self.assertIn("FAILED (failures=1)", results[3]["text"])
        self.assertIn("OK", results[5]["text"])
        self.assertNotIn("unexpected error", messages[4]["content"].lower())
        self.assertEqual([i for i, m in enumerate(messages) if m["role"] == "user"], [0, 1, 2])
        self.assertTrue(messages[2]["content"].startswith("[Zarya host feedback]"))

    def test_focused_repair_still_needs_original_suite(self):
        # The test program is local. Its first run is deliberately expensive.
        script = """if ! grep -q ready product; then
    if [ "$1" = all ]; then sleep 2.1; fi
    echo '1 check failed'
    exit 1
fi
if [ "$1" = all ]; then echo '3 checks passed'; else echo '1 check passed'; fi
"""
        all_cases, one = bash("bash check.sh all"), bash("bash check.sh one")
        messages, results = self.run_case(
            "Fix the product and run all checks.", {"check.sh": script},
            [[write("product", "broken\n")], [all_cases], [one],
             [("tool", "edit", {"path": "product", "edits": [{"oldText": "broken", "newText": "ready"}]})],
             [one], [("content", "Focused case passes.")], [all_cases], [("content", "All passed.")]],
        )
        self.assertEqual([r["bad"] for r in results], [False, True, True, False, False, False])
        self.assertIn("minimal reproducer", messages[2]["content"])
        self.assertTrue(messages[2]["content"].startswith("[Zarya host feedback]"))
        self.assertNotIn("minimal reproducer", results[1]["text"])
        self.assertIn("original failed selection", messages[5]["content"])
        self.assertIn("narrower pass", messages[6]["content"])
        self.assertIn("3 checks passed", results[-1]["text"])

    def test_persistent_failure_prompts_once(self):
        messages, results = self.run_case(
            "Fix x.py and run the tests.",
            {"test.sh": r"printf 'F\nRan 1 test in 0.01s\nFAILED (failures=1)\n'; exit 1" + "\n"},
            [
                [write("x.py", "x = 0\n")],
                [bash("bash test.sh")],
                [("content", "Done.")],
                [bash("bash test.sh")],
                [("content", "The same test still fails. The fix is incomplete.")],
            ],
        )
        self.assertEqual([r["bad"] for r in results], [False, True, True])
        self.assertEqual([i for i, m in enumerate(messages) if m["role"] == "user"], [0, 3])

    def test_text_is_not_executed_and_a_real_call_can_follow(self):
        raw = ('<atem:function_calls>\n<atem:invoke name="write.path">ghost.txt'
               '</atem:parameter>\n</atem:invoke>\n</atem:function_calls>')
        messages, results = self.run_case(
            "Read expected.txt.",
            {"expected.txt": "eleven"},
            [[("content", raw)], [("tool", "read", {"path": "expected.txt"})], [("content", "eleven")]],
        )
        self.assertEqual(len(results), 1)
        self.assertIn("eleven", results[0]["text"])
        self.assertIn("No tool was run", messages[1]["content"])
        self.assertEqual(messages[1]["role"], "user")
        _, results = self.run_case("Quote literal XML.", {}, [[("content", raw)]])
        self.assertFalse(results)

    def test_clean_red_green_does_not_restart_general_review(self):
        edits = [write("tests/test_a.py", "assert a == 1\n")]
        edits.extend(("tool", "read", {"path": "a.py", "limit": n}) for n in range(1, 13))
        messages, results = self.run_case(
            "Repair a.py. Add a regression and run the tests.",
            {"a.py": "a=0", "test.sh": "if grep -q 'a=0' a.py; then echo AssertionError; echo '1 failed'; exit 1; fi; echo '1 passed'\n"},
            [edits, [bash("bash test.sh")], [write("a.py", "a=1")], [bash("bash test.sh")], [("content","Verified.")]],
        )
        self.assertTrue(results[-3]["bad"])
        self.assertFalse(results[-1]["bad"])
        self.assertEqual([i for i, m in enumerate(messages) if m["role"] == "user"], [0, 1])
        self.assertTrue(messages[1]["content"].startswith("[Zarya host feedback]"))

    def test_long_task_gets_one_audit_after_a_successful_demo(self):
        setup = [write("x.py", "x = 42\n")]
        setup.extend(("tool", "read", {"path": "x.py", "limit": n}) for n in range(1, 14))
        messages, results = self.run_case(
            "Implement x.py and verify the example output with bash ./smoke.sh.",
            {"smoke.sh": "grep -q 'x = 42' x.py && echo 'example output: 42'\n"},
            [
                setup,
                [bash("bash ./smoke.sh")],
                [("content", "Implemented x.py. The example prints 42.")],
                [bash("bash ./smoke.sh")],
                [("content", "Verified the example again. It prints 42.")],
            ],
        )
        self.assertEqual(len(results), 16)
        self.assertFalse(any(r["bad"] for r in results))
        for index in (14, 15):
            self.assertIn("example output: 42", results[index]["text"])
        self.assertEqual([i for i, m in enumerate(messages) if m["role"] == "user"], [0, 3])

    def test_length_cutoff_fails_only_after_retries_are_exhausted(self):
        for partial, recovered in (("", False), ("Half", False), ("Half", True)):
            with self.subTest(partial=partial, recovered=recovered), tempfile.TemporaryDirectory() as root:
                def respond(i, _body):
                    if recovered and i == 3:
                        return [("content", "Complete.")]
                    return [("content", partial), ("finish", "length")]

                url, requests = serve(respond)
                work = Path(root) / "project"
                work.mkdir()
                env = {k: v for k, v in os.environ.items() if not k.startswith("ZARYA_") or k == "ZARYA_BASH"}
                env.update(ZARYA_URL=url, ZARYA_LUA=str(CORE / "lua"), ZARYA_CONTEXT="8192",
                           ZARYA_HOME=str(Path(root) / "home"))
                proc = subprocess.run([str(EXE), "--json", "--private", "-p", "Give a short answer."],
                                      cwd=work, env=env, capture_output=True, timeout=30)
                self.assertEqual(len(requests), 3, proc.stderr[-500:])
                events = [json.loads(line) for line in proc.stdout.splitlines() if line]
                self.assertEqual(events[-1]["type"], "end")
                if recovered:
                    self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
                    self.assertIsNone(events[-1]["trouble"])
                    self.assertEqual([e["text"] for e in events if e["type"] == "answer"][-1], "Complete.")
                else:
                    self.assertEqual(proc.returncode, 1)
                    self.assertIn("max_tokens", events[-1]["trouble"])
                    self.assertIn(b"max_tokens", proc.stderr)


if __name__ == "__main__":
    unittest.main()
