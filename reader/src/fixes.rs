//! Turns the released module of pele into a plain script with our two fixes. The engine and the page run the same result.

/// `fixes` is page/pele-fixes.js: pairs of lines `//- old` and `//+ new`, and code that runs after pele.
pub fn script(pele: &str, fixes: &str) -> Result<String, String> {
    let (body, names) = pele.trim_end().trim_end_matches(';').rsplit_once("export{").ok_or("no exports")?;
    let names = names.strip_suffix('}').filter(|n| !n.contains(['{', '\n'])).ok_or("odd exports")?;
    let mut out = String::with_capacity(pele.len() + fixes.len() + 1000);
    out.push_str("(()=>{\"use strict\";");
    out.push_str(body);
    out.push_str("\nglobalThis.pele={");
    for name in names.split(',') {
        let (inner, outer) = name.split_once(" as ").unwrap_or((name, name));
        out.push_str(&format!("{}:{},", outer.trim(), inner.trim()));
    }
    out.push_str("}})();\n");
    let mut lines = fixes.lines();
    while let Some(line) = lines.next() {
        let Some(old) = line.strip_prefix("//- ") else { continue };
        let new = lines.next().and_then(|l| l.strip_prefix("//+ ")).ok_or("a line //- without its //+")?;
        if out.matches(old).count() != 1 {
            return Err(format!("not found once: {old}"));
        }
        out = out.replacen(old, new, 1);
    }
    out.push_str(fixes);
    Ok(out)
}
