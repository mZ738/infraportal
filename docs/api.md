# API für Skripte

Alle Endpunkte liegen unter `/api/v1` und gelten für das ganze Portal; jede Anwendung steuert ihre
bei. Die Übersicht mit Parametern, Antworten und Beispielen steht im Portal unter **API** (für
angemeldete Benutzer), die maschinenlesbare Beschreibung unter `/api/openapi.json`.

- Ein Skript meldet sich mit `Authorization: Bearer <Token>` an. Eine Sitzung aus dem Browser
  gilt hier nicht, und das Token öffnet umgekehrt keine Seite des Portals.
- Nach zehn Fehlversuchen in 15 Minuten ist die Adresse des Aufrufers für diese Zeit gesperrt (429).
  Ein richtiges, aber abgelaufenes oder gesperrtes Token zählt nicht als Fehlversuch.
- Die Seite **API** im Portal zeigt die Endpunkte je Anwendung, in derselben Reihenfolge wie die
  Auswahl beim Token, und kennzeichnet jeden mit **liest** oder **schreibt**. Admins sehen dazu
  den Reiter „Tokens“.
- Aufbau der Seite: drei Reiter. **Endpunkte** zeigt je Anwendung eine Zeile,
  ein Klick öffnet ihre Endpunkte, ein weiterer den einzelnen Endpunkt mit Parametern, Antworten
  und Beispiel; „Alle aufklappen“ öffnet alles (`/api?open=all`), `/api#api-<anwendung>` öffnet
  eine Anwendung. **Anmeldung und Fehler** (`/api?tab=anmeldung`) nennt den Kopf mit dem Token
  und die Kennungen der Fehler. **Tokens** (`/api?tab=tokens`, nur Admins) hat oben den Knopf
  „Token anlegen“; das Formular klappt dort auf und steht ohne Token und nach einem Fehler
  offen.

## Tokens je Client

Jedes Skript bekommt sein eigenes Token. Angelegt, angezeigt, gesperrt und gelöscht wird es von
Admins im Portal unter **API → Tokens**; in `portal.env` und in den Einstellungen steht kein
Token mehr. Ohne ein einziges Token ist die API aus (`404`, `code` `api_disabled`).

| Angabe | Bedeutung |
|---|---|
| Client | Name des Skripts oder Rechners, z. B. `inventar-skript`. Höchstens 80 Zeichen, eindeutig (Groß- und Kleinschreibung zählt nicht). Er steht im Audit-Log bei allem, was das Token ändert („API-Token: inventar-skript“). |
| Art | **nur lesen**, **nur schreiben** oder **lesen und schreiben**. Maßgeblich ist das Kennzeichen am Endpunkt auf der Seite API: „liest“ oder „schreibt“. `GET /api/v1/systems/checks` schreibt, weil es zum Heartbeat-Lauf gehört. |
| Anwendungen | Eine oder mehrere. Das Token gilt nur für die Endpunkte dieser Anwendungen (erster Abschnitt des Pfads hinter `/api/v1`); „Portal“ steht für `/overview` und `/suggestions`. Sonst `403`, `code` `token_scope`. |
| Ablauf | In Tagen, Vorgabe 365, höchstens 3650; leer = läuft nicht ab. Danach `401`, `code` `token_expired`. |

- **Wert:** Das Portal erzeugt ihn (64 Zeichen) und zeigt ihn nach dem Anlegen. Admins können
  ihn später jederzeit über „Anzeigen“ wieder aufrufen. In der Datenbank steht er verschlüsselt
  mit dem Schlüssel des Portals (`secret.key`, wie alle Secrets, siehe
  [konfiguration.md](konfiguration.md)); `secret-key --rotate` schlüsselt ihn mit um.
- **Ablauf im Blick:** 14 Tage vorher steht ein Hinweis auf der Seite API, und das
  [Monitoring](monitoring.md) meldet den Betriebsalarm `ApiTokenLaeuftAb` an die Ziele der
  Verwaltung (Messwert `portal_api_token_expiry_timestamp_seconds` je Client).
