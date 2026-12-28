// Git (seit 3.65.0): Nach dem Speichern im Editor kommt die Dateiseite mit ?saved=<Kennung>.
// Dieses Skript löscht den Entwurf mit dieser Kennung aus dem localStorage (code-editor.js legt
// ihn an) und nimmt den Parameter aus der Adresse, damit ein Lesezeichen ihn nicht mitnimmt.
(function () {
  "use strict";

  var params = new URLSearchParams(window.location.search);
  var id = params.get("saved");
  if (!id) return;
  try {
    for (var i = window.localStorage.length - 1; i >= 0; i -= 1) {
      var key = window.localStorage.key(i);
      if (key && key.indexOf("portal-git-draft:") === 0) {
        var value = null;
        try {
          value = JSON.parse(window.localStorage.getItem(key) || "null");
        } catch (e) {
          value = null;
        }
        if (value && value.id === id) window.localStorage.removeItem(key);
      }
    }
  } catch (e) {
    // localStorage gesperrt: Es gibt dann auch keinen Entwurf.
  }
  params.delete("saved");
  var rest = params.toString();
  window.history.replaceState(null, "", window.location.pathname + (rest ? "?" + rest : "") + window.location.hash);
})();
