# SPDX-License-Identifier: Apache-2.0
"""Check offline Windows recovery commands and optionally cross-check a hybrid client.

    python -B -X utf8 core/test/native_iterations.py path/to/standalone.exe [path/to/full-hybrid.exe]
"""
import filecmp
import json
from pathlib import Path
import stat
import subprocess
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_recovery as recovery


class Iterations(unittest.TestCase):
    hybrid = None
    setUp = recovery.Recovery.setUp
    tearDown = wire.Chat.tearDown

    def capture(self):
        # The optional hybrid seeds an independently implemented format; without
        # it, validate native snapshots against known bytes and content hashes.
        folder = self.store / "points"
        previous = set(folder.glob("*"))
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        if self.hybrid is not None:
            result = recovery.Recovery.run_hybrid(self, "--protect", "-p", agent.QUESTION)
        else:
            result, _ = wire.Chat.client(self, "--protect", "-p", "-", stdin=agent.QUESTION)
        self.assertEqual(result.splitlines(), [agent.FINAL])
        self.assertFalse(self.responses)
        points = {json.loads(p.read_bytes())["kind"]: p.name for p in set(folder.iterdir()) - previous}
        self.assertEqual(set(points), {"initial", "final"})
        for name in points.values():
            data = (folder / name).read_bytes()
            self.assertEqual(name.split("-", 1)[1], recovery.digest(data))
            point = json.loads(data)
            tree = (self.store / "trees" / point["tree"]).read_bytes()
            self.assertEqual(recovery.digest(tree), point["tree"])
            files, _, _ = json.loads(tree)
            for digest in files.values():
                self.assertEqual(recovery.digest((self.store / "objects" / digest).read_bytes()), digest)
        return points["final"]

    def offline(self, exe, *args, reject=False):
        env = self.env.copy()
        del env["ZARYA_URL"]
        if exe == self.hybrid:
            env.update(ZARYA_LUA=str(self.hybrid.parent / "lua"), ZARYA_WALL="0")
        seen = len(self.requests)
        p = subprocess.run([exe, *args], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
        self.assertEqual(len(self.requests), seen)
        self.assertEqual(p.returncode, int(reject), (exe, args, p.stderr[-500:], p.stdout[-500:]))
        self.assertNotIn(agent.SECRET.encode(), p.stdout + p.stderr)
        if reject:
            self.assertEqual(p.stdout, b"")
            self.assertTrue(p.stderr.strip())
            return None
        return json.loads(p.stdout)

    def checked_offline(self, *args, reject=False):
        before = agent.files(self.root)
        if self.hybrid is not None:
            reference = self.offline(self.hybrid, *args, reject=reject)
            self.assertEqual(agent.files(self.root), before)
        result = self.offline(self.exe, *args, reject=reject)
        self.assertEqual(agent.files(self.root), before)
        if self.hybrid is not None:
            self.assertEqual(result, reference)
        return result

    def extract(self, point, expected, *options):
        # Use distinct fresh destinations. Neither reader can reuse the other's output.
        pairs = [(self.exe, "новая копия")]
        if self.hybrid is not None:
            pairs.insert(0, (self.hybrid, "old copy"))
        for exe, name in pairs:
            before = agent.files(self.root)
            result = self.offline(exe, "--extract", point, name, *options)
            self.assertEqual(result, {"id": point, "extracted": len(expected)})
            target = (self.work / name).relative_to(self.root)
            before[target] = "directory"
            for filename, data in expected.items():
                path = target / filename
                before[path.parent] = "directory"
                before[path] = data
            self.assertEqual(agent.files(self.root), before)

    def test_empty_history_needs_no_endpoint(self):
        before = agent.files(self.work)
        for exe in ((self.exe, self.hybrid) if self.hybrid is not None else (self.exe,)):
            self.assertEqual(self.offline(exe, "--iterations"), [])
            self.assertEqual(agent.files(self.work), before)
        self.assertFalse(self.requests)

    def test_listing_and_three_way_plan(self):
        deleted, added, changed = (self.work / n for n in ("gone.txt", "new.txt", "mode.txt"))
        deleted.write_bytes(b"deleted")
        changed.write_bytes(b"same bytes")
        first = self.capture()
        self.doc.write_bytes(self.original.replace(b"before", b"edited"))
        deleted.unlink()
        added.write_bytes(b"added")
        changed.chmod(stat.S_IREAD)
        last = self.capture()
        self.doc.write_bytes(self.original.replace(b"before", b"manual"))
        added.unlink()
        folder = self.store / "points"
        (folder / ".tmp-unpublished").write_bytes(b"unfinished")
        rows = self.checked_offline("--iterations")
        self.assertEqual([row["id"] for row in rows], sorted(p.name for p in folder.iterdir()
                                                           if not p.name.startswith(".tmp-")))
        self.assertEqual(len(rows), 4)
        self.assertEqual(self.checked_offline("--compare", first, last),
                         dict(before=first, after=last, ready=["gone.txt", "mode.txt"],
                              unchanged=["new.txt"], conflicts=[self.file], skipped=["settings-42.txt"]))
        self.doc.write_bytes(self.original)
        changed.chmod(stat.S_IWRITE)
        plan = self.checked_offline("--compare", first, last)
        self.assertEqual(plan["unchanged"], ["mode.txt", "new.txt", self.file])
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.doc)
        self.assertEqual(self.checked_offline("--compare", first, last)["conflicts"], [self.file])

    def test_complete_binary_and_readonly_extraction(self):
        (self.work / "settings-42.txt").unlink()
        asset = self.work / "asset"
        asset.write_bytes(b"\x00\xff\x01")
        asset.chmod(stat.S_IREAD)
        (self.work / "empty").write_bytes(b"")
        point = self.capture()
        self.doc.unlink()
        self.extract(point, {self.file: self.original, "empty": b"", "asset": asset.read_bytes()})
        for name in (("old copy", "новая копия") if self.hybrid is not None else ("новая копия",)):
            mode = (self.work / name / "asset").stat().st_file_attributes
            self.assertTrue(mode & stat.FILE_ATTRIBUTE_READONLY)

    def test_partial_selection_and_current_permissions(self):
        (self.work / "a.txt").write_bytes(b"first")
        point = self.capture()
        self.doc.write_bytes(b"later edit")
        select = ("--only", self.file, "--only", "a.txt", "--only", self.file)
        self.extract(point, {"a.txt": b"first", self.file: self.original}, *select)
        self.checked_offline("--extract", point, "all", reject=True)
        for dest in ("новая копия", "missing/subdir", "../outside/copy", str(self.store / "copy")):
            with self.subTest(dest=dest):
                self.checked_offline("--extract", point, dest, *select, reject=True)
        for name in ("settings-42.txt", ".env", "../a.txt", "unknown.txt"):
            with self.subTest(name=name):
                self.checked_offline("--extract", point, "out", "--only", name, reject=True)
        # Revoking access after capture blocks the whole selection, even when
        # an earlier alphabetic entry is still readable.
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.doc)
        self.checked_offline("--extract", point, "out", *select, reject=True)

    def test_extract_rejects_redirected_destination(self):
        import _winapi
        point = self.capture()
        try:
            _winapi.CreateJunction(str(self.outside), str(self.work / "junction"))
        except PermissionError:
            self.skipTest("Host denied fixture junction creation")
        self.checked_offline("--extract", point, "junction/out", "--only", self.file, reject=True)

    def test_extract_rejects_linked_object(self):
        point = self.capture()
        obj = self.store / "objects" / recovery.digest(self.original)
        try:
            (self.outside / "alias").hardlink_to(obj)
        except PermissionError:
            self.skipTest("Host denied fixture hard link creation")
        self.checked_offline("--extract", point, "out", "--only", self.file, reject=True)

    def test_same_length_corruption_prevents_partial_extraction(self):
        (self.work / "a.txt").write_bytes(b"first")
        point = self.capture()
        record = self.store / "points" / point
        tree = self.store / "trees" / json.loads(record.read_bytes())["tree"]
        key = recovery.digest(self.original)
        obj = self.store / "objects" / key
        for path, old, new in ((record, b'"final"', b'"other"'), (tree, key.encode(), b"0" * 64),
                               (obj, b"before", b"edited")):
            with self.subTest(kind=path.parent.name):
                original = path.read_bytes()
                damaged = original.replace(old, new)
                self.assertNotEqual(damaged, original)
                self.assertEqual(len(damaged), len(original))
                path.write_bytes(damaged)
                try:
                    if path == record:
                        self.checked_offline("--iterations", reject=True)
                    if path != obj:
                        self.checked_offline("--compare", point, point, reject=True)
                    self.checked_offline("--extract", point, "out", "--only", "a.txt", "--only", self.file,
                                         reject=True)
                finally:
                    path.write_bytes(original)

    def test_invalid_options_and_unknown_ids(self):
        point = self.capture()
        absent = "0" * 32 + "-" + "0" * 64
        for args in (("--only", self.file), ("--iterations", "--only", self.file),
                     ("--iterations", "--compare", point, point), ("--private", "--iterations"),
                     ("--compare", point), ("--compare", point, absent), ("--extract", point),
                     ("--extract", point, "out", "--only"), ("--extract", "../" + point, "out")):
            with self.subTest(args=args):
                self.checked_offline(*args, reject=True)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    Iterations.exe = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) == 3:
        Iterations.hybrid = Path(sys.argv[2]).resolve(strict=True)
        if Iterations.hybrid == Iterations.exe or filecmp.cmp(Iterations.hybrid, Iterations.exe, shallow=False):
            sys.exit("The hybrid executable must be a distinct reference build")
    unittest.main(argv=sys.argv[:1])
