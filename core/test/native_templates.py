# SPDX-License-Identifier: Apache-2.0
"""Offline interactive prompt and skill expansion with a loopback model.

    python -B -X utf8 core/test/native_templates.py path/to/zarya.exe

The client runs in disposable project and home directories. No project-supplied
file is trusted as a template, and no external model or network is used.
"""
import json
import os
from pathlib import Path
import re
import sys
import unittest

import blood_chat as wire
import native_agent as agent

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ("plan", "spec-review")
NEEDS_SUBAGENT = ("check", "implement", "implement-and-review", "scout-and-plan")
SKILLS = ("fix-bug", "review-code")


def body(path):
    text = path.read_text(encoding="utf-8")
    # core/src/core.lua strips optional YAML front matter and outer whitespace.
    return re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", text, count=1, flags=re.S).strip()


def expand(text, args):
    # One substitution pass prevents $-expressions in arguments from being
    # interpreted again as template syntax.
    words = re.findall(r"[^ \t\r\n\v\f]+", args)
    pattern = r"\$\{@:-(.*?)\}|\$ARGUMENTS|\$@|\$(\d)"
    def replace(match):
        if match.group(1) is not None:
            return args if args else match.group(1)
        if match.group(2) is not None:
            number = int(match.group(2))
            return words[number - 1] if 1 <= number <= len(words) else ""
        return args
    return re.sub(pattern, replace, text)


