//! Builds QuickJS and packs what lies inside of the program. Nothing is fetched, no other tool is started.
use std::path::Path;

#[path = "src/lzma.rs"]
mod lzma;
#[path = "src/fixes.rs"]
mod fixes;

/// The released ascii.js of the pele fork 1.13.0-ascii.1. Another version needs a look at page/pele-fixes.js.
const PELE: &str = "e7bc54b0ffb2ae9307cd0f85104df185387d8f9f25ec79a13d46c3dcb26d595b";

fn main() {
    for path in ["build.rs", "src/lzma.rs", "src/fixes.rs", "page", "vendor/quickjs", "vendor/pele"] {
        println!("cargo:rerun-if-changed={path}");
    }
    let out = std::env::var("OUT_DIR").unwrap();
    let out = Path::new(&out);
    for name in ["index.html", "page.js", "page.css", "wireframe.js", "wireframe.css"] {
        // Browsers understand this themselves, so the program needs nothing to unpack it.
        let packed = miniz_oxide::deflate::compress_to_vec_zlib(&std::fs::read(format!("page/{name}")).unwrap(), 10);
        std::fs::write(out.join(name), packed).unwrap();
    }

    std::fs::write(out.join("page_words.rs"), format!("/// Keys that stand in the files of the page.\npub const PAGE_WORDS: &[&str] = &{:?};\n", page_words())).unwrap();

    let pele = std::fs::read("vendor/pele/ascii.js").unwrap();
    assert!(sha256(&pele) == PELE, "vendor/pele/ascii.js is not the pinned file");
    let packed = std::fs::read("vendor/pele/ascii.js.lzma").unwrap();
    assert!(lzma::unpack(&packed, pele.len()) == pele, "vendor/pele/ascii.js.lzma is old: python -I vendor/pack.py");
    std::fs::write(out.join("pele.rs"), format!("pub const SIZE: usize = {};\n", pele.len())).unwrap();
    // Fails here and not in front of the user when a fix has lost its place.
    fixes::script(&String::from_utf8(pele).unwrap(), &std::fs::read_to_string("page/pele-fixes.js").unwrap()).expect("page/pele-fixes.js");

    quickjs(out);
}

/// What the page asks for: `t("key")` and `fill("key", …)` in the scripts, `data-t="names"` in the HTML.
fn page_words() -> Vec<String> {
    let mut all = std::collections::BTreeSet::new();
    for name in ["page.js", "wireframe.js"] {
        let text = std::fs::read_to_string(format!("page/{name}")).unwrap();
        for call in ["t(\"", "fill(\""] {
            for (at, _) in text.match_indices(call).filter(|(at, _)| !text[..*at].ends_with(|c: char| c.is_alphanumeric() || "_.$".contains(c))) {
                all.insert(text[at + call.len()..].split('"').next().unwrap().to_string());
            }
        }
    }
    for tag in std::fs::read_to_string("page/index.html").unwrap().split('<').filter(|t| t.contains("data-t=")) {
        let value = |name: &str| tag.split_once(&format!(" {name}=\"")).and_then(|(_, v)| v.split('"').next()).unwrap_or_else(|| panic!("no {name}: <{tag}"));
        for name in value("data-t").split(' ') {
            all.insert(match name {
                "textContent" => tag.split_once('>').unwrap().1.trim(),
                "ariaLabel" => value("aria-label"),
                other => value(other),
            }.to_string());
        }
    }
    all.into_iter().collect()
}

fn quickjs(out: &Path) {
    let mut source = std::fs::read_to_string("vendor/quickjs/quickjs-amalgam.c").unwrap().replace("\r\n", "\n");
    println!("cargo:rerun-if-env-changed=READER_UNCUT");
    if std::env::var_os("READER_UNCUT").is_none() {
        for line in std::fs::read_to_string("vendor/quickjs/cuts.txt").unwrap().lines() {
            let cut = |kind| line.strip_prefix(kind).and_then(|l: &str| l.split_once(": "));
            if let Some((name, names)) = cut("table ") {
                table(&mut source, name, names);
            } else if let Some((name, value)) = cut("empty ") {
                empty(&mut source, name, value);
            }
        }
    }
    let file = out.join("quickjs.c");
    std::fs::write(&file, source).unwrap();
    let mut cc = cc::Build::new();
    cc.file(file).include("vendor/quickjs").define("NDEBUG", None).warnings(false).opt_level_str("s");
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        cc.flag("/std:c11").flag("/experimental:c11atomics").flag("/Gw").define("WIN32_LEAN_AND_MEAN", None).define("_WIN32_WINNT", "0x0A00");
    } else {
        cc.define("_GNU_SOURCE", None).flag("-std=c11").flag("-ffunction-sections").flag("-fdata-sections");
    }
    cc.compile("quickjs");
}

