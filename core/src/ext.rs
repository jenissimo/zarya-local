//! Extensions in Lua. A saved file takes effect at once; a broken one leaves the old version at work.
use crate::agent::{Fold, How, Next};
use crate::chat::{Mark, Paint, Theme};
use crate::flow::Letter;
use crate::screen::{Cell, Screen, Style, width};
use crate::tools::Done;
use crate::wall::Access;
use mlua::{Function, LightUserData, Lua, Table};
use serde_json::{Value, json};
use std::cell::RefCell;
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::rc::Rc;

/// The most rows that a tool can draw into its card.
const TALL: usize = 512;

/// A row that an extension has drawn. Its letters take the columns that it gave them.
fn line(cells: &[Cell]) -> Vec<(char, Style)> {
    let end = cells.iter().rposition(|cell| *cell != Cell::default()).map_or(0, |at| at + 1);
    let (mut out, mut x) = (Vec::with_capacity(end), 0);
    while x < end {
        let cell = &cells[x];
        let ch = char::from_u32(cell.ch).filter(|&ch| width(ch) > 0).unwrap_or(' ');
        let half = cells.get(x + 1).is_some_and(|next| next.ch == 0);
        let ch = if width(ch) == 2 && !half { '·' } else { ch };
        out.push((ch, Style { fg: cell.fg, bg: cell.bg, attr: cell.attr }));
        x += width(ch);
    }
    out
}

pub struct Ext {
    core: Table,
    app: Table,
    height: Function,
    draw: Function,
    /// Ours first, then the user's.
    dirs: Vec<PathBuf>,
    sources: HashMap<String, String>,
    // Last, so that everything above is gone before it.
    lua: Lua,
}

// Only the Blood executable links LuaJIT directly. Cargo tests and the
// comparison library keep the original mlua calls as a reference.
#[cfg(zarya_host)]
unsafe extern "C" {
    fn zarya_lua_load(vm: *mut mlua::ffi::lua_State, source: *const u8, len: usize, name: *const std::ffi::c_char) -> i32;
    fn zarya_lua_call(vm: *mut mlua::ffi::lua_State) -> i32;
}

impl Ext {
    pub fn new(dirs: Vec<PathBuf>) -> mlua::Result<Ext> {
        // FFI lets extensions draw straight into the cells. They are the user's own code, like the plugins of an editor.
        let lua = unsafe { Lua::unsafe_new() };
        #[cfg(not(zarya_host))]
        let core: Table = lua.load(include_str!("core.lua")).set_name("=core").eval()?;
        #[cfg(zarya_host)]
        let core: Table = unsafe {
            // SAFETY: exec_raw locks the same VM and restores its top. The
            // source and name are static, and the return value is one table.
            let source = include_bytes!("core.lua");
            lua.exec_raw((), |vm| {
                if zarya_lua_load(vm, source.as_ptr(), source.len(), c"=core".as_ptr()) != 0 {
                    mlua::ffi::lua_error(vm);
                }
            })?
        };
        #[cfg(all(windows, feature = "blood"))]
        core.set("blood_tools", crate::direct::blood_bin().is_some())?;
        core.set("setting", lua.create_function(|lua, (name, more): (String, mlua::Variadic<mlua::Value>)| {
            if let Some(new) = more.first() {
                crate::state::set(&name, value(new));
            }
            into(lua, &crate::state::setting(&name))
        })?)?;
        core.set("tr", lua.create_function(|_, (text, values): (String, mlua::Variadic<mlua::Value>)| {
            let values: Vec<String> = values.iter().map(|value| value.to_string().unwrap_or_default()).collect();
            Ok(if values.is_empty() { crate::tr::word(&text) } else { crate::tr::fill(&text, &values) })
        })?)?;
        let homes: Vec<PathBuf> = dirs.iter().filter_map(|dir| Some(dir.parent()?.to_path_buf())).collect();
        core.set("texts", lua.create_function(move |lua, kind: String| {
            let all = texts(&homes, &kind).into_iter().map(|(name, (path, source))| lua.create_table_from([("name", name), ("path", path), ("source", source)]));
            lua.create_sequence_from(all.collect::<mlua::Result<Vec<_>>>()?)
        })?)?;
        Ok(Ext { app: core.get("app")?, height: core.get("height")?, draw: core.get("draw")?, core, dirs, sources: HashMap::new(), lua })
    }

