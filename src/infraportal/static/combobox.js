// Auswahlfelder mit Vorschlagsliste (ARIA-Combobox): Eingabe frei möglich, über den
// Pfeil-Button oder die Pfeiltasten jederzeit die vollständige Liste öffnen.
// Die native <datalist> filtert nach dem bereits vorhandenen Text und zeigt bei gefüllten
// Feldern daher kaum etwas an; sie bleibt nur als Rückfall ohne JavaScript erhalten.
// Felder mit data-multi (Produkte, Mandant) ergänzen den gewählten Eintrag kommagetrennt.
(function () {
  "use strict";

  let counter = 0;

  function enhance(input) {
    const datalist = document.getElementById(input.getAttribute("list"));
    if (!datalist) return;
    const suggestions = Array.prototype.map.call(datalist.options, function (o) { return o.value; });
    const multi = input.hasAttribute("data-multi");
    const wrapper = input.parentElement;
    const id = "combo-" + (++counter);

    input.removeAttribute("list");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", id + "-list");

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "combo-toggle";
    toggle.tabIndex = -1;
    toggle.setAttribute("aria-label", "Vorschläge anzeigen");
    toggle.setAttribute("aria-controls", id + "-list");
    toggle.textContent = "▾";

    const list = document.createElement("ul");
    list.id = id + "-list";
    list.className = "combo-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;

    wrapper.classList.add("combo-enhanced");
    wrapper.appendChild(toggle);
    wrapper.appendChild(list);

    let items = [];
    let active = -1;
    let filtering = false;

    function parts() {
      // Mehrfachfelder: Beim Tippen ist der letzte Abschnitt die laufende Eingabe; über den
      // Button geöffnet gelten alle vorhandenen Einträge als gewählt und es wird angehängt.
      const text = input.value;
      if (!multi) return { done: [], current: text, prefix: "" };
      const segments = text.split(",");
      const current = filtering ? segments.pop() : "";
      const done = segments.map(function (p) { return p.trim(); }).filter(Boolean);
      return {
        done: done,
        current: current,
        prefix: done.length ? done.join(", ") + ", " : ""
      };
    }

    function render(filter) {
      filtering = filter;
      const state = parts();
      const taken = state.done.map(function (p) { return p.toLowerCase(); });
      const term = filter ? state.current.trim().toLowerCase() : "";
      list.textContent = "";
      items = [];
      suggestions.forEach(function (value) {
        const lower = value.toLowerCase();
        if (taken.indexOf(lower) !== -1) return;
        if (term && lower.indexOf(term) === -1) return;
        const li = document.createElement("li");
        li.id = id + "-opt-" + items.length;
        li.setAttribute("role", "option");
        li.textContent = value;
        if (!multi && value === input.value) li.setAttribute("aria-selected", "true");
        li.addEventListener("mousedown", function (event) {
          event.preventDefault();  // Fokus bleibt im Eingabefeld
          choose(value);
        });
        list.appendChild(li);
        items.push(li);
      });
      if (!items.length) {
        const empty = document.createElement("li");
        empty.className = "combo-empty";
        // Eine Listbox darf nur Optionen enthalten; die Meldung ist eine nicht wählbare.
        empty.setAttribute("role", "option");
        empty.setAttribute("aria-disabled", "true");
        empty.textContent = suggestions.length ? "Keine passenden Vorschläge – Eingabe wird übernommen" : "Noch keine Vorschläge";
        list.appendChild(empty);
      }
      setActive(-1);
    }

    function open(filter) {
      render(filter);
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      wrapper.classList.add("combo-open");
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      wrapper.classList.remove("combo-open");
      active = -1;
    }

    function setActive(index) {
      items.forEach(function (li, i) {
        li.classList.toggle("active", i === index);
        // Bei einfacher Auswahl ist die hervorgehobene Option die gewählte (APG).
        if (!multi) li.setAttribute("aria-selected", i === index ? "true" : "false");
      });
      active = index;
      if (index >= 0) {
        input.setAttribute("aria-activedescendant", items[index].id);
        items[index].scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function choose(value) {
      input.value = multi ? parts().prefix + value : value;
      close();
      input.dispatchEvent(new Event("change", { bubbles: true }));
      input.focus();
    }

    toggle.addEventListener("mousedown", function (event) { event.preventDefault(); });
    toggle.addEventListener("click", function () {
      if (list.hidden) { open(false); input.focus(); } else { close(); }
    });

    input.addEventListener("input", function () { open(true); });

    input.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (list.hidden) { open(false); }
        if (items.length) setActive(Math.min(active + 1, items.length - 1));
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) { open(false); if (items.length) setActive(items.length - 1); }
        else if (items.length) setActive(Math.max(active - 1, 0));
      } else if (event.key === "Home" && !list.hidden && items.length) {
        event.preventDefault();
        setActive(0);
      } else if (event.key === "End" && !list.hidden && items.length) {
        event.preventDefault();
        setActive(items.length - 1);
      } else if (event.key === "Enter") {
        if (!list.hidden && active >= 0) {
          event.preventDefault();  // nicht das Formular absenden
          choose(items[active].textContent);
        }
      } else if (event.key === "Escape") {
        if (!list.hidden) { event.preventDefault(); close(); }
      } else if (event.key === "Tab") {
        close();
      }
    });

    input.addEventListener("blur", function () { close(); });
  }

  document.querySelectorAll(".combo input[list]").forEach(enhance);
})();
