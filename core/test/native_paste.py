# SPDX-License-Identifier: Apache-2.0
"""Exercise Alt+V in ConPTY with clipboard_stub.c and a loopback SSE server.

    python -B -X utf8 core/test/native_paste.py --compiler blood.exe --luajit lua51.lib

The executable must link the fixture in place of the real clipboard adapter.
"""
import argparse
import base64
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import native_images as images
import native_live as live
from native_build import copy_sources


STUB = "TEST_ZARYA_CLIP_STUB_7139"
# ConPTY can turn ESC + Latin v into Ctrl+Alt+Shift Unicode input under
# another keyboard layout. Send the physical V key with left Alt held.
ALT_V = "\x1b[86;47;118;1;2;1_\x1b[86;47;118;0;2;1_"


class NativePaste(unittest.TestCase):
    setUp = images.NativeImages.setUp
    tearDown = images.NativeImages.tearDown
    terminal = images.NativeImages.terminal
    expect = images.NativeImages.expect
    finish = images.NativeImages.finish
    files = images.NativeImages.files
    assert_no_saved_uri = images.NativeImages.assert_no_saved_uri
    stream = live.Live.stream
    opened = live.Live.opened
    completed_answer = live.Live.completed_answer
    release_streams = live.Live.release_streams

    def start(self, value="P"):
        if STUB.encode("utf-16le") not in self.exe.read_bytes():
            self.fail("Refusing to start without the clipboard_stub.c test marker")
        self.env[STUB] = value
        return images.NativeImages.start(self)

    def submit(self, app, suffix):
        reply = self.stream()
        index = len(self.live_requests)
        answer = f"PASTE-ANSWER-{index}"
        app.key(suffix + "\r")
        self.completed_answer(reply, answer)
        self.expect(app, answer)
        self.assertEqual(len(self.live_requests), index + 1)
        return self.live_requests[index]["messages"][-1]["content"]

    def test_bitmap_keeps_draft_and_is_sent_once(self):
        app = self.start()
        app.key("Describe 🐈" + ALT_V)
        self.expect(app, "Clipboard image attached")
        self.assertFalse(self.live_requests)
        self.assertEqual(self.submit(app, " please"), [
            {"type": "text", "text": "Describe 🐈 please"},
            {"type": "image_url", "image_url": {"url": images.URI}},
        ])
        self.assertEqual(self.submit(app, "Follow up"), "Follow up")
        self.assertNotIn("data:image/", str(self.live_requests[1]))
        self.assertIn("Image omitted from history", str(self.live_requests[1]["messages"]))
        self.finish(app)
        self.assertTrue(self.files())
        self.assert_no_saved_uri()

    def test_image_off_discards_paste(self):
        app = self.start()
        app.key(ALT_V)
        self.expect(app, "Clipboard image attached")
        app.key("/image off\r")
        self.expect(app, "Image cleared")
        self.assertFalse(self.live_requests)
        self.assertEqual(self.submit(app, "Plain question"), "Plain question")
        self.finish(app)

    def test_private_does_not_consume_the_first_clipboard_read(self):
        app = self.start("S")
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key(ALT_V + "/back\r")
        self.expect(app, lambda s: "PRIVATE" not in s and "›" in s)
        app.key(ALT_V)
        self.expect(app, "Clipboard image attached")
        self.assertEqual(self.submit(app, "Project")[1]["image_url"]["url"], images.URI)
        self.finish(app)

    def test_plain_screen_and_repeated_paste_limit(self):
        self.env["ZARYA_TUI"] = "0"
        app = self.start()
        for n in range(1, 9):
            app.key(ALT_V)
            self.expect(app, f"{n} selected")
        app.key(ALT_V)
        self.expect(app, "Cannot attach clipboard image")
        self.assertFalse(self.live_requests)
        payload = self.submit(app, "Compare all")
        self.assertEqual(len(payload), 9)
        self.assertTrue(all(image["image_url"]["url"] == images.URI for image in payload[1:]))
        self.finish(app)

    def test_project_file_inserts_only_a_relative_reference(self):
        other = self.work / "note 42.txt"
        other.write_text("PRIVATE-FILE-CONTENT-42", encoding="utf-8")
        app = self.start(str(other))
        app.key("Explain" + ALT_V)
        self.expect(app, "Clipboard paths inserted")
        self.assertEqual(self.submit(app, "please"), 'Explain @"note 42.txt" please')
        self.assertNotIn("PRIVATE-FILE-CONTENT-42", str(self.live_requests))
        self.finish(app)

    def test_escape_clears_image_and_draft(self):
        app = self.start()
        app.key("old" + ALT_V)
        self.expect(app, "Clipboard image attached")
        self.expect(app, "› old")
        app.key("\x1b[27;1;27;1;0;1_\x1b[27;1;27;0;0;1_")
        self.expect(app, lambda s: "Image cleared." in s and "› old" not in s)
        self.assertEqual(self.submit(app, "New question"), "New question")
        self.finish(app)

    def test_private_clears_pending_and_cannot_paste(self):
        app = self.start()
        app.key(ALT_V)
        self.expect(app, "Clipboard image attached")
        app.key("/private\r")
        self.expect(app, "PRIVATE")
        app.key("Private" + ALT_V)
        self.assertEqual(self.submit(app, " question"), "Private question")
        app.key("/back\r")
        self.expect(app, lambda screen: "PRIVATE" not in screen and "›" in screen)
        self.assertEqual(self.submit(app, "Project question"), "Project question")
        self.assertNotIn("data:image/", str(self.live_requests))
        self.finish(app)

    def test_file_list_preserves_order_and_snapshots_project_images(self):
        second = self.work / "папка" / "second cat.png"
        second.write_bytes(images.PNG + b"second")
        uri = "data:image/png;base64," + base64.b64encode(second.read_bytes()).decode("ascii")
        app = self.start(f"{self.image}\n{second}")
        app.key(ALT_V)
        self.expect(app, "Clipboard image attached")
        self.assertFalse(self.live_requests)
        second.write_bytes(b"changed after paste")
        self.assertEqual(self.submit(app, "Compare"), [
            {"type": "text", "text": "Compare"},
            {"type": "image_url", "image_url": {"url": images.URI}},
            {"type": "image_url", "image_url": {"url": uri}},
        ])
        self.assertEqual(self.submit(app, "Next"), "Next")
        self.assertNotIn("data:image/", str(self.live_requests[1]))
        self.finish(app)
        self.assert_no_saved_uri()
        for path in self.files():
            self.assertNotIn(uri.encode(), path.read_bytes())

    def rejected(self, value):
        app = self.start(value)
        app.key("Draft" + ALT_V)
        self.expect(app, "Cannot attach clipboard image")
        self.assertFalse(self.live_requests)
        self.assertEqual(self.submit(app, " intact"), "Draft intact")
        self.assertNotIn("data:image/", str(self.live_requests))
        self.finish(app)

    def test_outside_image_rejects_entire_list(self):
        outside = self.outside / "outside.png"
        outside.write_bytes(images.PNG)
        self.rejected(f"{self.image}\n{outside}")

    def test_invalid_image_rejects_entire_list(self):
        bad = self.work / "broken.png"
        bad.write_bytes(b"invalid")
        self.rejected(f"{self.image}\n{bad}")

    def test_empty_clipboard(self):
        self.rejected("0")

    def test_clipboard_error(self):
        self.rejected("1")

    def test_oversized_clipboard(self):
        self.rejected("2")