    fn call<R: mlua::FromLuaMulti>(&self, name: &str, args: impl mlua::IntoLuaMulti) -> Option<R> {
        #[cfg(zarya_host)]
        unsafe {
            // SAFETY: the callee receives a table, key and all arguments.
            // exec_raw reserves three slots and owns stack restoration.
            // Keep the closure free of destructors across lua_error.
            return self.lua.exec_raw((&self.core, name, args), |vm| {
                match zarya_lua_call(vm) {
                    0 => (),
                    -1 => unreachable!("missing Lua call frame"),
                    _ => { mlua::ffi::lua_error(vm); }
                }
            }).ok();
        }
        #[cfg(not(zarya_host))]
        self.core.get::<Function>(name).and_then(|f| f.call(args)).ok()
    }

    /// Reads what has changed in the folders. Returns what to tell the user, and whether it is bad.
    pub fn sync(&mut self) -> Vec<(String, bool)> {
        let mut said = Vec::new();
        // A file of the user takes the place of ours of the same name.
        let mut found: BTreeMap<String, (usize, String)> = BTreeMap::new();
        for (layer, dir) in self.dirs.iter().enumerate() {
            for entry in std::fs::read_dir(dir).into_iter().flatten().flatten().filter(|e| e.path().extension().is_some_and(|x| x == "lua")) {
                if let (Ok(name), Ok(source)) = (entry.file_name().into_string(), std::fs::read_to_string(entry.path())) {
                    found.insert(name, (layer, source));
                }
            }
        }
        let gone: Vec<String> = self.sources.keys().filter(|name| !found.contains_key(*name)).cloned().collect();
        for name in gone {
            self.sources.remove(&name);
            self.call::<()>("drop", name.as_str());
            said.push((tr!("{} is gone", name), true));
        }
        for (name, (layer, source)) in found {
            // An editor empties the file for a moment before it writes it.
            if source.is_empty() || self.sources.get(&name) == Some(&source) {
                continue;
            }
            let again = self.sources.insert(name.clone(), source.clone()).is_some();
            let dir = self.dirs[layer].display().to_string();
            match self.call::<Option<String>>("load", (name.as_str(), source, layer, dir)).flatten() {
                Some(why) => said.push((if again { tr!("{} (the version before goes on working)", why) } else { why }, true)),
                None if again => said.push((tr!("{} is updated", name), false)),
                None => {}
            }
        }
        said
    }

    pub fn report(&self) -> Option<String> {
        self.call("report", ()).flatten()
    }

    pub fn said(&self) -> Option<String> {
        self.call("said", ()).flatten()
    }

    pub fn theme(&self) -> Theme {
        let color = |name: &str, usual: u32| self.call::<Option<u32>>("color", name).flatten().unwrap_or(usual);
        Theme {
            text: color("text", 0xffffff),
            dim: color("dim", 0x808080),
            head: color("head", 0xffffff),
            code: color("code", 0x80ff80),
            user: color("user", 0x202020),
            think: color("think", 0x808080),
            fail: color("fail", 0xff4040),
            accent: color("accent", 0xff8040),
            rule: color("rule", 0x404040),
            back: color("back", crate::screen::NONE),
            open: false,
            thoughts: false,
        }
    }

    /// Changes with the colors.
    pub fn looks(&self) -> u32 {
        self.core.raw_get("looks").unwrap_or(0)
    }
    pub fn tube(&self, keep: u32) -> Option<crate::screen::Tube> {
        crate::screen::Tube::new(&self.call::<Option<Vec<u32>>>("color", "tube").flatten()?, keep)
    }