class Templates(unittest.TestCase):
    setUp = agent.NativeAgent.setUp
    tearDown = agent.NativeAgent.tearDown

    def run_lines(self, *lines):
        start = len(self.requests)
        wire.Chat.client(self, "--interactive", "--no-session", stdin="\n".join((*lines, "/exit", "")))
        return [item[2] for item in self.requests[start:]]

    def one_user(self, command):
        requests = self.run_lines(command)
        self.assertEqual(len(requests), 1, requests)
        users = [m["content"] for m in requests[0]["messages"] if m.get("role") == "user"]
        self.assertEqual(len(users), 1)
        return users[0]

    def prompt(self, name, content, *, home=True):
        folder = (self.home if home else self.work) / "prompts"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + ".md")
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def skill(self, name, content, *, home=True):
        folder = (self.home if home else self.work) / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "SKILL.md"
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def test_builtin_prompts_expand_once_as_one_user_message(self):
        args = "тест 猫 $1 ${@:-injected}"
        for name in PROMPTS:
            with self.subTest(name=name):
                sent = self.one_user("/" + name + " " + args)
                self.assertEqual(sent, expand(body(ROOT / "prompts" / (name + ".md")), args))

    def test_builtin_subagent_prompts_refuse_locally(self):
        for name in NEEDS_SUBAGENT:
            with self.subTest(name=name):
                start = len(self.requests)
                out, err = wire.Chat.client(self, "--interactive", "--no-session",
                                             stdin="/" + name + " example\n/exit\n")
                self.assertIn("subagent", (out + err).lower())
                self.assertEqual(len(self.requests), start)

    def test_builtin_skills_have_stable_builtin_folder(self):
        for name in SKILLS:
            with self.subTest(name=name):
                sent = self.one_user("/skill:" + name + " подробности 猫")
                self.assertEqual(sent, '<skill name="' + name + '" folder="builtin:skills/' + name + '">\n'
                                 + body(ROOT / "skills" / name / "SKILL.md") + '\n</skill>\n\nподробности 猫')

    def test_custom_prompt_override_substitution_and_empty_default(self):
        text = "---\ndescription: fixture\n---\nA=$@ B=$ARGUMENTS C=$1 D=$2 E=$3 F=${@:-fallback}"
        self.prompt("plan", text)
        args = "один $1-${@:-injected}"
        expected = expand(body(self.home / "prompts" / "plan.md"), args)
        self.assertEqual(self.one_user("/plan " + args), expected)
        self.assertEqual(self.one_user("/plan"), expand(body(self.home / "prompts" / "plan.md"), ""))
        self.prompt("custom_1", "TEXT ${@:-fallback} $1")
        self.assertEqual(self.one_user("/custom_1"), "TEXT fallback ")

    def test_custom_skill_overrides_builtin_and_uses_source_body(self):
        self.skill("fix-bug", "---\ndescription: local\n---\nCUSTOM SKILL TOKEN $@")
        sent = self.one_user("/skill:fix-bug аргумент $1")
        self.assertIn('<skill name="fix-bug"', sent)
        self.assertIn("CUSTOM SKILL TOKEN $@", sent)
        self.assertTrue(sent.endswith("</skill>\n\nаргумент $1"), sent)
        self.assertNotIn("builtin:skills/fix-bug", sent)

    def test_preserve_custom_name_and_lua_word_boundaries(self):
        self.skill("MySkill", "An exact name")
        self.assertIn('<skill name="MySkill"', self.one_user("/skill:MySkill"))
        self.prompt("MyPrompt", "$1|$2")
        self.assertEqual(self.one_user("/MyPrompt one\u00a0two three"), "one\u00a0two|three")
        self.assertIn('name="fix-bug"', self.one_user("/SKILL:FIX-BUG"))

    def test_repeated_argument_cannot_overflow_the_message_limit(self):
        self.prompt("many", "$@" * 4097)
        self.assertEqual(self.run_lines("/many " + "A" * 256), [])

    def test_project_templates_are_never_loaded(self):
        self.prompt("plan", "PROJECT-INJECTION-781D", home=False)
        self.skill("fix-bug", "PROJECT-SKILL-781D", home=False)
        self.assertNotIn("PROJECT-INJECTION-781D", self.one_user("/plan hello"))
        self.assertNotIn("PROJECT-SKILL-781D", self.one_user("/skill:fix-bug hello"))
        self.prompt("project-only", "PROJECT-ONLY-781D", home=False)
        self.skill("project-only", "PROJECT-ONLY-SKILL-781D", home=False)
        self.assertEqual(self.run_lines("/project-only", "/skill:project-only"), [])

    def test_invalid_files_and_names_do_not_contact_model(self):
        self.prompt("invalid", b"bad \xff utf8")
        self.prompt("large", b"A" * (256 * 1024 + 1))
        self.skill("invalid", b"\xff")
        self.skill("large", b"A" * (256 * 1024 + 1))
        self.assertEqual(self.run_lines("/invalid", "/large", "/skill:invalid", "/skill:large",
                                        "/../escape", "/skill:../escape", "/" + "a" * 65,
                                        "/имя", "/skill:имя"), [])

    def test_longest_valid_name_is_accepted(self):
        name = "a" * 64
        self.prompt(name, "BOUNDARY NAME $1")
        self.assertEqual(self.one_user("/" + name + " works"), "BOUNDARY NAME works")

    def test_hardlinked_custom_files_are_refused(self):
        original = self.root / "untrusted-source"
        original.write_text("HARDLINK-CONTENT-781D", encoding="utf-8")
        prompts = self.home / "prompts"
        prompts.mkdir()
        os.link(original, prompts / "linked.md")
        skills = self.home / "skills" / "linked"
        skills.mkdir(parents=True)
        os.link(original, skills / "SKILL.md")
        self.assertEqual(self.run_lines("/linked", "/skill:linked"), [])

    def test_home_junction_does_not_enable_project_templates(self):
        import _winapi
        suspect = self.prompt("untrusted", "PROJECT-CONTENT", home=False).parent
        self.skill("untrusted", "PROJECT-SKILL", home=False)
        for name in ("prompts", "skills"):
            _winapi.CreateJunction(str(suspect.parent / name), str(self.home / name))
        self.assertEqual(self.run_lines("/untrusted", "/skill:untrusted", "/plan text"), [])

    def test_custom_template_cannot_dispatch_a_second_command(self):
        self.prompt("example", "/private")
        self.assertEqual(self.one_user("/example"), "/private")
        self.prompt("plan", b"\xff")
        self.assertEqual(self.run_lines("/plan no-fallback"), [])

    def test_resume_uses_saved_expansion_even_after_template_changes(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        path = self.prompt("sample", "ORIGINAL $1")
        wire.Chat.client(self, "--interactive", stdin="/sample detail\n/exit\n")
        log, = (self.home / "sessions").glob("*/*.jsonl")
        header, question, reply = [json.loads(line) for line in log.read_bytes().splitlines()]
        self.assertEqual(question["asked"], "/sample detail")
        self.assertEqual(question["m"], {"role": "user", "content": "ORIGINAL detail"})
        path.write_text("REPLACEMENT", encoding="utf-8")
        wire.Chat.client(self, "--interactive", "-c", stdin="continue\n/exit\n")
        self.assertEqual(len(self.requests), 2)
        history = self.requests[-1][2]["messages"]
        self.assertIn(question["m"], history)
        self.assertNotIn("REPLACEMENT", str(history))

    def test_control_commands_cannot_be_overridden_and_double_slash_is_literal(self):
        for name in ("private", "resume", "build", "spec", "intent", "help", "exit"):
            self.prompt(name, "CONTROL-HIJACK-781D")
        self.assertEqual(self.run_lines("/help", "/resume", "/build", "/spec", "/intent"), [])
        self.assertEqual(self.one_user("//plan literal"), "/plan literal")

    def test_private_template_text_does_not_enter_project_request(self):
        self.prompt("mine", "PROJECT-TEMPLATE-SECRET $@")
        requests = self.run_lines("/private", "/mine PRIVATE-TOKEN-781D", "/back", "project question")
        self.assertTrue(requests)
        project = requests[-1]["messages"]
        users = [m.get("content", "") for m in project if m.get("role") == "user"]
        self.assertEqual(users[-1], "project question")
        self.assertNotIn("PRIVATE-TOKEN-781D", str(project))
        self.assertNotIn("PROJECT-TEMPLATE-SECRET", str(project))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Templates.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
