// Netzgraph der Verbindungen: Nachbarn beim Überfahren und Anwählen hervorheben, die Auswahl
// ohne Neuladen in den Bereich daneben holen. Ohne Skript führt jeder Knoten zur selben Seite
// mit der Auswahl; der Server hebt sie dann hervor.
(function () {
  "use strict";

  const graph = document.querySelector("svg.conn-graph");
  const panel = document.getElementById("auswahl");
  const status = document.getElementById("conn-status");
  if (!graph || !panel) return;

  const nodes = Array.from(graph.querySelectorAll(".conn-node"));
  const edges = Array.from(graph.querySelectorAll(".conn-edge"));
  let chosen = graph.querySelector(".conn-node.chosen");
  let request = 0;

  // Passt der Graph nicht in seinen Rahmen (Handy), beginnt er bei der Auswahl oder beim ersten
  // Server des Filters statt am leeren Rand; ein Stück der ankommenden Pfeile bleibt sichtbar.
  const frame = graph.closest(".conn-frame");
  const first = chosen || graph.querySelector(".conn-node:not(.outer)");
  if (frame && first && frame.scrollWidth > frame.clientWidth) {
    const box = first.getBoundingClientRect();
    const rim = frame.getBoundingClientRect();
    frame.scrollLeft += box.left - rim.left - Math.max(12, (frame.clientWidth - box.width) / 2);
    if (chosen) frame.scrollTop += box.top - rim.top - frame.clientHeight / 2;
  }

  function mark(node) {
    graph.classList.toggle("has-selection", Boolean(node));
    const number = node ? node.dataset.node : "";
    const near = new Set([number]);
    edges.forEach(function (edge) {
      const hit = Boolean(node) && (edge.dataset.from === number || edge.dataset.to === number);
      edge.classList.toggle("hit", hit);
      if (hit) { near.add(edge.dataset.from); near.add(edge.dataset.to); }
    });
    nodes.forEach(function (item) {
      item.classList.toggle("near", Boolean(node) && near.has(item.dataset.node));
    });
  }

  function choose(node) {
    nodes.forEach(function (item) {
      item.classList.toggle("chosen", item === node);
      if (item === node) item.setAttribute("aria-current", "true");
      else item.removeAttribute("aria-current");
    });
    chosen = node;
    mark(node);
  }

  function load(node) {
    const address = node.getAttribute("href");
    const mine = ++request;
    panel.setAttribute("aria-busy", "true");
    fetch(address, { credentials: "same-origin", headers: { "Accept": "text/html" } })
      .then(function (response) {
        if (!response.ok || response.redirected) throw new Error("unavailable");
        return response.text();
      })
      .then(function (text) {
        if (mine !== request) return;
        const fresh = new DOMParser().parseFromString(text, "text/html").getElementById("auswahl");
        if (!fresh) throw new Error("unavailable");
        panel.replaceChildren.apply(panel, Array.from(fresh.childNodes));
        panel.scrollTop = 0;
        // Steht der Bereich unter dem Graphen, rückt sein Anfang ins Bild.
        const below = panel.getBoundingClientRect().top - window.innerHeight * 0.6;
        if (below > 0) window.scrollBy(0, below);
        panel.removeAttribute("aria-busy");
        window.history.replaceState(null, "", address.split("#")[0]);
        if (status) status.textContent = "Ausgewählt: " + node.getAttribute("aria-label");
      })
      .catch(function () {
        if (mine === request) window.location.assign(address);
      });
  }

  nodes.forEach(function (node) {
    node.addEventListener("mouseenter", function () { mark(node); });
    node.addEventListener("mouseleave", function () { mark(chosen); });
    node.addEventListener("focus", function () { mark(node); });
    node.addEventListener("blur", function () { mark(chosen); });
    node.addEventListener("click", function (event) {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.button) return;
      event.preventDefault();
      choose(node);
      load(node);
    });
  });
})();
