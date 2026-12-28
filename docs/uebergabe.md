# Übergabe über die Ausgabe eines Skripts

Seit 3.34.0. Für Umgebungen, in denen **kein Rechner zugleich die Server und das Portal
erreicht**, zum Beispiel zwei Agenten eines Job-Schedulers (Broadcom Automic):

- **Rechner 1** erreicht die Server und die HANA-Datenbanken, aber nicht das Portal.
- **Rechner 2** erreicht das Portal, aber nicht die Server.

Rechner 1 sammelt und gibt das Ergebnis als Textzeilen aus. Der Scheduler nimmt die Ausgabe in
eine Variable und gibt sie dem Job auf Rechner 2 mit; der prüft die Zeilen und meldet an die API
des Portals. Zwischen den Rechnern wandert keine Datei, und das API-Token liegt nur auf
Rechner 2.

Das Skript dafür ist `portal-uebergabe.ps1` (Windows PowerShell 5.1 oder neuer, auf beiden
Rechnern dasselbe). Es liegt mit den anderen Sammelskripten im Ordner `skripte` des Pakets
bzw. unter `deploy/skripte`.

## Die vier Aufgaben

| Aufruf | Wo | Was |
|---|---|---|
| `-Pack -Kind <Art> -Path <Datei oder Ordner>` | Rechner 1 | JSON-Dateien als Zeilen ausgeben; `-Remove` löscht sie danach |
| `-Send -PortalUrl … -TokenFile …` | Rechner 2 | Zeilen annehmen, prüfen, jede Meldung an das Portal senden; `-DryRun` sendet nichts |
| `-FetchChecks -Collector <Rechner 1> -PortalUrl … -TokenFile …` | Rechner 2 | Prüfaufträge für den Heartbeat-Lauf holen und als Zeilen ausgeben |
| `-Unpack -OutDirectory <Ordner>` | Rechner 1 | Zeilen annehmen, prüfen, als Dateien `<Art>-<Nr>.json` ablegen |

`-Send` und `-Unpack` nehmen den Text aus `-Text`, sonst `-TextPath` (Datei), sonst `-TextEnv`
(Name einer Umgebungsvariablen), sonst von der Standardeingabe.

| Art (`-Kind`) | Quelle auf Rechner 1 | `-Send` meldet an |
|---|---|---|
| `sap-report` | `hana-abfrage.py --output <Datei>` | `POST /api/v1/sap/report` |
| `systems-report` | Ordner `json` von `system-abfrage.ps1` bzw. `linux-abfrage.py` (ohne Adresse des Portals aufgerufen) | `POST /api/v1/systems/report` |
| `systems-state` | Ordner `zustand` von `system-abfrage.ps1 -State` | `POST /api/v1/systems/state` |
| `heartbeat` | `system-abfrage.ps1 -Heartbeat -ChecksFile … -ResultFile …` | `POST /api/v1/systems/heartbeat` |
| `checks` | nur aus `-FetchChecks` | wird nicht gesendet, nur entpackt |

Ergebnis des Skripts: `0` erledigt, `1` Aufruf oder Eingabe falsch (auch: Übergabe
unvollständig), `2` das Portal hat mindestens eine Meldung abgelehnt, `3` Portal nicht
erreichbar. Fehlermeldungen nennen nie das Token.

## Das Format der Zeilen

```
PU1|<Kennung>|<Nr>/<Anzahl>|<Daten>
```

- **Daten:** das Objekt `{"kind": …, "created": …, "items": […]}`, mit gzip gepackt, in Base64
  mit dem Alphabet für Adressen. Jede Zeile besteht nur aus `A-Z`, `a-z`, `0-9`, `-`, `_` und
  `|`: kein `&` (in Automic das Zeichen für Variablen), kein Anführungszeichen, kein Umlaut.
- **Breite:** `-Width` Zeichen Daten je Zeile, Vorgabe 200, erlaubt 40 bis 4000; `0` schreibt
  alles in eine Zeile. Mit der Marke davor ist eine Zeile bis zu 34 Zeichen länger.
