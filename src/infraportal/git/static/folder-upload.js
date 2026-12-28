// Git: Ordner hochladen (seit 3.56.0). Sammelt die Dateien eines gewählten oder hineingezogenen
// Ordners samt Unterordnern und schickt sie mit ihrem Pfad als Dateinamen an /upload (tree=1).
// Ohne dieses Skript bleibt der Abschnitt verborgen: Ein Browser schickt sonst nur die Namen,
// und die Unterordner gingen verloren.
(function () {
  "use strict";
  var section = document.getElementById("folder-upload");
  if (!section || !window.fetch || !window.FormData) {
    return;
  }
  var form = section.querySelector("form");
  var input = form.querySelector("input[type=file]");
  var drop = form.querySelector("[data-folder-drop]");
  var status = form.querySelector("[data-folder-status]");
  var button = form.querySelector("button[type=submit]");
  var skippedField = form.querySelector("input[name=git_skipped]");
  var maxFiles = Number(section.getAttribute("data-max-files"));
  var maxBytes = Number(section.getAttribute("data-max-bytes"));
  var chosen = [];
  var skipped = 0;
  section.hidden = false;

  function isGit(path) {
    return path.split("/").some(function (part) {
      return part.toLowerCase() === ".git";
    });
  }

  function megabytes(bytes) {
    return (bytes / (1024 * 1024)).toFixed(1).replace(".", ",") + " MiB";
  }

  function total() {
    return chosen.reduce(function (sum, item) {
      return sum + item.file.size;
    }, 0);
  }

  // extra: übersprungene Ordner .git beim Hineinziehen (ihr Inhalt wird gar nicht gelesen).
  function take(items, extra) {
    chosen = items.filter(function (item) {
      return !isGit(item.path);
    });
    skipped = items.length - chosen.length + (extra || 0);
    skippedField.value = String(skipped);
    var text = chosen.length + " Dateien, zusammen " + megabytes(total());
    if (skipped) {
      text += "; was in .git liegt, bleibt weg";
    }
    status.textContent = text + ".";
  }

  form.querySelector("[data-folder-pick]").addEventListener("click", function () {
    input.click();
  });

  input.addEventListener("change", function () {
    take(Array.prototype.map.call(input.files, function (file) {
      return { file: file, path: file.webkitRelativePath || file.name };
    }));
  });

  // Hineinziehen: Einträge rekursiv lesen. readEntries liefert nur einen Teil je Aufruf.
  function readAll(reader) {
    return new Promise(function (resolve, reject) {
      var entries = [];
      (function next() {
        reader.readEntries(function (part) {
          if (!part.length) {
            resolve(entries);
            return;
          }
          entries = entries.concat(Array.prototype.slice.call(part));
          next();
        }, reject);
      })();
    });
  }

  function walk(entry, prefix, found) {
    if (entry.isDirectory && entry.name.toLowerCase() === ".git") {
      found.git += 1;
      return Promise.resolve();
    }
    if (entry.isFile) {
      return new Promise(function (resolve, reject) {
        entry.file(function (file) {
          found.items.push({ file: file, path: prefix + file.name });
          resolve();
        }, reject);
      });
    }
    if (entry.isDirectory) {
      return readAll(entry.createReader()).then(function (children) {
        return Promise.all(children.map(function (child) {
          return walk(child, prefix + entry.name + "/", found);
        }));
      });
    }
    return Promise.resolve();
  }

  drop.addEventListener("dragover", function (event) {
    event.preventDefault();
    drop.classList.add("dragging");
  });
  drop.addEventListener("dragleave", function () {
    drop.classList.remove("dragging");
  });
  drop.addEventListener("drop", function (event) {
    event.preventDefault();
    drop.classList.remove("dragging");
    var items = event.dataTransfer && event.dataTransfer.items;
    if (!items || !items.length || !items[0].webkitGetAsEntry) {
      status.textContent = "Dieser Browser liest keine hineingezogenen Ordner; bitte wählen.";
      return;
    }
    var entries = Array.prototype.map.call(items, function (item) {
      return item.webkitGetAsEntry();
    }).filter(Boolean);
    var found = { items: [], git: 0 };
    status.textContent = "Ordner wird gelesen …";
    Promise.all(entries.map(function (entry) {
      return walk(entry, "", found);
    })).then(function () {
      input.value = "";
      take(found.items, found.git);
    }, function () {
      status.textContent = "Der Ordner ließ sich nicht lesen.";
    });
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (!chosen.length) {
      status.textContent = "Bitte zuerst einen Ordner wählen oder hierher ziehen.";
      return;
    }
    if (chosen.length > maxFiles) {
      status.textContent = "Zu viele Dateien: " + chosen.length + ", höchstens " + maxFiles + ".";
      return;
    }
    if (total() > maxBytes) {
      status.textContent = "Zu groß: " + megabytes(total()) + ", höchstens " + megabytes(maxBytes) + ".";
      return;
    }
    var data = new FormData(form);
    chosen.forEach(function (item) {
      data.append("files", item.file, item.path);
    });
    button.disabled = true;
    status.textContent = "Wird hochgeladen …";
    fetch(form.action, { method: "POST", body: data, credentials: "same-origin" }).then(
      function (answer) {
        if (answer.ok) {
          window.location.assign(answer.url);
          return;
        }
        button.disabled = false;
        status.textContent = answer.status === 413
          ? "Nicht gespeichert: zusammen zu groß."
          : "Nicht gespeichert (HTTP " + answer.status + ").";
      },
      function () {
        button.disabled = false;
        status.textContent = "Nicht gespeichert: Das Portal ist nicht erreichbar.";
      }
    );
  });
})();