    /// How documents and answers look, see `zarya.reader`.
    pub fn look(&self) -> reader::Look {
        let mut look = reader::Look::default();
        let all: Option<Table> = self.call("reading", ()).flatten();
        fn part<T: mlua::FromLua>(all: &Option<Table>, name: &str) -> Vec<(String, T)> {
            let part = all.as_ref().and_then(|all| all.get::<Table>(name).ok());
            part.map(|part| part.pairs().flatten().collect()).unwrap_or_default()
        }
        for (name, value) in part(&all, "colors") {
            look.color(&name, value);
        }
        for (name, value) in part(&all, "sizes") {
            look.size(&name, value);
        }
        for (name, value) in part::<String>(&all, "signs") {
            look.sign(&name, &value);
        }
        for (name, value) in part::<String>(&all, "keys") {
            look.key(&name, &value);
        }
        look.language(crate::tr::lasting);
        look
    }

    /// Gives the extensions `zarya.open(paths, remarks)`: the quotes that are not in the documents, or nothing and why it does not open.
    pub fn desk(&self, reader: Rc<RefCell<reader::Reader>>) {
        let open = self.lua.create_function(move |_, (paths, remarks): (Vec<String>, Option<Vec<Table>>)| {
            let mut reader = reader.borrow_mut();
            let paths: Vec<PathBuf> = paths.into_iter().map(PathBuf::from).collect();
            if let Err(why) = reader.open(&paths, true) {
                return Ok((None, Some(why)));
            }
            let mut lost = Vec::new();
            for remark in remarks.unwrap_or_default() {
                let text = |name: &str| remark.get::<String>(name).unwrap_or_default();
                if !reader.remark(&text("quote"), &text("text"), &remark.get::<Vec<String>>("options").unwrap_or_default()) {
                    lost.push(text("quote"));
                }
            }
            Ok((Some(lost), None))
        });
        if let Ok(open) = open {
            let _ = self.core.raw_set("open", open);
        }
    }

    /// Lets the extensions ask whether the agent may change a file.
    pub fn guard(&self, access: &Access, cwd: &Path) {
        let (access, cwd) = (access.clone(), cwd.to_path_buf());
        if let Ok(may) = self.lua.create_function(move |_, path: String| Ok(access.may_change(&crate::tools::place(&cwd, &access.temp(), &path)))) {
            let _ = self.core.raw_set("may_change", may);
        }
    }

    /// The local time, see os.date of Lua.
    pub fn date(&self, format: &str) -> String {
        self.lua.load("return os.date(...)").call(format).unwrap_or_default()
    }

    pub fn tell(&self, name: &str, value: impl mlua::IntoLua) {
        let _ = self.app.raw_set(name, value);
    }

    /// What the extensions tell us in the same place.
    pub fn told<T: mlua::FromLua>(&self, name: &str) -> Option<T> {
        self.app.raw_get::<Option<T>>(name).ok().flatten()
    }

    /// Reads the instructions of the project again. Only when a conversation begins: a new text would make the model read everything again.
    pub fn guides(&self) {
        let folder: String = self.app.get("folder").unwrap_or_default();
        let trusted = self.app.get::<bool>("trust_project").unwrap_or(false);
        let all = crate::state::guides(Path::new(&folder), trusted).into_iter().map(|(path, text)| self.lua.create_table_from([("path", path), ("text", text)]));
        self.tell("guides", all.collect::<mlua::Result<Vec<_>>>().unwrap_or_default());
    }

    /// Which model it is from now on.
    pub fn uses(&self, model: &crate::server::Model) {
        self.tell("model", model.name.as_str());
        self.tell("model_id", model.id.as_str());
        self.tell("effort", model.effort.as_str());
    }

    /// `zarya.app.loading` while a model loads.
    pub fn load(&self, load: Option<&crate::server::Load>) {
        let told = load.map(|load| {
            let (used, whole) = load.card.unwrap_or_default();
            self.lua(&json!({ "name": load.name, "unload": load.unload, "seconds": load.since.elapsed().as_secs_f64(), "usual": load.usual, "used": used, "whole": whole }))
        });
        self.tell("loading", told);
    }

