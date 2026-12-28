// Startseite (seit 4.10.0, Konto → Darstellung): zwei kleine Verbesserungen, je nach Stil der
// Kacheln (data-home-style am <main>). Alles Sichtbare steht in style.css; dieses Skript
// schreibt nur Maße in CSS-Variablen an den Kacheln. Die Startseite bindet es nur in den Stilen
// B und D ein, und sie bleibt ohne es vollständig bedienbar.
//
// B „Lichtschein“: Der Schein einer Kachel folgt dem Zeiger (--mx, --my). Ohne dieses Skript,
// bei „Bewegung: Aus“ im Konto (data-motion="off") und wenn das System weniger Bewegung
// verlangt, bleiben die Variablen leer: Die Kachel unter dem Zeiger oder mit Fokus leuchtet
// dann fest von oben.
//
// D „Kompakt“: Die Beschreibung steht in der freigehaltenen Zeile unter ihrer Kachel statt am
// Anfang der Reihe (--dx, Abstand der Kachel vom linken Rand der Liste). Reicht der Platz
// rechts nicht, rückt sie nach links (style.css).
(function () {
  "use strict";
  var root = document.documentElement;
  var home = document.querySelector("main[data-home-style]");
  if (!home) { return; }
  var style = home.getAttribute("data-home-style");
  var each = function (list, action) { Array.prototype.forEach.call(list, action); };

  if (style === "D") {
    var place = function () {
      each(home.querySelectorAll(".tile"), function (tile) {
        tile.style.setProperty("--dx", tile.offsetLeft + "px");
      });
    };
    place();
    window.addEventListener("resize", place);
    return;
  }
  if (style !== "B" || !window.matchMedia) { return; }

  var still = window.matchMedia("(prefers-reduced-motion: reduce)");
  var frame = 0;
  var last = null;

  function moving() {
    return !still.matches && root.getAttribute("data-motion") !== "off";
  }

  function paint() {
    frame = 0;
    if (!last) { return; }
    last.list.classList.add("glow-live");
    each(last.list.querySelectorAll(".tile"), function (tile) {
      var box = tile.getBoundingClientRect();
      tile.style.setProperty("--mx", (last.x - box.left) + "px");
      tile.style.setProperty("--my", (last.y - box.top) + "px");
    });
  }

  each(home.querySelectorAll(".tiles"), function (list) {
    list.addEventListener("pointermove", function (event) {
      // Nur Maus und Stift: Ein Finger hinterlässt keinen Zeiger, dem etwas folgen könnte.
      if (event.pointerType === "touch" || !moving()) { return; }
      last = { list: list, x: event.clientX, y: event.clientY };
      if (!frame) { frame = window.requestAnimationFrame(paint); }
    });
    list.addEventListener("pointerleave", function () {
      last = null;
      list.classList.remove("glow-live");
      each(list.querySelectorAll(".tile"), function (tile) {
        tile.style.removeProperty("--mx");
        tile.style.removeProperty("--my");
      });
    });
  });
})();
