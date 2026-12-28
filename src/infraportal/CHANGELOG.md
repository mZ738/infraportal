# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

Ältere Hauptversionen stehen unverändert in [changelog-archiv/](changelog-archiv/); das Portal
zeigt sie unter Info > Release-Notizen weiter mit an.

## [5.0.0] - 2026-12-28

Erste öffentliche Fassung. Bestehende Installationen behalten ihr Verhalten: Wo sich eine Vorgabe
ändert, trägt das Update den bisherigen Wert als Einstellung ein.

### Hinzugefügt

- **Alarme filtern:** „Alarme“ und „Quittiert“ lassen sich nach Stufe, Alarmart, Server, Team,
  „In Arbeit bei“ und Text eingrenzen. Der Filter steht in der Adresse und bleibt beim Neuladen.
- **Mehrere Alarme auf einmal:** Quittieren, annehmen, abgeben oder als geklärt markieren, mit
  einem Grund für alle (höchstens 100). Was nicht geht, steht danach mit dem Grund da. Jedes Ziel
  bekommt einen Hinweis für alle Alarme zusammen; ein Webhook trägt dann mehrere `items`.
- **Bezeichnung für ein Team:** Verwaltung → Allgemein bietet Team (Vorgabe), Sachgebiet, Referat
  und Dezernat. Die Wahl gilt sofort auf allen Seiten und in allen Nachrichten.
- **AD-Berechtigungen, Mandant-Nr:** Ein Admin kann die Nummer eines Mandanten berichtigen. Sie
  gilt für künftige Aufträge; das Änderungsprotokoll nennt alte und neue Nummer.
- **Automic, Agent und Server:** Trennzeichen und Zahl der Teile vor dem Servernamen sind
  einstellbar.
- **Tickets und Aufgaben:** Einstellbar sind die Aufgaben, die mit einer User Story entstehen, ob
  der Mandant Pflicht ist, und wie viele Stellen eine von Hand vermerkte Ticketnummer hat.
- **Änderungsprotokoll:** Der Filter „Benutzer“ findet Einträge auch über den Anzeigenamen.
- **Windows:** `iis-module-laden.ps1` lädt URL Rewrite und Application Request Routing bei
  Microsoft und prüft Prüfsumme und Signatur.

### Geändert

- **Namen statt Anmeldenamen:** Seiten und Nachrichten zeigen Personen mit ihrem Anzeigenamen.
  Änderungsprotokoll, Benutzerverwaltung und Sitzungen zeigen beides. API und CSV-Dateien
  enthalten weiter den Anmeldenamen.
- **Alarme:** Die Seite lädt nicht neu, solange etwas ausgewählt oder ein Grund angefangen ist.
- **Adressen:** Seiten mit `sachgebiet` in der Adresse heißen jetzt `team`, etwa `/admin/teams`.
  Alte Adressen und `?sachgebiet=` funktionieren weiter.
- **Firewall:** Das Feld „TFS-Nr.“ heißt „Ticket-Nr.“, auch als Spalte im CSV-Export.
- **AD-Berechtigungen:** Beim Anlegen eines Mandanten ist die Mandant-Nr Pflicht.
- **Vorgaben neuer Installationen:** Typ der Arbeitselemente „Task“, Aufgaben zur User Story
  „Umsetzung“ und „Test“, Mandant freiwillig, eine neutrale Checkliste für SAP Support Packages.
- **`import-server-fields`:** Die Spalten der CSV heißen in der Vorgabe wie die Felder im Portal:
  `Server`, `Produkte`, `Umgebung`, `Domäne`.
- **Passwortliste:** Einträge mit E-Mail- oder Web-Adressen sind entfernt.

### Behoben

- **Aufgaben:** Die Auswahl „Status“ war auf breiten Bildschirmen zu schmal und schnitt den Text ab.
- **Alarme:** Auf schmalen Bildschirmen war „Als geklärt markieren“ abgeschnitten.
- **Lizenzen und Zugänge:** Nach einem Neustart des Rechners kürzte das Portal den Verlauf der
  Nutzung erst, wenn der Rechner eine Stunde lief.
- **AD-Berechtigungen, Verwaltung:** Die Felder „Team“ an den Applikationen waren überbreit und
  standen nicht neben ihrer Beschriftung.

### Entfernt

- **AD-Berechtigungen:** der Import von Mandanten aus einer XML-Datei. `AD_IMPORT_ENABLED` in
  `portal.env` hat keine Wirkung mehr und kann entfallen.
- **Windows-Paket:** die Installationsdateien von URL Rewrite und Application Request Routing.

### Hinweis zum Update

- Schema-Version 140. Zurück auf 4.x geht es nur über die Sicherung vor dem Update.
- Bestehende Installationen behalten das Wort „Sachgebiet“. Metriken, Labels, Platzhalter der
  Ticket-Vorlagen, Felder der API und die Köpfe der CSV-Dateien heißen unverändert `sachgebiet`.
- Wer den CSV-Export der Firewall-Regeln maschinell liest, passt die Spalte „TFS-Nr.“ auf
  „Ticket-Nr.“ an.
- Eine beim Update offene Seite „Regeln bearbeiten“ (Firewall) vor dem Speichern neu laden.
- Wer `import-server-fields` ohne Angabe der Spalten aufruft, nennt die Namen seiner CSV jetzt mit
  `--products-column`, `--environment-column` und `--domain-column`.
- Windows: Eine Erstinstallation braucht URL Rewrite und Application Request Routing. Fehlen sie,
  bricht `install.ps1` vor jeder Änderung ab und nennt den Weg. Ein Update braucht sie nicht.
- Das Image heißt `ghcr.io/mz738/infraportal`.
