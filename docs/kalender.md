# Kalender des Portals

Die Seite `/calendar` zeigt in einem Monatsraster, was in den Anwendungen ein Datum hat. Sie
gehört zum Portal, nicht zu einer Anwendung. Der Kalender der Zertifikate
([zertifikate.md](zertifikate.md), „Kalender“) und der Kalender der Aufgaben
([aufgaben.md](aufgaben.md), „Zeitstrahl, Kalender und Auslastung“) bleiben daneben bestehen.

Einstieg: das Kalender-Symbol in der Leiste oben, auf jeder Seite. Es erscheint für Benutzer,
die mindestens eine der vier Anwendungen unten öffnen dürfen.

## Quellen

| Quelle (Knopf) | Anwendung | Eintrag | Tag des Eintrags | Klick führt zu |
|---|---|---|---|---|
| Zertifikate | Zertifikatsinventar | Zertifikat, ohne archivierte | Ablauf (`not_after`) in der Zeitzone der Anzeige | Detailseite des Zertifikats |
| Lizenzen und Zugänge | Lizenzen und Zugänge | Lizenz | Laufzeit bis (`ends_on`) | Seite der Lizenz |
| Lizenzen und Zugänge | Lizenzen und Zugänge | Zugang, ohne deaktivierte und verschwundene Konten | Ablauf (`expires_on`) | Seite des Zugangs |
| Wartung | Monitoring | Wartungsfenster (wiederkehrend), je Termin, ohne ausgesetzte | aus dem Plan gerechnet (Rhythmus, „Gültig ab“, „Gültig bis“) | Wartung → Wartungsfenster |
| Wartung | Monitoring | einmalige Wartung | Beginn (`starts_at`) | Wartung |
| Aufgaben | Aufgaben | nicht erledigte Aufgabe mit Fälligkeit | Fälligkeit (`due_on`) | Seite der Aufgabe |

- Lizenzen ohne Laufzeitende, Zugänge ohne Ablauf und Aufgaben ohne Fälligkeit haben kein Datum
  und stehen nicht im Kalender. Lizenzpools haben kein Datum.
- Wartungen tragen die Uhrzeit von Beginn und Ende und stehen am Tag des Beginns, auch wenn
  sie länger dauern. Sie gelten für einen Server, für ein Team oder für alle Server
  ([monitoring.md](monitoring.md), „Wartung für alle Server oder ein Team“).
- Einmalige Wartungen kommen aus dem Spiegel der Stummschaltungen, den das Monitoring bei
  jedem Abgleich mit dem Alertmanager nachführt (Tabelle `maintenance`). Der Kalender fragt den
  Alertmanager nicht selbst: Eine eben eingeplante Wartung erscheint nach dem nächsten
  Abgleich. Die Stummschaltungen der Wartungsfenster stehen dort auch; der Kalender zeigt
  jeden Termin eines Wartungsfensters nur einmal.
- Künftige Termine wiederkehrender Aufgaben stehen nicht im Kalender: Die Folgeaufgabe
  entsteht erst beim Erledigen. Der Kalender der Aufgaben zeigt sie vorausberechnet.

## Wer was sieht

- Eine Quelle gibt es nur, wenn ihre Anwendung eingeschaltet ist und der Benutzer sie öffnen
  darf (Verwaltung → Berechtigungen). Ohne eine einzige Quelle sagt die Seite das.
- Eine Einschränkung auf Teams gilt je Quelle wie in der Anwendung selbst: Zertifikate,
  Lizenzen, Zugänge und Aufgaben der eigenen Teams, Wartungen der eigenen Server.
  Wartungen für alle Server oder für ein Team sieht im Monitoring jeder mit Zugang,
  auch die eines fremden Teams; so auch hier.
- Die Seite ändert nichts. Was ein Klick öffnet, entscheidet die Anwendung dahinter.

## Bedienen

- **Quellen:** je Quelle ein Knopf über dem Raster, der sie aus- und wieder einblendet. Ob eine
  Quelle eingeblendet ist, zeigt das Kästchen im Knopf, nicht nur die Farbe.
- **Team:** Auswahl und „Anzeigen“. Zur Wahl stehen die gepflegten Teams und die
  der Einträge des Monats, für Eingeschränkte nur die eigenen. Wartungen für alle Server
  gehören zu jedem Team, eine Wartung eines Servers zu dessen Team.
- **Nur meine Aufgaben:** lässt von den Aufgaben nur die, für die der Benutzer verantwortlich ist oder
  an denen er mitwirkt. Zertifikate, Lizenzen, Zugänge und Wartungen bleiben, wie sie sind. Den
  Knopf gibt es nur, solange die Aufgaben eingeblendet sind.
- **Monat:** „Vormonat“, „Folgemonat“ und „Heute“.
- Alles steht in der Adresse und lässt sich als Lesezeichen merken:
  `/calendar?monat=2027-03&aus=wartung,aufgaben&team=Betrieb`. `aus` nennt die
  ausgeblendeten Quellen (`zertifikate`, `lizenzen`, `wartung`, `aufgaben`); `meine=1` steht für
  „Nur meine Aufgaben“.