- **Verlängern gibt es nicht:** Ein neues Token anlegen, im Skript eintragen, das alte sperren
  oder löschen. Beide gelten bis dahin nebeneinander.
- **Sperren** gilt sofort und endgültig (`401`, `code` `token_revoked`); der Eintrag bleibt
  stehen, bis ihn jemand löscht.
- **Audit-Log:** Anlegen, Anzeigen, Sperren und Löschen stehen mit dem Namen des Clients im
  Audit-Log, der Wert nie. „Zuletzt benutzt“ in der Liste ist auf fünf Minuten genau.
- **Prometheus:** Der Benutzer `token` am Prometheus des Portals nimmt als Passwort das älteste
  gültige Token der Art „nur lesen“ für die Anwendung Monitoring ([monitoring.md](monitoring.md)).

### Tokens der mitgelieferten Skripte

Was die mitgelieferten Skripte brauchen:

| Skript | Art | Anwendungen |
|---|---|---|
| `system-abfrage.ps1`, `linux-abfrage.py` (Meldung, kurzer Lauf, Heartbeat) | nur schreiben | Server / Systeme |
| `portal-uebergabe.ps1` | nur schreiben | Server / Systeme, SAP (je nach Art der Übergabe) |
| `hana-abfrage.py` | nur schreiben | SAP |
| `lizenzen-melden.ps1` | nur schreiben | Lizenzen und Zugänge, Monitoring |
| Tickets für Zertifikate (`POST /certmanager/tickets/run`) | nur schreiben | Zertifikate |
| Vorschlagslisten füllen (`POST /suggestions/<Liste>`) | nur schreiben | Portal |
| Grafana oder eigene lesende Abfragen | nur lesen | die abgefragten Anwendungen |
| Grafana am Prometheus des Portals (Benutzer `token`) | nur lesen | Monitoring |

## Fehler

Jeder Fehler unter `/api/v1` hat dieselbe Form nach
[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) („Problem Details“),
`Content-Type: application/problem+json`:

```json
{
  "type": "about:blank",
  "title": "Unauthorized",
  "status": 401,
  "code": "token_expired",
  "detail": "Dieses Token ist abgelaufen"
}
```

- `detail` ist immer ein Text für Menschen, `code` eine feste Kennung für Skripte, `status` der
  HTTP-Status noch einmal.
- Bei einer ungültigen Anfrage (`422`, `code` `validation_error`) nennt `errors` zusätzlich jedes
  Feld: `"errors": [{"field": "query.limit", "message": "…"}]`.
- Die mitgelieferten Skripte nennen hinter dem Status zusätzlich `code`, etwa
  `HTTP 401 (token_expired)`; sonst nichts aus der Antwort.
- Erfolgreiche Antworten haben dieses Format nicht: Listen sind Listen, es gibt keine Seiten.
- Felder neben den fünf festen sind Erweiterungen nach RFC 9457: `errors` bei `422`, und bei den
  Zertifikats-Tickets (`502`) das Ergebnis des Laufs (siehe unten).

