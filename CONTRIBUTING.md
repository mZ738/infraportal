# CONTRIBUTING.md

Wie eine Änderung abläuft. Was gilt, steht in [AGENTS.md](AGENTS.md) und wird hier nicht wiederholt.

## Mitmachen von außen

- **Fehler und Wünsche** bitte als Issue, mit der passenden Vorlage. Sprache des Projekts ist
  Deutsch; Englisch ist ebenso willkommen.
- **Pull Requests bitte erst nach einem Issue.** Das Projekt pflegt eine Person in der Freizeit;
  ein Pull Request ohne Absprache kann unbearbeitet bleiben oder abgelehnt werden. Ist der Weg im
  Issue geklärt, gelten „Ablauf“ und „Abschlusskriterien“ unten.
- **Sicherheitslücken** nie als Issue, sondern vertraulich: [SECURITY.md](SECURITY.md).
- **Keine echten Daten:** keine Hostnamen, Adressen, Konten, Tokens oder Zertifikate aus einer
  echten Umgebung, auch nicht in Protokollauszügen und Bildschirmfotos.
- Es gilt der [Verhaltenskodex](CODE_OF_CONDUCT.md). Beiträge stehen unter der
  [MIT-Lizenz](LICENSE) des Projekts.

Was unten „Nutzer“ heißt, ist der Maintainer: Er entscheidet über Merge und Release.

## Ablauf

