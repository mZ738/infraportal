// Auswahl mit Haken in Tabellen, seit 3.46.0.
// Ein Kopf-Haken <input type="checkbox" data-select-all="gruppe"> wählt alle Haken
// <input type="checkbox" data-select="gruppe"> der Seite an oder ab und zeigt „teilweise“, wenn
// nur einige gewählt sind. Ein Element mit data-select-count="gruppe" nennt die Zahl der gewählten
// (aria-live). Ohne dieses Skript bleibt der Kopf-Haken versteckt; die einzelnen Haken und die
// Wahl „alle Einträge“ funktionieren trotzdem.
(function () {
  "use strict";
  function boxes(group) {
    return document.querySelectorAll('input[type="checkbox"][data-select="' + group + '"]');
  }
  function update(group) {
    var all = boxes(group);
    var checked = 0;
    Array.prototype.forEach.call(all, function (box) { if (box.checked) { checked += 1; } });
    Array.prototype.forEach.call(
      document.querySelectorAll('[data-select-all="' + group + '"]'),
      function (head) {
        head.checked = all.length > 0 && checked === all.length;
        head.indeterminate = checked > 0 && checked < all.length;
      }
    );
    Array.prototype.forEach.call(
      document.querySelectorAll('[data-select-count="' + group + '"]'),
      function (label) { label.textContent = checked ? checked + " ausgewählt" : ""; }
    );
  }
  function init() {
    var groups = {};
    Array.prototype.forEach.call(document.querySelectorAll("[data-select-all]"), function (head) {
      var group = head.getAttribute("data-select-all");
      groups[group] = true;
      if (head.hasAttribute("data-bound")) { return; }
      head.setAttribute("data-bound", "");
      // Erst den Haken selbst, dann die Hülle: closest() fände sonst den Haken (er trägt in
      // _bulk.html selbst hidden), und die Hülle bliebe versteckt (so von 3.46.0 bis 3.47.0).
      head.hidden = false;
      var wrap = head.closest("[hidden]");
      if (wrap) { wrap.hidden = false; }
      head.addEventListener("change", function () {
        Array.prototype.forEach.call(boxes(group), function (box) { box.checked = head.checked; });
        update(group);
      });
    });
    Object.keys(groups).forEach(update);
  }
  document.addEventListener("change", function (event) {
    var group = event.target.getAttribute && event.target.getAttribute("data-select");
    if (group) { update(group); }
  });
  // Seit 3.46.0: Listen mit Live-Filter (filters.js) ersetzen die Tabelle; dann neu binden.
  document.addEventListener("results:updated", init);
  init();
})();
