// Direktlink auf Detailseiten (Zertifikat, Server): ergänzt bei relativem Link die aktuelle Adresse und kopiert
// ihn per Knopfdruck. Ohne JavaScript bleibt der Link im Feld sichtbar und markierbar.
(function () {
  "use strict";
  document.querySelectorAll("input[data-permalink]").forEach(function (input) {
    if (input.value.charAt(0) === "/") input.value = window.location.origin + input.value;
    input.addEventListener("focus", function () { input.select(); });
  });
  document.querySelectorAll("button[data-copy]").forEach(function (button) {
    const input = document.getElementById(button.getAttribute("data-copy"));
    if (!input) return;
    const label = button.textContent;
    button.hidden = false;
    button.addEventListener("click", function () {
      function done(text) {
        button.textContent = text;
        window.setTimeout(function () { button.textContent = label; }, 2000);
      }
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(input.value).then(
          function () { done("Kopiert"); },
          function () { input.focus(); input.select(); done("Bitte mit Strg+C kopieren"); }
        );
      } else {
        input.focus();
        input.select();
        done("Bitte mit Strg+C kopieren");
      }
    });
  });
})();
