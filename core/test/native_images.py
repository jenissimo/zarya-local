# SPDX-License-Identifier: Apache-2.0
"""Explicit project-image attachment via local scripted SSE and Windows ConPTY.

    python -B -X utf8 core/test/native_images.py path/to/zarya.exe

No image decoder, external model or network service is used.
"""
import base64
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_live as live
import native_terminal as tty


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJZkAAAAASUVORK5CYII=")
URI = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


class NativeImages(unittest.TestCase):
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files
    stream = live.Live.stream
    opened = live.Live.opened
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams
    tearDown = live.Live.tearDown

    def setUp(self):
        live.Live.setUp(self)
        self.env["ZARYA_TUI"] = "1"
        self.image = self.work / "пример 🐈.png"
        self.image.write_bytes(PNG)

    def start(self, *flags):
        import console
        patcher = patch.object(console, "EXE", self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = self.terminal(*flags)
        self.expect(app, "›")
        return app

    def select(self, app):
        previous = app.screen().count("Image selected")
        app.key("/image " + self.image.name + "\r")
        self.expect(app, lambda screen: screen.count("Image selected") == previous + 1 and "›" in screen)

    def assert_no_saved_uri(self):
        for path in self.files():
            data = path.read_bytes()
            self.assertNotIn(URI.encode(), data)
            self.assertNotIn(base64.b64encode(PNG), data)

    def test_inline_wire_repeated_in_task_but_not_next_task_or_session(self):
        initial, after_tool, next_task = self.stream(), self.stream(), self.stream()
        app = self.start()
        self.select(app)
        self.assertFalse(self.live_requests)
        app.key("/build Describe the picture\r")
        self.opened(initial)
        row = self.live_requests[0]["messages"][-1]
        self.assertEqual(row["role"], "user")
        self.assertEqual(row["content"], [
            {"type": "text", "text": "Describe the picture"},
            {"type": "image_url", "image_url": {"url": URI}},
        ])
        # Changing the original after selection cannot change later requests.
        self.image.write_bytes(b"changed after explicit selection")
        initial.send(agent.call("inspect-image-context", "read", {"path": self.file}))
        initial.finish()
        self.opened(after_tool)
        rows = self.live_requests[1]["messages"]
        self.assertEqual(rows[-3], row)
        self.assertEqual(rows[-1]["tool_call_id"], "inspect-image-context")
        self.completed_answer(after_tool, "IMAGE-ANSWER-620")
        self.expect(app, "IMAGE-ANSWER-620")
        app.key("Follow up without an attachment\r")
        self.completed_answer(next_task, "FOLLOW-UP-621")
        self.expect(app, "FOLLOW-UP-621")
        self.assertNotIn(URI, json.dumps(self.live_requests[2], ensure_ascii=False))
        self.assertIn("Image omitted from history", str(self.live_requests[2]["messages"]))
        self.finish(app)
        self.assert_no_saved_uri()
        for path in self.files():
            self.assertIn("Describe the picture".encode(), path.read_bytes())

    def test_private_transition_and_new_discard_selected_image(self):
        private, project = self.stream(), self.stream()
        app = self.start()
        self.select(app)
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key("/image hidden-private-file.png\r")
        self.expect(app, "only at the project prompt")
        self.assertFalse(self.live_requests)
        app.key("Private question\r")
        self.completed_answer(private, "PRIVATE-REPLY-622")
        self.expect(app, "PRIVATE-REPLY-622")
        self.assertNotIn(URI, json.dumps(self.live_requests[0], ensure_ascii=False))
        self.assertNotIn("hidden-private-file", str(self.live_requests))
        app.key("/back\r")
        self.expect(app, lambda screen: "PRIVATE" not in screen and "›" in screen)
        self.select(app)
        app.key("/new\r")
        self.expect(app, lambda screen: "Image selected" not in screen and "›" in screen)
        app.key("Project question\r")
        self.completed_answer(project, "PROJECT-REPLY-623")
        self.expect(app, "PROJECT-REPLY-623")
        self.assertNotIn(URI, json.dumps(self.live_requests[-1], ensure_ascii=False))
        self.finish(app)
        self.assert_no_saved_uri()

    def test_judge_receives_same_picture_but_cannot_receive_a_lead_replacement(self):
        lead, judge, judge_report, lead_done = [self.stream() for _ in range(4)]
        app = self.start()
        self.select(app)
        second = self.work / "second-view.png"
        second.write_bytes(PNG + b"second")
        second_uri = "data:image/png;base64," + base64.b64encode(second.read_bytes()).decode("ascii")
        app.key("/goal Verify the fixture against the picture @second-view.png\r")
        self.opened(lead)
        lead.send(agent.call("judge-visual", "subagent", {"agent": "judge", "task": "forged-visual-task"}))
        lead.finish()
        self.opened(judge)
        view = self.live_requests[1]
        self.assertEqual({item["function"]["name"] for item in view["tools"]}, {"read", "ls", "find", "grep"})
        parts = view["messages"][-1]["content"]
        self.assertEqual(parts[1]["image_url"]["url"], URI)
        self.assertEqual(parts[2]["image_url"]["url"], second_uri)
        self.assertEqual(len(parts), 3)
        self.assertIn("Verify the fixture against the picture", parts[0]["text"])
        self.assertNotIn("forged-visual-task", str(view))
        judge.send(agent.call("judge-read", "read", {"path": self.file}))
        judge.finish()
        self.completed_answer(judge_report, "REACHED\nCompared the fixture and the provided picture.")
        self.assertIn(URI, str(self.live_requests[2]))
        self.completed_answer(lead_done, "VISUAL-GOAL-END-90")
        self.expect(app, "Goal confirmed by the judge.")
        self.finish(app)
        self.assert_no_saved_uri()

    def test_large_transport_is_not_counted_as_language_tokens(self):
        # A scripted endpoint checks the wire only. Decoding is server-side.
        self.env["ZARYA_CONTEXT"] = "32768"
        self.image.write_bytes(PNG + bytes(512 * 1024))
        reply = self.stream()
        app = self.start()
        self.select(app)
        app.key("/build Inspect pixels\r")
        self.completed_answer(reply, "VISION-BUDGET-793")
        self.expect(app, "VISION-BUDGET-793")
        content = self.live_requests[0]["messages"][-1]["content"]
        self.assertEqual(base64.b64decode(content[1]["image_url"]["url"].split(",")[1]), self.image.read_bytes())
        self.finish(app)
        for path in self.files():
            self.assertNotIn(b"data:image/", path.read_bytes())

    def test_denied_paths_and_bad_content_do_not_attach(self):
        bad = self.work / "not-an-image.png"
        bad.write_bytes(b"not image bytes")
        app = self.start()
        for n, name in enumerate(("../outside/hidden.txt", ".env", bad.name, "missing.png"), 1):
            with self.subTest(name=name):
                app.key("/image " + name + "\r")
                self.expect(app, lambda screen: screen.count("Cannot attach") == n and "›" in screen)
        self.assertFalse(self.live_requests)
        self.select(app)
        app.key("/image off\r")
        self.expect(app, "Image cleared")
        answer = self.stream()
        app.key("Question without image\r")
        self.completed_answer(answer, "NO-IMAGE-624")
        self.expect(app, "NO-IMAGE-624")
        self.assertEqual(self.live_requests[-1]["messages"][-1]["content"], "Question without image")
        self.finish(app)
        self.assert_no_saved_uri()

    def test_rejected_replacement_clears_old_selection_and_cannot_read_aliases(self):
        outside = self.work.parent / "outside.png"
        outside.write_bytes(PNG)
        os.link(outside, self.work / "alias.png")
        (self.work / ".hidden.png").write_bytes(PNG)
        (self.work / "large.png").write_bytes(PNG + bytes(8 * 1024 * 1024))
        app = self.start()
        self.select(app)
        for n, name in enumerate(("alias.png", ".hidden.png", "../outside.png", "large.png"), 1):
            app.key("/image " + name + "\r")
            self.expect(app, lambda screen: screen.count("Cannot attach") == n and "›" in screen)
        app.key("/image\r")
        self.expect(app, "No image selected")
        self.assertFalse(self.live_requests)
        self.finish(app)
        self.assert_no_saved_uri()

    def test_multiple_operator_mentions_and_explicit_selection_are_one_shot(self):
        second = self.work / "second cat.png"
        second.write_bytes(PNG + b"different-second-image")
        second_uri = "data:image/png;base64," + base64.b64encode(second.read_bytes()).decode("ascii")
        initial, follow, after = self.stream(), self.stream(), self.stream()
        app = self.start()
        self.select(app)
        question = '/build Inspect @"second cat.png" and @"пример 🐈.png"'
        app.key(question + "\r")
        self.opened(initial)
        content = self.live_requests[0]["messages"][-1]["content"]
        self.assertEqual(content[0]["text"], 'Inspect @"second cat.png" and @"пример 🐈.png"')
        self.assertEqual([part["image_url"]["url"] for part in content[1:]], [URI, second_uri, URI])
        second.write_bytes(b"changed after submission")
        initial.send(agent.call("read", "read", {"path": self.file}))
        initial.finish()
        self.opened(follow)
        self.assertEqual(self.live_requests[1]["messages"][-3]["content"], content)
        self.completed_answer(follow, "MENTIONS-COMPLETE-625")
        self.expect(app, "MENTIONS-COMPLETE-625")
        app.key("Next task\r")
        self.completed_answer(after, "NEXT-COMPLETE-626")
        self.expect(app, "NEXT-COMPLETE-626")
        self.assertNotIn(URI, str(self.live_requests[2]))
        self.assertNotIn(second_uri, str(self.live_requests[2]))
        self.finish(app)
        self.assert_no_saved_uri()
        for path in self.files():
            self.assertNotIn(second_uri.encode(), path.read_bytes())

    def test_mentions_in_email_code_and_private_are_not_loaded(self):
        project, private = self.stream(), self.stream()
        app = self.start()
        question = 'email alice@example.png, code `@"пример 🐈.png"` and \\@missing.png'
        app.key(question + "\r")
        self.completed_answer(project, "NO-AUTO-627")
        self.expect(app, "NO-AUTO-627")
        self.assertEqual(self.live_requests[0]["messages"][-1]["content"], question)
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key('Private @"пример 🐈.png"\r')
        self.completed_answer(private, "PRIVATE-NO-AUTO-628")
        self.expect(app, "PRIVATE-NO-AUTO-628")
        self.assertNotIn(URI, str(self.live_requests[1]))
        app.key("/back\r")
        self.expect(app, lambda screen: "PRIVATE" not in screen and "›" in screen)
        self.finish(app)
        self.assert_no_saved_uri()

    def test_template_and_model_text_cannot_attach_project_files(self):
        prompts = self.home / "prompts"
        prompts.mkdir(exist_ok=True)
        (prompts / "imagecase.md").write_text('Template @"пример 🐈.png"', encoding="utf-8")
        initial, follow = self.stream(), self.stream()
        app = self.start()
        app.key("/imagecase\r")
        self.completed_answer(initial, 'Assistant says @"пример 🐈.png"')
        self.expect(app, "Assistant says")
        content = self.live_requests[0]["messages"][-1]["content"]
        self.assertIsInstance(content, str)
        self.assertIn("пример 🐈.png", content)
        self.assertNotIn(URI, str(self.live_requests[0]))
        app.key("Plain follow-up\r")
        self.completed_answer(follow, "NO-TEMPLATE-IMAGE-631")
        self.expect(app, "NO-TEMPLATE-IMAGE-631")
        self.assertNotIn(URI, str(self.live_requests[1]))
        self.finish(app)
        self.assert_no_saved_uri()

    def test_unreadable_mention_and_excess_mentions_refuse_before_model(self):
        app = self.start()
        app.key("Inspect @../outside.png\r")
        self.expect(app, "Cannot attach mentioned images")
        self.assertFalse(self.live_requests)
        app.key(" ".join(['@"пример 🐈.png"'] * 9) + "\r")
        self.expect(app, lambda screen: screen.count("Cannot attach mentioned images") >= 2)
        self.assertFalse(self.live_requests)
        self.finish(app)

    def test_scout_does_not_receive_parent_images(self):
        lead, scout, finish = self.stream(), self.stream(), self.stream()
        app = self.start()
        app.key('/build Inspect @"пример 🐈.png"\r')
        self.opened(lead)
        lead.send(agent.call("scout-image", "subagent", {"agent": "scout", "task": "Inspect files."}))
        lead.finish()
        self.opened(scout)
        self.assertNotIn(URI, str(self.live_requests[1]))
        self.completed_answer(scout, "SCOUT-FINISHED-629")
        self.opened(finish)
        self.assertIn(URI, str(self.live_requests[2]))
        self.completed_answer(finish, "LEAD-FINISHED-630")
        self.expect(app, "LEAD-FINISHED-630")
        self.finish(app)
        self.assert_no_saved_uri()

    def test_russian_messages_on_selection_and_clear(self):
        self.env["ZARYA_LANG"] = "ru"
        app = self.start("--no-session")
        app.key("/image " + self.image.name + "\r")
        self.expect(app, "Изображение выбрано")
        app.key("/image off\r")
        self.expect(app, "Выбор изображения отменён")
        self.finish(app)
        self.assertFalse(self.live_requests)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeImages.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
