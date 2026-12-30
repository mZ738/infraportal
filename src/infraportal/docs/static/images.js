// Dokumentation: Bilder in den Text einfügen (seit 3.53.0). Der Knopf „Bild“ öffnet die
// Ablage: Ordner wählen (Vorgabe: Unterordner „Bilder“ neben dem Dokument), Datei hochladen.
// Ein Bild aus der Zwischenablage (Strg+V) und eine ins Textfeld gezogene Bilddatei laden
// ebenfalls hoch. Eingefügt wird an der Schreibmarke normales Markdown, z. B.
// ![Plan](Bilder/Plan.png). Ohne Skript schreibt man den Verweis von Hand.
(function () {
  "use strict";

  var panel = document.querySelector("[data-image-panel]");
  var toggle = document.querySelector("[data-image-toggle]");
  if (!panel || !toggle || !window.fetch || !window.FormData) { return; }
  var field = document.getElementById(panel.getAttribute("data-field"));
  var form = field && field.form;
  if (!form || !form.elements.csrf_token) { return; }
  var select = panel.querySelector("select");
  var input = panel.querySelector("input[type=file]");
  var send = panel.querySelector("[data-image-upload]");
  var status = document.querySelector("[data-image-status]");
  var max = parseInt(panel.getAttribute("data-max"), 10) || 0;
  var TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
  var folders = null;   // Promise der Ordnerliste, einmal je Seite (nach dem Anlegen neu)

  function say(text, bad) {
    if (!status) { return; }
    status.textContent = text;
    status.classList.toggle("field-error", Boolean(bad));
  }

  function loadFolders() {
    if (folders) { return folders; }
    folders = fetch(panel.getAttribute("data-folders"), {
      credentials: "same-origin", headers: { "Accept": "application/json" }
    }).then(function (response) {
      if (!response.ok) { throw new Error("unavailable"); }
      return response.json();
    }).then(function (body) {
      var keep = select.value;
      select.textContent = "";
      body.folders.forEach(function (item) {
        var option = document.createElement("option");
        option.value = item.path;
        option.textContent = item.label + (item["new"] ? " (wird angelegt)" : "");
        select.appendChild(option);
      });
      select.value = keep || body["default"];
      if (!select.value) { select.value = body["default"]; }
    }).catch(function () {
      folders = null;   // Die Vorgabe des Servers gilt weiter: Wert leer heißt „Bilder“.
    });
    return folders;
  }

  // Text an der Schreibmarke einsetzen; insertText hält den Schritt in Strg+Z.
  function insert(text, at) {
    // Im formatierten Editor setzt wysiwyg.js das Bild ein.
    var found = /^!\[([^\]]*)\]\((.*)\)$/.exec(text);
    var event = new CustomEvent("image-insert", {
      cancelable: true, detail: found ? { alt: found[1], src: found[2] } : null
    });
    form.dispatchEvent(event);
    if (event.defaultPrevented) { return; }
    field.focus();
    var same = at && field.value === at.value;
    var start = same ? at.start : field.selectionStart;
    var end = same ? at.end : field.selectionEnd;
    field.setSelectionRange(start, end);
    var done = false;
    try { done = document.execCommand("insertText", false, text); } catch (e) { done = false; }
    if (!done) {
      field.setRangeText(text, start, end, "end");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function isImage(file) { return TYPES.indexOf(file.type) >= 0; }

  function uploadOne(file, at) {
    if (!isImage(file)) {
      return Promise.reject(new Error((file.name || "Die Datei") + " ist kein Bild (PNG, JPEG, GIF oder WebP)."));
    }
    if (max && file.size > max) {
      return Promise.reject(new Error((file.name || "Das Bild") + " ist größer als " + Math.round(max / 1048576) + " MiB."));
    }
    say("Lade " + (file.name || "das Bild") + " hoch …");
    var data = new FormData();
    data.append("csrf_token", form.elements.csrf_token.value);
    data.append("folder", select.value || "");
    data.append("file", file, file.name || "image.png");
    return fetch(panel.getAttribute("data-upload"), {
      method: "POST", body: data, credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (response) {
      var type = response.headers.get("content-type") || "";
      if (type.indexOf("application/json") !== 0) {
        throw new Error(response.status === 413 ? "Das Bild ist zu groß."
          : response.status === 403 ? "Die Sitzung ist abgelaufen. Bitte den Text sichern und die Seite neu laden."
          : "Das Hochladen ist gescheitert (HTTP " + response.status + ").");
      }
      return response.json().then(function (body) {
        if (!response.ok) { throw new Error(body.error || "Das Hochladen ist gescheitert."); }
        insert(body.markdown, at);
        say("Eingefügt: " + body.path);
        folders = null;   // Ein neuer Ordner „Bilder“ steht jetzt in der Liste.
      });
    });
  }

  function uploadAll(files, at) {
    var chain = loadFolders();
    files.forEach(function (file, index) {
      chain = chain.then(function () {
        // Mehrere Bilder: jedes in eine eigene Zeile, das erste an die gemerkte Stelle.
        return uploadOne(file, index === 0 ? at : null).then(function () {
          if (index < files.length - 1) { insert("\n", null); }
        });
      });
    });
    chain.catch(function (error) { say(error.message, true); });
  }

  function here() {
    return { start: field.selectionStart, end: field.selectionEnd, value: field.value };
  }

  field.addEventListener("paste", function (event) {
    var list = event.clipboardData && event.clipboardData.files;
    var files = list ? Array.prototype.filter.call(list, isImage) : [];
    if (!files.length) { return; }
    event.preventDefault();
    uploadAll(files, here());
  });
  field.addEventListener("dragover", function (event) {
    if (event.dataTransfer && Array.prototype.indexOf.call(event.dataTransfer.types, "Files") >= 0) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    }
  });
  field.addEventListener("drop", function (event) {
    var list = event.dataTransfer && event.dataTransfer.files;
    if (!list || !list.length) { return; }
    // Sonst öffnet der Browser die Datei anstelle der Seite.
    event.preventDefault();
    uploadAll(Array.prototype.slice.call(list), here());
  });
  // Formatierter Editor: dieselben Wege. Vor dem Editor selbst (capture), der eine Bilddatei
  // sonst übergeht oder den Browser sie öffnen lässt.
  var rich = document.querySelector("[data-wysiwyg]");
  if (rich) {
    rich.addEventListener("paste", function (event) {
      var data = event.clipboardData;
      var files = data ? Array.prototype.filter.call(data.files, isImage) : [];
      // Aus Word und Excel kommt neben dem Text auch ein Bild davon: Dann zählt der Text.
      if (!files.length || data.getData("text/plain")) { return; }
      event.preventDefault();
      event.stopPropagation();
      uploadAll(files, null);
    }, true);
    rich.addEventListener("drop", function (event) {
      var list = event.dataTransfer && event.dataTransfer.files;
      if (!list || !list.length) { return; }
      event.preventDefault();
      event.stopPropagation();
      form.dispatchEvent(new CustomEvent("image-place", { detail: { left: event.clientX, top: event.clientY } }));
      uploadAll(Array.prototype.slice.call(list), null);
    }, true);
  }
  toggle.addEventListener("click", function () {
    var open = panel.hidden;
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open) {
      loadFolders();
      select.focus();
    }
  });
  send.addEventListener("click", function () {
    var files = Array.prototype.slice.call(input.files || []);
    if (!files.length) { say("Bitte zuerst eine Bilddatei wählen.", true); return; }
    uploadAll(files, null);
    input.value = "";
  });
  toggle.hidden = false;
})();
