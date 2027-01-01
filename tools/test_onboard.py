# SPDX-License-Identifier: Apache-2.0
"""No real devices, files under the user profile or network needed."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"engine"))
import onboard as ui


class FirstRun(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.profile = ui.plan.choose(ui.plan.Device("test",32768,24000,16384,15600,"89"))
        self.cfg = ui.portable.Config("cuda","IQ3_XXS","L3",8192,cache=self.home/"cache")
        self.client = Mock(return_value=0)
        self.serve = stack.enter_context(patch.object(ui.portable,"serve"))
        self.space = stack.enter_context(patch.object(ui.assets,"_space"))
        self.git = stack.enter_context(patch.object(ui,"ask_git",return_value="git-bash"))
        stack.enter_context(patch.object(ui,"git_bash",return_value=None))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def launch(self,*choices,check=False):
        with patch("builtins.input",side_effect=choices):
            return ui.launch(self.home,self.client,self.cfg,self.profile,check)

    def test_check_and_decline_never_download(self):
        self.assertEqual(self.launch(check=True),0)
        for answers in (("q",), ("",""), ("","n"), ("","нет"), ("","later"), ("",EOFError())):
            self.assertEqual(self.launch(*answers),0)
        self.git.assert_not_called()
        self.serve.assert_not_called()
        self.client.assert_not_called()
        self.assertFalse(self.cfg.cache.exists())

    def test_partial_cache_and_short_file(self):
        want = (ui.portable.DOWNLOAD_BYTES["cuda"] + ui.gguf.PROFILES["IQ3_XXS"].size
                + ui.gguf.PROFILES["L3"].size)
        self.assertEqual(ui.inventory(self.cfg),want)
        self.space.assert_called_with(self.cfg.cache,want+ui.assets.INSTALL_BYTES["cuda"])
        self.cfg.cache.mkdir()
        asset = ui.assets.ASSETS["cuda"][0]
        path = self.cfg.cache/asset.name
        path.touch()
        with self.assertRaisesRegex(ValueError,"cache"):
            ui.inventory(self.cfg)
        original = ui.assets._status
        def cached(item):
            if item == path:
                return Mock(st_mode=0o100644,st_size=asset.size)
            return original(item)
        with patch.object(ui.assets,"_status",side_effect=cached):
            self.assertEqual(ui.inventory(self.cfg),want-asset.size)

    def test_cached_chat_is_offline(self):
        with patch.object(ui,"inventory",return_value=0):
            self.assertEqual(self.launch(""),0)
        self.assertFalse(self.serve.call_args.kwargs["download"])
        self.assertEqual(self.client.call_args.args[2],["--chat"])
        self.assertIsNone(self.client.call_args.kwargs["cwd"])
        self.git.assert_not_called()
        self.serve.return_value.__exit__.assert_called_once()

    def test_project_requires_explicit_selection(self):
        project = self.home/"my project"
        project.mkdir()
        self.assertEqual(self.launch("relative",str(ROOT),f'"{project}"',"да","n"),0)
        self.assertTrue(self.serve.call_args.kwargs["download"])
        self.assertEqual(self.client.call_args.args[2],["--protect"])
        self.assertEqual(self.client.call_args.kwargs,dict(cwd=project.resolve(),bash=None))
        self.git.assert_not_called()

    def test_project_rules_need_consent(self):
        project = self.home/"repo"
        project.mkdir()
        (project/"AGENTS.md").write_text("rules")
        with patch.object(ui, "inventory", return_value=0):
            self.assertEqual(self.launch(str(project), "n", ""), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect"])
            self.assertEqual(self.launch(str(project), "n", "yes"), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect", "--trust-project"])

    def test_no_space_fails_before_any_fetch(self):
        self.space.side_effect = OSError("full")
        self.assertEqual(self.launch(check=True), 0)
        self.assertEqual(self.launch("q"), 0)
        self.assertEqual(self.launch("", ""), 0)
        with self.assertRaisesRegex(ValueError, "absolute"):
            self.launch("", "relative")
        with self.assertRaisesRegex(OSError,"full"):
            self.launch("", str(self.home))
        self.serve.assert_not_called()
        self.assertFalse(self.cfg.cache.exists())

    def test_low_space_can_switch_cache_without_weakening_consent(self):
        self.blood_marker()
        self.space.side_effect = [OSError("full"), None, OSError("full"), None]
        self.assertEqual(self.launch("", str(self.home), "n"), 0)
        self.serve.assert_not_called()
        self.assertFalse((self.home/"zarya-laptop").exists())
        self.assertEqual(self.launch("", str(self.home), "y"), 0)
        chosen = self.serve.call_args.args[0]
        self.assertEqual(chosen.cache, self.home.resolve()/"zarya-laptop")
        self.assertTrue(self.serve.call_args.kwargs["download"])
        self.assertNotEqual(chosen.cache, self.cfg.cache)

    def test_alternate_cache_rejects_project_contents(self):
        self.space.side_effect = OSError("full")
        project = self.home/"work"
        project.mkdir()
        with self.assertRaisesRegex(ValueError, "outside"):
            self.launch(str(project), str(project))
        self.serve.assert_not_called()
        self.assertFalse((project/"zarya-laptop").exists())

    def blood_marker(self):
        (self.home / "native-blood.txt").write_bytes(ui.BLOOD_MARKER)

    def test_native_project_requires_separate_sandbox_and_output_choices(self):
        self.blood_marker()
        project = self.home / "repo"
        project.mkdir()
        (project / "AGENTS.md").write_text("rules")
        with patch.object(ui, "inventory", return_value=0), \
             patch.object(ui, "check_native_bash", side_effect=lambda path, folder: path):
            self.assertEqual(self.launch(str(project), "n", "n"), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect"])
            self.assertIsNone(self.client.call_args.kwargs["bash"])
            self.git.assert_not_called()
            self.assertEqual(self.launch(str(project), "yes", "n", "yes"), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect", "--sandbox", "--trust-project"])
            self.assertEqual(self.client.call_args.kwargs["bash"], "git-bash")
            self.assertEqual(self.launch(str(project), "yes", "yes", "n"), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect", "--sandbox", "--ask-output"])

    def test_native_git_requires_compatible_external_msys_layout(self):
        project = self.home / "repo"
        project.mkdir()
        root = self.home / "git"
        (root / "bin").mkdir(parents=True)
        (root / "usr" / "bin").mkdir(parents=True)
        bash = root / "bin" / "bash.exe"
        bash.touch()
        runtime = root / "usr" / "bin" / "bash.exe"
        runtime.touch()
        dll = root / "usr" / "bin" / "msys-2.0.dll"
        dll.write_bytes(b"old runtime")
        with self.assertRaisesRegex(ValueError, "compatible MSYS"):
            ui.check_native_bash(bash, project.resolve())
        dll.write_bytes(b"fake image GetAppContainerNamedObjectPath test")
        self.assertEqual(ui.check_native_bash(bash, project.resolve()), bash)
        with self.assertRaisesRegex(ValueError, "outside the project"):
            ui.check_native_bash(bash, self.home.resolve())
        runtime.unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            ui.check_native_bash(bash, project.resolve())

    def test_native_declining_git_aborts_without_weakening_sandbox(self):
        self.blood_marker()
        project = self.home / "repo"
        project.mkdir()
        self.git.side_effect = EOFError
        with patch.object(ui, "inventory", return_value=0):
            self.assertEqual(self.launch(str(project), "y"), 0)
        self.serve.assert_not_called()
        self.client.assert_not_called()

    def test_native_private_mode_remains_tool_free(self):
        self.blood_marker()
        with patch.object(ui, "inventory", return_value=0), \
             patch.object(ui, "git_bash", side_effect=AssertionError("Unexpected Git lookup")):
            self.assertEqual(self.launch(""), 0)
        self.assertEqual(self.client.call_args.args[2], ["--chat"])
        self.assertIsNone(self.client.call_args.kwargs["cwd"])
        self.git.assert_not_called()

    def test_marker_rejects_corruption_and_never_downgrades_to_legacy(self):
        marker = self.home / "native-blood.txt"
        for value in (b"", b"zarya-blood-v1", b"zarya-blood-v2\n", ui.BLOOD_MARKER + b"x"):
            marker.write_bytes(value)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "marker"):
                ui.native_blood(self.home)
        marker.unlink()
        self.assertFalse(ui.native_blood(self.home))
        self.blood_marker()
        self.assertTrue(ui.native_blood(self.home))

    def test_native_start_requires_marker_even_if_legacy_lua_exists(self):
        (self.home / "zarya.exe").touch()
        with patch.object(ui.sys, "platform", "win32"), patch.object(ui.platform, "machine", return_value="AMD64"), \
             patch.object(ui, "choose_language"), patch.object(ui.plan, "detect", return_value=self.profile.device), \
             patch.object(ui.plan, "choose", return_value=self.profile), patch.object(ui, "launch", return_value=17) as launch:
            with self.assertRaisesRegex(ValueError, "complete Zarya archive"):
                ui.start(self.home, self.client, [])
            self.blood_marker()
            self.assertEqual(ui.start(self.home, self.client, ["--check"]), 17)
            self.assertTrue(launch.call_args.args[-1])
            (self.home / "native-blood.txt").unlink()
            (self.home / "lua").mkdir()
            (self.home / "lua" / "look.lua").touch()
            with self.assertRaisesRegex(ValueError, "Blood client"):
                ui.start(self.home, self.client, [])
            launch.assert_called_once()

    def test_client_environment_keeps_loopback_and_enables_only_native_tui(self):
        spec = importlib.util.spec_from_file_location("zarya_launcher_test", ROOT / "zarya.py")
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        launcher.PROGRAM = "zarya.exe"
        (self.home / launcher.PROGRAM).touch()
        session = Mock()
        session.plan.context = 8192
        server = Mock()
        server.server_port = 31337
        process = Mock()
        process.poll.return_value = 0
        process.returncode = 0
        # platform.machine() may start its own Windows subprocess on a cold cache.
        with patch.object(launcher, "windows_native", return_value=True), \
             patch.object(launcher, "Server") as serve, patch.object(launcher.subprocess, "Popen", return_value=process) as popen:
            serve.return_value.__enter__.return_value = server
            self.blood_marker()
            for value, expected in ((None, "1"), ("0", "0"), ("1", "1"), ("2", "1"), ("00", "1")):
                incoming = {"ZARYA_LUA": "untrusted", "ZARYA_PROTECT": "1"}
                if value is not None:
                    incoming["ZARYA_TUI"] = value
                with self.subTest(value=value), patch.dict(os.environ, incoming, clear=True):
                    self.assertEqual(launcher.run_client(session, self.home, ["--chat"]), 0)
                    env = popen.call_args.kwargs["env"]
                    self.assertEqual(env["ZARYA_URL"], "http://127.0.0.1:31337/v1")
                    self.assertEqual(env["ZARYA_TUI"], expected)
                    self.assertNotIn("ZARYA_PROTECT", env)
                    self.assertNotIn("ZARYA_LUA", env)
            (self.home / "native-blood.txt").unlink()
            with patch.dict(os.environ, {"ZARYA_TUI": "0", "ZARYA_LUA": "untrusted"}, clear=True):
                self.assertEqual(launcher.run_client(session, self.home, ["--protect"], legacy=True), 0)
                env = popen.call_args.kwargs["env"]
                self.assertNotIn("ZARYA_TUI", env)
                self.assertNotIn("ZARYA_LUA", env)
