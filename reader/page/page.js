// The page of a document. It knows nothing about markdown, notes or the agent: the program sends what to show.
// Here are only the mouse, the places of the cards and the drawings.
"use strict";
const $ = (q, from = document) => from.querySelector(q);
const make = (tag, name = "", text = "") => Object.assign(document.createElement(tag), { className: name, textContent: text });
const button = (name, text, click) => Object.assign(make("button", name, text), { onclick: click });
const paper = $("main"), side = $("#side"), ask = $("#ask"), tools = $("#tools"), light = $("#light");
const cards = new Map();
let rev = 0, agent = "", chosen, hovered, name;

/** The program sends the words of the page. build.rs finds the keys here by the names of these two and of `data-t`. */
let words = {};
const t = (key) => words[key] ?? key;
const fill = (key, ...values) => { let n = 0; return t(key).replace(/\{(\d?)\}/g, (_, i) => values[i || n++]); };

async function send(path, body = {}) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => null);
  if (r?.ok) return r.json();
  say(r ? await r.text() : t("The program does not answer"));
}

/* ---------------------------------------------------------------- places
 * A place is a piece of the page, a block in it and offsets in the plain text of the block. A table cell says where its text begins. */
const near = (node, q) => (node.nodeType === 1 ? node : node.parentElement)?.closest(q);
const blockOf = (node) => (near(node, ".was") ? null : near(node, "main [data-b]"));
function offset(node, at) {
  const base = near(node, "[data-at]") ?? blockOf(node), r = document.createRange();
  r.setStart(base, 0);
  r.setEnd(node, at);
  return +(base.dataset.at ?? 0) + r.toString().length;
}
function range(block, from, to) {
  const r = document.createRange();
  const point = (n, end) => {
    const base = [...block.querySelectorAll("[data-at]")].findLast((c) => +c.dataset.at <= n) ?? block;
    let left = n - +(base.dataset.at ?? 0), last;
    for (const walk = document.createTreeWalker(base, NodeFilter.SHOW_TEXT); walk.nextNode();) {
      last = walk.currentNode;
      if (left < last.length || (end && left === last.length)) return [last, left];
      left -= last.length;
    }
    return last ? [last, last.length] : [base, 0];
  };
  r.setStart(...point(from));
  r.setEnd(...point(to, true));
  return r;
}
const blockAt = ({ p, b }) => paper.children[p]?.querySelector(`[data-b="${b}"]:not(.was *)`);
const placeOf = (block) => ({ p: [...paper.children].indexOf(block.closest(".piece")), b: +block.dataset.b, rev, words: block.textContent });

/* ---------------------------------------------------------------- the text */
/** Keeps what the user looks at in its place while `change` rebuilds something. */
function still(change) {
  // First of all the place of an open note, then what is on the screen from its top on.
  const top = (e) => e.getBoundingClientRect().top, pen = [...side.children].find((c) => c.pen);
  const seen = [...paper.children].filter((e) => e.getBoundingClientRect().bottom > 90 && top(e) < innerHeight);
  if (pen) seen.unshift(blockAt(pen.place)?.closest(".piece") ?? seen[0]);
  const was = seen.map((e) => e && top(e));
  change();
  const i = seen.findIndex((e) => e?.isConnected);
  if (i >= 0 && scrollY > 0) scrollBy({ top: top(seen[i]) - was[i], behavior: "instant" });
}

function doc(m) {
  const write = () => {
    if (m.new) {
      leave();
      // What was being written stays at its place in the other document.
      for (const card of side.children) card.end?.(false);
      paper.replaceChildren();
      side.replaceChildren();
      cards.clear();
    }
    // A piece that only stood between two changes stays as it is, with its drawing and what is open in it.
    const old = m.new ? [] : [...paper.children].slice(m.at, m.at + m.drop);
    const after = m.new ? null : paper.children[m.at + m.drop] ?? null;
    for (const html of m.put) {
      const same = old.findIndex((e) => e.html === html);
      if (same >= 0) {
        old.splice(0, same + 1).slice(0, -1).forEach((e) => e.remove());
        continue;
      }
      const piece = make("div", "piece");
      piece.innerHTML = piece.html = html;
      paper.insertBefore(piece, old[0] ?? after);
    }
    old.forEach((e) => e.remove());
  };
  rev = m.rev;
  m.new ? write() : still(write);
  $("#name").textContent = document.title = m.name;
  if (m.new) arrive(m.name);
  tools.hidden = ask.hidden = true;
  draw();
  contents();
  settle();
}