| `code` | Status | Bedeutung |
|---|---|---|
| `api_disabled` | 404 | Die API ist aus: Es gibt kein API-Token. |
| `token_invalid` | 401 | Token fehlt oder ist falsch. |
| `token_expired` | 401 | Das Token ist abgelaufen. |
| `token_revoked` | 401 | Das Token ist gesperrt. |
| `token_kind` | 403 | Die Art des Tokens erlaubt den Aufruf nicht (nur lesen oder nur schreiben). |
| `token_scope` | 403 | Das Token gilt nicht für diese Anwendung. |
| `rate_limited` | 429 | Zu viele Fehlversuche von dieser Adresse. |
| `database_busy` | 503 | Die Datenbank ist gerade belegt; `Retry-After` nennt die Sekunden (5). Ein Skript wartet so lange und versucht es noch einmal. |
| `validation_error` | 422 | Die Anfrage ist ungültig; `detail` nennt den Grund, `errors` die Felder. |
| `too_large` | 413 | Die Anfrage ist größer als die Grenze des Endpunkts. |
| `bad_request` | 400 | Die Anfrage lässt sich nicht verarbeiten; `detail` nennt den Grund. |
| `forbidden` | 403 | Der Aufruf ist nicht erlaubt. |
| `not_found` | 404 | Pfad, Eintrag oder Funktion gibt es nicht. |
| `method_not_allowed` | 405 | Der Pfad kennt diese Methode nicht. |
| `conflict` | 409 | Der Zustand des Eintrags lässt den Aufruf nicht zu. |
| `upstream_failed` | 502 | Ein angebundenes System hat den Aufruf abgelehnt oder ist nicht erreichbar; bei den Zertifikats-Tickets steht das Ergebnis des Laufs daneben. |
| `internal_error` | 500 | Fehler im Portal; Einzelheiten stehen nur in seinem Protokoll. |

**Größe einer Meldung:** Ein JSON-Body wird höchstens bis zur Grenze des Endpunkts
gelesen: 1 MB für `systems/report`, `systems/state`, `systems/heartbeat`, `monitoring/checks` und
`licenses/report`, 2 MB für `sap/report`. Nennt `Content-Length` mehr, antwortet das Portal `413`,
ohne den Body zu lesen; ohne die Angabe bricht es beim Überschreiten ab.

## Endpunkte

| Endpunkt | Wirkung |
|---|---|
| `GET /api/v1/overview` | Kennzahlen des Portals in einem Objekt, siehe „Grafana“ |
| `GET /api/v1/certmanager/certificates` | Zertifikate lesen, siehe „Grafana“ |
| `GET /api/v1/adperm/orders` | Aufträge der [AD-Berechtigungen](ad-berechtigungen.md), lesend, die neuesten zuerst; `limit` (Vorgabe 200, höchstens 5000) |
| `GET /api/v1/systems` | Server aus [Server / Systeme](systeme.md) mit Betriebssystem, Adressen, Patchstand, Hardware |
| `GET /api/v1/systems/health` | Zustand je Server: Patch-Stand, Neustart, vollstes Laufwerk, Prognose, Abfrage, Kennzeichen der Liste; `?attention=true` nur Server mit Hinweis |
| `GET /api/v1/systems/disks` | Laufwerke aller Server mit Belegung und Prognose |
| `GET /api/v1/systems/disks/history` | Verlauf der Belegung; `days` oder `from`/`to` in Millisekunden, `system` für einen Server |
| `GET /api/v1/systems/folders` | Ordnergrößen aller Server |
| `POST /api/v1/systems/report` | Meldung eines Servers entgegennehmen, Format in [systeme.md](systeme.md) |
| `GET /api/v1/systems/checks?collector=<Name>` | Prüfaufträge eines Zulieferers für die Server auf „extern“: Heartbeat und eingetragene Prüfungen, nur Ziele; zählt als schreibend |
| `POST /api/v1/systems/heartbeat` | Ergebnisse eines Heartbeat-Laufs: `collector` und `results` mit `server`, `check`, `probe`, `success`, `duration_seconds`; zugleich das Lebenszeichen des Zulieferers |
| `POST /api/v1/systems/state` | Kurzer Lauf eines bekannten Servers, dasselbe Format; übernimmt nur Neustart, Laufwerke, Dienste und geplante Aufgaben |
| `GET /api/v1/firewall/servers` | Server des [Firewall-Managements](firewall.md) mit Adressen und Zahl der Regeln; auch Client-Netze mit `kind` (`server` oder `client_net`), `net_type`, `owner`, `tenants` |
| `GET /api/v1/software/products` | Produkte der Anwendung [Software](software.md) mit verfügbarer Version |
| `GET /api/v1/software/updates` | Server mit älterer Version als im Ordner des Produkts |
| `GET /api/v1/vulnerabilities/findings` | Funde der Anwendung [Schwachstellen](schwachstellen.md), jeder einzeln; `state`, `remediation`, `severity`, `q`, `limit` |
| `GET /api/v1/vulnerabilities/hosts` | Rechner aus dem Security Center mit der Zahl offener Funde je Schweregrad |
| `POST /api/v1/sap/report` | Bericht des Skripts `hana-abfrage.py` für die Anwendung [SAP](sap.md): Zustand von HANA-Datenbanken |
| `GET /api/v1/sap/databases` | HANA-Datenbanken mit Zustand, Host, Version und Auffälligkeiten |
| `GET /api/v1/monitoring/metrics` | Messwerte im Textformat von Prometheus für das [Monitoring](monitoring.md) |
| `POST /api/v1/monitoring/checks` | Stand gemeldeter Prüfungen: `collector` und `checks` mit `name`, `status`, wahlweise `message`, `interval_minutes`, `team`. Format in [monitoring.md](monitoring.md) |
| `GET /api/v1/monitoring/checks` | Gemeldete Prüfungen mit ihrem Stand, eine Zeile je Prüfung |
| `POST /api/v1/licenses/report` | Lizenzzahlen eines Skripts für [Lizenzen und Zugänge](lizenzen.md): `source` und `entries` |
| `GET /api/v1/certmanager/monitoring` | Ziele der [Überwachung](ueberwachung.md) mit ausgeliefertem Zertifikat; `404`, wenn sie aus ist |
| `POST /api/v1/certmanager/tickets/run` | Tickets für fällige Zertifikate anlegen |
| `POST /api/v1/certmanager/tickets/run?dry_run=true` | nur melden, was entstünde |
| `POST /api/v1/firewall/servers/<Nr.>/rules/<Nr.>/ticket` | Ticket mit allen Ports einer Regel anlegen; `409`, wenn sie schon eines hat |