    /// A new frame begins.
    pub fn now(&self, ms: f64) {
        let _ = self.core.raw_set("now", ms);
        let _ = self.core.raw_set("rest", 1000.0);
    }

    /// How many milliseconds the next frame can wait.
    pub fn rest(&self) -> f64 {
        self.core.raw_get("rest").unwrap_or(16.0)
    }

    /// The picture above everything. Returns whether it has the keyboard.
    pub fn show(&self, screen: &mut Screen) -> bool {
        let cells = LightUserData(screen.cells.as_mut_ptr().cast());
        self.call("show", (cells, screen.w, screen.h)).unwrap_or(false)
    }
    /// Whether the picture takes this key.
    pub fn key(&self, name: &str, ch: &str, shift: bool) -> bool {
        self.call("key", (name, ch, shift)).unwrap_or(false)
    }

    pub fn dismiss(&self) {
        self.call::<()>("dismiss", ());
    }

    pub fn title(&self) -> Option<String> {
        self.call("title", ()).flatten()
    }

    /// Until when an extension wants to be drawn again and again.
    pub fn awake(&self) -> f64 {
        self.core.raw_get("awake").unwrap_or(0.0)
    }

    pub fn height(&self, slot: &str, w: usize) -> usize {
        self.height.call::<f64>((slot, w)).unwrap_or(0.0).max(0.0) as usize
    }

    /// `y` may lie above the screen, then only the lower rows are drawn.
    pub fn draw(&self, slot: &str, screen: &mut Screen, y: isize, h: usize, bottom: usize) {
        let cells = LightUserData(screen.cells.as_mut_ptr().cast());
        let _ = self.draw.call::<()>((slot, cells, screen.w, 0, y as i64, screen.w, h, 0, bottom.min(screen.h)));
    }

    /// Draws over the conversation: its new letters, the place for the next one, and what goes on with its blocks.
    pub fn overlay(&self, screen: &mut Screen, h: usize, letters: &[Letter], pen: Option<(usize, usize)>, marks: &[Mark]) {
        let told = marks.iter().map(|mark| {
            let one = self.lua.create_table_with_capacity(0, 7)?;
            one.raw_set("what", mark.what)?;
            one.raw_set("y", mark.y as i64)?;
            one.raw_set("rows", mark.rows)?;
            one.raw_set("age", mark.age)?;
            one.raw_set("bad", mark.bad)?;
            one.raw_set("more", mark.more)?;
            Ok(one)
        });
        self.tell("marks", told.collect::<mlua::Result<Vec<_>>>().unwrap_or_default());
        // Only for this call: the letters go away after it.
        let _ = self.core.raw_set("letters", LightUserData(letters.as_ptr().cast_mut().cast()));
        let _ = self.core.raw_set("fresh", letters.len());
        let _ = self.core.raw_set("pen_x", pen.map(|(x, _)| x));
        let _ = self.core.raw_set("pen_y", pen.map(|(_, y)| y));
        self.draw("chat", screen, 0, h, h);
        let _ = self.core.raw_set("fresh", 0);
    }

    /// `zarya.app.place`: where the parts of this frame are, see lua/juice.lua. Nothing while a document covers them.
    pub fn place(&self, parts: Option<&[(&str, usize)]>) {
        self.tell("place", parts.and_then(|parts| self.lua.create_table_from(parts.iter().copied()).ok()));
    }

    /// Tells every extension. What they answer is put together, line by line.
    pub fn emit(&self, event: &str, value: Value) -> Option<String> {
        match self.call("emit", (event, self.lua(&value))) {
            Some(note) => note,
            None if event == "call" => Some("Not run: tool policy failed.".into()),
            None => None,
        }
    }

    /// What the model is told before everything else.
    pub fn prompt(&self) -> String {
        self.call("prompt", ()).flatten().unwrap_or_default()
    }

    /// What a subagent is told, and its tools.
    pub fn hire(&self, role: &str, system: &str, tools: Option<Vec<String>>) -> How {
        let (system, tools) = self.call("hire", (role, system, tools)).unwrap_or((system.to_string(), "[]".into()));
        How { system, tools, fold: self.fold(None), thoughts: self.thoughts() }
    }
    pub fn fired(&self) {
        self.call::<()>("fired", ());
    }

