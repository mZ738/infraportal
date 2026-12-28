// Formular "Server anlegen": sagt schon beim Tippen, wenn es den Namen gibt (seit 3.70.0),
// auch wenn die Übersicht des Firewall-Managements den Eintrag ausblendet. Ohne JavaScript
// meldet es das Speichern mit Link zum vorhandenen Eintrag.
(function () {
  "use strict";

  var input = document.querySelector("[data-name-check]");
  var out = document.querySelector("[data-name-exists]");
  if (!input || !out) {
    return;
  }
  var timer = null;
  var asked = null;

  function show(found) {
    out.textContent = "";
    if (!found || !found.name || !found.url) {
      out.hidden = true;
      return;
    }
    var link = document.createElement("a");
    link.href = found.url;
    link.textContent = found.name;
    out.append("Gibt es schon: ", link, " – öffnen statt neu anlegen.");
    out.hidden = false;
  }

  function check() {
    var name = input.value.trim();
    if (name === asked) {
      return;
    }
    asked = name;
    if (name.length < 2) {
      show(null);
      return;
    }
    fetch(input.dataset.nameCheck + "?name=" + encodeURIComponent(name), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (answer) {
        return answer.ok ? answer.json() : null;
      })
      .then(function (found) {
        if (input.value.trim() === name) {
          show(found);
        }
      })
      .catch(function () {
        // Netz weg oder Sitzung abgelaufen: kein Hinweis; das Speichern prüft ohnehin.
      });
  }

  input.addEventListener("input", function () {
    window.clearTimeout(timer);
    timer = window.setTimeout(check, 400);
  });
  input.addEventListener("change", check);
  check();
})();
