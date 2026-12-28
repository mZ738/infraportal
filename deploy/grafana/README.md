# Grafana-Dashboards

13 Dashboards zeigen, was im Portal Aufmerksamkeit braucht. **Seit 3.38.0 bringt das Portal
auf Wunsch ein eigenes Grafana mit, in dem sie schon stehen** ([docs/monitoring.md](../../docs/monitoring.md),
„Grafana im Bündel“). Diese Anleitung gilt für ein vorhandenes Grafana außerhalb. Die
Dashboard-Dateien liegen seit 3.38.0 unter
[src/infraportal/monitoring/dashboards](../../src/infraportal/monitoring/dashboards/) (im
Windows-Paket weiter im Ordner `grafana`); erzeugt werden sie mit `erzeugen.py` hier. Seit 3.4.0 lesen sie das
**Prometheus des Portals** (Datenquelle vom Typ Prometheus). Bis 3.3.0 lasen sie die API des
Portals über das Plugin Infinity; das Plugin ist dafür nicht mehr nötig.

**Einzustellen sind nur die Adresse des Prometheus und die Anmeldung.** Beides steht in der
Datenquelle von Grafana. Die Dashboards nennen nur Abfragen und passen deshalb unverändert zu
jedem Portal.

| Dashboard | Datei | Frage |
|---|---|---|
| Portal: Übersicht | `portal-uebersicht.json` | Was braucht Aufmerksamkeit, und wohin zuerst? |
| Portal: Zertifikate | `portal-zertifikate.json` | Was läuft wann ab, und liefern die Adressen das richtige Zertifikat aus? |
| Portal: Server | `portal-server.json` | Patch-Stand, Speicherplatz mit Prognose und Verlauf, Ordnergrößen, Befunde, Software-Updates |
| Portal: Alarme | `portal-alarme.json` | Was steht gerade an, und wie hat es sich entwickelt? (neu seit 3.4.0) |
| Portal: Betrieb | `portal-betrieb.json` | Läuft die Abfrage des Portals, und was umfasst der Bestand? (neu seit 3.4.0) |
| Portal: Schwachstellen | `portal-schwachstellen.json` | Funde aus Tenable Security Center: offen, überfällig, behoben; je Server und je Fund (neu seit 3.6.0) |
| Portal: Verfügbarkeit | `portal-verfuegbarkeit.json` | Wie viel Prozent der Zeit war jeder Server erreichbar, ohne Wartung? (neu seit 3.11.0) |
| Portal: Tickets | `portal-tickets.json` | Liegengebliebene Tickets, Termin überschritten, Bestand je Status und Projekt, Verlauf (neu seit 3.29.0) |
| Portal: Reifegrad | `portal-reifegrad.json` | Reifegrad je Server, woran es liegt, Verlauf (neu seit 3.29.0) |
| Portal: AD-Gruppen | `portal-ad-gruppen.json` | Beobachtete AD-Gruppen: Mitglieder, Änderungen, Prüfbarkeit; ohne Namen (neu seit 3.29.0) |
| Portal: Automic | `portal-automic.json` | Läufe aus Automic: Fehler, Hänger, ausbleibende Jobs, Stille, Abruf; Objektnamen nur betroffener Läufe (neu seit 3.40.0) |
| Portal: SAP | `portal-sap.json` | SAP-Systeme: Stufe je Datenbank, Befunde, Backups (Alter, Größe, Dauer), Zertifikate der HANA, Jobs und Auffälligkeiten je Mandant; Auswahl „SAP-System“; ohne das Grafana-Plugin für SAP HANA (neu seit 3.45.0) |
| Portal: Lizenzen und Zugänge | `portal-lizenzen.json` | Ablauf von Lizenzen und Zugängen, Auslastung, gescheiterte Abrufe; Namen nur betroffener Einträge (neu seit 3.41.0). Seit 3.42.0 Panel „Nutzung im Verlauf“ (gekauft und genutzt je Lizenz, Auswahl „Lizenz“; 40 Tage, der vollständige Verlauf steht im Portal) und Kachel und Tabelle „Gesperrt“ (gesperrte AD-Konten) |

Die Übersicht ist der Einstieg; oben führen Links zu den anderen. In den Tabellen führt der Name
eines Zertifikats oder Servers auf seine Seite im Portal (dafür muss im Portal `BASE_URL` gesetzt
sein).

