# SPDX-License-Identifier: Apache-2.0
"""Compare --reader-blocks against a frozen Rust reference corpus.

    python -B core/test/native_blocks.py path/to/zarya.exe

Set ZARYA_RUST_ORACLE=1 to additionally compare against current Rust;
that optional cross-check requires rustc, not the ordinary tests.
"""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import unittest


ADAPTER = r'''
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::ops::Range;
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Fit { Same(u32), Near(u32), New }
#[derive(Clone)]
enum Kind { Head(u8), Text, Code(String), Diagram, Wire, Table, Rule, Front }
struct Span { from: u32, to: u32, style: u32, link: u32 }
struct Block { text: String, spans: Vec<Span>, kind: Kind, lines: Range<u32> }
struct Document { blocks: Vec<Block>, links: Vec<String> }
impl Document { fn task(&self, _: usize) -> bool { false } }
'''

WRAPPER = r'''
use std::io::{self, BufRead};
fn unhex(s: &str) -> String {
    String::from_utf8((0..s.len()).step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i+2], 16).unwrap()).collect()).unwrap()
}
fn document<'a>(lines: &mut impl Iterator<Item=&'a str>, n: usize) -> Document {
    let mut doc = Document { blocks: vec![], links: vec![] };
    for _ in 0..n {
        let fields: Vec<_> = lines.next().unwrap().split('\t').collect();
        let text = unhex(fields[0]);
        let visual = unhex(fields[1]);
        let kind = match fields[2] { "0" => Kind::Head(0), "1" => Kind::Text,
            "2" => Kind::Code(String::new()), "3" => Kind::Diagram, "4" => Kind::Wire,
            "5" => Kind::Table, "6" => Kind::Rule, "7" => Kind::Front, _ => panic!("kind") };
        let line: u32 = fields[3].parse().unwrap();
        doc.links.push(visual);
        doc.blocks.push(Block { text, spans: vec![Span { from: 0, to: 0, style: 0,
            link: doc.links.len() as u32 }], kind, lines: line..line });
    }
    doc
}
fn main() {
    let input = io::stdin().lock().lines().map(Result::unwrap).collect::<Vec<_>>();
    let mut lines = input.iter().map(String::as_str);
    while let Some(header) = lines.next() {
        let counts: Vec<usize> = header.split('\t').map(|s| s.parse().unwrap()).collect();
        let old = document(&mut lines, counts[0]);
        let new = document(&mut lines, counts[1]);
        let fit = compare(&old, &new).iter().map(|f| match f {
            Fit::New => "[0,0]".to_string(), Fit::Same(i) => format!("[1,{}]", i),
            Fit::Near(i) => format!("[2,{}]", i),
        }).collect::<Vec<_>>().join(",");
        let mut locations = vec![];
        for _ in 0..counts[2] {
            let fields: Vec<_> = lines.next().unwrap().split('\t').collect();
            let text = unhex(fields[0]);
            let line = fields[1].parse().unwrap();
            locations.push(match locate(&old, &text, line) {
                Some((i, exact)) => format!("[{},{}]", i, exact), None => "null".to_string(),
            });
        }
        println!("{{\"fit\":[{}],\"locations\":[{}]}}", fit, locations.join(","));
    }
}
'''


def reference_source():
    path = Path(__file__).resolve().parents[2] / "reader" / "src" / "compare.rs"
    source = path.read_text(encoding="utf8")
    start = source.index("const PAIRS:")
    end = source.index("fn words(text: &str)", start)
    return ADAPTER + source[start:end] + WRAPPER


def block(text, visual="plain", kind=0, line=0):
    return {"text": text, "visual": visual, "kind": kind, "line": line}


def fixture(old, new, *locate):
    return {"old": old, "new": new, "locate": [{"text": t, "line": n} for t, n in locate]}


