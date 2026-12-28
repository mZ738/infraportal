// Werkzeugleiste über dem Textfeld der Dokumentation (seit 3.52.0): setzt die Zeichen von
// Markdown um die Markierung. Ohne JavaScript bleibt die Leiste verborgen und das Textfeld
// arbeitet wie bisher.
(function () {
  "use strict";

  var bar = document.querySelector("[data-md-toolbar]");
  if (!bar) { return; }
  var field = document.getElementById(bar.getAttribute("aria-controls"));
  if (!field) { return; }

  // Um die Markierung: Zeichen davor und danach, und was dasteht, wenn nichts markiert ist.
  var WRAP = {
    bold: ["**", "**", "fett"],
    italic: ["*", "*", "kursiv"],
    strike: ["~~", "~~", "gestrichen"],
    code: ["`", "`", "Code"]
  };
  // Vor jede markierte Zeile.
  var PREFIX = { h1: "# ", h2: "## ", h3: "### ", list: "- ", check: "- [ ] ", quote: "> " };
  var OLD_PREFIX = /^(#{1,6} |- \[[ xX]\] |[-*+] |\d{1,9}[.)] |> )/;
  var TABLE = "| Spalte 1 | Spalte 2 |\n| --- | --- |\n| Wert | Wert |";
  var NOTE = "> [!HINWEIS]\n> Text";

  function replace(start, end, text, selectFrom, selectTo) {
    field.focus();
    field.setSelectionRange(start, end);
    // insertText hält den Schritt in der Rückgängig-Liste des Browsers (Strg+Z).
    var done = false;
    try { done = document.execCommand("insertText", false, text); } catch (e) { done = false; }
    if (!done) { field.setRangeText(text, start, end, "end"); }
    field.setSelectionRange(start + selectFrom, start + selectTo);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function wrap(before, after, sample) {
    var start = field.selectionStart, end = field.selectionEnd, value = field.value;
    var chosen = value.slice(start, end);
    // Steht die Markierung schon in den Zeichen, nimmt derselbe Knopf sie wieder weg.
    if (value.slice(start - before.length, start) === before &&
        value.slice(end, end + after.length) === after) {
      replace(start - before.length, end + after.length, chosen, 0, chosen.length);
      return;
    }
    if (chosen.length >= before.length + after.length &&
        chosen.slice(0, before.length) === before && chosen.slice(-after.length) === after) {
      var inner = chosen.slice(before.length, chosen.length - after.length);
      replace(start, end, inner, 0, inner.length);
      return;
    }
    var text = chosen || sample;
    replace(start, end, before + text + after, before.length, before.length + text.length);
  }

  function lines(make) {
    var value = field.value;
    var start = value.lastIndexOf("\n", field.selectionStart - 1) + 1;
    var end = value.indexOf("\n", field.selectionEnd);
    if (end === -1) { end = value.length; }
    if (field.selectionEnd > field.selectionStart && value.charAt(field.selectionEnd - 1) === "\n") {
      end = field.selectionEnd - 1;
    }
    var rows = value.slice(start, end).split("\n");
    var text = rows.map(make).join("\n");
    replace(start, end, text, 0, text.length);
  }

  function prefix(mark) {
    lines(function (row) {
      var bare = row.replace(OLD_PREFIX, "");
      // Derselbe Knopf zweimal nimmt das Zeichen wieder weg.
      return row.indexOf(mark) === 0 && row.length - bare.length === mark.length ? bare : mark + bare;
    });
  }

  function numbered() {
    var number = 0;
    lines(function (row) {
      number += 1;
      return number + ". " + row.replace(OLD_PREFIX, "");
    });
  }

  function link() {
    var start = field.selectionStart, end = field.selectionEnd;
    var chosen = field.value.slice(start, end) || "Text";
    var target = "Datei.md";
    var text = "[" + chosen + "](" + target + ")";
    // Markiert bleibt das Ziel, damit man es gleich überschreibt.
    replace(start, end, text, chosen.length + 3, chosen.length + 3 + target.length);
  }

  function block(text) {
    var start = field.selectionStart, value = field.value;
    var lead = start === 0 || value.slice(0, start).slice(-2) === "\n\n" ? ""
      : value.charAt(start - 1) === "\n" ? "\n" : "\n\n";
    var tail = value.slice(field.selectionEnd, field.selectionEnd + 1) === "\n" ? "\n" : "\n\n";
    replace(start, field.selectionEnd, lead + text + tail, lead.length, lead.length + text.length);
  }

  function run(action) {
    if (WRAP[action]) { wrap(WRAP[action][0], WRAP[action][1], WRAP[action][2]); }
    else if (PREFIX[action]) { prefix(PREFIX[action]); }
    else if (action === "numbered") { numbered(); }
    else if (action === "link") { link(); }
    else if (action === "table") { block(TABLE); }
    else if (action === "note") { block(NOTE); }
  }

  bar.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-md]");
    if (button) { run(button.getAttribute("data-md")); }
  });
  field.addEventListener("keydown", function (event) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) { return; }
    var key = event.key.toLowerCase();
    var action = key === "b" ? "bold" : key === "i" ? "italic" : key === "k" ? "link" : "";
    if (action) {
      event.preventDefault();
      run(action);
    }
  });
  bar.hidden = false;
})();