    /// The tools as the server takes them, as JSON.
    pub fn tools(&self) -> String {
        self.call("tools", ()).unwrap_or("[]".into())
    }

    /// The servers of the models, see server.rs.
    pub fn servers(&self) -> Vec<Value> {
        self.call::<Table>("servers", ()).map(|all| all.sequence_values::<mlua::Value>().flatten().map(|server| value(&server)).collect()).unwrap_or_default()
    }

    /// How a call looks: its title, what it works on, and the rows of the result while the card is folded.
    pub fn card(&self, name: &str, args: &Value) -> (String, String, f64) {
        self.call("card", (name, self.args(args))).unwrap_or((name.into(), String::new(), 6.0))
    }

    /// What draws the results of this tool, if it does that itself. A tool that is saved again draws them anew.
    pub fn paint(&self, name: &str) -> Option<Paint> {
        if !self.call::<bool>("paints", name)? {
            return None;
        }
        let (paint, name): (Function, String) = (self.core.get("paint").ok()?, name.into());
        Some(Box::new(move |text, w, open| {
            let mut h = 32;
            loop {
                let mut cells = vec![Cell::default(); w * h];
                let rows = paint.call::<Option<f64>>((&name[..], text, open, LightUserData(cells.as_mut_ptr().cast()), w, h)).ok()??.max(0.0) as usize;
                if rows <= h || h == TALL {
                    return Some(cells.chunks(w).take(rows).map(line).collect());
                }
                h = rows.min(TALL);
            }
        }))
    }

    /// Begins a call. What comes back is done by the agent, and `did` takes the result.
    pub fn act(&self, name: &str, args: &Value) -> Next {
        self.next(self.call("act", (name, self.args(args))))
    }

    pub fn did(&self, done: Done) -> Next {
        self.next(self.call("go", self.lua(&json!({ "text": done.text, "bad": done.bad, "view": done.view, "image": done.image, "running": done.running, "exit": done.exit }))))
    }

    fn args(&self, args: &Value) -> mlua::Value {
        if args.is_object() { self.lua(args) } else { self.lua(&json!({})) }
    }

    fn next(&self, said: Option<(String, mlua::Value, mlua::Value)>) -> Next {
        match said {
            Some((how, mlua::Value::String(tool), args)) if how != "done" => Next::Do { tool: tool.to_string_lossy(), args: (how == "do").then(|| value(&args)) },
            Some((_, mlua::Value::Table(done), _)) => {
                let get = |name: &str| done.get::<Option<mlua::String>>(name).ok().flatten().map(|s| s.to_string_lossy());
                Next::Done(Done { text: get("text").unwrap_or_default(), bad: done.get("bad").unwrap_or(false), view: get("view"), image: get("image"), running: done.get("running").ok(), exit: done.get("exit").ok() })
            }
            _ => Next::Done(Done { bad: true, ..Done::text("The tool failed: it waits for something that does not exist.") }),
        }
    }

    pub(crate) fn lua(&self, value: &Value) -> mlua::Value {
        into(&self.lua, value).unwrap_or(mlua::Value::Nil)
    }

    /// A task that a command wants to send, and what the user sees of it.
    pub fn sent(&self) -> Option<(String, String)> {
        let (text, shown) = self.call::<(Option<String>, Option<String>)>("sent", ())?;
        Some((text?, shown?))
    }
    pub fn commands(&self) -> Vec<crate::menu::Item> {
        let all: Vec<Table> = self.call("commands", ()).unwrap_or_default();
        all.iter().filter_map(|one| Some(crate::menu::Item { name: one.get(1).ok()?, about: one.get(2).ok()?, more: one.get(3).ok()? })).collect()
    }
    /// What to ask the model for the next steps of the user.
    pub fn next_ask(&self) -> Option<String> {
        self.call("next", ()).flatten()
    }
    pub fn steps(&self, answer: &str) -> Vec<String> {
        self.call("steps", answer).unwrap_or_default()
    }

