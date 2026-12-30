// Formatierter Editor der Dokumentation (seit 3.61.0): schreiben wie in einer Textverarbeitung,
// gespeichert wird weiter Markdown. Baut auf ProseMirror und markdown-it (static/vendor/,
// deploy/editor_vendor.py). Ohne JavaScript, in alten Browsern und im Modus „Quelltext“ bleibt
// das Textfeld, wie es war; dieses Skript schreibt beim Absenden nur dessen Inhalt.
//
// Was nicht angefasst wird, bleibt Zeichen für Zeichen stehen: Der Editor merkt sich zu jedem
// Block der obersten Ebene die Zeilen des Originals und schreibt nur geänderte Blöcke neu.
import MarkdownIt from "./vendor/markdown-it-15.3.0.js";
import { Schema } from "./vendor/prosemirror-model-1.26.0.js";
import { EditorState, Plugin, TextSelection } from "./vendor/prosemirror-state-1.4.4.js";
import { Decoration, DecorationSet, EditorView } from "./vendor/prosemirror-view-1.46.0.js";
import { keymap } from "./vendor/prosemirror-keymap-1.2.3.js";
import { history, undo, redo } from "./vendor/prosemirror-history-1.5.3.js";
import {
  baseKeymap, chainCommands, exitCode, lift, setBlockType, toggleMark, wrapIn
} from "./vendor/prosemirror-commands-1.7.3.js";
import {
  InputRule, inputRules, textblockTypeInputRule, wrappingInputRule
} from "./vendor/prosemirror-inputrules-1.7.0.js";
import {
  liftListItem, sinkListItem, splitListItem, wrapInList
} from "./vendor/prosemirror-schema-list-1.6.1.js";
import {
  addColumnAfter, addRowAfter, deleteColumn, deleteRow, deleteTable, goToNextCell, isInTable,
  tableEditing, tableNodes
} from "./vendor/prosemirror-tables-1.8.5.js";
import { gapCursor } from "./vendor/prosemirror-gapcursor-1.4.1.js";
import { dropCursor } from "./vendor/prosemirror-dropcursor-1.8.4.js";
import {
  MarkdownParser, MarkdownSerializerState, defaultMarkdownSerializer, schema as baseSchema
} from "./vendor/prosemirror-markdown-1.14.3.js";

const mount = document.querySelector("[data-wysiwyg]");
const field = mount ? document.getElementById(mount.dataset.field) : null;
const switcher = document.querySelector("[data-wysiwyg-switch]");
const bar = document.querySelector("[data-md-toolbar]");
const STORE = "docs-editor-mode";

// ---- Schema: CommonMark, dazu Tabellen, Durchgestrichen, Kästchen und der weiche Umbruch ----

const ALIGN = ["left", "center", "right"];
const cells = tableNodes({
  tableGroup: "block",
  cellContent: "inline*",
  cellAttributes: {
    align: {
      default: null,
      getFromDOM(dom) {
        return ALIGN.find((side) => dom.classList.contains("align-" + side)) || null;
      },
      setDOMAttr(value, attrs) { if (value) { attrs.class = "align-" + value; } }
    }
  }
});

const nodes = baseSchema.spec.nodes
  .update("list_item", {
    content: "block+",
    defining: true,
    attrs: { checked: { default: null } },
    parseDOM: [{
      tag: "li",
      getAttrs(dom) {
        const box = dom.querySelector(":scope > input[type=checkbox]");
        return { checked: box ? box.checked : null };
      }
    }],
    toDOM(node) {
      return node.attrs.checked === null ? ["li", 0] : ["li", { class: "task" }, 0];
    }
  })
  .addToEnd("softbreak", {
    // Zeilenwechsel im Quelltext ohne Wirkung in der Anzeige: bleibt beim Speichern einer.
    inline: true, group: "inline", selectable: false,
    parseDOM: [{ tag: "span.softbreak" }],
    toDOM() { return ["span", { class: "softbreak" }, " "]; }
  })
  .append(cells);

const marks = baseSchema.spec.marks.addToEnd("strike", {
  parseDOM: [{ tag: "s" }, { tag: "del" }, { tag: "strike" }],
  toDOM() { return ["s", 0]; }
});

const schema = new Schema({ nodes, marks });

// ---- Markdown lesen ----