- **Prüfung beim Annehmen:** Zeilen ohne die Marke werden überlesen (Kopf und Fuß eines
  Job-Protokolls stören nicht), die Reihenfolge ist gleichgültig. Fehlt eine Zeile, kommt eine
  doppelt mit anderem Inhalt oder stimmt die Prüfsumme nicht (Kennung = die ersten 16 Zeichen
  des SHA-256 über die Daten), endet das Skript mit `1` und sendet nichts.
- **Die Meldungen selbst** gehen unverändert durch: `-Send` sendet genau den Text, der in der
  Datei stand.

Gemessen: eine volle Meldung von 121.967 Bytes ergibt
48 Zeilen mit zusammen 10.891 Zeichen, ein kurzer Lauf (116.269 Bytes) 41 Zeilen mit 9.274
Zeichen. Viele Server in einem Lauf ergeben entsprechend mehr; reicht eine Variable des
Schedulers dafür nicht, die Serverliste auf mehrere Jobs verteilen.

Die Meldungen des Skripts (nicht die Zeilen) enthalten Umlaute. Windows PowerShell 5.1 gibt sie
in der Codepage der Konsole aus; in einem Job-Protokoll können sie deshalb falsch aussehen.

## Abläufe

Auf Rechner 1 liegen die Sammelskripte und `portal-uebergabe.ps1`, auf Rechner 2 nur
`portal-uebergabe.ps1` und die Datei mit dem Token.

### SAP

```powershell
# Rechner 1
python hana-abfrage.py --output D:\Abfrage\sap.json
.\portal-uebergabe.ps1 -Pack -Kind sap-report -Path D:\Abfrage\sap.json -Remove

# Rechner 2 (die Ausgabe von oben in der Umgebungsvariablen PORTAL_UEBERGABE)
.\portal-uebergabe.ps1 -Send -TextEnv PORTAL_UEBERGABE -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt
```

`hana-abfrage.ini` braucht mit `--output` im Abschnitt `[portal]` weder `url` noch
`token_file`. Der Takt bleibt 5 Minuten (Verwaltung → SAP); bleiben mehrere Berichte aus, gilt
der Stand als veraltet.

### Server (volle Abfrage und kurzer Lauf)

```powershell
# Rechner 1: ohne -PortalUrl schreibt das Skript nur Dateien
.\system-abfrage.ps1 -ServerFile .\server.txt -OutputDirectory D:\Abfrage\windows
.\portal-uebergabe.ps1 -Pack -Kind systems-report -Path D:\Abfrage\windows\json -Remove

.\system-abfrage.ps1 -ServerFile .\server.txt -OutputDirectory D:\Abfrage\windows -State
.\portal-uebergabe.ps1 -Pack -Kind systems-state -Path D:\Abfrage\windows\zustand -Remove

python linux-abfrage.py --server-file server.txt --output-directory D:\Abfrage\linux
.\portal-uebergabe.ps1 -Pack -Kind systems-report -Path D:\Abfrage\linux\json -Remove
```

Rechner 2 wie bei SAP. `-Remove` verhindert, dass ein Server, der beim nächsten Lauf nicht
antwortet, mit seiner alten Datei noch einmal gemeldet wird.

### Heartbeat

Der Heartbeat-Lauf braucht die Prüfaufträge aus dem Portal. Sie gehen denselben Weg in die
andere Richtung:

```powershell
# Rechner 2: Aufträge für Rechner 1 holen (Ausgabe → Variable → Rechner 1)
.\portal-uebergabe.ps1 -FetchChecks -Collector agent1.firma.example -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt

# Rechner 1: Aufträge ablegen, prüfen, Ergebnis ausgeben (Ausgabe → Variable → Rechner 2)
.\portal-uebergabe.ps1 -Unpack -TextEnv PORTAL_AUFTRAEGE -OutDirectory D:\Abfrage\auftraege
.\system-abfrage.ps1 -Heartbeat -ChecksFile D:\Abfrage\auftraege\checks-001.json -ResultFile D:\Abfrage\heartbeat.json -Collector agent1.firma.example
.\portal-uebergabe.ps1 -Pack -Kind heartbeat -Path D:\Abfrage\heartbeat.json -Remove

# Rechner 2: melden
.\portal-uebergabe.ps1 -Send -TextEnv PORTAL_UEBERGABE -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt
```