- Jeder Eintrag trägt das Symbol und die Farbe seiner Anwendung; für Vorleser steht die Art
  davor („Zertifikat: …“). Die Legende steht unter dem Raster.
- Ein Tag zeigt drei Einträge, ab fünf klappen die übrigen unter „+ n weitere“ auf (ohne
  JavaScript, ein `<details>`).
- Schmal (bis 720 px) wird aus dem Raster eine Liste der Tage mit Einträgen.

## Kalender-Abo (ICS)

Der Knopf „Im eigenen Kalender abonnieren“ (mit Abo: „Kalender-Abo verwalten“) erzeugt einen
persönlichen Link der Form `/kalender/alle/<Schlüssel>.ics`. Er verhält sich wie das Abo der
Zertifikate ([zertifikate.md](zertifikate.md), „Kalender“): ohne Anmeldung, einmal angezeigt,
gespeichert nur als SHA-256, ein Link je Benutzer, geliefert mit den Rechten im Moment des
Abrufs, 404 für gesperrte Konten. Beide Abos bestehen nebeneinander und haben eigene Schlüssel.

- Das Abo trägt alle Quellen, die der Benutzer beim Abruf öffnen darf. Die Filter der Seite
  wirken nicht von selbst auf das Abo; der Link nimmt sie als Zusatz an (siehe
  „Filter am Link“). Darf er keine Quelle mehr öffnen, antwortet der Link mit 404.
- Zeitraum: Einträge von 90 Tagen zurück bis zwei Jahre voraus; Termine der Wartungsfenster
  von 7 Tagen zurück bis 90 Tage voraus, weil sie sich ohne Ende wiederholen.
- Jeder Eintrag ist ein ganztägiger Termin. Bei Wartungen steht die Uhrzeit im Titel
  („Wartungsfenster 22:00–00:00: srv-app-01“).