const md = MarkdownIt("commonmark", { html: false }).enable(["table", "strikethrough"]);

function tight(tokens, i) {
  while (++i < tokens.length) {
    if (tokens[i].type !== "list_item_open") { return tokens[i].hidden; }
  }
  return false;
}

function align(token) {
  const style = (token.attrGet("style") || "").replace(/\s/g, "");
  const found = /^text-align:(left|center|right)$/.exec(style);
  return { align: found ? found[1] : null };
}

// „[ ] “ und „[x] “ am Anfang eines Listenpunkts sind ein Kästchen, wie auf dem Server.
function task(_token, tokens, i) {
  const open = tokens[i + 1], inline = tokens[i + 2];
  if (!open || open.type !== "paragraph_open" || !inline || !inline.children) { return null; }
  const first = inline.children[0];
  const found = first && first.type === "text" ? /^\[([ xX])\] /.exec(first.content) : null;
  if (!found) { return null; }
  first.content = first.content.slice(found[0].length);
  return { checked: found[1] !== " " };
}

const parser = new MarkdownParser(schema, md, {
  blockquote: { block: "blockquote" },
  paragraph: { block: "paragraph" },
  list_item: { block: "list_item", getAttrs: task },
  bullet_list: { block: "bullet_list", getAttrs: (_, tokens, i) => ({ tight: tight(tokens, i) }) },
  ordered_list: {
    block: "ordered_list",
    getAttrs: (token, tokens, i) => ({ order: +token.attrGet("start") || 1, tight: tight(tokens, i) })
  },
  heading: { block: "heading", getAttrs: (token) => ({ level: +token.tag.slice(1) }) },
  code_block: { block: "code_block", noCloseToken: true },
  fence: { block: "code_block", getAttrs: (token) => ({ params: token.info || "" }), noCloseToken: true },
  hr: { node: "horizontal_rule" },
  image: {
    node: "image",
    getAttrs: (token) => ({
      src: token.attrGet("src"),
      title: token.attrGet("title") || null,
      alt: (token.children && token.children[0] && token.children[0].content) || null
    })
  },
  hardbreak: { node: "hard_break" },
  softbreak: { node: "softbreak" },
  em: { mark: "em" },
  strong: { mark: "strong" },
  s: { mark: "strike" },
  link: {
    mark: "link",
    getAttrs: (token) => ({ href: token.attrGet("href"), title: token.attrGet("title") || null })
  },
  code_inline: { mark: "code", noCloseToken: true },
  table: { block: "table" },
  thead: { ignore: true },
  tbody: { ignore: true },
  tr: { block: "table_row" },
  th: { block: "table_header", getAttrs: align },
  td: { block: "table_cell", getAttrs: align }
});

// ---- Markdown schreiben ----

class State extends MarkdownSerializerState {
  // Eckige Klammern bleiben, wie sie sind: „[!HINWEIS]“ und „[Text](Ziel)“ sollen wirken.
  esc(text, startOfLine) {
    return super.esc(text, startOfLine).replace(/\\([[\]])/g, "$1");
  }
}

const OPTIONS = { tightLists: true };

function inlineText(node, writers) {
  const state = new State(writers.nodes, writers.marks, OPTIONS);
  state.renderInline(node);
  return state.out.replace(/\\\n|\n/g, " ").replace(/\|/g, "\\|").trim();
}

function breakLine(state, chars) {
  if (state.inlineContext) { state.inlineContext.text += chars; } else { state.write(chars); }
}