/// Takes entries out of a table of functions of QuickJS.
fn table(source: &mut String, name: &str, names: &str) {
    let from = source.find(&format!("static const JSCFunctionListEntry {name}[] = {{\n")).unwrap_or_else(|| panic!("no table {name}"));
    let to = from + source[from..].find("\n};").unwrap();
    let mut lines: Vec<&str> = source[from..to].split('\n').collect();
    for entry in names.split(' ') {
        let from = lines.iter().position(|l| l.contains(&format!("(\"{entry}\""))).unwrap_or_else(|| panic!("{name}: no {entry}"));
        // An entry can go on in the next line.
        let mut open = 0;
        while lines[from..from + open].join("").matches(['(', ')']).count() % 2 == 1 || open == 0 {
            open += 1;
        }
        lines.drain(from..from + open);
    }
    let lines = lines.join("\n");
    source.replace_range(from..to, &lines);
}

/// Leaves only one line of the body of a function.
fn empty(source: &mut String, name: &str, value: &str) {
    let call = format!("{name}(");
    let body = source.match_indices(&call).find_map(|(at, _)| {
        let line = &source[source[..at].rfind('\n').unwrap() + 1..at];
        let end = at + source[at..].find([';', '{'])?;
        (!line.starts_with([' ', '\t', '#', '/']) && line.ends_with([' ', '*']) && source[end - 1..].starts_with("\n{\n")).then_some(end + 2)
    });
    let from = body.unwrap_or_else(|| panic!("no function {name}"));
    let to = from + source[from..].find("\n}\n").unwrap();
    source.replace_range(from..to, &format!("    return {value};"));
}

fn sha256(data: &[u8]) -> String {
    let primes = (2u64..).filter(|n| (2..*n).take_while(|d| d * d <= *n).all(|d| n % d != 0));
    let root = |n: u64, power: f64| (((n as f64).powf(power).fract()) * 4294967296.0) as u32;
    let k: Vec<u32> = primes.clone().take(64).map(|n| root(n, 1.0 / 3.0)).collect();
    let mut hash: Vec<u32> = primes.take(8).map(|n| root(n, 0.5)).collect();
    let mut data = data.to_vec();
    let bits = data.len() as u64 * 8;
    data.push(0x80);
    while data.len() % 64 != 56 {
        data.push(0);
    }
    data.extend(bits.to_be_bytes());
    for block in data.chunks(64) {
        let mut w: Vec<u32> = block.chunks(4).map(|b| u32::from_be_bytes(b.try_into().unwrap())).collect();
        for i in 16..64 {
            let (a, b) = (w[i - 15], w[i - 2]);
            let (a, b) = (a.rotate_right(7) ^ a.rotate_right(18) ^ a >> 3, b.rotate_right(17) ^ b.rotate_right(19) ^ b >> 10);
            w.push(w[i - 16].wrapping_add(a).wrapping_add(w[i - 7]).wrapping_add(b));
        }
        let mut v = hash.clone();
        for i in 0..64 {
            let one = v[7]
                .wrapping_add(v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25))
                .wrapping_add(v[4] & v[5] ^ !v[4] & v[6])
                .wrapping_add(k[i])
                .wrapping_add(w[i]);
            let two = (v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22)).wrapping_add(v[0] & v[1] ^ v[0] & v[2] ^ v[1] & v[2]);
            v.rotate_right(1);
            v[4] = v[4].wrapping_add(one);
            v[0] = one.wrapping_add(two);
        }
        for (h, v) in hash.iter_mut().zip(v) {
            *h = h.wrapping_add(v);
        }
    }
    hash.iter().map(|h| format!("{h:08x}")).collect()
}