def offline_build(root, compiler, library):
    tests = Path(__file__).resolve().parent
    binary = root / "test-clip.exe"
    subprocess.run(["clang-cl.exe", "/nologo", "/O2", "/MT", "/W4", "/WX", "/std:c11",
                    str(tests / "clipboard_win_test.c"), "/Fe" + str(binary), "/link",
                    "user32.lib", "gdi32.lib", "gdiplus.lib", "ole32.lib"], cwd=root, check=True)
    subprocess.run([binary], cwd=root, check=True, timeout=30)
    source = root / "src"
    copy_sources(source)
    shutil.copyfile(tests / "clipboard_stub.c", source / "core/native/clipboard_win.c")
    prefix = root / "test-client"
    subprocess.run([sys.executable, "-B", "-S", str(source / "tools/blood_chat.py"),
                    "--agent", "--dev", "--compiler", compiler, "--luajit", library,
                    "--prefix", prefix], cwd=source, check=True, timeout=900)
    return prefix / "zarya.exe"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--luajit", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="zarya-paste-") as tmp:
        NativePaste.exe = offline_build(Path(tmp).resolve(), args.compiler.resolve(strict=True),
                                        args.luajit.resolve(strict=True))
        unittest.main(argv=sys.argv[:1], verbosity=2)
