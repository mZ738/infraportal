// Seite „installieren“: Suchfeld über der Ankreuzliste der Server (seit 2.4.0). Es blendet die
// Server aus, die nicht zur Eingabe passen. Angekreuzte Server bleiben immer sichtbar, damit
// nichts installiert wird, das gerade nicht zu sehen ist. Das Feld hat keinen Namen und wird
// nicht mitgesendet. Ohne JavaScript bleibt es ausgeblendet und die Liste vollständig.
(function () {
  "use strict";
  const box = document.querySelector("[data-choice-search]");
  if (!box) return;
  const list = box.closest("fieldset");
  const input = box.querySelector("input");
  const status = box.querySelector("[data-choice-status]");
  const choices = Array.prototype.slice.call(list.querySelectorAll("label.choice"));
  const all = box.querySelector("[data-choice-all]");
  // Hinweis auf andere Umgebungen: nur die Zeilen, zu denen ein gewählter Server gehört. Ohne
  // JavaScript stehen alle da.
  const hints = document.querySelector("[data-environment-hints]");
  if (!input || !status || !choices.length) return;

  function words(text) {
    return text.toLocaleLowerCase("de").split(" ").filter(Boolean);
  }

  function applyHints() {
    if (!hints) return;
    const chosen = choices.map(function (choice) {
      return choice.querySelector("input");
    }).filter(function (field) { return field.checked; }).map(function (field) { return field.value; });
    let any = false;
    hints.querySelectorAll("[data-systems]").forEach(function (item) {
      const systems = item.getAttribute("data-systems").split(" ");
      item.hidden = !chosen.some(function (value) { return systems.indexOf(value) !== -1; });
      if (!item.hidden) any = true;
    });
    hints.hidden = !any;
  }

  function apply() {
    const wanted = words(input.value);
    let shown = 0;
    let checked = 0;
    choices.forEach(function (choice) {
      const text = choice.textContent.toLocaleLowerCase("de");
      const isChecked = choice.querySelector("input").checked;
      const matches = wanted.every(function (word) {
        return text.indexOf(word) !== -1;
      });
      choice.hidden = !(matches || isChecked);
      if (!choice.hidden) shown += 1;
      if (isChecked) checked += 1;
    });
    const total = choices.length;
    let text = wanted.length
      ? shown + " von " + total + " Servern angezeigt"
      : total + (total === 1 ? " Server" : " Server insgesamt");
    if (wanted.length && shown === checked) {
      text = shown ? "Kein weiterer Server passt zur Suche" : "Kein Server passt zur Suche";
    }
    status.textContent = text + ", " + checked + " gewählt.";
    applyHints();
  }

  input.addEventListener("input", apply);
  input.addEventListener("keydown", function (event) {
    // Enter im Suchfeld darf die Installation nicht starten.
    if (event.key === "Enter") event.preventDefault();
    if (event.key === "Escape" && input.value !== "") {
      event.preventDefault();
      input.value = "";
      apply();
    }
  });
  if (all) {
    all.addEventListener("click", function () {
      choices.forEach(function (choice) {
        if (!choice.hidden) choice.querySelector("input").checked = true;
      });
      apply();
    });
  }
  list.addEventListener("change", function (event) {
    if (event.target && event.target.name === "system") apply();
  });
  box.hidden = false;
  apply();
})();
