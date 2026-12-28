/* Our two fixes for the pinned pele (vendor/pele). src/fixes.rs applies this file each time pele is loaded,
 * in the engine of the program and for the page. The released file itself stays as it is.
 *
 * 1. Speed. The router of the drawings with characters asks the same questions about the same cell again and again,
 *    each time for all boxes. During one search the canvas does not change, so the answer can be kept in an array.
 *    State diagrams get 2 to 4 times faster, the pictures are the same. The line after //- is replaced by the one after //+.
 */
//- g=(L,$)=>p(L,$,s)&&!t.some(A=>p(L,$,A))&&!n.some(A=>p(L,$,A.rect)||A!==a&&A.gates?.some(v=>v[0]===L&&v[1]===$))&&e.charAt(L,$)===void 0,
//+ __k=new Int8Array(c/4),g=(L,$)=>{if(!p(L,$,s))return!1;let h=($-s.y)*s.w+L-s.x;return(__k[h]||(__k[h]=!t.some(A=>p(L,$,A))&&!n.some(A=>p(L,$,A.rect)||A!==a&&A.gates?.some(v=>v[0]===L&&v[1]===$))&&e.charAt(L,$)===void 0?1:2))===1},
(() => {
  /* 2. Mermaid ends a statement at ";", but people and models write it inside of messages of sequence diagrams,
   *    and then the whole diagram is refused. Written as an entity it stays text. */
  const calm = (source) =>
    /^\s*sequenceDiagram/m.test(source)
      ? source.replace(/^([^\n]*?:)([^\n]*)$/gm, (_, head, text) => head + text.replace(/(#\w+;)|;(?=.)/g, (m, entity) => entity ?? "#59;"))
      : source;

  // Not a fix: the program needs the role of every cell for its colors, and pele drops them when it writes the lines.
  const { Canvas, renderAscii, render } = globalThis.pele;
  const LETTERS = { border: "b", edge: "e", text: "t", label: "l", title: "h", muted: "m", accent: "a" };
  const lines = Canvas.prototype.toLines;
  let last;
  Canvas.prototype.toLines = function (charset) {
    last = this;
    return lines.call(this, charset);
  };
  const letter = (c) => (!c ? " " : LETTERS[c.role] ?? (c.role?.startsWith("series") ? "0123456789"[c.role.slice(6) % 10] : c.ch === undefined ? "b" : "t"));
  /** Lines of characters and one letter for each of them, separated by a line of \x01. */
  globalThis.cells = (source, width) => {
    // pele refuses a drawing that is too wide and says what it needs. The reader can move one sideways.
    const draw = (room, tries) => {
      try {
        return renderAscii(calm(source), { maxWidth: room });
      } catch (e) {
        const need = /needs (\d+) columns/.exec(e.message);
        if (!need) throw e;
        return draw(tries ? +need[1] : 0, tries - 1);
      }
    };
    const text = draw(+width, 2).lines.join("\n");
    const b = last.bounds(), roles = [];
    for (let y = b.y; y < b.y + b.h; y++) {
      const row = last.rows.get(y);
      let line = "";
      for (let x = b.x; x < b.x + b.w; x++) {
        const c = row?.get(x);
        if (c?.ch !== "\0") line += letter(c);
      }
      roles.push(line);
    }
    return text + "\x01" + roles.join("\n");
  };
  globalThis.svg = (source, id) => render(calm(source), { idPrefix: id }).svg;
})();