function contents() {
  const heads = [...paper.querySelectorAll("h1, h2, h3")].filter((h) => !h.closest(".was"));
  $("#heads").replaceChildren(...heads.map((h) => button(h.tagName, h.textContent, () => h.scrollIntoView({ behavior: "smooth" }))));
  where();
}
function where() {
  const heads = [...paper.querySelectorAll("h1, h2, h3")].filter((h) => !h.closest(".was"));
  const now = heads.findLastIndex((h) => h.getBoundingClientRect().top < 120);
  [...$("#heads").children].forEach((b, i) => b.classList.toggle("here", i === Math.max(0, now)));
}
addEventListener("scroll", where, { passive: true });

/* ---------------------------------------------------------------- all documents
 * The address names the document, so a reload and the buttons of the browser do what one expects. Where the user has been in each is kept here. */
const nav = $("nav"), find = $("#find"), docs = $("#docs"), found = $("#found");
const places = JSON.parse(sessionStorage.places ?? "{}");
let tree = [], asked = 0;
history.scrollRestoration = "manual";
const address = () => { try { return decodeURIComponent(location.hash.slice(1)); } catch { return ""; } };
const visit = (to, place) => { nav.classList.remove("open"); return send("open", { name: to, ...place }); };
function leave() {
  if (name) places[name] = scrollY;
  sessionStorage.places = JSON.stringify(places);
}
function arrive(to) {
  const first = !name, own = () => history[first ? "replaceState" : "pushState"](null, "", "#" + encodeURIComponent(to).replaceAll("%2F", "/"));
  name = to;
  scrollTo({ top: places[to] ?? 0, behavior: "instant" });
  if (address() === to) return;
  if (first && address()) visit(address()).then((there) => there || own());
  else own();
}
addEventListener("pagehide", leave);
addEventListener("popstate", () => { if (address() && address() !== name) visit(address()); });

function row(d, path) {
  if (!d.label) return make("hr");
  const b = button(d.folder ? "folder" : "doc", d.label, () => (d.folder ? send("fold", { folder: d.folder, open: !d.open }) : visit(d.name)));
  b.title = d.name ?? d.folder;
  b.style.paddingLeft = 10 + d.depth * 14 + "px";
  b.classList.toggle("here", !!d.here);
  if (d.folder) {
    b.ariaExpanded = d.open;
    b.append(make("small", "", " " + d.docs));
  }
  if (path === true) b.append(make("small", "path", " " + d.name));
  b.append(...d.waits.map(([color, sign, words]) => Object.assign(make("i", color, sign), { title: words })));
  return b;
}
/** The one who uses the keys stays in the same line. */
function rows(list, path) {
  const at = [...docs.children].indexOf(document.activeElement);
  docs.replaceChildren(...list.map((d) => row(d, path)));
  if (at >= 0) docs.children[Math.min(at, list.length - 1)]?.focus();
}
async function seek() {
  const text = find.value.trim(), n = ++asked;
  nav.classList.toggle("seeking", !!text);
  found.replaceChildren();
  found.hidden = !text;
  const m = await send("find", { text });
  if (m && n === asked) rows(text ? m.rows : tree, !!text);
}
function places_found(m) {
  if (m.query !== find.value.trim()) return;
  if (!found.children.length && m.places.length) found.append(make("div", "state", t("In the texts")));
  for (const p of m.places) {
    const head = button("doc", p.label, () => visit(p.name, { block: p.hits[0][0], text: m.query }));
    head.title = p.name;
    head.append(make("small", "path", ` ${p.name} · ${p.count}`));
    found.append(head, ...p.hits.map(([block, before, words, after]) => {
      const hit = button("hit", "", () => visit(p.name, { block, text: m.query })), line = make("span", "", before);
      line.append(make("mark", "", words), after);
      hit.append(line);
      return hit;
    }));
  }
  if (m.done && !found.children.length && !docs.children.length) found.append(make("div", "state", fill("Nothing found: “{}”", m.query)));
}
find.oninput = seek;
nav.onkeydown = (e) => {
  const all = [find, ...nav.querySelectorAll("button")].filter((b) => b.offsetParent), by = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (by) all[all.indexOf(document.activeElement) + by]?.focus();
  else if (e.key === "Enter" && e.target === find) nav.querySelector(".doc")?.click();
  else if (e.key === "Escape") {
    if (find.value) { find.value = ""; seek(); find.focus(); }
    else { nav.classList.remove("open"); document.activeElement.blur(); }
  } else return;
  e.preventDefault();
};
const list = () => { nav.classList.toggle("open"); find.focus(); find.select(); };
addEventListener("mousedown", (e) => { if (!e.target.closest("nav, header")) nav.classList.remove("open"); });

