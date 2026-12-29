# Ticket-Übersicht

Anwendung unter `/ticketboard/`: Tickets in Azure DevOps, die zu lange unverändert
sind oder deren Termin vorbei ist. Nur lesend gegenüber Azure DevOps; sie verschickt nichts.

## Was die Seite zeigt

Oben stehen auf jedem Reiter dieselben zwei Blöcke:

- **Kennzahlen:** Tickets, liegengeblieben, Termin überschritten, ohne Termin, nicht
  zugewiesen, am längsten unverändert. Ein Klick filtert die Liste und öffnet den Reiter Tickets.
- **Filter:** Projekt, Ansicht, Priorität, Titel oder Nummer. Die Adresse der Seite enthält die
  Filter und den Reiter und lässt sich weitergeben. Beim Wechsel des Reiters bleibt der Filter.
  Auf Status, Verlauf und Durchlaufzeit steht nur das Projekt, weil nur es dort wirkt.
- **CSV exportieren:** die gefilterte Liste, Semikolon und UTF-8 mit BOM für Excel.

Darunter der gewählte Reiter:

| Reiter | Adresse | Inhalt |
|---|---|---|
| Tickets | `/ticketboard/` | die längsten unveränderten zuerst. **Die Nummer öffnet das Ticket** in Azure DevOps in einem neuen Tab. Seiten zu je 100 Tickets, der Export enthält alle. Nach dem Blättern steht die Liste oben im Fenster. |
| Projekte | `?tab=projekte` | die Kennzahlen je Projekt; der Name zeigt die Tickets des Projekts |
| Status | `?tab=status` | Bestand aller Tickets je Status, siehe „Tickets je Status“ unten |
| Verlauf | `?tab=verlauf` | liegengebliebene Tickets je Tag als Linie, höchstens 90 Tage, darunter die Werte als Tabelle |
| Durchlaufzeit | `?tab=durchlaufzeit` | Tage von der Anlage bis zum Abschluss je Monat und Projekt, dazu das Alter der offenen Tickets, siehe „Durchlaufzeit“ unten |
| Personen | `?tab=personen` | nur mit der Rolle „Benutzer“ oder als Leitung eines Teams: siehe „Personen: nur auf Abruf“ unten |

## Wann ein Ticket in der Übersicht steht

Ein Ticket steht da, wenn es offen ist und eines davon zutrifft:

| Merkmal | Bedeutung |
|---|---|
| liegengeblieben | Tage ohne Änderung erreichen die Frist seiner Priorität |
| Termin überschritten | das Terminfeld liegt in der Vergangenheit |

„Ohne Termin“ und „nicht zugewiesen“ sind zusätzliche Markierungen an diesen Tickets.

- **Frist:** je Priorität einstellbar, z. B. `Hoch=7`. Ohne Priorität oder mit einer, die nicht
  aufgeführt ist, gilt die „Frist ohne Priorität“.
- **Terminfeld:** das Fälligkeitsfeld der Anbindung Azure DevOps (Verwaltung → Anbindungen).
  Ist keins eingetragen oder gibt es das Feld in der Sammlung nicht, entfallen „Termin
  überschritten“ und „ohne Termin“.
- **Nicht enthalten:** Tickets in einem ausgenommenen Zustand oder Typ und Tickets mit dem
  ausgenommenen Tag.

## Tickets je Status

Der Reiter „Status“ zeigt den **Bestand aller Tickets**, nicht nur der
liegengebliebenen.

- **Status je Projekt aus Azure DevOps:** Je Projekt liest der Abruf die Arbeitselementtypen
  und deren Zustände mit ihrer Kategorie (vorgeschlagen, in Arbeit, gelöst, abgeschlossen,
  entfernt). Nichts davon ist eingestellt oder fest verdrahtet.
- **Gezählt** werden dieselben Typen wie in der Liste (ohne die ausgenommenen), je Zustand
  mit einer Abfrage, die nur Nummern liefert.
- **Ohne gewähltes Projekt:** je Projekt die Summe je Kategorie und „offen“ (alles außer
  abgeschlossen und entfernt). **Mit Projekt:** jeder Zustand mit heute, vor 7 und vor 30
  Tagen und einer kleinen Linie der letzten 30 Tage.
- **Abgeschlossen je Tag:** Tickets in einem abgeschlossenen Zustand, deren Zustand an diesem
  Tag zuletzt wechselte. Jeder Abruf zählt die letzten sieben Tage neu.

Grenzen:

- Azure DevOps liefert je Abfrage höchstens 20000 Treffer; ein Zähler an dieser Grenze steht
  als „20000 oder mehr“.
- Gibt es in der Sammlung das Feld für den Zustandswechsel nicht, zählt „abgeschlossen“ über
  das Änderungsdatum; der Bericht sagt das dazu.
