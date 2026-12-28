// Lädt die Seiten „Alarme“ und „Quittiert“ jede Minute neu (seit 5.0.0; vorher tat das der Browser
// über <meta http-equiv="refresh">, so weiter ohne Skript). Solange ein Haken gesetzt oder ein Grund
// angefangen ist, wartet das Neuladen, und die Seite sagt es: Sonst wäre die Eingabe weg.
(function () {
  "use strict";
  var note = document.querySelector("[data-auto-reload]");
  if (!note) { return; }
  var seconds = Number(note.getAttribute("data-auto-reload")) || 60;
  var running = note.textContent;
  var paused = "Das Neuladen ist angehalten, solange Alarme ausgewählt sind oder eine Eingabe angefangen ist.";
  var typedAt = 0;

  // Die Meldung der letzten Aktion soll nicht nach jedem Neuladen wiederkommen.
  var here = new URL(window.location.href);
  if (here.searchParams.has("msg")) {
    here.searchParams.delete("msg");
    here.searchParams.delete("n");
    window.history.replaceState(null, "", here.pathname + here.search + here.hash);
  }

  function changed(field) {
    if (field.type === "checkbox") { return field.checked; }
    if (field.tagName === "SELECT") {
      return Array.prototype.some.call(field.options, function (option) {
        return option.selected !== option.defaultSelected;
      });
    }
    return (field.tagName === "TEXTAREA" || field.type === "text") &&
      field.value.trim() !== field.defaultValue.trim();
  }
  function started() {
    return Array.prototype.some.call(
      document.querySelectorAll("#results input, #results textarea, #results select"), changed
    );
  }
  function show() {
    var text = started() ? paused : running;
    if (note.textContent !== text) { note.textContent = text; }
  }
  document.addEventListener("input", function () { typedAt = Date.now(); show(); });
  document.addEventListener("change", show);
  document.addEventListener("results:updated", show);
  window.addEventListener("pageshow", show);
  show();

  window.setInterval(function () {
    // Wer gerade tippt (auch in der Suche), behält den Cursor.
    if (started() || Date.now() - typedAt < 5000) { return; }
    // Nach einer abgelehnten Eingabe steht die Seite unter der Adresse des Formulars.
    if (window.location.pathname === note.getAttribute("data-page")) { window.location.reload(); }
    else { window.location.assign(note.getAttribute("data-url")); }
  }, seconds * 1000);
})();
