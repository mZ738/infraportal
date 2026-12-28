# AGENTS.md

Instruktionsdatei dieses Repositories nach dem [AGENTS.md-Standard](https://agents.md/). Wer hier
arbeitet, Mensch oder Werkzeug, liest zuerst diese Datei.

- **Was gilt**, steht hier: kurze Regeln und harte Grenzen.
- **Wie eine Änderung abläuft** (Branch, Tests, Pull Request, Release): [CONTRIBUTING.md](CONTRIBUTING.md).
- **Wie das Programm aufgebaut ist**: [docs/entwicklung.md](docs/entwicklung.md).
- Eine ausdrückliche Anweisung des Maintainers geht dieser Datei vor.

## Was dieses Repository ist

`infraportal`: ein Python-Programm (FastAPI, Jinja, SQLite) mit einer Anmeldung und einer Datenbank.
Es enthält die Anwendungen Zertifikatsinventar, Firewall-Management, AD-Berechtigungen,
Server / Systeme, Software und Monitoring und wird als Docker-Image und als Windows-Paket für IIS ausgeliefert. Überblick: [README.de.md](README.de.md), englisch [README.md](README.md).

## Kommandos

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt -e ".[dev]"   # Linux: .venv/bin/python
.venv/Scripts/python.exe -m ruff check . && .venv/Scripts/python.exe -m ruff format --check .
.venv/Scripts/python.exe -m pyright --pythonpath .venv/Scripts/python.exe   # Typen, rund 30 s
.venv/Scripts/lint-imports                                                 # Grenzen der Anwendungen
.venv/Scripts/python.exe -m pytest -W error --testmon                     # während der Arbeit
.venv/Scripts/python.exe -m pytest -W error tests/kern/test_web.py        # gezielt, z. B. Vorlagen/CSS
.venv/Scripts/python.exe -m pytest -W error -n auto                       # voller Lauf, vor dem Release
```

- Immer das Python der `.venv` aufrufen, nicht `python` oder `py` aus dem Pfad.
- In einer Pipeline (`pytest … | tail`) vorher `set -o pipefail` setzen. Sonst zählt der Exit-Code
  des letzten Befehls, und ein roter Test fällt nicht auf.

## Tests: gezielt arbeiten, voll nur vor dem Release

- Während der Arbeit `pytest -W error --testmon` (seit 3.40.1): Es laufen nur die Tests, die
  geänderten Python-Code ausführen (Beispiel: eine Funktion einer Anwendung 15 Tests in 21 s,
  `ui/kit.py` 464 Tests in 190 s). Der erste Lauf zeichnet die Abhängigkeiten auf und dauert so lange
  wie ein voller (`.testmondata`, nicht im Repo). Vorlagen, CSS und YAML erkennt testmon vermutlich
  nicht (nicht geprüft): dann gezielt die Datei unter `tests/` oder den Ordner der Anwendung.
- Tests liegen je Anwendung unter `tests/<anwendung>/` (Name wie das Paket unter
  `src/infraportal/`), Übergreifendes unter `tests/kern/`, Prüfungen der Pakete und Skripte unter
  `tests/auslieferung/`. Direkt unter `tests/` liegt nur die gemeinsame `conftest.py`.
- Der volle Lauf (`pytest -W error -n auto`, parallel; lokal auf 6 Kernen rund 5 statt 22 Minuten)
  läuft lokal **einmal je Release**, auf dem Stand von `main` vor dem Release; die CI führt ihn
  zusätzlich bei jedem Pull Request aus. Danach `release-local.ps1 -SkipTests`, wenn der Stand
  derselbe ist.
- Tests müssen unabhängig voneinander und in jeder Reihenfolge laufen; Test-IDs dürfen nichts
  enthalten, was sich zwischen zwei Sammlungen ändert (Uhrzeit, Zufall), sonst bricht `-n auto`
  ab.
- Ändert sich nach dem vollen Lauf noch Code, läuft er erneut. Reine Textänderungen an der Doku
  brauchen nur `tests/kern/test_docs.py`.
- **Keine zusätzliche ausführbare Datei im Windows-Paket ohne Zustimmung des Maintainers.** Auf
  Servern muss jede `.exe` oft einzeln freigegeben werden. Eine neue Laufzeit-Abhängigkeit ist
  deshalb reines Python (Wheel `py3-none-any`, keine `.exe` unter `site-packages`); der Paketbau
  bricht sonst ab. Braucht eine Funktion zwingend ein eigenes Programm, wird vor dem Bau gefragt.
  Eine Ausnahme vom reinen Python ist die Bibliothek der Texterkennung (`tesserocr`, DLLs, keine
  `.exe`). Sie liegt abwählbar im eigenen Ordner `texterkennung`, nicht unter `site-packages`, und
  steht in `deploy/texterkennung/requirements.txt`.
- `ruff check` und `ruff format --check` laufen vor jedem Commit, sie dauern Sekunden. `pyright`
  (Modus standard, rund 30 s) läuft vor dem Push und muss 0 Fehler melden.
- `lint-imports` (wenige Sekunden) prüft die Grenzen zwischen den Anwendungen: Ein neuer Import
  von einer Anwendung in eine andere oder aus einer Anwendung in `web` scheitert. Lieber den Weg
  vermeiden als eine Ausnahme in `[tool.importlinter]` eintragen. In einem Worktree mit
  `PYTHONPATH=src`, sonst prüft es das Paket, auf das die `.venv` zeigt.

## Harte Grenzen

- **Keine Daten aus einer echten Umgebung.** Das Repository ist öffentlich. Keine echten
  Mandanten, Kürzel, Nummern, AD-Konten, Domänen, Hostnamen, IP-Adressen, Pfade oder Projektnamen,
  weder im Code noch in Tests, Doku, Commit-Nachrichten, Issues oder Pull Requests. Beispielwerte
  sind neutral: „Mandant A“, `firma.example`, `192.0.2.10`. Vor jedem Push werden Diff und
  Commit-Nachricht darauf durchgesehen.
- **Kein Secret im Repository** und keins als Literal in einem Befehl oder einer Ausgabe. Auch
  nicht maskiert. Geprüft wird ein Wert nur über Länge oder Muster.
- **Nichts erfinden:** keine Namen, Endpunkte, Parameter oder Versionen, die nicht eingesehen
  wurden. Was nicht prüfbar ist, wird als Annahme gekennzeichnet.
- **Nie direkt auf `main`.** Jede Änderung läuft über einen Branch und einen Pull Request.
- **Commits tragen nur den Namen des Menschen, der sie verantwortet,** keine Zeile
  `Co-Authored-By` eines Werkzeugs und keinen Hinweis „erzeugt mit“.
- **Merge** erst, wenn alle CI-Jobs grün sind, einschließlich „CI erfolgreich“. Merge und
  **Release** entscheidet der Maintainer; eine Freigabe gilt für den einen Fall.
- **Verifizieren statt annehmen:** „Erledigt“ heißt geprüft. Was nicht prüfbar ist (echtes AD,
  echter Dateiserver, Azure DevOps), wird im Pull Request genannt.

## Regeln für den Code

- **Eine Versionsquelle:** `src/infraportal/__init__.py`. Tests halten das CHANGELOG und den
  Standard in `deploy/docker/docker-compose.yml` daran.
- **Einstellungen gehören ins Portal** (Verwaltung), nicht nach `portal.env`. In der Datei bleiben
  nur Start-Werte. Secrets sind im Portal nur schreibbar und liegen verschlüsselt in der Datenbank.
- **Beide Vorlagen vollständig:** `deploy/docker/portal.env.example` und
  `deploy/windows-iis/portal.env.example` nennen jeden Start-Wert mit Beschreibung, aktiv steht nur
  das Minimum. Tests prüfen das.
- **Softwareliste und Betriebshandbuch laufen mit** (seit 3.58.0): Neue, entfallene oder
  geänderte mitgelieferte Software steht in `deploy/software-liste.json` (Zweck, Lizenz, Quelle),
  danach `python deploy/software_liste.py`. Eine neue Anwendung bekommt ihr Kapitel in
  `docs/betriebshandbuch/handbuch.json`. Wege in die Verwaltung nennen die Seite, wie sie heute
  in der Seitenleiste steht. Tests prüfen alle drei.
- **API zentral:** Neue Endpunkte sind ein Router unter `/api/v1`, eingetragen in
  `web/api_mounts.py` (`api_mounts`) und eingehängt von `infraportal.api.create_api`. Nie an
  die Oberfläche einer Anwendung gebunden; `api.py` selbst importiert keine Anwendung.
- **Texte, die Betreiber anpassen wollen, stehen nicht im Code** (Beispiel: Ticket-Vorlagen im
  Portal).
- **Datenbank:** Jede Schemaänderung ist eine Migration (`src/infraportal/migrations/NNNN.sql`)
  mit Test, und das CHANGELOG bekommt einen „Hinweis zum Update“. Details:
  [CONTRIBUTING.md](CONTRIBUTING.md#datenbank).
- **Anwendungen bauen auf dem gemeinsamen Unterbau** (`infraportal.ui.kit`, `audit.note`,
  `csvexport`, `smb`) und bauen nichts davon nach. In einer Anwendung zählt die Rolle dort
  (`can_write`), nie `is_admin`; jede gelungene schreibende Aktion steht mit Namen im
  Änderungsprotokoll; Datenbankzugriff läuft nicht in der Event-Loop. Ein Rechner heißt in der
  Oberfläche „Server“, die Verben sind „Bearbeiten“ und „Löschen“. Details:
  [CONTRIBUTING.md](CONTRIBUTING.md#anwendungen).
- **Sicherheit:** Werte gelangen in SQL nur als `?`, in PowerShell nur über `_ps` oder als
  Parameter, in LDAP-Filter nur über `escape_filter`, in HTML nur über Autoescape. Ein Fehler
  einer Gegenstelle ist nie ein leeres Ergebnis. Fehlertexte nennen den Typ, nie die Rohmeldung.
  Details: [CONTRIBUTING.md](CONTRIBUTING.md#sicherheit).
- **Tests senden Formulare wie der Browser**, mit allen versteckten Feldern der Vorlage.
- **Oberfläche:** kein Inline-Skript, kein Inline-Style; die Seiten des Portals selbst kommen ohne
  JavaScript aus. Details: [CONTRIBUTING.md](CONTRIBUTING.md#oberfläche).
- **Auslieferung:** Eine Änderung gilt für Docker und Windows. Details:
  [CONTRIBUTING.md](CONTRIBUTING.md#auslieferung).
- **Backslash-Folgen nach dem Schreiben prüfen:** Aus `\a`, `\x01` oder `\u…` wird beim Schreiben
  über Shell und Werkzeuge leicht ein echtes Steuerzeichen. Ein Test prüft Doku, Skripte und
  Vorlagen darauf.

## Arbeitsweise

1. Den bestehenden Zustand verstehen, bevor er geändert wird.
2. Rohwerte wörtlich zitieren (Fehlermeldung, Feldwert), nicht nur die Schlussfolgerung.
3. Quellen in dieser Rangfolge: Herstellerdoku, offizielle Standards, offizielle APIs, offizielle
   Repositories, danach aktiv gepflegte Community-Projekte.
4. **Werkzeugwahl:** Gibt es mehrere Bibliotheken für eine Aufgabe, werden mindestens drei
   verglichen: Pflegezustand in Zahlen, Lizenz, das entscheidende Kriterium des Anwendungsfalls.
   Das Ergebnis samt verworfener Kandidaten steht bei den Entscheidungen (Punkt 5).
5. **Entscheidungen** mit Alternativen und Begründung stehen im Abschnitt „Entscheidungen“ der
   jeweiligen Doku-Seite unter `docs/`.
6. **Funde werden im laufenden Branch korrigiert**, nicht nur berichtet. Ein struktureller Umbau
   wird dem Maintainer vorgelegt.
7. Dopplungen vermeiden: Eine Stelle führt, die andere verweist.

## Wo es weitergeht

| Frage | Datei |
|---|---|
| Ablauf einer Änderung, Release | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Lücke melden | [SECURITY.md](SECURITY.md) |
| Aufbau, weitere Anwendung anbinden | [docs/entwicklung.md](docs/entwicklung.md) |
| Sicherheitsmodell | [docs/sicherheit.md](docs/sicherheit.md) |
| Betrieb, Backup, Update | [docs/betrieb.md](docs/betrieb.md) |
| Regeln für den Code im Einzelnen | [CONTRIBUTING.md](CONTRIBUTING.md#regeln-im-einzelnen) |