const writers = {
  nodes: Object.assign({}, defaultMarkdownSerializer.nodes, {
    bullet_list(state, node) { state.renderList(node, "  ", () => "- "); },
    list_item(state, node) {
      if (node.attrs.checked !== null) { state.write(node.attrs.checked ? "[x] " : "[ ] "); }
      state.renderContent(node);
    },
    // Umbrüche im Absatz hängen am gesammelten Text des Absatzes. Über state.write() gälte die
    // nächste Zeile als Zeilenanfang, und in Zitaten und Listen stünde das Zeichen doppelt.
    softbreak(state) { breakLine(state, "\n"); },
    hard_break(state, node, parent, index) {
      for (let i = index + 1; i < parent.childCount; i += 1) {
        if (parent.child(i).type !== node.type) { breakLine(state, "\\\n"); return; }
      }
    },
    table(state, node) {
      const rows = [];
      node.forEach((row) => {
        const line = [];
        row.forEach((cell) => { line.push(inlineText(cell, writers) || " "); });
        rows.push("| " + line.join(" | ") + " |");
        if (rows.length === 1) {
          const rule = [];
          row.forEach((cell) => {
            const side = cell.attrs.align;
            rule.push(side === "center" ? ":---:" : side === "right" ? "---:" : side === "left" ? ":---" : "---");
          });
          rows.push("| " + rule.join(" | ") + " |");
        }
      });
      rows.forEach((line, i) => {
        state.write(line);
        if (i < rows.length - 1) { state.ensureNewLine(); }
      });
      state.closeBlock(node);
    }
  }),
  marks: Object.assign({}, defaultMarkdownSerializer.marks, {
    strike: { open: "~~", close: "~~", mixable: true, expelEnclosingWhitespace: true }
  })
};

function write(doc) {
  const state = new State(writers.nodes, writers.marks, OPTIONS);
  state.renderContent(doc);
  return state.out;
}

// ---- Original merken: je Block der obersten Ebene seine Zeichen ----

function remember(text, doc) {
  const base = { text: text, doc: doc, index: new Map(), raw: [], gaps: [], tail: "" };
  const tops = md.parse(text, {}).filter((t) => t.level === 0 && t.nesting >= 0 && t.map);
  if (tops.length !== doc.childCount) { return base; }
  const starts = [0];
  for (let at = text.indexOf("\n"); at !== -1; at = text.indexOf("\n", at + 1)) { starts.push(at + 1); }
  const lineEnd = (line) => (line + 1 < starts.length ? starts[line + 1] - 1 : text.length);
  let done = 0;
  for (let i = 0; i < tops.length; i += 1) {
    const first = tops[i].map[0];
    let last = Math.min(tops[i].map[1], starts.length) - 1;
    while (last > first && text.slice(starts[last], lineEnd(last)).trim() === "") { last -= 1; }
    const from = starts[first], to = lineEnd(last);
    if (from < done || to < from) { return { text: text, doc: doc, index: new Map() }; }
    base.gaps.push(text.slice(done, from));
    base.raw.push(text.slice(from, to));
    base.index.set(doc.child(i), i);
    done = to;
  }
  base.tail = text.slice(done);
  return base;
}

function markdown(doc, base) {
  if (doc.eq(base.doc)) { return base.text; }
  if (!base.raw || !base.raw.length) { return write(doc) + "\n"; }
  const used = new Set(), seen = new Set();
  let out = "", before = -2, first = true;
  doc.forEach((node) => {
    let at = base.index.has(node) ? base.index.get(node) : -1;
    if (seen.has(at)) { at = -1; }
    // Neu gebaut, aber inhaltlich der nächste Block des Originals (etwa nach Eingabe am Ende).
    if (at === -1) {
      // Am Anfang steht ``before`` auf -2: Ohne die Untergrenze bricht child(-1) hier ab.
      for (let next = Math.max(0, before + 1); next < base.raw.length && next <= before + 2; next += 1) {
        if (!seen.has(next) && node.eq(base.doc.child(next))) { at = next; break; }
      }
    }
    seen.add(at);
    if (first) {
      if (at === 0) { out += base.gaps[0]; used.add(0); }
    } else if (at >= 0 && at === before + 1) {
      out += base.gaps[at]; used.add(at);
    } else {
      out += "\n\n";
    }
    out += at >= 0 ? base.raw[at] : write(schema.node("doc", null, [node]));
    before = at;
    first = false;
  });
  if (before === base.raw.length - 1) { out += base.tail; } else { out += "\n"; }
  // Was zwischen Blöcken stand und kein Block ist (Verweis-Definitionen), geht nicht verloren.
  base.gaps.forEach((gap, i) => {
    if (!used.has(i) && gap.trim() !== "") { out += "\n" + gap.trim() + "\n"; }
  });
  return out;
}

// ---- Ansicht ----