## Voraussetzungen

- Portal ab 3.4.0 mit eingeschaltetem Monitoring (Prometheus und Alertmanager des Bündels).
- Prometheus des Portals ist für Grafana erreichbar: über HTTPS mit Anmeldung, siehe
  [docs/monitoring.md](../../docs/monitoring.md), „Prometheus für Grafana“. Unter Windows/IIS
  richtet `install.ps1` das seit 3.4.1 von selbst auf Port 9443 ein.
- Im Portal ein Lese-Token: Seite API → Tokens, Art „nur lesen“, Anwendung Monitoring (seit
  4.0.0; bis 3.x `API_READ_TOKEN`, das beim Update übernommen wird). Mit ihm lässt sich nichts
  ändern. Gibt es mehrere solche Tokens, gilt für Prometheus das älteste gültige.
- Grafana vertraut dem Zertifikat des Portals. Kein Plugin nötig: Die Datenquelle Prometheus
  bringt Grafana mit.

## Einrichten

1. **Datenquelle anlegen.** Connections → Data sources → Add data source → **Prometheus**:
   - Name: frei, z. B. „Infrastruktur-Portal“
   - Prometheus server URL: `https://<Name des Portals>:<Port>`, ohne Pfad
   - Authentication: **Basic authentication**, User `token`, Password das Lese-Token
   - Interval behaviour → **Scrape interval: `1m`**
   - Save & test

   Alle Felder mit Wert und Grund: [docs/monitoring.md](../../docs/monitoring.md), „Datenquelle
   in Grafana“. Als Datei statt in der Oberfläche: [`datenquelle.yaml`](datenquelle.yaml).
2. **Dashboards importieren.** Dashboards → New → Import, die 13 JSON-Dateien nacheinander.
   Gibt es nur eine Prometheus-Datenquelle, ist sie schon gewählt. Gibt es mehrere, zeigt die
   Auswahl „Portal“ oben im Dashboard alle (seit 3.4.2 ohne Filter auf den Namen) und steht
   zunächst auf der Standard-Datenquelle von Grafana: dort die des Portals wählen, sonst bleiben
   die Kacheln leer.

Mehrere Portale: je Portal eine Datenquelle anlegen. Die Auswahl „Portal“ oben im Dashboard
schaltet zwischen ihnen um.

## Provisioning statt Import (seit 3.38.0)

Grafana kann Datenquelle und Dashboards aus Dateien lesen und prüft sie regelmäßig auf Änderungen
([Grafana, Provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)).
Dann gibt es keinen Import von Hand, und nach einem Update des Portals genügt es, die neuen
Dateien hineinzukopieren.

| Datei aus dem Paket | Ziel in Grafana (Linux-Paket bzw. Docker-Image) |
|---|---|
| `datenquelle.yaml` | `/etc/grafana/provisioning/datasources/infrastruktur-portal.yaml`; Adresse und Weg zum Token anpassen |
| `dashboards.yaml` | `/etc/grafana/provisioning/dashboards/infrastruktur-portal.yaml` |
| `portal-*.json` | `/var/lib/grafana/dashboards/infrastruktur-portal/` (der Pfad steht in `dashboards.yaml`) |