    pub fn thoughts(&self) -> u64 {
        self.call::<Option<f64>>("thoughts", ()).flatten().unwrap_or(0.0) as u64
    }

    /// How to fold the conversation. `hint` is what the user wants to be kept.
    pub fn fold(&self, hint: Option<&str>) -> Option<Fold> {
        let (ask, reserve, keep, notes) = self.call::<(Option<String>, Option<f64>, Option<f64>, Option<f64>)>("fold", hint)?;
        let number = |n: Option<f64>, usual: u64| n.map_or(usual, |n| n as u64);
        Some(Fold { ask: ask?, reserve: number(reserve, 40_000), keep: number(keep, 20_000), notes: number(notes, 16_384) })
    }
    pub fn folded(&self, asked: &[String], changed: &[String], notes: &str) -> Option<String> {
        self.call("folded", (asked, changed, notes)).flatten()
    }

    /// Whether the command can run while the agent works.
    pub fn always(&self, name: &str) -> bool {
        self.call("always", name).unwrap_or(false)
    }
    pub fn run(&self, name: &str, args: &str) -> (bool, Option<String>) {
        self.call("run", (name, args)).unwrap_or((false, None))
    }
}

fn into(lua: &Lua, value: &Value) -> mlua::Result<mlua::Value> {
    Ok(match value {
        Value::Null => mlua::Value::Nil,
        Value::Bool(b) => mlua::Value::Boolean(*b),
        Value::Number(n) => mlua::Value::Number(n.as_f64().unwrap_or(0.0)),
        Value::String(s) => mlua::Value::String(lua.create_string(s)?),
        Value::Array(list) => mlua::Value::Table(lua.create_sequence_from(list.iter().map(|v| into(lua, v)).collect::<mlua::Result<Vec<_>>>()?)?),
        Value::Object(map) => {
            let table = lua.create_table()?;
            for (name, value) in map {
                table.raw_set(name.as_str(), into(lua, value)?)?;
            }
            mlua::Value::Table(table)
        }
    })
}

/// `prompts/spec.md` is the prompt `spec`, `skills/fix-bug/SKILL.md` the skill `fix-bug`. A later home wins.
fn texts(homes: &[PathBuf], kind: &str) -> BTreeMap<String, (String, String)> {
    let mut found = BTreeMap::new();
    for entry in homes.iter().flat_map(|home| std::fs::read_dir(home.join(kind))).flatten().flatten() {
        let (mut path, name) = (entry.path(), entry.file_name().to_string_lossy().into_owned());
        let name = if path.is_dir() {
            path.push("SKILL.md");
            name
        } else {
            let Some(name) = name.strip_suffix(".md") else { continue };
            name.to_string()
        };
        if let Ok(source) = std::fs::read_to_string(&path) {
            found.insert(name, (path.display().to_string(), source));
        }
    }
    found
}

