# SPDX-License-Identifier: Apache-2.0
"""Exercise offline worker views in disposable Windows directories.

    python -B core/test/native_worker.py path/to/zarya.exe
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import blood_chat as wire
import native_agent as agent
from native_agent import files
from native_changes import edit


def selection(paths):
    return [word for path in paths for word in ("--only", path)]


class WorkerView(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="zarya worker ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "рабочий проект"
        self.home = self.root / "home"
        self.scratch = self.root / "local temp"
        self.outside = self.root / "outside"
        for folder in (self.work, self.scratch, self.home, self.outside):
            folder.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "OS", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
            "PATH", "PATHEXT"}}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), ZARYA_HOME=str(self.home),
                        APPDATA=str(self.home), LOCALAPPDATA=str(self.home), TMP=str(self.scratch),
                        TEMP=str(self.scratch), TMPDIR=str(self.scratch))
        self.name = "src/entry.zrx"
        self.put(self.name, b"initial\n")
        (self.outside / "other").write_bytes(b"outside-marker")

    def put(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def client(self, args, payload=b""):
        return subprocess.run([self.exe, "--worker-view", *args], cwd=self.work, env=self.env,
                              input=payload, capture_output=True, timeout=12)

    def reject(self, *args):
        before = files(self.root)
        p = self.client(args)
        self.assertEqual(p.returncode, 1, (args, p.stdout, p.stderr))
        self.assertFalse(p.stdout.strip())
        self.assertTrue(p.stderr.strip())
        self.assertNotIn(b"outside-marker", p.stderr)
        self.assertEqual(files(self.root), before, "invalid selection left a partial view or changed the source")

    def view(self, expected):
        before = files(self.work)
        p = self.client(selection(expected))
        self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        manifest = json.loads(p.stdout.decode("utf8"))
        view = Path(manifest["path"])
        self.assertTrue(view.is_absolute())
        self.assertTrue(view.resolve(strict=True).is_relative_to(self.scratch))
        self.assertNotEqual(view.resolve(), self.scratch)
        self.assertEqual(set(manifest["files"]), set(expected))
        contents = {}
        for name, data in expected.items():
            self.assertEqual(manifest["files"][name]["sha256"], hashlib.sha256(data).hexdigest())
            self.assertFalse((view / name).samefile(self.work / name))
            self.assertEqual((view / name).stat().st_nlink, 1)
            contents[name] = data
            for parent in Path(name).parents:
                if parent != Path("."):
                    contents[parent.as_posix()] = "directory"
        self.assertEqual({k.as_posix(): v for k, v in files(view).items()}, contents)
        self.assertEqual(files(self.work), before)
        self.assertFalse(files(self.home))
        return view

    @unittest.skipUnless(shutil.which("git"), "Git is required for the dirty index fixture")
    def test_selection_takes_current_bytes_and_omits_unselected_trees(self):
        # The real index has different bytes. No commit, hooks or user configuration.
        env = self.env | dict(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=self.work,
                                  env=env, check=True, capture_output=True, timeout=8).stdout

        git("init", "--quiet", "--template=")
        git("add", "--", self.name)
        self.assertEqual(git("show", ":" + self.name), b"initial\n")
        expected = {self.name: b"\xef\xbb\xbfdirty\r\n", "схемы/новая 1.oddity": b"\x00\xfe\xff",
                    "empty": b"", "bun.lock": b"{}", "package.json": b"{}", "Cargo.toml": b"[workspace]"}
        for name, data in expected.items():
            self.put(name, data)
        for name in ("node_modules/npm-lib/package.json", "node_modules/.bun/dep/node_modules/dep/index.js",
                     ".bun/install/cache/archive", "target/debug/deps/example.rlib", "target/CACHEDIR.TAG",
                     "vendor/source.txt", "unrelated/ordinary.zrx", ".env", ".cache/object"):
            self.put(name, b"unselected")
        self.view(expected)

    def test_parallel_views_do_not_alias_each_other_or_the_project(self):
        expected = {self.name: b"initial\n"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = pool.map(self.view, [expected, expected])
        self.assertFalse(left.samefile(right))
        (left / self.name).write_bytes(b"worker change")
        self.assertEqual((right / self.name).read_bytes(), expected[self.name])
        self.assertEqual((self.work / self.name).read_bytes(), expected[self.name])

    def test_scoped_worker_sees_only_the_supplied_inputs(self):
        shared = "shared/scheme"
        self.put(shared, b"unchanged\n")
        self.put("unselected", b"not-for-worker")
        view = self.view({self.name: b"initial\n", shared: b"unchanged\n"})
        case = wire.Chat()
        case.exe = self.exe
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.work = view
        case.env.update(self.env)
        calls = [
            ("read", {"path": "unselected"}),
            edit(shared, ("unchanged", "lost")),
            edit(self.name, ("initial", "proposal")),
            ("read", {"path": self.name}),
        ]
        for i, (tool, args) in enumerate(calls):
            case.responses.append(wire.http(agent.call(f"step-{i}", tool, args)))
        case.responses.append(wire.http(wire.answer(agent.FINAL)))
        out, err = case.client("--allow-write", self.name, "-p", "-", stdin=agent.QUESTION)
        case.tearDown()
        self.assertEqual(out.strip(), agent.FINAL)
        messages = case.requests[-1][2]["messages"]
        self.assertIn("The host manages version control and dependencies.", messages[0]["content"])
        self.assertNotIn("not-for-worker", str(messages) + out + err)
        results = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertTrue(results[0].startswith("error:"))
        self.assertEqual(results[1], "error: file outside assigned write scope")
        self.assertEqual(results[-1], "proposal\n")
        self.assertEqual((view / shared).read_bytes(), b"unchanged\n")
        self.assertEqual((self.work / self.name).read_bytes(), b"initial\n")
        self.assertFalse(files(self.home))

    def test_json_input_is_an_exact_list_and_can_exceed_the_windows_command_line(self):
        names = [f"sources/{i:04d}-" + "x" * 76 + ".raw" for i in range(360)]
        for name in names:
            self.put(name, name.encode())
        raw = json.dumps(names[::-1]).encode()
        self.assertGreater(len(raw), 32767)
        p = self.client(["--manifest", "-"], raw)
        self.assertEqual(p.returncode, 0, p.stderr)
        receipt = json.loads(p.stdout)
        self.assertEqual(list(receipt["files"]), names)
        view = Path(receipt["path"])
        self.assertFalse((view / self.name).exists())
        for name in names:
            self.assertEqual((view / name).read_bytes(), name.encode())

    def test_invalid_manifest_does_not_default_to_a_full_copy(self):
        for data in (b"", b"{}", b"[]", b"null", b"[1]", b'["src/entry.zrx"] trailing',
                     b'["src/entry.zrx", "./src/entry.zrx"]', b'["src/entry.zrx", "missing"]'):
            with self.subTest(data=data):
                p = self.client(["--manifest", "-"], data)
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertFalse(p.stdout)
                self.assertFalse(files(self.scratch))

    def test_temp_inside_project_is_refused(self):
        for tmp in (self.work, self.work / "src", self.home, self.scratch / ".git" / "objects"):
            tmp.mkdir(exist_ok=True, parents=True)
            self.env.update(TMP=str(tmp), TEMP=str(tmp))
            self.reject(*selection([self.name]))

    def test_temp_redirected_into_project_is_refused(self):
        import _winapi
        junction = self.scratch / "redirect"
        try:
            _winapi.CreateJunction(str(self.work / "src"), str(junction))
        except PermissionError:
            self.skipTest("Host denied fixture junction creation")
        self.addCleanup(junction.rmdir)
        self.env.update(TMP=str(junction), TEMP=str(junction))
        self.reject(*selection([self.name]))

    def test_selection_is_required_unambiguous_and_exact_case(self):
        for args in ([], ["--only"], ["--only", ""], [self.name],
                     ["--only", self.name, "--sandbox"], ["--only", self.name, "--only"]):
            with self.subTest(args=args):
                self.reject(*args)
        for names in (("src",), ("missing",), ("Src/entry.zrx",), ("src/Entry.zrx",),
                      (self.name, "missing"), (self.name, self.name), (self.name, "./" + self.name),
                      (self.name, "src\\entry.zrx"), (self.name, "SRC/ENTRY.ZRX"),
                      (self.name, "src"), (self.name, self.name + "/child")):
            with self.subTest(names=names):
                self.reject(*selection(names))

    def test_unsafe_names_and_configured_secret_are_rejected_before_copy(self):
        for name in (".git/config", ".env", "src/signing.key", "src/plugin.DLL", "node_modules/pkg/file",
                     ".cache/file", "venv/script", "src/personal.data"):
            self.put(name, b"outside-marker")
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(self.work / "src/personal.data")
        for name in (".git/config", ".env", "src/signing.key", "src/plugin.DLL", "node_modules/pkg/file",
                     ".cache/file", "venv/script", "src/personal.data", "../outside/other", "src/../src/entry.zrx",
                     str(self.outside / "other"), self.name + ":stream", "NUL", "src//entry.zrx", "src/*.zrx"):
            with self.subTest(name=name):
                self.reject(*selection([self.name, name]))

    def test_rejects_junction_to_outside(self):
        import _winapi
        junction = self.work / "linked"
        try:
            _winapi.CreateJunction(str(self.outside), str(junction))
        except PermissionError:
            self.skipTest("Host denied fixture junction creation")
        self.addCleanup(junction.rmdir)
        self.reject(*selection([self.name, "linked/other"]))

    def test_rejects_hardlinked_file(self):
        try:
            (self.work / "linked").hardlink_to(self.outside / "other")
        except PermissionError:
            self.skipTest("Host denied fixture hard link creation")
        self.reject(*selection([self.name, "linked"]))


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    WorkerView.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
