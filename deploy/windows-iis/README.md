# Windows Server + IIS

Das Portal läuft als Aufgabe der Aufgabenplanung ("LOKALER DIENST") auf `127.0.0.1:8090`, IIS
leitet die eigene Website (z. B. `https://apps.example.com`) per URL Rewrite + ARR dorthin
weiter. Schritt für Schritt von einem frischen Server, auch Tickets, API und Grafana:
[ANLEITUNG.md](ANLEITUNG.md).

## Voraussetzungen

- Windows Server 2016 oder neuer. IIS, **URL Rewrite** und **Application Request Routing (ARR)**
  installiert `install.ps1` selbst, wenn sie fehlen. Die beiden Erweiterungen von Microsoft liegen
  seit 5.0.0 nicht mehr im Paket: Fehlen sie auf dem Server (erste Installation), lädt
  `iis\iis-module-laden.ps1` sie vorher bei Microsoft in den Paketordner `iis`, auch auf einem
  anderen Rechner ([ANLEITUNG.md](ANLEITUNG.md), Schritt 1). Es gelten die Lizenzbedingungen von
  Microsoft (`iis\LIZENZ.txt`). Ein Update braucht nichts davon.
- Für HTTPS: Zertifikat in *Lokaler Computer → Eigene Zertifikate*
- Python muss nicht installiert sein (im Paket enthalten). Der Server braucht keinen Internetzugang.
- Die Texterkennung der Dokumentation ist im Paket (Ordner `texterkennung`: Bibliothek
  `tesserocr` mit Tesseract als DLL und deutschen Sprachdaten, kein eigenes Programm).
  `install.ps1 -SkipOcr` lässt sie weg und entfernt eine vorhandene:
  [ANLEITUNG.md](ANLEITUNG.md), Schritt 2.
- Nur für die AD-Berechtigungen: Verbindung vom Server zu den Domänencontrollern auf TCP 636 und
  3269 (LDAPS, Global Catalog) und, für eine Ablage auf einer Freigabe, zum Dateiserver auf TCP 445.
  Einrichtung: [ANLEITUNG.md](ANLEITUNG.md), Schritt 9.

## Installation und Update

ZIP und `.sha256` aus dem GitHub-Release laden, Prüfsumme vergleichen, entpacken. In einer
**PowerShell als Administrator** im entpackten Ordner:

```powershell
(Get-FileHash .\infraportal-windows-x64-1.23.0.zip -Algorithm SHA256).Hash.ToLower()   # mit .sha256 vergleichen
.\install.ps1 -HostName apps.example.com -CertificateThumbprint <Fingerabdruck>
```

Installiert werden immer alle Anwendungen. Ein- und ausgeschaltet und sortiert werden sie seit
1.40.0 im Portal unter **Verwaltung → Anwendungen**; `-Apps` hat keine Wirkung mehr und warnt nur.
Eine bisherige Auswahl aus `ENABLED_APPS` übernimmt das Portal beim ersten Start einmalig.

Läuft noch die frühere Installation mit drei Programmen (bis Portal 0.3): Der Umstieg steht in
[ANLEITUNG.md](ANLEITUNG.md). Der Installer entfernt dabei überholte Einstellungen aus `portal.env`
und weist auf noch installierte Einzel-Apps hin.

Mit Zertifikat leitet Port 80 für diesen Namen per 301 auf HTTPS weiter. Andere Namen und die IP-Adresse bleiben bei den übrigen Websites.

`.\install.ps1 -SkipIis` richtet nur Portal und Aufgabe ein und lässt IIS unberührt; die Website
richtet man dann selbst ein ([ANLEITUNG.md](ANLEITUNG.md), Abschnitt „Installieren“).

Der Installer legt keinen Benutzer an. Am Ende nennt er den **Einrichtungscode**; beim ersten Öffnen
fragt die Seite danach und legt den ersten Admin an.

Der Installationsordner erhält eigene Rechte ohne Vererbung (Vollzugriff nur SYSTEM und
Administratoren, LOKALER DIENST lesen/ausführen), auch bei einem eigenen `-InstallDirectory`.

Serverweite IIS-Einstellungen, die der Installer setzt: ARR-Proxy aktiv, Server-Variable
`HTTP_X_FORWARDED_PROTO` freigegeben (die Regel in `web.config` setzt damit `X-Forwarded-Proto`,
das Portal erkennt so HTTPS) und ARR-Timeout mindestens 90 s (nur erhöht, nie gesenkt).

Beim ersten Mal wird `C:\ProgramData\infraportal\config\portal.env` angelegt.
**Update:** neues Paket entpacken, denselben Befehl erneut ausführen; die Konfiguration bleibt bis auf
überholte Schlüssel und `COOKIE_SECURE=false` (entfällt mit `-CertificateThumbprint`)
unverändert. Vorher sichert der Installer Datenbank und `portal.env` (ab 1.17.0, siehe
ANLEITUNG, Abschnitt „Update“, mit fertigem Befehlsblock und Rückweg).

## Betrieb

| | |
|---|---|
| Konfiguration | `C:\ProgramData\infraportal\config\portal.env` (nur Administratoren und LOKALER DIENST) |
| Protokoll | `C:\ProgramData\infraportal\logs\portal.log` |
| Protokolle des Monitorings (seit 3.50.0) | `…\logs\alertmanager.log`, `prometheus.log`, `blackbox.log` |
| Konfiguration neu einlesen | im Portal **Verwaltung > Portal > Allgemein**, Abschnitt „Konfigurationsdatei“: **Konfiguration prüfen**, dann **Neu einlesen** (ohne Neustart) |
| Neustart | `Stop-ScheduledTask infraportal; Start-ScheduledTask infraportal` |
| Wartungsseite (seit 4.6.0) | IIS zeigt `wartung.html` aus dem Ordner der Website, solange das Portal nicht antwortet (HTTP 502), etwa während eines Updates oder Neustarts ([`../wartung/README.md`](../wartung/README.md)) |
| HTTPS nachrüsten | Installer erneut mit `-CertificateThumbprint`; ergänzt die Bindung und nimmt `COOKIE_SECURE=false` zurück |
| Benutzer | im Portal unter **Verwaltung**, oder `& "C:\Program Files\infraportal\python\python.exe" -m infraportal --env-file C:\ProgramData\infraportal\config\portal.env create-user alice` (ebenso `set-password`, `set-role`, `delete-user`, `list-users`) |

**Deinstallation** (Daten bleiben erhalten; `-RemoveData` löscht sie endgültig):

```powershell
& "C:\Program Files\infraportal\uninstall.ps1"
```
