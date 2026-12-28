// Seit 3.47.1: Merkt am Dokument, dass Skripte laufen, bevor die Seite gezeichnet wird. Damit
// blendet app.css die Leiste „Auswahl bearbeiten“ aus, bis ein Haken gesetzt ist (bulk-edit.js
// gibt ihr dann die Klasse „open“). Bewusst ohne defer geladen, sonst blitzt die Leiste beim
// Laden kurz auf. Ohne Skript fehlt die Klasse, und die Leiste bleibt sichtbar.
document.documentElement.classList.add("bulk-js");
