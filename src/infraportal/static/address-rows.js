// Formular "Server anlegen/bearbeiten": weitere Adressen nach Bedarf (seit 1.28.0).
// Sichtbar ist immer genau eine leere Zeile. Sobald in der letzten sichtbaren Zeile eine
// IP-Adresse steht, erscheint die nächste. Ohne JavaScript bleibt es bei der einen leeren Zeile;
// die nächste kommt nach dem Speichern.
(function () {
  "use strict";

  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-address-row]"));

  function ip(row) {
    return row.querySelector("input[name$='-ip_address']");
  }

  function refresh() {
    var visible = rows.filter(function (row) { return !row.hidden; });
    var last = visible[visible.length - 1];
    var next = rows.filter(function (row) { return row.hidden; })[0];
    if (last && next && ip(last) && ip(last).value.trim() !== "") {
      next.hidden = false;
    }
  }

  rows.forEach(function (row) {
    var field = ip(row);
    if (field) field.addEventListener("input", refresh);
  });
  refresh();
})();
