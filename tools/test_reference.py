"""Legacy build tests for the reference checkout only."""
from argparse import Namespace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import project


class ReferenceSetup(unittest.TestCase):
    @patch("builtins.print")
    @patch.object(project, "RESOURCES", ())
    def test_blood_build_modes(self, _print):
        with tempfile.TemporaryDirectory() as temp, patch.object(project, "run") as cargo:
            root = Path(temp)
            target = root/"target"
            (target/"release").mkdir(parents=True)
            (target/"release"/project.PROGRAM).write_bytes(b"client")
            compiler = root/"patched blood.exe"
            compiler.touch()
            # The same target can hold several old DLLs from other builds.
            for name in ("stale", "current"):
                folder = target/name
                folder.mkdir()
                (folder/"zarya_blood.dll").write_bytes(name.encode())
            cargo.return_value.stdout = json.dumps({
                "reason":"build-script-executed", "out_dir":str(target/"current"),
                "linked_libs":["dylib=zarya_blood"],
            }).encode()
            for mode in ("default", "blood", "blood-static"):
                with self.subTest(mode=mode):
                    prefix = root/mode
                    args = Namespace(target=target, prefix=prefix, offline=True, blood=mode=="blood",
                                     blood_static=compiler if mode=="blood-static" else None)
                    project.build(args)
                    command = cargo.call_args.args[0]
                    self.assertEqual(cargo.call_args.kwargs["cwd"], project.CORE)
                    self.assertIn("--offline", command)
                    if mode == "default":
                        self.assertNotIn("--features", command)
                    else:
                        self.assertEqual(command[command.index("--features")+1], mode)
                    if mode == "blood-static":
                        self.assertEqual(cargo.call_args.kwargs["env"]["ZARYA_BLOOD_COMPILER"], str(compiler.resolve()))
                    library = prefix/"zarya_blood.dll"
                    if mode == "blood":
                        self.assertEqual(library.read_bytes(), b"current")
                    else:
                        self.assertFalse(library.exists())

    @patch("builtins.print")
    def test_download_policy(self, _print):
        with tempfile.TemporaryDirectory() as folder,patch.object(project,"build"),\
             patch.object(project,"doctor"),patch.object(project,"demo"),\
             patch.object(project.hardware,"detect") as detect,patch.object(project.model_cache,"ensure") as fetch:
            args=Namespace(prefix=Path(folder)/"new",offline=False,model=None,connect=None,context=None,
                           download_models=True,cache=None)
            for profile in ("nvidia-16gb","apple-silicon-16gb","external"):
                detect.return_value={"profile":{"id":profile}}
                with self.assertRaises(ValueError):
                    project.setup(args)
            args.offline=True
            with self.assertRaises(ValueError):
                project.setup(args)
            fetch.assert_not_called()
            args.offline=False
            detect.return_value={"profile":{"id":"nvidia-24gb"}}
            project.setup(args)
            fetch.assert_called_once_with(project.model_cache.DEFAULT_CACHE,download=True)
