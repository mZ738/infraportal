# Systemüberblick

## Was das Portal ist

Das Infrastruktur-Portal ist ein Programm mit einer Anmeldung und einer Datenbank. Es bündelt
Anwendungen für die Verwaltung einer IT-Infrastruktur, etwa Zertifikatsinventar,
Firewall-Management, Server / Systeme, Monitoring, Tickets und Dokumentation. Installiert sind
immer alle Anwendungen; ein Admin schaltet sie unter **Verwaltung → Anwendungen** ein und aus.
Welche es gibt und was sie tun, beschreibt Teil E.

Das Portal lädt im Betrieb nichts aus dem Internet nach. Alles, was es braucht, ist im Paket oder
im Image enthalten (Anhang „Softwareliste“).

## Bausteine

| Baustein | Aufgabe |
|---|---|
| Portal | ein Prozess, der alle Seiten und die API ausliefert und die regelmäßigen Aufgaben selbst ausführt (Backup, Abrufe, Benachrichtigungen). Er lauscht nur auf `127.0.0.1`. |
| Datenbank | SQLite, eine Datei. Sie enthält alle Daten aller Anwendungen, Benutzer, Einstellungen und das Änderungsprotokoll. Einen eigenen Datenbankserver gibt es nicht. |
| Schlüsseldatei | `portal.key`. Mit ihr sind Passwörter und Tokens aus der Verwaltung in der Datenbank verschlüsselt. Sie gehört zur Sicherung, aber getrennt aufbewahrt. |
| Reverse Proxy | nimmt HTTPS an und reicht an das Portal weiter. Unter Windows ist das IIS, eingerichtet vom Installer; unter Docker stellt der Betreiber den Proxy. |
| Monitoring-Bündel | Prometheus, Alertmanager und Blackbox Exporter als eigene Programme neben dem Portal, wahlweise Grafana. Ihre Konfiguration schreibt das Portal. |

```
Browser
   │  HTTPS
   ▼
Reverse Proxy
   │  HTTP, nur 127.0.0.1:8090
   ▼
Portal ──▶ SQLite (eine Datei)
   │
   ├─▶ schreibt die Konfiguration für Prometheus, Alertmanager
   │   und Blackbox Exporter
   └─▶ Anbindungen nach außen: AD, Azure DevOps, Mailserver, Server
```

## Die beiden Varianten

| | Docker | Windows Server mit IIS |
|---|---|---|
| Auslieferung | Image, gestartet mit `docker compose` | ZIP-Paket mit `install.ps1`; der Server braucht kein Internet |
| Portal läuft als | Container `portal`, schreibgeschützt, ohne Root | Aufgabe `infraportal` der Aufgabenplanung, Konto „LOKALER DIENST“ (oder gMSA) |
| HTTPS | Reverse Proxy des Betreibers vor `127.0.0.1:8090` | IIS mit URL Rewrite und ARR, vom Installer eingerichtet; die beiden Erweiterungen lädt man vor der ersten Installation bei Microsoft (`iis\iis-module-laden.ps1`) |
| Programm | im Image | `C:\Program Files\infraportal` |
| Konfiguration (Start-Werte) | `portal.env` und `.env` neben `docker-compose.yml` | `C:\ProgramData\infraportal\config\portal.env` |
| Datenbank | Volume `portal-data`, `/data/portal.sqlite3` | `C:\ProgramData\infraportal\data\portal.sqlite3` |
| Schlüsseldatei | `/data/portal.key` im Volume | `C:\ProgramData\infraportal\config\portal.key` |
| Backups des Portals | `/data/backup` im Volume | `C:\ProgramData\infraportal\data\backup` |
| Protokoll | `docker compose logs portal` | `C:\ProgramData\infraportal\logs\portal.log` |
| Monitoring | Container `prometheus`, `alertmanager`, `blackbox`, wahlweise `grafana` | Aufgaben `infraportal-prometheus`, `-alertmanager`, `-blackbox`, wahlweise `-grafana` |
| Texterkennung (Bibliothek tesserocr mit Tesseract, Sprachdaten Deutsch) | im Image (`/opt/venv`, Sprachdaten `/opt/tessdata`) | `C:\Program Files\infraportal\texterkennung`; mit `install.ps1 -SkipOcr` nicht installiert bzw. entfernt |

Die Pfade unter Windows gelten für die Vorgaben des Installers; `-InstallDirectory` und
`-DataRoot` ändern sie.

## Wo die Daten liegen

Für Sicherung und Wiederanlauf zählt, was nicht aus dem Paket wiederkommt:

| Was | Inhalt | Sichern |
|---|---|---|
| Datenbank `portal.sqlite3` | alle Daten und Einstellungen | ja, über das Backup des Portals |
| Ordner `git` neben der Datenbank | Repositories der Anwendung Git | ja, das Backup schreibt dazu `portal-<Zeit>-git.zip` |
| Schlüsseldatei `portal.key` | Schlüssel der Secrets | ja, einmal und getrennt von den Backups |
| `portal.env` (Docker zusätzlich `.env` und `docker-compose.yml`) | Start-Werte | ja, bei jeder Änderung |
| Dokumente der Anwendung Dokumentation | liegen im Ordner aus `DOCS_ROOT`, meist auf einer Freigabe | über die Sicherung der Freigabe |
| Daten von Prometheus | 40 Tage Verlauf der Messwerte | nein, wird neu gefüllt |
| Daten des Alertmanagers | Stummschaltungen | nach Bedarf |

## Verbindungen

Eingehend erreichbar ist nur der Reverse Proxy über HTTPS. Das Portal, Prometheus, Alertmanager
und Blackbox Exporter lauschen nur lokal.

Ausgehend baut das Portal Verbindungen nur zu Systemen auf, die ein Admin unter
**Verwaltung → Anbindungen** oder in einer Anwendung einträgt:

| Ziel | Wofür | Verbindung |
|---|---|---|
| Domänencontroller | Anmeldung mit dem AD-Konto, AD-Anwendungen | LDAPS, TCP 636 und 3269 |
| Dateiserver | Ablage der AD-Aufträge, Software-Freigaben, Dokumente, Installation von Software | SMB, TCP 445 |
| Windows-Server | Inventarisierung, Software installieren, Dienste starten und Server neu starten, CSR auf dem Server erzeugen, Portprüfung der Firewall-Regeln | WinRM, TCP 5986 (HTTPS) oder 5985 |
| Linux-Server | Inventarisierung, Portprüfung der Firewall-Regeln | SSH |
| Azure DevOps | Tickets | HTTPS |
| Mailserver | Benachrichtigungen | SMTP |
| Teams, Webhook | Benachrichtigungen an die Ziele des Monitorings (sendet der Alertmanager des Bündels) | HTTP(S) zur eingetragenen Adresse |
| Weitere Systeme (Security Center, Automic) | Abruf für die jeweilige Anwendung | wie dort eingetragen |
| überwachte Adressen | Überwachung der Adressen, Erreichbarkeit | wie je Adresse eingetragen |

Welche Verbindungen eine Installation wirklich braucht, hängt von den eingeschalteten
Anwendungen ab. Die Freischaltungen in der Firewall des Betreibers gehören ins Betreiberblatt.
