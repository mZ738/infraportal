# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

Ältere Hauptversionen stehen unverändert in [changelog-archiv/](changelog-archiv/); das Portal
zeigt sie unter Info > Release-Notizen weiter mit an.

## [6.4.0] - 2026-12-29

Fast jede Anwendung bekommt eine Auswertung oder einen kürzeren Weg dazu: von der Alarmstatistik
über Ticketvorlagen bis zur Rückmeldung, ob ein AD-Auftrag umgesetzt ist.

### Hinweis zum Update

- Das Schema der Datenbank steigt auf 149. Bestehende Daten bleiben unverändert. Zurück auf
  6.3.0 geht es nur mit der Sicherung vor dem Update.
- Alarmstatistik, Bestandszahlen und Tageswerte der Automic-Jobs sammeln erst ab dem Update.
- **SAP-Datenbanken, Softwarestand:** Dafür braucht es das neue `hana-abfrage.py` und für das
  Lesekonto das Leserecht auf die Tabelle `CVERS`.
- **Software:** Die Wartung während einer Installation ist ausgeschaltet
  (`SOFTWARE_AUTO_MAINTENANCE`).
- **Berichte:** Anmerkungen schreibt nur, wer unter Berichte die Rolle „Benutzer“ hat.

### Neu

- **Firewall, Regeln überall bearbeiten:** „Bearbeiten“ und „Löschen“ stehen an jeder angezeigten
  Regel, auch an Regeln anderer Server, in Suche, Matrix, Portprüfung, Regel-Check und auf der Seite
  des Servers unter Server / Systeme. Danach geht es zurück zur Ausgangsseite.
- **Monitoring, Alarmstatistik:** Welche Alarmarten und Server melden am meisten, wie lange, über 7,
  30 oder 90 Tage; mit CSV-Export.
- **Monitoring, eigene Läufe des Portals:** Eine Meldung kommt, wenn die Sicherung des Portals
  scheitert oder ausbleibt oder ein Hintergrundlauf mehrmals nacheinander scheitert.
- **Software, Wartung während der Installation:** Auf Wunsch sind die Alarme eines Servers stumm,
  solange die Installation läuft, höchstens zwei Stunden. Die Wartung endet von selbst.
- **Software, nach Umgebung und Produkt installieren:** Die Server lassen sich nach beidem wählen. Nach
  einer gelungenen Installation führt „Weiter mit den übrigen Umgebungen“ zu den nächsten Servern
  derselben Produkte.
- **Automic, Verlauf je Job:** Eine Seite je Job mit Laufzeitkurve, üblicher Dauer, Erfolgsquote und
  letzten Fehlern, dazu „Ranglisten“ über alle Jobs.
- **SAP-Datenbanken, Softwarestand:** Komponenten, Support Packages und HANA-Version je System, mit
  Abweichungen zwischen den Systemen und CSV-Export.
- **SAP Packages:** Punkte lassen sich mit Vorschau auf andere Systeme kopieren.
- **Berichte, Stichtagszahlen:** Bestandszahlen und Reifegrad je Team werden täglich festgehalten; die
  Berichte zeigen sie zum Stichtag.
- **Berichte, Abonnement und Anmerkung:** Übersicht, Schwachstellen- und Ticketbericht lassen sich
  abonnieren. Je Bericht, Zeitraum und Team ist eine Anmerkung möglich, auch im Druck.
- **AD-Berechtigungen:** Die Auftragsliste zeigt, ob ein Auftrag im AD umgesetzt ist, noch offen ist
  oder nach einer einstellbaren Zeit (`AD_ORDER_LATE_HOURS`) nicht umgesetzt wurde.
- **AD-Vergleich:** Der Abgleich nennt auch Gruppen, die nicht in der Vorlage stehen, und nimmt mehrere
  Vorlagen zusammen. „Viele Personen“ prüft bis zu 50 Personen aus einer Liste oder Gruppe, mit
  CSV-Export.
- **AD-Gruppen-Wächter:** Mitglieder sind als deaktiviert oder lange nicht angemeldet
  (`ADWATCH_IDLE_DAYS`) gekennzeichnet und danach filterbar.
- **Lizenzen und Zugänge:** Ein Zugang zeigt, welche Windows-Dienste und geplanten Aufgaben unter seinem
  Konto laufen. „Konten ohne Zugang“ nennt die übrigen.
- **Dokumentation, Doku-Lücken:** Die Pflegeliste nennt Server und Produkte ohne Dokument und legt es
  mit Verweis an.