/* ---------------------------------------------------------------- drawings: the same pele as in the terminal, but with real letter widths */
const loaded = new Map();
const script = (src) => loaded.get(src) ?? loaded.set(src, new Promise((good, bad) => document.head.append(Object.assign(make("script"), { src, onload: good, onerror: bad })))).get(src);
const screens = new Map();
async function draw() {
  for (const [i, box] of [...paper.querySelectorAll("section.wire")].entries()) if (!box.shadowRoot) await wire(box, i);
  for (const box of paper.querySelectorAll("section.diagram")) {
    if (box.shadowRoot) continue;
    await script("pele.js");
    if (!box.isConnected || box.shadowRoot) continue;
    try {
      const picture = svg(box.textContent, "d" + Math.random().toString(36).slice(2, 8));
      still(() => { box.attachShadow({ mode: "open" }).innerHTML = picture; });
      box.onclick = () => enlarge(box.cloneNode(), box.shadowRoot.innerHTML);
    } catch { box.classList.add("bad"); }
  }
  settle();
}
function enlarge(box, html) {
  if (html) box.attachShadow({ mode: "open" }).innerHTML = html;
  light.replaceChildren(box);
  light.showModal();
}
light.onclick = () => light.close();

/** A mock-up of a phone screen, from the wireframe plugin of gloss. Only its words go through our `t`. */
async function wire(box, i) {
  await script("wireframe.js");
  const model = Wireframe.parse(box.textContent), root = box.attachShadow({ mode: "open" });
  const place = make("div"), flow = make("div", "flow");
  root.append(Object.assign(make("link"), { rel: "stylesheet", href: "wireframe.css" }), place);
  if (model.errors?.length) {
    place.append(...model.errors.map((e) => make("div", "", fill("line {}: {}", e.line, e.msg))), Object.assign(make("pre"), { textContent: box.textContent }));
    return;
  }
  const view = Wireframe.mount(place, model.model, {});
  if (screens.has(i)) view.setNav(screens.get(i));
  root.addEventListener("click", () => setTimeout(() => screens.set(i, view.getNav())));
  const turn = button("turn", t("Map of screens"), async () => {
    await script("pele.js");
    flow.innerHTML ||= svg(Wireframe.flowMermaid(model.model), "w" + i);
    flow.hidden = !(place.hidden = !place.hidden);
    turn.textContent = place.hidden ? t("Mock-up") : t("Map of screens");
    settle();
  });
  flow.hidden = true;
  root.append(flow, turn);
}

/* ---------------------------------------------------------------- how it was */
async function was(at, place, click) {
  const old = at.previousElementSibling?.matches(".was") ? at.previousElementSibling : at.nextElementSibling?.matches(".was.lost-text") ? at.nextElementSibling : null;
  if (old) return still(() => { old.remove(); marks(); settle(); });
  const m = await send("old", place());
  if (!m) return;
  const box = make("div", "was" + (click ? " lost-text" : "") + (m.all ? " all" : ""));
  box.innerHTML = m.html || `<p>${t("there was nothing here before")}</p>`;
  const row = make("div", "row");
  row.append(button("", m.html ? t("Put it back") : t("Remove"), () => send("revert", place())), button("", t("Hide"), () => still(() => { box.remove(); marks(); settle(); })));
  box.append(row);
  box.gone = (m.gone ?? []).map(([a, b]) => [$("[data-b]", box), a, b]);
  box.added = (m.added ?? []).map(([a, b]) => [at, a, b]);
  still(() => { click ? at.after(box) : at.before(box); marks(); settle(); });
}
/** Colors that do not touch the document, so offsets stay right. */
function marks() {
  const all = (name) => [...paper.querySelectorAll(".was")].flatMap((w) => w[name].filter(([b]) => b?.isConnected).map(([b, from, to]) => range(b, from, to)));
  CSS.highlights.set("gone", new Highlight(...all("gone")));
  CSS.highlights.set("added", new Highlight(...all("added")));
}

