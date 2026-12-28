// Optional: Auswahl ohne Knopf und Prüfung der Benutzer beim Tippen. Ohne JavaScript geht alles
// über die Knöpfe; der Server prüft beim Senden ohnehin selbst.
(function () {
  "use strict";
  const selection = document.getElementById("selection");
  if (selection) {
    const selects = selection.querySelectorAll("select[data-autosubmit]");
    // Neu laden erst bei bestätigter Auswahl (seit 1.24.0): Maus oder Touch, Enter oder Verlassen
    // der Liste mit Tab. Blättern mit den Pfeiltasten lädt nicht mehr bei jedem Schritt neu.
    const KEYS = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End",
      "PageUp", "PageDown"];
    selects.forEach(function (select, index) {
      let initial = select.value;
      let byKeyboard = false;
      function apply() {
        if (select.value === initial) { return; }
        initial = select.value;
        // Untergeordnete Auswahl verwerfen, sonst passt sie nicht mehr.
        for (let i = index + 1; i < selects.length; i++) { selects[i].disabled = true; }
        selection.submit();
      }
      select.addEventListener("keydown", function (event) {
        if (event.key === "Enter") { event.preventDefault(); apply(); return; }
        if (KEYS.indexOf(event.key) >= 0 || event.key.length === 1) { byKeyboard = true; }
      });
      select.addEventListener("pointerdown", function () { byKeyboard = false; });
      select.addEventListener("change", function () { if (!byKeyboard) { apply(); } });
      select.addEventListener("blur", function () { byKeyboard = false; apply(); });
    });
    const button = document.getElementById("selection-submit");
    if (button) { button.hidden = true; }
  }

  const form = document.getElementById("order");
  if (!form) { return; }
  const area = form.querySelector("textarea[name=users]");
  const list = document.getElementById("check-list");
  let timer = null;
  let running = null;

  function currentAction() {
    const checked = form.querySelector("input[name=action]:checked");
    return checked ? checked.value : "ADD";
  }

  function show(results) {
    list.textContent = "";
    let bad = false;
    const action = currentAction();
    results.forEach(function (result) {
      const li = document.createElement("li");
      if (result.status === "found") {
        li.textContent = result.term + " → " + result.user;
        // member ist null, wenn die Mitglieder nicht abrufbar waren.
        if (result.member === true && action === "ADD") {
          li.textContent += " – schon Mitglied, keine Änderung";
          li.className = "nochange";
        } else if (result.nested && action === "REMOVE") {
          li.textContent += " – nur über " + result.nested + " Mitglied, hier nicht entfernbar";
          li.className = "nested";
        } else if (result.member === false && action === "REMOVE") {
          li.textContent += " – kein Mitglied, keine Änderung";
          li.className = "nochange";
        }
      } else if (result.status === "ambiguous") {
        bad = true;
        li.textContent = result.term + " → mehrdeutig: " + result.candidates.join(", ");
      } else {
        bad = true;
        li.textContent = result.term + " → nicht gefunden";
      }
      list.appendChild(li);
    });
    area.classList.toggle("valid", results.length > 0 && !bad);
    area.classList.toggle("invalid", bad);
  }

  // Nach einem Fehler gilt kein früheres Ergebnis mehr (seit 1.44.0).
  function clearCheck(text) {
    last = [];
    list.textContent = text;
    area.classList.remove("valid", "invalid");
  }

  function check() {
    const data = new FormData();
    data.append("csrf_token", form.querySelector("input[name=csrf_token]").value);
    ["tenant", "application", "group"].forEach(function (name) {
      data.append(name, form.querySelector("input[name=" + name + "]").value);
    });
    data.append("users", area.value);
    if (running) { running.abort(); }
    running = new AbortController();
    // getAttribute: form.action wäre hier das Feld namens "action" (Hinzufügen/Entfernen).
    fetch(form.getAttribute("action").replace(/\/send$/, "/resolve"), { method: "POST", body: data, signal: running.signal, credentials: "same-origin" })
      .then(function (response) {
        // Abgelaufene Anmeldung liefert eine HTML-Weiterleitung statt JSON.
        const type = response.headers.get("content-type") || "";
        if (response.redirected || type.indexOf("application/json") !== 0) {
          throw new Error("unavailable");
        }
        return response.json();
      })
      .then(function (body) {
        if (body.error) { clearCheck(body.error); return; }
        last = body.results || [];
        show(last);
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") { return; }
        clearCheck("Prüfung beim Tippen nicht möglich. Der Server prüft beim Senden.");
      });
  }

  let last = [];
  area.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(check, 600);
  });
  // Hinzufügen ↔ Entfernen ändert nur die Bewertung, nicht die Auflösung: ohne neue Abfrage.
  form.querySelectorAll("input[name=action]").forEach(function (radio) {
    radio.addEventListener("change", function () { show(last); });
  });
})();