- **Aufgaben, weitere Takte:** Wiederholungen gehen auch vierteljährlich, halbjährlich, an einem
  Wochentag im Monat (etwa „letzter Freitag“) und einige Tage nach dem Patchday, auch in Vorlagen.
- **Aufgaben, erwähnen:** „@“ im Kommentar nennt jemanden aus dem Team; die Person bekommt sofort eine
  Nachricht.
- **Aufgaben, Liste:** Eine Seite mit Filtern für alle Aufgaben eines Teams. Verantwortliche Person,
  Fälligkeit, Priorität oder Status lassen sich für mehrere auf einmal ändern.
- **Tickets, Formularvorlagen:** Eigene Vorlagen füllen „Ticket anlegen“ mit Titel, Beschreibung,
  Mandant und Fälligkeit, je Team oder für alle. Schon Eingetragenes bleibt stehen.
- **Tickets, „Angelegt“:** Die Liste zeigt den aktuellen Status und wem ein Ticket zugewiesen ist.
- **Ticket-Übersicht, Durchlaufzeit:** Je Projekt und Monat die Zahl der abgeschlossenen Tickets, Median
  und 85-%-Wert der Tage von der Anlage bis zum Abschluss, dazu das Alter der offenen Tickets. Ohne
  Personen, mit CSV-Export.

### Geändert

- **Firewall, Stammdaten:** Fehlen einem Server beim Anlegen von Regeln Stammdaten oder die IP-Adresse,
  öffnet sich sein Formular gleich im Firewall-Management; danach geht es mit den Regeln weiter.
  Gespeichert wird nur der Datensatz aus Server / Systeme, nötig ist weiter das Schreibrecht dort.
- **Firewall, Übersicht:** Sie zeigt alle Client-Netze, aber nur Server mit Regeln. Server ohne Regeln
  stehen in Server / Systeme und in der Auswahl von „Regeln anlegen“; der Filter „Regeln“ entfällt.

### Behoben

- **Schwachstellen:** Im Security Center akzeptierte Risiken zählten in Listen, Fristen und Alarmen
  weiter mit. Die Übersicht nennt ihre Zahl jetzt getrennt.
- **Berichte:** „Laufen in den 30 Tagen danach ab“ zählte nur 29 Tage.
- **Team umbenennen:** Abonnements, Aufgabenvorlagen, Git-Repositories und Zertifikatsanfragen folgten dem
  neuen Namen nicht.
- **Portal:** Ein nicht lesbarer Ordner für Sicherungen gilt als gescheiterter Lauf.
- **AD-Vergleich:** Eine ungültige Vorlagennummer in der Adresse führte zu einem Serverfehler.

## [6.3.0] - 2026-12-29

Das Portal zeigt, was aufzuräumen ist: überflüssige und riskante Firewall-Regeln, schwache
Zertifikate und Unterschiede zwischen zwei Servern.

### Hinweis zum Update

- Das Schema der Datenbank steigt auf 143 (zwei neue, leere Tabellen). Zurück auf 6.2.0 geht es nur
  mit der Sicherung vor dem Update.
- „Regeln bestätigen“ verschickt und verlangt nach dem Update nichts. Erst mit einem Abstand unter
  Verwaltung → Firewall-Management entstehen Aufgaben; beim ersten Einschalten sind alle Regeln
  fällig, die älter als dieser Abstand sind.

### Neu

- **Firewall, Regel-Check:** Die neue Seite nennt Regeln mit sehr großen Netzen, Verwaltungsports für
  ein ganzes Netz, unverschlüsselten Fernzugängen oder sehr vielen Ports und Regeln, die eine andere
  schon abdeckt. Ein Befund lässt sich mit Begründung akzeptieren; ändert sich die Regel, steht er
  wieder da. Mit CSV-Export.
- **Firewall, Regeln bestätigen:** Auf der Seite des Servers wird angekreuzt, welche Regeln noch
  gebraucht werden. Mit einem Abstand in Monaten bekommt die verantwortliche Person des Servers eine
  Aufgabe für alle fälligen Regeln; sie erledigt sich nach dem Bestätigen von selbst.