- Ein Ticket, das abgeschlossen und später wieder geöffnet wurde, zählt nicht als
  abgeschlossen.
- Ohne eingestellte Projekte zählt der Abruf alle Projekte, die das Zugriffstoken sieht; das
  sind je Projekt mehrere Abfragen.
- Scheitert ein Projekt, bleibt sein letzter Stand, und der Grund steht unter „Stand“.

Den Bericht je Monat oder Woche gibt es unter [Berichte](berichte.md) („Ticketbericht“).

## Durchlaufzeit

Der Reiter „Durchlaufzeit“ zeigt, wie viele Tage zwischen der Anlage und dem Abschluss eines
Tickets lagen, nach dem Monat des Abschlusses: alle Projekte zusammen oder das gewählte.

- **Anzahl, Median, 85-%-Wert:** Der Median ist die Mitte (die Hälfte war schneller). Der 85-%-Wert
  ist die Dauer, die 85 von 100 Tickets nicht überschritten haben. Beides steht mit einer
  Nachkommastelle da.
- **Wenig aussagekräftig** steht an einem Wert aus weniger als 5 Tickets. Er bleibt sichtbar; die
  Linie über der Tabelle lässt solche Monate weg.
- **Zeitraum:** der laufende Monat und die zwölf davor. Der erste Abruf liest die letzten sieben
  Tage, danach holt jeder Abruf ältere Abschlüsse in Schritten von 31 Tagen nach, das am wenigsten
  weit gelesene Projekt zuerst: höchstens 60 Abfragen und rund 5000 Tickets je Abruf. Bis dahin
  nennt die Seite den Tag, ab dem der Stand vollständig ist.
- **Alter der offenen Tickets:** je Projekt die Zahl der offenen Tickets, seit deren Anlage bis 30,
  31 bis 90, 91 bis 180, 181 bis 365 oder mehr als 365 Tage vergangen sind. Dafür stellt jeder
  Abruf je Projekt fünf Abfragen, die nur Nummern liefern.
- **CSV je Projekt und Monat:** eine Zeile je Projekt und Monat, mit den Hinweisen.
- **Keine Personen:** Gelesen werden nur Nummer, Anlage und Abschluss. Eine Auswertung je Person
  gibt es nicht, auch nicht auf Abruf.

Gezählt werden dieselben Typen wie auf dem Reiter Status. Als Abschluss gilt der letzte Wechsel in
einen abgeschlossenen Zustand. Grenzen:

- Fehlt in der Sammlung das Feld für den Zustandswechsel, gilt die letzte Änderung als Abschluss;
  die Seite sagt das.
- Wechselt ein Ticket von einem abgeschlossenen Zustand in einen anderen, zählt der letzte Wechsel.
- Ein wieder geöffnetes Ticket fällt heraus, wenn sein Abschluss im Zeitraum liegt, den der Abruf neu
  liest (sieben Tage). Ein älterer Abschluss bleibt gezählt, bis das Ticket erneut abgeschlossen
  ist.
- Ändern sich die ausgenommenen Typen oder das Feld für den Abschluss, beginnt das Sammeln je
  Projekt von vorn.

## Was gespeichert wird und was nicht

Der Stand kommt aus einem **Abruf im Hintergrund** (Vorgabe alle 360 Minuten) oder über „Jetzt
abrufen“. Auch dieser läuft im Hintergrund: Die Seite meldet „Der Abruf läuft im Hintergrund“,
zeigt bis zum Ende „Gerade läuft ein Abruf.“ und das Ergebnis beim nächsten Laden unter „Stand“.

| Gespeichert | Nicht gespeichert |
|---|---|
| Nummer, Titel, Projekt, Typ, Zustand, Priorität, Datumswerte | Name, Konto, Mailadresse der zugewiesenen Person |
| ob ein Ticket zugewiesen ist (ja/nein) | wem es zugewiesen ist |
| je Tag und Projekt drei Zahlen für den Verlauf (400 Tage) | |
| je Tag, Projekt und Status eine Zahl, je Tag und Projekt die Zahl der abgeschlossenen (400 Tage) | |
| je abgeschlossenem Ticket Nummer, Projekt, Tag des Abschlusses und Dauer in Tagen (zwölf volle Monate und der laufende) | Titel, Bearbeiter und Ersteller dieser Tickets |
| je Projekt und Altersstufe die Zahl der offenen Tickets (nur der letzte Stand) | |

Jeder Abruf ersetzt den Stand der Tickets ganz. Scheitert er, bleibt der alte Stand, und die Seite nennt
den Grund.

## Personen: nur auf Abruf

Name, Konto und Mailadresse der Zugewiesenen liest die Anwendung erst über **„Personen
anzeigen“**, live aus Azure DevOps und nur für die gerade gefilterten Tickets (höchstens 2000
je Abruf). Die Angaben stehen in dieser einen Antwort und werden nicht gespeichert.