- Jeder Termin trägt die Adresse seines Objekts im Portal: als Eigenschaft `URL` und zusätzlich als
  letzte Zeile der Beschreibung („Im Portal öffnen: https://…“). Das gilt auch für das Abo der
  Zertifikate. Siehe „Link im Termin“.
- „Kalender-Abo: Link erzeugen“ und „Kalender-Abo: beenden“ stehen mit dem Ziel „Portal: alle
  Termine“ im Änderungsprotokoll.
- Die Tabelle `calendar_feeds` kennt die Kalender `zertifikate` und `alle`.

### Filter am Link

Der Link des Abos „alle“ nimmt einen Zusatz an. Derselbe Link lässt sich so mehrfach
abonnieren, und das Kalenderprogramm führt je Thema einen eigenen Kalender mit eigenem Namen
und eigener Farbe. Es bleibt bei einem Schlüssel je Benutzer: „Neuen Link erzeugen“ und „Abo
beenden“ gelten für alle diese Kalender zusammen.

| Zusatz | Wirkung | Beispiel |
|---|---|---|
| `nur` | nur diese Quellen, mehrere mit Komma | `…/kalender/alle/<Schlüssel>.ics?nur=lizenzen` |
| `aus` | alle Quellen außer diesen, wie auf der Seite | `…ics?aus=wartung,aufgaben` |
| `team` | nur dieses Team, Regel wie auf der Seite | `…ics?nur=zertifikate&team=Betrieb` |
| `meine=1` | von den Aufgaben nur die eigenen (verantwortlich oder mitwirkend) | `…ics?nur=aufgaben&meine=1` |

Kennungen der Quellen: `zertifikate`, `lizenzen`, `wartung`, `aufgaben`.

- **Ein Filter engt nur ein.** Zuerst gelten die Rechte des Benutzers beim Abruf (Zugang zur
  Anwendung, Einschränkung auf Teams), dann der Filter. Wer die Anwendung „Lizenzen und
  Zugänge“ nicht öffnen darf, bekommt auch mit `nur=lizenzen` nichts.
- `nur` hat Vorrang: Kommt es zusammen mit `aus`, zählt `aus` nicht. Groß- und
  Kleinschreibung und Leerzeichen spielen keine Rolle, unbekannte Kennungen fallen weg. Von
  `nur` und `aus` werden je 200 Zeichen gelesen, von `team` 100.
- `meine=1` wirkt nur auf die Aufgaben, die anderen Quellen bleiben im Abo. Schließen `nur` oder
  `aus` die Aufgaben aus, ändert es nichts. Wer mitwirkt, bekommt eine Aufgabe nur, wenn er ihr
  Team sehen darf.
- **Leeres Ergebnis:** Bleibt nach `nur` keine bekannte, erlaubte Quelle übrig, oder ist das
  Team unbekannt oder gehört es nicht zu den eigenen, antwortet der Link mit einem
  leeren, gültigen Kalender (HTTP 200), nicht mit 404. Ein Kalenderprogramm behält das Abo
  so, und es füllt sich wieder, sobald es Einträge gibt oder das Recht zurückkommt. 404
  bleibt den Fällen vorbehalten, in denen der Link selbst nichts mehr gilt: falscher oder
  ersetzter Schlüssel, gesperrtes Konto, keine einzige Quelle mehr. Ein fremdes Team
  ist dabei von einem falsch geschriebenen nicht zu unterscheiden; auch Wartungen für alle
  Server stehen dann nicht im Kalender.
- **Name des Kalenders** (`X-WR-CALNAME`): ohne Filter „Portal: alle Termine“; mit Filter auf
  Quellen deren Titel, etwa „Portal: Lizenzen und Zugänge“ oder „Portal: Zertifikate,
  Wartung“; mit `meine=1` „Portal: Meine Aufgaben“, ohne Filter auf Quellen „Portal: alle Termine,
  nur meine Aufgaben“; mit Team zusätzlich in Klammern, etwa „Portal: Zertifikate (Betrieb)“. Mit
  `nur` nennt der Name die verlangten Quellen, auch wenn eine davon gerade nicht geöffnet
  werden darf; er bleibt damit gleich, wenn sich Rechte ändern. Ohne Quelle heißt der
  Kalender „Portal: keine Quelle“, ohne bekanntes Team „… (unbekanntes Team)“.
  Der Name entsteht nur aus den Titeln der Quellen und der im Portal bekannten Schreibweise
  des Teams, nie aus der Eingabe. Ob ein Kalenderprogramm den Namen übernimmt und einen
  später geänderten nachzieht, entscheidet das Programm.
- Der Dateiname der Antwort folgt dem Filter und besteht nur aus festen Kennungen:
  `alle.ics`, `alle-lizenzen.ics`, `alle-zertifikate-wartung.ics`, `alle-aufgaben-meine.ics`, mit Team
  `…-team.ics` (bei anderer Bezeichnung für ein Team deren Wort), ohne Quelle `alle-leer.ics`.
- Das Abo der Zertifikate (`/kalender/zertifikate/…`) kennt keine Filter; ein Zusatz ändert
  dort nichts.

**In der Oberfläche:** Die Seite, die den Link nach „Abo-Link erzeugen“ einmal zeigt, führt
darunter je Quelle, die der Benutzer öffnen darf, einen fertigen Link zum Kopieren
(`…?nur=<Kennung>`), dazu „Meine Aufgaben“ (`…?nur=aufgaben&meine=1`). Wer den Link von der Seite des Kalenders mit gesetzten Filtern erzeugt,
bekommt dazu „Abo für die aktuelle Ansicht“ (`…?aus=…&team=…`); ein Eingeschränkter nur für
ein eigenes Team. Wer schon ein Abo hat, sieht seinen Link nicht noch einmal: Unter
„Kalender-Abo verwalten“ steht, wie der Zusatz heißt, und „Neuen Link erzeugen“ zeigt die
fertigen Links (der alte Link wird damit ungültig).

### Link im Termin (Outlook)

Jeder Termin trägt die Adresse seines Objekts als Eigenschaft `URL` (RFC 5545, 3.8.4.6).
Outlook wertet sie nicht aus: Die Beschreibung von Microsoft, wie Outlook und Exchange
iCalendar umsetzen (MS-OXCICAL,
[Übersicht der Eigenschaften](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcical/74d3bf60-f30d-4fca-84d3-cfd04da8e627)),
führt unter den Eigenschaften eines Termins (Abschnitt 2.1.3.1.1.20) kein `URL`. `DESCRIPTION`
dagegen wird als Text des Termins übernommen
([Abschnitt 2.1.3.1.1.20.11](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcical/1b69f2ac-8f12-49b9-b91c-b7b44b89b451)).
Die Adresse steht deshalb zusätzlich als letzte Zeile in der Beschreibung („Im
Portal öffnen: https://…“). Ein Klick darauf öffnet das Portal im Browser, bei Bedarf mit der
Anmeldung davor.

- Voraussetzung ist eine absolute Adresse: `BASE_URL` oder, ohne sie, die Adresse, unter der
  das Kalenderprogramm das Abo abruft.
- Nicht belegt, sondern Annahme: dass Outlook eine Adresse im Text eines abonnierten Termins
  als anklickbaren Link darstellt. Das kann von der Fassung abhängen (klassisch, neu, Web,
  Telefon) und ist mit einem echten Outlook zu prüfen; im Zweifel lässt sich die Adresse aus
  dem Text kopieren.
- Eine HTML-Fassung der Beschreibung (`X-ALT-DESC`, MS-OXCICAL 2.1.3.1.1.20.27) setzt das
  Portal nicht: Sie ist nicht genormt, und ob die Fassungen von Outlook sie bei einem Abo
  auswerten, ist nicht geprüft.

## Grenzen

- Der Kalender zeigt nur Daten, die das Portal gespeichert hat. Er fragt weder den
  Alertmanager noch Azure DevOps ab; Tickets stehen nicht darin.
- Die Dringlichkeit eines Ablaufs (Warnfrist, kritisch) zeigt weiter die jeweilige Anwendung.
