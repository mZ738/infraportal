// Ein- und ausklappbare Abschnitte (<details data-fold="name">), seit 3.2.0.
// Ohne dieses Skript klappen sie trotzdem; es merkt sich nur je Seite für diese Sitzung des
// Browsers, was offen und (seit 3.17.0) was zu war, und öffnet den Abschnitt, auf den die
// Adresse zeigt (#software). Ein Abschnitt mit data-fold-keep bleibt, wie die Seite ihn liefert
// (dort steht ein Fehler). Knöpfe in [data-fold-all] klappen alle Abschnitte auf oder zu.
(function () {
  "use strict";
  var folds = document.querySelectorAll("details[data-fold]");
  function key(fold) {
    return "fold:" + location.pathname + ":" + fold.getAttribute("data-fold");
  }
  function read(name) {
    try { return sessionStorage.getItem(name); } catch (error) { return null; }
  }
  function write(name, value) {
    try { sessionStorage.setItem(name, value); } catch (error) { /* privates Fenster */ }
  }
  Array.prototype.forEach.call(folds, function (fold) {
    var section = fold.closest("section[id]");
    var target = section && location.hash === "#" + section.id;
    var stored = read(key(fold));
    if (target || stored === "1") { fold.open = true; }
    else if (stored === "0" && !fold.hasAttribute("data-fold-keep")) { fold.open = false; }
    fold.addEventListener("toggle", function () { write(key(fold), fold.open ? "1" : "0"); });
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-fold-all]"), function (bar) {
    bar.hidden = false;
    bar.addEventListener("click", function (event) {
      var button = event.target.closest("[data-fold-set]");
      if (!button) { return; }
      var open = button.getAttribute("data-fold-set") === "open";
      Array.prototype.forEach.call(folds, function (fold) { fold.open = open; });
    });
  });
})();