- **Zertifikate, schwache Zertifikate:** Übersicht und Detailseite kennzeichnen kurze Schlüssel
  (RSA und DSA unter 2048 Bit, ECDSA unter 256 Bit) und Signaturen mit SHA-1 oder MD5, getrennt davon
  selbstsignierte Zertifikate. Dazu kommen der Filter „Sicherheit“, eine Spalte im CSV-Export, die
  Felder `weaknesses` und `self_signed` in der API und ein Hinweis beim Hochladen. Es entsteht kein
  Alarm.
- **Zertifikate, Laufzeiten:** Die neue Seite rechnet vor, wie viele Erneuerungen im Jahr die kürzeren
  Höchstlaufzeiten öffentlicher Zertifikate (200, 100 und 47 Tage) bringen, die Arbeit von Hand
  zuerst, und nennt die betroffenen Zertifikate.
- **Server vergleichen:** Server / Systeme stellt zwei Server nebeneinander, etwa Test und Produktion:
  Eckdaten, Anwendungen, Dienste, installierte Patches und Laufzeiten. Gezeigt werden die
  Unterschiede, Gleiches lässt sich einblenden; was ein Server nicht gemeldet hat, steht als „nicht
  gemeldet“ da. Mit CSV-Export.

## [6.2.0] - 2026-12-29

Ist ein Job in Automic abgeschaltet, lässt er sich im Portal löschen; seine Alarme verschwinden
sofort.

### Hinweis zum Update

- Das Schema der Datenbank steigt auf 142 (eine neue, leere Tabelle). Zurück auf 6.1.0 geht es nur
  mit der Sicherung vor dem Update.

### Neu

- **Automic, Jobs:** Die Seite „Jobs“ zeigt alle Objekte mit gespeicherten Läufen, solche mit Befund
  zuerst. Einen oder mehrere davon löscht die Rolle „Benutzer“, auch aus der Übersicht und von der
  Seite eines Laufs. Die Läufe gehen mit, die Alarme sind sofort aus der Alarmliste und von der
  Startseite verschwunden. In Automic ändert sich nichts; wird ein Job dort später wieder
  aktiviert, erscheint er von selbst wieder.
- **Automic, gemeldete Prüfungen:** Die Rückfrage beim Löschen bietet Prüfungen aus dem Monitoring
  mit ähnlichem Namen zum Mitlöschen an.

### Geändert

- **Monitoring, gemeldete Prüfungen:** Nach dem Löschen einer Prüfung verschwindet ihr Alarm sofort
  aus der Anzeige, nicht erst mit der nächsten Auswertung.

## [6.1.0] - 2026-12-29

Server werden nur noch in Server / Systeme gepflegt, jede Änderung an einem Server lässt sich im
Verlauf eintragen, und nach einer Wartung meldet das Portal, was noch offen ist.

### Hinweis zum Update

- Das Schema der Datenbank steigt auf 141 (eine neue, leere Tabelle). Zurück auf 6.0.0 geht es nur
  mit der Sicherung vor dem Update.
- **Rechte:** Wer nur im Firewall-Management schreiben darf, kann Server dort nicht mehr löschen und
  ihre Stammdaten nicht mehr gesammelt ändern. Dafür braucht es die Rolle „Benutzer“ in
  Server / Systeme.

### Neu

- **Server / Systeme, Änderungen eintragen:** Im Reiter „Verlauf“ eines Servers lässt sich festhalten,
  was wann geändert wurde: Zeitpunkt (auch rückwirkend), kurzer Text, auf Wunsch Einzelheiten und
  Ticket-Nr. Die Einträge stehen zeitlich zwischen den gemeldeten Änderungen. Bearbeiten und löschen
  können sie die eintragende Person und Admins. Die Aufbewahrungsfrist des Verlaufs gilt für sie nicht.
- **Monitoring, nach einer Wartung:** Endet eine Wartung, meldet das Portal in einer Nachricht je
  Ziel, welche schon vorher gemeldeten Alarme noch offen sind. Neue Alarme und fällige
  Wiederholungen meldet der Alertmanager wie gewohnt selbst.
- **Firewall-Management, Regeln anlegen:** beginnt mit der Auswahl eines vorhandenen Servers. Fehlen
  ihm Stammdaten oder eine IP-Adresse, führt ein Hinweis ins Formular.

### Geändert

- **Server** werden nur noch in Server / Systeme angelegt, bearbeitet und gelöscht, auch gesammelt.
  Das Firewall-Management enthält Regeln und Client-Netze und zeigt die Stammdaten mit Link dorthin;
  „Alle Regeln löschen“ entfernt dort nur die Regeln. Ist Server / Systeme ausgeschaltet, bleibt
  die Pflege im Firewall-Management.