def samples():
    repeated = [block("repeat", line=2), block("middle", line=5), block("repeat", line=8)]
    result = [fixture([], [], ("x", 0)),
              fixture([], [block("new")], ("x", 0)),
              fixture(repeated, [repeated[2], repeated[1]], ("repeat", 5), ("repeat", 7), ("none", 5)),
              fixture([block("same", "bold"), block("same", "plain", 1)],
                      [block("same", "plain"), block("same", "plain", 1)], ("same", 0)),
              fixture([block("alpha beta", line=3), block("alpha gamma", line=8)],
                      [block("alpha delta"), block("alpha beta")], ("alpha epsilon", 0)),
              fixture([block("猫 🐈 привет e\u0301", line=3), block("東京", kind=2, line=8)],
                      [block("猫 🐈 привет é"), block("東京", kind=2)], ("猫 привет", 9), ("нет", 7))]
    rng = random.Random(183759)
    words = ["alpha beta", "alpha gamma", "repeat", "", "язык слово", "漢字 猫", "🐈 !",
             "e\u0301 café", "one_two", " - ", "42"]
    for _ in range(45):
        old = [block(rng.choice(words), rng.choice(["plain", "bold", "link"]),
                     rng.randrange(8), rng.randrange(30)) for _ in range(rng.randrange(12))]
        new = [dict(b) for b in old]
        for _ in range(rng.randrange(1, 6)):
            at = rng.randrange(len(new) + 1)
            if at < len(new) and rng.randrange(2):
                new.pop(at)
            else:
                new.insert(at, block(rng.choice(words), rng.choice(["plain", "bold"]),
                                     rng.randrange(8), rng.randrange(30)))
        query = [(rng.choice(words), rng.randrange(30)) for _ in range(4)]
        result.append(fixture(old, new, *query))
    # Cross both the word-bag cutoff and the larger fallback cutoff.
    for count in (245, 246, 1550):
        old = [block("old " + str(i), line=i) for i in range(count)]
        new = [block("new " + str(i), line=i) for i in range(count)]
        new[count // 2] = dict(old[count // 2])
        result.append(fixture(old, new, ("old 42", 42), ("no shared words", 12)))
    return result


def encode_oracle(sample):
    lines = [f'{len(sample["old"])}\t{len(sample["new"])}\t{len(sample["locate"])}']
    for b in sample["old"] + sample["new"]:
        lines.append(f'{b["text"].encode().hex()}\t{b["visual"].encode().hex()}\t{b["kind"]}\t{b["line"]}')
    for q in sample["locate"]:
        lines.append(f'{q["text"].encode().hex()}\t{q["line"]}')
    return "\n".join(lines) + "\n"


class NativeBlocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        document = json.loads((Path(__file__).parent / "native_blocks_oracle.json").read_text(encoding="utf-8"))
        if document.get("schema") != 1 or len(document.get("cases", [])) != 54:
            raise ValueError("Invalid blocks reference corpus")
        cls.corpus = document["cases"]

    def client(self, data):
        return subprocess.run([self.exe, "--reader-blocks"], input=data, capture_output=True, timeout=45)

    def test_matches_frozen_rust_block_compare_and_locate(self):
        for i, item in enumerate(self.corpus):
            with self.subTest(index=i):
                payload = json.dumps(item["input"], ensure_ascii=False, separators=(",", ":")).encode()
                result = self.client(payload)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), item["expected"])

    @unittest.skipUnless(os.getenv("ZARYA_RUST_ORACLE") == "1", "Optional current-Rust cross-check")
    def test_frozen_corpus_against_current_rust(self):
        import native_reader_oracle_generate as generate
        compiler = shutil.which("rustc")
        if not compiler:
            self.fail("ZARYA_RUST_ORACLE=1 requires rustc on PATH")
        samples = [item["input"] for item in self.corpus]
        expected = [item["expected"] for item in self.corpus]
        wire = "".join(encode_oracle(sample) for sample in samples).encode()
        actual = generate.oracle(sys.modules[__name__], samples, wire, compiler)
        for i, (got, want) in enumerate(zip(actual, expected)):
            with self.subTest(index=i):
                self.assertEqual(got, want)

    def test_invalid_input_is_rejected_without_output(self):
        valid = fixture([block("a")], [block("b")], ("a", 0))
        bad_block = block("a")
        invalid = [b"", b"\xff", b"[]", b"null", b"{}",
                   b'{"old":[],"old":[],"new":[],"locate":[]}',
                   json.dumps(valid | {"extra": True}).encode(),
                   json.dumps({"old": [], "new": []}).encode(),
                   json.dumps(valid | {"old": [bad_block | {"kind": 8}]}).encode(),
                   json.dumps(valid | {"old": [bad_block | {"line": -1}]}).encode(),
                   json.dumps(valid | {"old": [bad_block | {"line": 4294967296}]}).encode(),
                   json.dumps(valid | {"old": [bad_block | {"kind": 1.5}]}).encode(),
                   json.dumps(valid | {"old": [bad_block | {"extra": 1}]}).encode(),
                   json.dumps(valid | {"old": [{"text": "a"}]}).encode(),
                   json.dumps(valid | {"locate": [{"text": "a", "line": 0, "extra": 1}]}).encode(),
                   json.dumps(valid | {"locate": [{"text": "a"}]}).encode(),
                   json.dumps(valid | {"locate": [{"text": "a", "line": 0}] * 129}).encode(),
                   json.dumps(valid | {"old": [bad_block] * 8193}).encode(),
                   json.dumps(valid | {"old": [block("x" * (4 * 1024 * 1024))]}).encode()]
        for data in invalid:
            with self.subTest(payload=data[:160]):
                result = self.client(data)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 2:
        sys.exit(__doc__)
    NativeBlocks.exe = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=sys.argv[:1])
