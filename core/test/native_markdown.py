# SPDX-License-Identifier: Apache-2.0
"""Exercise the standalone Markdown reader and specification annotations.

    python -B -X utf8 core/test/native_markdown.py path/to/zarya.exe

Windows ConPTY is required for the interactive cases. All files and the
scripted loopback model are isolated by the existing native console fixture.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty
from native_changes import Replies, write


DOCUMENT = """# Заголовок обзора

Первый **важный** текст и *курсив*, [ссылка](https://example.com).

## Вторая глава

Ищем уникальное_слово и `код`.
"""
SPEC = "# Проект решения\n\nСохранить все записи.\n\nПроверить результат.\n"


def model_call(key, name, args):
    return wire.http(agent.call(key, name, args))


class Markdown(unittest.TestCase):
    tearDown = fixture.Console.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish
    files = fixture.Console.files

    def setUp(self):
        fixture.Console.setUp(self)
        self.responses = Replies()
        self.work = self.work / "проект с пробелами"
        self.work.mkdir()
        self.name = "описание проекта.md"
        self.doc = self.work / self.name
        self.doc.write_text(DOCUMENT, encoding="utf8", newline="")

    def run_reader(self, name, expected=0):
        before = len(self.requests)
        done = subprocess.run([str(self.exe), "--reader", str(name)], cwd=self.work,
                              env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12)
        self.assertEqual(done.returncode, expected, (done.stdout, done.stderr))
        self.assertEqual(len(self.requests), before, "offline reader contacted the model")
        self.assertFalse(self.files(), "offline reader persisted a session")
        return done

    def test_redirected_reader_is_offline_plain_text_and_sanitizes_controls(self):
        self.doc.write_text(DOCUMENT + "\nопасно \x1b[31mкрасный\x1b[0m\x07 конец\n",
                            encoding="utf8", newline="")
        done = self.run_reader(self.name)
        text = done.stdout.decode("utf8", "strict")
        self.assertIn("Заголовок обзора", text)
        self.assertIn("важный", text)
        self.assertIn("ссылка", text)
        self.assertIn("уникальное_слово", text)
        self.assertNotIn("**", text)
        self.assertNotIn("[ссылка](", text)
        self.assertNotIn("`код`", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertGreaterEqual(len(text.splitlines()), 4)
        self.assertTrue(all(len(line) <= 88 for line in text.splitlines()), text)

    def test_reference_labels_render_offline_without_rewriting_code(self):
        self.doc.write_text(
            "[**Раздел**][ГЛАВА] [глава][] [глава] [missing]\n\n"
            "`[code][глава]`\n\n"
            "[глава]: chapters/guide.md#start \"Installation\"\n", encoding="utf8")
        text = self.run_reader(self.name).stdout.decode("utf8")
        self.assertIn("Раздел глава глава [missing]", text)
        self.assertIn("[code][глава]", text)
        self.assertNotIn("chapters/guide.md", text)

    def test_reader_rejects_unavailable_unsafe_or_nonlocal_paths(self):
        (self.work / ".env").write_text(agent.SECRET, encoding="utf8")
        (self.work.parent / "private-reader.txt").write_text(agent.SECRET, encoding="utf8")
        for name in ("../private-reader.txt", ".env", "missing.md", "./../private-reader.txt",
                     "описание проекта.md:stream", str(self.doc.resolve())):
            with self.subTest(name=name):
                result = self.run_reader(name, expected=1)
                self.assertNotIn(agent.SECRET.encode(), result.stdout + result.stderr)
                self.assertFalse(result.stdout, result.stdout)
        link = self.work / "link.md"
        try:
            os.symlink(self.work.parent / "private-reader.txt", link)
        except (OSError, NotImplementedError):
            return  # Windows may deny symlink creation without developer mode.
        result = self.run_reader(link.name, expected=1)
        self.assertNotIn(agent.SECRET.encode(), result.stdout + result.stderr)

    def test_invalid_or_oversized_input_never_emits_a_partial_document(self):
        definitions = b"".join(f"[ref{i}]: x.md\n".encode() for i in range(8193))
        for content in [definitions, b"valid\n\xff", b"# good\x00hidden", b"x" * (1024 * 1024 + 1),
                        ("# x\n\nz" + "\u0301" * 48000).encode()]:
            with self.subTest(size=len(content)):
                self.doc.write_bytes(content)
                done = self.run_reader(self.name, expected=1)
                self.assertFalse(done.stdout)

    def test_real_conpty_esc_cancels_search_before_exiting_and_restores_console(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal()
            self.expect(app, "local history")
            app.key("/reader " + self.name + "\r")
            self.expect(app, "Markdown  /  " + self.name)
            app.key("/[{}]")
            self.expect(app, "[{}]▏")
            app.key("\x1b")
            self.expect(app, "q close")
            app.key("\x1b")
            self.expect(app, "local history")
            self.finish(app)
            self.assertEqual(self.requests, [])

    def test_real_conpty_reader_navigation_search_source_and_quit(self):
        # Move the final section out of the initial viewport so searches and
        # heading navigation must actually change what is visible.
        filler = "".join(f"\nПромежуточный абзац номер {i}.\n" for i in range(90))
        self.doc.write_text("# Заголовок обзора\n\nНачало **жирное**.\n" + filler +
                            "\n## Последняя глава\n\nУникальный поиск ЖУК.\n",
                            encoding="utf8", newline="")
        import console
        observed = []
        original_feed = console.Grid.feed

        def capture(grid, data):
            observed.append(data)
            return original_feed(grid, data)

        with patch.object(console, "EXE", self.exe), patch.object(console.Grid, "feed", capture):
            app = self.terminal("--reader", self.name)
            self.expect(app, "ZARYA")
            self.expect(app, self.name)
            self.expect(app, "Начало")
            app.key("j\x1b[Bk\x1b[A")
            self.assertTrue(app.alive(), app.screen())
            app.key("/ЖУК\r")
            self.expect(app, "› Уникальный поиск ЖУК")
            app.key("b")
            self.expect(app, "› Заголовок обзора")
            app.key("n")
            self.expect(app, "› Уникальный поиск ЖУК")
            app.key("[")
            self.expect(app, "Заголовок обзора")
            app.key("b")
            self.expect(app, "› Уникальный поиск ЖУК")
            app.key("[")
            self.expect(app, "Заголовок обзора")
            app.key("]")
            self.expect(app, "Последняя глава")
            app.key("v")
            self.expect(app, "## Последняя глава")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertIn("\x1b[?1049h", "".join(observed))
            self.assertEqual(self.requests, [])
            self.assertFalse(self.files())

    def test_real_conpty_local_note_refuses_to_jump_after_source_changes(self):
        import console
        self.env["ZARYA_NO_SESSION"] = "1"
        self.doc.write_text("# Original source\n\nOrdinary paragraph.\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Original source")
            app.key("c")
            self.expect(app, "Comment")
            app.key("LOCAL-NOTE\r")
            self.expect(app, "Note kept until reader closes")
            self.doc.write_text("# Changed source\n\nOrdinary paragraph.\n", encoding="utf8")
            app.key("r")
            self.expect(app, "Document reloaded")
            app.key("a")
            self.expect(app, "LOCAL-NOTE")
            app.key("\r")
            self.expect(app, "Source changed; note not relocated")
            app.key("d")
            self.expect(app, "Note deleted")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def old_reader(self, line, turns, draft=""):
        from native_tui_restore import session_label
        note = dict(line=line, words="Unique destination.", quote="Unique destination.",
                    gone=False, whole=False, turns=turns, draft=draft, state="done",
                    options=[], read=False, to=19, **{"from": 0})
        page = dict(path=str(self.doc), line=line, words=note["words"], notes=[note])
        outside = dict(page, path=str(self.work) + "-other\\" + self.name,
                       notes=[dict(note, draft="SIBLING")])
        parent = dict(page, path=str(self.work) + "\\..\\" + self.name,
                      notes=[dict(note, draft="PARENT")])
        path = self.home / "notes" / (session_label(self.work.resolve()) + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([outside, parent, page], ensure_ascii=False), encoding="utf8")
        return path

    def test_old_reader_import_is_local_and_skips_foreign_paths(self):
        import console
        self.doc.write_text("# Start\n\nUnique destination.\n", encoding="utf8")
        old = self.old_reader(3, [[True, "QUESTION"], [False, "REPLY"]], "UNSENT")
        pages = json.loads(old.read_bytes())
        notes = pages[-1]["notes"]
        block = dict(notes[0], quote="", to=0, turns=[], draft="BLOCK")
        notes.extend([block, dict(block, draft="")])
        old.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf8")
        before = old.read_bytes()
        with patch.object(console, "EXE", self.exe):
            self.env["ZARYA_NO_SESSION"] = "1"
            app = self.terminal("--reader", self.name)
            self.expect(app, "Start")
            app.key("a")
            self.expect(app, "No notes for this document")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertFalse((self.home / "reader-blood").exists())
            del self.env["ZARYA_NO_SESSION"]
            app = self.terminal("--reader", ".\\" + self.name)
            self.expect(app, "› Unique destination.")
            app.key("a")
            for word in ("You: QUESTION", "Assistant: REPLY", "Draft: UNSENT"):
                self.expect(app, word)
            app.key("\x1b")
            self.expect(app, "› Unique destination.")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            saved, = (self.home / "reader-blood").glob("*/state.json")
            records = json.loads(saved.read_bytes())
            self.assertEqual(len(records[1]), 1)
            self.assertEqual(records[2], [[self.name, 3, 3, "Unique destination.",
                                          "You: QUESTION\nAssistant: REPLY\nDraft: UNSENT"],
                                          [self.name, 3, 3, "Unique destination.", "Draft: BLOCK"]])
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(self.requests, [])

    def test_oversize_old_discussion_is_not_truncated_or_imported(self):
        import console
        old = self.old_reader(3, [[True, "QUESTION"], [False, "x" * 4096]])
        before = old.read_bytes()
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("a")
            self.expect(app, "No notes for this document")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertFalse((self.home / "reader-blood").exists())
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(self.requests, [])

    def test_deleting_last_imported_note_does_not_repeat_import(self):
        import console
        old = self.old_reader(1, [], "OLD-DRAFT")
        before = old.read_bytes()
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "1 local notes")
            app.key("a")
            self.expect(app, "OLD-DRAFT")
            app.key("d")
            self.expect(app, "Note deleted")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("a")
            self.expect(app, "No notes for this document")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(self.requests, [])

    def test_reader_note_keeps_source_after_a_reference_definition(self):
        import console
        self.doc.write_text(
            "# Start\n\n[guide]: chapter.md\n\nSee [the guide][guide].\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Start")
            app.key("/the guide\r")
            self.expect(app, "› See the guide.")
            app.key("cREFERENCE-NOTE\r")
            self.expect(app, "Note will be saved on close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            path, = (self.home / "reader-blood").glob("*/state.json")
            _, _, notes = json.loads(path.read_bytes())
            note, = notes
            self.assertEqual(note[1:], [5, 5, "See [the guide][guide].", "REFERENCE-NOTE"])
            app = self.terminal("--reader", self.name)
            self.expect(app, "› See the guide.")
            app.key("v")
            self.expect(app, "See [the guide][guide].")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])

    def test_reader_restores_position_and_note_then_persists_deletion(self):
        import console
        self.doc.write_text("# Start\n\n" + "\n".join(f"Paragraph {i}\n" for i in range(80)) +
                            "\n# Last section\n\nUnique destination.\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Start")
            app.key("/Unique destination\r")
            self.expect(app, "› Unique destination.")
            app.key("cRESTORED-NOTE\r")
            self.expect(app, "Note will be saved on close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            paths = list((self.home / "reader-blood").glob("*/state.json"))
            self.assertEqual(len(paths), 1)
            self.assertIn(b"RESTORED-NOTE", paths[0].read_bytes())

            app = self.terminal("--reader", self.name)
            self.expect(app, "› Unique destination.")
            app.key("a")
            self.expect(app, "RESTORED-NOTE")
            app.key("d")
            self.expect(app, "Note deleted")
            app.key("\x1b")
            self.assertTrue(app.ended(4000), app.screen())

            app = self.terminal("--reader", self.name)
            self.expect(app, "› Unique destination.")
            app.key("a")
            self.expect(app, "No notes for this document")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertNotIn(b"RESTORED-NOTE", paths[0].read_bytes())
            self.assertFalse(list(paths[0].parent.glob(".tmp-*")))
        self.assertEqual(self.requests, [])
        self.assertFalse(self.files())

    def test_reader_no_session_neither_loads_nor_changes_saved_state(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("cSAVED-NOTE\r")
            self.expect(app, "Note will be saved on close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            path, = (self.home / "reader-blood").glob("*/state.json")
            saved = path.read_bytes()

            self.env["ZARYA_NO_SESSION"] = "1"
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("a")
            self.expect(app, "No notes for this document")
            app.key("cTEMPORARY-NOTE\r")
            self.expect(app, "Note kept until reader closes")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertEqual(path.read_bytes(), saved)
            self.env.pop("ZARYA_NO_SESSION")

            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("a")
            self.expect(app, "SAVED-NOTE")
            self.assertNotIn("TEMPORARY-NOTE", app.screen())
            app.key("\x1b")
            self.expect(app, "q close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
        self.assertEqual(self.requests, [])

    def test_reader_preserves_malformed_state(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("G")
            self.expect(app, "› Ищем")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            path, = (self.home / "reader-blood").glob("*/state.json")
            broken = b'{"broken":\xff\n'
            path.write_bytes(broken)
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("wUNSAVED\r")
            self.expect(app, "Note kept until reader closes")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertEqual(path.read_bytes(), broken)
        self.assertEqual(self.requests, [])

    def test_reader_does_not_overwrite_concurrent_changes(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("wFIRST\r")
            self.expect(app, "Note will be saved on close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            path, = (self.home / "reader-blood").glob("*/state.json")
            app = self.terminal("--reader", self.name)
            self.expect(app, "1 local notes")
            changed = path.read_bytes().replace(b"FIRST", b"OTHER")
            path.write_bytes(changed)
            app.key("wSECOND\r")
            self.expect(app, "Note will be saved on close")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(self.requests, [])

    def test_reader_does_not_follow_linked_state(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("G")
            self.expect(app, "› Ищем")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            path, = (self.home / "reader-blood").glob("*/state.json")
            target = self.work.parent / "unrelated-reader-state.txt"
            target.write_text("UNRELATED", encoding="utf8")
            original = path.with_name("original-state.json")
            path.rename(original)
            try:
                os.symlink(target, path)
            except (OSError, NotImplementedError):
                os.link(target, path)
            app = self.terminal("--reader", self.name)
            self.expect(app, "Заголовок обзора")
            app.key("wUNSAVED\r")
            self.expect(app, "Note kept until reader closes")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertTrue(path.samefile(target))
            self.assertEqual(target.read_text(encoding="utf8"), "UNRELATED")
            self.assertTrue(original.is_file())
        self.assertEqual(self.requests, [])

    def test_real_conpty_reload_keeps_position_and_rejects_invalid_utf8(self):
        import console
        self.doc.write_text("# First\n\nOriginal target\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Original target")
            app.key("/target\r")
            self.expect(app, "› Original target")
            self.doc.write_text("# First\n\nUpdated target\n", encoding="utf8")
            app.key("r")
            self.expect(app, "Document reloaded")
            self.assertIn("› Updated target", app.screen())
            self.doc.write_bytes(b"\xff")
            app.key("r")
            self.expect(app, "Cannot reload document")
            self.assertIn("› Updated target", app.screen())
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())

    def test_real_conpty_open_project_file_and_go_back(self):
        import console
        self.doc.write_text("# First\n\nOriginal target\n", encoding="utf8")
        (self.work / "second.md").write_text("# Second document\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Original target")
            app.key("/target\r")
            self.expect(app, "› Original target")
            app.key("osecond.md\r")
            self.expect(app, "Second document")
            app.key("o../outside.txt\r")
            self.expect(app, "Cannot open document")
            app.key("b")
            self.expect(app, "› Original target")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())

    def test_real_conpty_follow_project_link_and_reject_url(self):
        import console
        self.doc.write_text("# First\n\n[go](second.md#finish) [web](https://example.org)\n", encoding="utf8")
        (self.work / "second.md").write_text("# Other\n\n# Finish\n", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "First")
            app.key("jl\r")
            self.expect(app, "› Finish")
            app.key("b")
            self.expect(app, "› go")
            app.key("lj\r")
            self.expect(app, "Link is not an available project document")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())

    def test_real_conpty_reference_link_uses_project_policy_and_preserves_history(self):
        import console
        self.doc.write_text(
            "# Start\n\n[open][guide] [escape][outside]\n\n"
            "[guide]: second%20file.md#finish\n"
            "[outside]: %2e%2e/private.md\n", encoding="utf8")
        (self.work / "second file.md").write_text("# Other\n\n# Finish\n", encoding="utf8")
        (self.work.parent / "private.md").write_text("Outside project", encoding="utf8")
        with patch.object(console, "EXE", self.exe):
            app = self.terminal("--reader", self.name)
            self.expect(app, "Start")
            app.key("jl\r")
            self.expect(app, "› Finish")
            app.key("b")
            self.expect(app, "› open")
            app.key("lj\r")
            self.expect(app, "Link is not an available project document")
            self.assertNotIn("Outside project", app.screen())
            app.key("v")
            self.expect(app, "[open][guide]")
            self.expect(app, "[guide]: second%20file.md#finish")
            app.key("q")
            self.assertTrue(app.ended(4000), app.screen())
            self.assertEqual(self.requests, [])

    def test_project_reader_command_returns_without_starting_a_task(self):
        import console
        with patch.object(console, "EXE", self.exe):
            app = self.terminal()
            self.expect(app, "local history")
            app.key("/reader " + self.name + "\r")
            self.expect(app, "Заголовок обзора")
            app.key("q")
            self.expect(app, "local history")
            self.assertEqual(self.requests, [])
            self.finish(app)

    def test_spec_reader_comment_is_sent_only_on_explicit_send(self):
        import console
        self.responses.extend([
            model_call("draft", *write("SPEC.md", SPEC)),
            model_call("read", "read", {"path": "SPEC.md"}),
            wire.http(wire.answer("Черновик готов")),
            model_call("reread", "read", {"path": "SPEC.md"}),
            wire.http(wire.answer("Замечание получено")),
        ])
        with patch.object(console, "EXE", self.exe):
            app = self.terminal()
            self.expect(app, "local history")
            app.key("/spec Составь план\r")
            self.expect(app, "(0 notes)")
            initial_requests = len(self.requests)
            app.key("/reader\r")
            # The draft is already printed in the normal scrollback. Wait
            # for the alternate screen and the editor, not the help labels.
            self.expect(app, "Markdown  /  SPEC.md")
            app.key("c")
            self.expect(app, "Comment   ▏")
            app.key("Уточнить сроки\r")
            self.expect(app, "Note saved locally")
            app.key("q")
            self.expect(app, "(1 notes)")
            self.assertEqual(len(self.requests), initial_requests, "note was sent without /send")
            app.key("/send\r")
            self.expect(app, "Замечание получено")
            self.expect(app, "(0 notes)")
            bodies = [request[2] for request in self.requests[initial_requests:]]
            self.assertTrue(bodies)
            self.assertIn("Уточнить сроки", str(bodies[0]["messages"]))
            self.assertIn("Проект решения", str(bodies[0]["messages"]))
            app.key("/cancel\r")
            self.expect(app, "local history")
            self.finish(app)

    def test_spec_reader_uses_the_reviewed_bytes_and_exit_cannot_approve(self):
        import console
        self.responses.extend([
            model_call("draft", *write("SPEC.md", SPEC)),
            model_call("read", "read", {"path": "SPEC.md"}),
            wire.http(wire.answer("Готово")),
            model_call("reread", "read", {"path": "SPEC.md"}),
            wire.http(wire.answer("Fresh draft")),
        ])
        with patch.object(console, "EXE", self.exe):
            app = self.terminal()
            self.expect(app, "local history")
            app.key("/spec design\r")
            self.expect(app, "(0 notes)")
            initial = len(self.requests)
            (self.work / "SPEC.md").write_text("# Replacement\n", encoding="utf8")
            app.key("/reader\r")
            self.expect(app, "Markdown  /  SPEC.md")
            self.expect(app, "Сохранить все записи.")
            self.assertNotIn("Replacement", app.screen())
            app.key("r")
            self.expect(app, "Reload unavailable for this snapshot")
            self.assertNotIn("Replacement", app.screen())
            app.key("o")
            self.expect(app, "Open unavailable for this snapshot")
            app.key("q/approve\r")
            self.expect(app, "(0 notes)")
            app.key("/view 1\r")
            self.expect(app, "1 | # Проект решения")
            self.assertEqual(len(self.requests), initial)
            app.key("/approve\r")
            self.expect(app, "SPEC.md changed during review")
            self.expect(app, "Fresh draft")
            # The refreshed review clears queued input before displaying its menu.
            self.assertTrue(app.until(lambda screen: "(0 notes)" in screen.partition("# Replacement")[2], 4),
                            app.screen())
            app.key("/cancel\r")
            self.expect(app, "Spec review cancelled")
            self.finish(app)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Markdown.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
