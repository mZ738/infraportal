# Reifegrad je Server

Seite „Reifegrad“ in Server / Systeme (`/systems/reifegrad`, seit 3.26.0): je Server eine
Kennzahl aus dem, was das Portal ohnehin prüft. Sie ersetzt keine der Prüfungen, sie fasst sie
zusammen.

## Wie gerechnet wird

Jede Prüfung ist für einen Server **erfüllt**, **nicht erfüllt** oder **nicht anwendbar**.
Der Reifegrad ist der Anteil der erfüllten an den anwendbaren Prüfungen in Prozent. Eine
Prüfung ohne Daten zählt nicht mit, weder dafür noch dagegen.

| Prüfung | Erfüllt, wenn | Nicht anwendbar, wenn |
|---|---|---|
| Inventar wird gelesen | die letzte Abfrage des Servers gelang | Inventarisierung „keine“ |
| Patch-Stand aktuell | letzter Patchday installiert, kein Neustart offen | Stand unbekannt |
| Betriebssystem im Support | Support läuft und endet nicht bald | das Portal kennt das Support-Ende nicht |
| Speicherplatz reicht | kein Laufwerk voll, keines laut Prognose bald voll | der Server meldet nicht |
| Dienste und Aufgaben laufen | kein automatischer Dienst steht, keine Aufgabe gescheitert | der Server meldet nicht |
| Zertifikate gültig | kein Zertifikat des Servers läuft bald ab | der Server meldet nicht |
| Virenschutz in Ordnung | Defender aktiv, Signaturen aktuell | kein Windows |
| Keine kritischen oder hohen Schwachstellen | kein offener Fund der Stufen Kritisch oder Hoch | Anwendung Schwachstellen aus oder Host dort nicht zugeordnet |
| Angaben zum Server vollständig | am Server sind eine Adresse, das Team, die Umgebung, ein Produkt und (seit 3.66.0) eine verantwortliche Person eingetragen | nie; ohne Angaben gilt die Prüfung als nicht erfüllt |

Die Schwellen dahinter (Karenz nach dem Patchday, Tage der Prognose, Ausnahmen für Dienste)
sind die der jeweiligen Prüfung unter Verwaltung → Server / Systeme.

**Angaben zum Server (seit 3.63.0):** Bis 3.62 hieß die Prüfung „Team eingetragen“ und sah nur
auf das Team. Jetzt zählen vier Angaben aus dem Formular des Servers: mindestens eine von
Hand eingetragene Adresse, Team, Umgebung, Produkt. Fehlt eine, ist die Prüfung nicht
erfüllt; die Liste nennt, welche („… : Adresse, Produkt fehlt“), der Export in der Spalte
„Fehlende Angaben“. Es bleibt **eine** Prüfung: Die Stammdaten wiegen so viel wie zuvor. Der
Durchschnitt kann mit dem Update trotzdem sinken, weil die Prüfung strenger ist; im Verlauf
ist das am Tag des Updates zu sehen. Adressen, die nur das Inventar meldet, zählen nicht.
In den Messwerten trägt die Prüfung weiter den Schlüssel `verantwortung`, ihr `title` ist neu.

**Verantwortliche Person (seit 3.66.0):** Als fünfte Angabe zählt die verantwortliche Person
([systeme.md](systeme.md), „Verantwortliche“); Vertretung oder freier Text allein genügen nicht.
Fehlt sie, steht „Verantwortlich“ in der Liste der fehlenden Angaben. Mit dem Update auf 3.66.0
ist die Prüfung deshalb an allen Servern zunächst nicht erfüllt, bis eine Person eingetragen ist;
der Durchschnitt sinkt am Tag des Updates entsprechend.

## Setzungen

- **Alle Prüfungen zählen gleich.** Das ist eine Setzung, keine Aussage über ihre Wichtigkeit.
- **Stufen:** gut ab 90 %, mittel 70 bis 89 %, schwach darunter. Ebenfalls eine Setzung.
- Ein Server mit wenigen anwendbaren Prüfungen erreicht leichter 100 %. Die Spalte „Erfüllt“
  nennt deshalb „n von m“.

## Die Seite

Oben stehen die Kennzahlen, darunter drei Reiter. Ein Filter öffnet den Reiter „Server“.

- Kennzahlen: Durchschnitt, Zahl der Server je Stufe (anklickbar als Filter).
- Reiter „Prüfungen“: je Prüfung der Anteil erfüllt über alle Server; die Zahl „nicht erfüllt“
  filtert die Liste der Server.
- Reiter „Server“: die schwächsten zuerst, mit den nicht erfüllten Prüfungen; CSV-Export.
- Reiter „Verlauf“: Durchschnitt je Tag (das Portal hält ihn stündlich fest, der letzte Wert des
  Tages bleibt), höchstens 90 Tage. Gespeichert werden nur Zahlen.
