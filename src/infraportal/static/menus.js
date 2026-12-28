// Aufklappmenüs der Leiste oben (seit 3.16.0) und jedes <details data-menu> einer Seite (seit
// 3.30.0, Zeitraum der Berichte): schließen bei Klick daneben und mit Esc. Ohne
// dieses Skript klappen sie trotzdem auf und zu (<details>), nur nicht von selbst wieder zu.
(function () {
  "use strict";
  var selector = ".portalbar details, details[data-menu]";
  function open() {
    return Array.prototype.filter.call(document.querySelectorAll(selector), function (menu) {
      return menu.hasAttribute("open");
    });
  }
  document.addEventListener("click", function (event) {
    open().forEach(function (menu) {
      if (!menu.contains(event.target)) { menu.removeAttribute("open"); }
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") { return; }
    open().forEach(function (menu) {
      var inside = menu.contains(document.activeElement);
      menu.removeAttribute("open");
      if (inside) { menu.querySelector("summary").focus(); }
    });
  });
})();
