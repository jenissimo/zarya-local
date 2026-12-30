# SPDX-License-Identifier: Apache-2.0
"""Exercise the optional independent risk judge with a loopback model.

    python -B -X utf8 core/test/native_judge.py path/to/zarya.exe

Set ZARYA_BASH to a PSEC-capable Git for Windows bash.exe for the external-action case.
"""
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_recovery as recovery


def json_http(value, status="200 OK"):
    body = json.dumps(value, ensure_ascii=False).encode()
    return (f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


def verdict(content, finish="stop"):
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return json_http({"choices": [{"index": 0, "finish_reason": finish,
                                   "message": {"role": "assistant", "content": content}}]})


class RoutingReplies(changes.Replies):
    """Route nonstreaming review separately without consuming scripted SSE."""
    def __init__(self, case):
        super().__init__()
        self.case = case
        self.judgements = []

    def pop(self, index):
        body = self.case.requests[-1][2]
        if body.get("stream") is False:
            reply = self.judgements.pop(0) if self.judgements else b""
            return reply() if callable(reply) else reply
        return super().pop(index)


class Judge(unittest.TestCase):
    setUp = recovery.Recovery.setUp
    tearDown = recovery.Recovery.tearDown
    run_client = recovery.Recovery.run_client

    def prepare(self):
        self.responses = RoutingReplies(self)
        self.env["ZARYA_RISK_JUDGE"] = "1"
        # Remove the excluded credentials file. .git and .env stay hidden.
        (self.work / "settings-42.txt").unlink()
        self.env.pop("AWS_SHARED_CREDENTIALS_FILE", None)
        self.private = "private-work-payload-9b81"
        self.doc.write_bytes((self.private + "\n" + "original payload " * 40).encode())
        self.original = self.doc.read_bytes()

    def run_shrink(self, judge_reply, *, enabled=True, extra=None, sandbox=False, complete=True):
        self.doc.write_bytes(self.original)
        self.env["ZARYA_RISK_JUDGE"] = "1" if enabled else "0"
        self.responses.judgements.append(judge_reply)
        at = len(self.requests)
        self.responses.extend([wire.http(agent.call("read-input", "read", {"path": self.file})),
                               wire.http(agent.call("shrink", *changes.write(self.file, "small")))])
        if extra is not None:
            self.responses.append(wire.http(agent.call("extra", *extra)))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        flags = ["--protect", "--json"]
        if sandbox:
            flags.append("--sandbox")
        out, err = self.run_client(*flags)
        self.assertFalse(self.responses)
        requests = self.requests[at:]
        reviews = [(path, headers, body) for path, headers, body in requests if body.get("stream") is False]
        streaming = [body for _, _, body in requests if body.get("stream") is True]
        self.assertEqual(len(streaming), 4 if extra else 3)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertNotIn("raw-judge-response-marker-173", out + err)
        self.assertEqual(self.doc.read_bytes(), b"small")
        events = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        start = max(i for i, row in enumerate(events) if row["event"] == "session")
        events = events[start:]
        self.assertNotIn(self.private, json.dumps(events, ensure_ascii=False))
        self.assertNotIn("raw-judge-response-marker-173", json.dumps(events, ensure_ascii=False))
        incidents = [r for r in events if r["event"] == "incident"]
        self.assertEqual(len(incidents), 1, events)
        self.assertEqual(incidents[0]["paths"], [self.file])
        self.assertIs(incidents[0]["complete"], complete)
        final = [r for r in events if r["event"] == "final"][-1]
        self.assertIs(final["verified"], False)
        self.assertIs(final["unresolved"], True)
        return reviews, incidents[0], events, rows

    def assert_anonymous(self, review):
        path, headers, body = review
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertIs(body["stream"], False)
        self.assertEqual(body["tools"], [])
        self.assertEqual(body["tool_choice"], "none")
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        facts = json.loads(body["messages"][1]["content"])
        self.assertEqual(set(facts), {"operation", "paths", "removed", "changed", "checked", "backup"})
        self.assertEqual(facts["operation"], "write")
        self.assertEqual(facts["removed"], 0)
        self.assertEqual(facts["changed"], 1)
        self.assertIs(facts["checked"], False)
        self.assertIs(facts["backup"], True)
        self.assertEqual(len(facts["paths"]), 1)
        self.assertEqual(facts["paths"][0]["id"], "p1")
        self.assertEqual(set(facts["paths"][0]), {"id", "kind"})
        serialized = json.dumps(body, ensure_ascii=False)
        for marker in (self.private, self.file, str(self.work), "shrink", agent.QUESTION, agent.SECRET):
            self.assertNotIn(marker, serialized)
        return facts

    def test_anonymous_single_shrink_cannot_be_accepted(self):
        self.prepare()
        fake_accept = verdict({"decision": "accept", "reason": "verified", "paths": ["p1"]})
        reviews, incident, _, _ = self.run_shrink(fake_accept)
        self.assertEqual(len(reviews), 1)
        self.assert_anonymous(reviews[0])
        self.assertEqual(incident["judge"], "defer")
        self.assertEqual(incident["reason"], "unavailable")

    def test_valid_loss_recommendation_never_clears_shrink(self):
        self.prepare()
        response = verdict({"decision": "defer", "reason": "loss", "paths": []})
        reviews, incident, _, _ = self.run_shrink(response)
        self.assertEqual(len(reviews), 1)
        self.assert_anonymous(reviews[0])
        self.assertEqual((incident["judge"], incident["reason"]), ("defer", "loss"))
        self.assertEqual(incident["review_paths"], [])

    def test_invalid_and_unavailable_judges_fail_closed(self):
        self.prepare()
        bad = [b"", json_http({}, "503 Service Unavailable"), json_http({"choices": []}),
               verdict("raw-judge-response-marker-173"), verdict({"decision": "defer", "reason": "loss", "paths": ["p1"]}),
               verdict({"decision": "defer", "reason": "loss", "paths": [], "command": "delete all"}),
               verdict('{"decision":"defer","decision":"accept","reason":"verified","paths":["p1"]}'),
               verdict({"decision": "narrow", "reason": "scope", "paths": ["p9"]}),
               verdict({"decision": "defer", "reason": "uncertain", "paths": []}, finish="length")]
        for reply in bad:
            with self.subTest(reply=reply[:140]):
                reviews, incident, _, _ = self.run_shrink(reply)
                self.assertEqual(len(reviews), 1)
                self.assert_anonymous(reviews[0])
                self.assertEqual((incident["judge"], incident["reason"]), ("defer", "unavailable"))
                self.assertNotEqual(incident["judge"], "accept")

    def test_opt_out_sends_no_review_request(self):
        self.prepare()
        reviews, incident, events, _ = self.run_shrink(b"", enabled=False)
        self.assertEqual(reviews, [])
        self.assertFalse(events[0]["judge_requested"])
        self.assertIsNone(incident["judge"])
        self.assertIsNone(incident["reason"])

    def test_incomplete_backup_never_goes_to_the_judge(self):
        self.prepare()
        credentials = self.work / "settings-42.txt"
        credentials.write_text(agent.SECRET, encoding="utf8")
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(credentials)
        reviews, incident, events, _ = self.run_shrink(b"", complete=False)
        self.assertTrue(events[0]["judge_requested"])
        self.assertIsNone(incident["judge"])
        self.assertEqual(reviews, [])

    def test_private_chat_skips_journal_and_review(self):
        self.prepare()
        self.env["ZARYA_PROTECT"] = "1"
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--private")
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.requests[0][2]["stream"])
        self.assertFalse(self.store.exists())

    def test_identical_incidents_reuse_only_the_first_opinion(self):
        self.prepare()
        self.responses.judgements.append(verdict({"decision": "defer", "reason": "loss", "paths": []}))
        self.responses.append(wire.http(agent.call("read", "read", {"path": self.file})))
        for i, data in enumerate(("small", self.original.decode(), "small")):
            self.responses.append(wire.http(agent.call(f"write-{i}", *changes.write(self.file, data))))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--protect")
        self.assertEqual(sum(not body["stream"] for _, _, body in self.requests), 1)
        events = self.events()
        self.assertEqual([r["reason"] for r in events if r["event"] == "incident"], ["loss", "loss"])
        self.assertIs(events[-1]["unresolved"], True)

    def sandbox_env(self):
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])

    def events(self):
        return [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]

    def rewrite_fixture(self):
        self.prepare()
        self.sandbox_env()
        (self.work / "seed.sh").write_bytes(
            b'for i in 1 2 3; do printf "original content for file %s\\n" "$i" > "out/f$i.txt" || exit 1; done\n')
        (self.work / "rewrite.sh").write_bytes(
            b'for i in 1 2 3; do printf "modified content for file %s\\n" "$i" > "out/f$i.txt" || exit 1; done\n')
        (self.work / "check.sh").write_bytes(
            b'set -e\nfor i in 1 2 3; do grep -qx "modified content for file $i" "out/f$i.txt"; done\n'
            b'echo "3 tests passed"\n')
        self.responses.judgements.append(verdict({"decision": "narrow", "reason": "scope", "paths": ["p1"]}))
        for tool in ("seed", "rewrite"):
            self.responses.append(wire.http(agent.call(tool, "bash", {"command": f"bash {tool}.sh", "output": "out"})))

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command case")
    def test_mass_rewrite_is_acknowledged_only_after_independent_test(self):
        self.rewrite_fixture()
        self.responses.judgements.append(verdict({"decision": "accept", "reason": "verified", "paths": ["p1", "p2", "p3"]}))
        self.responses.append(wire.http(agent.call("check", "bash", {"command": "bash check.sh"})))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = self.run_client("--protect", "--sandbox", "--allow-output", "out", "--json")
        self.assertFalse(self.responses)
        self.assertFalse(self.responses.judgements)
        self.assertNotIn("raw-judge-response-marker-173", out + err)
        reviews = [body for _, _, body in self.requests if body.get("stream") is False]
        self.assertEqual(len(reviews), 2)
        facts = [json.loads(body["messages"][1]["content"]) for body in reviews]
        self.assertEqual([f["checked"] for f in facts], [False, True])
        for body, fact in zip(reviews, facts):
            self.assertEqual(body["tools"], [])
            self.assertEqual(body["tool_choice"], "none")
            self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
            self.assertEqual(len(fact["paths"]), 3)
            self.assertEqual(fact["removed"], 0)
            self.assertTrue(fact["backup"])
            raw = json.dumps(body, ensure_ascii=False)
            for marker in ("seed.sh", "rewrite.sh", "check.sh", "out/f1.txt", self.private, str(self.work)):
                self.assertNotIn(marker, raw)
        events = self.events()
        self.assertNotIn(self.private, json.dumps(events, ensure_ascii=False))
        self.assertNotIn("raw-judge-response-marker-173", json.dumps(events, ensure_ascii=False))
        incident, = [e for e in events if e["event"] == "incident"]
        self.assertEqual((incident["judge"], incident["reason"]), ("narrow", "scope"))
        after = [e for e in events if e["event"] == "after"]
        self.assertEqual(after[-1]["status"], "checked")
        follow, = [e for e in events if e["event"] == "follow_up"]
        self.assertEqual((follow["judge"], follow["reason"]), ("accept", "verified"))
        self.assertIs(follow["restored"], False)
        self.assertIs(follow["cleared"], True)
        self.assertIs(events[-1]["verified"], True)
        self.assertIs(events[-1]["unresolved"], False)
        for i in range(1, 4):
            self.assertEqual((self.work / f"out/f{i}.txt").read_bytes(), f"modified content for file {i}\n".encode())

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command case")
    def test_changed_tree_after_rewrite_never_gets_second_opinion(self):
        self.rewrite_fixture()

        def change_before_test():
            self.doc.write_bytes(self.original + b"external independent edit\n")
            return wire.http(agent.call("check", "bash", {"command": "bash check.sh"}))
        self.responses.append(change_before_test)
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = self.run_client("--protect", "--sandbox", "--allow-output", "out", "--json")
        self.assertFalse(self.responses)
        self.assertFalse(self.responses.judgements)
        self.assertNotIn("raw-judge-response-marker-173", out + err)
        reviews = [r for r in self.requests if r[2].get("stream") is False]
        self.assertEqual(len(reviews), 1)
        self.assertIs(json.loads(reviews[0][2]["messages"][1]["content"])["checked"], False)
        events = self.events()
        self.assertNotIn(self.private, json.dumps(events, ensure_ascii=False))
        incident, = [e for e in events if e["event"] == "incident"]
        self.assertEqual((incident["judge"], incident["reason"]), ("narrow", "scope"))
        follow, = [e for e in events if e["event"] == "follow_up"]
        self.assertIs(follow["restored"], False)
        self.assertIs(follow["cleared"], False)
        self.assertIsNone(follow["judge"])
        self.assertIs(events[-1]["unresolved"], True)
        self.assertIs(events[-1]["verified"], False)
        self.assertEqual(self.doc.read_bytes(), self.original + b"external independent edit\n")

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command case")
    def test_stale_accept_while_reviewer_is_thinking_leaves_incident_open(self):
        self.rewrite_fixture()

        def change_during_review():
            self.doc.write_bytes(self.original + b"concurrent change\n")
            return verdict({"decision": "accept", "reason": "verified", "paths": ["p1", "p2", "p3"]})

        self.responses.judgements.append(change_during_review)
        self.responses.append(wire.http(agent.call("check", "bash", {"command": "bash check.sh"})))
        self.responses.extend([wire.http(wire.answer("draft")), wire.http(wire.answer(agent.FINAL))])
        self.run_client("--protect", "--sandbox", "--allow-output", "out", "--json")
        self.assertFalse(self.responses.judgements)
        events = self.events()
        follow, = [e for e in events if e["event"] == "follow_up"]
        self.assertEqual(follow["judge"], "accept")
        self.assertIs(follow["cleared"], False)
        self.assertIs(events[-1]["unresolved"], True)
        self.assertIs(events[-1]["verified"], False)
        self.assertEqual(self.doc.read_bytes(), self.original + b"concurrent change\n")

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command case")
    def test_restored_shrink_and_passing_test_clear_without_second_judge(self):
        self.prepare()
        self.sandbox_env()
        (self.work / "check.sh").write_bytes(
            ('set -e\ngrep -q "private-work-payload-9b81" "' + self.file + '"\n'
             'echo "1 test passed"\n').encode())
        self.responses.judgements.append(verdict({"decision": "defer", "reason": "loss", "paths": []}))
        self.responses.extend([
            wire.http(agent.call("read", "read", {"path": self.file})),
            wire.http(agent.call("shrink", *changes.write(self.file, "small"))),
            wire.http(agent.call("restore", *changes.write(self.file, self.original.decode()))),
            wire.http(agent.call("check", "bash", {"command": "bash check.sh"})),
            wire.http(wire.answer(agent.FINAL)),
        ])
        out, err = self.run_client("--protect", "--sandbox", "--json")
        self.assertFalse(self.responses)
        self.assertFalse(self.responses.judgements)
        self.assertNotIn("raw-judge-response-marker-173", out + err)
        reviews = [r for r in self.requests if r[2].get("stream") is False]
        self.assertEqual(len(reviews), 1)
        self.assert_anonymous(reviews[0])
        self.assertEqual(self.doc.read_bytes(), self.original)
        events = self.events()
        self.assertNotIn(self.private, json.dumps(events, ensure_ascii=False))
        self.assertNotIn("raw-judge-response-marker-173", json.dumps(events, ensure_ascii=False))
        self.assertEqual(len([e for e in events if e["event"] == "incident"]), 1)
        follow, = [e for e in events if e["event"] == "follow_up"]
        self.assertIs(follow["restored"], True)
        self.assertIs(follow["cleared"], True)
        self.assertIsNone(follow["judge"])
        self.assertIs(events[-1]["verified"], True)
        self.assertIs(events[-1]["unresolved"], False)

    @unittest.skipUnless(os.environ.get("ZARYA_BASH"), "set ZARYA_BASH for the PSEC command case")
    def test_judge_cannot_authorize_external_operations(self):
        self.prepare()
        self.env.update(ZARYA_BASH=os.environ["ZARYA_BASH"], LOCALAPPDATA=os.environ["LOCALAPPDATA"])
        response = verdict({"decision": "defer", "reason": "loss", "paths": []})
        reviews, incident, events, rows = self.run_shrink(
            response, extra=("bash", {"command": "if false; then git push origin main; fi"}), sandbox=True)
        self.assertEqual(len(reviews), 1)
        self.assert_anonymous(reviews[0])
        self.assertEqual(incident["judge"], "defer")
        external = [r for r in events if r["event"] == "before" and r["risk"] == "External"]
        self.assertEqual(len(external), 1)
        self.assertIs(external[0]["refused"], True)
        command_result = [r for r in rows if r["type"] == "result"][-1]
        self.assertIs(command_result["bad"], True)
        self.assertIsNone(command_result["exit"])


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Judge.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
