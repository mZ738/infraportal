# Schwachstellen

Anwendung unter `/vulnerabilities/` (seit 3.5.0): Das Portal holt täglich zu einer festen Uhrzeit die Funde aus
Tenable Security Center und zeigt sie je Server und je Schwachstelle.

## Einrichten

1. **Im Security Center** ein Konto anlegen, das nur lesen darf, und für dieses Konto
   API-Schlüssel erzeugen (Access Key und Secret Key; API-Schlüssel gibt es ab Security Center
   5.13 und müssen dort eingeschaltet sein).
2. **Im Portal** unter Verwaltung → Anwendungen „Schwachstellen“ einschalten und den Benutzern
   zuweisen.
3. **Verwaltung → Anbindungen → Verbindung zum Security Center** (bis 3.35 unter Verwaltung →
   Schwachstellen): Adresse des Security Center (`https://…`) und die beiden Schlüssel eintragen. Die Schlüssel liegen verschlüsselt in der Datenbank.
4. **Schwachstellen → Abrufe → „Verbindung prüfen“:** Das Portal stellt eine Probeabfrage und
   meldet die Zahl der offenen Funde oder den Grund des Scheiterns.
5. **„Jetzt abrufen“** holt den ersten Stand. Danach läuft der Abruf von selbst, täglich um
   06:00 Uhr (siehe „Wann abgerufen wird“).

Die Adresse muss mit `https://` beginnen. Trägt das Security Center ein Zertifikat, dem der
Server des Portals nicht vertraut, gehört die ausstellende Stelle in den Zertifikatsspeicher des
Servers; „Zertifikat prüfen“ abzuschalten ist der Notbehelf.

## Was das Portal holt

- **Offene Funde** (im Security Center „Cumulative“) und **behobene** („Mitigated“), ab dem
  eingestellten Schweregrad (Vorgabe: ab Niedrig).
- **Jeder Fund zählt einzeln:** eine Schwachstelle auf einem Rechner und Port. Zehn Server mit
  derselben Schwachstelle sind zehn Funde, auch bei den behobenen.
- **Je Fund:** Rechner, Plugin, Schweregrad, CVE, CVSS- und VPR-Wert, ob ein Exploit bekannt ist,
  erste und letzte Sichtung und die Ausgabe des Plugins (dort steht meist der Pfad der
  betroffenen Datei). Lange Ausgaben werden gekürzt gespeichert, Vorgabe 20.000 Zeichen.
- **Ein Abruf ersetzt den Stand.** Was das Security Center nicht mehr als offen und nicht als
  behoben meldet, fällt weg. Scheitert ein Abruf, bleibt der letzte Stand unverändert.
- **Behobene** bleiben 90 Tage nach dem Beheben (einstellbar).
- Das Portal liest nur. Es ändert im Security Center nichts und startet keine Scans.

## Seiten

| Seite | Inhalt |
|---|---|
| Übersicht | Offene Funde nach Behebung (manuell, automatisch) und Schweregrad, davon überfällig, Zahl der behobenen, Verlauf der letzten 14 Tage |
| Funde | Jeder Fund eine Zeile. Reiter „Manuelle Behebung“, „Automatische Behebung“, „Behoben“. Filter nach Schweregrad, überfällig, Exploit bekannt, extern erreichbar. CSV-Export mit denselben Filtern |
| Server | Rechner aus dem Security Center mit der Zahl offener Funde je Schweregrad und der Zuordnung zum Portal. Die Seite eines Rechners zeigt seine Funde mit der Ausgabe des Plugins |
| Schwachstellen | Jede Schwachstelle einmal, mit der Zahl offener Funde. Die Seite einer Schwachstelle zeigt Kurzfassung, Lösung und alle betroffenen Rechner |
| Abrufe | Uhrzeit und nächster Abruf, die letzten Abrufe mit Ergebnis, „Jetzt abrufen“, „Verbindung prüfen“ |

