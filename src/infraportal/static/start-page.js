// Konto, Abschnitt "Standardseite" (seit 4.7.0): Das Feld "Unterseite" zeigt nur die Unterseiten
// der Anwendung, die im Feld "Anwendung" gewählt ist. Mit "Startseite" oder einer Anwendung
// ohne Unterseiten ist es gesperrt und wird nicht gesendet. Ohne JavaScript stehen dort alle
// Unterseiten, nach Anwendung gruppiert; der Server prüft in beiden Fällen, dass Anwendung und
// Unterseite zusammengehören.
(function () {
  "use strict";

  var app = document.querySelector("select[data-start-app]");
  var sub = document.querySelector("select[data-start-sub]");
  if (!app || !sub) {
    return;
  }

  // Die Unterseiten je Anwendung, einmal aus den Gruppen der Vorlage gelesen.
  var pages = {};
  sub.querySelectorAll("optgroup[data-app]").forEach(function (group) {
    pages[group.dataset.app] = Array.prototype.map.call(group.children, function (option) {
      return { value: option.value, title: option.textContent };
    });
  });

  // Baut nur das zweite Feld neu; das erste bleibt unberührt, der Fokus bleibt, wo er ist.
  function show(keep) {
    var own = pages[app.value] || [];
    while (sub.children.length > 1) {
      sub.removeChild(sub.lastElementChild);
    }
    var chosen = "";
    own.forEach(function (page) {
      var option = document.createElement("option");
      option.value = page.value;
      option.textContent = page.title;
      sub.appendChild(option);
      if (page.value === keep) {
        chosen = keep;
      }
    });
    sub.value = chosen;
    sub.disabled = own.length === 0;
  }

  app.addEventListener("change", function () {
    show("");
  });
  // Auch wenn der Browser die Seite aus dem Verlauf zurückholt und die Felder selbst füllt.
  window.addEventListener("pageshow", function () {
    show(sub.value);
  });
  show(sub.value);
})();
