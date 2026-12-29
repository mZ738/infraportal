// Optional: Auswahl ohne Knopf, und die angelegte Aufgabe öffnet sich in einem neuen Tab.
// Ohne JavaScript geht alles über die Knöpfe; die neue Aufgabe steht dann als Link auf der Seite.
// Seit 4.6.0: Bilder aus der Zwischenablage (Strg+V), Vorschau und „Entfernen“; ohne JavaScript
// bleibt die Dateiauswahl.
(function () {
  "use strict";
  const selection = document.getElementById("selection");
  if (selection) {
    const selects = selection.querySelectorAll("select[data-autosubmit]");
    // Neu laden erst bei bestätigter Auswahl: Maus oder Touch, Enter oder Verlassen der Liste.
    // Blättern mit den Pfeiltasten lädt nicht bei jedem Schritt neu (wie in AD-Berechtigungen).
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

  const form = document.getElementById("task");
  if (!form || !window.fetch || !window.FormData) { return; }
  const message = document.getElementById("task-error");
  const button = form.querySelector("button[type=submit]:not(#template-use)");

  // Bilder: Die Liste führt das Skript, nicht die Dateiauswahl; so lassen sich einzelne Bilder
  // entfernen und Bilder aus der Zwischenablage dazunehmen. Die Vorschau ist eine data:-Adresse:
  // Die Content-Security-Policy erlaubt sie für Bilder, blob: nicht.
  const images = (function () {
    const input = document.getElementById("field-images");
    const list = document.getElementById("images-list");
    const status = document.getElementById("images-status");
    const paste = document.getElementById("images-paste");
    if (!input || !list || !status || !window.FileReader) { return null; }
    const TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
    const maxImages = Number(input.getAttribute("data-max-images"));
    const maxBytes = Number(input.getAttribute("data-max-bytes"));
    const maxTotal = Number(input.getAttribute("data-max-total"));
    const chosen = [];
    // Die Dateiauswahl zeigte neben der Liste dauerhaft „Keine Datei ausgewählt“: Ein eigener
    // Knopf öffnet sie, sie selbst ist nur noch für das Skript da.
    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = "button small";
    pick.textContent = "Bilder auswählen";
    pick.setAttribute("aria-describedby", input.getAttribute("aria-describedby") || "");
    pick.addEventListener("click", function () { input.click(); });
    const field = input.closest(".image-field");
    const label = input.closest("label");
    if (field && label) {
      label.insertAdjacentElement("afterend", pick);
      field.classList.add("scripted");
      input.tabIndex = -1;
    }

    function size(bytes) {
      if (bytes >= 1048576) {
        return (bytes / 1048576).toFixed(1).replace(".", ",").replace(",0", "") + " MiB";
      }
      return Math.max(1, Math.round(bytes / 1024)) + " KiB";
    }
    function total() {
      return chosen.reduce(function (sum, entry) { return sum + entry.file.size; }, 0);
    }
    function count() {
      if (!chosen.length) { return "Kein Bild gewählt."; }
      return (chosen.length === 1 ? "1 Bild" : chosen.length + " Bilder") + " gewählt (" +
        size(total()) + ").";
    }
    function remove(entry) {
      const index = chosen.indexOf(entry);
      if (index < 0) { return; }
      chosen.splice(index, 1);
      list.removeChild(entry.node);
      list.hidden = !chosen.length;
      status.textContent = "„" + entry.file.name + "“ entfernt. " + count();
      pick.focus();
    }
    function show(file) {
      const entry = { file: file, node: document.createElement("li") };
      const picture = document.createElement("img");
      picture.alt = "Vorschau von " + file.name;
      const reader = new FileReader();
      reader.addEventListener("load", function () { picture.src = reader.result; });
      reader.readAsDataURL(file);
      const name = document.createElement("span");
      name.className = "image-name";
      name.textContent = file.name + " (" + size(file.size) + ")";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button small";
      button.textContent = "Entfernen";
      button.setAttribute("aria-label", "Bild " + file.name + " entfernen");
      button.addEventListener("click", function () { remove(entry); });
      entry.node.appendChild(picture);
      entry.node.appendChild(name);
      entry.node.appendChild(button);
      list.appendChild(entry.node);
      chosen.push(entry);
    }
    function add(files) {
      const refused = [];
      Array.prototype.forEach.call(files, function (file) {
        if (TYPES.indexOf(file.type) < 0) {
          refused.push("„" + file.name + "“ ist kein Bild im Format PNG, JPEG, GIF oder WebP.");
        } else if (file.size > maxBytes) {
          refused.push("„" + file.name + "“ ist größer als " + size(maxBytes) + ".");
        } else if (chosen.length >= maxImages) {
          refused.push("„" + file.name + "“ ist eines zu viel: höchstens " + maxImages +
            " Bilder.");
        } else if (total() + file.size > maxTotal) {
          refused.push("Mit „" + file.name + "“ wären die Bilder zusammen größer als " +
            size(maxTotal) + ".");
        } else {
          show(file);
        }
      });
      list.hidden = !chosen.length;
      status.textContent = (refused.length ? "Nicht übernommen: " + refused.join(" ") + " " : "") +
        count();
    }

    input.addEventListener("change", function () {
      add(input.files);
      // Die Auswahl leeren: Dieselbe Datei lässt sich so nach dem Entfernen wieder wählen.
      input.value = "";
    });
    document.addEventListener("paste", function (event) {
      const files = event.clipboardData ? event.clipboardData.files : null;
      if (!files || !files.length) { return; }
      const pictures = Array.prototype.filter.call(files, function (file) {
        return file.type.indexOf("image/") === 0;
      });
      if (!pictures.length) { return; }
      // Sonst landete im Textfeld der Dateiname oder nichts.
      event.preventDefault();
      add(pictures);
    });
    if (paste) { paste.hidden = false; }

    return {
      fill: function (data) {
        data.delete("images");
        chosen.forEach(function (entry) { data.append("images", entry.file, entry.file.name); });
      }
    };
  })();

  function fail(text, field) {
    message.textContent = text;
    message.hidden = false;
    button.disabled = false;
    const target = field ? form.querySelector("[name=" + field + "]") : null;
    (target || message).focus();
  }

  // Formularvorlage: Das Portal rechnet aus, welche leeren Felder sie füllt; die Seite bleibt
  // stehen, samt Bildern. Als „button“ löst der Knopf nicht mehr aus, wenn jemand Enter drückt.
  const use = document.getElementById("template-use");
  if (use) {
    const status = document.getElementById("template-status");
    use.type = "button";
    use.addEventListener("click", function () {
      const data = new FormData(form);
      data.delete("images");
      use.disabled = true;
      fetch(use.getAttribute("formaction"), {
        method: "POST",
        body: data,
        credentials: "same-origin",
        headers: { "X-Portal-Fetch": "1" }
      })
        .then(function (response) {
          const type = response.headers.get("content-type") || "";
          if (!response.ok || type.indexOf("application/json") !== 0) {
            throw new Error("unavailable");
          }
          return response.json();
        })
        .then(function (body) {
          ["title", "description", "due"].forEach(function (name) {
            const target = form.querySelector("[name=" + name + "]");
            if (target && !target.value.trim()) { target.value = body[name]; }
          });
          form.querySelectorAll("[name=tenants]").forEach(function (box) {
            if (body.tenants.indexOf(box.value) >= 0) { box.checked = true; }
          });
          status.textContent = body.message;
        })
        .catch(function () {
          status.textContent = "Die Vorlage ließ sich nicht laden. Bitte die Seite neu laden.";
        })
        .then(function () { use.disabled = false; });
    });
  }

  form.addEventListener("submit", function (event) {
    if (!form.checkValidity()) { return; }
    event.preventDefault();
    message.hidden = true;
    button.disabled = true;
    // Der Tab muss jetzt entstehen, im Klick: Nach der Antwort des Servers gälte er dem Browser
    // als Pop-up. Blockt der Browser ihn trotzdem, bleibt der Link auf der Seite danach.
    const tab = window.open("about:blank", "_blank");
    function closeTab() { if (tab && !tab.closed) { tab.close(); } }
    const data = new FormData(form);
    if (images) { images.fill(data); }
    fetch(form.getAttribute("action"), {
      method: "POST",
      body: data,
      credentials: "same-origin",
      headers: { "X-Portal-Fetch": "1" }
    })
      .then(function (response) {
        // Abgelaufene Anmeldung liefert eine HTML-Weiterleitung statt JSON.
        const type = response.headers.get("content-type") || "";
        if (response.redirected || type.indexOf("application/json") !== 0) {
          throw new Error("unavailable");
        }
        return response.json();
      })
      .then(function (body) {
        if (!body.url || !body.next) {
          closeTab();
          fail(body.error || "Die Aufgabe ließ sich nicht anlegen.", body.field);
          return;
        }
        if (tab && !tab.closed) {
          // Die Seite von Azure DevOps soll dieses Fenster nicht steuern können.
          try { tab.opener = null; } catch (ignore) { /* dann eben mit opener */ }
          tab.location.replace(body.url);
        }
        window.location.assign(body.next);
      })
      .catch(function () {
        closeTab();
        fail("Keine Antwort vom Portal. Ob die Aufgabe entstanden ist, zeigt die Seite „Angelegt“.");
      });
  });
})();
