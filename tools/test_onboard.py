# SPDX-License-Identifier: Apache-2.0
"""No real devices, files under the user profile or network needed."""
import contextlib
import io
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
        self.assertEqual(self.launch("relative",str(ROOT),f'"{project}"',"да"),0)
        self.assertTrue(self.serve.call_args.kwargs["download"])
        self.assertEqual(self.client.call_args.args[2],["--protect"])
        self.assertEqual(self.client.call_args.kwargs,dict(cwd=project.resolve(),bash="git-bash"))
        self.git.assert_called_once()

    def test_project_rules_need_consent(self):
        project = self.home/"repo"
        project.mkdir()
        (project/"AGENTS.md").write_text("rules")
        with patch.object(ui, "inventory", return_value=0):
            self.assertEqual(self.launch(str(project), ""), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect"])
            self.assertEqual(self.launch(str(project), "yes"), 0)
            self.assertEqual(self.client.call_args.args[2], ["--protect", "--trust-project"])

    def test_no_space_fails_before_any_fetch(self):
        self.space.side_effect = OSError("full")
        with self.assertRaisesRegex(OSError,"full"):
            self.launch("","y")
        self.serve.assert_not_called()
