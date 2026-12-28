// Seite einer Aufgabe: Der Verlauf ist ohne JavaScript ein zugeklappter Abschnitt, damit die
// Seite nicht länger wird, wenn alle Bereiche untereinander stehen. Mit JavaScript ist er ein
// eigener Reiter (static/tabs.js); dann steht er offen und die Zeile zum Aufklappen entfällt.
(function () {
  "use strict";
  if (!document.querySelector("[data-tabs]")) { return; }
  var folds = document.querySelectorAll("details[data-open-as-tab]");
  Array.prototype.forEach.call(folds, function (fold) {
    fold.open = true;
    fold.classList.add("as-tab");
  });
})();
