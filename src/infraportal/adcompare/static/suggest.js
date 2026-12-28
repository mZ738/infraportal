// Vorschläge beim Tippen (seit 3.20.0): fragt ab zwei Zeichen die Konten der gewählten Domäne ab,
// seit 3.22.0 auf der Seite „Gruppen“ die Namen von Gruppen.
// Ohne dieses Skript sucht die Seite beim Absenden wie bisher nach Konto oder Name.
(function () {
  "use strict";
  var DELAY = 250;

  function enhance(input) {
    var list = document.getElementById(input.getAttribute("aria-controls"));
    var domain = document.getElementById(input.getAttribute("data-domain"));
    if (!list || !domain) { return; }
    var timer = null;
    var asked = 0;
    var active = -1;
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");

    function close() {
      list.hidden = true;
      list.textContent = "";
      active = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function choose(option) {
      input.value = option.getAttribute("data-sam");
      close();
      input.focus();
    }

    function mark(index) {
      var options = list.querySelectorAll("[role=option]");
      if (!options.length) { return; }
      active = (index + options.length) % options.length;
      Array.prototype.forEach.call(options, function (option, position) {
        option.setAttribute("aria-selected", position === active ? "true" : "false");
      });
      input.setAttribute("aria-activedescendant", options[active].id);
    }

    function show(data) {
      list.textContent = "";
      active = -1;
      var users = (data && (data.users || data.groups)) || [];
      if (data && data.error) {
        var problem = document.createElement("li");
        problem.className = "adv-suggest-note";
        problem.textContent = data.error;
        list.appendChild(problem);
      } else if (!users.length) {
        var none = document.createElement("li");
        none.className = "adv-suggest-note";
        none.textContent = input.getAttribute("data-none") || "Kein Benutzer beginnt so.";
        list.appendChild(none);
      }
      users.forEach(function (user, position) {
        var option = document.createElement("li");
        option.id = list.id + "-" + position;
        option.setAttribute("role", "option");
        // Ein Konto hat sam und name, eine Gruppe nur name.
        var value = user.sam || user.name;
        option.setAttribute("data-sam", value);
        var sam = document.createElement("span");
        sam.className = "mono";
        sam.textContent = value;
        option.appendChild(sam);
        if (user.sam) { option.appendChild(document.createTextNode(" " + user.name)); }
        // mousedown statt click: Der Klick käme erst nach dem blur, der die Liste schließt.
        option.addEventListener("mousedown", function (event) {
          event.preventDefault();
          choose(option);
        });
        list.appendChild(option);
      });
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function ask() {
      var term = input.value.trim();
      if (term.length < 2 || !domain.value) { close(); return; }
      var mine = ++asked;
      var url = input.getAttribute("data-suggest") + "?q=" + encodeURIComponent(term) +
        "&domain=" + encodeURIComponent(domain.value);
      fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (answer) { return answer.ok ? answer.json() : { users: [] }; })
        .then(function (data) { if (mine === asked && document.activeElement === input) { show(data); } })
        .catch(function () { if (mine === asked) { close(); } });
    }

    input.addEventListener("input", function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(ask, DELAY);
    });
    domain.addEventListener("change", function () { if (document.activeElement === input) { ask(); } });
    input.addEventListener("blur", function () { window.clearTimeout(timer); asked++; close(); });
    input.addEventListener("keydown", function (event) {
      if (list.hidden) { return; }
      if (event.key === "ArrowDown") { event.preventDefault(); mark(active + 1); }
      else if (event.key === "ArrowUp") { event.preventDefault(); mark(active - 1); }
      else if (event.key === "Escape") { event.preventDefault(); close(); }
      else if (event.key === "Enter" && active >= 0) {
        event.preventDefault();
        choose(list.querySelectorAll("[role=option]")[active]);
      }
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll("input[data-suggest]"), enhance);
})();
