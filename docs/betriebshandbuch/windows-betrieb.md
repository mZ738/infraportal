# Betriebsaufgaben unter Windows

Alle Befehle laufen in einer **PowerShell als Administrator** auf dem Server. Die Pfade gelten für
die Vorgaben des Installers. Zwei Abkürzungen für die Befehle dieses Kapitels:

```powershell
$exe = "C:\Program Files\infraportal\python\python.exe"
$cfg = "C:\ProgramData\infraportal\config\portal.env"
```

## Was läuft

| Aufgabe der Aufgabenplanung | Aufgabe | Lauscht auf |
|---|---|---|
| `infraportal` | das Portal | `127.0.0.1:8090` |
| `infraportal-prometheus` | Messwerte und Alarmregeln | `127.0.0.1:9090` |
| `infraportal-alertmanager` | Versand der Alarme | `127.0.0.1:9093` |
| `infraportal-blackbox` | Prüfungen der Erreichbarkeit | `127.0.0.1:9115` |
| `infraportal-grafana` | Dashboards, wenn bei der Installation eingeschaltet | `127.0.0.1:3000` |

Die Aufgaben starten beim Systemstart und laufen unter „LOKALER DIENST“ oder dem gMSA aus
`-ServiceAccount`. Endet eines der vier Monitoring-Programme, startet das Portal seine Aufgabe
seit 4.13.0 selbst neu ([monitoring.md](../monitoring.md), „Wächter der Dienste unter Windows“);
das Portal selbst startet niemand neu. Davor steht die IIS-Website `infraportal`, die HTTPS annimmt und an das Portal
weiterreicht.

Im Task-Manager gehört zu jeder der vier Monitoring-Aufgaben ein `python.exe` aus
`C:\Program Files\infraportal\python` (der Starter) und darunter das Programm selbst. Unter
`grafana.exe` laufen rund 15 Plugin-Prozesse `gpx_*`. Seit 4.14.1 enden sie mit `grafana.exe`
und mit der Aufgabe; bis 4.14.0 blieben sie nach jedem Ende von `grafana.exe` liegen
([monitoring.md](../monitoring.md), „Wächter der Dienste unter Windows“, Punkt „Grafana“).

| Ordner | Inhalt | Sichern |
|---|---|---|
| `C:\Program Files\infraportal` | Programm, Python, Monitoring-Programme | nein, kommt aus dem Paket |
| `C:\ProgramData\infraportal\config` | `portal.env`, Schlüsseldatei `portal.key` | ja |
| `C:\ProgramData\infraportal\data` | Datenbank, Ordner `backup`, Ordner `git` | ja |
| `C:\ProgramData\infraportal\logs` | Protokolle | nach Bedarf |
| `C:\ProgramData\infraportal\monitoring` | Konfiguration des Monitorings; schreibt das Portal neu | nein |
| `C:\ProgramData\infraportal\monitoring-daten` | Verlauf von Prometheus, Daten von Alertmanager und Grafana | nach Bedarf |

Den Datenordner dürfen nur SYSTEM, Administratoren und das Konto der Aufgaben lesen.

## Starten, Stoppen, Zustand

```powershell
Get-ScheduledTask infraportal* | Select-Object TaskName, State
Get-Website | Select-Object Name, State
(Invoke-WebRequest -UseBasicParsing -TimeoutSec 10 http://127.0.0.1:8090/healthz).StatusCode   # 200

Stop-ScheduledTask infraportal; Start-ScheduledTask infraportal     # Neustart des Portals
& $exe -m infraportal --env-file $cfg check                         # Konfiguration prüfen
```

Erwartet: jede Aufgabe `Running`, die Website `Started`, `200`.

Die Aufgabenplanung startet ein Programm nicht neu, wenn es mit einem Fehler endet. Endet
Prometheus oder der Alertmanager, etwa nach einer fehlerhaften Konfiguration, bleibt die Aufgabe
aus, bis sie von Hand oder beim nächsten Systemstart startet. Sichtbar ist das in der Anwendung
Monitoring auf der Seite **Zustand** und am Ausbleiben des täglichen Lebenszeichens.

## Protokolle

| Datei unter `C:\ProgramData\infraportal\logs` | Inhalt |
|---|---|
| `portal.log` | Portal: Start, Fehler, regelmäßige Aufgaben, Einrichtungscode |
| `alertmanager.log` | warum eine Benachrichtigung nicht ankam (`Notify for alerts failed`) |
| `prometheus.log`, `blackbox.log` | Messung und Prüfungen |

Grafana schreibt nach `…\monitoring-daten\grafana\log`. Ist ein Protokoll des Monitorings beim
Start der Aufgabe größer als 10 MB, wandert es nach `<name>.log.1`. `LOG_LEVEL` in `portal.env`
stellt die Ausführlichkeit des Portals ein.

Scheitert die Anmeldung mit dem AD-Konto zeitweise, wertet `ad-log-pruefen.ps1` aus dem Paket
`portal.log` aus (Domänencontroller, Fehlertyp, Stunden).