Antwort der Zertifikats-Tickets bei `200`:

```json
{
  "dry_run": false,
  "created": [
    {
      "certificate_id": 12, "name": "app.example.com", "not_after": "2026-12-01T09:00:00+00:00",
      "work_item_id": 4712, "url": "https://devops.example.com/Sammlung/Projekt/_workitems/edit/4712/",
      "error": null
    }
  ],
  "failed": [],
  "not_attempted": 0
}
```

Lehnt Azure DevOps ein Ticket ab, kommt `502` im [Fehlerformat](#fehler) mit
`code` `upstream_failed`; daneben stehen die vier Felder der Antwort oben:

```json
{
  "type": "about:blank", "title": "Bad Gateway", "status": 502, "code": "upstream_failed",
  "detail": "Azure DevOps hat 1 Ticket(s) nicht angelegt",
  "dry_run": false, "created": [], "failed": [{"certificate_id": 12, "…": "…"}], "not_attempted": 3
}
```

Täglicher Aufruf aus PowerShell, das Token kommt aus einer Datei, die nur das Dienstkonto lesen darf:

```powershell
$token = (Get-Content 'C:\ProgramData\portal-api\token.txt' -Raw).Trim()
$result = Invoke-RestMethod -Method Post -Uri 'https://apps.example.com/api/v1/certmanager/tickets/run' `
    -Headers @{ Authorization = "Bearer $token" }
$result.created | ForEach-Object { "Ticket $($_.work_item_id): $($_.name)" }
```

## Grafana

Dem Portal liegen fertige Dashboards bei. **Sie lesen das Prometheus des Portals**, nicht diese API:
[deploy/grafana/README.md](../deploy/grafana/README.md). Die lesenden Endpunkte bleiben für eigene
Abfragen und Skripte; der Rest dieses Abschnitts beschreibt eine solche Abfrage aus Grafana über das
Plugin Infinity.

`GET /api/v1/certmanager/certificates?expiring_within_days=45` liefert eine JSON-Liste, die kürzeste
Restlaufzeit zuerst: Name, Ablauf, `days_remaining`, `state` (`expired`, `critical`, `warning`,
`ok`; `warning` gilt bis zur größten Warnschwelle der Zertifikate, Vorgabe 30 Tage, wie in der
Oberfläche; `state_title` heißt entsprechend „Ablauf in N Tagen“), Status, Art, Team (`team`),
Mandant, Produkte, Systeme, Anwendungen, Verantwortlich (`owner`), Aussteller (`issuer`),
`external_dependency`, `archived`, Ticket-Nummer und Links, `not_after_month` (z. B. `2026-12`),
`state_title` (Zustand in Worten), `renewal` (ACME, ADCS, manuell oder leer), `weaknesses`
(Schwächen als Text, z. B. „RSA 1024 Bit, SHA-1-Signatur“, sonst leer) und `self_signed`
(selbstsigniert, ohne Root-CAs). PEM, Notizen und Workflow fehlen bewusst. Ohne `include_inactive=true` fehlen archivierte Zertifikate und solche mit
einem Status aus `CERT_TICKETS_SKIP_STATUSES`.

In Grafana passt das Plugin
[Infinity](https://grafana.com/docs/plugins/yesoreyeram-infinity-datasource/latest/) (laut Hersteller
ab Grafana 11.6). In der Datenquelle:

- Authentifizierung **Bearer Token**, im Feld **Token** ein Token der Art „nur lesen“ für die abgefragte Anwendung.
- **Allowed hosts** mit der Adresse des Portals, das ist bei Authentifizierung Pflicht.

In der Abfrage Typ JSON und die URL von oben.

```powershell
Invoke-RestMethod -Uri 'https://apps.example.com/api/v1/certmanager/certificates?expiring_within_days=45' `
    -Headers @{ Authorization = "Bearer $token" }
```

Geprüft mit Grafana 13.2.4 und Infinity 4.1.6, siehe die Anleitung der Dashboards.

## Vorschlagslisten füllen

`POST /api/v1/suggestions/<Liste>` nimmt eine Textdatei an, je Zeile ein Eintrag, und ergänzt damit
eine Vorschlagsliste. Systeme: `POST /api/v1/systems/report` nimmt die Meldung
eines Systems an, `GET /api/v1/systems` liefert alle Systeme, siehe [systeme.md](systeme.md).
Listen: `tenants`, `team`, `products`, `applications` (Anwendungen), `system` (Server / System), `kind`,
`status`, `owner`, `purpose`, `environment` (Umgebung), `net_type` (Art des Netzes),
soweit die zugehörige Anwendung aktiv ist.

```powershell
Invoke-RestMethod -Method Post -Uri 'https://apps.example.com/api/v1/suggestions/system' `
    -Headers @{ Authorization = "Bearer $token" } `
    -ContentType 'text/plain; charset=utf-8' -InFile .\server.txt
```

Antwort: `{"received": 120, "added": 3, "already_present": 117}`.

- **Keine Dopplungen:** Groß- und Kleinschreibung zählt nicht, auch nicht bei Umlauten; Leerzeichen
  am Rand und mehrfache Leerzeichen entfallen. Ein vorhandener Eintrag behält seine Schreibweise.
  Der Aufruf lässt sich also beliebig oft wiederholen.
- **Nur hinzufügen:** Was in der Datei fehlt, bleibt in der Liste. Entfernt wird im Portal.
- **Liste `system`:** Server, die über diesen Aufruf kommen, fragt das Portal
  automatisch ab; von Hand angelegte nicht. Ein schon vorhandener, von Hand angelegter Server
  wechselt beim ersten Import auf „automatisch“ und zählt dabei unter `already_present`.
  Einzelheiten: [systeme.md](systeme.md), „Name, Herkunft und Inventarisierung“.
- **Alles oder nichts:** Bei einer ungültigen Zeile (zu lang, Komma in einer Liste mit mehreren
  Werten) ändert sich nichts, `400` nennt in `detail` die Zeilennummer.
- **Datei:** UTF-8 oder UTF-16 mit BOM (`Out-File` unter Windows PowerShell), höchstens 1 MB.