**Suche nach Pfad:** Das Suchfeld der Seite „Funde“ sucht in Rechnername, Name der
Schwachstelle, CVE und in der Ausgabe des Plugins. Ein Teil eines Pfads genügt, z. B.
`\Program Files\Java` oder `/opt/app/lib`. Gesucht wird im gespeicherten, also gegebenenfalls
gekürzten Text.

## Automatisch oder manuell

Ein Fund gilt als **automatisch behoben**, wenn der regelmäßige Patchlauf ihn erledigt, etwa
Windows-Updates, Microsoft Edge, Office oder Pakete und Kernel unter RHEL. Alle anderen brauchen
einen Eingriff und stehen unter „Manuelle Behebung“.

- Was als automatisch gilt, bestimmt die **Regelliste** unter Verwaltung → Schwachstellen,
  ein Muster je Zeile.
- `family:<Text>` prüft die Plugin-Familie, `name:<Text>` den Namen der Schwachstelle, ohne
  Vorsatz beides. `*` steht für beliebigen Text, Groß- und Kleinschreibung zählen nicht.
- Eine geänderte Liste gilt sofort für den gespeicherten Bestand, nicht erst nach dem nächsten
  Abruf.
- **Die Vorbelegung ist eine Annahme.** Sie nennt die Familien, wie Tenable sie für
  Windows-Updates und RHEL üblicherweise führt. Nach dem ersten Abruf auf der Seite
  „Schwachstellen“ die Spalte „Familie“ ansehen und die Liste danach richten.

## Frist

Die Frist läuft ab der ersten Sichtung und richtet sich nach dem Schweregrad:

| Schweregrad | Vorgabe |
|---|---|
| Kritisch | 7 Tage |
| Hoch | 14 Tage |
| Mittel | 30 Tage |
| Niedrig | 90 Tage |

- **Exploit bekannt:** Die Frist halbiert sich.
- **Server extern erreichbar:** Die Frist halbiert sich noch einmal. Mit beiden Merkmalen bleibt
  ein Viertel, mindestens ein Tag.
- Tage und beide Faktoren (in Prozent) sind unter Verwaltung → Schwachstellen einstellbar;
  100 Prozent lässt die Frist unverändert.
- Ein offener Fund nach Ablauf der Frist ist **überfällig** und in den Listen so markiert.

**Extern erreichbar** ist ein Kennzeichen am Server: Server / Systeme → Server → „Bearbeiten“ →
„Extern erreichbar“ ja oder nein (seit 3.51.0 dort, vorher direkt auf der Seite des Servers). Die Serverliste dort hat dafür einen Filter. Das Kennzeichen wirkt nur
bei Rechnern, die einem Server des Portals zugeordnet sind.

## Zuordnung zum Server

Das Portal ordnet einen Rechner aus dem Security Center einem Server in „Server / Systeme“ zu, in
dieser Reihenfolge: vollständiger Name, Kurzname, IP-Adresse. Passt ein Kurzname oder eine Adresse
auf mehrere Server, bleibt der Rechner ohne Zuordnung („mehrdeutig“).

- Rechner ohne Gegenstück erscheinen trotzdem, mit dem Vermerk „nicht im Portal“. Das Portal
  legt für sie keinen Server an. Die Seite „Server“ filtert danach.
- Die Seite eines Servers in „Server / Systeme“ zeigt die Zahl seiner offenen Schwachstellen und
  verweist auf die Funde, wenn der Benutzer die Anwendung „Schwachstellen“ sieht. Hat der
  Server offene Funde, stehen sie dort im Reiter „Schwachstellen“: Zahl je Schweregrad und
  die 25 dringendsten mit Frist ([systeme.md](systeme.md), „Reiter anderer Anwendungen“).
- Die Zuordnung wird bei jedem Abruf neu gebildet.

## Rollen und API

