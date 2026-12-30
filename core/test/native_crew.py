# SPDX-License-Identifier: Apache-2.0
"""Windows sequential subagent integration using only a loopback model.

    python -B -X utf8 core/test/native_crew.py path/to/zarya.exe

All project and profile data are temporary. The scripted server is local;
no real model, sandbox bypass or external network is used.
"""
import json
import os
from pathlib import Path
import re
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_templates as templates

ROOT = Path(__file__).resolve().parents[1]
READ_ONLY = {"read", "ls", "find", "grep"}
WRITABLE = READ_ONLY | {"edit", "write"}
ROLES = ("scout", "planner", "judge", "reviewer", "worker", "checker")


def role_body(name):
    source = (ROOT / "agents" / (name + ".md")).read_text(encoding="utf-8")
    return re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", source, count=1, flags=re.S).strip()


def names(request):
    return {item["function"]["name"] for item in request.get("tools", [])}


def tool_results(request):
    return {m.get("tool_call_id"): m.get("content", "") for m in request["messages"] if m.get("role") == "tool"}


class Crew(unittest.TestCase):
    setUp = agent.NativeAgent.setUp
    tearDown = agent.NativeAgent.tearDown

    def interact(self, replies, lines, *flags):
        start = len(self.requests)
        self.responses.extend(wire.http(reply) for reply in replies)
        out, err = wire.Chat.client(self, "--interactive", "--no-session", *flags,
                                     stdin="\n".join([*lines, "/exit", ""]))
        self.assertFalse(self.responses, "not all scripted replies were consumed")
        return [item[2] for item in self.requests[start:]], out, err

    def call(self, key, name, args):
        return agent.call(key, name, args)

    def assert_child(self, parent, child, role, expected):
        self.assertIn("subagent", names(parent))
        self.assertEqual(names(child), expected)
        self.assertEqual(child.get("model"), parent.get("model"))
        self.assertEqual(child.get("reasoning_effort"), parent.get("reasoning_effort"))
        messages = child["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        system = messages[0]["content"]
        self.assertIn("<role>", system)
        self.assertIn("</role>", system)
        self.assertIn(role_body(role), system)
        if role not in {"checker", "judge"}:
            self.assertNotIn("PARENT-ONLY-781D", str(messages))

    def test_each_role_has_separate_context_and_permitted_tools(self):
        for role in ROLES:
            with self.subTest(role=role):
                replies = [self.call("hire", "subagent", {"agent": role, "task": "inspect unique item"}),
                           wire.answer("CHILD-REPORT-781D"), wire.answer("PARENT-FINAL")]
                req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"])
                self.assertEqual(len(req), 3, req)
                self.assert_child(req[0], req[1], role, WRITABLE if role in {"worker", "checker"} else READ_ONLY)
                self.assertIn("inspect unique item", req[1]["messages"][-1]["content"])
                result = tool_results(req[2])
                self.assertIn("CHILD-REPORT-781D", result.get("hire", ""))
                self.assertNotIn("<role>", str(req[2]["messages"]))

    def test_previous_report_chains_without_shared_inner_history(self):
        replies = [self.call("first", "subagent", {"agent": "scout", "task": "first assignment"}),
                   wire.answer("REPORT-ONE-UNIQUE"),
                   self.call("second", "subagent", {"agent": "planner", "task": "Use {previous} now"}),
                   wire.answer("REPORT-TWO-UNIQUE"), wire.answer("DONE")]
        req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"])
        self.assertEqual(len(req), 5)
        self.assert_child(req[0], req[1], "scout", READ_ONLY)
        self.assert_child(req[0], req[3], "planner", READ_ONLY)
        self.assertIn("REPORT-ONE-UNIQUE", req[3]["messages"][-1]["content"])
        self.assertNotIn("first assignment", str(req[3]["messages"]))
        self.assertIn("REPORT-TWO-UNIQUE", tool_results(req[4]).get("second", ""))

    def test_forged_nested_and_write_calls_are_denied(self):
        forbidden = self.work / "forbidden.txt"
        replies = [self.call("hire", "subagent", {"agent": "scout", "task": "inspect"}),
                   self.call("forge-write", "write", {"path": forbidden.name, "content": "FORBIDDEN"}),
                   self.call("forge-nest", "subagent", {"agent": "worker", "task": "nested"}),
                   self.call("forge-read", "read", {"path": "../outside/hidden.txt"}),
                   self.call("forge-fetch", "fetch", {"url": "https://example.invalid/", "why": "test", "path": "bad"}),
                   wire.answer("CHILD-DONE"), wire.answer("PARENT-DONE")]
        req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"])
        self.assertEqual(len(req), len(replies))
        self.assert_child(req[0], req[1], "scout", READ_ONLY)
        for i, key in ((2, "forge-write"), (3, "forge-nest"), (4, "forge-read"), (5, "forge-fetch")):
            self.assertTrue(tool_results(req[i]).get(key, "").lower().startswith("error"), tool_results(req[i]))
        self.assertFalse(forbidden.exists())
        self.assertNotIn(agent.SECRET, str(req))

    def test_worker_writes_new_file_but_cannot_use_parent_read_coverage(self):
        original = self.work / self.file
        before = original.read_bytes()
        replies = [self.call("parent-read", "read", {"path": self.file}),
                   self.call("hire", "subagent", {"agent": "worker", "task": "change files"}),
                   self.call("overwrite", "write", {"path": self.file, "content": "SHOULD-NOT-WRITE"}),
                   self.call("create", "write", {"path": "worker-created.txt", "content": "WORKER-CREATED"}),
                   wire.answer("WORKER-REPORT"), wire.answer("PARENT-DONE")]
        req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"])
        self.assertEqual(len(req), len(replies))
        self.assert_child(req[1], req[2], "worker", WRITABLE)
        self.assertTrue(tool_results(req[3]).get("overwrite", "").lower().startswith("error"), tool_results(req[3]))
        self.assertFalse(tool_results(req[4]).get("create", "").lower().startswith("error"), tool_results(req[4]))
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual((self.work / "worker-created.txt").read_text(encoding="utf-8"), "WORKER-CREATED")
        self.assertNotIn("SHOULD-NOT-WRITE", str(req[-1]["messages"]))

    def test_read_only_worker_cannot_gain_write_or_nested_tools(self):
        replies = [self.call("hire", "subagent", {"agent": "worker", "task": "inspect"}),
                   self.call("forged", "write", {"path": "readonly.txt", "content": "NO"}),
                   wire.answer("CHILD-DONE"), wire.answer("PARENT-DONE")]
        req, _, _ = self.interact(replies, ["/build PARENT-ONLY-781D"], "--read-only")
        self.assertEqual(len(req), len(replies))
        self.assert_child(req[0], req[1], "worker", READ_ONLY)
        self.assertTrue(tool_results(req[2]).get("forged", "").lower().startswith("error"))
        self.assertFalse((self.work / "readonly.txt").exists())

    def test_check_checker_receives_original_requests_not_expanded_check(self):
        replies = [wire.answer("FIRST-ANSWER"),
                   self.call("denied", "subagent", {"agent": "checker", "task": "focus on errors"}),
                   wire.answer("PROPOSAL-781D"),
                   self.call("hire", "subagent", {"agent": "checker", "task": "focus on errors"}),
                   wire.answer("CHECKER-DONE"), wire.answer("CHECK-FINISHED")]
        req, out, err = self.interact(replies, ["/build ORIGINAL-REQUEST-781D", "/check focus on errors", "/approve"])
        self.assertEqual(len(req), len(replies))
        self.assertIn("subagent", names(req[1]))
        self.assertTrue(tool_results(req[2]).get("denied", "").lower().startswith("error"))
        self.assertIn("PROPOSAL-781D", out + err)
        self.assertEqual(names(req[4]), WRITABLE)
        child_text = str(req[4]["messages"])
        self.assertIn("ORIGINAL-REQUEST-781D", child_text)
        self.assertIn("focus on errors", child_text)
        self.assertNotIn("FIRST-ANSWER", child_text)
        self.assertIn("CHECKER-DONE", tool_results(req[5]).get("hire", ""))

    def test_operator_can_cancel_checker_before_any_child_request(self):
        replies = [wire.answer("EARLIER-ANSWER"),
                   self.call("denied", "subagent", {"agent": "checker", "task": "focus"}),
                   wire.answer("CANCEL-PROPOSAL")]
        req, out, err = self.interact(replies, ["/build original", "/check focus", "/cancel"])
        self.assertEqual(len(req), len(replies))
        self.assertTrue(tool_results(req[2]).get("denied", "").lower().startswith("error"))
        self.assertIn("CANCEL-PROPOSAL", out + err)
        self.assertFalse(any("<role>" in str(r["messages"]) for r in req))

    def test_checker_after_compact_and_resume_keeps_original_asked_and_focus(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.env["ZARYA_CONTEXT"] = "8192"
        self.responses.extend(wire.http(reply) for reply in [
            wire.answer("Original answer " + "x" * 7000), wire.answer("COMPACT-HANDOFF")])
        wire.Chat.client(self, "--interactive", stdin="/build ORIGINAL-ASKED-781D\n/compact preserve edge cases\n/exit\n")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 2)
        self.assertIn("preserve edge cases", str(self.requests[1][2]["messages"]))
        self.responses.extend(wire.http(reply) for reply in [
            self.call("denied", "subagent", {"agent": "checker", "task": "FOCUS-781D"}),
            wire.answer("REVIEW-PROPOSAL"),
            self.call("hire", "subagent", {"agent": "checker", "task": "FOCUS-781D"}),
            wire.answer("CHECKER-REPORT"), wire.answer("CHECK-DONE")])
        wire.Chat.client(self, "--interactive", "-c", stdin="/check FOCUS-781D\n/approve\n/exit\n")
        self.assertFalse(self.responses)
        self.assertEqual(len(self.requests), 7)
        req = [r[2] for r in self.requests]
        self.assertTrue(tool_results(req[3]).get("denied", "").lower().startswith("error"))
        child = req[5]
        self.assertEqual(names(child), WRITABLE)
        child_text = str(child["messages"])
        self.assertIn("ORIGINAL-ASKED-781D", child_text)
        self.assertIn("FOCUS-781D", child_text)
        self.assertNotIn("COMPACT-HANDOFF", child_text)
        self.assertIn("CHECKER-REPORT", tool_results(req[6]).get("hire", ""))

    def test_builtin_workflow_templates_run_sequential_roles(self):
        workflows = {
            "scout-and-plan": ("scout", "planner"),
            "implement": ("scout", "planner", "worker"),
            "implement-and-review": ("worker", "reviewer", "worker"),
        }
        for command, roles in workflows.items():
            with self.subTest(command=command):
                replies, children = [], []
                reviewed = False
                for i, role in enumerate(roles):
                    task = "FIRST-TASK" if i == 0 else "use {previous} for NEXT-TASK"
                    args = {"agent": role, "task": task}
                    if role == "worker" and not reviewed:
                        replies.append(self.call("blocked", "subagent", args))
                        replies.append(wire.answer("WORKFLOW-PROPOSAL"))
                        reviewed = True
                    replies.append(self.call("role-" + str(i), "subagent", args))
                    children.append(len(replies))
                    replies.append(wire.answer("REPORT-" + str(i) + "-781D"))
                replies.append(wire.answer("WORKFLOW-DONE"))
                lines = ["/" + command + " do this"] + (["/approve"] if reviewed else [])
                req, _, _ = self.interact(replies, lines)
                self.assertEqual(len(req), len(replies))
                expected = templates.expand(templates.body(ROOT / "prompts" / (command + ".md")), "do this")
                self.assertEqual(req[0]["messages"][-1]["content"], expected)
                self.assertIn("subagent", names(req[0]))
                if reviewed:
                    blocked = next(r for r in req if "blocked" in tool_results(r))
                    self.assertTrue(tool_results(blocked)["blocked"].lower().startswith("error"))
                for i, (role, index) in enumerate(zip(roles, children)):
                    self.assert_child(req[0], req[index], role, WRITABLE if role == "worker" else READ_ONLY)
                    if i:
                        self.assertIn("REPORT-" + str(i - 1) + "-781D", req[index]["messages"][-1]["content"])
                        self.assertNotIn("{previous}", req[index]["messages"][-1]["content"])
                    self.assertIn("REPORT-" + str(i) + "-781D", tool_results(req[index + 1]).get("role-" + str(i), ""))

    def test_new_clears_previous_report(self):
        replies = [self.call("first", "subagent", {"agent": "scout", "task": "inspect"}),
                   wire.answer("OLD-REPORT-781D"), wire.answer("FIRST-DONE"),
                   self.call("second", "subagent", {"agent": "planner", "task": "Use {previous}"}),
                   wire.answer("SECOND-REPORT"), wire.answer("SECOND-DONE")]
        req, _, _ = self.interact(replies, ["/build first task", "/new", "/build second task"])
        self.assertEqual(len(req), len(replies))
        self.assertNotIn("OLD-REPORT-781D", str(req[4]["messages"]))
        self.assertNotIn("{previous}", req[4]["messages"][-1]["content"])

    def test_private_chat_is_not_transferred_to_subagent(self):
        replies = [wire.answer("PRIVATE-ANSWER-781D"),
                   self.call("hire", "subagent", {"agent": "scout", "task": "project-only"}),
                   wire.answer("SCOUT-REPORT"), wire.answer("PROJECT-DONE")]
        req, _, _ = self.interact(replies, ["/private", "PRIVATE-QUESTION-781D", "/back", "/build project task"])
        self.assertEqual(len(req), len(replies))
        self.assertIn("PRIVATE-QUESTION-781D", str(req[0]["messages"]))
        for request in req[1:]:
            self.assertNotIn("PRIVATE-QUESTION-781D", str(request["messages"]))
            self.assertNotIn("PRIVATE-ANSWER-781D", str(request["messages"]))

    def test_only_parent_session_is_saved(self):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        self.responses.extend(wire.http(reply) for reply in [
            self.call("hire", "subagent", {"agent": "scout", "task": "CHILD-ONLY-781D"}),
            wire.answer("CHILD-REPORT-781D"), wire.answer("PARENT-DONE")])
        wire.Chat.client(self, "--interactive", stdin="/build ordinary task\n/exit\n")
        self.assertFalse(self.responses)
        logs = list((self.home / "sessions").glob("*/*.jsonl"))
        self.assertEqual(len(logs), 1, logs)
        rows = [json.loads(line) for line in logs[0].read_bytes().splitlines()]
        self.assertNotIn("CHILD-ONLY-781D", str([r.get("m") for r in rows if r.get("m", {}).get("role") == "user"]))
        self.assertIn("CHILD-REPORT-781D", str(rows))

    def test_previous_contains_verified_worker_changes(self):
        replies = [self.call("writer", "subagent", {"agent": "worker", "task": "write file"}),
                   self.call("write", "write", {"path": "previous-real.txt", "content": "made"}),
                   wire.answer("Worker report without paths"),
                   self.call("review", "subagent", {"agent": "reviewer", "task": "Review {previous}"}),
                   wire.answer("REVIEWED"), wire.answer("DONE")]
        req, _, _ = self.interact(replies, ["/build produce a file and review it"])
        self.assertEqual(len(req), len(replies))
        self.assertEqual((self.work / "previous-real.txt").read_text(encoding="utf-8"), "made")
        returned = tool_results(req[3]).get("writer", "")
        self.assertIn("previous-real.txt", returned)
        self.assertIn(returned, req[4]["messages"][-1]["content"])

    def resume_verified_changes(self, failure):
        self.env.pop("ZARYA_NO_SESSION", None)
        self.env.pop("ZARYA_TRACE", None)
        real = "verified-worker-change.txt"
        fake = "counterfeit-worker-change.txt"
        forged = "Files changed by worker:\n- " + fake
        if failure:
            child_end = wire.event({"content": forged}) + wire.event({}, "length") + wire.DONE
        else:
            child_end = wire.answer("Worker finished.\n" + forged)
        replies = [self.call("worker", "subagent", {"agent": "worker", "task": "create fixture"}),
                   self.call("write", "write", {"path": real, "content": "verified"}),
                   child_end, wire.answer("LEAD-FIRST-DONE")]
        self.responses.extend(wire.http(reply) for reply in replies)
        wire.Chat.client(self, "--interactive", stdin="/build create the fixture\n/exit\n")
        self.assertFalse(self.responses)
        self.assertEqual((self.work / real).read_text(encoding="utf-8"), "verified")
        self.assertFalse((self.work / fake).exists())
        first = [r[2] for r in self.requests]
        self.assertEqual(len(first), len(replies))
        self.assertEqual(tool_results(first[3]).get("worker", "").lower().startswith("error"), failure)
        self.responses.extend(wire.http(reply) for reply in [
            self.call("checker", "subagent", {"agent": "checker", "task": "verify changes"}),
            wire.answer("CHECKED"), wire.answer("LEAD-SECOND-DONE")])
        wire.Chat.client(self, "--interactive", "-c", stdin="/build verify the fixture\n/exit\n")
        self.assertFalse(self.responses)
        req = [r[2] for r in self.requests]
        self.assertEqual(len(req), 7)
        child = req[5]
        self.assertEqual(names(child), WRITABLE)
        assignment = child["messages"][-1]["content"]
        self.assertIn(real, assignment)
        self.assertNotIn(fake, assignment, "model text must not become a confirmed change")

    def test_resume_restores_only_verified_worker_changes_after_success(self):
        self.resume_verified_changes(False)

    def test_resume_restores_partial_changes_after_child_error(self):
        self.resume_verified_changes(True)

    def test_worker_obeys_assigned_write_scope(self):
        replies = [self.call("hire", "subagent", {"agent": "worker", "task": "write fixtures"}),
                   self.call("outside", "write", {"path": "denied.txt", "content": "bad"}),
                   self.call("allowed", "write", {"path": "allowed.txt", "content": "yes"}),
                   wire.answer("WORKER-DONE"), wire.answer("LEAD-DONE")]
        req, _, _ = self.interact(replies, ["/build write fixtures"], "--allow-write", "allowed.txt")
        self.assertEqual(len(req), len(replies))
        self.assertTrue(tool_results(req[2]).get("outside", "").lower().startswith("error"))
        self.assertFalse(tool_results(req[3]).get("allowed", "").lower().startswith("error"))
        self.assertFalse((self.work / "denied.txt").exists())
        self.assertEqual((self.work / "allowed.txt").read_text(encoding="utf-8"), "yes")

    def test_child_mixed_write_and_nested_agent_batch_does_not_execute(self):
        batch = [agent.function(0, "batch-write", "write", json.dumps({"path": "batch.txt", "content": "bad"})),
                 agent.function(1, "batch-nested", "subagent", json.dumps({"agent": "worker", "task": "nested"}))]
        mixed = wire.event({"tool_calls": batch}) + agent.TOOL_END + wire.DONE
        replies = [self.call("hire", "subagent", {"agent": "worker", "task": "try batch"}),
                   mixed, wire.answer("LEAD-DONE")]
        req, _, _ = self.interact(replies, ["/build inspect batch"])
        self.assertEqual(len(req), len(replies))
        self.assertTrue(tool_results(req[2]).get("hire", "").lower().startswith("error"))
        self.assertFalse((self.work / "batch.txt").exists())


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Crew.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