// Kästchen einer Aufgabenliste: anklickbar, der Text daneben bleibt bearbeitbar.
function taskView(node, view, getPos) {
  if (node.attrs.checked === null) { return null; }
  const dom = document.createElement("li");
  dom.className = "task";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = node.attrs.checked;
  box.contentEditable = "false";
  box.setAttribute("aria-label", "Erledigt");
  const content = document.createElement("div");
  dom.append(box, content);
  box.addEventListener("change", () => {
    const pos = getPos();
    if (typeof pos !== "number") { return; }
    view.dispatch(view.state.tr.setNodeAttribute(pos, "checked", box.checked));
  });
  return {
    dom: dom,
    contentDOM: content,
    update(next) {
      if (next.type !== node.type || next.attrs.checked === null) { return false; }
      box.checked = next.attrs.checked;
      return true;
    },
    stopEvent(event) { return event.target === box; },
    ignoreMutation(change) { return change.target === box; }
  };
}

// Bilder liegen relativ zum Ordner des Dokuments; der Server liefert sie unter …/raw/….
const DRAWING = /\.drawio\.png$/i;

function imageView(node) {
  const dom = document.createElement("img");
  const src = node.attrs.src || "";
  let address = src;
  if (!/^[a-z][a-z0-9+.-]*:/i.test(src)) {
    try {
      const root = new URL(mount.dataset.rawRoot + "/", location.href);
      const folder = new URL(mount.dataset.raw.replace(/[^/]*$/, ""), location.href);
      address = new URL(src.replace(/^\/+/, ""), src.charAt(0) === "/" ? root : folder).href;
    } catch (e) { address = src; }
  }
  dom.src = address;
  if (DRAWING.test(src)) {
    dom.classList.add("drawing");
    dom.dataset.drawing = address;
    dom.addEventListener("dblclick", () => {
      field.form.dispatchEvent(new CustomEvent("drawing-open", { detail: { src: src } }));
    });
  }
  if (node.attrs.alt) { dom.alt = node.attrs.alt; }
  if (node.attrs.title) { dom.title = node.attrs.title; }
  return { dom: dom, ignoreMutation: () => true };
}

const type = schema.nodes, mark = schema.marks;

function inList(state) {
  const from = state.selection.$from;
  for (let depth = from.depth; depth > 0; depth -= 1) {
    if (from.node(depth).type === type.list_item) { return depth; }
  }
  return 0;
}

function toggleBlock(nodeType, attrs) {
  return (state, dispatch) => {
    const parent = state.selection.$from.parent;
    const same = parent.type === nodeType && (!attrs || parent.attrs.level === attrs.level);
    return same ? setBlockType(type.paragraph)(state, dispatch) : setBlockType(nodeType, attrs)(state, dispatch);
  };
}

function toggleList(listType) {
  return (state, dispatch) => {
    if (inList(state)) { return liftListItem(type.list_item)(state, dispatch); }
    return wrapInList(listType, { tight: true })(state, dispatch);
  };
}

// Kästchen: in einer Liste das Kästchen an- oder abschalten, sonst eine Liste mit Kästchen anlegen.
function toggleTask(state, dispatch, view) {
  const depth = inList(state);
  if (!depth) {
    if (!wrapInList(type.bullet_list, { tight: true })(state, dispatch)) { return false; }
    return view ? toggleTask(view.state, view.dispatch, null) : true;
  }
  const from = state.selection.$from;
  const pos = from.before(depth), item = from.node(depth);
  if (dispatch) {
    dispatch(state.tr.setNodeAttribute(pos, "checked", item.attrs.checked === null ? false : null));
  }
  return true;
}

function link(state, dispatch) {
  const sel = state.selection;
  if (!sel.empty && state.doc.rangeHasMark(sel.from, sel.to, mark.link)) {
    return toggleMark(mark.link)(state, dispatch);
  }
  const href = window.prompt("Adresse oder Datei, auf die der Link zeigt (z. B. Plan.md oder https://…):", "");
  if (!href) { return false; }
  const attrs = { href: href.trim(), title: null };
  if (sel.empty) {
    if (dispatch) {
      dispatch(state.tr.replaceSelectionWith(schema.text(attrs.href, [mark.link.create(attrs)]), false));
    }
    return true;
  }
  return toggleMark(mark.link, attrs)(state, dispatch);
}