fn value(from: &mlua::Value) -> Value {
    match from {
        mlua::Value::Boolean(b) => json!(b),
        mlua::Value::Integer(n) => json!(n),
        mlua::Value::Number(n) => json!(n),
        mlua::Value::String(s) => json!(s.to_string_lossy()),
        mlua::Value::Table(t) if t.raw_len() > 0 => t.sequence_values::<mlua::Value>().flatten().map(|v| value(&v)).collect(),
        mlua::Value::Table(t) => Value::Object(t.pairs::<String, mlua::Value>().flatten().map(|(k, v)| (k, value(&v))).collect()),
        _ => Value::Null,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The tests of the charts are in Lua, like the charts.
    #[test]
    fn charts() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let lua = unsafe { Lua::unsafe_new() };
        lua.globals().set("CHART", root.join("lua/chart.lua").display().to_string()).unwrap();
        if let Err(why) = lua.load(std::fs::read_to_string(root.join("test/chart.lua")).unwrap()).set_name("@chart").exec() {
            panic!("{why}");
        }
    }

    /// And so are those of the effects over the whole screen.
    #[test]
    fn juice() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let lua = unsafe { Lua::unsafe_new() };
        lua.globals().set("JUICE", root.join("lua/juice.lua").display().to_string()).unwrap();
        if let Err(why) = lua.load(std::fs::read_to_string(root.join("test/juice.lua")).unwrap()).set_name("@juice").exec() {
            panic!("{why}");
        }
    }

    #[test]
    fn orbit_projection() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let lua = unsafe { Lua::unsafe_new() };
        lua.globals().set("ORBIT_ROOT", root.display().to_string()).unwrap();
        lua.load(std::fs::read_to_string(root.join("test/orbit.lua")).unwrap()).set_name("@orbit").exec().unwrap();
    }

    #[test]
    fn a_tool_draws_into_its_card() {
        const TOOLS: &str = r#"
            local function tool(name, paint) zarya.tool { name = name, description = "x", run = function() end, paint = paint } end
            tool("plain")
            tool("broken", function() error "no ink" end)
            tool("shy", function() end)
            tool("box", function(c, text, open)
              for y = 0, 39 do c:text(0, y, text .. y, 7, true) end
              c:put(3, 1, 0x65e5) c:put(4, 1, 0) c:put(6, 1, 0x65e5) c:put(7, 1, 65) c:put(c.w, 0, 66)
              return open and 40 or 2
            end)
        "#;
        let dir = std::env::temp_dir().join(format!("zarya-paint-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("box.lua"), TOOLS).unwrap();
        let mut ext = Ext::new(vec![dir.clone()]).unwrap();
        assert!(ext.sync().iter().all(|said| !said.1));
        let text = |rows: Option<Vec<Vec<(char, Style)>>>| rows.unwrap().iter().map(|row| row.iter().map(|cell| cell.0).collect::<String>()).collect::<Vec<_>>();
        assert!(ext.paint("plain").is_none() && ext.paint("nobody").is_none());
        let paint = ext.paint("box").unwrap();
        // A wide letter without room for its second half becomes a dot.
        assert_eq!(text(paint("ab", 9, false)), ["ab0", "ab1\u{65e5} \u{b7}A"]);
        // More rows than the first canvas has.
        let all = text(paint("ab", 9, true));
        assert_eq!((all.len(), &all[39][..]), (40, "ab39"));
        // A new version of the file draws from now on.
        std::fs::write(dir.join("box.lua"), TOOLS.replace("text .. y", "'new'")).unwrap();
        ext.sync();
        assert_eq!(text(paint("ab", 9, false))[0], "new");
        // Without a picture the card shows the text. The reason is told once.
        let (shy, broken) = (ext.paint("shy").unwrap(), ext.paint("broken").unwrap());
        assert!(shy("a", 9, false).is_none() && broken("a", 9, false).is_none() && broken("a", 8, false).is_none());
        assert_eq!(std::iter::from_fn(|| ext.report()).filter(|said| said.contains("no ink")).count(), 1);
        let _ = std::fs::remove_dir_all(dir);
    }
}

/// Sleeps in the kernel until something in the folder changes.
#[cfg(windows)]
pub fn watch(dir: &std::path::Path, send: impl Fn() -> bool + Send + 'static) {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Foundation::{INVALID_HANDLE_VALUE, WAIT_OBJECT_0};
    use windows_sys::Win32::Storage::FileSystem::*;
    use windows_sys::Win32::System::Threading::{INFINITE, WaitForSingleObject};
    let path: Vec<u16> = dir.as_os_str().encode_wide().chain([0]).collect();
    std::thread::spawn(move || unsafe {
        let handle = FindFirstChangeNotificationW(path.as_ptr(), 0, FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_LAST_WRITE | FILE_NOTIFY_CHANGE_SIZE);
        if handle == INVALID_HANDLE_VALUE {
            return;
        }
        while WaitForSingleObject(handle, INFINITE) == WAIT_OBJECT_0 {
            // Editors write in several steps.
            std::thread::sleep(std::time::Duration::from_millis(15));
            if !send() || FindNextChangeNotification(handle) == 0 {
                return;
            }
        }
    });
}
