// Sperrender Hinweis: Aus einem Hinweis oben auf der Seite (templates/_gate.html) wird ein
// Pop-up über der abgedunkelten Seite, das sich nicht schließen lässt. Hinaus führen nur die
// Links darin. Genutzt von Aufgaben (kein Benachrichtigungsziel) und Tickets (kein eigenes
// Zugriffstoken). Der <dialog> entsteht erst hier; showModal() macht den Rest der Seite
// unbedienbar und hält die Tabulatortaste im Pop-up. Ohne dieses Skript oder ohne <dialog>
// im Browser bleibt der Hinweis stehen.
(function () {
  "use strict";

  var notice = document.querySelector("[data-target-gate]");
  if (!notice || typeof HTMLDialogElement !== "function") {
    return;
  }
  var gate = document.createElement("dialog");
  if (typeof gate.showModal !== "function") {
    return;
  }
  gate.className = "target-gate-dialog";
  // Kennungen kommen vom Hinweis: Das Skript kennt keinen Text und keine Anwendung.
  gate.id = (notice.id || "gate") + "-dialog";
  ["aria-labelledby", "aria-describedby"].forEach(function (name) {
    if (notice.getAttribute(name)) {
      gate.setAttribute(name, notice.getAttribute(name));
    }
  });
  while (notice.firstChild) {
    gate.appendChild(notice.firstChild);
  }
  document.body.appendChild(gate);
  notice.parentNode.removeChild(notice);

  function open() {
    if (!gate.open) {
      gate.showModal();
    }
    var first = gate.querySelector("[data-target-gate-first]");
    if (first) {
      first.focus();
    }
  }

  // Esc schließt nicht ...
  gate.addEventListener("cancel", function (event) {
    event.preventDefault();
  });
  gate.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      event.preventDefault();
    }
  });
  // ... und schließt der Browser doch (zweites Esc in Folge), öffnet es sich wieder.
  gate.addEventListener("close", open);

  open();
})();
