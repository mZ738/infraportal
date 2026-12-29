# Reifegrad je Server

Seite „Reifegrad“ in Server / Systeme (`/systems/reifegrad`): je Server eine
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
| Laufzeiten im Support | keine Laufzeit (PHP, Java, .NET, .NET Framework) ist ohne Support oder kurz davor | keine Laufzeit gemeldet, oder das Portal kennt von keiner das Support-Ende |
| Speicherplatz reicht | kein Laufwerk voll, keines laut Prognose bald voll | der Server meldet nicht |
| Dienste und Aufgaben laufen | kein automatischer Dienst steht, keine Aufgabe gescheitert | der Server meldet nicht |
| Zertifikate gültig und nicht schwach | kein Zertifikat des Servers läuft bald ab, ist abgelaufen oder schwach | der Server meldet nicht |
| Virenschutz in Ordnung | Defender aktiv, Signaturen aktuell | der Server meldet keinen Defender (kein Windows oder ein anderer Virenschutz) |
| Keine kritischen oder hohen Schwachstellen | kein offener Fund der Stufen Kritisch oder Hoch | Anwendung Schwachstellen aus oder der Server gehört dort zu keinem gescannten Rechner |
| Dokumentation vorhanden | ein Dokument beschreibt den Server oder eines seiner Produkte | Anwendung Dokumentation aus |
| Angaben zum Server vollständig | am Server sind eine Adresse, das Team, die Umgebung, ein Produkt und eine verantwortliche Person eingetragen | nie; ohne Angaben gilt die Prüfung als nicht erfüllt |

Die Schwellen dahinter (Karenz nach dem Patchday, Tage der Prognose, Ausnahmen für Dienste)
sind die der jeweiligen Prüfung unter Verwaltung → Server / Systeme.

**Laufzeiten:** Es gelten Warnfrist, Ausnahmeliste und „als geklärt markieren“ der Prüfung
„Laufzeit: Support-Ende“ ([systeme.md](systeme.md#prüfung-ausnahmen-geklärt-benachrichtigung)).

**Schwache Zertifikate:** Was als schwach gilt (kurzer Schlüssel, Signatur mit SHA-1 oder MD5),
steht unter [zertifikate.md](zertifikate.md#schwache-zertifikate). Es zählen Zertifikate, die der
Server selbst meldet: mit privatem Schlüssel, nicht selbstsigniert, ein abgelaufenes nur, solange
IIS es noch bindet. Einträge des Zertifikatsinventars, die dem Server nur zugeordnet sind, zählen
nicht. Ablauf und Schwäche sind zusammen **eine** Prüfung.

**Dokumentation:** Es gelten die Regeln der Doku-Lücken
([dokumentation.md](dokumentation.md#doku-lücken)). Es genügt ein Dokument zum Server oder zu einem
seiner Produkte, egal welchem Team es gehört.

**Unerwarteter Neustart** zählt nicht. Er steht als Kennzeichen am Server.

**Für alle derselbe Wert:** Die Bewertung hängt nicht davon ab, wer sie ansieht. Wer ein Dokument
oder Zertifikat nicht sehen darf, sieht hier auch seinen Namen nicht, nur ob die Prüfung erfüllt
ist.

**Angaben zum Server:** Es zählen fünf Angaben aus dem Formular des Servers: mindestens eine von
Hand eingetragene Adresse, Team, Umgebung, Produkt und die verantwortliche Person. Fehlt eine, ist
die Prüfung nicht erfüllt; die Liste nennt, welche („… : Adresse, Produkt fehlt“), der Export in der
Spalte „Fehlende Angaben“. Es ist **eine** Prüfung: Die Stammdaten wiegen zusammen so viel wie jede
andere. Adressen, die nur das Inventar meldet, zählen nicht. In den Messwerten trägt die Prüfung den
Schlüssel `verantwortung`.

**Verantwortliche Person:** Es zählt die verantwortliche Person ([systeme.md](systeme.md),
„Verantwortliche“); Vertretung oder freier Text allein genügen nicht. Fehlt sie, steht
„Verantwortlich“ in der Liste der fehlenden Angaben.

## Setzungen

- **Alle Prüfungen zählen gleich.** Das ist eine Setzung, keine Aussage über ihre Wichtigkeit.
- **Stufen:** gut ab 90 %, mittel ab 70 %, schwach darunter. Ebenfalls eine Setzung.
- **Deckel:** Die Stufe ist höchstens „mittel“, auch ab 90 %, bei
  - einer offenen kritischen oder hohen Schwachstelle,
  - abgelaufenem Support des Betriebssystems (nicht schon, wenn er bald endet),
  - fehlendem Patchday.

  Der Prozentwert bleibt. Der Grund steht im Tooltip des Balkens, auf der Seite des Servers und im
  Export in der Spalte „Deckel der Stufe“. Die gedeckelte Stufe gilt überall: Kennzahlen, Filter,
  Berichte, Export und Messwerte.
- Ein Server mit wenigen anwendbaren Prüfungen erreicht leichter 100 %. Die Spalte „Erfüllt“
  nennt deshalb „n von m“.

## Wo der Reifegrad steht

- **Serverliste** (`/systems/`): Spalte „Reifegrad“ mit Balken und Prozentzahl. Die Länge ist der
  Prozentwert, die Farbe die Stufe; Stufe und Grund eines Deckels stehen im Tooltip. Ein Klick auf
  die Überschrift sortiert, die Auswahl „Reifegrad“ filtert nach Stufe. „—“ heißt: keine Prüfung
  anwendbar. Der Export hat die Spalten „Reifegrad (%)“ und „Stufe“.
- **Seite eines Servers:** oben der Balken mit „n von m Prüfungen erfüllt“ und „Das fehlt“, je
  nicht erfüllter Prüfung der Grund und ein Link dorthin, wo man es ansieht oder behebt. Einen Link
  in eine andere Anwendung gibt es nur, wenn man sie sehen darf. „Nicht anwendbar“ ist eingeklappt.
- **Seite „Reifegrad“**, siehe unten.
- **Messwerte:** `portal_system_maturity_percent` und `portal_system_maturity_level` (1 schwach,
  2 mittel, 3 gut) je Server ([Grafana-Dashboards](../deploy/grafana/README.md)).

Schlüssel der Prüfungen in den Messwerten: `inventar`, `patch`, `support`, `laufzeiten`,
`speicher`, `dienste`, `zertifikate`, `defender`, `schwachstellen`, `dokumentation`,
`verantwortung`.

## Die Seite „Reifegrad“

Oben stehen die Kennzahlen, darunter drei Reiter. Ein Filter öffnet den Reiter „Server“.

- Kennzahlen: Durchschnitt, Zahl der Server je Stufe (anklickbar als Filter).
- Reiter „Prüfungen“: je Prüfung der Anteil erfüllt über alle Server; die Zahl „nicht erfüllt“
  filtert die Liste der Server.
- Reiter „Server“: die schwächsten zuerst, mit den nicht erfüllten Prüfungen; CSV-Export.
- Reiter „Verlauf“: Durchschnitt je Tag (das Portal hält ihn stündlich fest, der letzte Wert des
  Tages bleibt), höchstens 90 Tage. Gespeichert werden nur Zahlen. Kommt eine Prüfung hinzu, macht
  der Verlauf an diesem Tag einen Sprung; frühere Werte rechnet das Portal nicht um.
