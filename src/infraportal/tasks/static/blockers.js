// Aufgabe blockieren: Aufgaben, von denen die Blockade abhängt, suchen und mit Vorschau wählen
// (seit 3.70.0). Gesucht wird über /refs wie bei den #-Verweisen; ohne JavaScript bleibt das
// Feld mit den Nummern. Das Feld „blockers“ bekommt weiter die Nummern, nur unsichtbar.
(function () {
  "use strict";

  var field = document.querySelector("[data-blocker-picker]");
  if (!field) {
    return;
  }
  var known = document.querySelector("[data-blocker-known]");
  var self = field.dataset.self;
  var max = parseInt(field.dataset.max || "10", 10);
  var chosen = [];
  var titles = {};
  var timer = null;
  var active = -1;
  var hits = [];

  if (known) {
    Array.prototype.forEach.call(known.querySelectorAll("li[data-id]"), function (item) {
      titles[item.dataset.id] = { title: item.textContent, detail: item.dataset.detail || "" };
    });
  }
  (field.value.match(/\d+/g) || []).forEach(function (number) {
    if (chosen.indexOf(number) < 0) {
      chosen.push(number);
    }
  });

  var chips = document.createElement("ul");
  chips.className = "blocker-chips";
  chips.setAttribute("aria-label", "Gewählte Aufgaben");
  var search = document.createElement("input");
  search.type = "search";
  search.id = field.id;
  search.autocomplete = "off";
  search.placeholder = "Aufgabe suchen: Titel oder Nummer";
  search.setAttribute("role", "combobox");
  search.setAttribute("aria-autocomplete", "list");
  search.setAttribute("aria-expanded", "false");
  search.setAttribute("aria-controls", "blocker-results");
  if (field.getAttribute("aria-describedby")) {
    search.setAttribute("aria-describedby", field.getAttribute("aria-describedby"));
  }
  var list = document.createElement("ul");
  list.id = "blocker-results";
  list.className = "ref-list";
  list.setAttribute("role", "listbox");
  list.hidden = true;
  var status = document.createElement("p");
  status.className = "visually-hidden";
  status.setAttribute("role", "status");

  field.removeAttribute("id");
  field.type = "hidden";
  field.after(chips, search, list, status);

  function sync() {
    field.value = chosen.join(", ");
    chips.textContent = "";
    chosen.forEach(function (number) {
      var item = document.createElement("li");
      var text = document.createElement("span");
      var info = titles[number];
      text.textContent = "#" + number + (info ? " " + info.title : "");
      item.append(text);
      if (info && info.detail) {
        var detail = document.createElement("span");
        detail.className = "ref-detail";
        detail.textContent = info.detail;
        item.append(detail);
      }
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "button";
      remove.textContent = "×";
      remove.setAttribute("aria-label", "Aufgabe " + number + " entfernen");
      remove.addEventListener("click", function () {
        chosen = chosen.filter(function (other) {
          return other !== number;
        });
        sync();
        search.focus();
      });
      item.append(remove);
      chips.append(item);
    });
    search.disabled = chosen.length >= max;
    search.placeholder = search.disabled
      ? "Höchstens " + max + " Aufgaben"
      : "Aufgabe suchen: Titel oder Nummer";
  }

  function close() {
    list.hidden = true;
    list.textContent = "";
    search.setAttribute("aria-expanded", "false");
    search.removeAttribute("aria-activedescendant");
    active = -1;
    hits = [];
  }

  function add(number, info) {
    if (number === self || chosen.indexOf(number) >= 0 || chosen.length >= max) {
      return;
    }
    if (info) {
      titles[number] = info;
    }
    chosen.push(number);
    sync();
    search.value = "";
    close();
    status.textContent = "Aufgabe " + number + " gewählt.";
  }

  function mark(index) {
    var options = list.querySelectorAll("li[role=option]");
    Array.prototype.forEach.call(options, function (option, i) {
      option.classList.toggle("active", i === index);
      option.setAttribute("aria-selected", i === index ? "true" : "false");
    });
    active = index;
    if (options[index]) {
      search.setAttribute("aria-activedescendant", options[index].id);
      options[index].scrollIntoView({ block: "nearest" });
    }
  }

  function show(items) {
    list.textContent = "";
    hits = items.filter(function (hit) {
      return hit.number !== self && chosen.indexOf(hit.number) < 0;
    });
    hits.forEach(function (hit, index) {
      var option = document.createElement("li");
      option.id = "blocker-option-" + index;
      option.setAttribute("role", "option");
      var title = document.createElement("span");
      title.textContent = hit.title;
      var detail = document.createElement("span");
      detail.className = "ref-detail";
      detail.textContent = hit.detail;
      var code = document.createElement("span");
      code.className = "ref-code";
      code.textContent = "#" + hit.number;
      option.append(title, detail, code);
      option.addEventListener("mousedown", function (event) {
        event.preventDefault();
        add(hit.number, { title: hit.title, detail: hit.detail });
      });
      list.append(option);
    });
    list.hidden = hits.length === 0;
    search.setAttribute("aria-expanded", hits.length ? "true" : "false");
    status.textContent = hits.length ? hits.length + " Vorschläge" : "Keine passende Aufgabe";
    active = -1;
  }

  function ask() {
    var query = search.value.trim();
    if (!query) {
      close();
      return;
    }
    fetch(field.dataset.blockerPicker + "&q=" + encodeURIComponent(query), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (answer) {
        return answer.ok ? answer.json() : { items: [] };
      })
      .then(function (data) {
        if (search.value.trim() !== query) {
          return;
        }
        show(
          (data.items || [])
            .map(function (item) {
              var found = /^#tasks\/(\d+)$/.exec(item.token || "");
              return found
                ? { number: found[1], title: item.title || "", detail: item.detail || "" }
                : null;
            })
            .filter(Boolean)
        );
      })
      .catch(close);
  }

  search.addEventListener("input", function () {
    window.clearTimeout(timer);
    timer = window.setTimeout(ask, 250);
  });
  search.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown" && hits.length) {
      event.preventDefault();
      mark(Math.min(active + 1, hits.length - 1));
    } else if (event.key === "ArrowUp" && hits.length) {
      event.preventDefault();
      mark(Math.max(active - 1, 0));
    } else if (event.key === "Enter") {
      var typed = search.value.trim().replace(/^#(tasks\/)?/, "");
      if (active >= 0 && hits[active]) {
        event.preventDefault();
        add(hits[active].number, { title: hits[active].title, detail: hits[active].detail });
      } else if (/^\d{1,9}$/.test(typed)) {
        // Eine Nummer direkt: übernehmen; ob es sie gibt, prüft das Speichern.
        event.preventDefault();
        add(typed, null);
      }
    } else if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      close();
    }
  });
  search.addEventListener("blur", function () {
    window.setTimeout(close, 150);
  });
  sync();
})();
