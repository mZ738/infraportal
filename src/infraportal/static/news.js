// Neuigkeiten: Der runde Knopf links in der Leiste öffnet eine Leiste von links (ein <dialog>,
// den dieses Skript anlegt) mit den neuesten Beiträgen. Der Inhalt kommt als HTML-Fragment per POST mit
// CSRF-Token von /news/panel (web/news.py); derselbe Aufruf merkt, dass die Beiträge gesehen
// sind. Esc und ein Klick neben die Leiste schließen sie, der Fokus kehrt zum Knopf zurück.
// Ohne dieses Skript, ohne <dialog> im Browser oder bei einem Fehler bleibt der Knopf ein Link
// auf die Seite /news.
(function () {
  "use strict";

  var link = document.querySelector("a.portal-news[data-news-panel]");
  if (!link || !window.fetch || typeof HTMLDialogElement !== "function") {
    return;
  }
  // Erst hier angelegt: Ohne Skript gäbe es für das Element keine Verwendung.
  var drawer = document.createElement("dialog");
  drawer.className = "news-drawer";
  drawer.id = "news-drawer";
  drawer.setAttribute("aria-label", "Neuigkeiten");
  document.body.appendChild(drawer);
  // Mit Skript öffnet der Link einen Dialog, ohne Skript führt er auf die Seite /news.
  link.setAttribute("aria-haspopup", "dialog");
  var loaded = false;
  var busy = false;

  function leave() {
    window.location.assign(link.href);
  }

  // Nach dem Öffnen ist nichts mehr neu: Plakette weg, Knopf zurückhaltend.
  function seen() {
    var count = link.querySelector(".news-count");
    if (count) {
      count.parentNode.removeChild(count);
    }
    link.classList.remove("has-new");
    link.setAttribute("aria-label", "Neuigkeiten: keine neuen Beiträge");
  }

  function show() {
    drawer.showModal();
    var close = drawer.querySelector("[data-news-close]");
    if (close) {
      close.focus();
    }
  }

  link.addEventListener("click", function (event) {
    // Neuer Tab, neues Fenster und dergleichen bleiben beim Link.
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    if (loaded) {
      show();
      return;
    }
    if (busy) {
      return;
    }
    busy = true;
    link.setAttribute("aria-busy", "true");
    fetch(link.dataset.newsPanel, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "csrf_token=" + encodeURIComponent(link.dataset.newsCsrf || ""),
    })
      .then(function (response) {
        // Abgelaufene Sitzung leitet zur Anmeldung um: dann dem Link folgen.
        if (!response.ok || response.redirected) {
          throw new Error("news");
        }
        return response.text();
      })
      .then(function (html) {
        // Das Fragment kommt vom Portal selbst; aller Text darin ist dort maskiert.
        drawer.innerHTML = html;
        loaded = true;
        seen();
        show();
      })
      .catch(leave)
      .then(function () {
        busy = false;
        link.removeAttribute("aria-busy");
      });
  });

  drawer.addEventListener("click", function (event) {
    // Die Leiste füllt den Dialog nicht ganz: Ein Klick auf den Dialog selbst traf daneben.
    if (event.target === drawer || event.target.closest("[data-news-close]")) {
      drawer.close();
    }
  });
  drawer.addEventListener("close", function () {
    link.focus();
  });
})();