/* ---------------------------------------------------------------- notes */
const label = (state) => ({ waiting: t("queued"), stopped: t("stopped, goes to the agent when you close"), sent: t("sent to the agent, the answer comes in the chat") })[state];
function note(m) {
  let card = cards.get(m.id);
  if (!card) {
    card = make("div", "card");
    card.log = make("div");
    card.append(card.log);
    cards.set(m.id, card);
    side.append(card);
    card.onclick = (e) => { if (!e.target.closest("button, a, textarea") && getSelection().isCollapsed) write(card); };
    card.onmouseenter = () => card.note.unread && send("read", { id: m.id });
  }
  const before = card.note;
  Object.assign(card, { note: m, place: m });
  card.dataset.state = m.draft ? "kept" : m.state;
  if (m.state !== "running") card.since = 0;
  else if (before?.state !== "running") card.since = Date.now();
  const log = [], tail = make("div", "tail");
  if (m.whole) log.push(make("div", "state", t("about the whole document")));
  if (m.quote) log.push(make("s", "", m.quote));
  for (const turn of m.turns) {
    if (!turn.own) log.push(make("div", "name", agent + (m.unread && turn === m.turns.at(-1) ? " · " + t("new answer") : "")));
    log.push(Object.assign(make("div", turn.own ? "own" : "agent"), { innerHTML: turn.html }));
  }
  m.options.forEach((text, n) => log.push(button("option", text, () => send("pick", { id: m.id, n }))));
  if (m.state === "running") {
    log.push(Object.assign(make("div", "state"), { title: "clock" }));
    if (m.partial) log.push(make("div", "partial", m.partial));
    tail.append(button("", t("stop"), () => send("stop")));
  } else {
    if (label(m.state)) log.push(make("div", "state", label(m.state)));
    if (m.draft && !card.pen) log.push(make("div", "own", m.draft), make("div", "state", t("not sent")));
    if (m.draft) tail.append(button("", t("send"), () => send("write", { id: m.id, text: m.draft, send: true })));
    tail.append(button("", t("remove"), () => send("drop", { id: m.id })));
  }
  card.log.replaceChildren(...log, ...(card.pen ? [] : [tail]));
  clock();
}
function clock() {
  for (const c of cards.values()) if (c.since) $("[title=clock]", c).textContent = fill("{} · {} s", agent + " " + c.note.doing, Math.round((Date.now() - c.since) / 1000));
}
setInterval(clock, 1000);

/** Enter sends, Esc or a click elsewhere keeps the words until the document closes. */
function write(card, place) {
  if (card.pen) return card.pen.focus();
  if (card.note?.state === "running") return;
  const pen = (card.pen = make("textarea"));
  pen.placeholder = t("Enter sends, Esc keeps it until you close");
  pen.value = card.note?.draft ?? "";
  if (card.note) note(card.note);
  card.append(pen);
  let done = false;
  const end = card.end = async (now) => {
    if (done) return;
    done = true;
    const text = pen.value.trim();
    pen.remove();
    card.pen = null;
    if (card.note) {
      if (text !== (card.note.draft ?? "") || now) await send("write", { id: card.note.id, text, send: now });
      note(card.note);
    } else {
      card.remove();
      if (text) await send("note", { ...place, text, send: now });
    }
    settle();
  };
  pen.onkeydown = (e) => {
    if (e.key === "Escape") end(false);
    else if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); end(!!pen.value.trim()); }
  };
  pen.oninput = () => { pen.style.height = "auto"; pen.style.height = pen.scrollHeight + "px"; settle(); };
  // Another window may take the focus, that is not the end of the note.
  pen.onblur = () => setTimeout(() => document.activeElement !== pen && end(false));
  settle();
  pen.focus({ preventScroll: true });
}
function begin(place) {
  const card = make("div", "card");
  card.place = place;
  side.append(card);
  ask.hidden = tools.hidden = true;
  write(card, place);
}

/** Each card stands next to its place, below the one before it. */
function settle() {
  const ranges = [], all = [];
  for (const card of side.children) {
    const block = blockAt(card.place);
    if (!block) continue;
    const words = card.place.from < card.place.to && range(block, card.place.from, card.place.to);
    if (words) ranges.push(words);
    const box = (words || block).getBoundingClientRect();
    all.push([card, card.place.whole ? 0 : box.top + scrollY]);
  }
  CSS.highlights.set("note", new Highlight(...ranges));
  let free = 72;
  for (const [card, top] of all.sort((a, b) => a[1] - b[1])) {
    card.style.top = Math.max(free, top) + "px";
    free = Math.max(free, top) + card.offsetHeight + 12;
  }
}
new ResizeObserver(settle).observe(paper);
addEventListener("resize", settle);