- **Server / Systeme, Löschen:** Stammdaten und Firewall-Regeln gehen mit; die Rückfrage nennt die
  Zahl der Regeln. Zertifikate, die auf den Server verweisen, verhindern das Löschen weiterhin.
- **Datum und Uhrzeit** werden überall als TT.MM.JJJJ und HH:MM mit 24 Stunden eingegeben, unabhängig
  von der Sprache des Browsers.
- **Wartungsfenster:** Wird ein laufendes Fenster geändert, gilt das neue Ende sofort.

### Behoben

- **Wartungsfenster:** War der Alertmanager beim Ändern, Aussetzen oder Löschen nicht erreichbar,
  blieb der Server bis zum alten Ende stumm. Das Portal holt das Aufheben jetzt nach.
- **Löschen mit Team-Einschränkung:** Wer auf Teams eingeschränkt ist, bekam beim Löschen von
  Einträgen mit abhängigen Daten „Nicht gefunden“, zum Beispiel bei Servern mit Adressen.
- **Wartungsfenster:** Die Links der Fehlerübersicht führen zum Feld.

## [6.0.0] - 2026-12-29

Aufgeräumt: Was nur für den Umstieg von Versionen vor 4.14 da war, ist entfernt. Oberfläche, API
und Anleitungen beschreiben nur noch den aktuellen Funktionsumfang.

### Hinweis zum Update

- **Direkt aktualisieren lässt sich ab 4.14.** Eine ältere Installation zuerst auf 5.0.0 bringen und
  das Portal einmal starten, danach auf 6.0.0. Zu alte Stände lehnt das Portal beim Start ab, unter
  Windows schon `install.ps1`; geändert wird dabei nichts.
- Das Schema der Datenbank bleibt 140. Wer von 4.14 kommt, liest auch den Hinweis zu 5.0.0.
- **Zugriffstoken für Azure DevOps:** Ein persönliches Token, das vor 4.10 eingetragen und seitdem
  nie benutzt wurde, gilt nicht mehr. Das Portal bittet dann, es unter „Konto“ neu einzutragen.

### Neu

- **Automatisches Update (Windows):** Liegen ein neues Paket und seine Prüfsumme im eingerichteten
  Ordner, installiert der Server es zur eingestellten Uhrzeit selbst (Vorgabe 20:00 Uhr). Alle
  Benutzer sehen es mindestens 24 Stunden vorher auf der Anmeldeseite und im Portal. Admins können es
  unter Verwaltung → Allgemein aussetzen, sofort starten oder nach einem Fehler wiederholen.
  Misslingt das Update, läuft die vorherige Version weiter.

### Geändert

- **Texte:** Seiten, Einstellungen, API-Beschreibung, Skripte und Anleitungen nennen nicht mehr,
  seit oder bis zu welcher Version etwas gilt. Versionen stehen nur noch in den Release-Notizen.
- **Grafana:** Meldet sich das Admin-Konto des Portals nicht an, nennt die Seite Zustand das. Ein
  Konto `admin` aus 3.38.0 benennt das Portal nicht mehr um.

### Sicherheit

- **`hana-abfrage.py`:** Die Adresse des Portals muss mit `https://` beginnen, wie bei den anderen
  Skripten; `http://` geht nur noch zum eigenen Rechner. Vorher ging das API-Token bei einer Adresse
  mit `http://` unverschlüsselt durchs Netz.
- **API:** Steuerzeichen im aufgerufenen Pfad stehen im Protokoll nur noch maskiert.

### Entfernt

- **Info:** die Zeile „Benachrichtigungen (bis 2.17)“ unter den Hintergrundaufgaben.
- **Adressen:** die Weiterleitung von `/report` auf die Anwendung Berichte (`/reports/`).
- **Einstellungen:** die Übernahme von `ENABLED_APPS` und `LICENSES_AUTOMIC_EXPIRES` aus
  `portal.env`. Welche Anwendungen eingeschaltet sind, steht unter Verwaltung → Anwendungen.
- **`install.ps1`:** der Parameter `-Apps`, der keine Wirkung mehr hatte. Steht er noch in einer
  `install.config.psd1`, die Zeile dort löschen; sonst bricht das Skript ab, bevor es etwas ändert.
- **Übernahmen beim Start**, die Stände vor 4.14 angepasst haben: Schreibweise von Servernamen,
  gespeicherte AD-Kennungen, Token der Automic-Anbindung.
