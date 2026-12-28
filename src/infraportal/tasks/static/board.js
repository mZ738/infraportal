// Aufgaben, Board: Karten mit der Maus ziehen (seit 3.47.0, Stufe 2).
// Nur eine Abkürzung: Dasselbe geht ohne Skript und mit der Tastatur über „Ändern“ an der Karte.
// Das Skript schickt dieselben Formulare an dieselben Wege (mit CSRF-Token); was erlaubt ist,
// entscheidet der Server. Ergebnis und Fehler stehen im Bereich #board-live (aria-live).
(function () {
  "use strict";
  const board = document.querySelector("[data-board]");
  if (!board || !window.fetch) { return; }
  const live = document.getElementById("board-live");
  const prefix = board.dataset.prefix;
  const canAssign = board.dataset.canAssign === "1";
  let dragged = null;

  const hint = board.querySelector(".drag-hint");
  if (hint) { hint.hidden = false; }

  function say(text, problem) {
    live.textContent = text;
    live.classList.toggle("problem", Boolean(problem));
  }

  function lanes() { return board.querySelectorAll(".lane[data-status]"); }

  // Was beim Ablegen geändert würde; null, wenn nichts oder nicht erlaubt (mit Meldung).
  function change(card, lane) {
    const status = lane.dataset.status !== card.dataset.status ? lane.dataset.status : null;
    let person = null;
    if (lane.dataset.person !== undefined && lane.dataset.person !== card.dataset.person) {
      if (lane.dataset.person === "") {
        return { refused: "Eine Aufgabe braucht eine verantwortliche Person." };
      }
      if (!canAssign) {
        return { refused: "Die verantwortliche Person ändert nur, wer in Aufgaben die Rolle „Benutzer“ hat." };
      }
      if (lane.dataset.selectable !== "1") {
        return { refused: lane.dataset.personLabel + " ist in diesem " + board.dataset.teamWord + " nicht mehr wählbar." };
      }
      person = lane.dataset.person;
    }
    if (status === null && person === null) { return null; }
    return { status: status, person: person };
  }

  async function send(path, fields, expected) {
    const body = new URLSearchParams(fields);
    body.set("csrf_token", board.dataset.csrf);
    body.set("back", board.dataset.back);
    const response = await fetch(prefix + path, {
      method: "POST",
      body: body,
      credentials: "same-origin",
    });
    // Erfolg leitet auf das Board mit ?msg=… zurück; alles andere (403, Anmeldung) ist keiner.
    const answer = new URL(response.url, window.location.href);
    const message = answer.searchParams.get("msg");
    if (response.ok && expected.indexOf(message) !== -1) { return message; }
    if (response.status === 403) { throw new Error("keine Berechtigung"); }
    if (response.status === 404) { throw new Error("Aufgabe nicht gefunden"); }
    if (!response.ok) { throw new Error("Fehler " + response.status); }
    throw new Error("Sitzung abgelaufen? Seite neu laden");
  }

  function recount() {
    lanes().forEach(function (lane) {
      const count = lane.querySelector("[data-count]");
      const cards = lane.querySelectorAll(".task-card").length;
      if (count) { count.textContent = String(cards); }
      const empty = lane.querySelector(".empty-lane");
      if (empty) { empty.hidden = cards > 0; }
    });
    board.querySelectorAll("[data-row]").forEach(function (row) {
      let open = 0;
      let late = 0;
      row.querySelectorAll(".task-card").forEach(function (card) {
        if (card.dataset.status !== "erledigt") {
          open += 1;
          if (card.dataset.late === "1") { late += 1; }
        }
      });
      row.querySelector("[data-open]").textContent = String(open);
      row.querySelector("[data-overdue]").textContent = String(late);
      row.querySelector("[data-overdue-wrap]").hidden = late === 0;
    });
  }

  // Die Formulare unter „Ändern“ zeigen danach den neuen Stand.
  function update(card, lane, todo) {
    if (todo.status !== null) {
      card.dataset.status = todo.status;
      const select = card.querySelector("select[name=status]");
      if (select) { select.value = todo.status; }
    }
    if (todo.person !== null) {
      card.dataset.person = todo.person;
      const select = card.querySelector("select[name=assignee]");
      if (select) { select.value = todo.person; }
    }
    card.classList.toggle("late", card.dataset.late === "1" && card.dataset.status !== "erledigt");
    // Seit 3.65.0: „Erledigt“ hebt eine Blockade auf, wie auf dem Server.
    if (card.dataset.status === "erledigt") {
      card.classList.remove("blocked");
      const flag = card.querySelector(".task-blocked");
      if (flag) { flag.remove(); }
    }
    lane.appendChild(card);
    recount();
  }

  async function drop(card, lane) {
    const todo = change(card, lane);
    if (todo === null) { return; }
    const title = "„" + card.dataset.title + "“";
    if (todo.refused) {
      say(title + " nicht verschoben: " + todo.refused, true);
      return;
    }
    const id = card.dataset.task;
    card.classList.add("busy");
    try {
      // Wirkte die neue verantwortliche Person bisher mit, entfällt das; erst das Neuladen
      // zeigt die Karte ohne ihr Kürzel.
      const helpers = "," + (card.dataset.contributors || "") + ",";
      const reload = todo.person !== null && helpers.indexOf("," + todo.person + ",") !== -1;
      if (todo.person !== null) {
        await send("/" + id + "/assign", { assignee: todo.person }, ["assigned"]);
      }
      if (todo.status !== null) {
        const result = await send(
          "/" + id + "/status", { status: todo.status, waiting_for: "" }, ["status", "recurred"]
        );
        // Wiederkehrende Aufgabe erledigt (Stufe 4): Die Folgeaufgabe steht erst nach dem
        // Neuladen im Board; die Seite zeigt dann auch die Meldung dazu.
        if (result === "recurred") {
          const next = new URL(board.dataset.back, window.location.href);
          next.searchParams.set("msg", "recurred");
          window.location.assign(next.toString());
          return;
        }
      }
      if (reload) {
        const next = new URL(board.dataset.back, window.location.href);
        next.searchParams.set("msg", "assigned");
        window.location.assign(next.toString());
        return;
      }
      update(card, lane, todo);
      const parts = [];
      if (todo.status !== null) { parts.push("Status " + lane.dataset.statusTitle); }
      if (todo.person !== null) { parts.push("verantwortlich " + lane.dataset.personLabel); }
      say(title + " verschoben: " + parts.join(", ") + ".", false);
    } catch (error) {
      say(title + " nicht verschoben: " + error.message + ".", true);
    } finally {
      card.classList.remove("busy");
    }
  }

  // Nur Karten von Aufgaben, die man ändern darf. Karten von Tickets aus Azure DevOps
  // (Meine Aufgaben, Wahl „Beides“) haben weder data-movable noch data-task: Sie bleiben
  // liegen, zählen in recount() aber als Karte ihrer Spalte mit.
  board.querySelectorAll(".task-card[data-movable]").forEach(function (card) {
    card.draggable = true;
    card.addEventListener("dragstart", function (event) {
      dragged = card;
      card.classList.add("dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", card.dataset.task);
    });
    card.addEventListener("dragend", function () {
      card.classList.remove("dragging");
      lanes().forEach(function (lane) { lane.classList.remove("drop-target"); });
      dragged = null;
    });
  });

  lanes().forEach(function (lane) {
    lane.addEventListener("dragover", function (event) {
      if (!dragged) { return; }
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      lane.classList.add("drop-target");
    });
    lane.addEventListener("dragleave", function (event) {
      if (!lane.contains(event.relatedTarget)) { lane.classList.remove("drop-target"); }
    });
    lane.addEventListener("drop", function (event) {
      event.preventDefault();
      lane.classList.remove("drop-target");
      if (dragged) { drop(dragged, lane); }
    });
  });
}());
