// Dokumentation: Zeichnungen mit draw.io anlegen und ändern. draw.io läuft in einem Rahmen mit
// eigener Herkunft und tauscht nur Nachrichten aus; Laden und Speichern macht diese Seite.
// Gespeichert wird ein PNG, in dem die bearbeitbare Zeichnung steckt.
(function () {
  "use strict";

  var dialog = document.querySelector("[data-drawing]");
  var button = document.querySelector("[data-drawing-open]");
  if (!dialog || !button || !dialog.showModal || !window.fetch) { return; }
  var field = document.getElementById(dialog.getAttribute("data-field"));
  var form = field && field.form;
  if (!form || !form.elements.csrf_token) { return; }
  var status = dialog.querySelector("[data-drawing-status]");
  var note = document.querySelector("[data-image-status]");
  var saveButton = dialog.querySelector("[data-drawing-save]");
  var frame = null, job = null, changed = false;
  var LINK = /!\[[^\]\n]*\]\(([^)\s]+\.drawio\.png)\)/gi;

  function say(text, bad) {
    [status, note].forEach(function (place) {
      if (!place) { return; }
      place.textContent = text;
      place.classList.toggle("field-error", Boolean(bad));
    });
  }

  function post(message) {
    // Die Herkunft des Rahmens ist leer; eine Zieladresse lässt sich dafür nicht nennen.
    if (frame) { frame.contentWindow.postMessage(JSON.stringify(message), "*"); }
  }

  function tell(name, detail) {
    var event = new CustomEvent(name, { detail: detail, cancelable: true });
    form.dispatchEvent(event);
    return event;
  }

  function close() {
    if (frame) { frame.remove(); }
    frame = null;
    job = null;
    changed = false;
    saveButton.disabled = true;
    if (dialog.open) { dialog.close(); }
  }

  // Die Zeichnung unter der Schreibmarke des Textfelds.
  function atCursor() {
    var hit, at = field.selectionStart;
    LINK.lastIndex = 0;
    while ((hit = LINK.exec(field.value))) {
      if (at >= hit.index && at <= hit.index + hit[0].length) { return hit[1]; }
    }
    return "";
  }

  function open(next) {
    job = next;
    changed = false;
    dialog.querySelector("[data-drawing-title]").textContent = next.title;
    say("Das Zeichenprogramm wird geladen …");
    frame = document.createElement("iframe");
    frame.title = "Zeichenprogramm draw.io";
    frame.setAttribute("sandbox", "allow-scripts allow-modals allow-downloads");
    frame.src = "/-/static/drawio/" + encodeURIComponent(dialog.getAttribute("data-drawio")) +
      "/index.html?embed=1&proto=json&spin=1&offline=1&stealth=1&lang=de&libraries=1&noSaveBtn=1&noExitBtn=1" +
      "&libs=general;flowchart;network2;rack;sap;active_directory;citrix2;azure2;mscae";
    dialog.querySelector("[data-drawing-frame]").appendChild(frame);
    dialog.showModal();
  }

  function edit(src) {
    say("Die Zeichnung wird geladen …");
    fetch(dialog.getAttribute("data-url") + "?src=" + encodeURIComponent(src), {
      credentials: "same-origin", headers: { "Accept": "application/json" }
    }).then(function (response) {
      return response.json().then(function (body) {
        if (!response.ok) { throw new Error(body.error || "Die Zeichnung lässt sich nicht öffnen."); }
        open({ src: src, digest: body.digest, image: body.image, title: body.title });
      });
    }).catch(function (error) { say(error.message, true); });
  }

  function create() {
    var name = window.prompt("Name der Zeichnung:", "Zeichnung");
    if (name === null) { return; }
    open({ src: "", name: name.trim() || "Zeichnung", title: name.trim() || "Zeichnung" });
  }

  function insert(markdown) {
    field.focus();
    var done = false;
    try { done = document.execCommand("insertText", false, markdown); } catch (e) { done = false; }
    if (!done) {
      field.setRangeText(markdown, field.selectionStart, field.selectionEnd, "end");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function request() {
    if (!frame || saveButton.disabled) { return; }
    saveButton.disabled = true;
    say("Die Zeichnung wird gespeichert …");
    // Doppelte Auflösung; die Seite zeigt das Bild in halber Größe, also scharf.
    post({ action: "export", format: "xmlpng", scale: 2, border: 10, background: "#ffffff", theme: "light" });
  }

  function cancel() {
    if (changed && !window.confirm("Die Änderungen an der Zeichnung verwerfen?")) { return; }
    close();
    say("");
  }

  function save(image) {
    var current = job;
    var raw = atob(image.slice(image.indexOf(",") + 1));
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) { bytes[i] = raw.charCodeAt(i); }
    var data = new FormData();
    data.append("csrf_token", form.elements.csrf_token.value);
    data.append("name", current.name || "");
    data.append("src", current.src);
    data.append("digest", current.digest || "");
    data.append("file", new Blob([bytes], { type: "image/png" }), "zeichnung.png");
    fetch(dialog.getAttribute("data-url"), {
      method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" }
    }).then(function (response) {
      var type = response.headers.get("content-type") || "";
      if (type.indexOf("application/json") !== 0) {
        throw new Error(response.status === 403 ? "Die Sitzung ist abgelaufen."
          : "Das Speichern ist gescheitert (HTTP " + response.status + ").");
      }
      return response.json().then(function (body) {
        if (!response.ok) { throw new Error(body.error || "Das Speichern ist gescheitert."); }
        close();
        body.old = current.src;
        if (!tell("drawing-saved", body).defaultPrevented && body["new"]) {
          if (body.old) {
            field.value = field.value.split("](" + body.old + ")").join("](" + body.src + ")");
          } else {
            insert(body.markdown);
          }
        }
        say("Zeichnung gespeichert: " + body.path);
      });
    }).catch(function (error) {
      // Das Fenster bleibt offen, damit nichts verloren geht.
      saveButton.disabled = false;
      say(error.message + " Die Zeichnung ist noch offen.", true);
    });
  }

  window.addEventListener("message", function (event) {
    if (!frame || event.source !== frame.contentWindow || typeof event.data !== "string") { return; }
    var message;
    try { message = JSON.parse(event.data); } catch (e) { return; }
    if (message.event === "init") {
      var load = { action: "load", autosave: 1, title: job.title };
      if (job.image) { load.xmlpng = job.image; } else { load.xml = ""; }
      post(load);
      saveButton.disabled = false;
      say("");
    } else if (message.event === "autosave") {
      changed = true;
    } else if (message.event === "save") {
      request();   // Strg+S im Zeichenprogramm
    } else if (message.event === "export" && typeof message.data === "string" &&
               message.data.indexOf("data:image/png;base64,") === 0) {
      save(message.data);
    }
  });
  dialog.addEventListener("cancel", function (event) { event.preventDefault(); cancel(); });
  dialog.querySelector("[data-drawing-cancel]").addEventListener("click", cancel);
  saveButton.addEventListener("click", request);
  button.addEventListener("click", function () {
    var asked = { src: null };
    tell("drawing-context", asked);
    var src = asked.src === null ? atCursor() : asked.src;
    if (src) { edit(src); } else { create(); }
  });
  form.addEventListener("drawing-open", function (event) { edit(event.detail.src); });
  button.hidden = false;
})();
