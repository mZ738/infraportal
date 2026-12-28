// Übersichten (Zertifikate, Server): Suche und Filter wirken sofort, ohne Knopf "Filtern". Geladen wird die Seite mit den
// neuen Parametern; ersetzt wird nur der Ergebnisbereich (#results), damit der Fokus im Suchfeld
// bleibt. Die Adresse wird mitgeführt (Lesezeichen, Neu laden). Ohne JavaScript bleibt das
// Formular mit dem Knopf "Filtern" voll funktionsfähig; bei Fehlern (z. B. abgelaufene
// Anmeldung) wird die Seite normal aufgerufen.
(function () {
  "use strict";
  const form = document.querySelector("form[data-live-filter]");
  const results = document.getElementById("results");
  if (!form || !results || !window.fetch || !window.DOMParser || !window.URLSearchParams) return;

  const submit = form.querySelector("[data-filter-submit]");
  const reset = form.querySelector("[data-filter-reset]");
  const search = form.querySelector("input[name=q]");
  // Welche Felder als Filter zählen, nennt das Formular (data-filter-fields, seit 1.24.0 für
  // Zertifikate und Server gemeinsam unter /-/static/).
  const FILTER_FIELDS = (form.getAttribute("data-filter-fields") || "q").split(/\s+/);
  const SEARCH_DELAY_MS = 300;
  let controller = null;
  let timer = null;

  if (submit) submit.hidden = true;

  function targetUrl() {
    const params = new URLSearchParams();
    new FormData(form).forEach(function (value, key) {
      if (typeof value === "string" && value !== "") params.append(key, value);
    });
    const query = params.toString();
    return form.getAttribute("action") + (query ? "?" + query : "");
  }

  function filtersActive() {
    return FILTER_FIELDS.some(function (name) {
      const field = form.elements.namedItem(name);
      if (!field) return false;
      return field.type === "checkbox" ? field.checked : field.value !== "";
    });
  }

  function update() {
    const url = targetUrl();
    if (controller) controller.abort();
    controller = new AbortController();
    results.setAttribute("aria-busy", "true");
    fetch(url, {
      credentials: "same-origin",
      headers: { Accept: "text/html" },
      signal: controller.signal,
    })
      .then(function (response) {
        // Weiterleitung (z. B. zur Anmeldung) oder Fehler: normal aufrufen.
        if (!response.ok || response.redirected) throw new Error("navigate");
        return response.text();
      })
      .then(function (html) {
        const page = new DOMParser().parseFromString(html, "text/html");
        const fresh = page.getElementById("results");
        if (!fresh) throw new Error("navigate");
        results.innerHTML = fresh.innerHTML;
        // Seit 4.5.1: Auswahllisten, deren Einträge vom Filter abhängen (data-filter-sync, mit
        // id), bekommen die Einträge und die Auswahl der neuen Seite.
        form.querySelectorAll("select[data-filter-sync][id]").forEach(function (field) {
          const next = page.getElementById(field.id);
          if (!next || next.tagName !== "SELECT") return;
          field.innerHTML = next.innerHTML;
          field.value = next.value;
        });
        // Für Screenreader nur die Zahl der Treffer ansagen, nicht die ganze Tabelle.
        const status = document.getElementById("filter-status");
        if (status) {
          // Seit 5.0.0 nennt die Seite die Zahl selbst, wenn nicht jede Zeile ein Treffer ist
          // (Alarme mit Folgealarmen in eigener Zeile).
          const counted = results.querySelector("[data-result-count]");
          const count = counted
            ? Number(counted.getAttribute("data-result-count"))
            : results.querySelectorAll("tbody tr").length;
          status.textContent = count === 1 ? "1 Treffer" : count + " Treffer auf dieser Seite";
        }
        window.history.replaceState(null, "", url);
        if (reset) reset.hidden = !filtersActive();
        results.removeAttribute("aria-busy");
        // Seit 3.46.0: Haken und Leiste der Sammelbearbeitung im neuen Bereich neu binden.
        document.dispatchEvent(new CustomEvent("results:updated"));
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") return;
        window.location.assign(url);
      });
  }

  // Textfelder wirken beim Tippen (verzögert), Auswahllisten und Häkchen sofort. Seit 2.5.2 alle
  // Textfelder, nicht nur q (Server / Systeme: „Version beginnt mit“).
  function typed(target) {
    return target && target.matches && target.matches("input[type=search], input[type=text]");
  }

  form.addEventListener("change", function (event) {
    if (typed(event.target)) return; // Textfelder: siehe "input"
    update();
  });

  form.addEventListener("input", function (event) {
    if (!typed(event.target)) return;
    window.clearTimeout(timer);
    timer = window.setTimeout(update, SEARCH_DELAY_MS);
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    window.clearTimeout(timer);
    update();
  });

  if (reset) {
    reset.addEventListener("click", function (event) {
      event.preventDefault();
      window.clearTimeout(timer);
      FILTER_FIELDS.forEach(function (name) {
        const field = form.elements.namedItem(name);
        if (!field) return;
        if (field.type === "hidden") field.parentNode.removeChild(field);
        else if (field.type === "checkbox") field.checked = false;
        else field.value = "";
      });
      update();
      if (search) search.focus();
    });
  }
})();
