# SPDX-License-Identifier: Apache-2.0
"""Collect isolated Windows worker edits using real --worker-view receipts.

    python -B -X utf8 core/test/native_collect.py path/to/zarya.exe
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from threading import Barrier
import unittest

import blood_chat as wire
import native_agent as agent
from native_agent import files
from native_changes import edit
import native_sandbox as sandbox
import native_worker as worker


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def snapshot(root):
    # Include file identity and mode. Do not follow a junction even in a failed test.
    result = {}
    for name, data in files(root).items():
        info = (root / name).lstat()
        result[name] = (data, info.st_ino, info.st_file_attributes, info.st_mtime_ns)
    return result


class Collect(unittest.TestCase):
    setUp = worker.WorkerView.setUp
    put = worker.WorkerView.put
    client = worker.WorkerView.client

    def receipt(self, *names):
        p = self.client(worker.selection(names or [self.name]))
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def collect(self, batch, *args):
        data = batch if isinstance(batch, bytes) else encode(batch)
        return subprocess.run([self.exe, "--worker-collect", *args], cwd=self.work, env=self.env,
                              input=data, capture_output=True, timeout=12)

    def reject(self, batch, *args):
        before = snapshot(self.root)
        p = self.collect(batch, *args)
        self.assertEqual(p.returncode, 1, (p.stdout, p.stderr))
        self.assertEqual(p.stdout, b"")
        self.assertTrue(p.stderr.strip())
        for marker in (str(self.root).encode(), self.name.encode(), b"entry.zrx", b"zarya-worker-",
                       b"outside-marker", b"worker-marker", b"original-marker"):
            self.assertNotIn(marker.lower(), p.stderr.lower())
        self.assertEqual(snapshot(self.root), before, "partial collection or modified input")

    def merged(self, batch, expected):
        before = snapshot(self.root)
        p = self.collect(batch)
        self.assertEqual(p.returncode, 0, p.stderr)
        receipt = json.loads(p.stdout)
        self.assertEqual(set(receipt), {"path", "files"})
        folder = Path(receipt["path"])
        self.assertTrue(folder.is_absolute())
        self.assertEqual(folder.resolve(strict=True).parent, self.scratch)
        self.assertNotIn(folder.relative_to(self.root), before)
        tree = {}
        marks = {}
        for name, data in expected.items():
            leaf = folder / name
            tree[Path(name)] = data
            for parent in Path(name).parents:
                if parent != Path("."):
                    tree[parent] = "directory"
            mode = (self.work / name).stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
            self.assertEqual(leaf.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY, mode)
            self.assertEqual(leaf.stat().st_nlink, 1)
            marks[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "mode": mode}
        self.assertEqual(receipt["files"], marks)
        self.assertEqual(files(folder), tree)
        # The new result changes only the timestamp of its parent in the old tree.
        after = snapshot(self.root)
        del before[self.scratch.relative_to(self.root)]
        del after[self.scratch.relative_to(self.root)]
        self.assertEqual({k: v for k, v in after.items() if not (self.root / k).is_relative_to(folder)}, before)
        return folder

    def test_shared_inputs_and_disjoint_edits_in_either_order(self):
        other = "схемы/новая 1.oddity"
        inputs = {self.name: b"initial\n", other: b"\x00\xff", "bun.lock": b"{}", "Cargo.lock": b"# lock",
                  "package-lock.json": b"{}", "src/shared": b"unchanged"}
        for name, data in inputs.items():
            self.put(name, data)
        for name in ("node_modules/.bun/lib/index.js", ".bun/install/cache/pkg", "target/debug/deps/x",
                     "vendor/third-party", ".env", "unselected"):
            self.put(name, b"outside-marker")
        (self.work / "bun.lock").chmod(stat.S_IREAD)
        left = self.receipt(self.name, other, "src/shared", "bun.lock", "package-lock.json")
        right = self.receipt(self.name, other, "src/shared", "bun.lock", "Cargo.lock")
        inputs[self.name] = b"\xef\xbb\xbfworker-marker\r\n"
        inputs[other] = b"\x00\x80changed"
        (Path(left["path"]) / self.name).write_bytes(inputs[self.name])
        (Path(right["path"]) / other).write_bytes(inputs[other])
        batch = [{"view": left, "write": [r".\src\entry.zrx", "./src/shared"]},
                 {"view": right, "write": [other]}]
        first = self.merged(batch, inputs)
        second = self.merged(batch[::-1], inputs)
        self.assertFalse(first.samefile(second))

    def test_exact_limits_and_unchanged_assignments(self):
        names = [f"items/{i}.zrx" for i in range(129)]
        for name in names:
            self.put(name, name.encode())
        worker_a = self.receipt(*names)
        self.reject([{"view": worker_a, "write": names}])
        self.merged([{"view": worker_a, "write": names[:128]}], {n: n.encode() for n in names})
        batch = [{"view": self.receipt(n), "write": [n]} for n in names[:9]]
        self.reject(batch)
        self.merged(batch[:8], {n: n.encode() for n in names[:8]})

    def test_assignments_are_exact_disjoint_and_bound_to_their_own_view(self):
        self.put("other", b"original-marker")
        left = self.receipt(self.name, "other")
        right = self.receipt(self.name)
        first = {"view": left, "write": [self.name]}
        for names in ([], [self.name, "./" + self.name], ["Src/entry.zrx"], ["src/Entry.zrx"],
                      ["src"], ["../outside/other"], ["other"], ["missing"]):
            with self.subTest(names=names):
                self.reject([{"view": right, "write": names}])
        self.reject([first, {"view": left, "write": ["other"]}])
        self.reject([first, {"view": right, "write": [r"src\entry.zrx"]}])
        (Path(left["path"]) / "other").write_bytes(b"worker-marker")
        self.reject([first])
        self.reject([first, {"view": self.receipt("other"), "write": ["other"]}])

    def test_strict_request_and_receipt_fields(self):
        receipt = self.receipt()
        batch = [{"view": receipt, "write": [self.name]}]
        raw = encode(batch)
        for data in (b"", b"[]", b"{}", b"[null]", raw + b" null", [receipt],
                     [{"view": receipt, "write": self.name}], [dict(batch[0], extra=1)]):
            self.reject(data)
        self.reject(batch, "--sandbox")
        for key, value in (("view", receipt), ("write", [self.name]), ("path", receipt["path"]),
                           ("files", receipt["files"]), (self.name, receipt["files"][self.name]),
                           ("size", len(b"initial\n"))):
            field = encode(key) + b":"
            self.assertIn(field, raw)
            self.reject(raw.replace(field, field + encode(value) + b"," + field, 1))
        for key, value in (("mode", 2), ("size", 999), ("sha256", "0" * 64)):
            invalid = json.loads(raw)
            invalid[0]["view"]["files"][self.name][key] = value
            self.reject(invalid)

    def test_stale_source_mode_or_same_size_bytes_abort_the_entire_batch(self):
        self.put("shared", b"original-marker")
        left = self.receipt()
        (Path(left["path"]) / self.name).write_bytes(b"worker-marker")
        batch = [{"view": left, "write": [self.name]}, {"view": self.receipt("shared"), "write": ["shared"]}]
        source = self.work / "shared"
        source.write_bytes(b"ORIGINAL-marker")
        self.reject(batch)
        source.write_bytes(b"original-marker")
        source.chmod(stat.S_IREAD)
        self.reject(batch)

    def test_unlisted_entries_missing_files_and_wrong_case_are_refused(self):
        receipt = self.receipt()
        batch = [{"view": receipt, "write": [self.name]}]
        root = Path(receipt["path"])
        for extra in (root / "surprise", root / "src/.env"):
            extra.write_bytes(b"worker-marker")
            self.reject(batch)
            extra.unlink()
        extra = root / "src/node_modules"
        extra.mkdir()
        self.reject(batch)
        extra.rmdir()
        target = root / self.name
        target.rename(root / "src/temporary")
        (root / "src/temporary").rename(root / "src/Entry.zrx")
        self.reject(batch)
        (root / "src/Entry.zrx").unlink()
        self.reject(batch)
        (root / "src").rmdir()
        self.reject(batch)

    def test_view_must_be_a_worker_root_in_the_current_temp_directory(self):
        receipt = self.receipt()
        original = Path(receipt["path"])
        for root in (self.work, self.home, self.scratch, self.outside / original.name, self.scratch / "ordinary"):
            if not root.exists():
                original.rename(root)
                original = root
            self.reject([{"view": dict(receipt, path=str(root)), "write": [self.name]}])

    def test_linked_output_cannot_be_collected(self):
        receipt = self.receipt()
        target = Path(receipt["path"]) / self.name
        target.unlink()
        try:
            target.hardlink_to(self.outside / "other")
        except PermissionError:
            self.skipTest("Host denied fixture hard link creation")
        self.reject([{"view": receipt, "write": [self.name]}])

    def test_worker_cannot_reclassify_or_replace_a_read_only_input(self):
        (self.work / self.name).chmod(stat.S_IREAD)
        receipt = self.receipt()
        target = Path(receipt["path"]) / self.name
        batch = [{"view": receipt, "write": [self.name]}]
        target.chmod(stat.S_IWRITE)
        self.reject(batch)
        target.write_bytes(b"worker-marker")
        target.chmod(stat.S_IREAD)
        self.reject(batch)

    @unittest.skipUnless(os.environ.get("ZARYA_TEST_BUN") and os.environ.get("ZARYA_BASH"),
                         "optional local Bun and PSEC-capable Git Bash")
    def test_two_concurrent_clients_and_one_isolated_host_build(self):
        # Each scripted server holds the initial response until both Blood
        # processes are active. Neither worker sees a toolchain or dependency tree.
        barrier = Barrier(2)

        class Replies(list):
            def pop(self, index):
                if len(self) == 2:
                    barrier.wait(timeout=8)
                return super().pop(index)

        main = b'import a from "./a"; import b from "./b"; console.log(a + b);\n'
        self.put("main.js", main)
        self.put("node_modules/.bun/example/file", b"outside-marker")
        self.put("target/output", b"outside-marker")
        self.put("custom cache/artifact", b"outside-marker")
        expected = {"main.js": main}
        batch, clients = [], []
        for name, value in [("a.js", 17), ("b.js", 25)]:
            self.put(name, b"export default 0;\n")
            expected[name] = f"export default {value};\n".encode()
            receipt = self.receipt("main.js", name)
            batch.append({"view": receipt, "write": [name]})
            case = wire.Chat()
            case.exe = self.exe
            case.setUp()
            self.addCleanup(case.doCleanups)
            case.work = Path(receipt["path"])
            case.env.update(self.env)
            change = edit(name, ("default 0", f"default {value}"))
            case.responses = Replies([wire.http(agent.call("edit", *change)), wire.http(wire.answer(agent.FINAL))])
            clients.append((case, name))
        original = snapshot(self.work)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(case.client, "--allow-write", name, "-p", "-", stdin=agent.QUESTION)
                    for case, name in clients]
            for job, (case, _) in zip(jobs, clients):
                self.assertEqual(job.result()[0].strip(), agent.FINAL)
                case.tearDown()
                self.assertFalse(case.responses)
                self.assertNotIn("outside-marker", str(case.requests))
        combined = self.merged(batch, expected)
        verifier = wire.Chat()
        verifier.exe = self.exe
        sandbox.Sandbox.setUp(verifier)
        self.addCleanup(verifier.doCleanups)
        verifier.work = combined
        verifier.env.update(TMP=str(self.scratch), TEMP=str(self.scratch))
        tools = verifier.root / "trusted"
        tools.mkdir()
        shutil.copyfile(os.environ["ZARYA_TEST_BUN"], tools / "bun.exe")
        verifier.env["PATH"] = str(tools) + os.pathsep + verifier.env["PATH"]
        steps = [dict(argv=["bun.exe", "build", "./main.js", "--outfile=out/app.js"], output="out"),
                 dict(argv=["bun.exe", "--no-env-file", "--no-install", "./out/app.js"])]
        for i, args in enumerate(steps):
            verifier.responses.append(wire.http(agent.call(f"step-{i}", "bash", args)))
        verifier.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, _ = verifier.client("--sandbox", "--allow-output", "out", "--json", "-p", "-", stdin=agent.QUESTION)
        verifier.tearDown()
        results = [row for row in map(json.loads, out.splitlines()) if row["type"] == "result"]
        self.assertEqual([row["exit"] for row in results], [0, 0], results)
        self.assertEqual(results[1]["text"].strip(), "42")
        self.assertEqual(snapshot(self.work), original)
        self.assertFalse((combined / "node_modules").exists())
        for case, name in clients:
            self.assertEqual(files(case.work), {Path(name): expected[name], Path("main.js"): main})

    def test_junction_cannot_substitute_for_a_worker_directory(self):
        import _winapi
        receipt = self.receipt()
        folder = Path(receipt["path"]) / "src"
        moved = self.outside / "moved"
        folder.rename(moved)
        try:
            _winapi.CreateJunction(str(moved), str(folder))
        except PermissionError:
            self.skipTest("Host denied fixture junction creation")
        self.addCleanup(folder.rmdir)
        self.reject([{"view": receipt, "write": [self.name]}])


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    Collect.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
