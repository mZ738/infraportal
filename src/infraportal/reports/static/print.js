// Berichte (seit 3.27.0): Der Knopf öffnet den Druckdialog; dort lässt sich als PDF speichern.
// Ohne dieses Skript bleibt der Knopf verborgen, Drucken geht über den Browser.
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("[data-print]"), function (button) {
    button.hidden = false;
    button.addEventListener("click", function () { window.print(); });
  });
})();
