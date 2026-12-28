// Vorschläge für das Feld „Voraussetzungen“ (Server / Systeme, automatischer Start, seit 3.60.0):
// Beim Tippen fragt das Suchfeld das Portal nach Diensten aus dem Inventar und hängt die Auswahl
// als Zeile an die Liste an. Ohne JavaScript bleibt das Suchfeld verborgen; die Liste lässt sich
// weiter von Hand füllen und wird beim Speichern geprüft.
(function () {
  "use strict";

  function enhance(input) {
    const target = document.getElementById(input.getAttribute("data-suggest-target"));
    const url = input.getAttribute("data-suggest-url");
    const wrapper = input.parentElement;
    if (!target || !url) return;
    const block = input.closest("[data-suggest-block]");
    if (block) block.hidden = false;

    const list = document.createElement("ul");
    list.id = input.id + "-list";
    list.className = "combo-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    wrapper.appendChild(list);
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", list.id);

    const status = document.getElementById(input.getAttribute("data-suggest-status"));
    let items = [];
    let active = -1;
    let timer = 0;
    let latest = 0;

    function say(text) {
      if (status) status.textContent = text;
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      active = -1;
    }

    function setActive(index) {
      items.forEach(function (li, i) {
        li.classList.toggle("active", i === index);
        li.setAttribute("aria-selected", i === index ? "true" : "false");
      });
      active = index;
      if (index >= 0) {
        input.setAttribute("aria-activedescendant", items[index].id);
        items[index].scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function lines() {
      return target.value.split("\n").map(function (line) { return line.trim(); }).filter(Boolean);
    }

    function choose(value) {
      const have = lines();
      const known = have.some(function (line) { return line.toLowerCase() === value.toLowerCase(); });
      if (!known) {
        have.push(value);
        target.value = have.join("\n");
        target.dispatchEvent(new Event("change", { bubbles: true }));
        say(value + " hinzugefügt.");
      } else {
        say(value + " steht schon in der Liste.");
      }
      input.value = "";
      close();
      input.focus();
    }

    function show(found) {
      list.textContent = "";
      items = [];
      found.forEach(function (entry) {
        const li = document.createElement("li");
        li.id = list.id + "-opt-" + items.length;
        li.setAttribute("role", "option");
        li.setAttribute("data-value", entry.value);
        li.textContent = entry.label;
        li.addEventListener("mousedown", function (event) {
          event.preventDefault();  // Fokus bleibt im Suchfeld
          choose(entry.value);
        });
        list.appendChild(li);
        items.push(li);
      });
      if (!items.length) {
        const empty = document.createElement("li");
        empty.className = "combo-empty";
        empty.setAttribute("role", "option");
        empty.setAttribute("aria-disabled", "true");
        empty.textContent = "Kein gemeldeter Dienst passt";
        list.appendChild(empty);
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      setActive(-1);
    }

    function search() {
      const term = input.value.trim();
      if (!term) { close(); return; }
      const number = ++latest;
      fetch(url + (url.indexOf("?") === -1 ? "?" : "&") + "q=" + encodeURIComponent(term), {
        credentials: "same-origin",
        headers: { "Accept": "application/json" }
      }).then(function (response) {
        return response.ok ? response.json() : [];
      }).then(function (found) {
        // Nur die Antwort auf die letzte Eingabe zählt.
        if (number === latest && document.activeElement === input) show(found);
      }).catch(function () { close(); });
    }

    input.addEventListener("input", function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(search, 200);
    });

    input.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (list.hidden) { search(); }
        else if (items.length) setActive(Math.min(active + 1, items.length - 1));
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (!list.hidden && items.length) setActive(Math.max(active - 1, 0));
      } else if (event.key === "Enter") {
        event.preventDefault();  // nie das Formular aus dem Suchfeld absenden
        if (!list.hidden && items.length) {
          choose(items[active >= 0 ? active : 0].getAttribute("data-value"));
        }
      } else if (event.key === "Escape") {
        if (!list.hidden) { event.preventDefault(); close(); }
      } else if (event.key === "Tab") {
        close();
      }
    });

    input.addEventListener("blur", function () { close(); });
  }

  document.querySelectorAll("input[data-suggest-url]").forEach(enhance);
})();
