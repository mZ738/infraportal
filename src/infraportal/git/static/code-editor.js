// Code-Editor der Anwendung Git (seit 3.64.0): CodeMirror statt Textfeld, mit Farben je Sprache,
// Zeilennummern, Suche und Syntaxprüfung. Ohne JavaScript bleibt das Textfeld; geprüft wird dann
// beim Speichern. Die Module liegen unter ./vendor (deploy/codeeditor-vendor.json); welche
// Endung welche Sprache ist, kommt vom Server (data-languages, git/syntax.py).
//
// Seit 3.65.0: Die Prüfung läuft für jede Datei, weil sie auch vor Zugangsdaten im Klartext
// warnt (git/credentials.py; nur Zeile und Art, nie der Wert). „Änderungen ansehen“ zeigt den
// Zeilenvergleich gegen den gespeicherten Stand. Ungespeicherter Text liegt als Entwurf im
// localStorage (Schlüssel DRAFT_PREFIX + Seite, höchstens DRAFT_DAYS Tage); gelöscht wird er,
// wenn die Dateiseite nach dem Speichern seine Kennung in ?saved= bekommt (draft-clear.js).
import { Compartment, EditorState } from "./vendor/codemirror-state-6.7.6.js";
import {
  EditorView, drawSelection, highlightActiveLine, highlightActiveLineGutter,
  highlightSpecialChars, keymap, lineNumbers,
} from "./vendor/codemirror-view-6.44.4.js";
import {
  defaultKeymap, history, historyKeymap, indentWithTab,
} from "./vendor/codemirror-commands-6.11.2.js";
import {
  StreamLanguage, bracketMatching, indentOnInput, indentUnit, syntaxHighlighting,
} from "./vendor/codemirror-language-6.13.1.js";
import { tagHighlighter, tags } from "./vendor/lezer-highlight-1.2.5.js";
import {
  highlightSelectionMatches, search, searchKeymap,
} from "./vendor/codemirror-search-6.7.3.js";
import { forceLinting, lintGutter, lintKeymap, linter } from "./vendor/codemirror-lint-6.9.8.js";
import { simpleMode } from "./vendor/codemirror-legacy-modes-mode-simple-mode-6.5.5.js";
import { yaml } from "./vendor/codemirror-legacy-modes-mode-yaml-6.5.5.js";
import { powerShell } from "./vendor/codemirror-legacy-modes-mode-powershell-6.5.5.js";
import { xml } from "./vendor/codemirror-legacy-modes-mode-xml-6.5.5.js";
import { toml } from "./vendor/codemirror-legacy-modes-mode-toml-6.5.5.js";
import { properties } from "./vendor/codemirror-legacy-modes-mode-properties-6.5.5.js";
import { standardSQL } from "./vendor/codemirror-legacy-modes-mode-sql-6.5.5.js";
import { shell } from "./vendor/codemirror-legacy-modes-mode-shell-6.5.5.js";
import { python } from "./vendor/codemirror-legacy-modes-mode-python-6.5.5.js";

// JSON, Markdown und Batch gibt es nicht als Legacy-Mode (bzw. nur mit Texten, an denen die
// Import-Umschreibung scheitert); dafür reichen einfache Regeln.
const json = simpleMode({
  start: [
    { regex: /"(?:[^\\"]|\\.)*"(?=\s*:)/, token: "propertyName" },
    { regex: /"(?:[^\\"]|\\.)*"?/, token: "string" },
    { regex: /-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/, token: "number" },
    { regex: /\b(?:true|false|null)\b/, token: "atom" },
    { regex: /[{}[\],:]/, token: "punctuation" },
  ],
  languageData: { name: "json" },
});

const markdown = simpleMode({
  start: [
    { regex: /```.*/, sol: true, token: "meta", next: "code" },
    { regex: /#{1,6}\s.*/, sol: true, token: "heading" },
    { regex: />.*/, sol: true, token: "quote" },
    { regex: /\s*(?:[-*+]|\d+[.)])\s/, sol: true, token: "keyword" },
    { regex: /`[^`]*`/, token: "string" },
    { regex: /\*\*[^*]+\*\*|__[^_]+__/, token: "strong" },
    { regex: /\*[^*\s][^*]*\*|_[^_\s][^_]*_/, token: "emphasis" },
    { regex: /!?\[[^\]]*\]\([^)]*\)/, token: "link" },
    { regex: /<https?:\/\/[^>]+>/, token: "url" },
    { regex: /[^`*_[!<]+|./, token: null },
  ],
  code: [
    { regex: /```\s*$/, sol: true, token: "meta", next: "start" },
    { regex: /.*/, token: "string" },
  ],
  languageData: { name: "markdown" },
});

