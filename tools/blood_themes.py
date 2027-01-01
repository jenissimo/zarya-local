# SPDX-License-Identifier: Apache-2.0
"""Generate staged Blood theme data from the shared Lua theme sources.

    python tools/blood_themes.py <existing-stage-directory>

Build integration: ``from blood_themes import stage_themes; stage_themes(stage)``.
No Lua interpreter, network access, or modification of the sources is needed.
"""
import argparse
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]

# Only the declarative catalog is accepted; an altered source that is not
# understood fails the build instead of silently producing a partial catalog.
DIRECT = r'\{\s*name\s*=\s*"(?P<direct_name>[a-z]+)"\s*,\s*about\s*=\s*"(?P<direct_about>[^"\r\n]*)"(?:\s*,\s*tube\s*=\s*\{(?P<direct_stops>[^{}]*)\})?\s*\}'
PALETTE = r'palette\(\s*"(?P<palette_name>[a-z]+)"\s*,\s*"(?P<palette_about>[^"\r\n]*)"\s*,\s*\{(?P<palette_stops>[^{}]*)\}\s*(?:,\s*(?P<palette_fail>0x[0-9a-fA-F]+)\s*)?\)'
ENTRY = re.compile(DIRECT + "|" + PALETTE, re.S)
HEX = re.compile(r"0x[0-9a-fA-F]+")


def number(text):
    value = int(text, 16)
    if not 0 <= value <= 0xFFFFFF:
        raise ValueError(f"theme color outside RGB range: {text}")
    return value


def stops(text):
    if text is None:
        return []
    values = HEX.findall(text)
    if re.sub(r"0x[0-9a-fA-F]+|[\s,]", "", text) or not 2 <= len(values) <= 256:
        raise ValueError("unsupported theme tube expression")
    return [number(value) for value in values]


def item(match):
    named = match.group("palette_name") is not None
    name = match.group("palette_name") if named else match.group("direct_name")
    about = match.group("palette_about") if named else match.group("direct_about")
    tube = stops(match.group("palette_stops") if named else match.group("direct_stops"))
    fail = match.group("palette_fail") if named else None
    if named and not tube:
        raise ValueError("named palette has no tube")
    return dict(name=name, about=about, tube=tube, named=named,
                fail=number(fail) if fail else None)


def base_colors(look):
    constants = {}
    for match in re.finditer(r"(?m)^local ([A-Z_, ]+) = ([^\r\n]+)$", look):
        names = [v.strip() for v in match.group(1).split(",")]
        values = [v.strip() for v in match.group(2).split(",")]
        if len(names) == len(values) and all(re.fullmatch(r"0x[0-9a-fA-F]+", v) for v in values):
            constants.update(zip(names, map(number, values)))
    match = re.search(r"zarya\.theme\s*\{(.*?)\}", look, re.S)
    if not match:
        raise ValueError("cannot find base zarya.theme")
    pairs = dict(re.findall(r"\b(text|dim|head|code|user|think|fail|accent|rule|back)\s*=\s*(0x[0-9a-fA-F]+|[A-Z]+)", match.group(1)))
    fields = ("text", "dim", "head", "code", "user", "think", "fail", "accent", "rule", "back")
    if set(pairs) != set(fields):
        raise ValueError("base theme roles changed")
    return {key: number(pairs[key]) if pairs[key].startswith("0x") else constants[pairs[key]] for key in fields}


def generate(themes, look):
    match = re.search(r"local THEMES\s*=\s*\{(.*?)\n\}", themes, re.S)
    if not match:
        raise ValueError("cannot find theme catalog")
    section = match.group(1)
    matches = list(ENTRY.finditer(section))
    remainder = ENTRY.sub("", section)
    if re.sub(r"[\s,]", "", remainder):
        raise ValueError("unrecognized theme catalog entry")
    entries = [item(m) for m in matches]
    polar = re.search(r'table\.insert\(THEMES,\s*1,\s*(' + DIRECT + r')\s*\)', themes, re.S)
    if not polar:
        raise ValueError("cannot find private theme")
    entries.append(item(ENTRY.fullmatch(polar.group(1))))
    names = [entry["name"] for entry in entries]
    if len(set(names)) != len(names) or not names or names[0] != "dawn" or names[-1] != "polar":
        raise ValueError("invalid theme names or defaults")
    style = re.search(r'dim\s*=\s*(0x[0-9a-fA-F]+)\s*,\s*accent\s*=\s*(0x[0-9a-fA-F]+)\s*,\s*head\s*=\s*(0x[0-9a-fA-F]+)\s*,\s*code\s*=\s*(0x[0-9a-fA-F]+)', themes)
    if not style:
        raise ValueError("cannot find shared palette role overrides")
    defaults = dict(zip(("dim", "accent", "head", "code"), map(number, style.groups())))
    base = base_colors(look)
    out = ["// SPDX-License-Identifier: Apache-2.0", "// Generated from core/lua/themes.lua and core/lua/look.lua; do not edit.",
           f"priv const THEME_REGULAR_COUNT: u64 = {len(entries) - 1}",
           f"priv const THEME_POLAR_INDEX: u64 = {len(entries) - 1}"]
    for key, value in defaults.items():
        out.append(f"priv const THEME_PALETTE_{key.upper()}: u32 = 0x{value:06x}")
    out.append("priv fn theme_base() -> ThemeColors {")
    out.append("    ThemeColors { " + ", ".join(f"{key}: 0x{value:06x}" for key, value in base.items()) + " }")
    out.append("}")
    out.append("priv fn theme_data(index: u64) -> Option<ThemeSpec> {")
    out.append("    match index {")
    for i, entry in enumerate(entries):
        values = ", ".join(f"0x{value:06x}u32" for value in entry["tube"])
        # Catalog strings are restricted by the parser to ASCII without quotes.
        if not entry["about"].isascii() or "\\" in entry["about"] or "$" in entry["about"]:
            raise ValueError("description needs a Blood string encoder")
        fail = entry["fail"] if entry["fail"] is not None else 0
        out.append(f'        {i} => .Some(ThemeSpec {{ name: "{entry["name"]}", about: "{entry["about"]}", stops: [{values}], named: {str(entry["named"]).lower()}, has_fail: {str(entry["fail"] is not None).lower()}, fail: 0x{fail:06x} }}),')
    out.extend(["        _ => .None,", "    }", "}", ""])
    return "\n".join(out)


def stage_themes(stage):
    stage = Path(stage)
    if not stage.is_dir():
        raise ValueError("stage directory must already exist")
    target = stage / "theme_data.blood"
    if target.exists():
        raise ValueError(f"stage already contains {target.name}")
    text = generate((ROOT / "core/lua/themes.lua").read_text(encoding="utf-8"),
                    (ROOT / "core/lua/look.lua").read_text(encoding="utf-8"))
    target.write_text(text, encoding="utf-8")
    return target


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", type=Path)
    print(stage_themes(cli.parse_args().stage))
