# SPDX-License-Identifier: Apache-2.0
"""Offline publication receipt checks, using a disposable Windows project.

    python -B -X utf8 core/test/native_publication.py path/to/zarya.exe
"""
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent
import native_changes as changes
import native_diff as diff
import native_recovery as recovery


class FileInfo(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD),
                ("created", wintypes.FILETIME), ("accessed", wintypes.FILETIME),
                ("written", wintypes.FILETIME), ("volume", wintypes.DWORD),
                ("size_high", wintypes.DWORD), ("size_low", wintypes.DWORD),
                ("links", wintypes.DWORD), ("high", wintypes.DWORD),
                ("low", wintypes.DWORD)]


def identity(path):
    # Query the actual Windows volume serial and file index, not Python's
    # implementation-dependent st_dev. The descriptor is closed immediately.
    import msvcrt
    api = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandle
    api.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileInfo)]
    api.restype = wintypes.BOOL
    fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        info = FileInfo()
        if not api(msvcrt.get_osfhandle(fd), ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {"volume": info.volume, "high": info.high, "low": info.low}
    finally:
        os.close(fd)


class Publication(unittest.TestCase):
    setUp = recovery.Recovery.setUp
    tearDown = wire.Chat.tearDown
    commands = diff.NativeDiff.commands

    def mark(self, path):
        return dict(identity(path), hash=sha256(path.read_bytes()).hexdigest(), mode=0)

    def records(self):
        return [json.loads(line) for line in (self.store / "events.jsonl").read_bytes().splitlines()]

    def run_client(self, *args):
        return wire.Chat.client(self, *args, "-p", "-", stdin=agent.QUESTION)

    def test_successive_publications_and_foreign_change(self):
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        other = self.work / "neighbour.txt"
        other.write_bytes(b"neighbour before")
        created = self.work / "created.txt"
        first_before = self.mark(self.doc)
        marks = {}

        def after_first():
            marks["first"] = self.mark(self.doc)
            # This is an independent user's change between model calls.
            other.write_bytes(b"neighbour changed by human")

        def after_second():
            marks["second"] = self.mark(self.doc)

        def after_create():
            marks["created"] = self.mark(created)

        calls = [changes.write(self.file, "refused overwrite"),
                 changes.edit(self.file, ("before", "edited")),
                 changes.edit(self.file, ("after", "finished")),
                 changes.write("created.txt", "created by agent 🐈")]
        for i, (name, args) in enumerate(calls):
            self.responses.append(wire.http(agent.call(f"call-{i}", name, args)))
        # These callbacks run when the server receives the next model request,
        # after the preceding tool has completed and its snapshot was recorded.
        def respond(action, body):
            def send():
                action()
                return body
            return send
        self.responses[2] = respond(after_first, self.responses[2])
        self.responses[3] = respond(after_second, self.responses[3])
        self.responses.append(respond(after_create, wire.http(wire.answer(agent.FINAL))))
        self.run_client("--protect")
        self.assertFalse(self.responses)
        results = [request[2]["messages"][-1]["content"] for request in self.requests[1:]]
        self.assertTrue(results[0].startswith("error:"), results[0])
        for result in results[1:]:
            self.assertFalse(result.startswith("error:"), result)
        rows = self.records()
        session = next(row for row in rows if row["event"] == "session")
        befores = [row for row in rows if row["event"] == "before"]
        afters = [row for row in rows if row["event"] == "after"]
        self.assertEqual(len(befores), 4)
        self.assertEqual(len(afters), 4)
        self.assertFalse(afters[0]["ok"])
        self.assertNotIn("publication", afters[0])
        expected = [(self.file, first_before, marks["first"]),
                    (self.file, marks["first"], marks["second"]),
                    ("created.txt", None, marks["created"])]
        for before, after, (path, previous, current) in zip(befores[1:], afters[1:], expected):
            self.assertTrue(after["ok"], after)
            self.assertEqual(before["target_hash"], sha256(path.encode()).hexdigest())
            self.assertEqual(after["before"], before["id"])
            self.assertEqual(after["publication"], {
                "path": path, "task": session["undo_task"], "serial": before["serial"],
                "previous": previous, "current": current,
            })
        self.assertEqual(other.read_bytes(), b"neighbour changed by human")
        self.assertNotIn("neighbour.txt", [row["publication"]["path"] for row in afters if "publication" in row])
        listing = self.commands("/diff --task")
        self.assertIn("M " + self.file + "  [Zarya write]", listing)
        self.assertIn("A created.txt  [Zarya write]", listing)
        self.assertIn("M neighbour.txt  [unattributed]", listing)
        # Changing the previous object breaks attribution even when the
        # hashes still line up. It never transfers authorship to a neighbour.
        journal = self.store / "events.jsonl"
        def rewrite():
            journal.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
        receipt = afters[2]["publication"]
        receipt["previous"]["high"] ^= 1
        rewrite()
        self.assertIn("M " + self.file + "  [unattributed]", self.commands("/diff --task"))
        receipt["previous"]["high"] ^= 1
        for field, value in (("path", "neighbour.txt"), ("serial", 888), ("task", "a" * 32)):
            with self.subTest(field=field):
                original = receipt[field]
                receipt[field] = value
                rewrite()
                self.assertIn("No verified pair", self.commands("/diff --task"))
                receipt[field] = original

    def test_replacement_with_same_bytes_between_edits_breaks_the_chain(self):
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        def replace_with_identical_copy():
            replacement = self.work / "fresh-object.txt"
            replacement.write_bytes(self.doc.read_bytes())
            self.assertNotEqual(identity(replacement), identity(self.doc))
            os.replace(replacement, self.doc)
            return wire.http(agent.call("read", "read", {"path": self.file}))
        self.responses.extend([
            wire.http(agent.call("first", *changes.edit(self.file, ("before", "edited")))),
            replace_with_identical_copy,
            wire.http(agent.call("second", *changes.edit(self.file, ("after", "finished")))),
            wire.http(wire.answer(agent.FINAL))])
        self.run_client("--protect")
        self.assertFalse(self.responses)
        first, second = [r["publication"] for r in self.records() if "publication" in r]
        self.assertEqual(first["current"]["hash"], second["previous"]["hash"])
        self.assertNotEqual(first["current"], second["previous"])
        self.assertIn("M " + self.file + "  [unattributed]", self.commands("/diff --task"))

    def test_identical_replacement_after_initial_is_not_attributed(self):
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        marks = {"initial": self.mark(self.doc)}

        def replace_before_first_tool():
            replacement = self.work / "replacement-before.txt"
            replacement.write_bytes(self.doc.read_bytes())
            marks["replacement"] = self.mark(replacement)
            self.assertEqual(marks["initial"]["hash"], marks["replacement"]["hash"])
            self.assertNotEqual(identity(replacement), identity(self.doc))
            os.replace(replacement, self.doc)
            return wire.http(agent.call("edit", *changes.edit(self.file, ("before", "edited"))))

        self.responses.extend([replace_before_first_tool, wire.http(wire.answer(agent.FINAL))])
        self.run_client("--protect")
        self.assertFalse(self.responses)
        self.assertEqual(self.doc.read_bytes(), self.original.replace(b"before", b"edited"))
        self.assertFalse(self.requests[1][2]["messages"][-1]["content"].startswith("error:"))
        receipts = [row["publication"] for row in self.records() if "publication" in row]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["path"], self.file)
        self.assertEqual(receipts[0]["previous"], marks["replacement"])
        self.assertEqual(receipts[0]["current"], self.mark(self.doc))
        listing = self.commands("/diff --task")
        self.assertIn("M " + self.file + "  [unattributed]", listing)
        self.assertNotIn("M " + self.file + "  [Zarya write]", listing)

    def test_identical_replacement_after_receipt_is_not_attributed(self):
        self.env.pop("ZARYA_TRACE", None)
        (self.work / ".env").unlink()
        (self.work / "settings-42.txt").unlink()
        marks = {}

        def replace_before_final_snapshot():
            marks["published"] = self.mark(self.doc)
            replacement = self.work / "replacement-after.txt"
            replacement.write_bytes(self.doc.read_bytes())
            marks["replacement"] = self.mark(replacement)
            self.assertEqual(marks["published"]["hash"], marks["replacement"]["hash"])
            self.assertNotEqual(identity(replacement), identity(self.doc))
            os.replace(replacement, self.doc)
            return wire.http(wire.answer(agent.FINAL))

        self.responses.extend([
            wire.http(agent.call("edit", *changes.edit(self.file, ("before", "edited")))),
            replace_before_final_snapshot,
        ])
        self.run_client("--protect")
        self.assertFalse(self.responses)
        self.assertEqual(self.doc.read_bytes(), self.original.replace(b"before", b"edited"))
        self.assertFalse(self.requests[1][2]["messages"][-1]["content"].startswith("error:"))
        receipts = [row["publication"] for row in self.records() if "publication" in row]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["path"], self.file)
        self.assertEqual(receipts[0]["current"], marks["published"])
        self.assertEqual(self.mark(self.doc), marks["replacement"])
        listing = self.commands("/diff --task")
        self.assertIn("M " + self.file + "  [unattributed]", listing)
        self.assertNotIn("M " + self.file + "  [Zarya write]", listing)

    def test_private_never_writes_receipts(self):
        self.env["ZARYA_PROTECT"] = "1"
        self.responses.append(wire.http(wire.answer(agent.FINAL)))
        self.run_client()
        before = agent.files(self.root)
        for flag in ("--private", "--incognito", "--chat"):
            with self.subTest(flag=flag):
                self.responses.append(wire.http(wire.answer(agent.FINAL)))
                self.run_client(flag)
                self.assertFalse(self.responses)
                self.assertNotIn("tools", self.requests[-1][2])
                self.assertEqual(agent.files(self.root), before)
                self.assertFalse(any("publication" in row for row in self.records()))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    Publication.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
