# Berichte

Anwendung unter `/reports/`: die Kennzahlen aller Anwendungen für einen Monat oder eine
Kalenderwoche, dazu ein Schwachstellenbericht und ein Ticketbericht. Jeder Bericht lässt sich als
PDF speichern. Die Anwendung liest die Zahlen der anderen Anwendungen; schreiben lässt sich nur
die [Anmerkung](#anmerkung) zu einem Bericht.

| Reiter | Adresse | Wer ihn sieht |
|---|---|---|
| Übersicht | `/reports/` | jeder mit Zugriff auf Berichte |
| Schwachstellen | `/reports/schwachstellen` | zusätzlich Zugriff auf die Anwendung Schwachstellen |
| Tickets | `/reports/tickets` | zusätzlich Zugriff auf die Ticket-Übersicht |
| Management-Summary | `/reports/zusammenfassung` | jeder mit Zugriff auf Berichte |

## Wer was sieht

- **Zugriff auf Berichte** vergibt ein Admin je Benutzer wie bei jeder Anwendung (Verwaltung →
  Benutzer oder Berechtigungen). „Nur-Lesen“ sieht die Berichte mit ihren Anmerkungen und lädt
  sie als PDF; „Benutzer“ schreibt, ändert und löscht dazu Anmerkungen.
- **Was ein Bericht zeigt, folgt den Rechten an den Anwendungen:** Jeder sieht nur die
  Anwendungen, die eingeschaltet sind und die er öffnen darf. Wer nur Monitoring und die
  Ticket-Übersicht hat, sieht Verfügbarkeit und Tickets, sonst nichts. Admins sehen alles. Eine
  eigene Einstellung dafür gibt es nicht.
- Personen kommen in keinem Bericht vor; nur unter einer Anmerkung steht, wer sie geschrieben hat.

## Zeitraum

- **Monat** oder **Woche** (Montag bis Sonntag, ISO-Kalenderwoche), wählbar sind die letzten
  zwölf. Ohne Angabe gilt der laufende Monat.
- Im Kopf: „Monat | Woche“, Pfeile für früher und später, dazwischen ein Aufklappmenü der letzten
  zwölf. „Woche“ führt von einem Monat in die Woche, in der er endet, „Monat“ von einer Woche in
  den Monat, in dem sie endet.
- Ein laufender Zeitraum endet heute und ist als „läuft noch“ gekennzeichnet.
- Die Adresse enthält den Zeitraum (`?month=2026-11`, `?week=2026-W48`) und lässt sich
  weitergeben; die Reiter nehmen ihn mit.

## Team und Abonnement

- **Team:** Übersicht, Schwachstellenbericht und Management-Summary lassen sich auf ein Team
  eingrenzen. Der Bericht zeigt dann, was jemand sähe, der nur dieses Team sehen darf: ohne
  Verläufe, die das Portal nur für alle zusammen festhält, und ohne Tickets, denn die haben kein
  Team. Der Ticketbericht hat deshalb keinen Filter. Die Adresse enthält das Team (`&team=…`).
- **Abonnieren** führt zu Mein Konto → Benachrichtigungen, Abschnitt „Berichte“
  ([benachrichtigungen.md](benachrichtigungen.md)): jeder Bericht wöchentlich oder monatlich als
  Nachricht. Das geht nur mit eingeschaltetem Monitoring, weil die eigenen Ziele dort liegen.

## Anmerkung

Zu jedem Bericht gehört je Zeitraum und Teamfilter eine Anmerkung: ein von Hand geschriebener Text,
etwa warum eine Zahl gestiegen ist. Sie steht oben im Bericht, mit Name und Zeitpunkt der letzten
Änderung.

- **Schreiben, ändern, löschen** darf, wer in der Anwendung Berichte „Benutzer“ ist. Alle mit
  dieser Rolle bearbeiten dieselbe Anmerkung. Hat sie inzwischen jemand anderes geändert, weist das
  Portal das Speichern ab und zeigt beide Fassungen.
- **Reiner Text**, höchstens 1000 Zeichen; Zeilenumbrüche bleiben.
- **Lesen** kann sie jeder, der den Bericht öffnen darf. In der Übersicht und der
  Management-Summary sind das auch Personen ohne Zugriff auf alle Anwendungen: Der Text gehört zum
  Bericht, nicht zu einer Anwendung.
- **Eingeschränkte** sehen und schreiben nur Anmerkungen zu ihren eigenen Teams. Die Anmerkung zum
  Bericht über alle Teams sehen sie nicht; der Ticketbericht kennt nur diese.
- **PDF:** Die Anmerkung steht in der Druckansicht jedes Berichts und in der PDF-Datei der
  Management-Summary, auch in der am Abo. Die Nachricht eines Abos enthält sie nicht.
- Monat und Woche, die einzelnen Berichte und jeder Teamfilter haben je eine eigene Anmerkung.
  Gelöscht wird sie nur von Hand; in der Oberfläche erreichbar sind die letzten zwölf Monate und
  Wochen. Wird ein Team umbenannt, folgt sie dem neuen Namen, sofern der dort noch keine hat.
- Das Änderungsprotokoll nennt „Anmerkung zum Bericht speichern“ und „Anmerkung zum Bericht
  löschen“ mit Bericht, Zeitraum und Team, nicht den Text.

## Übersicht

Jede Anwendung steht genau einmal da.

**Das Wichtigste:** Anwendungen mit einem Verlauf im Zeitraum, je eine Kachel mit großer Zahl,
der Veränderung in Worten, der Linie und den übrigen Zahlen der Anwendung.

| Kachel | Große Zahl | Wertung | Weitere Zahlen |
|---|---|---|---|
| Reifegrad (Server / Systeme) | Durchschnitt am Ende | höher ist besser | Stufen gut, mittel, schwach; Server im Portal |
| Schwachstellen | offen, kritisch und hoch, am Ende | weniger ist besser | unverändert offen, neu / geschlossen |
| Verfügbarkeit (Monitoring) | alle Server über den ganzen Zeitraum, ohne Wartungszeiten | keine | bis zu drei Server unter 100 %, niedrigster zuerst |
| Tickets (Ticket-Übersicht) | liegengeblieben am Ende | weniger ist besser | Termin überschritten, nicht zugewiesen, offen, abgeschlossen |

**Weitere Anwendungen:** ohne Verlauf, je eine Karte mit Zahlen.

| Anwendung | Zahlen |
|---|---|
| Zertifikatsinventar | Bestand, abgelaufen, laufen in 30 Tagen ab, neu aufgenommen |
| Firewall-Management | Regeln, neu angelegt |
| Tickets | über das Portal angelegte Aufgaben |
| AD-Berechtigungen | Aufträge |
| AD-Gruppen-Wächter | beobachtete Gruppen, hinzugekommen / entfernt |

Gibt es für eine der vier oberen Anwendungen im Zeitraum keinen Stand, steht sie unten mit dem
Hinweis darauf.

So liest man die Kacheln (steht auch eingeklappt am Ende jeder Seite):

- **„Besser“, „Schlechter“, „Unverändert“** vergleicht den ersten mit dem letzten Tag des
  Zeitraums, für den es einen Stand gibt. Das Wort steht da, die Farbe kommt nur dazu. Bei der
  Verfügbarkeit gibt es keine Wertung: Die Zahl gilt für den ganzen Zeitraum, die Linie zeigt
  die einzelnen Tage.
- **Die Linien beginnen nicht bei null.** Sie reichen vom niedrigsten bis zum höchsten Wert;
  beide stehen darunter, Datum und Wert des ersten und letzten Tages an den Enden. Steht die
  Maus über der Linie, zeigt der Browser Tag und Wert.
- **Der Bericht zeigt, was gespeichert ist.** Verläufe gibt es erst, seit die jeweilige
  Anwendung sie festhält.
- **Bestandszahlen zum Stichtag:** Server, Zertifikate (Bestand, abgelaufen, bald ablaufend),
  Firewall-Regeln mit ihrer Portprüfung und beobachtete Gruppen hält das Portal stündlich fest,
  der letzte Stand des Tages bleibt. Ein vergangener Zeitraum zeigt den letzten Stand darin und
  nennt dessen Datum, der laufende zählt live. Gibt es im Zeitraum keinen Stand, sagt der Bericht
  das und zeigt die heutigen Zahlen mit dem Zusatz „heute“. Die Stände bleiben 400 Tage.
- **Je Team:** Den Bestand hält das Portal auch je Team fest, dazu den Reifegrad. Die Zahl über
  alle zählt es eigens, nicht als Summe der Teams. Wird ein Team umbenannt, folgen seine Stände.

## Schwachstellenbericht

Ein eigener Bericht nur für die Schwachstellen, mit eigenem PDF.

- **Tabelle je Schweregrad:** offen zu Beginn und am Ende, davon unverändert, Änderung, neu und
  geschlossen (aus den Abrufen), erstmals gesehen und behoben (aus den Funden).
- **Davon unverändert:** Funde, die schon vor dem Zeitraum zum ersten Mal gesehen
  wurden und am Ende noch offen sind. Grundlage ist die erste Sichtung je Fund (eine
  Schwachstelle auf einem Server), wie der Scanner sie meldet; in der Anwendung Schwachstellen
  steht sie als Spalte „Erste Sichtung“.
- **Wie lange offen:** die am Ende offenen Funde je Schweregrad nach Alter seit
  der ersten Sichtung: unter 30 Tage, 30 bis 90 Tage, über 90 Tage. Funde ohne Datum stehen in
  einer eigenen Spalte, wenn es welche gibt.
- **Verlauf:** kritisch und hoch, alle offenen Funde, je mit der Veränderung in Worten.
- **Am weitesten verbreitet:** die zehn kritischen und hohen Schwachstellen mit den meisten
  betroffenen Hosts.
- **Am stärksten betroffene Hosts:** die zehn Hosts mit den meisten kritischen und hohen
  Funden.

Die beiden Ranglisten zeigen den heutigen Stand und lassen akzeptierte Funde weg.

„Davon unverändert“ und „Wie lange offen“ stammen aus den Funden, „Beginn“ und „Ende“ aus den
Tagesständen; die Summen können voneinander abweichen. Für einen zurückliegenden Zeitraum gilt
als am Ende offen, was heute offen ist oder erst danach behoben wurde. Behobene Funde löscht
die Anwendung nach `VULN_KEEP_FIXED_DAYS` (Vorgabe 90 Tage); für ältere Zeiträume fallen beide
Zahlen deshalb zu niedrig aus. Der Schweregrad ist der heutige.

## Ticketbericht

Je Projekt eine Tabelle: jeder Status mit seiner Kategorie, Bestand zu Beginn und am Ende des
Zeitraums (erster und letzter Tag mit einem Stand), Änderung, die Summe „offen“ und die Zahl der
im Zeitraum abgeschlossenen Tickets. Die Status stammen je Projekt aus Azure DevOps; wie gezählt
wird, steht unter [Ticket-Übersicht](ticket-uebersicht.md).

## Management-Summary

Eine Seite für die Leitung: je Bereich eine Ampel, die Veränderung und Sätze, die aus festen
Regeln entstehen. Es schreibt kein Sprachmodell mit. Wie die
Übersicht zeigt sie nur Bereiche, deren Anwendung der Benutzer öffnen darf.

| Bereich | Handeln | Beobachten | In Ordnung |
|---|---|---|---|
| Schwachstellen | ein kritischer Fund offen | ein hoher Fund offen | keiner von beiden |
| Zertifikate | eines im Inventar abgelaufen | eines läuft in den 30 Tagen nach dem Zeitraum ab | sonst |
| Verfügbarkeit | unter 99 % | 99 bis unter 99,9 % | ab 99,9 % |
| Reifegrad | Durchschnitt unter 70 % | 70 bis unter 90 % | ab 90 % |
| Tickets | eines mit überschrittenem Termin | eines liegengeblieben | sonst |
| Firewall | – | die Portprüfung findet einen Port geschlossen oder kann nicht prüfen | sonst |

- **„Keine Daten“**, wenn es für den Bereich nichts Gespeichertes gibt (keine Zertifikate, keine
  Messwerte, noch keine Portprüfung). Die **Gesamtampel** ist die schlechteste der Bereiche;
  „Keine Daten“ zählt dabei nicht.
- **Offene Funde** zählen wie im Schwachstellenbericht: am Ende des Zeitraums offen, ohne
  akzeptierte. Grenzen von Reifegrad und Verfügbarkeit sind dieselben wie in den Anwendungen
  (Reifegrad 90/70 wie Server / Systeme); alle sind Setzungen, keine Messungen.
- **Trend:** Schwachstellen, Reifegrad und Tickets vergleichen den ersten mit dem letzten Tag des
  Zeitraums wie die Übersicht, die Verfügbarkeit den Zeitraum mit dem davor (Vorwoche,
  Vormonat). Zertifikate und Firewall zeigen den Bestand am Ende des Zeitraums, im laufenden den
  von jetzt.
- **Team:** Der Filter zeigt Funde, Verfügbarkeit, Reifegrad und Regeln der Server dieses
  Teams und seine Zertifikate. Den Reifegrad je Team gibt es für Tage, an denen das Portal ihn
  festgehalten hat. Tickets entfallen mit einem Hinweis: Azure DevOps führt sie je Projekt, ein
  Team haben sie nicht. Eingeschränkte sehen ohnehin nur ihre Teams; für sie entfällt der
  Trend der Schwachstellen, mit Hinweis, auch im PDF und im Abo. Ebenso zeigen ihnen der Monats-
  und Wochenbericht und der Schwachstellenbericht keine Verläufe der Schwachstellen und keine
  Zahlen aus deren Tagesständen (Beginn, Ende, neu, geschlossen), denn die zählen über alle Teams. Die Zahlen aus
  ihren eigenen Funden bleiben ([betrieb.md](betrieb.md#auf-teams-einschränken)).
- **PDF-Datei:** „PDF-Datei“ lädt die Summary als PDF, die das Portal selbst erzeugt
  (`/reports/zusammenfassung.pdf`, Standardschrift Helvetica, A4). Dieselbe Datei hängt am Abo.

## Als PDF speichern

Der Knopf „Als PDF speichern“ öffnet den Druckdialog des Browsers; dort als Ziel „Als PDF
speichern“ wählen. Das Drucklayout ist für A4 gemacht: hell (auch im dunklen oder grauen
Design), ohne Leiste, Reiter und Knöpfe, zwei Spalten, Kacheln und Karten bleiben auf einer
Seite, mit Seitenzahlen, wo der Browser sie unterstützt. Eine eigene PDF-Datei erzeugt das
Portal nur für die Management-Summary.
