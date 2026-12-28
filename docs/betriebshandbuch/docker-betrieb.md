# Betriebsaufgaben unter Docker

Alle Befehle laufen im Ordner mit `docker-compose.yml` (`deploy/docker`). Das Compose-Projekt
heißt `apps`; Volumes heißen deshalb auf dem Host `apps_portal-data` und so weiter.

## Was läuft

| Container | Aufgabe | Erreichbar |
|---|---|---|
| `portal` | das Portal | `127.0.0.1:8090` auf dem Host (`PORTAL_PORT` in `.env`) |
| `prometheus` | Messwerte und Alarmregeln | nur im Netz `apps` |
| `alertmanager` | Versand der Alarme | nur im Netz `apps` |
| `blackbox` | Prüfungen der Erreichbarkeit | nur im Netz `apps` |
| `grafana` | Dashboards, nur mit `COMPOSE_PROFILES=grafana` | `127.0.0.1:3000` auf dem Host (`GRAFANA_PORT`) |
| `monitoring-init` | gibt beim Start die Volumes des Monitorings dem Konto der Container und endet | – |

Alle Container laufen schreibgeschützt, ohne Root (UID 10001) und ohne Capabilities und starten
nach einem Neustart des Hosts von selbst (`restart: unless-stopped`).

| Volume | Inhalt | Sichern |
|---|---|---|
| `portal-data` | Datenbank, Schlüsseldatei `portal.key`, Ordner `backup`, Ordner `git` | ja |
| `monitoring-config` | Konfiguration des Monitorings; schreibt das Portal neu | nein |
| `prometheus-data` | 40 Tage Verlauf der Messwerte | nein |
| `alertmanager-data` | Stummschaltungen | nach Bedarf |
| `grafana-data` | Einstellungen und eigene Dashboards in Grafana | wenn Grafana genutzt wird |

## Starten, Stoppen, Zustand

```sh
docker compose ps                      # Zustand; portal muss "healthy" sein
docker compose up -d                   # starten bzw. nach Änderungen übernehmen
docker compose restart portal          # nur das Portal neu starten
docker compose stop                    # alles anhalten, Daten bleiben
docker compose exec portal infraportal check   # Konfiguration prüfen
```

`docker compose down` entfernt die Container, die Volumes bleiben. **`docker compose down -v`
löscht die Volumes und damit Datenbank, Schlüsseldatei und Backups.**

Das Portal antwortet auf `GET /healthz` ohne Anmeldung mit `200` und `ok`, sobald es läuft und
seine Datenbank lesen kann. Der Healthcheck des Containers nutzt dieselbe Adresse.

## Protokolle

```sh
docker compose logs portal             # Portal; --since 1h, -f zum Mitlesen
docker compose logs alertmanager       # warum eine Benachrichtigung nicht ankam
docker compose logs prometheus
docker compose logs blackbox
```

Das Portal schreibt auf die Standardausgabe; wie lange Docker die Ausgabe aufbewahrt, bestimmt
der Log-Treiber des Hosts. `LOG_LEVEL` in `portal.env` stellt die Ausführlichkeit ein, `LOG_FILE`
schreibt zusätzlich in eine Datei (der Pfad muss dann in einem Volume liegen).

## Konfiguration ändern

- **Einstellungen** stehen im Portal unter **Verwaltung** und gelten ohne Neustart.
- **Start-Werte** in `portal.env` und Werte in `.env` (Version, Ports, Profil) gelten nach
  `docker compose up -d`.

## Sicherung

Das Portal sichert die Datenbank selbst nach `/data/backup` im Volume `portal-data`
(**Verwaltung → Betrieb**, Abschnitt „Backup“). Das Volume liegt auf demselben Host: Die Dateien
müssen zusätzlich wegkopiert werden.

```sh
docker compose exec portal infraportal backup          # Backup jetzt, geprüft
docker compose cp portal:/data/backup/. /pfad/zur/sicherung/
docker compose cp portal:/data/portal.key /pfad/zum/schluessel/portal.key   # einmal, getrennt ablegen
```

Zur Sicherung gehören außerdem `portal.env`, `.env` und `docker-compose.yml`, wenn sie geändert
wurden. Die Schlüsseldatei ändert sich nie; sie wird einmal und getrennt von den Backups
abgelegt. Was ein Backup enthält und was nicht, steht im Kapitel „Betrieb“, Abschnitt „Backup“.

## Wiederherstellen

1. Portal anhalten: `docker compose stop portal`.
2. Backup an die Stelle der Datenbank legen. Die Dateien `-wal` und `-shm` der alten Datenbank
   müssen weg:

   ```sh
   docker compose run --rm --entrypoint sh portal -c \
     'rm -f /data/portal.sqlite3-wal /data/portal.sqlite3-shm && cp /data/backup/<Backup>.sqlite3 /data/portal.sqlite3'
   ```

   Liegt das Backup nicht mehr im Volume, vorher hineinkopieren:
   `docker compose cp <Backup>.sqlite3 portal:/data/backup/`.
3. Gehört ein `portal-<Zeit>-git.zip` dazu: den Ordner `/data/git` leeren und das ZIP dorthin
   entpacken (Kapitel „Betrieb“, Abschnitt „Backup“).
4. Starten: `docker compose up -d`, dann `docker compose ps` und im Portal die Seite **Info**
   ansehen.

Ein Backup einer älteren Version migriert das Portal beim Start. Das Backup einer neueren Version
lehnt es ab.

## Wiederanlauf auf einem neuen Host

Gebraucht werden: `docker-compose.yml`, `portal.env` und `.env` im Stand der laufenden Version,
ein Backup der Datenbank, die Schlüsseldatei und der Zugang zum Image.

1. Docker mit Compose installieren, die drei Dateien in einen Ordner legen, `chmod 600 portal.env`.
2. Am Registry anmelden und das Image holen: `docker login ghcr.io`, `docker compose pull`.
3. Schlüsseldatei und Backup in das Volume bringen und das Backup zur Datenbank machen, bevor
   das Portal zum ersten Mal startet (sonst legt es eine leere Datenbank an):

   ```sh
   docker compose run --rm --no-deps --entrypoint sh -v /pfad/zur/sicherung:/sicherung:ro portal -c \
     'cp /sicherung/portal.key /data/portal.key && cp /sicherung/<Backup>.sqlite3 /data/portal.sqlite3'
   ```

4. Starten: `docker compose up -d`. Reverse Proxy und DNS auf den neuen Host zeigen lassen.
5. Prüfen wie unter „Nach einem Wiederanlauf prüfen“ im Kapitel „Notfall und Wiederanlauf“.

Fehlt die Schlüsseldatei, startet das Portal trotzdem; die Passwörter und Tokens der Anbindungen
sind dann neu einzugeben. Schritt 3 ist mit den üblichen Mitteln von Docker
beschrieben und für dieses Handbuch nicht auf einem zweiten Host durchgespielt worden: Der
Wiederherstellungstest des Betreibers (Betreiberblatt) zeigt, ob er in seiner Umgebung so läuft.

## Zertifikat und Reverse Proxy

Zertifikat und HTTPS liegen beim Reverse Proxy des Betreibers, nicht beim Portal. Was der Proxy
weiterreichen muss, steht im Kapitel „Installation und Update unter Docker“, Abschnitt „Reverse
Proxy“.

## Entfernen

```sh
docker compose down          # Container weg, Daten bleiben in den Volumes
docker compose down -v       # auch die Volumes: Datenbank, Schlüssel und Backups sind gelöscht
```

Vor dem endgültigen Entfernen: Kapitel „Außerbetriebnahme“.
