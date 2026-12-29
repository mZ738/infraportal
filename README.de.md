# Infrastruktur-Portal (`infraportal`)

[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18979/badge)](https://www.bestpractices.dev/projects/18979)

Ein Programm mit einer Anmeldung und einer Datenbank für die Infrastruktur-Verwaltung: 19
Anwendungen für Inventar, Sicherheit und Betrieb, Aufträge, Berichte und Dokumentation, je einzeln
ein- und ausschaltbar ([docs/konfiguration.md](docs/konfiguration.md)). Das Wort „Team“ ist
[einstellbar](docs/konfiguration.md#bezeichnung-für-ein-team-seit-500); technische Namen heißen `sachgebiet`. English:
[README.md](README.md).

| Anwendung | Adresse | Beschreibung |
|---|---|---|
| Zertifikatsinventar | `/certmanager/` | Zertifikate, Ablaufdaten, Tickets bei nahendem Ablauf, Kalender, CSR-Vorlage und CSR auf dem Windows-Server: [docs/zertifikate.md](docs/zertifikate.md) |
| Firewall-Management | `/firewall/` | Firewall-Regeln und Verbindungen, Ticket für neue Ports, Portprüfung, Kommunikationsmatrix: [docs/firewall.md](docs/firewall.md) |
| Server / Systeme | `/systems/` | Liste aller Systeme; Betriebssystem, Adressen und installierte Software je Server, vom Portal selbst abgefragt (Windows per WinRM, Linux per SSH) oder über die API gemeldet: [docs/systeme.md](docs/systeme.md) |
| Monitoring | `/monitoring/` | Alarme, Quittieren, Wartung und Ziele (E-Mail, Teams, Webhook) mit mitgeliefertem Prometheus und Alertmanager: [docs/monitoring.md](docs/monitoring.md) |
| Schwachstellen | `/vulnerabilities/` | Funde aus Tenable Security Center je Server und je Schwachstelle, automatisch oder manuell zu beheben, mit Frist: [docs/schwachstellen.md](docs/schwachstellen.md) |
| SAP | `/sap/` | Zustand der HANA-Datenbanken je SAP-System, gemeldet von einem Skript bei den Datenbanken: [docs/sap.md](docs/sap.md) |
| Tickets | `/tickets/` | Aufgabe in Azure DevOps unter einer User Story anlegen, Auswahl über die Hierarchie ab dem Epic, Mandanten als Tags: [docs/tickets.md](docs/tickets.md) |
| AD-Vergleich | `/adcompare/` | AD-Gruppen eines Benutzers anzeigen oder zweier Benutzer vergleichen; Gruppen, die sich nur in einer Nummer unterscheiden, stehen in einer Zeile; Abgleich gegen Sollvorlagen mit Ticket für fehlende Gruppen: [docs/ad-vergleich.md](docs/ad-vergleich.md) |
| Ticket-Übersicht | `/ticketboard/` | Liegengebliebene Tickets aus Azure DevOps mit Fristen je Priorität, Kennzahlen je Projekt, Verlauf und CSV; Personen nur auf Abruf: [docs/ticket-uebersicht.md](docs/ticket-uebersicht.md) |
| AD-Gruppen-Wächter | `/adwatch/` | Beobachtet eingetragene AD-Gruppen und hält fest, wer dazukam oder wegfiel; Warnung über das Monitoring: [docs/ad-gruppen-waechter.md](docs/ad-gruppen-waechter.md) |
| Automic | `/automic/` | Läufe aus Broadcom Automic: Fehler, Hänger, ausbleibende Jobs und Stille im Mandanten als Alarm; freigegebene Objekte starten: [docs/automic.md](docs/automic.md) |
| Aufgaben | `/tasks/` | Aufgaben je Team: Meine Aufgaben nach Fälligkeit, Board mit Zeilen je Person oder Kanban (Karten ziehen), Checkliste, Kommentare, Archiv; Tagesübersicht und Nachricht bei Zuweisung, Hinweis, wer keine Benachrichtigung erhält; Verweise mit `#` auf Server, Zertifikate, Lizenzen und Firewallregeln, Ticket aus einer Aufgabe, wiederkehrende Aufgaben: [docs/aufgaben.md](docs/aufgaben.md) |
| Dokumentation | `/docs/` | Anleitungen und Notfallpläne je Team als Ordner auf einer Freigabe: Markdown im Portal schreiben, Word und PDF durchsuchen, Versionen, Prüfung mit Frist und Aufgabe, Änderungsanträge, Verweise mit `#`, Notfall-Export als ZIP: [docs/dokumentation.md](docs/dokumentation.md) |
| Git | `/git/` | Skripte und andere Dateien je Team in Git-Repositories: im Browser ansehen, hoch- und herunterladen, Verlauf und Vergleich; Klonen und Pushen mit `git` über persönliche Token: [docs/git.md](docs/git.md) |
| SAP Package Bereitstellung | `/sappackages/` | Beliebig viele Checklisten für SAP Support Packages mit Verantwortlichen, finalem Datum, Mandant, Status und Verweis auf Ticket oder Aufgabe; für die nächste Runde auf Offen setzen: [docs/sap-packages.md](docs/sap-packages.md) |
| Lizenzen und Zugänge | `/licenses/` | Anzahl und Ablauf von Lizenzen, Ablauf von Token und Dienstkonten (auch aus dem AD), je mit Servern: [docs/lizenzen.md](docs/lizenzen.md) |
| Berichte | `/reports/` | Kennzahlen aller Anwendungen je Monat oder Woche mit Verlauf und Wertung, dazu Schwachstellen- und Ticketbericht, als PDF; Management-Summary mit Ampel je Bereich: [docs/berichte.md](docs/berichte.md) |
| Software | `/software/` | Installer in Ordnern, verfügbare Updates je Server, Installation per WinRM, bereitgestellte SCCM-Updates installieren, Zertifikate auf Server ausrollen, Soll/Ist je Server mit Nachinstallieren: [docs/software.md](docs/software.md) |
| AD-Berechtigungen | `/adperm/` | Mitgliedschaft in AD-Gruppen beantragen, Aufträge als CSV: [docs/ad-berechtigungen.md](docs/ad-berechtigungen.md) |

```
Browser ──HTTPS──▶ Reverse Proxy / IIS ──▶ infraportal ─┬─ Anmeldung, Startseite, Vorschlagslisten
                                                        ├─ je Anwendung eine Adresse
                                                        │  (/certmanager/, /firewall/, /systems/ …)
                                                        └─ /api/v1/ (für Skripte, mit Token)
                                                        (ein Prozess, eine SQLite-Datei)
```

## Schnellstart

Docker, ausführlich in [deploy/docker/README.md](deploy/docker/README.md):

```bash
cd deploy/docker
cp portal.env.example portal.env && chmod 600 portal.env
docker compose up -d
docker compose exec portal infraportal setup-code
```

Windows Server mit IIS: [deploy/windows-iis/ANLEITUNG.md](deploy/windows-iis/ANLEITUNG.md).

Danach das Portal im Browser öffnen. Die **Ersteinrichtung** fragt nach dem Einrichtungscode und legt
den ersten Admin an. Davor gehört ein Reverse Proxy mit HTTPS, denn die Cookies gelten standardmäßig nur dort.

## Dokumentation

| Thema | Datei |
|---|---|
| Einstellungen, `portal.env`, Anwendungen auswählen | [docs/konfiguration.md](docs/konfiguration.md) |
| Benutzer, Rollen, Befehle, Backup, Monitoring | [docs/betrieb.md](docs/betrieb.md) |
| Überwachung: welches Zertifikat liefern die Adressen aus | [docs/ueberwachung.md](docs/ueberwachung.md) |
| Tickets in Azure DevOps | [docs/azure-devops.md](docs/azure-devops.md) |
| Suche über alle Anwendungen; Neuigkeiten (Beiträge über Neuerungen); Kalender des Portals (Abläufe, Wartungen, Fälligkeiten, Abo); Startseite mit eigenen Bausteinen | [docs/suche.md](docs/suche.md), [docs/neuigkeiten.md](docs/neuigkeiten.md), [docs/kalender.md](docs/kalender.md), [docs/startseite.md](docs/startseite.md) |
| Reifegrad je Server | [docs/reifegrad.md](docs/reifegrad.md) |
| Monats-, Wochen- und Schwachstellenbericht | [docs/berichte.md](docs/berichte.md) |
| API für Skripte, Grafana | [docs/api.md](docs/api.md) |
| Vorschlagslisten | [docs/vorschlagslisten.md](docs/vorschlagslisten.md) |
| Sicherheitsmodell | [docs/sicherheit.md](docs/sicherheit.md) |
| Betriebshandbuch (PDF, im Portal unter Info): Gliederung und neue Kapitel | [docs/betriebshandbuch/](docs/betriebshandbuch/) |
| Mitgelieferte Software mit Lizenz, Zweck und Quelle | [src/infraportal/lizenzen/software-liste.md](src/infraportal/lizenzen/software-liste.md) (im Portal: Fußzeile, „Lizenzen“) |
| Entwicklung und Releases | [docs/entwicklung.md](docs/entwicklung.md) |
| Regeln und Ablauf für Änderungen | [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md) |
| Änderungen je Version | [src/infraportal/CHANGELOG.md](src/infraportal/CHANGELOG.md) (im Portal unter Info > Release-Notizen) |

## Hilfe und Beiträge

Fragen und Fehler als Issue in diesem Repository, Sicherheitslücken nach [SECURITY.md](SECURITY.md).
Maintainer ist [mZ738](https://github.com/mZ738). Lizenz: [MIT](LICENSE). Die Symbole der
Anwendungen stammen aus Phosphor Icons (MIT) und Lucide (ISC):
[THIRD_PARTY_NOTICES.md](src/infraportal/lizenzen/THIRD_PARTY_NOTICES.md).
