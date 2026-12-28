# Docker

Das Portal läuft als ein gehärteter Container (schreibgeschützt, ohne Root, ohne Capabilities) und
lauscht nur auf `127.0.0.1:8090`. Davor gehört ein Reverse Proxy mit HTTPS.

## Installation

```bash
cd deploy/docker
cp portal.env.example portal.env
chmod 600 portal.env
docker compose up -d
docker compose ps
```

Danach das Portal im Browser öffnen. Die **Ersteinrichtung** legt den ersten Admin an und fragt nach
dem Einrichtungscode:

```bash
docker compose exec portal infraportal setup-code
```

Weitere Benutzer: im Portal unter **Verwaltung** oder
`docker compose exec portal infraportal create-user <name>`.

## Anwendungen auswählen

Installiert sind immer alle Anwendungen. Ein- und ausgeschaltet und sortiert werden sie im Portal
unter **Verwaltung → Anwendungen**, ohne Neustart. `ENABLED_APPS` in `portal.env` gilt seit 1.40.0
nicht mehr; ein vorhandener Wert wird beim ersten Start einmalig übernommen, danach kann die Zeile
weg. Eine ausgeschaltete Anwendung hat keine Adressen und keinen Menüeintrag; ihre Daten bleiben in
der Datenbank.

## Update

Neue Version in `.env` (`PORTAL_VERSION`) oder in `docker-compose.yml` eintragen, dann:

```sh
docker compose pull
docker compose stop portal
docker compose run --rm portal backup --before-update <bisherige Version>   # ab 1.17.0
docker compose up -d
```

Die Sicherung läuft mit dem **neuen** Image, migriert aber nichts: Sie behält das Schema der
bisherigen Version, damit ein Rückweg möglich bleibt (docs/betrieb.md, „Vor einem Update“). Ein
Image vor 1.17.0 kennt die Option nicht. Die Datenbank migriert erst der Start mit `up -d`.

Seit 3.70.2 sichert der Start selbst, bevor er migriert, wenn keine Sicherung desselben Schemas
aus der letzten Stunde vorliegt. Der Handschritt oben ist damit nicht mehr nötig, nennt aber die
bisherige Version im Dateinamen; ohne ihn steht dort die zuletzt gelaufene Version
(docs/betrieb.md, „Sicherung beim Start“).

## Zurück auf die bisherige Version

Den laufenden Stand sichern, dann die bisherige Version in `.env` (`PORTAL_VERSION`) oder in
`docker-compose.yml` eintragen und deren Sicherung vor dem Update einspielen:

```sh
docker compose stop portal
docker compose run --rm --no-deps portal backup --before-update <laufende Version>   # noch mit dem laufenden Image
# jetzt die bisherige Version eintragen
docker compose run --rm --no-deps --entrypoint sh portal -c \
  'rm -f /data/portal.sqlite3-wal /data/portal.sqlite3-shm &&
   cp /data/backup/portal-vor-update-<bisherige Version>-<Zeit>.sqlite3 /data/portal.sqlite3'
docker compose up -d
```

Ohne die Sicherung startet eine ältere Version nicht, wenn das Update das Schema der Datenbank
erhöht hat.

## Tickets und API einrichten (optional)

