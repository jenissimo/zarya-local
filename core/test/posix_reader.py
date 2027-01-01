# SPDX-License-Identifier: Apache-2.0
"""Offline Markdown reader, including real POSIX terminal input and cleanup.

    python3 -B core/test/posix_reader.py /absolute/path/to/zarya-posix
"""
import fcntl
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import unittest

import posix_project as project


DOCUMENT = (
    "# Начало обзора\n\nПервый **важный** текст, [ссылка](https://example.org) и `код`.\n\n"
    "Контроль \x1b]0;UNTRUSTED\x07 \x1b[31mцвет\x1b[0m \u202e конец.\n"
    + "".join(f"\nПромежуточный абзац {i}.\n" for i in range(45))
    + "\n## Последняя глава\n\nУникальный поиск ЖУК.\n"
)
CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")


class PosixReader(unittest.TestCase):
    def setUp(self):
        project.PosixProject.setUp(self)
        self.env.pop("ZARYA_NO_SESSION", None)
        self.home.chmod(0o700)
        self.name = "папка/описание проекта.md"
        self.path = self.work / self.name
        self.path.write_text(DOCUMENT, encoding="utf-8")

    def tearDown(self):
        self.assertEqual(self.connections, 0, "offline reader contacted the model")
        self.assertFalse(list((self.home / "sessions").glob("**/*.jsonl")))
        if not hasattr(self, "master"):
            self.assertFalse((self.home / "sessions").exists())

    def redirected(self, *args, lines="", code=0):
        result = subprocess.run([self.exe, *args], cwd=self.work, env=self.env, input=lines.encode(),
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, code, result.stderr)
        for secret in (project.SECRET, project.OUTSIDE):
            self.assertNotIn(secret.encode(), result.stdout + result.stderr)
        if code:
            self.assertFalse(result.stdout, "rejected document emitted partial content")
        return result.stdout.decode()

    def assert_plain(self, text):
        for visible in ("Начало обзора", "важный", "ссылка", "код", "цвет", "Последняя глава", "ЖУК"):
            self.assertIn(visible, text)
        for control in ("**", "[ссылка](", "`код`", "\x1b", "\x07", "\u202e"):
            self.assertNotIn(control, text)
        self.assertTrue(all(len(line) <= 88 for line in text.splitlines()))

    def test_redirected_without_model_configuration(self):
        self.env.pop("ZARYA_URL")
        self.assert_plain(self.redirected("--reader", self.name))

    def test_project_reader_does_not_submit_a_turn(self):
        lines = f"/reader {self.name}\n/exit\n"
        self.assert_plain(self.redirected("--read-only", "--interactive", lines=lines))

    def test_unified_reader_uses_current_project_without_a_model(self):
        self.env.pop("ZARYA_URL")
        launcher = Path(__file__).resolve().parents[2] / "zarya.py"
        proc = subprocess.run([sys.executable, "-B", launcher, "reader", "--preview",
                               "--prefix", self.exe.parent, self.name], cwd=self.work, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_plain(proc.stdout.decode())

    def test_reader_rejects_nonlocal_protected_and_special_files(self):
        for name in ("missing.md", ".env", ".git/hidden.txt", "../outside.txt", str(self.path),
                     "escape-link.txt", "hardlink.txt", "fifo.txt"):
            with self.subTest(path=name):
                self.redirected("--reader", name, code=1)

    def test_invalid_or_oversized_document_has_no_partial_output(self):
        for content in (b"# Heading\n\xff", b"# Heading\x00hidden", b"x" * (1024 * 1024 + 1)):
            with self.subTest(size=len(content)):
                self.path.write_bytes(content)
                self.redirected("--reader", self.name, code=1)

    def open_reader(self, *, restored=False):
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 15, 90, 0, 0))
        self.original = termios.tcgetattr(self.slave)
        self.client = subprocess.Popen([self.exe, "--reader", self.name], cwd=self.work, env=self.env,
                                       stdin=self.slave, stdout=self.slave, stderr=self.slave)
        self.addCleanup(self.client.wait, timeout=5)
        self.addCleanup(self.client.kill)
        frame = self.expect("q close")
        self.assertIn(b"\x1b[?1049h", frame)
        self.assertIn(("Markdown  /  " + self.name).encode(), frame)
        if restored:
            self.assertIn("› Уникальный поиск ЖУК".encode(), CSI.sub(b"", frame))
        else:
            self.assertIn("Начало обзора".encode(), frame)
            self.assertIn("цвет".encode(), frame)
            self.assertNotIn("Последняя глава".encode(), frame)
        self.assertFalse(termios.tcgetattr(self.slave)[3] & (termios.ICANON | termios.ECHO))

    def expect(self, marker, keys=""):
        if keys:
            os.write(self.master, keys.encode())
        deadline = time.monotonic() + 5
        data = b""
        while marker.encode() not in CSI.sub(b"", data):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                self.fail(f"missing {marker!r}, exit={self.client.poll()}, last bytes={data[-500:]!r}")
            data += os.read(self.master, 65536)
        self.assertNotIn(b"\x1b]0;UNTRUSTED", data)
        self.assertNotIn(b"\x07", data)
        self.assertNotIn("\u202e".encode(), data)
        return data

    def close_reader(self, key):
        os.write(self.master, key.encode())
        self.assertEqual(self.client.wait(timeout=5), 0)
        tail = b""
        while select.select([self.master], [], [], 0)[0]:
            tail += os.read(self.master, 65536)
        self.assertIn(b"\x1b[?1049l", tail)
        self.assertEqual(project.terminal_settings(termios.tcgetattr(self.slave)), project.terminal_settings(self.original))

    def test_pty_saved_notes_and_position_are_private_and_optional(self):
        self.open_reader()
        self.expect("› Уникальный поиск ЖУК", "/ЖУК\r")
        self.expect("Note will be saved on close", "cзаметка\r")
        self.close_reader("q")
        path, = (self.home / "sessions").glob("*/reader.state")
        saved = path.read_bytes()
        self.assertIn("заметка".encode(), saved)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.env["ZARYA_NO_SESSION"] = "1"
        self.open_reader()
        self.expect("No notes for this document", "a")
        self.expect("Note kept until reader closes", "wtemporary\r")
        self.close_reader("q")
        self.assertEqual(path.read_bytes(), saved)
        self.env.pop("ZARYA_NO_SESSION")
        self.open_reader(restored=True)
        self.expect("заметка", "a")
        self.expect("Note deleted", "d")
        self.close_reader("\x1b")
        self.assertNotIn("заметка".encode(), path.read_bytes())
        self.open_reader(restored=True)
        self.expect("No notes for this document", "a")
        self.close_reader("q")

    def test_pty_reader_preserves_external_change_on_close(self):
        self.open_reader()
        self.expect("Note will be saved on close", "wfirst\r")
        self.close_reader("q")
        path, = (self.home / "sessions").glob("*/reader.state")
        self.open_reader()
        self.expect("Note will be saved on close", "wsecond\r")
        replacement = path.read_bytes().replace(b"first", b"other")
        path.write_bytes(replacement)
        self.expect("Could not save reader notes", "q")
        self.assertEqual(self.client.wait(timeout=5), 1)
        self.assertEqual(path.read_bytes(), replacement)

    def test_pty_search_headings_source_and_quit(self):
        self.open_reader()
        self.expect("› Уникальный поиск ЖУК", "/ЖУК\r")
        self.expect("› Начало обзора", "b")
        self.expect("› Уникальный поиск ЖУК", "n")
        self.expect("Начало обзора", "[")
        self.expect("› Уникальный поиск ЖУК", "b")
        self.expect("Начало обзора", "[")
        self.expect("Последняя глава", "]")
        self.expect("## Последняя глава", "v")
        self.close_reader("q")

    def test_pty_ctrl_c_restores_terminal_during_search(self):
        self.open_reader()
        self.expect("Find", "/")
        self.close_reader("\x03")

    def test_pty_open_project_file_and_return_to_previous_position(self):
        (self.work / "second.md").write_text("# Second document\n\nLocal content\n", encoding="utf-8")
        self.open_reader()
        self.expect("› Уникальный поиск ЖУК", "/ЖУК\r")
        self.expect("Open", "o")
        self.expect("Second document", "second.md\r")
        self.expect("Open", "o")
        frame = self.expect("Cannot open document", "../outside.txt\r")
        self.assertIn(b"Second document", CSI.sub(b"", frame))
        self.expect("› Уникальный поиск ЖУК", "b")
        self.close_reader("q")

    def test_pty_follow_local_link_and_reject_cross_project(self):
        (self.path.parent / "next.md").write_text("# Other\n\ntext\n\n# Finish\n", encoding="utf-8")
        self.open_reader()
        self.path.write_text("# Start\n\n[go](./next.md#finish \"Details )\") [escape](../../outside.txt \"Outside\")\n", encoding="utf-8")
        self.expect("Document reloaded", "r")
        self.expect("go", "j")
        self.expect("Link 1/2", "l")
        self.expect("› Finish", "\r")
        self.expect("› go", "b")
        self.expect("Link 1/2", "l")
        self.expect("Link 2/2", "j")
        self.expect("Link is not an available project document", "\r")
        self.close_reader("q")

    def test_pty_follow_reference_link_and_reject_external_reference(self):
        (self.path.parent / "next.md").write_text("# Other\n\ntext\n\n# Finish\n", encoding="utf-8")
        self.open_reader()
        self.path.write_text(
            "# Start\n\n[go][local] [external][remote]\n\n"
            "[local]: <./next.md#finish> \"Details )\"\n"
            "[remote]: https://example.org/private 'Remote'\n", encoding="utf-8")
        self.expect("Document reloaded", "r")
        self.expect("› go external", "j")
        self.expect("Link 1/2", "l")
        self.expect("› Finish", "\r")
        self.expect("› go external", "b")
        self.expect("Link 1/2", "l")
        self.expect("Link 2/2", "j")
        frame = self.expect("Link is not an available project document", "\r")
        self.assertIn("› go external".encode(), CSI.sub(b"", frame))
        self.close_reader("q")

    def test_pty_explicit_reload_keeps_position_and_rejects_invalid_file(self):
        self.open_reader()
        self.expect("› Уникальный поиск ЖУК", "/ЖУК\r")
        self.path.write_text(DOCUMENT.replace("Уникальный поиск ЖУК", "Обновлённый текст"), encoding="utf-8")
        frame = self.expect("Document reloaded", "r")
        self.assertIn("› Обновлённый текст".encode(), CSI.sub(b"", frame))
        self.path.write_bytes(b"\xff")
        frame = self.expect("Cannot reload document", "r")
        self.assertIn("› Обновлённый текст".encode(), CSI.sub(b"", frame))
        self.path.unlink()
        outside = self.work.parent / "reload-outside.txt"
        outside.write_text("Outside must not appear", encoding="utf-8")
        self.path.symlink_to(outside)
        frame = self.expect("Cannot reload document", "r")
        self.assertIn("› Обновлённый текст".encode(), CSI.sub(b"", frame))
        self.close_reader("q")

    def test_pty_resize_arrows_and_escape(self):
        self.open_reader()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 4, 12, 0, 0))
        self.expect("Resize / Esc")
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 90, 0, 0))
        self.expect("q close")
        self.expect("Последняя глава", "\x1b[C")
        self.expect("Начало обзора", "\x1b[D")
        self.close_reader("\x1b")

    def test_pty_signal_restores_terminal_before_exit(self):
        self.open_reader()
        self.client.send_signal(signal.SIGTERM)
        self.assertEqual(self.client.wait(timeout=5), -signal.SIGTERM)
        self.assertEqual(project.terminal_settings(termios.tcgetattr(self.slave)), project.terminal_settings(self.original))


if __name__ == "__main__":
    if sys.platform not in ("linux", "darwin") or len(sys.argv) != 2:
        sys.exit(__doc__)
    exe = Path(sys.argv[1])
    if not exe.is_absolute():
        sys.exit("Provide an absolute executable path.")
    PosixReader.exe = exe.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