- **Zulieferer ist Rechner 1:** Er prüft, also steht sein Name in den Ergebnissen
  (`-Collector`, Vorgabe der eigene FQDN), und Rechner 2 holt die Aufträge unter genau diesem
  Namen. Das Lebenszeichen im Portal heißt dann: Die ganze Kette läuft.
- **Aufträge seltener holen als prüfen:** Die Aufträge ändern sich nur, wenn im Portal Server
  oder Prüfungen dazukommen. Der Heartbeat-Lauf kann mit der zuletzt abgelegten Datei
  weiterlaufen. Ist sie älter als `-ChecksMaxAgeHours` (Vorgabe 24), endet er mit Ergebnis `4`,
  statt mit einem alten Stand weiterzuprüfen.
- **Takt:** Das Portal erwartet den Heartbeat externer Zulieferer alle
  `MONITORING_HEARTBEAT_MINUTES` Minuten (Verwaltung → Monitoring, Vorgabe 1, seit 3.34.0).
  Bleiben drei Läufe aus (plus eine Minute Spiel), zählen die Ergebnisse nicht mehr und der
  Alarm `ZuliefererMeldetNicht` steht an: bei 1 nach 4 Minuten, bei 5 nach 16. Die Prüfungen,
  die das Portal selbst ausführt, laufen weiter jede Minute. Mit einem längeren Takt fällt ein
  Ausfall entsprechend später auf; die Alarme der Erreichbarkeit (kritisch nach 3 Minuten)
  schlagen dann schon nach einem einzigen gescheiterten Lauf an.
- Den Heartbeat-Lauf aus einer Auftragsdatei gibt es in `system-abfrage.ps1`; von dort werden
  auch Linux-Server geprüft (Port, HTTP, Ping brauchen kein Konto auf dem Server).

## Automic: was dort einzurichten ist

- **Ausgabe in eine Variable:** im Post-Process des ersten Jobs den Report mit
  `PREP_PROCESS_REPORT` nach Zeilen mit `PU1|` filtern, die Zeilen aneinanderhängen (ein
  Leerzeichen dazwischen genügt) und mit `:PUBLISH` an den Workflow geben. `PREP_PROCESS_REPORT`
  liest je Spalte höchstens 255 Zeichen; die Vorgabe `-Width 200` bleibt mit Marke darunter.
- **Variable in den zweiten Job:** als Umgebungsvariable setzen und `-TextEnv` nennen, oder den
  Wert in eine Datei auf Rechner 2 schreiben lassen und `-TextPath` nennen. Eine Anweisung im
  Automic-Skript ist auf 1024 Zeichen begrenzt, `:PRINT` kürzt bei 1024 Zeichen, und eine
  Befehlszeile von `cmd.exe` fasst 8191 Zeichen: Ein langer Wert passt deshalb nicht in eine
  einzige Zeile `set NAME=…`. Dann die Zeilen einzeln übergeben (das Skript setzt sie aus
  beliebig vielen Teilen zusammen) oder `-Width` passend wählen.
- **Rückgabewert:** `portal-uebergabe.ps1` endet mit `0` bis `3`, `system-abfrage.ps1
  -Heartbeat -ChecksFile` zusätzlich mit `4`. Alles außer `0` als Fehler des Jobs werten.

Quellen: [PREP_PROCESS_REPORT](https://docs.automic.com/documentation/webhelp/english/AWA/12.2/DOCU/12.2/AWA%20Guides/Content/Script/Reference/PREP_PROCESS_REPORT.htm),
[Script Elements and Syntax](https://techdocs.broadcom.com/us/en/ca-enterprise-software/intelligent-automation/automic-automation/26-1/automic-automation/Content-Script-Writing-Script_Elements_and_Syntax.html),
[:PRINT und 1024 Zeichen (KB 88289)](https://knowledge.broadcom.com/external/article/88289/print-limitation-in-relation-with-longer.html).

## Bekannte Grenzen

Die Angaben zu Automic stammen aus der Dokumentation und der Wissensdatenbank von Broadcom; die
Tests führen keinen Automation-Lauf aus. Wie ein Workflow Ausgabe und Variablen weitergibt, hängt
von Version und Konfiguration des Automation-Systems ab und ist vor dem Einsatz dort zu testen.
