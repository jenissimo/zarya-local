/*
 * Wireframe — парсер DSL .wf + рендерер lo-fi вайрфреймов (телефонная рамка).
 * ЧИСТАЯ библиотека: не знает про сервер; хост даёт контейнер и колбэки.
 *
 * API:
 *   Wireframe.parse(text) -> {model, errors:[{line,msg}]}
 *   Wireframe.mount(container, model, {onAnchor(id,label), onNavigate(nav)}) -> ctl
 *     ctl: {render, navigate, goBack, setState, highlight(anchorId), getNav, setNav}
 *   Wireframe.flowMermaid(model) -> строка mermaid-flowchart графа экранов
 *
 * DSL v1 — см. Tools/wireframe/demo.wf и отчёт задачи.
 */
window.Wireframe = (function () {
"use strict";

const CONTAINERS = new Set(["row", "col", "panel", "footer", "header"]);
const CARD_TYPES = new Set(["lot-card", "gear-slot", "unit-card", "task-row", "generic"]);

// ------------------------------------------------------------------ utils --
function slugify(s) {
  return (s || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "-")
    .replace(/^-+|-+$/g, "").slice(0, 28);
}
function stripComment(line) {
  let out = "", q = false;
  for (const ch of line) {
    if (ch === '"') q = !q;
    if (ch === "#" && !q) break;
    out += ch;
  }
  return out;
}
// Детерминированный PRNG (хэш строки -> mulberry32) для автомоков
function hashStr(s) {
  let h = 1779033703 ^ s.length;
  for (let i = 0; i < s.length; i++) {
    h = Math.imul(h ^ s.charCodeAt(i), 3432918353);
    h = (h << 13) | (h >>> 19);
  }
  return h >>> 0;
}
function rng(seed) {
  let a = hashStr(seed);
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function pick(r, arr) { return arr[Math.floor(r() * arr.length)]; }
function h(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

// ----------------------------------------------------------------- parser --
function parseTarget(s) {
  if (!s) return null;
  if (s.toLowerCase() === "back") return { back: true };
  const i = s.indexOf(":");
  return i < 0 ? { screen: s, state: null }
               : { screen: s.slice(0, i), state: s.slice(i + 1) || null };
}

// Одна строка тела -> элемент; null при ошибке (ошибка уже в errors)
function parseElement(rest, ln, errors) {
  let m;
  if ((m = rest.match(/^(row|col|panel|footer)$/i)))
    return { kind: m[1].toLowerCase(), children: [] };
  if ((m = rest.match(/^header\s+"([^"]*)"\s*(?:\[\s*close\s*(?:->|→)\s*(\S+?)\s*\])?$/i)))
    return { kind: "header", label: m[1], close: m[2] ? parseTarget(m[2]) : null, children: [] };
  if ((m = rest.match(/^btn(\s+primary)?\s+"([^"]*)"\s*(?:(?:->|→)\s*(\S+))?$/i)))
    return { kind: "btn", primary: !!m[1], label: m[2], to: parseTarget(m[3]) };
  if ((m = rest.match(/^(text|title|placeholder|badge|chip)\s+"([^"]*)"$/i)))
    return { kind: m[1].toLowerCase(), label: m[2] };
  if ((m = rest.match(/^icon\s+([\w-]+)$/i)))
    return { kind: "icon", label: m[1] };
  if (/^img$/i.test(rest))
    return { kind: "img" };
  if ((m = rest.match(/^stat\s+"([^"]*)"\s+([\w.,+%-]+)\s*(?:\(([^)]*)\))?$/i)))
    return { kind: "stat", label: m[1], value: m[2], delta: m[3] || null };
  if ((m = rest.match(/^tabs\s*\[([^\]]*)\]$/i))) {
    const tabs = m[1].split("|").map((t) => {
      const tm = t.trim().match(/^(.*?)(\*)?\s*(?:(?:->|→)\s*(\S+))?$/);
      return { label: tm[1].trim(), active: !!tm[2], to: parseTarget(tm[3]) };
    }).filter((t) => t.label);
    if (!tabs.some((t) => t.active) && tabs.length) tabs[0].active = true;
    return { kind: "tabs", tabs };
  }
  if ((m = rest.match(/^list\s+(\d+)\s*x\s*([\w-]+)$/i))) {
    const type = m[2].toLowerCase();
    if (!CARD_TYPES.has(type))
      errors.push({ line: ln, msg: fill("unknown kind of card “{}” (there are: {})", m[2], [...CARD_TYPES].join(", ")) });
    return { kind: "list", count: Math.min(+m[1], 50), card: type, children: [] };
  }
  errors.push({ line: ln, msg: fill("unknown element: “{}”", rest) });
  return null;
}

function parse(text) {
  const model = { screens: {}, order: [] };
  const errors = [];
  let cur = null;
  let stack = [];

  text.split(/\r?\n/).forEach((raw, idx) => {
    const ln = idx + 1;
    const line = stripComment(raw);
    if (!line.trim()) return;
    const indent = line.match(/^[ \t]*/)[0].replace(/\t/g, "    ").length;
    const body = line.trim();
    let m;

    if ((m = body.match(/^(screen|popup)\s+([\w-]+)\s*(?:\[([^\]]*)\])?$/i))) {
      const name = m[2];
      if (model.screens[name]) errors.push({ line: ln, msg: fill("“{}” is declared twice", name) });
      cur = {
        type: m[1].toLowerCase(), name,
        states: m[3] ? m[3].split("|").map((s) => s.trim()).filter(Boolean) : [],
        children: [],
      };
      model.screens[name] = cur;
      model.order.push(name);
      stack = [{ indent: -1, node: cur }];
      return;
    }
    if (!cur) { errors.push({ line: ln, msg: t("an element outside of a screen or popup") }); return; }

    // условный префикс ?state:
    let state = null, rest = body;
    if ((m = rest.match(/^\?([\w-]+):\s*(.*)$/))) {
      state = m[1]; rest = m[2];
      if (cur.states.indexOf(state) < 0)
        errors.push({ line: ln, msg: fill("“{1}” declares no state “{0}”", state, cur.name) });
      if (!rest) { errors.push({ line: ln, msg: fill("nothing stands after ?{}:", state) }); return; }
    }

    const el = parseElement(rest, ln, errors);
    if (!el) return;
    el.state = state; el.line = ln;

    while (stack.length > 1 && indent <= stack[stack.length - 1].indent) stack.pop();
    stack[stack.length - 1].node.children.push(el);
    if (el.children) stack.push({ indent, node: el });
  });

  // валидация переходов
  const checkT = (t, ln) => {
    if (!t || t.back) return;
    const scr = model.screens[t.screen];
    if (!scr) { errors.push({ line: ln, msg: fill("no screen “{}” to go to", t.screen) }); return; }
    if (t.state && scr.states.indexOf(t.state) < 0)
      errors.push({ line: ln, msg: fill("“{}” has no state “{}”", t.screen, t.state) });
  };
  const walk = (els) => els.forEach((el) => {
    checkT(el.to, el.line);
    if (el.close) checkT(el.close, el.line);
    if (el.tabs) el.tabs.forEach((t) => checkT(t.to, el.line));
    if (el.children) walk(el.children);
  });
  for (const n of model.order) walk(model.screens[n].children);
  if (!model.order.some((n) => model.screens[n].type === "screen"))
    errors.push({ line: 1, msg: t("there is no screen (only a popup?)") });

  return { model, errors };
}

// -------------------------------------------------------------- flow-карта --
function flowMermaid(model) {
  const lines = ["flowchart TD"];
  for (const n of model.order) {
    const s = model.screens[n];
    lines.push("  " + (s.type === "popup" ? n + '(["' + n + '"])' : n + '["' + n + '"]'));
  }
  const edges = new Set();
  const add = (from, t, label) => {
    if (!t || t.back || !model.screens[t.screen]) return;
    let lbl = (label || "").replace(/"/g, "'");
    if (t.state) lbl += (lbl ? " " : "") + ":" + t.state;
    const e = "  " + from + (lbl ? ' -->|"' + lbl + '"| ' : " --> ") + t.screen;
    if (!edges.has(e)) { edges.add(e); lines.push(e); }
  };
  const walk = (scr, els) => els.forEach((el) => {
    add(scr, el.to, el.label || el.kind);
    if (el.close) add(scr, el.close, "close");
    if (el.tabs) el.tabs.forEach((t) => add(scr, t.to, t.label));
    if (el.children) walk(scr, el.children);
  });
  for (const n of model.order) walk(n, model.screens[n].children);
  return lines.join("\n");
}

// ---------------------------------------------------------------- автомоки --
const POOLS = {
  lotNames: t("Hero chest, Starter kit, Gold vein, Booster, Guard shield, Drone core, Card cascade, Energy pack").split(", "),
  prices: ["250 \u{1F48E}", "4 990 \u{1FA99}", "0.99 $", "1 200 \u{1F48E}", "75 \u{1F48E}", "19 900 \u{1FA99}"],
  badges: ["-20%", "HOT", "NEW", "x2", "TOP", ""],
  units: t("Trooper, Sniper, Pyro, Medic, Tank, Engineer").split(", "),
  gear: t("Barrel, Armor, Core, Scope, Module").split(", "),
  tiers: ["T1", "T2", "T3", "T4", "T5"],
  substats: ["+12% ATK", "+8% HP", "+5% CRIT", "+15% DEF", "+6% SPD", "+9% AoE"],
  tasks: t("Kill 50 enemies, Clear 3 waves, Collect 100 gold, Raise a unit to 5, Open a chest, Win without losses").split(", "),
  statNames: ["ATK", "HP", "DEF", "CRIT"],
};

function mockIcon(r, cls) {
  const d = h("div", "wf-mockicon " + (cls || ""));
  d.textContent = pick(r, ["◆", "◈", "✦", "♦", "▲", "●", "★"]);
  return d;
}

function mockCard(type, seed) {
  const r = rng(seed);
  const card = h("div", "wf-card wf-card-" + type);
  if (type === "lot-card") {
    card.appendChild(mockIcon(r));
    const col = h("div", "wf-card-col");
    col.appendChild(h("div", "wf-card-name", pick(r, POOLS.lotNames)));
    col.appendChild(h("div", "wf-card-price", pick(r, POOLS.prices)));
    card.appendChild(col);
    const b = pick(r, POOLS.badges);
    if (b) card.appendChild(h("span", "wf-badge", b));
  } else if (type === "gear-slot") {
    card.appendChild(mockIcon(r));
    const col = h("div", "wf-card-col");
    const head = h("div", "wf-card-name", pick(r, POOLS.gear) + " ");
    head.appendChild(h("span", "wf-chip", pick(r, POOLS.tiers)));
    col.appendChild(head);
    const n = 2 + Math.floor(r() * 2);
    for (let k = 0; k < n; k++) col.appendChild(h("div", "wf-substat", pick(r, POOLS.substats)));
    card.appendChild(col);
  } else if (type === "unit-card") {
    const img = h("div", "wf-img wf-img-s");
    card.appendChild(img);
    const col = h("div", "wf-card-col");
    col.appendChild(h("div", "wf-card-name", pick(r, POOLS.units)));
    col.appendChild(h("div", "wf-substat",
      pick(r, POOLS.statNames) + " " + (100 + Math.floor(r() * 900))));
    card.appendChild(col);
  } else if (type === "task-row") {
    const col = h("div", "wf-card-col");
    col.appendChild(h("div", "wf-card-name", pick(r, POOLS.tasks)));
    const pr = h("div", "wf-progress");
    const fill = h("div", "wf-progress-fill");
    fill.style.width = Math.floor(20 + r() * 75) + "%";
    pr.appendChild(fill);
    col.appendChild(pr);
    card.appendChild(col);
    card.appendChild(h("button", "wf-btn", "Claim"));
  } else { // generic
    const col = h("div", "wf-card-col");
    for (let k = 0; k < 3; k++) {
      const bar = h("div", "wf-bar");
      bar.style.width = Math.floor(40 + r() * 55) + "%";
      col.appendChild(bar);
    }
    card.appendChild(col);
  }
  return card;
}

// ---------------------------------------------------------------- renderer --
function mount(container, model, opts) {
  opts = opts || {};
  const first = model.order.find((n) => model.screens[n].type === "screen") || model.order[0];
  const defState = (n) => (model.screens[n] && model.screens[n].states[0]) || null;

  const ctl = {
    nav: { screen: first, state: defState(first), popup: null },
    stack: [],
  };

  function navigate(t) {
    if (!t) return;
    if (t.back) return goBack();
    const target = model.screens[t.screen];
    if (!target) return;
    ctl.stack.push({ ...ctl.nav });
    if (target.type === "popup") ctl.nav = { ...ctl.nav, popup: t.screen };
    else ctl.nav = { screen: t.screen, state: t.state || defState(t.screen), popup: null };
    render();
    if (opts.onNavigate) opts.onNavigate({ ...ctl.nav });
  }
  function goBack() {
    if (ctl.stack.length) ctl.nav = ctl.stack.pop();
    else if (ctl.nav.popup) ctl.nav = { ...ctl.nav, popup: null };
    render();
    if (opts.onNavigate) opts.onNavigate({ ...ctl.nav });
  }

  // элемент кликабелен всегда: с переходом — навигация, без / alt / долгий тап — якорь
  function wire(node, to, path, label) {
    node.classList.add("wf-el");
    node.dataset.anchor = path;
    node.title = path;
    let longHit = false, timer = null;
    node.addEventListener("pointerdown", () => {
      timer = setTimeout(() => { longHit = true; anchor(); }, 550);
    });
    const cancel = () => { if (timer) { clearTimeout(timer); timer = null; } };
    node.addEventListener("pointerup", cancel);
    node.addEventListener("pointerleave", cancel);
    const anchor = () => {
      if (opts.onAnchor) opts.onAnchor(path, label || path);
      flash(node);
    };
    node.addEventListener("click", (e) => {
      e.stopPropagation();
      if (longHit) { longHit = false; return; }
      if (e.altKey || !to) anchor();
      else navigate(to);
    });
  }

  function flash(node) {
    node.classList.add("wf-hl");
    setTimeout(() => node.classList.remove("wf-hl"), 1600);
  }

  // path — стабильный id-путь элемента: Screen/footer/btn.get-gems
  function renderEls(els, state, host, basePath, used) {
    for (const el of els) {
      if (el.state && el.state !== state) continue;
      let p = basePath + "/" + el.kind + (el.label ? "." + slugify(el.label) : "");
      if (used[p] != null) { used[p]++; p += "~" + used[p]; } else used[p] = 0;
      host.appendChild(renderEl(el, p, state, used));
    }
  }

  function renderEl(el, p, state, used) {
    let node;
    switch (el.kind) {
      case "header": {
        node = h("div", "wf-header");
        node.appendChild(h("span", "wf-header-title", el.label));
        if (el.close) {
          const x = h("button", "wf-close", "✕");
          wire(x, el.close, p + "/close", fill("close {}", el.label));
          node.appendChild(x);
        }
        const mid = h("div", "wf-header-body");
        renderEls(el.children, state, mid, p, used);
        if (mid.childNodes.length) node.appendChild(mid);
        wire(node, null, p, el.label);
        return node;
      }
      case "footer": case "row": case "col": case "panel": {
        node = h("div", "wf-" + el.kind);
        renderEls(el.children, state, node, p, used);
        wire(node, null, p, el.kind);
        return node;
      }
      case "btn":
        node = h("button", "wf-btn" + (el.primary ? " primary" : ""), el.label);
        wire(node, el.to, p, el.label);
        return node;
      case "title": node = h("div", "wf-title", el.label); wire(node, null, p, el.label); return node;
      case "text": node = h("div", "wf-text", el.label); wire(node, null, p, el.label); return node;
      case "placeholder":
        node = h("div", "wf-placeholder", el.label); wire(node, null, p, el.label); return node;
      case "icon": node = mockIcon(rng(p)); node.classList.add("wf-icon-named");
        node.title = el.label; wire(node, null, p, "icon " + el.label); return node;
      case "img": node = h("div", "wf-img"); wire(node, null, p, "img"); return node;
      case "stat": {
        node = h("div", "wf-stat");
        node.appendChild(h("span", "wf-stat-label", el.label));
        node.appendChild(h("span", "wf-stat-value", el.value));
        if (el.delta) node.appendChild(h("span",
          "wf-stat-delta" + (el.delta.trim().startsWith("-") ? " neg" : ""), el.delta));
        wire(node, null, p, el.label);
        return node;
      }
      case "tabs": {
        node = h("div", "wf-tabs");
        el.tabs.forEach((t) => {
          const tab = h("button", "wf-tab" + (t.active ? " active" : ""), t.label);
          wire(tab, t.to, p + "/tab." + slugify(t.label), t.label);
          node.appendChild(tab);
        });
        return node;
      }
      case "badge": node = h("span", "wf-badge", el.label); wire(node, null, p, el.label); return node;
      case "chip": node = h("span", "wf-chip", el.label); wire(node, null, p, el.label); return node;
      case "list": {
        node = h("div", "wf-list");
        for (let i = 0; i < el.count; i++) {
          const cp = p + "/" + i;
          const card = mockCard(el.card, cp);
          // дочерние элементы list — шаблон, добавляются в КАЖДУЮ карточку
          renderEls(el.children, state, card, cp, used);
          wire(card, null, cp, el.card + " #" + (i + 1));
          node.appendChild(card);
        }
        return node;
      }
      default:
        node = h("div", "wf-text", "?" + el.kind);
        return node;
    }
  }

  function render() {
    container.innerHTML = "";
    const scr = model.screens[ctl.nav.screen];
    if (!scr) { container.textContent = fill("no such screen: {}", ctl.nav.screen); return; }

    // верхняя панель: назад + чипы стейтов
    const top = h("div", "wf-top");
    const back = h("button", "wf-backbtn", "⟵");
    back.disabled = !ctl.stack.length && !ctl.nav.popup;
    back.onclick = goBack;
    top.appendChild(back);
    top.appendChild(h("span", "wf-screen-name",
      ctl.nav.screen + (ctl.nav.popup ? " + " + ctl.nav.popup : "")));
    if (scr.states.length) {
      const chips = h("div", "wf-statechips");
      scr.states.forEach((s) => {
        const c = h("button", "wf-statechip" + (s === ctl.nav.state ? " active" : ""), s);
        c.onclick = () => { ctl.nav.state = s; render(); };
        chips.appendChild(c);
      });
      top.appendChild(chips);
    }
    container.appendChild(top);

    // телефонная рамка
    const phone = h("div", "wf-phone");
    const body = h("div", "wf-phone-body");
    renderEls(scr.children, ctl.nav.state, body, ctl.nav.screen, {});
    phone.appendChild(body);

    // попап поверх экрана с затемнением
    if (ctl.nav.popup && model.screens[ctl.nav.popup]) {
      const pop = model.screens[ctl.nav.popup];
      const dim = h("div", "wf-dim");
      const box = h("div", "wf-popup");
      renderEls(pop.children, pop.states[0] || null, box, ctl.nav.popup, {});
      dim.appendChild(box);
      dim.addEventListener("click", (e) => { if (e.target === dim) goBack(); });
      phone.appendChild(dim);
    }
    container.appendChild(phone);
  }

  function highlight(anchorId) {
    if (!anchorId) return;
    const scrName = anchorId.split("/")[0];
    const scr = model.screens[scrName];
    if (scr && ctl.nav.screen !== scrName && ctl.nav.popup !== scrName) {
      // переходим к экрану якоря (попап — поверх текущего)
      ctl.stack.push({ ...ctl.nav });
      if (scr.type === "popup") ctl.nav = { ...ctl.nav, popup: scrName };
      else ctl.nav = { screen: scrName, state: defState(scrName), popup: null };
      render();
    }
    const node = container.querySelector('[data-anchor="' + CSS.escape(anchorId) + '"]');
    if (node) { node.scrollIntoView({ block: "center", behavior: "smooth" }); flash(node); }
  }

  render();
  return {
    render, navigate, goBack, highlight,
    setState: (s) => { ctl.nav.state = s; render(); },
    getNav: () => ({ nav: { ...ctl.nav }, stack: ctl.stack.map((x) => ({ ...x })) }),
    setNav: (saved) => {
      if (!saved || !model.screens[saved.nav.screen]) return;
      const scr = model.screens[saved.nav.screen];
      ctl.nav = { ...saved.nav };
      if (ctl.nav.state && scr.states.indexOf(ctl.nav.state) < 0) ctl.nav.state = defState(saved.nav.screen);
      if (ctl.nav.popup && !model.screens[ctl.nav.popup]) ctl.nav.popup = null;
      ctl.stack = (saved.stack || []).filter((x) => model.screens[x.screen]);
      render();
    },
  };
}

return { parse, mount, flowMermaid };
})();
