// Leiste „Auswahl bearbeiten“, seit 3.46.0 (infraportal/bulkedit.py, templates/_bulk.html).
// Passt je Formular Vorschläge, Hinweis und die Wahl „Änderung“ an das gewählte Feld an; die Wahl
// „Änderung“ gilt nur für Felder mit mehreren Werten. Ist „alle Treffer des Filters“ gewählt,
// gehen die einzelnen Haken der Gruppe nicht mit. Ohne Skript bleibt alles sichtbar; der Server
// prüft ohnehin.
// Seit 3.47.1 ist die Leiste erst zu sehen, wenn in ihrer Gruppe mindestens ein Haken gesetzt
// ist (Klasse „open“, dazu bulk-ready.js und app.css). Sie bleibt offen, solange „alle“ gewählt
// ist, denn dann sind die Haken gesperrt und ließen sich sonst nicht mehr lösen.
(function () {
  "use strict";
  function reveal() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-bulk-bar]"), function (bar) {
      var group = bar.getAttribute("data-bulk-bar");
      var all = bar.querySelector("[data-bulk-all]");
      var any = document.querySelector('input[data-select="' + group + '"]:checked') !== null;
      bar.classList.toggle("open", any || Boolean(all && all.checked));
    });
  }
  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-bulk-field]"), function (field) {
      if (field.hasAttribute("data-bound")) { return; }
      field.setAttribute("data-bound", "");
      var form = field.form;
      var value = form.querySelector("[data-bulk-value]");
      var mode = form.querySelector("[data-bulk-mode]");
      var hint = form.querySelector("[data-bulk-hint]");
      var sync = function () {
        var option = field.options[field.selectedIndex];
        if (!option) { return; }
        if (value) { value.setAttribute("list", option.getAttribute("data-list") || ""); }
        if (mode) { mode.hidden = !option.hasAttribute("data-multi"); }
        if (hint) { hint.textContent = option.getAttribute("data-hint") || ""; }
      };
      field.addEventListener("change", sync);
      sync();
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-bulk-all]"), function (all) {
      if (all.hasAttribute("data-bound")) { return; }
      all.setAttribute("data-bound", "");
      var group = all.getAttribute("data-bulk-all");
      var rows = function (state) {
        Array.prototype.forEach.call(
          document.querySelectorAll(
            'input[data-select="' + group + '"], input[data-select-all="' + group + '"]'
          ),
          function (box) { box.disabled = state; }
        );
      };
      all.addEventListener("change", function () { rows(all.checked); });
      rows(all.checked);
    });
    reveal();
  }
  // Der Kopf-Haken (select-all.js) setzt die Haken der Zeilen ohne eigenes Ereignis; sein
  // eigenes change kommt hier erst an, wenn die Zeilen schon gesetzt sind.
  document.addEventListener("change", function (event) {
    var target = event.target;
    if (!target.hasAttribute) { return; }
    if (target.hasAttribute("data-select") || target.hasAttribute("data-select-all") ||
        target.hasAttribute("data-bulk-all")) { reveal(); }
  });
  // Zurück im Browser: Der stellt die Haken erst nach dem Laden wieder her.
  window.addEventListener("pageshow", reveal);
  // Listen mit Live-Filter (filters.js) ersetzen Tabelle und Leiste; dann neu binden.
  document.addEventListener("results:updated", init);
  init();
})();