const batch = simpleMode({
  start: [
    { regex: /\s*(?:@?rem\b|::).*/i, sol: true, token: "comment" },
    { regex: /\s*:[A-Za-z_][\w.-]*/, sol: true, token: "labelName" },
    { regex: /"[^"]*"?/, token: "string" },
    { regex: /%%~?[A-Za-z]|%~[A-Za-z]*\d|%\d|%[^%\s]+%|![^!\s]+!/, token: "variable-2" },
    {
      regex: /@?\b(?:echo|set|setlocal|endlocal|if|else|for|in|do|goto|call|exit|not|exist|defined|errorlevel|equ|neq|lss|leq|gtr|geq|shift|pushd|popd|cd|chdir|start|pause|title|cls|copy|del|move|mkdir|md|rmdir|rd|type|ren)\b/i,
      token: "keyword",
    },
    { regex: /\b\d+\b/, token: "number" },
    { regex: /[|&<>()]/, token: "operator" },
    { regex: /[^"%!@|&<>()\w]+|\w+|./, token: null },
  ],
  languageData: { name: "batch" },
});

const MODES = {
  yaml, powershell: powerShell, json, xml, toml, ini: properties, shell,
  markdown, sql: standardSQL, batch, python,
};
const LANGUAGES = {};
for (const [key, mode] of Object.entries(MODES)) LANGUAGES[key] = StreamLanguage.define(mode);

// Eigene Zuordnung statt classHighlighter: Der kennt keine Tag- und Attributnamen (XML).
const highlighter = tagHighlighter([
  { tag: tags.heading, class: "tok-heading" },
  { tag: tags.emphasis, class: "tok-emphasis" },
  { tag: tags.strong, class: "tok-strong" },
  { tag: [tags.link, tags.url], class: "tok-link" },
  { tag: tags.keyword, class: "tok-keyword" },
  { tag: [tags.atom, tags.bool], class: "tok-atom" },
  { tag: tags.string, class: "tok-string" },
  { tag: [tags.special(tags.string), tags.regexp, tags.escape], class: "tok-string2" },
  { tag: tags.number, class: "tok-number" },
  { tag: [tags.special(tags.variableName), tags.labelName], class: "tok-variable2" },
  { tag: tags.definition(tags.variableName), class: "tok-definition" },
  { tag: tags.standard(tags.variableName), class: "tok-builtin" },
  { tag: [tags.propertyName, tags.attributeName], class: "tok-property" },
  { tag: [tags.tagName, tags.typeName], class: "tok-tag" },
  { tag: tags.comment, class: "tok-comment" },
  { tag: [tags.meta, tags.quote], class: "tok-meta" },
  { tag: tags.operator, class: "tok-operator" },
  { tag: tags.invalid, class: "tok-invalid" },
]);

const DRAFT_PREFIX = "portal-git-draft:";
const DRAFT_DAYS = 7;

const store = {
  get(key) {
    try {
      return JSON.parse(localStorage.getItem(key) || "null");
    } catch {
      return null;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // Voll oder gesperrt (privates Fenster): dann eben ohne Entwurf.
    }
  },
  remove(key) {
    try {
      localStorage.removeItem(key);
    } catch {
      // wie oben
    }
  },
  expire() {
    const limit = Date.now() - DRAFT_DAYS * 86400000;
    try {
      for (let i = localStorage.length - 1; i >= 0; i -= 1) {
        const key = localStorage.key(i);
        if (key && key.startsWith(DRAFT_PREFIX)) {
          const value = store.get(key);
          if (!value || !(value.at > limit)) localStorage.removeItem(key);
        }
      }
    } catch {
      // wie oben
    }
  },
};

// Kurze Prüfsumme (FNV-1a) des gespeicherten Texts: Ob sich die Datei seit dem Entwurf geändert
// hat, entscheidet ihr Inhalt, nicht der Stand des Repositorys (eine andere Datei zählt nicht).
const fingerprint = (value) => {
  let hash = 0x811c9dc5;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return `${value.length}:${hash.toString(16)}`;
};

const newId = () => {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
};

function setup(area) {
  const form = area.form;
  const known = JSON.parse(area.dataset.languages || "{}");
  const extensions = known.extensions || {};
  const languages = known.languages || {};
  const status = document.querySelector("[data-check-status]");
  const label = document.querySelector("[data-lang-label]");
  const nameField = form.querySelector("#field-filename");
  const bomField = form.querySelector("input[name=bom]");
  const language = new Compartment();
  const unit = new Compartment();
  let checks = false;

  const fileName = () => (nameField ? nameField.value : area.dataset.filename || "");
  // Pfad im Repository: beim Bearbeiten die Datei, bei einer neuen Datei Ordner und Name.
  const filePath = () => {
    if (!nameField) return area.dataset.filename || "";
    const folder = area.dataset.folder || "";
    return folder ? `${folder}/${nameField.value}` : nameField.value;
  };
  const keyFor = (name) => {
    const base = name.replace(/\\/g, "/").split("/").pop();
    const dot = base.lastIndexOf(".");
    return dot > 0 ? extensions[base.slice(dot + 1).toLowerCase()] || "" : "";
  };
  const say = (text, bad) => {
    status.hidden = !text;
    status.textContent = text;
    status.classList.toggle("git-check-bad", Boolean(bad));
  };

  const post = async (url, fields) => {
    const body = new FormData();
    body.set("csrf_token", form.elements.csrf_token.value);
    for (const [key, value] of Object.entries(fields)) body.set(key, value);
    const response = await fetch(url, { method: "POST", body, credentials: "same-origin" });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  };

  async function lint(view) {
    let answer;
    try {
      answer = await post(area.dataset.check, { content: view.state.doc.toString(), filename: fileName() });
    } catch {
      say("Die Prüfung ist gerade nicht erreichbar; geprüft wird beim Speichern.");
      return [];
    }
    const doc = view.state.doc;
    const mark = (p, severity) => {
      const line = doc.line(Math.min(Math.max(p.line, 1), doc.lines));
      const from = Math.min(line.from + Math.max(p.column, 1) - 1, line.to);
      const end = p.end ? Math.min(line.from + p.end - 1, line.to) : line.to;
      return { from, to: end > from ? end : from, severity, message: p.message };
    };
    const errors = answer.available ? answer.problems.map((p) => mark(p, "error")) : [];
    const leaks = (answer.secrets || []).map((p) => mark(p, "warning"));
    const parts = [];
    if (answer.available) {
      parts.push(
        errors.length
          ? `${answer.label}: ${errors.length} Syntaxfehler, erster in Zeile ${answer.problems[0].line}`
          : `${answer.label}: keine Syntaxfehler`,
      );
    } else if (answer.note && checks) {
      parts.push(answer.note);
    }
    if (leaks.length) {
      parts.push(`${leaks.length} mögliche Zugangsdaten im Klartext, erste in Zeile ${answer.secrets[0].line}`);
    }
    say(parts.join(" · "), errors.length + leaks.length > 0);
    return [...errors, ...leaks];
  }

  // Seit 3.69.0: Hinweise von PSScriptAnalyzer bzw. pyflakes, nur als Information; sie hindern
  // nie am Speichern. Eigene Abfrage mit längerer Pause, weil ein Lauf Sekunden dauert.
  const hintNote = document.querySelector("[data-lint-status]");
  async function hints(view) {
    const key = keyFor(fileName());
    if (key !== "powershell" && key !== "python") {
      if (hintNote) hintNote.hidden = true;
      return [];
    }
    let answer;
    try {
      answer = await post(area.dataset.check, {
        content: view.state.doc.toString(), filename: fileName(), lint: "1",
      });
    } catch {
      return [];
    }
    const doc = view.state.doc;
    const found = (answer.available ? answer.hints : []).map((h) => {
      const line = doc.line(Math.min(Math.max(h.line, 1), doc.lines));
      const from = Math.min(line.from + Math.max(h.column, 1) - 1, line.to);
      return { from, to: line.to > from ? line.to : from, severity: "info", message: `${h.rule}: ${h.message}`, source: answer.tool };
    });
    if (hintNote) {
      hintNote.hidden = false;
      hintNote.textContent = !answer.available
        ? `${answer.tool || "Linter"}: ${answer.note}`
        : found.length
          ? `${answer.tool}: ${found.length} ${found.length === 1 ? "Hinweis" : "Hinweise"}, erster in Zeile ${answer.hints[0].line} (nur zur Information)`
          : `${answer.tool}: keine Hinweise`;
    }
    return found;
  }

  const unitFor = (key) => indentUnit.of(key === "yaml" || key === "json" ? "  " : "    ");
  function apply(view) {
    const key = keyFor(fileName());
    const support = key ? LANGUAGES[key] : null;
    const info = languages[key];
    checks = Boolean(info && info.checks);
    if (label) label.textContent = info ? `${info.label}${checks ? " · mit Syntaxprüfung" : ""}` : "";
    const effects = [language.reconfigure(support ? support : []), unit.reconfigure(unitFor(key))];
    if (view) view.dispatch({ effects });
    return support;
  }

  // Shadow Root: Nur dort legt CodeMirror sein Grundthema über adoptedStyleSheets an; im
  // Dokument bräuchte es ein <style>-Element, das die CSP (style-src 'self') sperrt.
  const host = document.createElement("div");
  host.className = "git-editor-host";
  const shadow = host.attachShadow({ mode: "open" });
  const sheet = document.createElement("link");
  sheet.rel = "stylesheet";
  sheet.href = area.dataset.style;
  shadow.append(sheet);
  area.insertAdjacentElement("afterend", host);

  const initial = apply(null);
  const listeners = [];
  const view = new EditorView({
    parent: shadow,
    root: shadow,
    doc: area.value,
    extensions: [
      lineNumbers(),
      highlightActiveLineGutter(),
      highlightSpecialChars(),
      history(),
      drawSelection(),
      indentOnInput(),
      bracketMatching(),
      highlightActiveLine(),
      highlightSelectionMatches(),
      search({ top: true }),
      syntaxHighlighting(highlighter),
      language.of(initial ? initial : []),
      unit.of(unitFor(keyFor(fileName()))),
      EditorState.tabSize.of(4),
      linter(lint, { delay: 1200 }),
      linter(hints, { delay: 4000 }),
      lintGutter(),
      keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap, ...lintKeymap, indentWithTab]),
      EditorView.updateListener.of((update) => {
        if (update.docChanged) for (const listener of listeners) listener();
      }),
      EditorView.editorAttributes.of({ class: "portal-cm" }),
      EditorView.contentAttributes.of({
        "aria-label": "Inhalt der Datei",
        "aria-describedby": "git-editor-keys",
        spellcheck: "false",
      }),
    ],
  });
  area.hidden = true;

  // --- Entwurf im Browser ---------------------------------------------------------------------
  // Grundlage ist der gespeicherte Text. Kommt die Seite nach einem Fehler beim Speichern zurück
  // (data-dirty), ist der Text im Editor schon ungespeichert.
  const serverDirty = area.dataset.dirty === "1";
  const baseline = serverDirty ? null : area.value;
  const draftField = form.elements.draft;
  const draftKey = DRAFT_PREFIX + location.pathname + (nameField ? `?in=${area.dataset.folder || ""}` : "");
  if (draftField && !draftField.value) draftField.value = newId();
  let submitting = false;
  let pausedForBanner = false;
  const text = () => view.state.doc.toString();
  const dirty = () => baseline === null || text() !== baseline;
  store.expire();
  const earlier = store.get(draftKey);
  // Prüfsumme der gespeicherten Datei; nach einem Fehler beim Speichern die des Entwurfs davor.
  const orig = baseline !== null ? fingerprint(baseline) : (earlier && earlier.orig) || "";

  const saveDraft = () => {
    if (pausedForBanner || !draftField) return;
    if (!dirty()) {
      store.remove(draftKey);
      return;
    }
    store.set(draftKey, {
      id: draftField.value,
      text: text(),
      name: nameField ? nameField.value : "",
      orig,
      at: Date.now(),
    });
  };
  let draftTimer = 0;
  listeners.push(() => {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(saveDraft, 600);
  });
  if (nameField) nameField.addEventListener("input", () => listeners.forEach((l) => l()));

  const banner = document.querySelector("[data-draft-banner]");
  if (banner && earlier && typeof earlier.text === "string" && earlier.text !== text() && !serverDirty) {
    pausedForBanner = true;
    const when = new Date(earlier.at).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" });
    const changed = earlier.orig && earlier.orig !== orig
      ? " Die Datei hat seitdem einen neueren Stand; prüfe die Änderung vor dem Speichern mit „Änderungen ansehen“."
      : "";
    banner.querySelector("[data-draft-text]").textContent =
      `Hier liegt ein ungespeicherter Entwurf vom ${when}.${changed}`;
    banner.hidden = false;
    const close = () => {
      banner.hidden = true;
      pausedForBanner = false;
    };
    banner.querySelector("[data-draft-restore]").addEventListener("click", () => {
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: earlier.text } });
      if (nameField && earlier.name) {
        nameField.value = earlier.name;
        apply(view);
      }
      if (earlier.id && draftField) draftField.value = earlier.id;
      close();
      saveDraft();
      forceLinting(view);
      view.focus();
    });
    banner.querySelector("[data-draft-discard]").addEventListener("click", () => {
      store.remove(draftKey);
      close();
      view.focus();
    });
  } else if (serverDirty) {
    saveDraft();
  }

  window.addEventListener("beforeunload", (event) => {
    if (submitting || !dirty()) return;
    clearTimeout(draftTimer);
    saveDraft();
    event.preventDefault();
    event.returnValue = "";
  });

  form.addEventListener("submit", () => {
    area.value = text();
    submitting = true;
    clearTimeout(draftTimer);
    // Nicht löschen: Scheitert das Speichern (Sitzung abgelaufen, Netz weg), bleibt der Entwurf.
    saveDraft();
  });

  // --- Änderungen ansehen ---------------------------------------------------------------------
  const panel = document.querySelector("[data-preview-panel]");
  const previewButton = form.querySelector("[data-preview-now]");
  let previewTimer = 0;
  async function preview() {
    const lines = panel.querySelector("[data-preview-lines]");
    const note = panel.querySelector("[data-preview-note]");
    const counts = panel.querySelector("[data-preview-counts]");
    let answer;
    try {
      answer = await post(area.dataset.preview, {
        content: text(),
        filename: filePath(),
        bom: bomField && bomField.checked ? "1" : "",
      });
    } catch {
      note.textContent = "Der Vergleich ist gerade nicht erreichbar.";
      lines.replaceChildren();
      counts.replaceChildren();
      return;
    }
    note.textContent = answer.note || "";
    counts.replaceChildren();
    if (answer.lines.length) {
      const wrap = document.createElement("span");
      wrap.className = "git-counts";
      const plus = document.createElement("span");
      plus.className = "git-plus";
      plus.textContent = `+${answer.added}`;
      const minus = document.createElement("span");
      minus.className = "git-minus";
      minus.textContent = `−${answer.removed}`;
      wrap.append(plus, " ", minus);
      counts.append(wrap);
    }
    const rows = answer.lines.map(([sign, value]) => {
      const row = document.createElement("div");
      if (sign === "@") {
        row.className = "diff-gap";
        row.textContent = value;
        return row;
      }
      const mark = document.createElement("span");
      mark.className = "diff-sign";
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = sign === "-" ? "−" : sign;
      row.append(mark);
      if (sign === "+" || sign === "-") {
        row.className = sign === "+" ? "diff-add" : "diff-del";
        const spoken = document.createElement("span");
        spoken.className = "visually-hidden";
        spoken.textContent = sign === "+" ? "Neu: " : "Entfernt: ";
        row.append(spoken);
      }
      row.append(value);
      return row;
    });
    lines.replaceChildren(...rows);
    lines.hidden = rows.length === 0;
  }
  if (panel && previewButton) {
    previewButton.hidden = false;
    previewButton.addEventListener("click", () => {
      const open = panel.hidden;
      panel.hidden = !open;
      previewButton.setAttribute("aria-expanded", String(open));
      previewButton.textContent = open ? "Vorschau schließen" : "Änderungen ansehen";
      if (open) {
        preview();
        panel.scrollIntoView({ block: "nearest" });
      }
    });
    // Offen bleibt sie aktuell: nach einer Tipp-Pause neu vergleichen.
    listeners.push(() => {
      if (panel.hidden) return;
      clearTimeout(previewTimer);
      previewTimer = setTimeout(preview, 1200);
    });
    if (bomField) bomField.addEventListener("change", () => { if (!panel.hidden) preview(); });
  }

  if (nameField) {
    nameField.addEventListener("change", () => {
      apply(view);
      forceLinting(view);
    });
  }
  for (const link of document.querySelectorAll("[data-goto-line]")) {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      const line = view.state.doc.line(Math.min(Number(link.dataset.gotoLine), view.state.doc.lines));
      view.dispatch({ selection: { anchor: line.from }, scrollIntoView: true });
      view.focus();
    });
  }
  const button = form.querySelector("[data-check-now]");
  if (button) {
    button.hidden = false;
    button.addEventListener("click", () => forceLinting(view));
  }
  const keys = document.getElementById("git-editor-keys");
  if (keys) keys.hidden = false;
}

for (const area of document.querySelectorAll("textarea[data-code-editor]")) setup(area);
