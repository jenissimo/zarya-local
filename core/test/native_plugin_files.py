# SPDX-License-Identifier: Apache-2.0
"""Explicit external Lua profiles in disposable Windows project clients.

    python -B -X utf8 core/test/native_plugin_files.py path/to/zarya.exe

Only temporary fixture files and the scripted loopback server are used. Every
unsafe profile must fail before the first HTTP request; no user plugin or
project configuration is read by this test.
"""
import os
from pathlib import Path
import sys
import unittest

import blood_chat as wire
import native_agent as agent

GREET = '''zarya.tool {
  name='greet', description='say hello',
  run=function() return 'hi' end
}
'''


class PluginFiles(unittest.TestCase):
    setUp = agent.NativeAgent.setUp
    tearDown = agent.NativeAgent.tearDown
    client = wire.Chat.client

    def profile(self, name="lua"):
        path = self.root / name
        path.mkdir()
        return path

    def assert_rejected(self, value):
        self.env["ZARYA_LUA"] = str(value)
        before = len(self.requests)
        self.client("--no-session", "-p", "-", stdin="fixture task", code=1)
        self.assertEqual(len(self.requests), before, "unsafe profile reached the model")

    def test_explicit_sibling_profile_loads_real_tool_and_preserves_tool_result(self):
        lua = self.profile()
        (lua / "greet.lua").write_text(GREET, encoding="utf-8")
        (lua / "ignored.txt").write_text("not Lua", encoding="utf-8")
        (lua / "nested").mkdir()
        (lua / "nested" / "ignored.lua").write_text("error('nested loaded')", encoding="utf-8")
        self.env["ZARYA_LUA"] = str(lua)
        self.responses.extend([wire.http(agent.call("greet-one", "greet", {})), wire.http(wire.answer("Greeting complete"))])
        out, _ = self.client("--no-session", "-p", "-", stdin="Use greet")
        self.assertEqual(out.strip(), "Greeting complete")
        self.assertEqual(len(self.requests), 2)
        first, second = [r[2] for r in self.requests]
        self.assertIn("greet", {t["function"]["name"] for t in first["tools"]})
        result = [m for m in second["messages"] if m.get("role") == "tool"]
        self.assertTrue(any(m.get("tool_call_id") == "greet-one" and m.get("content") == "hi" for m in result), result)
        self.assertFalse(self.responses)

    def test_multiple_external_directories_are_loaded(self):
        first, second = self.profile("lua-first"), self.profile("lua-second")
        (first / "greet.lua").write_text(GREET, encoding="utf-8")
        (second / "other.lua").write_text("zarya.tool { name='other', description='other', run=function() return 'ok' end }", encoding="utf-8")
        self.env["ZARYA_LUA"] = str(first) + ";" + str(second)
        self.responses.append(wire.http(wire.answer("Two profiles loaded")))
        self.client("--no-session", "-p", "-", stdin="fixture task")
        names = {t["function"]["name"] for t in self.requests[-1][2]["tools"]}
        self.assertTrue({"greet", "other"}.issubset(names), names)

    def test_project_parent_state_and_relative_profiles_are_rejected(self):
        local = self.work / "lua"
        local.mkdir()
        (local / "greet.lua").write_text(GREET, encoding="utf-8")
        state = self.home / "lua"
        state.mkdir()
        (state / "greet.lua").write_text(GREET, encoding="utf-8")
        good = self.profile()
        (good / "greet.lua").write_text(GREET, encoding="utf-8")
        for value in (local, self.work, self.work.parent, state, "lua", str(good) + ";" + str(local),
                      str(good) + ";", ";" + str(good), str(good) + ";;" + str(good)):
            with self.subTest(value=str(value)):
                self.assert_rejected(value)

    def test_empty_oversized_count_total_and_invalid_utf8_fail_before_request(self):
        empty = self.profile("empty")
        self.assert_rejected(empty)
        too_big = self.profile("big")
        (too_big / "large.lua").write_bytes(b"--" + b"x" * (128 * 1024))
        self.assert_rejected(too_big)
        too_many = self.profile("many")
        for i in range(33):
            (too_many / f"{i:02}.lua").write_bytes(b"-- valid\n")
        self.assert_rejected(too_many)
        total = self.profile("total")
        for i in range(5):
            (total / f"{i:02}.lua").write_bytes(b"--" + b"x" * (128 * 1024 - 2))
        self.assert_rejected(total)
        invalid = self.profile("invalid")
        (invalid / "broken.lua").write_bytes(b"--\xff")
        self.assert_rejected(invalid)

    def test_hardlink_junction_and_explicit_secret_are_rejected(self):
        lua = self.profile("links")
        outside = self.root / "source.lua"
        outside.write_text(GREET, encoding="utf-8")
        os.link(outside, lua / "greet.lua")
        self.assert_rejected(lua)
        (lua / "greet.lua").unlink()
        (lua / "greet.lua").write_text(GREET, encoding="utf-8")
        self.env["AWS_SHARED_CREDENTIALS_FILE"] = str(lua / "greet.lua")
        self.assert_rejected(lua)
        self.env.pop("AWS_SHARED_CREDENTIALS_FILE")
        import _winapi
        alias = self.root / "junction"
        _winapi.CreateJunction(str(lua), str(alias))
        self.assert_rejected(alias)


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    PluginFiles.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
