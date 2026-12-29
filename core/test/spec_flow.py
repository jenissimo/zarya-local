# SPDX-License-Identifier: Apache-2.0
"""Exercise the interactive spec workflow against a scripted loopback model."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import console


MENU = ("How should we start?", "Build now", "Write a spec", "Interview, then write a spec", "Intent · review choices")
INTENT = ("Intent · proceed with this proposal?", "Approve and build", "Revise before building")
PROPOSAL = ("content", "Newest first. Example: June before May.")
QUESTION = ("tool", "ask_user", {
    "question": "How should the list be sorted?",
    "options": [{"label": "Newest first", "about": "Show recent items first."},
                {"label": "By title", "about": "Keep an alphabetical list."}],
})
DRAFT = "# Reading list\n\nShow the items in the order chosen by the reader.\n"
WRITE = ("tool", "write", {"path": "SPEC.md", "content": DRAFT})
READ = ("tool", "read", {"path": "SPEC.md"})
REVIEWED = ("content", "Reviewed the reading list.")
BUILD = ("tool", "write", {"path": "product.txt", "content": "built"})
DONE = ("content", "Finished the fixture.")


@unittest.skipUnless(os.name == "nt", "ConPTY needs Windows")
class SpecFlow(unittest.TestCase):
    def launch(self, *replies, protect=False):
        tmp = tempfile.TemporaryDirectory(prefix="zarya-spec-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        work = base / "project"
        work.mkdir()
        self.spec = work / "SPEC.md"
        self.product = work / "product.txt"
        factory = console.ThreadingHTTPServer

        def server(*args):
            instance = factory(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(console, "ThreadingHTTPServer", server):
            def answer(i, _body):
                reply = replies[i-1] if i <= len(replies) else ("content", "Unexpected turn.")
                return reply if isinstance(reply, list) else [reply]
            url, self.requests = console.serve(answer)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("ZARYA_") or k in ("ZARYA_LUA", "ZARYA_BASH")}
        env.update({k: str(base) for k in ("USERPROFILE", "HOME", "TMP", "TEMP", "TMPDIR")})
        env.update(ZARYA_HOME=str(base / "state"), ZARYA_LANG="en", ZARYA_URL=url, ZARYA_FX="calm")
        with patch.dict(os.environ, env, clear=True):
            self.app = console.Zarya(cols=140, rows=36, cwd=work, args=("--protect",) if protect else ())
        self.addCleanup(self.close)
        self.app.ready()

    def close(self):
        if self.app.alive():
            self.app.close()
            self.app.ended()
        self.app.shut()

    def see(self, *words):
        self.assertTrue(self.app.until(lambda s: all(w in s for w in words), 12), self.app.screen())

    def quiet_key(self, key):
        # A just-opened question or reader ignores typing meant for the editor.
        time.sleep(.65)
        self.app.key(key)

    def reader(self):
        self.see("SPEC.md", "accept, do it", "Esc close")
        self.assertEqual(self.spec.read_text(encoding="utf-8"), DRAFT)
        self.assertFalse(self.product.exists())

    def test_explicit_menu_has_no_default_and_escape_leaves_build_available(self):
        self.launch(BUILD, DONE)
        self.app.key("/start Create a reading list.\r")
        self.see(*MENU)
        self.quiet_key("\r")
        self.assertFalse(self.app.until(lambda s: MENU[0] not in s, .35), self.app.screen())
        self.app.key("\x1b")
        self.assertTrue(self.app.until(lambda s: MENU[0] not in s), self.app.screen())
        self.assertEqual(self.requests, [])
        self.app.key("/build Write the word built in product.txt.\r")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.assertFalse(self.spec.exists())
        self.assertEqual(len(self.requests), 2)

    def test_ordinary_request_enters_intent_without_mode_menu(self):
        self.launch(("tool", "start_intent", {"preserve": "none"}), PROPOSAL, BUILD, DONE, BUILD, PROPOSAL)
        self.app.key("Make a reading list application.\r")
        self.see(*INTENT, PROPOSAL[1])
        self.assertIn("start_intent", self.requests[0]["messages"][0]["content"])
        self.assertIn("Intent review", self.requests[1]["messages"][-1]["content"])
        self.assertFalse(self.product.exists())
        self.quiet_key("1")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.product.unlink()
        self.app.key("Now make another file.\r")
        self.see(*INTENT)
        self.assertFalse(self.product.exists())
        self.assertEqual(len(self.requests), 6)
        self.app.key("\x1b")

    def test_build_once_then_block_a_command_before_any_side_effect(self):
        shell = ("tool", "bash", {"command": "echo wrong > early.txt"})
        self.launch(BUILD, DONE, shell, BUILD, PROPOSAL)
        self.app.key("/build Create the product.\r")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.product.unlink()
        self.app.key("Try a different approach.\r")
        self.see(*INTENT)
        self.assertFalse(self.product.with_name("early.txt").exists())
        self.assertFalse(self.product.exists())
        self.assertIn("Intent review", self.requests[3]["messages"][-1]["content"])
        self.app.key("\x1b")

    def test_inspection_can_answer_without_review(self):
        self.launch(("tool", "ls", {"path": "."}), DONE)
        self.app.key("What is in the current directory?\r")
        self.see("DONE", DONE[1])
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn(INTENT[0], self.app.screen())

    def test_intent_revises_then_approves_in_the_same_task(self):
        self.launch(BUILD, WRITE, PROPOSAL, BUILD, ("content", "Alphabetical. Example: A before Z."), BUILD, DONE)
        self.app.key("/start Create a reading list.\r")
        self.see(*MENU)
        self.quiet_key("4")
        self.see(*INTENT, PROPOSAL[1])
        self.quiet_key("\r")
        self.assertFalse(self.app.until(lambda s: INTENT[0] not in s, .35))
        self.assertFalse(self.product.exists() or self.spec.exists())
        self.assertEqual(len(self.requests), 3)
        self.quiet_key("2")
        self.see("What should change", "Type your changes")
        self.quiet_key("2 changes: sort by title, ignore case.\r")
        self.see(*INTENT, "A before Z")
        self.assertIn("2 changes: sort by title", self.requests[3]["messages"][-1]["content"])
        self.assertFalse(self.product.exists() or self.spec.exists())
        self.assertEqual(len(self.requests), 5)
        self.quiet_key("1")
        self.see("DONE", DONE[1])
        self.assertIn("approved the latest Intent", self.requests[5]["messages"][-1]["content"])
        self.assertEqual(self.product.read_text(), "built")
        self.assertFalse(self.spec.exists())

    def test_intent_model_choice_escape_keeps_project_clean(self):
        self.launch(("tool", "choose_workflow", {}), QUESTION, PROPOSAL, BUILD, DONE)
        self.app.key("Make a reading list application.\r")
        self.see(*MENU)
        self.quiet_key("4")
        self.see(*INTENT, PROPOSAL[1])
        self.assertIn("Intent review", self.requests[1]["messages"][-1]["content"])
        self.app.key("\x1b")
        self.assertTrue(self.app.until(lambda s: INTENT[0] not in s))
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(self.product.exists() or self.spec.exists())
        self.quiet_key("/build New task: write product.txt.\r")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")

    def test_intent_shortcut_cannot_approve_truncated_proposal(self):
        self.launch([PROPOSAL, ("finish", "length")], BUILD)
        self.app.key("/intent Create a reading list.\r")
        self.see("No changes approved")
        self.assertIn("Intent review", self.requests[0]["messages"][-1]["content"])
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.product.exists() or self.spec.exists())

    def test_intent_feedback_escape_never_grants_approval(self):
        self.launch(PROPOSAL, BUILD, DONE)
        self.app.key("/intent Create a reading list.\r")
        self.see(*INTENT)
        self.quiet_key("2")
        self.see("Type your changes")
        self.quiet_key("Approve and build")
        self.app.key("\x1b")
        self.assertTrue(self.app.until(lambda s: "Type your changes" not in s and "WAITING FOR YOU" not in s))
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.product.exists() or self.spec.exists())

    def test_intent_cannot_be_reset_mid_turn_with_indented_new(self):
        self.launch([("reasoning_content", "Inspecting the choices"), 1.5, BUILD], PROPOSAL)
        self.app.key("/intent Make a list.\r")
        self.see("Inspecting the choices")
        self.app.key("  /new\r")
        self.see("Commands wait for the end")
        self.see(*INTENT, PROPOSAL[1])
        self.assertFalse(self.product.exists())
        self.app.key("\x1b")

    def test_model_can_offer_but_only_operator_selects(self):
        self.launch(("tool", "choose_workflow", {}), BUILD, DONE)
        self.app.key("Make a reading list application.\r")
        self.see(*MENU)
        self.assertIn("choose_workflow", [t["function"]["name"] for t in self.requests[0]["tools"]])
        self.assertEqual(len(self.requests), 1)
        self.quiet_key("1")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.assertFalse(self.spec.exists())
        self.assertEqual(len(self.requests), 3)

    def test_autonomous_draft_refuses_questions_and_can_be_cancelled(self):
        self.launch(QUESTION, WRITE, READ, REVIEWED, BUILD, DONE)
        self.app.key("/start Create a reading list.\r")
        self.see(*MENU)
        self.quiet_key("2")
        self.reader()
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(any(m["role"] == "tool" and "autonomous" in m["content"].lower()
                            for m in self.requests[1]["messages"]))
        self.app.key("\x1b")
        self.see("Draft paused")
        self.app.key("/cancel-spec\r")
        self.see("Draft mode ended")
        self.assertEqual(len(self.requests), 4)
        self.assertFalse(self.product.exists())
        self.app.key("/build Write the word built in product.txt.\r")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.assertEqual(self.spec.read_text(encoding="utf-8"), DRAFT)
        self.assertEqual(len(self.requests), 6)

    def test_escape_in_model_menu_does_not_choose_build(self):
        self.launch(("tool", "choose_workflow", {}), BUILD, DONE)
        self.app.key("Make a reading list application.\r")
        self.see(*MENU)
        self.app.key("\x1b")
        self.see("STOPPED")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.product.exists())

    def test_escape_in_interview_never_submits_the_recommendation(self):
        marked = {**QUESTION[2], "options": [{"label": "Newest first (recommended)"}, {"label": "By title"}]}
        self.launch(("tool", "ls", {"path": "."}), ("tool", "choose_workflow", {}),
                    ("tool", "ask_user", marked), WRITE, READ, REVIEWED)
        self.app.key("Create a reading list application.\r")
        self.see(*MENU)
        self.quiet_key("3")
        self.see(QUESTION[2]["question"], "Newest first (recommended)", "By title")
        self.assertNotIn("(recommended) (recommended)", self.app.screen())
        self.app.key("\x1b")
        self.see("STOPPED")
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(self.spec.exists())

    def test_goal_cannot_skip_intent_by_writing_immediately(self):
        self.launch(BUILD, PROPOSAL)
        self.app.key("/goal Make a reading list application.\r")
        self.see(*INTENT)
        self.assertFalse(self.product.exists())
        self.app.key("\x1b")
        self.see("STOPPED")
        self.assertEqual(len(self.requests), 2)

    def test_goal_waits_for_approval_and_resumes_with_the_judge(self):
        self.launch(("tool", "choose_workflow", {}), WRITE, READ, REVIEWED, BUILD, DONE)
        self.app.key("/goal Make a reading list application.\r")
        self.see(*MENU)
        self.quiet_key("2")
        self.reader()
        self.assertEqual(len(self.requests), 4)
        self.quiet_key("a")
        self.assertTrue(self.app.until(lambda _: len(self.requests) >= 7, 12), self.app.screen())
        self.assertEqual(self.product.read_text(), "built")
        self.assertTrue(any("let the judge look" in str(m.get("content", ""))
                            for req in self.requests[6:] for m in req["messages"]))

    def test_review_suspends_and_resumes_scene(self):
        self.launch([("reasoning_content", "Planning the list"), 1.5, WRITE], READ, REVIEWED, BUILD, DONE)
        self.app.key("/spec Create a reading list.\r")
        self.see("Planning the list")
        self.app.key("\x1b[19~")
        self.see("zarya · orbit")
        self.app.key("\t")
        self.see("zarya · highway")
        self.reader()
        draft = self.requests[0]["messages"]
        self.assertTrue(any("independent reference" in str(m["content"])
                            and "black-box" in str(m["content"]) for m in draft if m["role"] == "user"))
        self.assertNotIn("zarya · highway", self.app.screen())
        self.quiet_key("a")
        self.see("zarya · highway")
        self.app.key("\x1b[19~")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.assertIn("original suite on the final revision", self.requests[3]["messages"][0]["content"])

    def test_short_draft_still_requires_a_full_read_after_a_correction(self):
        corrected = "# Reading list\n\nKeep the original order, including duplicate titles.\n"
        correction = ("tool", "write", {"path": "SPEC.md", "content": corrected})
        self.launch(WRITE, READ, correction, ("content", "Ready."), READ, REVIEWED, BUILD, DONE)
        task = "Make a short spec for a reading list. Keep duplicate titles in order."
        self.app.key("/spec " + task + "\r")
        self.see("SPEC.md", "accept, do it", "including duplicate titles")
        prompt = next(str(m["content"]) for m in self.requests[0]["messages"]
                      if m["role"] == "user" and task in str(m["content"]))
        self.assertIn("one screen", prompt)
        self.assertIn("Never drop requirements", prompt)
        self.assertIn("in one pass", prompt.lower())
        self.assertEqual(self.spec.read_text(encoding="utf-8"), corrected)
        self.assertEqual(len(self.requests), 6)
        self.assertIn("Read all of SPEC.md again", self.requests[4]["messages"][-1]["content"])
        self.assertFalse(self.product.exists())
        self.quiet_key("a")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")

    def test_return_a_whole_spec_to_chat_then_review_again(self):
        revised = "# Reading list\n\nSort all books by author.\n"
        patch = ("tool", "write", {"path":"SPEC.md", "content":revised})
        self.launch(WRITE, READ, REVIEWED,
                    [("reasoning_content", "Rechecking the proposed order"), .7, READ],
                    BUILD, patch, READ, REVIEWED, BUILD, DONE)
        self.app.key("/spec Create a reading list.\r")
        self.reader()
        self.quiet_key("d")
        self.app.key("discard_this\x1b")
        self.see("accept, do it")
        self.assertEqual(len(self.requests), 3)
        self.app.key("d")
        self.app.key("Sort by author in all views.\r")
        self.see("THINKING", "Rechecking the proposed order")
        self.assertNotIn("accept, do it", self.app.screen())
        feedback = self.requests[3]["messages"][-1]["content"]
        self.assertIn("Sort by author in all views.", feedback)
        self.assertNotIn("discard_this", feedback)
        self.see("SPEC.md", "accept, do it", "Sort all books by author")
        self.assertEqual(self.spec.read_text(encoding="utf-8"), revised)
        self.assertFalse(self.product.exists())
        self.assertEqual(len(self.requests), 8)
        self.quiet_key("a")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")

    def test_interview_and_implementation_are_separate(self):
        self.interview(protect=False)

    def test_spec_margins_drop_decision_logs_and_untranslated_questions(self):
        marks = [
            {"quote":"Reading list","text":"Я уже выбрал формат."},
            {"quote":"Reading list","text":"Which format?"},
            {"quote":"order chosen","text":"Какой порядок выбрать?"},
        ]
        self.launch(WRITE, READ, ("tool", "show_document", {"paths":["SPEC.md"], "remarks":marks}), REVIEWED)
        self.app.key("/spec Создай список книг.\r")
        self.reader()
        self.assertNotIn("Я уже выбрал", self.app.screen())
        self.assertNotIn("Which format?", self.app.screen())
        self.app.key("\x1b")
        self.see("1 remark")
        self.assertEqual(len(self.requests), 4)

    def test_ctrl_page_keys_move_between_requests_without_sending_a_draft(self):
        lines = "\n".join(f"Row number {i}" for i in range(60))
        self.launch(*[("content", f"{lines}\nEnd of response {n}") for n in range(3)])
        for n in range(3):
            self.app.key(f"User request {n}\r")
            self.see("DONE", f"End of response {n}")
        self.app.key("preserve my draft")
        self.see("preserve my draft")
        for n in (2, 1, 0):
            self.app.key("\x1b[5;5~")
            self.see(f"User request {n}", "preserve my draft")
        for n in (1, 2):
            self.app.key("\x1b[6;5~")
            self.see(f"User request {n}", "preserve my draft")
        self.app.key("\x1b[6;5~")
        self.see("End of response 2", "preserve my draft")
        self.assertEqual(len(self.requests), 3)

    def test_drag_and_escape_in_chat_without_writing_to_the_clipboard(self):
        self.launch(("content", "Выделить текст"))
        self.app.key("Show the phrase.\r")
        self.see("DONE", "Выделить текст")
        rows = self.app.screen().splitlines()
        y = next(i for i, row in enumerate(rows) if "Выделить" in row)
        x = rows[y].index("Выделить")
        before = self.app.grid.g[y][x][2]
        self.app.key(f"\x1b[<0;{x+1};{y+1}M\x1b[<32;{x+7};{y+1}M\x1b[<0;{x+7};{y+1}m")
        self.assertTrue(self.app.until(lambda _: self.app.grid.g[y][x][2] != before))
        self.app.key("\x1b")
        self.assertTrue(self.app.until(lambda _: self.app.grid.g[y][x][2] == before))
        self.assertEqual(len(self.requests), 1)

    def test_interview_with_project_protection(self):
        self.interview(protect=True)

    def interview(self, *, protect):
        self.launch(WRITE, ("tool", "ls", {"path": "."}), QUESTION, WRITE, READ, BUILD,
                    ("tool", "bash", {"command": "echo early > bypass.txt"}), REVIEWED,
                    BUILD, DONE, protect=protect)
        self.app.key("/interview Create a reading list.\r")
        self.see(QUESTION[2]["question"], "Newest first", "By title")
        self.assertFalse(self.spec.exists(), "Wrote the draft before the interview")
        self.quiet_key("By author\r")
        self.reader()
        self.assertEqual(len(self.requests), 8)
        self.assertFalse(self.spec.with_name("bypass.txt").exists())
        self.assertTrue(any(m["role"] == "tool" and "By author" in m["content"]
                            for m in self.requests[3]["messages"]))
        self.quiet_key("a")
        self.see("DONE", DONE[1])
        self.assertEqual(self.product.read_text(), "built")
        self.assertEqual(len(self.requests), 10)

    def test_escape_does_not_approve_and_a_stale_review_cannot_start_work(self):
        # The first attempted finish is premature: the agent has not reread its work.
        self.launch(WRITE, ("content", "Drafted."), READ, REVIEWED, BUILD, DONE)
        self.app.key("/spec Create a reading list.\r")
        self.reader()
        self.assertEqual(len(self.requests), 4)
        self.app.key("\x1b")
        self.see("DONE", REVIEWED[1])
        self.app.key("/gloss SPEC.md\r")
        self.reader()
        self.spec.write_text("# Replaced after review\n", encoding="utf-8")
        self.quiet_key("a")
        self.see("SPEC.md changed")
        self.assertEqual(len(self.requests), 4)
        self.assertFalse(self.product.exists())


if __name__ == "__main__":
    unittest.main()
