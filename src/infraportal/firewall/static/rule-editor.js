// Seite "Regeln bearbeiten".
// - "Weitere Regel" blendet die nächste leere Zeile ein.
// - "Hin- und Rückweg" (seit 1.27.0) übernimmt eine neue Regel in die nächste leere Zeile, mit
//   getauschter Quelle und Ziel (Rolle des Servers umgekehrt), und blendet sie ein.
// - "IP oder Netz unbekannt" (seit 3.33.0) stellt das Feld Gegenstück auf Freitext um: normale
//   Schrift und ein anderes Beispiel. Gespeichert wird der Haken auch ohne JavaScript.
// Ohne JavaScript bleiben die ersten leeren Zeilen nutzbar; für mehr speichern und neu öffnen.
(function () {
  "use strict";

  var addButton = document.querySelector("[data-add-rule]");
  var status = document.querySelector("[data-editor-status]");
  var FIELDS = ["peer", "protocol", "ports", "tenants", "description", "ticket_reference", "form_url"];

  function next() {
    return document.querySelector("[data-extra-row][hidden]");
  }

  function field(row, name) {
    return row.querySelector("[name$='-" + name + "']");
  }

  function refreshPeer(row) {
    var box = field(row, "peer_unknown");
    var peer = field(row, "peer");
    if (!box || !peer) return;
    if (!peer.dataset.placeholderAddress) peer.dataset.placeholderAddress = peer.placeholder;
    peer.classList.toggle("peer-as-text", box.checked);
    peer.classList.toggle("mono", !box.checked);
    peer.placeholder = box.checked ? peer.dataset.placeholderText : peer.dataset.placeholderAddress;
    peer.spellcheck = box.checked;
  }

  document.querySelectorAll("fieldset.rule-row").forEach(refreshPeer);
  document.addEventListener("change", function (event) {
    if (!event.target.matches("[data-peer-unknown]")) return;
    refreshPeer(event.target.closest("fieldset.rule-row"));
  });

  function refreshAdd() {
    if (addButton) addButton.hidden = !next();
  }

  function show(row) {
    row.hidden = false;
    var mirror = row.querySelector(".rule-mirror");
    if (mirror) mirror.hidden = false;
    refreshAdd();
  }

  document.querySelectorAll("fieldset.rule-row:not([hidden]) .rule-mirror").forEach(function (p) {
    p.hidden = false;
  });

  refreshAdd();
  if (addButton) {
    addButton.addEventListener("click", function () {
      var row = next();
      if (!row) return;
      show(row);
      var input = row.querySelector("input[type=text]");
      if (input) input.focus();
    });
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-mirror-rule]");
    if (!button) return;
    var source = button.closest("fieldset.rule-row");
    var target = next();
    if (!source || !target) {
      if (status) status.textContent = "Keine freie Zeile mehr. Bitte speichern und neu öffnen.";
      return;
    }
    FIELDS.forEach(function (name) {
      var from = field(source, name);
      var to = field(target, name);
      if (from && to) to.value = from.value;
    });
    // Ein übernommener Wert darf nicht in „Weitere Angaben“ verborgen bleiben.
    var more = target.querySelector("details.form-more");
    if (more) {
      var filled = Array.prototype.some.call(more.querySelectorAll("input"), function (input) {
        return input.value.trim() !== "";
      });
      if (filled) more.open = true;
    }
    var unknown = field(source, "peer_unknown");
    var unknownTo = field(target, "peer_unknown");
    if (unknown && unknownTo) {
      unknownTo.checked = unknown.checked;
      refreshPeer(target);
    }
    var role = field(source, "server_role");
    var flipped = field(target, "server_role");
    if (role && flipped) {
      flipped.value = role.value === "source" ? "destination" : "source";
    }
    show(target);
    var legend = target.querySelector("legend");
    if (legend) legend.textContent = "Neue Regel (Rückweg)";
    if (status) status.textContent = "Rückweg als weitere neue Regel eingefügt.";
    var select = field(target, "server_role");
    if (select) select.focus();
  });
})();