// Ein neuer Block kommt hinter den Block der obersten Ebene, in dem die Schreibmarke steht;
// ein leerer Absatz wird ersetzt. Die Schreibmarke steht danach im neuen Block.
function insertBlock(state, dispatch, node) {
  const from = state.selection.$from;
  if (from.depth < 1) { return false; }
  const top = from.node(1), start = from.before(1), end = from.after(1);
  const empty = top.type === type.paragraph && top.content.size === 0;
  if (dispatch) {
    const tr = empty ? state.tr.replaceWith(start, end, node) : state.tr.insert(end, node);
    const inside = tr.doc.resolve((empty ? start : end) + 1);
    dispatch(tr.setSelection(TextSelection.near(inside)).scrollIntoView());
  }
  return true;
}

function insertTable(state, dispatch) {
  const cell = (kind, text) => kind.create(null, schema.text(text));
  const table = type.table.create(null, [
    type.table_row.create(null, [cell(type.table_header, "Spalte 1"), cell(type.table_header, "Spalte 2")]),
    type.table_row.create(null, [cell(type.table_cell, "Wert"), cell(type.table_cell, "Wert")])
  ]);
  return insertBlock(state, dispatch, table);
}

function insertNote(state, dispatch) {
  const note = type.blockquote.create(null, type.paragraph.create(null, [
    schema.text("[!HINWEIS]"), type.softbreak.create(), schema.text("Text")
  ]));
  return insertBlock(state, dispatch, note);
}

function codeAction(state, dispatch) {
  const sel = state.selection;
  if (sel.empty || sel.$from.parent !== sel.$to.parent) {
    return toggleBlock(type.code_block)(state, dispatch);
  }
  return toggleMark(mark.code)(state, dispatch);
}

const hardBreak = chainCommands(exitCode, (state, dispatch) => {
  if (dispatch) { dispatch(state.tr.replaceSelectionWith(type.hard_break.create()).scrollIntoView()); }
  return true;
});

const ACTIONS = {
  bold: toggleMark(mark.strong),
  italic: toggleMark(mark.em),
  strike: toggleMark(mark.strike),
  code: codeAction,
  h1: toggleBlock(type.heading, { level: 1 }),
  h2: toggleBlock(type.heading, { level: 2 }),
  h3: toggleBlock(type.heading, { level: 3 }),
  list: toggleList(type.bullet_list),
  numbered: toggleList(type.ordered_list),
  check: toggleTask,
  quote: (state, dispatch) => lift(state, dispatch) || wrapIn(type.blockquote)(state, dispatch),
  link: link,
  table: insertTable,
  note: insertNote,
  "row-add": addRowAfter,
  "row-delete": deleteRow,
  "column-add": addColumnAfter,
  "column-delete": deleteColumn,
  "table-delete": deleteTable
};

// Ein Zitat, das mit „[!HINWEIS]“ beginnt, sieht aus wie die Hinweisbox im Dokument. Die Marke
// bleibt als Text stehen und lässt sich ändern; die Arten sind die des Servers (markdown.py).
const CALLOUTS = {
  hinweis: "note", note: "note", info: "note", tipp: "tip", tip: "tip", wichtig: "important",
  important: "important", warnung: "warning", warning: "warning", achtung: "caution", caution: "caution"
};

function callouts(doc) {
  const found = [];
  doc.descendants((node, pos) => {
    if (node.type !== type.blockquote) { return true; }
    const first = node.firstChild;
    const hit = first && first.type === type.paragraph
      ? /^\[!([A-Za-zÄÖÜäöü]{3,12})\]/.exec(first.textBetween(0, first.content.size, "\n", "\n")) : null;
    const kind = hit ? CALLOUTS[hit[1].toLowerCase()] : null;
    if (kind) {
      found.push(Decoration.node(pos, pos + node.nodeSize, { class: "callout callout-" + kind }));
      found.push(Decoration.inline(pos + 2, pos + 2 + hit[0].length, { class: "callout-mark" }));
    }
    return true;
  });
  return DecorationSet.create(doc, found);
}

