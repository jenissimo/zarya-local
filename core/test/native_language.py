# SPDX-License-Identifier: Apache-2.0
"""Windows interface language integration with disposable loopback fixtures.

    python -B -X utf8 core/test/native_language.py path/to/zarya.exe

No model weights, external server or GPU are used.
"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import blood_chat as wire
import native_agent as agent
import native_console as fixture
import native_terminal as tty


EN = "The interface speaks English now"
RU = "Интерфейс теперь на русском"
PRIVATE = "PRIVATE-QUESTION-781D"
PUBLIC = "PUBLIC-QUESTION-781D"


class Language(unittest.TestCase):
    tearDown = wire.Chat.tearDown
    terminal = tty.ConPTY.terminal
    expect = tty.ConPTY.expect
    finish = tty.ConPTY.finish

    def setUp(self):
        fixture.Console.setUp(self)
        self.raw = []
        import console
        original = console.Grid.feed
        captured = self.raw
        def feed(grid, text):
            captured.append(text)
            return original(grid, text)
        patcher = patch.object(console.Grid, "feed", feed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def mark(self, app):
        with app.heard:
            return len("".join(self.raw))

    def fresh(self, mark):
        return "".join(self.raw)[mark:]

    def menu(self, app):
        mark = self.mark(app)
        app.key("/lang\r")
        def shown(_):
            text = self.fresh(mark)
            return all(word in text for word in ("English", "Русский", "1", "2", "0"))
        self.assertTrue(app.until(shown, 6), app.screen())

    def select(self, app, value, notice):
        mark = self.mark(app)
        app.key(value + "\r")
        self.assertTrue(app.until(lambda _: notice in self.fresh(mark), 6), app.screen())

    def scripted(self, lines, replies=(), *flags):
        before = len(self.requests)
        self.responses.extend(wire.http(wire.answer(text)) for text in replies)
        out, err = wire.Chat.client(self, "--interactive", *flags,
                                    stdin="\n".join([*lines, "/exit", ""]))
        self.assertFalse(self.responses)
        return out, err, [request[2] for request in self.requests[before:]]

    def test_direct_names_case_and_model_text_remain_unchanged(self):
        self.env["ZARYA_LANG"] = "en"
        before = agent.files(self.home)
        lines = ["/lang ru", "/lang EN", "/lang Русский", "/lang ENGLISH",
                 "/lang РУССКИЙ", "/help", "Exact question 🐈"]
        answer = "Exact model answer: кот 🐈"
        out, err, requests = self.scripted(lines, [answer], "--no-session")
        self.assertEqual(out.strip(), answer)
        self.assertGreaterEqual(err.count(RU), 3, err)
        self.assertGreaterEqual(err.count(EN), 2, err)
        self.assertIn("язык интерфейса", err.lower())
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["messages"][-1], {"role": "user", "content": "Exact question 🐈"})
        self.assertNotIn("/lang", str(requests[0]["messages"]))
        self.assertNotIn("/help", str(requests[0]["messages"]))
        self.assertEqual(agent.files(self.home), before, "--no-session wrote language or session state")

    def test_explicit_language_persists_for_next_launch(self):
        self.env["ZARYA_LANG"] = "en"
        _, err, requests = self.scripted(["/lang ru"])
        self.assertIn(RU, err)
        self.assertFalse(requests)
        setting = self.home / "interface.lang"
        self.assertEqual(setting.read_bytes(), b"ru\n")
        self.env.pop("ZARYA_LANG")
        _, err, requests = self.scripted(["/help"])
        self.assertIn("ЗАРЯ", err)
        self.assertIn("язык интерфейса", err.lower())
        self.assertFalse(requests)
        self.assertEqual(setting.read_bytes(), b"ru\n")

        _, err, requests = self.scripted(["/lang en"])
        self.assertIn(EN, err)
        self.assertEqual(setting.read_bytes(), b"en\n")
        self.assertFalse(requests)
        _, err, requests = self.scripted(["/help"])
        self.assertIn("ZARYA", err)
        self.assertNotIn("язык интерфейса", err.lower())
        self.assertFalse(requests)

    def test_unrecognized_or_linked_preference_is_not_replaced(self):
        self.env["ZARYA_LANG"] = "en"
        setting = self.home / "interface.lang"
        target = self.work / "unrelated.txt"
        target.write_bytes(b"en\n")
        for linked, data in ((False, b"xx\n"), (False, b"other\n"), (True, b"en\n")):
            with self.subTest(linked=linked, data=data):
                if linked:
                    os.link(target, setting)
                else:
                    setting.write_bytes(data)
                _, err, requests = self.scripted(["/lang ru", "/help"])
                self.assertIn("только в этом сеансе", err)
                self.assertIn("язык интерфейса", err.lower())
                self.assertFalse(requests)
                self.assertEqual(setting.read_bytes(), data)
                self.assertEqual(target.read_bytes(), b"en\n")
                self.assertEqual(setting.samefile(target), linked)
                setting.unlink()

    def test_legacy_settings_read_without_modification_and_env_has_priority(self):
        settings = self.home / "settings.json"
        original = b'{"lang":"ru","another":"keep"}\n'
        settings.write_bytes(original)
        self.env.pop("ZARYA_LANG", None)
        _, err, requests = self.scripted(["/help"], (), "--no-session")
        self.assertIn("ЗАРЯ", err)
        self.assertIn("язык интерфейса", err.lower())
        self.assertFalse(requests)
        self.assertFalse((self.home / "interface.lang").exists())
        self.assertEqual(settings.read_bytes(), original)
        self.env["ZARYA_LANG"] = "en"
        _, err, requests = self.scripted(["/help"], (), "--no-session")
        self.assertIn("ZARYA", err)
        self.assertNotIn("язык интерфейса", err.lower())
        self.assertFalse(requests)
        self.assertEqual(settings.read_bytes(), original)
        self.assertFalse((self.home / "interface.lang").exists())

    def test_environment_overrides_existing_language_file_in_both_directions(self):
        setting = self.home / "interface.lang"
        for saved, override, expected in ((b"ru\n", "en", "ZARYA"), (b"en\n", "ru", "ЗАРЯ")):
            with self.subTest(saved=saved, override=override):
                setting.write_bytes(saved)
                self.env["ZARYA_LANG"] = override
                _, err, requests = self.scripted(["/help"], (), "--no-session")
                self.assertIn(expected, err)
                self.assertFalse(requests)
                self.assertEqual(setting.read_bytes(), saved)

    def test_private_selection_never_persists_over_project_setting(self):
        self.env["ZARYA_LANG"] = "en"
        out, err, requests = self.scripted(["/lang ru", "/private", "/lang en", "/back", "/help"])
        self.assertEqual(out, "")
        self.assertIn(RU, err)
        self.assertIn(EN, err)
        self.assertIn("язык интерфейса", err.lower())
        self.assertFalse(requests)
        self.assertEqual((self.home / "interface.lang").read_bytes(), b"ru\n")

    def test_conpty_private_language_is_local_and_back_restores_project(self):
        self.env.update(ZARYA_LANG="en", ZARYA_TUI="1")
        before = agent.files(self.home)
        self.responses.extend([wire.http(wire.answer("PRIVATE-ANSWER-781D")),
                               wire.http(wire.answer("PUBLIC-ANSWER-781D"))])
        app = self.terminal("--no-session")
        self.expect(app, "ZARYA")
        app.key("/lang ru\r")
        self.expect(app, RU)
        self.expect(app, "ЗАРЯ")
        app.key("/private\r")
        self.expect(app, lambda s: "ЗАРЯ" in s and "ПРИВАТНО" in s)
        app.key("/lang English\r")
        self.expect(app, EN)
        self.expect(app, lambda s: "ZARYA" in s and "PRIVATE" in s)
        app.key(PRIVATE + "\r")
        self.expect(app, "PRIVATE-ANSWER-781D")
        app.key("/back\r")
        self.expect(app, lambda s: "ЗАРЯ" in s and "ПРИВАТНО" not in s and "PRIVATE" not in s and "›" in s)
        app.key(PUBLIC + "\r")
        self.expect(app, "PUBLIC-ANSWER-781D")
        self.assertEqual(len(self.requests), 2)
        private, project = [request[2] for request in self.requests]
        self.assertNotIn("tools", private)
        self.assertEqual(private["messages"][-1]["content"], PRIVATE)
        self.assertEqual(project["messages"][-1]["content"], PUBLIC)
        self.assertNotIn(PRIVATE, str(project["messages"]))
        for body in (private, project):
            self.assertNotIn("/lang", str(body["messages"]))
        self.finish(app)
        self.assertEqual(agent.files(self.home), before)

    def test_conpty_uses_saved_choice_when_environment_is_unset(self):
        self.env.pop("ZARYA_LANG", None)
        self.env["ZARYA_TUI"] = "1"
        setting = self.home / "interface.lang"
        for code, title in ((b"ru\n", "ЗАРЯ"), (b"en\n", "ZARYA")):
            with self.subTest(code=code):
                setting.write_bytes(code)
                app = self.terminal("--no-session")
                self.expect(app, title)
                self.finish(app)
                self.assertEqual(setting.read_bytes(), code)
        self.assertFalse(self.requests)

    def test_conpty_numbered_menu_and_cancel_preserve_language(self):
        self.env.update(ZARYA_LANG="en", ZARYA_TUI="1")
        app = self.terminal("--no-session")
        self.expect(app, "ZARYA")
        self.menu(app)
        self.select(app, "2", RU)
        self.expect(app, "ЗАРЯ")
        self.menu(app)
        self.select(app, "1", EN)
        self.expect(app, "ZARYA")
        self.select(app, "/lang ru", RU)
        self.menu(app)
        mark = self.mark(app)
        app.key("0\r")
        self.assertTrue(app.until(lambda _: "›" in self.fresh(mark), 6), app.screen())
        app.key("/help\r")
        self.expect(app, "язык интерфейса")
        self.assertEqual(len(self.requests), 0)
        self.finish(app)
        self.assertFalse((self.home / "interface.lang").exists())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Language.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