- **Nur-Lesen** sieht alle Seiten und den Export. **Benutzer** dürfen zusätzlich „Jetzt abrufen“
  und „Verbindung prüfen“. Einstellungen ändert der Admin.
- Abruf von Hand und Probeabfrage stehen im Änderungsprotokoll.
- Lesende API, mit einem API-Token mit Leserecht für Schwachstellen ([api.md](api.md)):
  - `GET /api/v1/vulnerabilities/findings` – Funde; `state` (`open`, `fixed`), `remediation`
    (`automatic`, `manual`), `severity`, `q`, `limit`. Ohne die Ausgabe der Plugins.
  - `GET /api/v1/vulnerabilities/hosts` – Rechner mit der Zahl offener Funde je Schweregrad.

## Testskript für die API des Security Center

`deploy/skripte/securitycenter-test.ps1` (im Windows-Paket unter `skripte`, seit 3.8.0) stellt
dieselben Anfragen wie das Portal und zeigt, was zurückkommt. Es braucht das Portal nicht, liest
nur und läuft mit Windows PowerShell 5.1 oder PowerShell 7 auf jedem Rechner, der das Security
Center erreicht.

```powershell
.\securitycenter-test.ps1 -Url https://sc.example.org
```

- Die beiden Schlüssel fragt es verdeckt ab; sie stehen in keiner Ausgabe und keiner Datei.
- Es prüft der Reihe nach: Erreichbarkeit, Zertifikat und Anmeldung (mit Version, Benutzer und
  Rolle); offene Funde mit Gesamtzahl, Feldern und Zahl je Schweregrad; ob der Filter nach
  Schweregrad wirkt; die Werte von `exploitAvailable`; die vorkommenden Plugin-Familien (für
  die Regelliste „automatisch behoben“); behobene Funde; eine Hochrechnung für Seiten und
  Dauer eines vollen Abrufs.
- Ausgegeben werden Zahlen, Feldnamen und Namen von Plugin-Familien, keine Rechnernamen und
  keine Ausgaben von Plugins. `-ShowSample` zeigt zusätzlich einen Fund im Ganzen.
- `-MinSeverity`, `-Rows` (Stichprobe, Vorgabe 200), `-IncludeWas` und
  `-SkipCertificateCheck` entsprechen den Einstellungen im Portal.
- Ende mit 0: keine Auffälligkeit. 1: Auffälligkeiten, am Schluss aufgezählt. 2: keine
  Verbindung.

## Erster Abruf: was zu prüfen ist

Siehe „Bekannte Grenzen“ am Ende; das Testskript oben beantwortet die meisten Punkte vor dem ersten
Abruf.

## Messwerte und Grafana (seit 3.6.0)

Läuft das Monitoring des Portals, gehen die Schwachstellen als Messwerte an Prometheus. Das
Dashboard „Portal: Schwachstellen“ (`deploy/grafana/portal-schwachstellen.json`, Einrichtung in
`deploy/grafana/README.md`) zeigt daraus: offene Funde nach manueller und automatischer
Behebung, überfällige, behobene, die Zahlen je Schweregrad am ersten und am letzten Tag des
gewählten Zeitraums, den Verlauf, je Tag die neuen, geschlossenen und unveränderten Funde, die
Zählung je Server und die drei Listen „Manuelle
Behebung“, „Automatische Behebung“ und „Behoben“.

- **Zählungen sind vollständig:** `portal_system_vulnerabilities` und
  `portal_system_vulnerabilities_overdue` je Server, Schweregrad (`critical`, `high`, `medium`,
  `low`) und Behebung (`manual`, `auto`); `portal_vulnerabilities_fixed` je Schweregrad und
  Behebung.
