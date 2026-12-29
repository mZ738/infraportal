# Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt && pip install -e ".[dev]"
ruff check . && ruff format --check . && pyright && lint-imports && pytest -W error -n auto
pytest -W error --testmon   # während der Arbeit: nur Tests zu geändertem Python-Code
```

| Pfad | Inhalt |
|---|---|
| `src/infraportal/web/` | Oberfläche des Portals (seit 2.0.0 ein Paket): `app.py` baut zusammen, `apps.py` legt die Anwendungen an, `app_mounts.py` hängt sie ein, `context.py` reicht Dienste und Helfer weiter, dazu `sessions.py`, `lifespan.py`, `middleware.py` und `common.py`. Je Bereich ein Modul: Anmeldung und Konto (`auth`, `account`), Verwaltung (`admin_*`: Benutzer, Berechtigungen, Änderungsprotokoll, Einstellungen, Anwendungen, Suche, Team fehlt, AD-Berechtigungen; `settings_notes`), Portal-Seiten (`suggestions`, `search`, `refs`, `api_pages`, `api_mounts`, `backgrounds_web`, `calendar_feed`, `report_redirect`) und Brücken zwischen Anwendungen (`*_bridge`, `task_notifications`, `followups`; `default_target` ist ihr gemeinsamer Versand an das Standardziel einer Person) |
| `src/infraportal/ui/kit.py` | gemeinsamer Unterbau der Anwendungen |
| `src/infraportal/suggestions.py` | Vorschlagslisten |
| `src/infraportal/integrations/azuredevops/` | zentrale Anbindung an Azure DevOps: `client.py` (Arbeitselemente), `config.py` (`AZDO_*`), `template.py` (Ticket-Vorlagen prüfen und füllen), `licensing.py` (Ablauf des eigenen PAT) |
| `src/infraportal/api.py` | zentrale API für Skripte: Token-Prüfung, Drosselung, Übersicht; hängt die Router ein, die `web/api_mounts.py` je Anwendung zusammenstellt. Seit 4.0.0 dazu `apitokens.py` (Tokens je Client), `apiformat.py` (ein Fehlerformat, `read_json_body` mit Größengrenze) und `web/api_tokens.py` (Verwaltung der Tokens auf der Seite API) |
| `src/infraportal/db.py` | Datenbankzugriff, liest die Migrationen ein |
| `src/infraportal/migrations/` | Schema aller Module: je Schema-Version eine Datei `NNNN.sql` |
| `src/infraportal/<anwendung>/` | je Anwendung ein Paket (18, Liste: `KNOWN_APPS` in `config.py`), dazu `notifications/` (persönliche Benachrichtigungen, seit 3.44.0) |
| `src/infraportal/<anwendung>/web/` | Oberfläche einer Anwendung: `app.py` (`create_app`), `context.py`, `common.py` und je Bereich ein Modul mit `create_router(ctx)`. So gebaut sind 18: `adcompare`, `adperm`, `adwatch`, `automic`, `certificates`, `docs`, `firewall`, `git`, `licenses`, `monitoring`, `reports`, `sap`, `software`, `systems`, `tasks`, `ticketboard`, `tickets`, `vulnerabilities`. `notifications` hat das Paket ohne `app.py`: Das Portal hängt seine Router selbst ein und reicht ihm einen `NotificationsContext` (`web/context.py`) |
| `deploy/` | Dockerfile, Compose, Windows-Paket, Installer, lokaler Release |

Regeln: [AGENTS.md](../AGENTS.md). Ablauf einer Änderung, Release-Notizen und Release, auch ohne
GitHub Actions: [CONTRIBUTING.md](../CONTRIBUTING.md).

Lokal nutzen die Tests die SQLite der Python-Installation, die Pakete bringen ihre eigene mit.

`requirements.txt` trägt seit 2.10.0 zu jeder Version die Prüfsummen aller Dateien; pip prüft
sie dann für die ganze Installation, deshalb stehen oben zwei Befehle. Nach einer von Hand
geänderten Version: `python deploy/requirements_hashes.py` (mit `--check` nur prüfen).

## Betriebshandbuch und Softwareliste (seit 3.58.0)

Das Betriebshandbuch entsteht beim Paketbau als PDF aus der Doku und liegt danach neben dem
Programm; die Seite Info verlinkt es. Im Quellstand fehlt es, die Zeile auf der Seite Info dann
auch.

| Aufgabe | Befehl oder Datei |
|---|---|
| PDF lokal bauen | `python deploy/handbuch.py` schreibt `build/betriebshandbuch.pdf` (braucht `.[dev]`) |
| Gliederung ansehen | `python deploy/handbuch.py --list` |
| Kapitel aufnehmen oder umstellen | `docs/betriebshandbuch/handbuch.json`; eine Anwendung trägt dort ihre Kennung (`app`) |
| Kapitel „Einstellungen“ | erzeugt aus `runtime_settings` (`deploy/handbuch_einstellungen.py`), nicht von Hand |
| Softwareliste neu schreiben | `python deploy/software_liste.py` (mit `--check` nur prüfen); schreibt `src/infraportal/lizenzen/software-liste.md`, die Seite „Lizenzen“ des Portals zeigt sie an |

Eine Quelle außerhalb von `docs/` muss auch das Dockerfile kopieren. Was fpdf2 nicht kann und wie
`deploy/handbuch.py` damit umgeht, steht dort im Kopf und in den Kommentaren.

## Prüfen vor einem größeren Release (seit 2.8.1)

Zwei Tests lesen die App selbst aus und laufen immer mit: `tests/kern/test_routen_matrix.py` prüft
jede Route gegen Anmeldung, Rolle und CSRF-Token, `tests/kern/test_fuzz_eingaben.py` schickt zufällige
Eingaben an die Parser (braucht `hypothesis` aus `.[dev]`). Länger laufen die beiden Skripte
unter `deploy/pruefung/`: `seiten_fuzz.py` sendet Störwerte an alle Seiten und Formulare,
`last.py` prüft gleichzeitige Schreibzugriffe und einen harten Abbruch. Aufruf und Ergebnisse:
[deploy/pruefung/README.md](../deploy/pruefung/README.md).

## Sicherheits-Scans

| Was | Werkzeug | Wo | Blockiert bei |
|---|---|---|---|
| Statische Prüfung | ruff, Gruppe `S` | `ci.yml`, Release-Skript | jedem Treffer |
| Statische Prüfung | Semgrep 1.190.0 (`p/python`, `p/security-audit`, `p/secrets`) | `security.yml` | Schwere `ERROR` |
| Statische Prüfung | CodeQL (Python, JavaScript, Workflows) | `codeql.yml`, **nur öffentlich** | nach Einstellung des Repositorys |
| Secrets | gitleaks 8.30.1 über die ganze Historie | `security.yml`, Release-Skript | jedem Treffer |
| Abhängigkeiten | pip-audit | Release-Skript | jeder bekannten Lücke |
| Abhängigkeiten | Dependency Review | `security.yml`, **nur öffentlich**, im Pull Request | Schwere hoch |
| Abhängigkeiten | Dependabot-Alarme, Renovate | Einstellung des Repositorys, `renovate.json` | nichts, meldet nur |
| Workflows | actionlint, zizmor 1.33.1 | `ci.yml`, `security.yml` | zizmor ab Stufe mittel |
| Image | Trivy | `security.yml`, wöchentlich und von Hand | hoch und kritisch mit Korrektur |
| Scan von außen | OWASP ZAP Baseline, unangemeldet | `security.yml`, wöchentlich und von Hand | Regeln mit `FAIL` in `.zap/rules.tsv` |
| Bewertung | OpenSSF Scorecard | `scorecard.yml`, **nur öffentlich** | nichts |
| Verbindungen des Release-Jobs | StepSecurity Harden-Runner, Modus `audit` | `release.yml`, Job „Veröffentlichen“ | nichts, zeichnet nur auf |

Die drei Einträge „nur öffentlich" hängen an `github.event.repository.visibility == 'public'`: In
einem nicht öffentlichen Repository werden sie übersprungen, weil Code scanning dort eine Lizenz
braucht. Semgrep, gitleaks, zizmor und pip-audit laufen auch lokal unter Windows. Aus den
Vorlagen-Regeln von Semgrep, die jeden Makro-Aufruf in einem Tag melden, und den geprüft harmlosen
Treffern mit Schwere `ERROR` entstehen Ausnahmen in `security.yml`, für gitleaks in
`.gitleaks.toml` und `.gitleaksignore`.

Die Versionen von Semgrep, zizmor und gitleaks stehen fest in `security.yml`; Renovate zieht
nur die Actions selbst nach, diese drei werden von Hand angehoben.

Ein neuer Treffer ist entweder ein Fehler (beheben) oder geprüft harmlos. Dann bekommt er
eine Ausnahme **mit Grund und Datum** an der passenden Stelle: `--exclude-rule` in
`security.yml`, eine Zeile in `.gitleaksignore`, eine Zeile in `.zap/rules.tsv`.

Der Harden-Runner schickt die aufgezeichneten Verbindungen an StepSecurity; der Lauf verlinkt den
Bericht. Er steht nur im Release-Job, weil dort die Schreibrechte liegen.

Die Antworten für das [OpenSSF Best Practices Badge](https://www.bestpractices.dev/) stehen in
`.bestpractices.json`; die Seite liest sie beim ersten Bearbeiten des Projekts als Vorschlag ein.
Ändert sich etwas daran (Lizenz, Meldeweg, Prüfungen), wird die Datei mitgezogen.

### Offene Funde

| Seit | Fund | Betroffen | Bewertung | Entscheidung |
|---|---|---|---|---|
| 2026-12-28 | Dependabot Nr. 1: `pillow <= 13.0.0`, CVE-2026-137940 (ImageMath), Schwere mittel | `deploy/handbuch/requirements.txt` (Bau des Betriebshandbuchs, wird nicht ausgeliefert) | `ImageMath` kommt im Repository nicht vor; 13.0.0 war die neueste Version, eine korrigierte gab es am 2026-12-28 nicht | offen lassen; Renovate spielt die korrigierte Version ein, dann schließt sich der Alarm von selbst |

### Einstellungen des Repositorys

Diese Schalter gehören zum Repository, nicht zum Code:

- *Settings → Advanced Security*: Dependabot alerts, Secret scanning, Push protection,
  Private vulnerability reporting.
- Code scanning nicht auf „Default setup" stellen: `codeql.yml` ist die erweiterte Einrichtung,
  beides zusammen lehnt GitHub ab.
- CodeQL, Semgrep, gitleaks und zizmor als Pflicht-Checks im Branch-Schutz von `main`.

## Testabdeckung

Die CI misst unter Linux, welche Zeilen und Verzweigungen die Tests durchlaufen. Die Zahl steht in
der Zusammenfassung des Laufs (Job „Testabdeckung“), der Bericht je Zeile 14 Tage als Artefakt
`testabdeckung`. Eine Untergrenze gibt es nicht, der Job ist kein Pflicht-Check. Lokal:
`pytest --cov --cov-report=html <Tests>`, dann `htmlcov/index.html` öffnen.

## Leistung messen (seit 2.5.1)

Zwei Skripte unter `deploy/leistung/` messen die Antwortzeiten an einem erzeugten Bestand, ohne
echte Daten:

```
PYTHONPATH=src python deploy/leistung/bestand.py <ordner> 1000   # rund 10 Minuten, 22 MB
PYTHONPATH=src python deploy/leistung/messen.py <ordner>          # Median aus 3 Aufrufen je Seite
PYTHONPATH=src python deploy/leistung/messen.py <ordner> profil /systems/systems/500
```

`bestand.py` legt 1000 Server mit je 120 Anwendungen, 60 Diensten und 8 Meldungen über 8 Tage
an, dazu 500 Firewall-Server mit je 5 Regeln und 300 Zertifikate. `messen.py` arbeitet auf einer
Kopie der Datenbank; mit `profil` zeigt es für die genannten Adressen die teuersten Aufrufe
(cProfile). In Git Bash vor die Adressen `MSYS_NO_PATHCONV=1` setzen, sonst werden sie zu Pfaden.

Stand 2.5.1 auf einem Desktop-PC: Seite eines Servers 134 ms, Serverliste 194 ms,
Patch-Stand 170 ms, Seite eines Firewall-Servers 116 ms, alle übrigen Seiten unter 150 ms.
Das Einlesen einer Meldung dauert rund 60 ms.

## SQLite aktualisieren

Version, Kennung, Jahr und SHA3-256 stehen in [deploy/sqlite.json](../deploy/sqlite.json).

- **Neue Version erkennen:** Renovate liest die Tags `version-x.y.z` des offiziellen Spiegels
  `github.com/sqlite/sqlite` und öffnet einen Pull Request „SQLite“, der nur `version` hebt.
- **Kennung, Jahr und Prüfsummen:** `python deploy/sqlite_pins.py --write` liest sie aus der
  maschinenlesbaren Liste der [Download-Seite](https://www.sqlite.org/download.html). Im Pull
  Request von Renovate erledigt das der Workflow `monitoring-pins.yml`; ohne laufende GitHub
  Actions von Hand im Branch ausführen und committen.
- Danach beide Pakete bauen; der Selbsttest bricht bei einer falschen Version ab. Die Download-
  Seite führt nur die neueste Version: Hebt Renovate auf eine Version, die dort schon abgelöst
  ist, endet das Skript mit einer Meldung, statt etwas einzutragen.
- Die Untergrenze `MINIMUM_SQLITE` in `db.py` (letzter Sicherheits-Fix) bleibt Handarbeit.

## Editor-Module und PowerShell aktualisieren

Seit 3.64.0 öffnet Renovate auch dafür Pull Requests, die nur die Version heben:

| Gruppe | Datei | Quelle |
|---|---|---|
| Editor der Dokumentation (ProseMirror) | [deploy/editor-vendor.json](../deploy/editor-vendor.json) | npm-Registry |
| Code-Editor (CodeMirror) | [deploy/codeeditor-vendor.json](../deploy/codeeditor-vendor.json) | npm-Registry |
| PowerShell | [deploy/pwsh.json](../deploy/pwsh.json) | Releases von `PowerShell/PowerShell`, nur LTS 7.6 |

- **Editor-Module:** `python deploy/editor_vendor.py --pins --write` trägt `integrity` aus der
  Registry ein, `--holen` lädt die Pakete, schreibt die Dateien unter `static/vendor/`, löscht die
  der alten Version und zieht die Dateinamen in `wysiwyg.js`, `edit.html` und `code-editor.js`
  nach. Danach `python deploy/software_liste.py`. Im Pull Request von Renovate erledigt das der
  Workflow `monitoring-pins.yml`; ohne laufende GitHub Actions von Hand im Branch ausführen und
  committen.
- Renovate hebt die Pakete eines Editors gemeinsam in einem Pull Request. Ob die Versionen
  zueinander passen (etwa `@codemirror/view` und `@codemirror/state`), prüft `--holen` nicht; deshalb den
  Editor vor dem Mergen im Browser öffnen (Konsole ohne Fehler) und die Tests unter
  `tests/auslieferung` und `tests/git` bzw. `tests/docs` laufen lassen.
- **PowerShell:** `python deploy/pwsh_pins.py --write` liest die SHA-256 aus `hashes.sha256` des
  Releases. Danach das Docker-Image bauen; der Bau ruft `pwsh -Version` auf. Ein Sprung auf die
  nächste LTS-Linie ist Handarbeit (`allowedVersions` in `renovate.json`).

## Eine weitere Anwendung anbinden

- Unterbau (seit 1.42.0 bzw. 1.44.0): `infraportal.ui.kit` liefert die Vorlagen-Umgebung
  (`make_templates`), Sicherheits-Header und Größenbegrenzung (`install_security`), die Fehlerseite
  (`install_error_page`), den gemeinsamen Teil jeder Seite (`page_context`), das Lesen einfacher
  Formulare (`posted`), das Schreibrecht (`can_write`, `require_write`) und die Frage, ob der
  Benutzer eine andere Anwendung sieht (`sees`). Dazu `audit.note` für das Änderungsprotokoll,
  `csvexport` für Exporte und `integrations.smb.errors.reason` für Fehler einer Freigabe. Regeln dazu:
  [CONTRIBUTING.md](../CONTRIBUTING.md).
- Oberfläche: Die Jinja-Umgebung der Anwendung sucht zuerst in ihren eigenen Vorlagen, dann in
  denen des Portals (`ui.kit.make_templates`). Die `base.html` der Anwendung
  erweitert die gemeinsame Grundvorlage `_app_base.html` (seit 1.45.0) und setzt nur `app_title`,
  `title`, `app_nav` und bei Bedarf `app_notice`. Die Grundvorlage lädt `/-/static/base.css` und
  `/-/static/app.css` vor dem Stylesheet der Anwendung und bindet die Leiste ein; dafür braucht
  sie `portal_nav` und `user`. Im eigenen Stylesheet steht nur, was abweicht. Adressen statischer Dateien bekommen
  `?v={{ portal_nav.asset_version }}`, dann cacht der Browser sie ein Jahr.
- Formulare und Listen (seit 1.24.0): Fehler am Feld über `infraportal.fielderrors` (`FormError`,
  `Collector`) und die Makros in `templates/_form.html` (`error_summary`, `field_error`,
  `invalid`); Eingabefelder brauchen dafür eine `id`. `ui.kit.make_templates` macht
  `field_errors` in der Jinja-Umgebung verfügbar. Lange Listen bekommen Seiten über
  `infraportal.paging` und `templates/_pager.html`. Ein Filterformular mit `data-live-filter` und
  `data-filter-fields` wirkt mit `/-/static/filters.js` sofort. Löschen: Bestätigungsseite, wenn
  etwas mitgelöscht wird, sonst `<details class="confirm-delete">` mit Pflicht-Checkbox.
- Personen: Gespeichert ist der Anmeldename, angezeigt wird der Name (`people.py`, seit 5.0.0).
  Vorlagen nutzen `{{ wert|person }}` (Name mit Anmeldename im Tooltip), `|person_name` (nur Text,
  für Attribute) und `|person_account` (beides sichtbar, für Protokoll und Verwaltung).
  `tests/kern/test_anzeigename.py` meldet Vorlagen, die einen Anmeldenamen ohne Filter ausgeben.
- Seitenaufbau: Hat eine Seite drei oder mehr unabhängige Bereiche, bekommt sie Reiter aus
  `templates/_tabs.html` (`tab_nav`, `tab_panel`) und bindet `/-/static/tabs.js` ein; die
  Kennung des Reiters ist die `id` des Bereichs und steht als Fragment in der Adresse. Ein
  Formular zum Anlegen steht über der Liste und klappt auf: `create_fold` aus
  `templates/_create.html`, offen bei leerer Liste oder nach einem Fehler. Stile dafür in
  `base.css`. Lange Formulare: Felder in `.form-grid` (zwei Spalten, jede Zelle endet mit
  ihrem Eingabefeld), seltene Felder in `form_more` aus `templates/_form.html`, offen über
  `more_open` aus `infraportal.fielderrors`, die Knöpfe in `.form-bar`. Aufruf und Regeln stehen in den genannten Vorlagen.
- Darstellung je Konto (seit 4.10.0): Kennungen in `infraportal.appearance`, Attribute
  `data-accent` und `data-motion` neben `data-theme` am `<html>` (auch in den Anwendungen, über
  `PortalNav`), `data-home-style` am `<main>` der Startseite. Eine Kachel der Startseite kommt
  aus `templates/_tile.html`; die Stile unterscheiden sich nur in `style.css`. Neue Bewegung
  steht in `@media (prefers-reduced-motion: no-preference)` und beginnt mit
  `:root:not([data-motion="off"])`.
- Tickets: `infraportal.azuredevops`. Die Anwendung baut einen `WorkItemDraft` (Titel, Beschreibung
  als HTML, optional Fälligkeit, Zuweisung, übergeordnetes Element) und ruft
  `WorkItemClient.create(draft)` auf dem Client, den `create_app` ihr übergibt.
- API: einen `APIRouter` schreiben und in `web/api_mounts.py` (`api_mounts`) als `ApiMount`
  eintragen, lesend oder schreibend; die Stelle in der Liste ist die Stelle auf der Seite `/api`.
  Kennzahlen für `/overview` liefert ein Eintrag in `overview_sources`. Token-Prüfung,
  Drosselung und die Übersicht kommen aus `infraportal.api.create_api`, das keine Anwendung
  importiert (seit 3.71.0). `tests/kern/test_api_aufbau.py` hält Reihenfolge und Rechte fest.
  Seit 4.0.0: Der erste Abschnitt des Pfads (`ApiMount.prefix`) ist der Bereich, für den ein
  Token gelten muss. Fehler als `HTTPException` (oder `apiformat.ApiError` mit eigener
  Kennung) mit einem Text in `detail`; die einheitliche Form macht `apiformat.py` daraus.
  Einen JSON-Body liest `apiformat.read_json_body(request, <Grenze>)`, nie `request.json()`.

## Werkzeugwahl

**AD und Freigaben (AD-Berechtigungen).**
- `ldap3` 2.9.1 (LGPL-3.0), fest gepinnt. Letztes stabiles Release 2021, aber reines Python für
  Windows und Linux; der Bind läuft über LDAPS, per Negotiate (Vorgabe) oder Simple Bind. `bonsai` hat keine Linux-Wheels,
  `python-ldap` keine Windows-Wheels. `pyasn1` ist auf 0.6.5 gepinnt; die Veraltet-Warnung beim Import
  von `ldap3` blendet `integrations/ldap/directory.py` gezielt aus, sonst scheitern die Tests mit `-W error`.
- `smbprotocol` 1.17.0 (MIT) mit `pyspnego` und unter Windows `sspilib`. `pysmb` kann kein SMB 3,
  `impacket` ist ein Pentest-Werkzeugkasten, die Windows-API läuft nicht im Container.
- Getestet wird gegen den Test-Server von `ldap3` (`MOCK_SYNC`) und mit Attrappen; ein AD
  und ein Dateiserver gehören nicht zur Testumgebung. Der Test-Server vergleicht
  `objectSid` je nach Umgebung unterschiedlich, deshalb prüfen die Tests die SID-Suche am Filter.

**Grafana-Plugin** (bis 3.3.0 für die mitgelieferten Dashboards nötig; seit 3.4.0 lesen sie
Prometheus und brauchen kein Plugin). Stand beim Vergleich: `grafana/grafana-infinity-datasource` 17 Commits in 30 Tagen,
Release v4.1.6, Apache-2.0. `grafana/grafana-json-datasource` 6 Commits, v1.4.4, Apache-2.0. `simPod/GrafanaJsonDatasource` archiviert.