Seit 1.19.0 im Portal unter **Verwaltung**: Azure DevOps unter **Portal > Anbindungen**, Projekt
und Zuweisung auf der Seite der Anwendung. Die API-Tokens legt ein Admin seit 4.0.0 auf der
Seite **API**, Reiter „Tokens“ an, je Client eines ([docs/api.md](../../docs/api.md)). Tokens speichert das Portal verschlüsselt mit
dem Schlüssel aus `SECRET_KEY_FILE` (ohne Eintrag `/data/portal.key`, siehe
[docs/konfiguration.md](../../docs/konfiguration.md#passwörter-und-tokens)). Danach:

**Empfohlen: die Schlüsseldatei nicht im Volume der Datenbank.** Ohne `SECRET_KEY_FILE` liegt sie
als `/data/portal.key` neben der Datenbank; eine Sicherung des Volumes `portal-data` enthält dann
beides, und wer sie hat, liest alle Secrets. Besser die Datei getrennt bereitstellen, etwa als
Compose-Secret (`secrets:` mit `file: ./portal.key`, im Container `/run/secrets/portal_key`) oder
als eigenes Volume, und `SECRET_KEY_FILE` in `portal.env` darauf setzen. Ein bestehender Schlüssel
wird dafür nur verschoben, nicht neu erzeugt; sonst sind die gespeicherten Secrets unlesbar. Die
Datei einmal getrennt von den Backups sichern. Einen neuen Schlüssel stellt
`infraportal secret-key --rotate` vorn an und verschlüsselt alle Werte neu; der bisherige bleibt
zum Lesen in der Datei. Eine als Compose-Secret eingehängte Datei ist schreibgeschützt: Dann auf
dem Host wechseln oder vorher als Volume einhängen.

```sh
docker compose exec portal infraportal check
docker compose exec portal infraportal certificate-tickets --dry-run
docker compose exec portal infraportal certificate-tickets --validate
```

Ablauf: [docs/azure-devops.md](../../docs/azure-devops.md), Grafana: [docs/api.md](../../docs/api.md).

## AD-Berechtigungen einrichten (optional)

Im Portal unter Verwaltung > Portal > Anbindungen, Abschnitt „AD-Zugang“: Benutzer (UPN) und Passwort; unter
Verwaltung > AD-Berechtigungen die Ablage der Aufträge. Der Container braucht TCP 636 und 3269 zu
den Domänencontrollern; deren CA muss im Image bekannt sein, sonst als PEM einhängen und den Pfad
im Feld „CA-Datei der Domänencontroller“ eintragen.

- **Ablage auf einer Freigabe** (`\\server\freigabe\auftraege.csv`): Das Portal schreibt selbst per SMB mit
  dem AD-Benutzer. Kein Mount nötig, nur TCP 445 zum Dateiserver.
- **Lokale Ablage**: Der Container ist schreibgeschützt; ein Verzeichnis einhängen, z. B. in
  `docker-compose.yml` unter `volumes:` die Zeile `- ./auftraege:/auftraege`, und als Ablage
  `/auftraege/auftraege.csv` eintragen. Das Verzeichnis muss für den Benutzer des Containers
  (UID 10001) beschreibbar sein.

```sh
docker compose up -d
docker compose exec portal infraportal check
docker compose exec portal infraportal set-ad-account alice amuster
```

Danach im Portal unter Verwaltung → AD-Berechtigungen Mandanten,
Applikationen und AD-Gruppen anlegen und je Mandant „AD prüfen“. Beschreibung: [docs/ad-berechtigungen.md](../../docs/ad-berechtigungen.md).

## Backup

Das Portal sichert regelmäßig nach `/data/backup` im Volume (seit 1.19.0 ohne Einstellung; ein
anderer Ordner unter Verwaltung > Portal > Betrieb), von Hand:
`docker compose exec portal infraportal backup`. Die Dateien zusätzlich vom Host wegkopieren.
Wiederherstellen: siehe [docs/betrieb.md](../../docs/betrieb.md#backup).

## Grafana (optional, seit 3.38.0)

In `.env` `COMPOSE_PROFILES=grafana` und `GRAFANA_PUBLIC_URL` setzen, dann `docker compose up -d`.
Seit 3.39.0 geht auch eine Unterseite des Portals, `https://<Portal>/grafana`: Der Proxy reicht
`/grafana/` **unverändert** (ohne den Pfad abzuschneiden) an `127.0.0.1:3000` weiter, alles andere
wie bisher an das Portal. Sonst eine eigene Adresse `https://<Name>[:<Port>]` ohne Pfad mit eigenem
Eingang am Proxy (`GRAFANA_PORT` in `.env` ändert den Port am Host). Im Portal muss
`BASE_URL` gesetzt sein. Anmeldung, Rollen und Neustart: [docs/monitoring.md](../../docs/monitoring.md),
„Grafana im Bündel“.

## Reverse Proxy

Die ganze Adresse an `127.0.0.1:8090` weiterleiten und `X-Forwarded-For` sowie
`X-Forwarded-Proto` setzen. Läuft der Proxy nicht auf dem Host, seine Adresse über `APPS_GATEWAY`
in `.env` eintragen; sonst teilen sich alle Clients eine Login-Drosselung (Warnung im Log).

Das Netz `apps` der Compose-Datei hat ein festes Subnetz, damit das Gateway bekannt ist und in
`FORWARDED_ALLOW_IPS` stehen kann. Vorgabe `172.31.250.0/24`; überschneidet es sich mit einem
vorhandenen Netz, in `.env` `APPS_SUBNET` setzen und `APPS_GATEWAY` auf dessen Gateway (Vorgabe
`172.31.250.1`, daraus wird `FORWARDED_ALLOW_IPS`).

Ein eigener Upload-Grenzwert im Proxy muss zu `MAX_UPLOAD_BYTES` passen (Standard 1 MiB).

Seit 4.6.0 liegt eine Wartungsseite bei, die der Proxy zeigt, solange das Portal nicht antwortet,
etwa während `up -d`: [`../wartung/README.md`](../wartung/README.md), mit einem Beispiel für Traefik.
