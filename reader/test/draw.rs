//! The drawings of pele in the small engine. `uncut.txt` was made with the whole QuickJS (READER_UNCUT=1).
//! READER_DIAGRAMS names one more folder of that kind, for diagrams that do not belong into this repository.
use reader::inner::drawings;
use std::path::Path;

fn hash(text: &str) -> String {
    let hash = text.bytes().fold(0xcbf29ce484222325u64, |h, b| (h ^ b as u64).wrapping_mul(0x100000001b3));
    format!("{hash:016x}")
}

fn same(folder: &Path) {
    let mut names: Vec<_> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()).filter(|p| p.extension().is_some_and(|e| e == "mmd")).collect();
    names.sort();
    let mut sources: Vec<(String, String)> = names.iter().map(|p| (p.file_name().unwrap().to_string_lossy().into(), std::fs::read_to_string(p).unwrap())).collect();
    if let Ok(kinds) = std::fs::read_to_string(folder.join("kinds.txt")) {
        sources.extend(kinds.replace("\r\n", "\n").split("===\n").map(|s| (s.split_whitespace().next().unwrap().to_string(), s.to_string())));
    }
    let mut now = String::new();
    for (name, source) in sources {
        let pictures = drawings(&source, &[60, 160]).unwrap();
        for (width, picture) in [60, 160].iter().zip(pictures) {
            let picture = picture.unwrap_or_else(|why| panic!("{name} {width}: {why}"));
            now += &format!("{name} {width} {} {}\n", picture.lines().count(), hash(&picture));
        }
    }
    let uncut = folder.join("uncut.txt");
    if std::env::var_os("READER_UNCUT").is_some() {
        std::fs::write(&uncut, &now).unwrap();
    }
    let then = std::fs::read_to_string(uncut).unwrap().replace("\r\n", "\n");
    let differ: Vec<_> = then.lines().zip(now.lines()).filter(|(a, b)| a != b).collect();
    assert!(differ.is_empty() && then.len() == now.len(), "{differ:#?}");
}

#[test]
fn the_same_as_in_the_whole_engine() {
    same(Path::new("test/diagrams"));
    if let Some(more) = std::env::var_os("READER_DIAGRAMS") {
        same(Path::new(&more));
    }
}