Unter Windows liegen die beiden Ordner für das Provisioning unter `conf\provisioning\` des
Grafana-Ordners; den Pfad der Dashboards in `dashboards.yaml` entsprechend setzen.

- Grafana braucht für die neuen Dateien einen Neustart; danach liest es den Ordner der Dashboards
  jede Minute neu. Bei einem Update des Portals reicht es, die `portal-*.json` zu ersetzen.
- Die Dashboards stehen im Ordner „Infrastruktur-Portal“ und sind schreibgeschützt: Speichern
  meldet „Cannot save provisioned dashboard“. Eigene Änderungen als Kopie unter neuem Namen
  speichern; die bleibt beim Update.
- Die Auswahl „Portal“ steht zuerst auf der Datenquelle mit der uid `infrastruktur-portal` aus
  `datenquelle.yaml`.
- Wer die Dashboards bisher von Hand importiert hat: diese Kopien löschen, sonst stehen sie
  doppelt da (gleiche uid in einem anderen Ordner nimmt Grafana nicht zweimal).

## Was die Zahlen bedeuten

Die Kennzeichen rechnet das Portal; Prometheus speichert sie jede Minute.

| Kennzeichen | Bedeutung |
|---|---|
| Alarme kritisch / Warnung | Alarme aus den Regeln des Portals, die gerade anstehen (`ALERTS`) |
| Zertifikate abgelaufen, Ablauf in 7 / 30 Tagen | aktive Zertifikate des Inventars, ohne archivierte und ohne solche mit ausgenommenem Status |
| Adressen mit anderem Zertifikat | überwachte Adressen, die ein anderes oder ein unbekanntes Zertifikat ausliefern |
| Patchday fehlt, Neustart ausstehend | Patch-Stand aus Server / Systeme |
| Laufwerke unter 10 % frei | Laufwerke mit weniger als 10 % freiem Platz |
| Voll in (Tagen) | Prognose des Portals; fehlt, solange es keine rechnen kann |
| Abfrage gescheitert | Server auf „automatisch“, die das Portal zuletzt nicht abfragen konnte |
| Meldung veraltet | letzte Meldung oder Abfrage älter als 7 Tage |
| Software-Updates | Installationen mit älterer Version als im Ordner des Produkts |

Server mit Inventarisierung „keine“ stehen nur in der Liste der Server; Befunde, Laufwerke und
Alarme gibt es für sie nicht.

## Die neuen Dashboards (seit 3.29.0)

- **Tickets:** Zahlen der Ticket-Übersicht. Ein Wert je Abruf aus Azure DevOps (Vorgabe alle
  sechs Stunden); dazwischen bleibt die Linie stehen. Oben die Auswahl „Projekt“.
- **Reifegrad:** dieselbe Bewertung wie die Seite im Portal, alle fünf Minuten neu gerechnet.
- **AD-Gruppen:** Zahlen des AD-Gruppen-Wächters, ohne Namen. Die Reihen gibt es nur, wenn
  der Wächter Änderungen melden soll (Einstellung „Änderungen als Warnung melden“).

Reihen: `portal_tickets_stale`, `portal_tickets_due_passed`, `portal_tickets_unassigned`
(je `project`), `portal_tickets_state` (`project`, `state`, `category`),
`portal_tickets_done_today`, `portal_tickets_last_fetch_timestamp_seconds`,
`portal_maturity_average_percent`, `portal_maturity_servers` (`band`),
`portal_maturity_check_servers` (`check`, `title`, `result`), `portal_system_maturity_percent`
(`server`, `server_id`), `portal_ad_group_members`, `portal_ad_group_changes`,
`portal_ad_group_check_failed` (`domain`, `group`).

## Die Reihen

Alle Reihen beginnen mit `portal_`. Die wichtigsten für eigene Abfragen:

| Reihe | Labels | Wert |
|---|---|---|
| `portal_system_info` | `server`, `server_id`, `os`, `build`, `patch`, `last_update`, `inventory` | 1 |
| `portal_system_disk_free_ratio`, `…_size_bytes`, `…_free_bytes` | `server`, `disk` | Anteil 0 bis 1, Byte |
| `portal_system_cpu_usage_ratio`, `portal_system_memory_available_ratio`, `portal_system_memory_available_bytes` (seit 3.60.0) | `server` | Anteil 0 bis 1 (CPU: Mittel zwischen zwei Läufen), Byte |
| `portal_system_load_threshold_ratio` (seit 3.60.0) | `server`, `resource` (`cpu`, `memory`), `level` (`warning`, `critical`) | Schwelle des Servers, Anteil 0 bis 1 |
| `portal_system_disk_forecast_days` | `server`, `disk`, `uncertain` | Tage, bis das Laufwerk voll ist |
| `portal_system_boot_timestamp_seconds`, `…_last_report_timestamp_seconds` | `server` | Unixzeit |
| `portal_system_finding` | `server`, `check` | 1 je Prüfung, die anschlägt |
| `portal_system_task_failed` | `server`, `task`, `result`, `result_text` | letzte Ausführung (Unixzeit) |
| `portal_system_restart_timestamp_seconds` (seit 3.63.0) | `server`, `server_id` | jüngster unerwarteter Neustart, der nicht als geklärt markiert ist (Unixzeit) |
| `portal_automic_run_failed_timestamp_seconds` (seit 3.63.0) | `run_id` | Ende des Fehllaufs, sonst seine Aktivierung (Unixzeit); nur für Läufe mit `portal_automic_run_failed` |
| `portal_ad_group_last_change_timestamp_seconds` (seit 3.63.0) | `domain`, `group` | jüngste Änderung der Gruppe, die nicht als geklärt markiert ist (Unixzeit) |
| `portal_system_service_waiting` (seit 3.60.0) | `server`, `server_id`, `service`, `requirement` | 1 je Dienst, den der automatische Start wegen einer Voraussetzung nicht startet |
| `portal_system_service_stopped` | `server`, `service` | 1 |
| `portal_system_folder_size_bytes`, `…_files` | `server`, `path` | Byte, Anzahl |
| `portal_certificate_expiry_timestamp_seconds` | `certificate`, `certificate_id`, `status`, `team`, `systems`, `ticket` | Ablauf (Unixzeit) |
| `portal_endpoint_info` | `endpoint`, `status`, `origin` | 1 |
| `portal_software_update_available` | `server`, `product`, `installed`, `available` | 1 |
| `portal_system_vulnerabilities`, `…_overdue` | `server`, `server_id`, `severity`, `remediation` | Zahl offener bzw. überfälliger Funde (seit 3.6.0) |
| `portal_vulnerabilities_fixed` | `severity`, `remediation` | Zahl behobener Funde im aufbewahrten Zeitraum |
| `portal_vulnerability_due_timestamp_seconds` | `server`, `host_id`, `plugin`, `plugin_id`, `port`, `protocol`, `severity`, `remediation`, `exploit`, `external`, `first_seen` | Frist eines offenen Fundes (Unixzeit); eine Reihe je Fund bis zur Grenze |
| `portal_vulnerability_fixed_timestamp_seconds` | wie oben | behoben am (Unixzeit); eine Reihe je Fund bis zur Grenze |
| `probe_success` (Job `blackbox`), `portal_probe_success` | `server`, `server_id`, `check`, `probe`, gegebenenfalls `parent`, `collector` | 1 = erreichbar; Blackbox Exporter bzw. Zulieferer |
| `portal_maintenance` | `server` | 1, solange der Server in Wartung ist (seit 3.11.0) |
| `portal_vulnerabilities_listed` | `state` | Funde mit eigener Reihe (`open`, `fixed`) |
| `portal_vulnerabilities_today` | `severity`, `change` | Funde des laufenden Tages: `new`, `closed`, `unchanged` (seit 3.7.0) |
| `portal_vulnerabilities_last_success_timestamp_seconds` | – | letzter erfolgreicher Abruf (Unixzeit) |
| `ALERTS` | `alertname`, `severity`, `server`, … (mit `source="portal"`) | 1, solange der Alarm ansteht |

## Grenzen

- Prometheus fragt das Portal einmal je Minute ab; die Dashboards laden ebenso oft neu. Das
  Portal selbst erfährt Neues mit dem kurzen Lauf (alle 15 Minuten) bzw. der vollen Abfrage.
- Der Verlauf reicht so weit zurück, wie Prometheus speichert (Vorgabe des Bündels: 40 Tage),
  und beginnt mit dem Update auf 3.4.0. Ältere Messpunkte der Laufwerke aus der Datenbank des
  Portals stehen nicht in Prometheus.
- Texte stehen als Labels an den Reihen. Ändert sich ein Text (z. B. der Patch-Stand eines
  Servers), beginnt eine neue Reihe; die Tabellen zeigen immer den aktuellen Stand.
- Prometheus kennt keine Lese-Rolle. Der HTTPS-Zugang lässt deshalb nur lesende Abfragen durch;
  Alarmregeln und Stummschaltungen ändert man im Portal, nicht in Grafana.
- Ein Lese-Token mit mehr als 72 Zeichen gilt für Prometheus nicht.

## Ändern

Die JSON-Dateien entstehen aus [`erzeugen.py`](erzeugen.py): dort ändern, dann
`python deploy/grafana/erzeugen.py`. Ein Test prüft, dass Dateien und Skript zusammenpassen und
dass jede Reihe `portal_*`, die eine Abfrage nennt, vom Portal geliefert wird.
