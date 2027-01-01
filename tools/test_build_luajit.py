# SPDX-License-Identifier: Apache-2.0
"""Offline source, notice and build checks without invoking a compiler."""
import io
from pathlib import Path
import tarfile
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import build_luajit as builder


def archive_with(relative, kind=tarfile.REGTYPE):
    data = io.BytesIO()
    with tarfile.open(mode="w:gz", fileobj=data) as archive:
        member = tarfile.TarInfo(builder.CRATE + "/luajit2/" + relative)
        member.type = kind
        member.linkname = "outside" if kind != tarfile.REGTYPE else ""
        archive.addfile(member)
    return data.getvalue()


class LuaJITSource(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def test_source_pin_matches_distribution_notice(self):
        repo = Path(__file__).resolve().parents[1]
        notices = (repo / "THIRD_PARTY.md").read_text(encoding="utf8")
        self.assertIn(f"`{builder.CRATE}.crate` with SHA-256 `{builder.SHA256}`", notices)
        # When both clients are present, also verify the old client's pin.
        lock = repo / "core/Cargo.lock"
        if not lock.exists() and not (repo / "core/Cargo.toml").exists():
            return
        packages = tomllib.loads(lock.read_text(encoding="utf8"))["package"]
        source, = (p for p in packages if p["name"] == "luajit-src")
        self.assertEqual(builder.CRATE, "luajit-src-" + source["version"])
        self.assertEqual(builder.SHA256, source["checksum"])

    def test_wrong_digest_stops_before_build_or_extraction(self):
        data = self.root / "a crate & input.crate"
        data.write_bytes(archive_with("src/msvcbuild.bat"))
        dest = self.root / "output" / "test.lib"
        with patch.object(builder, "environment") as environment:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                builder.build(data, dest)
            environment.assert_not_called()
        self.assertFalse(dest.parent.exists())

    def test_existing_output_is_untouched(self):
        dest = self.root / "existing.lib"
        dest.write_bytes(b"keep me")
        with self.assertRaisesRegex(ValueError, "new output"):
            builder.build(self.root / "missing", dest)
        self.assertEqual(dest.read_bytes(), b"keep me")

    def test_archive_rejects_links_and_nonportable_names(self):
        for path in ("../other", "/absolute", "src\\bad", "NUL.lib", "a:stream", "a./file", "x//file"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "path"):
                builder.extract(archive_with(path), self.root / "tree")
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "Links"):
                builder.extract(archive_with("src/alias", kind), self.root / "tree")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_verify_rejects_wrong_arch_or_import_library(self):
        lib = self.root / "test.lib"
        lib.write_bytes(b"!<arch>\n" + bytes(1024))
        good = "8664 machine (x64)"
        symbols = " ".join(builder.SYMBOLS)
        for headers, table in (("14C machine (x86)", symbols), (good, "lua_pcall"),
                               (good, symbols + " __imp_lua_close")):
            with patch.object(builder, "command", side_effect=[headers, table]), self.assertRaises(ValueError):
                builder.verify(lib, self.root, {})


if __name__ == "__main__":
    unittest.main()