function plugins() {
  const rules = inputRules({
    rules: [
      textblockTypeInputRule(/^(#{1,3})\s$/, type.heading, (found) => ({ level: found[1].length })),
      wrappingInputRule(/^\s*[-*+]\s$/, type.bullet_list, { tight: true }),
      wrappingInputRule(/^(\d+)[.)]\s$/, type.ordered_list, (found) => ({ order: +found[1], tight: true }),
        (found, node) => node.childCount + node.attrs.order === +found[1]),
      wrappingInputRule(/^\s*>\s$/, type.blockquote),
      textblockTypeInputRule(/^```$/, type.code_block),
      // „[ ] “ am Anfang eines Listenpunkts macht daraus ein Kästchen.
      new InputRule(/^\[([ xX]?)\]\s$/, (state, found, start, end) => {
        const depth = inList(state);
        if (!depth) { return null; }
        const from = state.selection.$from;
        return state.tr.delete(start, end)
          .setNodeAttribute(from.before(depth), "checked", found[1].trim() !== "");
      })
    ]
  });
  const keys = {
    "Mod-z": undo, "Mod-y": redo, "Shift-Mod-z": redo,
    "Mod-b": ACTIONS.bold, "Mod-i": ACTIONS.italic, "Mod-k": ACTIONS.link,
    "Shift-Enter": hardBreak,
    Enter: splitListItem(type.list_item),
    Tab: chainCommands(goToNextCell(1), sinkListItem(type.list_item)),
    "Shift-Tab": chainCommands(goToNextCell(-1), liftListItem(type.list_item))
  };
  return [
    rules, keymap(keys), keymap(baseKeymap), history(), dropCursor(), gapCursor(), tableEditing(),
    new Plugin({
      view: () => ({ update: () => { refresh(); if (typed) { typed(); } } }),
      props: { decorations: (state) => callouts(state.doc) }
    })
  ];
}

// ---- #-Verweise: dieselbe Auswahl wie im Textfeld (/-/static/refs.js, seit 3.62.0) ----

let typed = null;

// Der angefangene Verweis vor der Schreibmarke: „#“ am Anfang oder nach Leerraum bzw. Klammer.
// Nicht in Code. Die Stellen zählen im Dokument, ein Bild oder Umbruch als ein Zeichen.
function refDraft() {
  if (!view || mount.hidden) { return null; }
  const selection = view.state.selection;
  if (!selection.empty) { return null; }
  const from = selection.$from;
  if (!from.parent.isTextblock || from.parent.type.spec.code) { return null; }
  if (from.marks().some((mark) => mark.type.spec.code)) { return null; }
  const before = from.parent.textBetween(0, from.parentOffset, null, "\ufffc");
  const found = /(?:^|[\s(\[])#([^\s#]*)$/.exec(before);
  if (!found) { return null; }
  return { start: from.pos - found[1].length - 1, end: from.pos, text: found[1] };
}

function connectRefs() {
  if (!window.PortalRefs) { return; }
  window.PortalRefs.connect({
    target: mount,
    anchor: mount,
    aria: () => (view && !mount.hidden ? view.dom : null),
    draft: refDraft,
    replace: (span, text) => {
      if (!view) { return; }
      view.dispatch(view.state.tr.insertText(text, span.start, span.end));
      view.focus();
    },
    watch: (changed) => { typed = changed; },
    blurEvent: "focusout",
    capture: true,
    restRole: "textbox"
  });
}

// ---- Zeichnungen (drawings.js) ----

function connectDrawings() {
  field.form.addEventListener("drawing-context", (event) => {
    if (!view || mount.hidden) { return; }
    const node = view.state.selection.node;
    event.detail.src = node && node.type === type.image && DRAWING.test(node.attrs.src) ? node.attrs.src : "";
  });
  field.form.addEventListener("drawing-saved", (event) => {
    if (!view || mount.hidden) { return; }
    event.preventDefault();
    const saved = event.detail;
    if (!saved.new) {
      // Dieselbe Adresse, neuer Inhalt: Der Browser holt das Bild nur mit einem Zusatz neu.
      mount.querySelectorAll("img[data-drawing]").forEach((dom) => {
        dom.src = dom.dataset.drawing + "?stand=" + Date.now();
      });
      return;
    }
    if (!saved.old) {
      // Eine Zeichnung steht für sich, wie Tabelle und Hinweisbox.
      const image = type.image.create({ src: saved.src, alt: saved.alt });
      if (!insertBlock(view.state, view.dispatch, type.paragraph.create(null, image))) {
        view.dispatch(view.state.tr.replaceSelectionWith(image));
      }
    } else {
      const tr = view.state.tr;
      view.state.doc.descendants((node, pos) => {
        if (node.type === type.image && node.attrs.src === saved.old) {
          tr.setNodeAttribute(pos, "src", saved.src);
        }
      });
      view.dispatch(tr);
    }
    view.focus();
  });
}

// ---- Bilder (images.js): eingesetzt an der Schreibmarke, auch in Listen und Tabellen ----

function connectImages() {
  field.form.addEventListener("image-insert", (event) => {
    if (!view || mount.hidden) { return; }
    event.preventDefault();
    // Ohne Angaben ist es der Zeilenwechsel zwischen mehreren Bildern.
    const node = event.detail ? type.image.create(event.detail) : type.softbreak.create();
    view.dispatch(view.state.tr.replaceSelectionWith(node, false).scrollIntoView());
    view.focus();
  });
  field.form.addEventListener("image-place", (event) => {
    const spot = view && !mount.hidden ? view.posAtCoords(event.detail) : null;
    if (!spot) { return; }
    view.dispatch(view.state.tr.setSelection(TextSelection.near(view.state.doc.resolve(spot.pos))));
  });
}

// ---- Zusammenbau: Umschalter, Werkzeugleiste, Absenden ----

let view = null, base = null;

function refresh() {
  if (!bar || !view) { return; }
  const table = isInTable(view.state);
  bar.querySelectorAll("[data-md-table]").forEach((group) => { group.hidden = !table; });
}

function open() {
  const text = field.value.replace(/\r\n?/g, "\n");
  const doc = parser.parse(text);
  const state = EditorState.create({ doc: doc, plugins: plugins() });
  base = remember(text, state.doc);
  if (view) { view.destroy(); }
  view = new EditorView(mount, {
    state: state,
    nodeViews: { list_item: taskView, image: imageView },
    attributes: {
      class: "md wysiwyg-text", role: "textbox", "aria-multiline": "true",
      "aria-label": "Text des Dokuments", spellcheck: "true"
    }
  });
  refresh();
}

function sync() {
  if (!view || mount.hidden) { return; }
  try {
    field.value = markdown(view.state.doc, base);
  } catch (e) {
    // Lieber alles neu geschrieben als still den alten Text gespeichert.
    console.error(e);
    field.value = write(view.state.doc) + "\n";
  }
}

function show(mode, focus) {
  const rich = mode === "rich";
  if (rich) {
    // Ist diese Ansicht schon offen, steht das Geschriebene noch nicht im Textfeld.
    sync();
    try { open(); } catch (e) { return show("source", focus); }
  } else {
    sync();
  }
  mount.hidden = !rich;
  field.form.classList.toggle("is-rich", rich);
  field.hidden = rich;
  document.querySelectorAll("[data-source-only]").forEach((part) => { part.hidden = rich; });
  document.querySelectorAll("[data-rich-only]").forEach((part) => { part.hidden = !rich; });
  switcher.querySelectorAll("[data-mode]").forEach((button) => {
    button.setAttribute("aria-pressed", button.dataset.mode === mode ? "true" : "false");
  });
  if (!rich && view) { view.destroy(); view = null; }
  refresh();
  if (focus) { (rich ? view : field).focus(); }
  try { localStorage.setItem(STORE, mode); } catch (e) { /* ohne Speicher gilt die Vorgabe */ }
  return mode;
}

if (mount && field && switcher && bar) {
  switcher.hidden = false;
  switcher.addEventListener("click", (event) => {
    const button = event.target.closest("[data-mode]");
    if (button) { show(button.dataset.mode, true); }
  });
  // Die Knöpfe der Leiste gehören im formatierten Modus diesem Editor, sonst dem Textfeld.
  bar.addEventListener("click", (event) => {
    const button = event.target.closest("[data-md]");
    if (!button || !view || mount.hidden) { return; }
    event.stopPropagation();
    event.preventDefault();
    const action = ACTIONS[button.dataset.md];
    if (action) { action(view.state, view.dispatch, view); }
    view.focus();
  }, true);
  field.form.addEventListener("submit", sync, true);
  connectRefs();
  connectDrawings();
  connectImages();
  let wanted = "rich";
  try { wanted = localStorage.getItem(STORE) || "rich"; } catch (e) { wanted = "rich"; }
  show(wanted === "source" ? "source" : "rich", document.activeElement === field);
}