- **Einzelne Funde nur bis zu einer Grenze:** Die Listen brauchen je Fund eine Reihe
  (`portal_vulnerability_due_timestamp_seconds`, `portal_vulnerability_fixed_timestamp_seconds`).
  Das Portal liefert höchstens so viele, wie unter Verwaltung → Schwachstellen eingestellt ist
  (Vorgabe 2000 je Zustand; 0 schaltet sie ab): bei den offenen die mit dem höchsten
  Schweregrad und der frühesten Frist, bei den behobenen die zuletzt behobenen.
  `portal_vulnerabilities_listed` nennt, wie viele es sind. Die vollständige Liste steht immer
  im Portal und im CSV-Export.
- **Der Verlauf beginnt mit dem Update auf 3.6.0** und reicht so weit zurück, wie Prometheus
  speichert. Die Kacheln „Starttag“ zeigen 0, wenn es am Anfang des gewählten Zeitraums noch
  keine Messwerte gab.
- **Neu, geschlossen, unverändert je Tag (seit 3.7.0):** Bei jedem Abruf vergleicht das Portal
  den neuen Stand der offenen Funde mit dem vorherigen. „Neu“ ist ein Fund, den der Abruf
  erstmals bringt; „geschlossen“ einer, den er nicht mehr als offen führt (behoben oder im
  Security Center entfallen); „unverändert“ sind die offenen Funde, die an dem Tag nicht neu
  waren. Gezählt wird je Schweregrad, mehrere Abrufe eines Tages zählen zusammen, der
  allererste Abruf ist der Ausgangsstand und zählt nicht als neu. Die Übersicht im Portal zeigt
  „Neu“ und „Geschlossen“ je Tag, das Dashboard drei Balkendiagramme
  (`portal_vulnerabilities_today`). Die Balken beginnen mit dem Update auf 3.7.0; Tage rechnet
  Prometheus in UTC, ein Abruf kurz nach Mitternacht Ortszeit steht deshalb beim Vortag.
- Das Portal liest den Stand für die Messwerte höchstens alle fünf Minuten neu aus seiner
  Datenbank; ein neuer Abruf erscheint in Grafana also mit bis zu fünf Minuten Verzug.
- Die Ausgabe der Plugins (Pfade) geht nicht an Prometheus.

## Wann abgerufen wird (seit 3.14.0)

Verwaltung → Schwachstellen, „Abrufen um (Uhrzeit)“: Vorgabe `06:00`. Mehrere Uhrzeiten stehen
mit Komma hintereinander, etwa `06:00, 14:00`. Bis 3.13 gab es stattdessen einen Abstand in
Stunden; damit hing der Zeitpunkt am letzten Abruf und war nicht vorherzusehen.

- Die Uhrzeit gilt in der Zeitzone der Anzeige (Verwaltung → Allgemein), auch über die
  Zeitumstellung hinweg.
- Der Abruf beginnt innerhalb einer Minute nach der Uhrzeit. Die Seite „Abrufe“ nennt den
  nächsten Termin.
- **„Jetzt abrufen“ verschiebt nichts:** Der nächste Abruf nach Plan bleibt bei der Uhrzeit.
- Lief das Portal zur Uhrzeit nicht, holt es den Abruf nach dem Start einmal nach.
- Scheitert ein Abruf, folgt der nächste Versuch zur nächsten Uhrzeit oder von Hand.

## Alarm: Abruf gelingt nicht (seit 3.8.0)

Läuft das Monitoring des Portals, meldet es die Warnung „SchwachstellenAbrufScheitert“, wenn
seit mehr als zwei Tagen kein Abruf aus dem Security Center gelang. Die Zahl der Tage steht
unter Verwaltung → Schwachstellen („Alarm, wenn kein Abruf gelang seit“), 0 schaltet den Alarm
ab.

- Gemessen wird ab dem letzten gelungenen Abruf; gab es noch keinen, ab dem ersten Versuch.
- Ohne eingetragene Adresse und Schlüssel gibt es keinen Alarm.
- Der Alarm geht von selbst weg, sobald wieder ein Abruf gelingt (mit bis zu fünf Minuten
  Verzug). Ziele und Quittieren wie bei allen Alarmen: [monitoring.md](monitoring.md).