1. **Verstehen:** betroffenen Code, seine Tests und die Doku-Seite dazu lesen.
2. **Branch** von `main`: `feat/<thema>`, `fix/<thema>`, `chore/<thema>` oder `docs/<thema>`.
3. **Umsetzen**, dabei nur die Tests zum geänderten Bereich laufen lassen.
4. **Mitziehen**, was zur Änderung gehört (siehe „Abschlusskriterien“).
5. **Commit:** [Conventional Commits](https://www.conventionalcommits.org/de/), Betreff auf Deutsch,
   im Text das Warum. Klein und zusammengehörig. Ohne `Co-Authored-By` eines Werkzeugs.
6. **Vor dem Push:** `ruff check`, `ruff format --check`, `pyright`, `lint-imports`, dann Diff und Commit-Nachricht auf Daten
   aus einer echten Umgebung durchsehen (`git diff main...`, `git log main..`).
7. **Pull Request**, Beschreibung mit Anlass, Umsetzung und dem, was geprüft wurde.
8. **Merge** als Squash durch den Maintainer, sobald alle CI-Jobs grün sind. Die
   Squash-Nachricht wird ausdrücklich gesetzt und ebenfalls durchgesehen. Danach den Branch lokal
   und remote löschen. Ein Merge ist kein Release.

## Abschlusskriterien

Eine Änderung ist fertig, wenn zutrifft, was auf sie passt:

- Tests zum geänderten Verhalten sind da und grün.
- Neue Einstellung: in `runtime_settings` beschrieben und in
  [docs/konfiguration.md](docs/konfiguration.md). Ein neuer Start-Wert steht in beiden
  `portal.env.example`.
- Schemaänderung: Migration, Test, „Hinweis zum Update“ im CHANGELOG.
- Oberfläche geändert: in Desktop- und Handybreite angesehen, Fehlerzustände eingeschlossen.
  Bei einem Umbau an Stylesheets dieselben Seiten vorher und nachher als Screenshot verglichen.
- Neue schreibende Aktion: Eintrag im Änderungsprotokoll über `audit.note`, je ein Test mit den
  Rollen „Benutzer“ und „Nur-Lesen“, Formular im Test mit allen versteckten Feldern abgesendet.
- Neue Route: Rolle geprüft und dazu, dass der Datensatz zur Adresse gehört (Test mit fremder
  Kennung); Kennungen aus Formularen mit `isascii()`, `isdigit()` und Längengrenze gelesen.
  `tests/kern/test_routen_matrix.py` liest alle Routen aus der App und prüft Anmeldung, Rolle und
  CSRF-Token von selbst; eine Ausnahme dort bekommt ihre Begründung.
- Neue Funktion, die Text aus Formular, Datei oder API prüft: in `tests/kern/test_fuzz_eingaben.py`
  eingetragen. Sie lehnt nur mit `ValueError` ab.
- Dockerfile oder Basis-Image geändert: Das gebaute Image mit einem Scanner geprüft (Trivy,
  als Datei mit `--input`, ohne Docker-Socket); die Funde stehen im Pull Request.
- Neue ausgehende Verbindung, neuer Datei-Eingang, neuer Wert in einem Befehl oder Filter:
  [Sicherheit](#sicherheit) eingehalten, Zeile in
  [docs/sicherheit.md](docs/sicherheit.md), Test mit feindlicher Eingabe.
- Änderung an Anmeldung, Rechten, API, Secrets, Upload oder ausgehender Verbindung: eigene
  Durchsicht auf Sicherheit, die Funde stehen im Pull Request.
- Neue Liste: Seiten über `infraportal.paging`, CSV-Export über `infraportal.csvexport`, wenn die
  Liste weitergegeben wird.
- Neue oder geänderte Anwendung: [Anwendungen](#anwendungen)
  eingehalten; ihre Doku endet mit Einstellungen, Rollen, Änderungsprotokoll, API, Bekannte Grenzen.
- Doku-Seite unter `docs/` und die Anleitungen unter `deploy/` stimmen noch.
- Eine neue Entscheidung mit Alternativen und Begründung steht im Abschnitt „Entscheidungen“ der
  jeweiligen Doku-Seite unter `docs/`.
- CHANGELOG-Eintrag für die Version, in der die Änderung erscheint.
- Im Bericht steht, was nicht geprüft werden konnte.

## Regeln im Einzelnen

### Anwendungen

- Eine Anwendung baut nichts nach, was es gemeinsam gibt: Vorlagen, Sicherheits-Header,
  Fehlerseite, Formulare und Rechte aus `infraportal.ui.kit`, Protokoll über `audit.note`, Export
  über `csvexport`, Seiten über `paging`, Feldfehler über `fielderrors`, Fehlertexte einer
  Windows-Freigabe aus `integrations.smb.errors`.
- Die Oberfläche ist ein Paket `web/` (`app.py` mit `create_app`, `context.py`, je Bereich ein
  Modul mit `create_router(ctx)`), auch bei wenigen Seiten. Kein Modul über 600 Zeilen (Test).
  Feste Pfade stehen vor Pfaden mit Platzhalter.
- Es zählt die Rolle in der Anwendung (`can_write`), nie `is_admin`. Ausnahme: der Ordner eines
  Software-Produkts (`require_folder_admin`). Vorlagen blenden Schreibfunktionen ein, der Server
  prüft trotzdem. Querverweise in andere Anwendungen nur mit `sees(request, <app>)`.
- Jede gelungene schreibende Aktion ruft `audit.note` mit lesbarem Namen und Ziel, ohne
  Formularinhalte oder Passwörter.
- Datenbankzugriff läuft nicht in der Event-Loop: Eine `async`-Route liest nur das Formular und
  gibt die Arbeit an `run_in_threadpool`; alle anderen Routen sind `def`. Löschen verlangt die
  Bestätigung auf dem Server.
- API je Anwendung in `<anwendung>/api.py`, eingetragen in `web/api_mounts.py`, mit
  `create_read_router` und `create_write_router`.
- Begriffe: „Server“ für einen Rechner; „Bearbeiten“ und „Löschen“ („Entfernen“ nur, wo nichts
  gelöscht wird); Knopf „Suchen“.
- `docs/<anwendung>.md` endet mit Einstellungen, Rollen, Änderungsprotokoll, API, Bekannte Grenzen.

### Oberfläche

- Kein Inline-Skript, kein Inline-Style, nichts von fremden Adressen. Seiten des Portals selbst
  kommen ohne JavaScript aus; in den Anwendungen verbessern Skripte nur. Auf- und Zuklappen über
  `<details>`.
- Gemeinsames kommt aus `/-/static/base.css`, `/-/static/app.css` und den Vorlagen des Portals.
- Kopf mit Titel und einem Satz; ab drei unabhängigen Bereichen Reiter (`_tabs.html`), deren
  Kennung die `id` des Bereichs ist. Anlegen klappt über der Liste auf (`_create.html`).
- Formulare zeigen Fehler in der Übersicht und am Feld (`_form.html`); Felder haben `id` und
  `type`. Lange Formulare nutzen `.form-grid`, „Weitere Angaben“ und `.form-bar`.
- Lange Listen haben Seiten. Löschen mit Bestätigungsseite oder `<details class="confirm-delete">`.
- Statische Dateien tragen `?v={{ portal_nav.asset_version }}`; die Anmeldeseite verrät die
  Version nur mit `LOGIN_SHOW_VERSION`.
- Oberfläche, API-Beschreibung, Betriebshandbuch und Doku beschreiben nur den aktuellen Stand, ohne
  „seit Version X“ oder „bis Version X“. Versionen stehen nur im Changelog.
- WCAG 2.2 AA: Kontraste, `aria-invalid`, „Fehler:“ im Titel, Tastatur, 390 px Breite, jede
  Tabelle mit `<caption>`.

### Datenbank

- Jede Änderung ist eine neue Datei `src/infraportal/migrations/<NNNN>.sql`, lückenlos nummeriert.
  Eine bestehende Datei wird nie geändert.
- Kein Semikolon in einem SQL-Kommentar: `db.py` trennt die Anweisungen am `;`.
- Ein Test migriert von einem Stand mit Daten und prüft Zählungen und Verknüpfungen.
- Das CHANGELOG nennt im „Hinweis zum Update“ die neue Schema-Version und dass der Rückweg nur
  über die Sicherung vor dem Update führt.

### Sicherheit

- SQL: Werte nur als `?`; jede Zeile `# noqa: S608` nennt, was eingesetzt wird. PowerShell: Werte
  nur über `software.deploy._ps` oder als Parameter. LDAP: nur über `escape_filter`. HTML: nur
  Autoescape, kein `|safe` auf Eingaben. XML: DTD ablehnen.
- Benutzerwerte im Protokoll mit `%r`; nie Token, Passwort, Cookie oder Rohmeldung.
- Ausgehende Verbindungen: Zertifikatsprüfung als Vorgabe, Zeitgrenze, keine Weiterleitungen, Ziel
  aus der Verwaltung oder gegen eine Netzliste geprüft. Geht ein Secret mit, wählt der Benutzer
  das Ziel nicht frei.
- Ein Fehler ist nie ein leeres Ergebnis.
- Kennungen aus Formularen: `isascii() and isdigit()`, höchstens 9 Stellen.
- Reservierungen vor einem Versand werden danach bestätigt. Sperren und Zähler, die ein neues
  `create_app` überleben müssen, kommen aus `shared.keep`.
- Eine Einstellung, die das Ziel eines gespeicherten Secrets bestimmt, steht in
  `runtime_settings.SECRET_TARGETS`.

Das Modell dahinter: [docs/sicherheit.md](docs/sicherheit.md).

### Auslieferung

- Eine Änderung an Einstellungen, Start oder Update gilt für Docker und Windows, samt beider
  Anleitungen.
- `portal.env.example` gibt es zweimal; beide nennen jeden Start-Wert, aktiv nur das Minimum.
- PowerShell-Skripte laufen unter Windows PowerShell 5.1; Aufrufe des Programms gehen über
  `Invoke-Portal`, ausgewertet wird der Exit-Code.
- Was kein Python ist, kommt nur über `package-data` in `pyproject.toml` ins Wheel.
- Gepinnte Fremdbestandteile (`sqlite.json`, `iis-modules.json`) werden von Hand geändert, danach
  beide Pakete bauen.

## Release-Notizen

[src/infraportal/CHANGELOG.md](src/infraportal/CHANGELOG.md), Format nach Keep a Changelog. Je
Version kurze Punkte unter Neu, Geändert, Behoben, Entfernt, Sicherheit, aus Sicht der Benutzer.
Anlass, Fehleranalyse und Vorgeschichte gehören in den Pull Request. „Hinweis zum Update“ nur, wenn
beim Update etwas zu tun oder zu beachten ist.

Ältere Hauptversionen stehen in
[src/infraportal/changelog-archiv/](src/infraportal/changelog-archiv/), eine Datei je Hauptversion
(`2.x.md`, `1.x.md` mit 0.x). Das Portal zeigt sie unter den aktuellen weiter an. Mit der ersten
Version einer neuen Hauptversion wandert die vorige als `<n>.x.md` dorthin, im selben Pull Request.

## Release

Versionen nach [Semantic Versioning](https://semver.org/lang/de/). Maßgeblich ist, was sich für
den ändert, der das Portal betreibt oder benutzt, nicht der Umfang des Diffs:

| Stelle | Wann | Beispiele |
|---|---|---|
| dritte (1.44.**1**) | Fehlerkorrektur und Pflege, nichts Neues zu bedienen | behobener Fehler, Umbau ohne sichtbare Wirkung, Abhängigkeit angehoben, Doku, Tests |
| zweite (1.**45**.0) | neue Funktion, die Bestehendes unberührt lässt | neue Seite, neue Einstellung mit Vorgabe, neuer API-Weg, neue Spalte per Migration, neue Spalte am Ende eines Exports |
| erste (**2**.0.0) | wer aktualisiert, muss etwas tun oder verliert etwas | entfernte oder umbenannte Einstellung, API-Weg oder Adresse; geändertes Format einer API-Antwort oder eines Exports; Update, das einen Zwischenschritt über eine ältere Version verlangt; entfernte Funktion |

Enthält ein Release mehreres, zählt die höchste Stelle. Ein reiner Umbau hebt die dritte Stelle,
auch wenn er groß ist; soll er dennoch eine erste Stelle bekommen, entscheidet das der Maintainer
ausdrücklich.

**Releases bündeln:** Fixes und kleine Änderungen erst
sammeln und prüfen, dann mehrere zusammen in ein Release, statt kurz hintereinander x.y.1, x.y.2,
x.y.3. Sofort releast wird nur bei einem Fehler, der ein Update oder den Betrieb bricht, bei einer
Sicherheitslücke oder auf ausdrücklichen Wunsch. Reine Änderungen an CI oder Doku brauchen kein
Release.

Gesammelt wird auf `main`: Jeder fertige Pull Request wird nach grüner CI gemergt,
das Release folgt erst, wenn der Maintainer es anstößt. Dann dauert es nur noch den Lauf für Paket und
Image.

1. Im ersten Pull Request nach einem Release: Version in `src/infraportal/__init__.py` und im
   Standard von `deploy/docker/docker-compose.yml` auf die kommende Version anheben und den
   CHANGELOG-Abschnitt beginnen; jeder weitere Pull Request ergänzt ihn. Erfordert ein späterer
   Pull Request eine höhere Stelle (SemVer), hebt er die Version entsprechend.
2. **Voller Testlauf** auf dem Stand von `main` vor dem Release: `pytest -W error -n auto`
   (parallel). Das ist der eine volle lokale Lauf des Releases. Dazu die **volle CI samt Windows**
   auf `main`: `gh workflow run ci.yml --ref main`, alle Jobs grün. Im Pull Request laufen dieselben
   Jobs; nur bei reinen Doku-Änderungen entfallen Docker und Windows. Das Release veröffentlicht
   genau das Image und das Paket aus diesen Prüfungen. `pip-audit` (bekannte Lücken in den
   Abhängigkeiten, auch der abwählbaren Texterkennung) und `gitleaks` (Secrets in der Historie) ruft
   `release-local.ps1` selbst auf, auch mit `-SkipTests`. `pip-audit` gehört zu `.[dev]`; `gitleaks`
   ist ein Programm nur auf dem Build-Rechner (`winget install Gitleaks.Gitleaks`), fehlt es, warnt
   das Skript. Alle Scans: [docs/entwicklung.md](docs/entwicklung.md#sicherheits-scans).
3. Merge nach `main` geschieht laufend (Ablauf, Schritt 8).
4. Release durch den Maintainer:
   - mit GitHub Actions: Actions → **Release** → *Run workflow*;
   - ohne: `.\deploy\release-local.ps1 -Version <x.y.z> -PythonExe .\.venv\Scripts\python.exe`,
     mit `-SkipTests`, wenn Schritt 2 auf demselben Stand lief. Danach `docker logout ghcr.io`.
     Voraussetzung: Windows-Rechner mit PowerShell 7 (`pwsh`; Windows PowerShell 5.1 scheitert an
     langen Pfaden im Grafana-ZIP), 64-Bit-Python 3.15 (die Minor-Version des Pakets) samt `.[dev]`,
     Docker, git und GitHub CLI (`gh auth refresh -s write:packages`).
5. Prüfen: Release mit Windows-Paket und Prüfsumme vorhanden, Image mit dem Tag vorhanden.

Läuft die CI nicht, steht im Pull Request, was lokal geprüft wurde.

## Abhängigkeiten

Renovate öffnet Pull Requests, kleine Updates gesammelt. `requirements.txt` trägt die exakten
Versionen mit Prüfsummen (von Hand: `python deploy/requirements_hashes.py`),
`pyproject.toml` nur Mindestversionen. Nicht von Renovate gepflegt werden die
SQLite-Version ([docs/entwicklung.md](docs/entwicklung.md), „SQLite aktualisieren“) und das eigene
Image.

Jede mitgelieferte Software steht in der [Softwareliste](src/infraportal/lizenzen/software-liste.md).
Kommt ein Paket dazu, fällt eines weg oder ändert sich eine Lizenz: Eintrag in
`deploy/software-liste.json` anpassen, dann `python deploy/software_liste.py`. Eine geänderte
Version allein braucht nur den zweiten Schritt. Die Werkzeuge für den Bau des Betriebshandbuchs
stehen getrennt in `deploy/handbuch/requirements.txt`, die abwählbare Bibliothek der
Texterkennung in `deploy/texterkennung/requirements.txt`; `requirements_hashes.py` pflegt alle
drei Dateien. Die Sprachdaten der Texterkennung stehen mit Version und SHA-256 in
`deploy/tessdata.json` und werden von Hand gehoben.

Zu jedem Release gehören zwei Stücklisten (SBOM, CycloneDX): eine für das Windows-Paket, eine für
das Image. Trivy erzeugt sie, `deploy/stueckliste.py` ergänzt Bestandteile, Hersteller, Lizenzen,
Prüfsummen und Signatur. Was kein Paketverzeichnis kennt, steht in `deploy/stueckliste.json`,
darunter die Bibliotheken im Wheel von tesserocr: Mit einer neuen Version von tesserocr dort
Versionen und Lizenzen aus dem neuen Wheel nachtragen und `stand` anheben, sonst scheitert
`tests/auslieferung/test_stueckliste.py`. Offene Angaben meldet der Release-Lauf als Warnung.