/* ---------------------------------------------------------------- mouse */
document.addEventListener("selectionchange", () => {
  const s = getSelection();
  if (s.isCollapsed || !s.rangeCount) return void (ask.hidden = true);
  const r = s.getRangeAt(0), a = blockOf(r.startContainer);
  if (!a) return void (ask.hidden = true);
  const same = a === blockOf(r.endContainer);
  chosen = { ...placeOf(a), from: offset(r.startContainer, r.startOffset), to: same ? offset(r.endContainer, r.endOffset) : a.textContent.length };
  if (chosen.from >= chosen.to) return void (ask.hidden = true);
  chosen.quote = same ? r.toString() : "";
  const box = r.getBoundingClientRect();
  ask.style.cssText = `left:${box.left + scrollX}px;top:${box.bottom + scrollY + 8}px`;
  ask.hidden = false;
});
ask.onmousedown = (e) => e.preventDefault();
ask.onclick = () => { begin(chosen); getSelection().empty(); };

paper.addEventListener("mouseover", (e) => {
  const block = blockOf(e.target);
  if (!block || block === hovered) return;
  hovered = block;
  const box = block.getBoundingClientRect();
  tools.style.cssText = `top:${box.top + scrollY}px;left:${paper.getBoundingClientRect().left + scrollX - 76}px`;
  $("#was").hidden = !block.dataset.c;
  tools.hidden = false;
});
$("#plus").onclick = () => begin({ ...placeOf(hovered), from: 0, to: 0, quote: "" });
$("#was").onclick = () => { const block = hovered; was(block, () => placeOf(block)); };

paper.addEventListener("click", (e) => {
  const link = e.target.closest("[data-l]"), lost = e.target.closest(".lost");
  if (link) { e.preventDefault(); send("go", { link: +link.dataset.l }); }
  else if (lost) was(lost, () => ({ lost: +lost.dataset.lost, rev }), true);
  else if (e.target.matches("main img")) enlarge(e.target.cloneNode());
});
$("#whole").onclick = () => begin({ p: 0, b: 0, from: 0, to: 0, rev, whole: true });
$("#accept").onclick = () => send("accept");
$("#needs").onclick = () => send("next");
$("#back").onclick = () => send("back");
$("#file").onclick = list;
addEventListener("keydown", (e) => {
  if (e.target.matches("textarea, input") || e.ctrlKey || e.altKey || e.metaKey) return;
  if (e.code === "KeyN") send("next");
  if (e.code === "KeyF" && !find.hidden) { e.preventDefault(); nav.classList.remove("open"); list(); }
});

/* ---------------------------------------------------------------- the program */
let quiet;
function say(text) {
  $("#said").textContent = text;
  $("#said").hidden = false;
  clearTimeout(quiet);
  quiet = setTimeout(() => ($("#said").hidden = true), 5000);
}
const HEAR = {
  doc, note, found: places_found,
  list: (m) => {
    tree = m.rows;
    find.hidden = docs.hidden = false;
    if (!find.value.trim()) rows(tree);
  },
  look: (m) => {
    for (const [name, value] of m.vars) document.documentElement.style.setProperty(name, value);
    words = m.words;
    for (const e of document.querySelectorAll("[data-t]")) for (const name of e.dataset.t.split(" ")) {
      e.keys ??= {};
      e[name] = t(e.keys[name] ??= e[name]);
    }
    for (const card of cards.values()) note(card.note);
  },
  gone: (m) => { cards.get(m.id)?.remove(); cards.delete(m.id); },
  say: (m) => say(m.text),
  at: (m) => {
    const block = blockAt(m);
    block?.closest("details:not([open])")?.setAttribute("open", "");
    block?.scrollIntoView({ block: "center", behavior: "smooth" });
    block?.animate([{ backgroundColor: "var(--mark)" }, {}], 1500);
    CSS.highlights.set("found", new Highlight(...(block && m.from < m.to ? [range(block, m.from, m.to)] : [])));
  },
  facts: (m) => {
    agent = m.agent;
    for (const name of ["needs", "file"]) {
      $("#" + name).textContent = m[name];
      $("#" + name).hidden = !m[name];
    }
    $("#linked").replaceChildren(t("linked from:"), ...m.linked.map(([to, label]) => Object.assign(button("", label, () => visit(to)), { title: to })), m.more);
    $("#linked").hidden = !m.linked.length;
    $("#kept").textContent = m.kept;
    $("#accept").hidden = !m.shown;
    $("#accept").textContent = m.shown > 1 ? t("Accept all, do it") : t("Accept, do it");
    $("#back").hidden = !m.back;
  },
  end: () => {
    line.close();
    document.body.classList.add("closed");
    say(t("The document is closed. Go on in the terminal."));
    clearTimeout(quiet);
  },
};
const line = new EventSource("events");
line.onmessage = (e) => { for (const m of JSON.parse(e.data)) HEAR[m.ev](m); settle(); };
line.onerror = () => document.body.classList.add("alone");
line.onopen = () => document.body.classList.remove("alone");
