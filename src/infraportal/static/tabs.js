// Reiter einer Seite (seit 3.67.0, zuerst die Server-Akte): <nav data-tabs> mit Sprungmarken
// auf Bereiche (data-tab-panel). Ohne dieses Skript stehen alle Bereiche untereinander und die
// Links springen dorthin; deshalb trägt das HTML keine Reiter-Rollen. Erst dieses Skript macht
// daraus Reiter nach WAI-ARIA: role="tablist" mit dem Namen der Zeile, role="tab" mit
// aria-controls und aria-selected, role="tabpanel" mit aria-labelledby und tabindex="0". Dann ist
// nur ein Bereich sichtbar; die Adresse (#betrieb) wählt ihn, und zeigt sie auf etwas innerhalb
// eines Bereichs (#services), öffnet sich dessen Reiter. Tastatur: Pfeil links/rechts, Pos1,
// Ende wechseln den Reiter, Eingabe- und Leertaste wählen ihn.
// Gemeinsamer Baustein aller Seiten (templates/_tabs.html): Ohne Fragment ist der Reiter offen,
// den die Seite mit data-tab-selected liefert (etwa der mit dem Formularfehler). Liegt das
// Ziel in einem zugeklappten <details> oder ist es selbst eins, klappt es auf.
// Fokus: Führt ein Link der Seite in einen anderen Reiter (hashchange), bekommt das Ziel den
// Fokus; sonst verschwände das fokussierte Element mit seinem Bereich. Beim ersten Laden mit
// Fragment bleibt der Fokus, wo der Browser ihn setzt: Dann ist nichts verloren gegangen, und
// ein Sprung des Fokus träfe auch Seiten, die nach dem Speichern auf ihren Reiter zurückkommen.
// Rollen beim ersten Laden: Nennt die Adresse einen Reiter und liegt die Zeile unter dem
// Fensterrand, rollt die Seite sie an den oberen Rand. Ein Ziel innerhalb eines Bereichs springt
// wie bisher selbst an; ohne Fragment bleibt die Seite oben (etwa bei der Meldung nach dem
// Speichern).
// Die Zeile bricht nicht um, sie rollt seitlich (base.css). Wo es weitergeht, blendet der Rand
// aus (Klassen tabs-more-start und tabs-more-end am <nav>); der gewählte Reiter wird in den
// sichtbaren Teil der Zeile geholt, ohne die Seite zu rollen.
(function () {
  "use strict";
  var nav = document.querySelector("[data-tabs]");
  if (!nav) { return; }
  var list = nav.querySelector("ul");
  var tabs = Array.prototype.slice.call(nav.querySelectorAll("a[href^='#']"));
  var panels = tabs.map(function (tab) {
    return document.getElementById(tab.getAttribute("href").slice(1));
  });
  if (!list || !tabs.length || panels.indexOf(null) >= 0) { return; }
  var root = document.documentElement;
  var initial = 0;
  var current = 0;

  // Der Name gehört an die Reiterliste; das <nav> ist mit Skript keine Navigation mehr.
  list.setAttribute("role", "tablist");
  if (nav.getAttribute("aria-label")) {
    list.setAttribute("aria-label", nav.getAttribute("aria-label"));
    nav.removeAttribute("aria-label");
  }
  nav.setAttribute("role", "presentation");
  tabs.forEach(function (tab, position) {
    var panel = panels[position];
    if (tab.hasAttribute("data-tab-selected")) { initial = position; }
    if (tab.parentElement !== list) { tab.parentElement.setAttribute("role", "presentation"); }
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", panel.id);
    panel.setAttribute("role", "tabpanel");
    if (tab.id) { panel.setAttribute("aria-labelledby", tab.id); }
    panel.tabIndex = 0;
  });
  root.classList.add("tabs-on");

  // Passt die Zeile nicht ins Fenster, rollt sie seitlich; der Rand zeigt, wo es weitergeht.
  function measure() {
    var rest = list.scrollWidth - list.clientWidth - list.scrollLeft;
    nav.classList.toggle("tabs-more-start", list.scrollLeft > 1);
    nav.classList.toggle("tabs-more-end", rest > 1);
  }

  // Holt einen Reiter in den sichtbaren Teil der Zeile, neben den ausgeblendeten Rand. Nur die
  // Zeile rollt: scrollIntoView würde auch die Seite verschieben.
  function reveal(tab) {
    var edge = 40;
    var box = list.getBoundingClientRect();
    var own = tab.getBoundingClientRect();
    if (own.left < box.left + edge) { list.scrollLeft -= box.left + edge - own.left; }
    else if (own.right > box.right - edge) { list.scrollLeft += own.right - (box.right - edge); }
    measure();
  }

  function show(index, focus) {
    current = index;
    tabs.forEach(function (tab, position) {
      var on = position === index;
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.tabIndex = on ? 0 : -1;
      panels[position].hidden = !on;
    });
    if (focus) { tabs[index].focus(); }
    reveal(tabs[index]);
  }

  // Die Reiterzeile an den oberen Fensterrand, wenn sie nicht ganz im Fenster steht. Ohne
  // behavior: Weich rollt die Seite nur, wo das Stylesheet es so will (prefers-reduced-motion).
  function bringRow() {
    var box = nav.getBoundingClientRect();
    if (box.bottom > window.innerHeight) { window.scrollTo(0, window.pageYOffset + box.top); }
  }

  function target() {
    var id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (error) { id = ""; }
    return id ? document.getElementById(id) : null;
  }

  // Fokus auf das Ziel, ohne die Seite ein zweites Mal zu rollen. Ein <details> gibt ihn an
  // seine Überschrift; was sonst keinen Fokus annimmt, bekommt ihn bis zum Verlassen.
  function focusOn(element) {
    var summary = element.tagName === "DETAILS" ? element.querySelector("summary") : null;
    var goal = summary && summary.parentElement === element ? summary : element;
    if (goal.tabIndex < 0 && !goal.hasAttribute("tabindex")) {
      goal.setAttribute("tabindex", "-1");
      goal.addEventListener("blur", function clear() {
        goal.removeEventListener("blur", clear);
        goal.removeAttribute("tabindex");
      });
    }
    goal.focus({ preventScroll: true });
  }

  // jumped: Die Adresse hat sich auf der Seite geändert (Link, Zurück), nicht beim Laden.
  function apply(jumped) {
    var element = target();
    var index = initial;
    if (element) {
      // Ein Ziel außerhalb aller Bereiche (etwa der Seitenanfang) lässt den Reiter stehen.
      index = current;
      panels.forEach(function (panel, position) {
        if (panel === element || panel.contains(element)) { index = position; }
      });
    }
    show(index, false);
    for (var node = element; node && node !== document.body; node = node.parentElement) {
      if (node.tagName === "DETAILS") { node.open = true; }
    }
    var inside = element && panels[index].contains(element);
    // Ziel innerhalb eines Bereichs: erst nach dem Einblenden lässt es sich anspringen.
    if (inside && element !== panels[index]) { element.scrollIntoView(); }
    if (!jumped) {
      // Erstes Laden mit der Kennung eines Reiters: Die Zeile muss im Fenster stehen.
      if (element && element === panels[index]) { bringRow(); }
      return;
    }
    if (inside) {
      focusOn(element);
      return;
    }
    // Kein Ziel in einem Bereich: Stand der Fokus in einem Bereich, der jetzt verborgen ist,
    // geht er ersatzweise an den gewählten Reiter.
    var lost = document.activeElement;
    if (lost && panels.some(function (panel) { return panel.hidden && panel.contains(lost); })) {
      tabs[index].focus();
    }
  }

  function choose(index) {
    show(index, true);
    if (history.replaceState) {
      history.replaceState(null, "", "#" + panels[index].id);
    }
  }

  tabs.forEach(function (tab, index) {
    tab.addEventListener("click", function (event) {
      event.preventDefault();
      choose(index);
    });
    tab.addEventListener("keydown", function (event) {
      var next = null;
      if (event.key === "ArrowRight") { next = (index + 1) % tabs.length; }
      else if (event.key === "ArrowLeft") { next = (index - 1 + tabs.length) % tabs.length; }
      else if (event.key === "Home") { next = 0; }
      else if (event.key === "End") { next = tabs.length - 1; }
      // Ein Link kennt nur die Eingabetaste; ein Reiter folgt auch der Leertaste.
      else if (event.key === " " || event.key === "Spacebar") { next = index; }
      if (next !== null) {
        event.preventDefault();
        choose(next);
      }
    });
  });
  window.addEventListener("hashchange", function () { apply(true); });
  window.addEventListener("resize", function () { reveal(tabs[current]); });
  list.addEventListener("scroll", measure, { passive: true });
  measure();
  apply(false);
})();