## Alarm: neuer kritischer Fund (seit 3.72.0)

Bringt ein Abruf kritische Funde, die es vorher nicht gab, verschickt das Portal je Team
eine Sammelmeldung an alle, die den Bereich „Schwachstellen“ abonniert haben: Mein Konto →
Benachrichtigungen → „Neues Abonnement für“ → Schwachstellen, auf Wunsch mit einem Team
([benachrichtigungen.md](benachrichtigungen.md)). Ohne Abonnement geht nichts raus, und ohne
die Anwendung Monitoring gibt es weder Ziele noch Abonnements.

- **Kritisch** ist ein offener Fund mit dem Schweregrad Kritisch (4), wie ihn das Security
  Center liefert und die Listen ihn zeigen. Ob ein Exploit bekannt ist, zählt nicht.
- **Neu** ist er, wenn der Stand vor dem Abruf ihn nicht als kritisch führte. Dieser Stand ist
  der des letzten gelungenen Abrufs: Ein gescheiterter Abruf ändert ihn nicht. Wiedererkannt
  wird ein Fund an Rechner, Plugin, Port und Protokoll, wie bei „Neu“ in der Übersicht.
- Als neu gilt damit auch ein Fund, der von Hoch auf Kritisch steigt, und einer, der verschwand
  und wiederkommt, etwa nach einem Rückbau des Patches.
- **Der allererste Abruf meldet nichts**; er ist der Ausgangsstand. Nach dem Update auf 3.72.0
  ist der gespeicherte Stand der Vergleich: Der erste Abruf danach meldet nur, was seit dem
  letzten Abruf dazukam, nicht den Bestand.
- **Eine Meldung je Abruf und Team** mit der Zahl der Funde und der Server, den ersten
  zehn Funden (Server und Schwachstelle, nach Server geordnet, jeder mit Link zur Seite des
  Rechners), „… und N weitere“ und dem Link zur Liste der kritischen Funde je Reiter. Das
  Team ist das des zugeordneten Servers; Funde auf Rechnern ohne Zuordnung oder ohne
  Team stehen in einer eigenen Meldung „ohne Team“.
- **Kein Alarm**, wenn der Abruf scheitert oder nichts Neues bringt. Es gibt keine Erinnerung
  und keine Entwarnung; behobene Funde stehen in der Übersicht.
- Verschickt wird nach dem Speichern in einem eigenen Thread. Nimmt ein Ziel die Nachricht
  nicht an, steht das im Protokoll des Portals (ohne Adresse); der Abruf gilt trotzdem als
  gelungen, und einen zweiten Versuch gibt es nicht.
- „Jetzt abrufen“ meldet genauso wie der Abruf nach Plan.

## Noch nicht gebaut

- Weitere Alarme, etwa bei überfälligen Funden.
- Funde der Web-Anwendungs-Scans: Der Schalter ist da, geprüft ist er nicht.

## Bekannte Grenzen

Die Tests laufen gegen einen Nachbau der API (Beispielantworten aus der Doku des Herstellers). Von
Version und Konfiguration des Security Center hängen diese Punkte ab:

- **Rolle des Kontos:** ob die Leserolle für die Analyse „vulndetails“ genügt. Sonst meldet
  „Verbindung prüfen“ einen Fehler der Anmeldung oder der Berechtigung.
- **Filter nach Schweregrad** und der Aufbau der Antwort für behobene Funde: Stimmen die Zahlen
  der Übersicht mit denen im Security Center überein?
- **„Behoben am“:** Das Portal nimmt die letzte Sichtung des behobenen Fundes.
- **„Exploit bekannt“:** welche Werte das Feld `exploitAvailable` trägt.
- **Menge und Dauer:** Zahl der Funde ab Niedrig und Dauer eines Abrufs. Bei sehr vielen Funden
  den Schweregrad anheben oder die Zeitgrenze erhöhen.
- **Regelliste:** siehe „Automatisch oder manuell“.