## Konfiguration ändern

- **Einstellungen** stehen im Portal unter **Verwaltung** und gelten ohne Neustart.
- **Start-Werte** in `portal.env`: im Portal **Verwaltung → Allgemein**, Abschnitt
  „Konfigurationsdatei“: **Konfiguration prüfen**, dann **Neu einlesen**. Adresse, Port,
  `LOG_FILE`, `LOG_LEVEL`, `FORWARDED_ALLOW_IPS` und `DATABASE_PATH` brauchen einen Neustart der
  Aufgabe.
- **Zertifikat tauschen, HTTPS nachrüsten:** den Installer erneut ausführen,
  `.\install.ps1 -HostName apps.example.com -CertificateThumbprint <Fingerabdruck>`.

## Sicherung

Das Portal sichert die Datenbank selbst nach `C:\ProgramData\infraportal\data\backup`
(**Verwaltung → Betrieb**, Abschnitt „Backup“). Der Ordner liegt auf demselben Datenträger: Die
Dateien müssen zusätzlich wegkopiert werden. Wie ein Job das tut und warum der Ordner unter
„LOKALER DIENST“ keine Freigabe sein kann, steht im Kapitel „Betrieb“, Abschnitt „Backups auf eine
Freigabe kopieren“.

```powershell
& $exe -m infraportal --env-file $cfg backup          # Backup jetzt, geprüft
```

Zur Sicherung gehören außerdem:

- die Schlüsseldatei `C:\ProgramData\infraportal\config\portal.key`, einmal und getrennt von den
  Backups (sie ändert sich nie),
- `portal.env` und, falls vorhanden, `install.config.psd1`,
- das Installationspaket der laufenden Version (ZIP und `.sha256`).

## Wiederherstellen

1. `Stop-ScheduledTask infraportal`
2. In `C:\ProgramData\infraportal\data` die Dateien `portal.sqlite3-wal` und `portal.sqlite3-shm`
   löschen und das Backup als `portal.sqlite3` dorthin kopieren.
3. Gehört ein `portal-<Zeit>-git.zip` dazu: den Ordner `git` daneben leeren und das ZIP dorthin
   entpacken.
4. `Start-ScheduledTask infraportal`, dann `healthz` prüfen und im Portal die Seite **Info**
   ansehen.

Ein Backup einer älteren Version migriert das Portal beim Start. Das Backup einer neueren Version
lehnt es ab.

## Wiederanlauf auf einem neuen Server

Gebraucht werden: das Installationspaket der laufenden Version, ein Backup der Datenbank, die
Schlüsseldatei, `portal.env` bzw. `install.config.psd1` und das Zertifikat mit privatem Schlüssel.

1. Zertifikat nach *Lokaler Computer → Eigene Zertifikate* importieren.
2. Paket entpacken und installieren wie im Kapitel „Installation und Update unter Windows“,
   Schritte 4 und 5. Der Installer richtet IIS, die Aufgaben und die Ordner ein.
3. `Stop-ScheduledTask infraportal`
4. Die gesicherte Schlüsseldatei nach `C:\ProgramData\infraportal\config\portal.key` kopieren
   (die vom Installer neu angelegte ersetzen) und das Backup wie unter „Wiederherstellen“ zur
   Datenbank machen.
5. `Start-ScheduledTask infraportal`. DNS auf den neuen Server zeigen lassen.
6. Prüfen wie unter „Nach einem Wiederanlauf prüfen“ im Kapitel „Notfall und Wiederanlauf“.

Fehlt die Schlüsseldatei, startet das Portal trotzdem; die Passwörter und Tokens der Anbindungen
sind dann neu einzugeben. Das Konto der Aufgaben muss die kopierten Dateien lesen und die
Datenbank schreiben dürfen. Der Wiederanlauf auf einem zweiten Server ist für
dieses Handbuch nicht durchgespielt worden: Der Wiederherstellungstest des Betreibers
(Betreiberblatt) zeigt, ob er in seiner Umgebung so läuft.

## Entfernen

```powershell
& "C:\Program Files\infraportal\uninstall.ps1"               # Daten bleiben unter C:\ProgramData\infraportal
& "C:\Program Files\infraportal\uninstall.ps1" -RemoveData   # löscht auch Datenbank, Schlüssel und Backups
```

Entfernt werden die Aufgaben, die IIS-Website mit ihrem Anwendungspool und die Programmdateien.
Seit 4.14.1 wartet das Skript vor dem Löschen der Programmdateien, bis kein Programm aus dem
Ordner mehr läuft, und beendet, was nach 15 Sekunden noch läuft (etwa Plugin-Prozesse von
Grafana aus einer Version bis 4.14.0); es entfernt jetzt auch die Website und die Firewall-Regel
von Grafana auf eigenem Port (`-GrafanaPort <Port>`).
IIS selbst, URL Rewrite und ARR bleiben installiert. Vor dem endgültigen Entfernen: Kapitel
„Außerbetriebnahme“.
