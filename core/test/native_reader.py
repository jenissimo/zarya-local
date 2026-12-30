# SPDX-License-Identifier: Apache-2.0
"""Compare the native reader CLI with the actual Rust reader implementation.

    python -B core/test/native_reader.py path/to/zarya.exe

Requires rustc on PATH. The temporary reference has no external dependencies.
"""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest


WRAPPER = r'''
use std::io::{self, BufRead};
fn unhex(s: &str) -> String {
    let bytes = (0..s.len()).step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect::<Vec<_>>();
    String::from_utf8(bytes).unwrap()
}
fn ranges(v: &[Range<u32>]) -> String {
    v.iter().map(|r| format!("[{},{}]", r.start, r.end)).collect::<Vec<_>>().join(",")
}
fn main() {
    for line in io::stdin().lock().lines() {
        let line = line.unwrap();
        let fields: Vec<_> = line.split('\t').collect();
        let old = unhex(fields[0]);
        let new = unhex(fields[1]);
        let from: u32 = fields[2].parse().unwrap();
        let to: u32 = fields[3].parse().unwrap();
        let quote = unhex(fields[4]);
        let d = difference(&old, &new);
        let (a, b, found) = refit(&old, &new, from, to, &quote);
        println!("{{\"gone\":[{}],\"added\":[{}],\"readable\":{},\"mark\":[{},{},{}]}}",
                 ranges(&d.gone), ranges(&d.added), d.readable, a, b, found);
    }
}
'''


def reference_source():
    path = Path(__file__).resolve().parents[2] / "reader" / "src" / "compare.rs"
    source = path.read_text(encoding="utf8")
    start = source.index("fn words(text: &str)")
    refit = source.index("pub fn refit(", start)
    opening = source.index("{", refit)
    depth = 0
    for i in range(opening, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return "use std::ops::Range;\n" + source[start:i + 1] + "\n" + WRAPPER
    raise AssertionError("could not locate the end of Rust refit")


def case(old, new, start, end, quote=None):
    # Python character indices are converted to Rust's UTF-8 byte offsets.
    return {"old": old, "new": new, "from": len(old[:start].encode()),
            "to": len(old[:end].encode()), "quote": old[start:end] if quote is None else quote}


def cases():
    out = [case("", "", 0, 0), case("abc", "abc", 0, 3),
           case("abc", "xyz", 0, 3), case("abc", "prefix abc suffix", 1, 2),
           case("abc abc", "abc xx abc", 4, 7), case("a b c", "a c b", 2, 3),
           case("猫🐈e\u0301", "新 猫🐈e\u0301!", 1, 2),
           case("one two", "one other", 4, 7, "missing quote"),
           case("a", "b", 0, 1, ""), case("a\n\tb", "a   b", 1, 3)]
    rng = random.Random(391847)
    tokens = ["alpha", "beta", "alpha", "_x", "42", "язык", "Москва", "漢字", "猫", "🐈",
              "😀", "e\u0301", "é", ".", ",", "!", "—", "'", " ", "\n", "\t"]
    for i in range(400):
        parts = [rng.choice(tokens) for _ in range(rng.randrange(0, 30))]
        old = "".join(parts)
        new_parts = parts.copy()
        for _ in range(rng.randrange(1, 5)):
            pos = rng.randrange(len(new_parts) + 1)
            if pos < len(new_parts) and rng.randrange(2):
                new_parts.pop(pos)
            else:
                new_parts.insert(pos, rng.choice(tokens))
        new = "".join(new_parts)
        a = rng.randrange(len(old) + 1)
        b = rng.randrange(a, len(old) + 1)
        quote = "missing-引用-🐾" if i % 7 == 0 else None
        out.append(case(old, new, a, b, quote))
    # Exercise both sides of the LCS work threshold with no common head/tail.
    for count in (999, 1000, 1001):
        old = " ".join("a" + str(i) for i in range(count))
        new = " ".join("b" + str(i) for i in range(1000))
        out.append(case(old, new, 1, min(15, len(old)), "absent"))
    return out


class NativeReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("rustc")
        if not compiler:
            raise unittest.SkipTest("rustc is required for the Rust parity oracle")
        cls.temp = tempfile.TemporaryDirectory(prefix="zarya-reader-reference-")
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        source = root / "reference.rs"
        cls.reference = root / ("reference.exe" if os.name == "nt" else "reference")
        source.write_text(reference_source(), encoding="utf8")
        subprocess.run([compiler, "--edition=2021", "-O", str(source), "-o", str(cls.reference)],
                       check=True, capture_output=True, timeout=90)

    def client(self, data):
        return subprocess.run([self.exe, "--reader-diff"], input=data, capture_output=True, timeout=45)

    def test_matches_actual_rust_for_unicode_edits_and_thresholds(self):
        samples = cases()
        rows = []
        for item in samples:
            fields = [item["old"].encode().hex(), item["new"].encode().hex(), str(item["from"]),
                      str(item["to"]), item["quote"].encode().hex()]
            rows.append("\t".join(fields))
        reference = subprocess.run([self.reference], input=("\n".join(rows) + "\n").encode(),
                                   capture_output=True, check=True, timeout=45)
        expected = [json.loads(line) for line in reference.stdout.splitlines()]
        payload = json.dumps(samples, ensure_ascii=False, separators=(",", ":")).encode()
        result = self.client(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = json.loads(result.stdout)
        self.assertEqual(len(actual), len(samples))
        for i, (got, want) in enumerate(zip(actual, expected)):
            with self.subTest(index=i, sample=samples[i]):
                self.assertEqual(got, want)

    def test_invalid_envelopes_and_offsets_have_no_output(self):
        valid = {"old": "я🐈x", "new": "a", "from": 0, "to": 2, "quote": "я"}
        invalid = [b"", b"\xff", b"{}", b"null", b"[{}]", b"[] trailing",
                   b'[{"old":"a","old":"b","new":"a","from":0,"to":1,"quote":"a"}]',
                   json.dumps([valid | {"extra": 1}]).encode(),
                   json.dumps([{k: v for k, v in valid.items() if k != "quote"}]).encode(),
                   json.dumps([valid | {"from": 1}]).encode(),
                   json.dumps([valid | {"to": 3}]).encode(),
                   json.dumps([valid | {"from": 2, "to": 0}]).encode(),
                   json.dumps([valid | {"to": 999}]).encode(),
                   json.dumps([valid | {"to": 4294967296}]).encode(),
                   json.dumps([valid | {"from": -1}]).encode(),
                   json.dumps([valid | {"from": 0.5}]).encode(),
                   json.dumps([valid] * 1025).encode(),
                   json.dumps([valid | {"quote": "x" * (4 * 1024 * 1024)}]).encode()]
        for data in invalid:
            with self.subTest(payload=data[:160]):
                result = self.client(data)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeReader.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
