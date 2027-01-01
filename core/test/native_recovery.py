# SPDX-License-Identifier: Apache-2.0
"""Check Windows Blood checkpoints against an independent reader and a loopback model.

    python -B core/test/native_recovery.py path/to/standalone.exe [path/to/full-hybrid.exe]

Without the optional hybrid, inspect store hashes and compare extraction with
known original bytes. A separate hybrid adds an interoperability cross-check.
"""
from hashlib import sha256
import filecmp
import json
from pathlib import Path
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes


def digest(data):
    return sha256(data).hexdigest()


class Recovery(unittest.TestCase):
    hybrid = None
    def setUp(self):
        changes.Changes.setUp(self)
        self.original = self.doc.read_bytes()
        self.store = self.home / "iterations" / digest(str(self.work.resolve()).lower().encode())
        self.usage = self.store / "usage.json"

    tearDown = wire.Chat.tearDown

    def run_client(self, *flags, code=0):
        return wire.Chat.client(self, *flags, "-p", "-", stdin=agent.QUESTION, code=code)

    def run_hybrid(self, *args):
        env = dict(self.env, ZARYA_LUA=str(self.hybrid.parent / "lua"),
                   ZARYA_WALL="0", ZARYA_PROTECT="0", ZARYA_RISK_JUDGE="0")
        p = subprocess.run([self.hybrid, *args], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=45)
        self.assertEqual(p.returncode, 0, (args, p.stderr[-500:], p.stdout[-500:]))
        return p.stdout.decode()

    def reader(self, *args):
        if self.hybrid is not None:
            return json.loads(self.run_hybrid(*args))
        env = self.env.copy()
        env.pop("ZARYA_URL", None)
        seen = len(self.requests)
        p = subprocess.run([self.exe, *args], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0, (args, p.stderr[-500:]))
        self.assertEqual(len(self.requests), seen)
        return json.loads(p.stdout)

    def audit(self, *events):
        records = [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]
        self.assertEqual([r["event"] for r in records], list(events))
        return records

    def check_store(self, expected):
        # Count actual stored bytes, including each shared object and tree only once.
        objects, trees, points = {}, {}, {}
        used = 0
        for folder, rows in (("objects", objects), ("trees", trees), ("points", points)):
            for path in (self.store / folder).iterdir():
                data = path.read_bytes()
                used += len(data)
                if folder == "points":
                    point = json.loads(data)
                    self.assertRegex(point["stamp"], r"^[0-9a-f]{32}-[0-9a-f]{8}-[0-9a-f]{16}$")
                    self.assertEqual(path.name, point["stamp"][:32] + "-" + digest(data))
                    self.assertGreater(point["at"], 0)
                    self.assertNotIn(point["kind"], rows)
                    rows[point["kind"]] = dict(point, id=path.name)
                else:
                    self.assertEqual(path.name, digest(data))
                    rows[path.name] = data
        self.assertEqual(json.loads(self.usage.read_bytes()), [used, len(expected)])
        self.assertEqual(points.keys(), expected.keys())
        self.assertEqual(objects, {digest(b): b for contents in expected.values() for b in contents.values()})
        self.assertEqual(set(trees), {p["tree"] for p in points.values()})
        for kind, contents in expected.items():
            point = points[kind]
            files, modes, skipped = json.loads(trees[point["tree"]])
            self.assertEqual(files, {name: digest(data) for name, data in contents.items()})
            self.assertEqual(modes, dict.fromkeys(contents, 0))
            self.assertEqual(skipped, point["skipped"])
            self.assertEqual(point["files"], len(contents))
            self.assertEqual(point["bytes"], sum(map(len, contents.values())))
        return points

    def test_large_snapshot_same_size_edit_across_comparison_boundary(self):
        prefix = b"unchanged line\n" * 40000
        old = {self.file: prefix + b"tail-x"}
        new = {self.file: prefix + b"tail-y"}
        self.doc.write_bytes(old[self.file])
        edit = changes.edit(self.file, ("tail-x", "tail-y"))
        self.responses.extend([
            wire.http(agent.call("read-1", "read", {"path": self.file, "limit": 1})),
            wire.http(agent.call("edit-1", *edit)),
            wire.http(wire.answer(agent.FINAL)),
        ])
        out, err = self.run_client("--protect", "--json")
        self.assertFalse(self.responses)
        results = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([r["bad"] for r in results if r["type"] == "result"], [False, False], err)
        self.assertEqual(self.doc.read_bytes(), new[self.file])
        self.check_store(dict(initial=old, before=old, after=new, final=new))

    def test_protected_edit_and_hybrid_extraction(self):
        # Two paths share an object. The edit changes bytes without changing length.
        (self.work / "copy.txt").write_bytes(self.original)
        old = {self.file: self.original, "copy.txt": self.original}
        new = {**old, self.file: self.original.replace(b"before", b"edited")}
        edit = changes.edit(self.file, ("before", "edited"))
        self.responses.extend([wire.http(agent.call("edit-1", *edit)), wire.http(wire.answer(agent.FINAL))])
        out, err = self.run_client("--protect", "--json")
        self.assertFalse(self.responses)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([row["bad"] for row in rows if row["type"] == "result"], [False])
        self.assertEqual(rows[-1], {"type": "end", "trouble": None})
        self.assertNotIn(agent.SECRET, out + err + str(self.requests))
        self.assertEqual(self.doc.read_bytes(), new[self.file])
        points = self.check_store(dict(initial=old, before=old, after=new, final=new))
        self.assertEqual(len({p["tree"] for p in points.values()}), 2)
        records = self.audit("session", "before", "after", "final")
        session, before, after, final = records
        self.assertIs(session["private"], False)
        self.assertEqual(before["tool"], "edit")
        self.assertEqual(before["id"], points["before"]["id"])
        self.assertEqual(after["before"], before["id"])
        self.assertEqual(after["after"], points["after"]["id"])
        self.assertEqual(after["tool"], "edit")
        self.assertIs(after["ok"], True)
        self.assertEqual(final["id"], points["final"]["id"])
        self.assertIs(final["verified"], False)
        for marker in (agent.SECRET, wire.HIDDEN, *agent.QUESTION.splitlines(), agent.FINAL, "needle.[x]", "edited"):
            self.assertNotIn(marker, str(records))
        self.assertCountEqual(self.reader("--iterations"), list(points.values()))
        result = self.reader("--extract", before["id"], "recovered", "--only", self.file)
        self.assertEqual(result["extracted"], 1)
        self.assertEqual((self.work / "recovered" / self.file).read_bytes(), self.original)
        self.assertFalse((self.work / "recovered/copy.txt").exists())
        self.assertEqual(self.doc.read_bytes(), new[self.file])
        self.assertEqual(len(self.requests), 2)

    def test_repeated_failed_edits_reuse_points_but_keep_both_audit_entries(self):
        miss = changes.edit(self.file, ("absent", "edited"))
        results = changes.Changes.exchange(self, miss, miss, argv=("--protect", "-p", "-"))
        for result in results:
            self.assertTrue(result.startswith("error: "), result)
        self.assertEqual(self.doc.read_bytes(), self.original)
        old = {self.file: self.original}
        points = self.check_store(dict(initial=old, before=old, after=old, final=old))
        records = self.audit("session", "before", "after", "before", "after", "final")
        for serial, offset in ((1, 1), (2, 3)):
            before, after = records[offset:offset + 2]
            self.assertEqual(before["serial"], serial)
            self.assertEqual(before["id"], points["before"]["id"])
            self.assertEqual(after["before"], before["id"])
            self.assertEqual(after["after"], points["after"]["id"])
            self.assertIs(after["ok"], False)
            self.assertEqual(after["changed"], 0)

    def test_reused_before_point_rechecks_objects_before_edit(self):
        first = changes.edit(self.file, ("absent", "edited"))
        second = changes.edit(self.file, ("before", "edited"))
        obj = self.store / "objects" / digest(self.original)
        damaged = self.original.replace(b"before", b"broken")

        def corrupt():
            # The second before tree is identical. A cached ID alone is insufficient.
            obj.write_bytes(damaged)
            return wire.http(agent.call("second", *second))

        self.responses.extend([wire.http(agent.call("first", *first)), corrupt])
        self.run_client("--protect", code=1)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(obj.read_bytes(), damaged)
        self.assertEqual(self.doc.read_bytes(), self.original)
        self.assertEqual(json.loads(self.usage.read_bytes())[1], 3)
        self.audit("session", "before", "after")

    def test_external_change_requires_fresh_read_before_edit(self):
        external = self.original.replace(b"after", b"human")
        edit = changes.edit(self.file, ("before", "edited"))
        failed, read, retry = changes.Changes.exchange(
            self, edit, ("read", {"path": self.file}), edit, argv=("--protect", "-p", "-"),
            before={0: lambda: self.doc.write_bytes(external)})
        self.assertTrue(failed.startswith("error: "), failed)
        self.assertIn("read", failed.lower())
        self.assertIn("human", read)
        self.assertFalse(retry.startswith("error: "), retry)
        self.assertEqual(self.doc.read_bytes(), external.replace(b"before", b"edited"))
        _, first, refused, second, accepted, _ = self.audit("session", "before", "after", "before", "after", "final")
        self.assertIs(refused["ok"], False)
        self.assertIs(accepted["ok"], True)
        self.assertEqual(first["id"], second["id"])
        self.reader("--extract", first["id"], "external", "--only", self.file)
        self.assertEqual((self.work / "external" / self.file).read_bytes(), external)

    def test_large_shrink_reports_unresolved_incident_and_keeps_original(self):
        (self.work / "settings-42.txt").unlink()  # All inputs are now eligible.
        text = "long original line\n" * 32
        self.doc.write_bytes(text.encode())
        edit = changes.edit(self.file, (text, "short"))
        result, = changes.Changes.exchange(self, edit, argv=("--protect", "-p", "-"))
        old, new = {self.file: text.encode()}, {self.file: b"short"}
        points = self.check_store(dict(initial=old, before=old, after=new, incident=new, final=new))
        _, before, incident, after, final = self.audit("session", "before", "incident", "after", "final")
        self.assertEqual(incident["paths"], [self.file])
        self.assertIs(incident["complete"], True)
        self.assertEqual(incident["before"], before["id"])
        self.assertEqual(incident["after"], points["incident"]["id"])
        self.assertEqual(after["after"], incident["after"])
        self.assertIs(after["ok"], True)
        self.assertIn(incident["before"], result)
        self.assertIn(incident["after"], result)
        self.assertIs(final["unresolved"], True)
        self.assertIs(final["verified"], False)
        self.reader("--extract", incident["before"], "original")
        self.assertEqual((self.work / "original" / self.file).read_bytes(), text.encode())
        self.assertEqual(self.doc.read_bytes(), b"short")

    def test_continue_hybrid_journal_without_duplicate_content(self):
        if self.hybrid is None:
            self.skipTest("A separate hybrid executable is required for this interoperability test")
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.assertEqual(self.run_hybrid("--protect", "-p", agent.QUESTION).splitlines(), [agent.FINAL])
        self.assertEqual(len(self.requests), 1)
        old = {self.file: self.original}
        previous = self.check_store(dict(initial=old, final=old))
        used, count = json.loads(self.usage.read_bytes())
        log = self.store / "events.jsonl"
        prefix = log.read_bytes()

        def immutable_files():
            return {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                    for folder in ("objects", "trees") for p in (self.store / folder).iterdir()}

        saved = immutable_files()
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, _ = self.run_client("--protect")
        self.assertEqual(out.splitlines(), [agent.FINAL])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(immutable_files(), saved)
        self.assertTrue(log.read_bytes().startswith(prefix))
        appended = [json.loads(line) for line in log.read_bytes()[len(prefix):].splitlines()]
        self.assertEqual([r["event"] for r in appended], ["session", "final"])

        # The original reader must resolve both generations of IDs in one project.
        points = self.reader("--iterations")
        for point in previous.values():
            points.remove(point)
        self.assertCountEqual([p["kind"] for p in points], ["initial", "final"])
        self.assertEqual({p["tree"] for p in points}, {previous["final"]["tree"]})
        extra = sum((self.store / "points" / p["id"]).stat().st_size for p in points)
        self.assertEqual(json.loads(self.usage.read_bytes()), [used + extra, count + 2])
        final = next(p for p in points if p["kind"] == "final")
        self.assertEqual(appended[-1]["id"], final["id"])
        plan = self.reader("--compare", previous["final"]["id"], final["id"])
        self.assertEqual(plan["ready"] + plan["conflicts"] + plan["unchanged"], [])
        self.assertEqual(plan["skipped"], previous["final"]["skipped"])

    def test_streamed_object_checks_boundaries_and_tail_before_inference(self):
        chunk = 128 * 1024
        payload = bytes(range(256)) * 1024 + b"tail"
        (self.work / "large.bin").write_bytes(payload)
        (self.work / "empty.txt").write_bytes(b"")
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--protect")
        obj = self.store / "objects" / digest(payload)
        self.assertEqual(obj.read_bytes(), payload)
        self.assertEqual((self.store / "objects" / digest(b"")).read_bytes(), b"")
        for offset in (chunk - 1, chunk, len(payload) - 1):
            with self.subTest(offset=offset):
                damaged = bytearray(payload)
                damaged[offset] ^= 1
                self.check_rejection(obj, bytes(damaged))

    def test_corrupt_objects_trees_and_full_store_fail_before_inference(self):
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client("--protect")
        old = {self.file: self.original}
        points = self.check_store(dict(initial=old, final=old))
        used, count = json.loads(self.usage.read_bytes())
        key = digest(self.original)
        tree = self.store / "trees" / points["initial"]["tree"]
        self.check_rejection(self.store / "objects" / key, self.original.replace(b"before", b"BEFORE"))
        # Keep valid JSON in the tree to catch readers that validate only the schema.
        self.check_rejection(tree, tree.read_bytes().replace(key.encode(), b"0" * 64))
        for limit in ([used, 4096], [512 * 1024 * 1024, count]):
            self.check_rejection(self.usage, json.dumps(limit, separators=(",", ":")).encode())

    def check_rejection(self, path, altered):
        with self.subTest(path=path.name, altered=altered[:32]):
            original = path.read_bytes()
            self.assertNotEqual(original, altered)
            if path != self.usage:
                self.assertEqual(len(original), len(altered))
            path.write_bytes(altered)
            try:
                before = agent.files(self.root)
                self.run_client("--protect", code=1)
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(agent.files(self.root), before)
            finally:
                path.write_bytes(original)

    def test_quota_reached_between_initial_and_edit_prevents_change(self):
        def exhaust():
            used, _ = json.loads(self.usage.read_bytes())
            self.usage.write_bytes(f"[{used},4096]".encode())
            return wire.http(agent.call("edit-1", *changes.edit(self.file, ("before", "edited"))))

        self.responses.extend([exhaust, wire.http(wire.answer(agent.FINAL))])
        before = agent.files(self.work)
        self.run_client("--protect", code=1)
        self.assertGreaterEqual(len(self.requests), 1)
        self.assertEqual(json.loads(self.usage.read_bytes())[1], 4096)
        self.assertEqual(agent.files(self.work), before)
        point, = (self.store / "points").iterdir()
        self.assertEqual(json.loads(point.read_bytes())["kind"], "initial")

    def test_environment_opt_in_never_journals_private_chat(self):
        self.env["ZARYA_PROTECT"] = "1"
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, _ = self.run_client()
        self.assertEqual(out.splitlines(), [agent.FINAL])
        old = {self.file: self.original}
        self.check_store(dict(initial=old, final=old))
        before = agent.files(self.root)
        for flag in ("--private", "--incognito", "--chat"):
            with self.subTest(flag=flag):
                self.responses.append(wire.http(wire.answer(agent.FINAL)))
                out, _ = self.run_client(flag)
                self.assertEqual(out.splitlines(), [agent.FINAL])
                self.assertFalse(self.responses)
                self.assertNotIn("tools", self.requests[-1][2])
                seen = len(self.requests)
                for args in ((flag, "--protect"), ("--protect", flag)):
                    self.run_client(*args, code=1)
                    self.assertEqual(len(self.requests), seen)
                self.assertEqual(agent.files(self.root), before)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    Recovery.exe = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) == 3:
        Recovery.hybrid = Path(sys.argv[2]).resolve(strict=True)
        if Recovery.hybrid == Recovery.exe or filecmp.cmp(Recovery.hybrid, Recovery.exe, shallow=False):
            sys.exit("The hybrid executable must be a distinct reference build")
    unittest.main(argv=sys.argv[:1])