- **Wer darf das:** die Rolle „Benutzer“ in dieser Anwendung (Verwaltung → Berechtigungen) und
  wer ein Team leitet. „Nur-Lesen“ sieht sonst Zahlen und Tickets, aber weder den Knopf noch eine
  Person.
- **Danach möglich:** Filter „Nur Person“ (Teil von Name, Konto oder Mailadresse), Kennzahlen
  je Person, „CSV mit Personen exportieren“.
- **„Nur ohne E-Mail-Adresse“** zeigt nur Personen, bei denen Azure DevOps keine
  Adresse nennt, und ihre Tickets. Nicht zugewiesene Tickets gehören nicht dazu. Lassen sich die
  Adressen gar nicht lesen, wirkt der Filter nicht, und die Seite sagt es.
- **„Alle Personen abfragen“** liest die Personen aller Tickets der Übersicht, egal
  was oben gefiltert ist, höchstens 20000 Tickets. Den Knopf haben Admins und wer ein Team
  leitet (Verwaltung → Benutzer, Haken „Leitung“). Gemeint sind die Zugewiesenen dieser Tickets,
  nicht alle Konten in Azure DevOps. Bei vielen Tickets dauert der Abruf entsprechend länger.
- **Protokoll:** Jeder Abruf und jeder Export mit Personen steht im Änderungsprotokoll, mit
  Anzahl und Filter, ohne Namen.
- **Mailadresse:** kommt aus der Identität in Azure DevOps. Das Zugriffstoken braucht dafür
  zusätzlich den Scope **„Identity (Read)“**. Fehlt er, zeigt die Seite Name und Konto und
  sagt, was fehlt.

## Einrichtung

1. **Anbindung:** Adresse und Zugriffstoken stehen unter Verwaltung → Anbindungen, Abschnitt
   „Azure DevOps“. Scopes des Tokens: „Work Items (Read)“, „Project and Team (Read)“, für
   Mailadressen „Identity (Read)“. Das Fälligkeitsfeld dort ist das Terminfeld der Übersicht.
2. **Verwaltung → Ticket-Übersicht:**

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Projekte (`TICKETBOARD_PROJECTS`) | leer | Teile von Projektnamen, einer je Zeile; leer = alle sichtbaren Projekte |
| Nicht in diesen Zuständen (`TICKETBOARD_EXCLUDED_STATES`) | Closed, Removed, Done, Geschlossen, Entfernt, Erledigt | gelten als erledigt |
| Nicht diese Typen (`TICKETBOARD_EXCLUDED_TYPES`) | User Story, Epic, Feature | heißt ein Typ je Prozess verschieden, beide Namen eintragen |
| Nicht mit diesem Tag (`TICKETBOARD_EXCLUDED_TAG`) | leer | Teil eines Tags |
| Feld der Priorität (`TICKETBOARD_FIELD_PRIORITY`) | `Microsoft.VSTS.Common.Priority` | Referenzname; ein eigener Prozess nennt sein Feld |
| Frist je Priorität (`TICKETBOARD_DAYS_BY_PRIORITY`) | 1=3, 2=7, 3=14, 4=30 | `Priorität=Tage`, eine je Zeile |
| Frist ohne Priorität (`TICKETBOARD_DAYS_DEFAULT`) | 30 | Tage |
| Abruf im Hintergrund (`TICKETBOARD_INTERVAL_MINUTES`) | 360 | 0 = nur von Hand |

3. **Berechtigungen:** „Nur-Lesen“ für alle, die die Zahlen sehen sollen; „Benutzer“ für die,
   die Personen abrufen und „Jetzt abrufen“ drücken dürfen. Eine Leitung ruft Personen auch mit
   „Nur-Lesen“ ab.

## Bekannte Grenzen

Die Tests laufen gegen eine nachgebaute REST-API von Azure DevOps. Von Version und Konfiguration der
Gegenstelle hängen diese Punkte ab und sind nach der Einrichtung zu prüfen:

- Nimmt der Server die Abfrage an (WIQL mit `@Today`, dem Terminfeld und den Projekten)?
- Stimmen die Zahlen mit einer gleichen Abfrage in Azure DevOps Boards überein?
- Liefert die Sammlung `System.CreatedDate` und das Feld für den Zustandswechsel? Ohne Anlagedatum
  zählt ein Ticket nicht zur Durchlaufzeit.
- Wie lange dauert der Abruf? Mehr als 20000 Treffer lehnt Azure DevOps ab; dann die Projekte
  einschränken.
- Liefert „Personen anzeigen“ Mailadressen? Die Adresse der Identitäten ist nur für Azure
  DevOps Server angenommen; in der Cloud steht die Mailadresse im Kontonamen.
- Öffnet der Link der Nummer das richtige Ticket?
