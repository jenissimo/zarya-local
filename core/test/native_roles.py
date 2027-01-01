# SPDX-License-Identifier: Apache-2.0
"""Custom subagent roles in an isolated Windows project with a loopback model.

    python -B -X utf8 core/test/native_roles.py path/to/zarya.exe
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_crew as crew


class Roles(unittest.TestCase):
    tearDown = agent.NativeAgent.tearDown
    interact = crew.Crew.interact

    def setUp(self):
        agent.NativeAgent.setUp(self)
        self.folder = self.root / "external roles"
        self.env["ZARYA_AGENTS"] = str(self.folder)

    def role(self, name="auditor", fields="", *, folder=None):
        folder = folder or self.folder
        folder.mkdir(exist_ok=True)
        (folder / (name + ".md")).write_text(
            f"---\nname: {name}\ndescription: Inspect fixtures 781D\n{fields}---\n\n"
            "Инструкция ROLE-BODY-781D\n", encoding="utf-8")

    def hire(self):
        return agent.call("hire", "subagent", {"agent": "auditor", "task": "FOCUS-781D"})

    def test_custom_schema_and_tool_restrictions(self):
        self.role(fields="tools: read, grep\n")
        replies = [self.hire(),
                   agent.call("listing", "ls", {"path": "."}),
                   agent.call("create", "write", {"path": "denied.txt", "content": "NO"}),
                   agent.call("allowed", "read", {"path": self.file}),
                   wire.answer("REPORT-781D"), wire.answer("DONE")]
        req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"])
        self.assertEqual(len(req), len(replies))
        schema, = [t["function"] for t in req[0]["tools"] if t["function"]["name"] == "subagent"]
        self.assertCountEqual(schema["parameters"]["properties"]["agent"]["enum"], (*crew.ROLES, "auditor"))
        self.assertIn("Inspect fixtures 781D", schema["description"])
        for parent in (req[0], req[-1]):
            self.assertNotIn("ROLE-BODY-781D", str(parent))
        for child in req[1:-1]:
            self.assertEqual(crew.names(child), {"read", "grep"})
            self.assertNotIn("PARENT-ONLY-781D", str(child))
        system, task = req[1]["messages"]
        self.assertEqual((system["role"], task["role"]), ("system", "user"))
        self.assertIn("Инструкция ROLE-BODY-781D", system["content"])
        self.assertNotIn("tools: read, grep", system["content"])
        self.assertIn("FOCUS-781D", task["content"])
        for index, key in ((2, "listing"), (3, "create")):
            self.assertTrue(crew.tool_results(req[index])[key].lower().startswith("error"))
        self.assertFalse((self.work / "denied.txt").exists())
        self.assertIn("needle.[x]", crew.tool_results(req[4])["allowed"])
        self.assertIn("REPORT-781D", crew.tool_results(req[5])["hire"])
        self.assertNotIn("needle.[x]", str(req[5]))
        self.assertNotIn(agent.SECRET, str(req))

    def test_gets_requests_excludes_private_chat_and_assistant_answers(self):
        self.role(fields="tools: read\ngets: requests\n")
        replies = [wire.answer("PRIVATE-ANSWER-781D"), wire.answer("PROJECT-ANSWER-781D"),
                   self.hire(), wire.answer("REPORT-781D"), wire.answer("DONE")]
        req, _, _ = self.interact(replies, ["/private", "PRIVATE-ASK-781D", "/back",
                                           "/build ORIGINAL-781D", "/build FOLLOWUP-781D"])
        self.assertEqual(len(req), len(replies))
        self.assertIn("PRIVATE-ASK-781D", str(req[0]))
        for marker in ("PRIVATE-ASK-781D", "PRIVATE-ANSWER-781D"):
            self.assertNotIn(marker, str(req[1:]))
        child = req[3]
        self.assertEqual(crew.names(child), {"read"})
        assignment = child["messages"][-1]["content"]
        self.assertLess(assignment.index("ORIGINAL-781D"), assignment.index("FOLLOWUP-781D"))
        self.assertIn("FOCUS-781D", assignment)
        self.assertNotIn("PROJECT-ANSWER-781D", str(child))

    def test_default_tools_follow_parent_permissions(self):
        self.role()
        for flags, expected in ((("--read-only",), crew.READ_ONLY), ((), crew.WRITABLE)):
            with self.subTest(flags=flags):
                target = self.work / ("readonly.txt" if flags else "created.txt")
                replies = [self.hire(), agent.call("write", "write", {"path": target.name, "content": "OK"}),
                           wire.answer("REPORT"), wire.answer("DONE")]
                req, _, _ = self.interact(replies, ["/build create fixture"], *flags)
                self.assertEqual(len(req), len(replies))
                self.assertEqual(crew.names(req[1]), expected)
                self.assertEqual(crew.tool_results(req[2])["write"].lower().startswith("error"), bool(flags))
                if flags:
                    self.assertFalse(target.exists())
                else:
                    self.assertEqual(target.read_text(encoding="utf-8"), "OK")

    def assert_rejected(self):
        _, err = wire.Chat.client(self, "--interactive", "--no-session", stdin="/build inspect\n/exit\n", code=1)
        self.assertNotIn("Choose an ordinary local project folder", err)
        self.assertNotIn("ROLE-BODY-781D", err)
        self.assertEqual(self.requests, [])

    def test_cannot_replace_judge(self):
        self.role("judge")
        self.assert_rejected()

    def test_goal_context_does_not_grant_verdict_authority(self):
        self.role(fields="tools: read\ngets: goal\n")
        replies = [self.hire(), wire.answer("REACHED\nUnverified custom claim"),
                   wire.answer("Please finish now"),
                   agent.call("judge", "subagent", {"agent": "judge", "task": "review"}),
                   agent.call("evidence", "read", {"path": self.file}),
                   wire.answer("REACHED\nVerified the fixture"), wire.answer("DONE")]
        req, out, _ = self.interact(replies, ["/goal Check fixture 781D"])
        self.assertEqual(len(req), len(replies))
        self.assertEqual(req[1]["messages"][1]["content"], "<goal>\nCheck fixture 781D\n</goal>")
        self.assertNotIn("FOCUS-781D", str(req[1]))
        self.assertIn("judge subagent", str(req[4]))
        self.assertNotIn("Unverified custom claim", str(req[4]))
        self.assertIn("DONE", out)

    def test_custom_writer_requires_intent(self):
        self.role(fields="tools: read, write\n")
        req, _, err = self.interact([self.hire(), wire.answer("I propose creating a file")],
                                    ["create a file", "/cancel"])
        self.assertEqual(len(req), 2)
        self.assertIn("Intent review required", err)
        self.assertNotIn("ROLE-BODY-781D", str(req))

    def test_explicit_role_tree_cannot_be_granted_for_edits(self):
        self.role()
        wire.Chat.client(self, "--allow", str(self.folder), "--no-session", "-p", "hello", code=1)
        self.assertEqual(self.requests, [])

    def test_credentials_and_hard_links_are_refused(self):
        self.role()
        os.link(self.folder / "auditor.md", self.work / "untrusted.md")
        self.assert_rejected()
        (self.work / "untrusted.md").unlink()
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.folder / "auditor.md")
        self.assert_rejected()

    def test_project_role_directory_is_rejected(self):
        folder = self.work / "agents"
        self.role(folder=folder)
        self.env["ZARYA_AGENTS"] = str(folder)
        self.assert_rejected()

    def test_user_agents_are_loaded_when_no_override_is_set(self):
        del self.env["ZARYA_AGENTS"]
        self.role(fields="tools: read\n", folder=self.home / "agents")
        req, _, _ = self.interact([self.hire(), wire.answer("REPORT"), wire.answer("DONE")], ["/build inspect"])
        self.assertEqual(len(req), 3)
        self.assertEqual(crew.names(req[1]), {"read"})
        self.assertIn("ROLE-BODY-781D", str(req[1]))

    def test_no_implicit_project_role_discovery(self):
        del self.env["ZARYA_AGENTS"]
        self.role(folder=self.work / "agents")
        req, _, _ = self.interact([self.hire(), wire.answer("DONE")], ["/build inspect"])
        self.assertEqual(len(req), 2)
        self.assertNotIn("auditor", str(req[0]["tools"]))
        self.assertNotIn("ROLE-BODY-781D", str(req))
        self.assertTrue(crew.tool_results(req[1])["hire"].lower().startswith("error"))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Roles.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
