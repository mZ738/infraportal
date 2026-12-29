// Vorschläge für #-Verweise beim Tippen, für alle Anwendungen (seit 3.57.0 hier; bis 3.56.0 je
// eine Kopie in Aufgaben und Dokumentation). Seit 3.53.0 zusätzlich „#Bilder/“ in Feldern mit data-images: Die Suche
// geht über die Pfade der Bilder des Sachgebiets, die Wahl setzt ![Name](Pfad) ein.
// „#“ öffnet die Liste der Arten, auf die man verweisen kann (nur Anwendungen, die man öffnen
// darf; sie steht als Hilfe „Verweise mit #“ in der Seite). Nach der Art sucht die Eingabe über
// /refs in den Einträgen; die Wahl setzt den Verweis, z. B. #systems/12.
// Nur eine Hilfe: Ohne Skript tippt man den Verweis von Hand. Was man sehen darf, entscheidet
// der Server. Tastatur: Pfeiltasten wählen, Enter oder Tab übernimmt, Escape schließt.
// Seit 3.62.0 auch für Editoren ohne Textfeld: window.PortalRefs.connect(io) hängt dieselbe
// Auswahl an einen Editor, der seinen Text selbst verwaltet (formatierter Editor der
// Dokumentation). io nennt, wo getippt wird und wie der Verweis eingesetzt wird.
// Felder mit data-mentions (Kommentare der Aufgaben): „@“ schlägt Personen vor. Das Attribut
// nennt die Liste in der Seite; gesucht wird nur in ihr, ohne Abfrage.
(function () {
  "use strict";
  const source = document.querySelector("[data-ref-targets]");
  const fields = document.querySelectorAll("[data-refs], [data-mentions]");
  if (!fields.length || !window.fetch) { return; }
  const url = source ? source.dataset.url : "";
  const shared = source ? Array.prototype.map.call(
    source.querySelectorAll("li[data-prefix]"),
    function (item) {
      return { prefix: item.dataset.prefix, label: item.dataset.label, app: item.dataset.app };
    }
  ) : [];
  let serial = 0;

  // Der angefangene Verweis vor der Schreibmarke: „#“ am Anfang oder nach Leerraum bzw. Klammer.
  function draft(field) {
    if (field.selectionStart !== field.selectionEnd) { return null; }
    const before = field.value.slice(0, field.selectionStart);
    const found = /(?:^|[\s(\[])#([^\s#]*)$/.exec(before);
    if (!found) { return null; }
    return { start: before.length - found[1].length - 1, end: before.length, text: found[1] };
  }

  // Die angefangene Erwähnung vor der Schreibmarke: „@“, nicht mitten im Wort (E-Mail-Adresse).
  // Namen haben Leerzeichen; die Liste schließt, sobald kein Name mehr passt.
  function mentionDraft(field) {
    if (field.selectionStart !== field.selectionEnd) { return null; }
    const before = field.value.slice(0, field.selectionStart);
    const found = /(?:^|[^\p{L}\p{N}_@])@([^\n@#]{0,60})$/u.exec(before);
    if (!found) { return null; }
    return { start: before.length - found[1].length - 1, end: before.length, text: found[1] };
  }

  function peopleOf(field) {
    const node = field.dataset.mentions ? document.getElementById(field.dataset.mentions) : null;
    return node ? Array.prototype.map.call(node.querySelectorAll("li[data-token]"), function (item) {
      return { name: item.dataset.name, token: item.dataset.token, detail: item.dataset.detail };
    }) : [];
  }

  // Die Art, deren Präfix samt „/“ schon dasteht (die längste), sonst null; Groß- und
  // Kleinschreibung zählt nicht (#Bilder/ wie #bilder/).
  function targetOf(text, targets) {
    const lower = text.toLowerCase();
    let best = null;
    targets.forEach(function (target) {
      if (lower.indexOf(target.prefix.toLowerCase() + "/") === 0 &&
          (!best || target.prefix.length > best.prefix.length)) {
        best = target;
      }
    });
    return best;
  }

  // Ein Textfeld: Der Text steht in value, die Schreibmarke in selectionStart.
  function attach(field) {
    const kinds = field.dataset.refs === undefined ? [] : shared;
    const targets = field.dataset.images ? kinds.concat([{
      prefix: "Bilder", label: "Bild aus der Ablage", app: "Dokumentation",
      images: field.dataset.images
    }]) : kinds;
    connect({
      target: field,
      anchor: field,
      aria: function () { return field; },
      draft: function () { return draft(field); },
      mention: function () { return mentionDraft(field); },
      // Den angefangenen Verweis durch text ersetzen und die Schreibmarke dahinter setzen.
      replace: function (span, text) {
        const value = field.value;
        field.value = value.slice(0, span.start) + text + value.slice(span.end);
        const caret = span.start + text.length;
        field.focus();
        field.setSelectionRange(caret, caret);
      },
      watch: function (changed) { field.addEventListener("input", changed); },
      blurEvent: "blur",
      capture: false
    }, targets, peopleOf(field));
  }

  // io: target (Element für Tasten und Klicks), anchor (die Liste kommt dahinter), aria()
  // (Element, das die Liste ankündigt, oder null), draft() (angefangener Verweis oder null),
  // replace(span, text), watch(changed) (ruft changed nach jeder Eingabe), blurEvent,
  // capture (Tasten abfangen, bevor der Editor sie sieht), restRole (Rolle ohne offene Liste),
  // mention() (angefangene Erwähnung oder null; nur mit people).
  function connect(io, targets, people) {
    if (!targets.length && !people.length) { return; }
    function aria(change) {
      const node = io.aria();
      if (node) { change(node); }
    }
    serial += 1;
    const listId = "ref-list-" + serial;
    const list = document.createElement("ul");
    list.id = listId;
    list.className = "ref-list";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Vorschläge");
    list.hidden = true;
    const status = document.createElement("p");
    status.className = "visually-hidden";
    status.setAttribute("role", "status");
    io.anchor.insertAdjacentElement("afterend", list);
    list.insertAdjacentElement("afterend", status);

    let options = [];   // { node, choose }
    let active = -1;
    let timer = null;
    let asked = 0;

    function close() {
      window.clearTimeout(timer);
      asked += 1;       // eine noch laufende Abfrage zählt nicht mehr
      list.hidden = true;
      list.textContent = "";
      options = [];
      active = -1;
      aria(function (node) {
        if (io.restRole) { node.setAttribute("role", io.restRole); } else { node.removeAttribute("role"); }
        node.removeAttribute("aria-expanded");
        node.removeAttribute("aria-controls");
        node.removeAttribute("aria-autocomplete");
        node.removeAttribute("aria-activedescendant");
      });
    }

    function mark(index) {
      if (active >= 0 && options[active]) {
        options[active].node.classList.remove("active");
        options[active].node.setAttribute("aria-selected", "false");
      }
      active = index;
      if (active >= 0 && options[active]) {
        const node = options[active].node;
        node.classList.add("active");
        node.setAttribute("aria-selected", "true");
        aria(function (owner) { owner.setAttribute("aria-activedescendant", node.id); });
        if (node.scrollIntoView) { node.scrollIntoView({ block: "nearest" }); }
      } else {
        aria(function (owner) { owner.removeAttribute("aria-activedescendant"); });
      }
    }

    // rows: [{ title, detail, code, choose }]; ohne Zeilen ein Hinweis statt einer Auswahl.
    function show(rows, heading, emptyText) {
      list.textContent = "";
      options = [];
      active = -1;
      if (heading) {
        const head = document.createElement("li");
        head.className = "ref-head";
        head.setAttribute("role", "presentation");
        head.textContent = heading;
        list.appendChild(head);
      }
      rows.forEach(function (row, index) {
        const node = document.createElement("li");
        node.id = listId + "-" + index;
        node.setAttribute("role", "option");
        node.setAttribute("aria-selected", "false");
        const title = document.createElement("strong");
        title.textContent = row.title;
        node.appendChild(title);
        if (row.detail) {
          const detail = document.createElement("span");
          detail.className = "ref-detail";
          detail.textContent = row.detail;
          node.appendChild(detail);
        }
        const code = document.createElement("span");
        code.className = "ref-code mono";
        code.textContent = row.code;
        node.appendChild(code);
        // Die Schreibmarke bleibt im Feld: erst beim Klick übernehmen, nicht den Fokus nehmen.
        node.addEventListener("pointerdown", function (event) { event.preventDefault(); });
        node.addEventListener("click", function () { row.choose(); });
        list.appendChild(node);
        options.push({ node: node, choose: row.choose });
      });
      if (!rows.length) {
        const none = document.createElement("li");
        none.className = "ref-empty";
        none.setAttribute("role", "presentation");
        none.textContent = emptyText;
        list.appendChild(none);
      }
      list.hidden = false;
      aria(function (node) {
        node.setAttribute("role", "combobox");
        node.setAttribute("aria-expanded", "true");
        node.setAttribute("aria-controls", listId);
        node.setAttribute("aria-autocomplete", "list");
      });
      status.textContent = rows.length
        ? (rows.length === 1 ? "1 Vorschlag" : rows.length + " Vorschläge") +
          ", mit den Pfeiltasten wählen"
        : emptyText;
      if (rows.length) { mark(0); }
    }

    const replace = io.replace;

    function showTargets(span) {
      const typed = span.text.toLowerCase();
      const rows = targets.filter(function (target) {
        return !typed || target.prefix.toLowerCase().indexOf(typed) === 0 ||
          target.label.toLowerCase().indexOf(typed) >= 0 ||
          target.app.toLowerCase().indexOf(typed) >= 0;
      }).map(function (target) {
        return {
          title: target.label,
          detail: target.app,
          code: "#" + target.prefix + "/…",
          choose: function () {
            const now = io.draft() || span;
            replace(now, "#" + target.prefix + "/");
            update();
          }
        };
      });
      if (!rows.length) { close(); return; }
      show(rows, "Worauf verweisen?", "");
    }

    function showEntries(span, target) {
      const query = span.text.slice(target.prefix.length + 1);
      // Eine getippte Nummer ist schon der Verweis.
      if (!target.images && /^[0-9]+$/.test(query)) { close(); return; }
      window.clearTimeout(timer);
      asked += 1;
      const mine = asked;
      timer = window.setTimeout(function () {
        const address = target.images
          ? target.images + "?q=" + encodeURIComponent(query)
          : url + "?target=" + encodeURIComponent(target.prefix) + "&q=" + encodeURIComponent(query);
        fetch(address, { credentials: "same-origin", headers: { "Accept": "application/json" } })
          .then(function (response) {
            const type = response.headers.get("content-type") || "";
            if (!response.ok || type.indexOf("application/json") !== 0) {
              throw new Error("unavailable");
            }
            return response.json();
          })
          .then(function (body) {
            if (mine !== asked) { return; }
            const rows = (body.items || []).map(function (item) {
              return {
                title: item.title,
                detail: item.detail,
                code: item.token,
                choose: function () {
                  const now = io.draft() || span;
                  replace(now, target.images ? item.token : item.token + " ");
                  close();
                }
              };
            });
            show(
              rows,
              target.label + (body.more ? ": erste Treffer, weitertippen grenzt ein" : ""),
              target.images
                ? "Kein Bild mit diesem Pfad. Neue Bilder lädt der Knopf „Bild“ hoch, auch Strg+V."
                : "Kein Treffer in " + target.label + ". Die Nummer geht auch von Hand: #" +
                  target.prefix + "/Nummer"
            );
          })
          .catch(function () { if (mine === asked) { close(); } });
      }, 150);
    }

    function showPeople(span) {
      const typed = span.text.toLowerCase();
      const found = people.filter(function (person) {
        const name = person.name.toLowerCase();
        return name.indexOf(typed) === 0 || name.indexOf(" " + typed) >= 0 ||
          person.token.toLowerCase().indexOf(typed) === 0;
      });
      if (!found.length) { close(); return; }
      show(found.slice(0, 20).map(function (person) {
        return {
          title: person.name,
          detail: person.detail,
          code: "@" + person.token,
          choose: function () {
            replace(io.mention() || span, "@" + person.token + " ");
            close();
          }
        };
      }), "Wen erwähnen?" + (found.length > 20 ? " Weitertippen grenzt ein" : ""), "");
    }

    function update() {
      const person = people.length ? io.mention() : null;
      if (person) { showPeople(person); return; }
      const span = targets.length ? io.draft() : null;
      if (!span) { close(); return; }
      const target = targetOf(span.text, targets);
      if (target) { showEntries(span, target); } else { showTargets(span); }
    }

    // Der Editor soll eine Taste, die der Liste gilt, nicht auch noch selbst verarbeiten.
    function taken(event) {
      event.preventDefault();
      if (io.capture) { event.stopImmediatePropagation(); }
    }

    io.watch(update);
    io.target.addEventListener("click", function () { if (!list.hidden) { update(); } });
    io.target.addEventListener(io.blurEvent, function () { close(); });
    io.target.addEventListener("keydown", function (event) {
      if (list.hidden) { return; }
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (!options.length) { return; }
      if (event.key === "ArrowDown") {
        taken(event);
        mark((active + 1) % options.length);
      } else if (event.key === "ArrowUp") {
        taken(event);
        mark((active - 1 + options.length) % options.length);
      } else if ((event.key === "Enter" || event.key === "Tab") && active >= 0) {
        taken(event);
        options[active].choose();
      }
    }, !!io.capture);
  }

  window.PortalRefs = { connect: function (io) { connect(io, shared, []); } };
  Array.prototype.forEach.call(fields, attach);
})();
