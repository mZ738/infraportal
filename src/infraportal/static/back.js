// Zurück-Knopf der Kopfzeile (a.button.back), seit 3.5.1: zurück zur vorher geöffneten Seite, wie
// der Zurück-Knopf des Browsers. Ohne dieses Skript, oder wenn die vorherige Seite nicht zum
// Portal gehört (neuer Tab, Lesezeichen, Verweis aus einer E-Mail), gilt die Adresse des Knopfs:
// eine Ebene höher.
(function () {
  "use strict";
  var back = document.querySelector("a.button.back");
  if (!back) { return; }
  function fromPortal() {
    if (window.history.length < 2 || !document.referrer) { return false; }
    try {
      return new URL(document.referrer).origin === window.location.origin;
    } catch (error) {
      return false;
    }
  }
  back.addEventListener("click", function (event) {
    // Mit Strg, Umschalt oder mittlerer Taste öffnet der Browser die Adresse wie gewohnt.
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    if (!fromPortal()) { return; }
    event.preventDefault();
    window.history.back();
  });
})();
