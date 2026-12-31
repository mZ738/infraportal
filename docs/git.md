# Git

Skripte und andere Dateien je Team in Git-Repositories, die im Datenordner des Portals liegen. Man
arbeitet im Browser (ansehen, hoch- und herunterladen, Verlauf, Vergleich) oder mit dem Programm
`git` (Klonen und Pushen). Auf dem Server braucht es kein `git`.

Die Anwendung liegt unter `/git/`. Ein- und ausgeschaltet wird sie unter Verwaltung →
Anwendungen; ausgeschaltet bleiben Repositories und Daten erhalten, und auch `git` erreicht
sie nicht mehr.

## Repositories

- **Ein Repository gehört genau einem Team.** Es bestimmt, wer das Repository sieht;
  ein Team kann mehrere haben. Wer auf Teams eingeschränkt ist, legt nur in den
  eigenen an.
- **Der Name** steht in der Adresse und ist über alle Teams eindeutig: Kleinbuchstaben,
  Ziffern, Punkt, Minus, Unterstrich, höchstens 63 Zeichen. Er lässt sich nicht ändern.
- **Ablage:** je Repository ein Ordner `<Nummer>.git` ohne Arbeitsverzeichnis im Ordner `git`
  neben der Datenbank. Das [Backup](betrieb.md#backup) nimmt die Repositories mit.
- **Archivieren** kann die Leitung des Teams (und Admins): Das Repository bleibt
  lesbar und klonbar, nimmt aber keinen Stand mehr an.
- **Endgültig löschen** können nur Admins, nur ein archiviertes Repository und nur mit dem
  Namen als Bestätigung. Das entfernt alle Stände, Branches und den Verlauf der Pushes vom
  Server; zurück kommt es nur aus einem Backup. Der Vorgang steht im Änderungsprotokoll.
  Die Einstellungen nennen davor die Dokumente und Notizen, die auf das Repository
  oder seine Merge Requests verweisen; danach bekommen die Zuständigen eine Aufgabe
  ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)).

## Seiten

| Seite | Adresse | Inhalt |
|---|---|---|
| Übersicht | `/git/` | Repositories je Team (Reiter Aktiv und Archiv); „Repository anlegen“ ist ein Knopf über der Liste und klappt dort auf |
| Repository, Ordner | `/git/r/<Name>/`, `/git/r/<Name>/tree/<Pfad>` | Dateien des Stands mit der letzten Änderung je Eintrag, darunter die README; Menü „Code“ (Adresse zum Klonen, ZIP), Menü „Hinzufügen“ (Dateien oder Ordner hochladen), Beobachten |
| Datei | `/git/r/<Name>/blob/<Pfad>` | Inhalt mit Zeilennummern, letzter Stand der Datei, Herunterladen, Löschen, früheren Stand wiederherstellen |
| Verlauf | `/git/r/<Name>/history` | Stände von `main` nach Tagen, auch je Datei; wer sie gebracht hat; überschriebene und gelöschte Branches |
| Stand, Vergleich | `/git/r/<Name>/commit/<Kennung>`, `/git/r/<Name>/compare?a=…&b=…` | geänderte Dateien mit Zahl der neuen und entfernten Zeilen und den Unterschieden |
| Branches | `/git/r/<Name>/branches` | alle Branches mit letztem Stand, Abstand zu `main`, Vergleich und Verlauf |
| Merge Requests | `/git/r/<Name>/merge_requests`, `…/merge_requests/<Nummer>` | offene, gemergte und geschlossene Merge Requests; je Merge Request Übersicht, Stände, Änderungen, Kommentare, Mergen |
| Aufgaben | `/git/r/<Name>/tasks` | Aufgaben, die auf das Repository verweisen, Aufgabe anlegen; nur mit der Anwendung Aufgaben |
| Einstellungen | `/git/r/<Name>/settings` | Beschreibung, Archivieren; für Admins endgültig löschen. Nur für die Leitung des Teams und Admins |
| Meine Token | `/git/tokens` | Token für `git` anlegen und widerrufen |

Die Oberfläche ändert nur `main`. Sie zeigt auch die übrigen Branches: Auswahl
in der Leiste über der Dateiliste, Reiter **Branches** mit letztem Stand, Abstand zu `main`
(Stände vor und hinter, höchstens 2000 gelesen) und „Mit main vergleichen“. Dateien, Verlauf
und ZIP gehen je Branch (`?at=<Branch>`); Hochladen, Löschen und Wiederherstellen nur auf
`main`. Branches entstehen und ändern sich per `git`.

Sie ist nach dem Vorbild von GitLab aufgebaut: Kopf mit Team und Name, Reiter Dateien, Verlauf,
Branches, Merge Requests, Aufgaben und Einstellungen, darunter eine Leiste mit Branch und Pfad.

- **Letzte Änderung je Eintrag:** Die Ordneransicht sucht dafür höchstens 2000 Stände entlang
  der ersten Eltern zurück; ältere Einträge bleiben in der Spalte leer.
- **README:** Liegt im Ordner `README.md`, `README.markdown`, `README.txt` oder `README`, steht
  sie unter der Dateiliste. Markdown wird ohne HTML dargestellt: HTML im Text erscheint als
  Text. Relative Links zeigen auf die Dateien des Repositorys.

## Im Browser ändern

- **Hochladen** (Menü „Hinzufügen“): bis zu 50 Dateien in einen Ordner, mit Kommentar. Das ergibt einen Stand
  auf `main`. Gleichnamige Dateien werden ersetzt. Namen müssen unter Windows möglich sein
  (keine Zeichen `< > : " | ? * \`, kein Punkt oder Leerzeichen am Ende, nicht `CON`, `NUL`
  und Ähnliches).
- **Ordner hochladen:** einen ganzen Ordner mit allen Unterordnern wählen oder
  in das gestrichelte Feld ziehen, mit Kommentar. Der Ordner selbst kommt mit: Aus
  `werkzeug\lib\Hilfe.psm1` wird `<Ziel>/werkzeug/lib/Hilfe.psm1`. Höchstens 500 Dateien
  und zusammen `GIT_MAX_PUSH_MB`; alles ergibt einen Stand. Was in einem Ordner `.git` liegt
  (etwa aus einem Klon), bleibt weg; die Meldung sagt dann dazu. Für die Pfade der
  Unterordner braucht die Seite ihr Skript; ohne Skript fehlt der Abschnitt. Getestet in
  Edge (Ordner wählen); Hineinziehen nutzt dieselbe Schnittstelle der Browser
  (`webkitGetAsEntry`).
- **Bearbeiten und neue Datei:** Textdateien bis 512 KiB in UTF-8 lassen sich
  auf `main` im Browser ändern („Bearbeiten“ auf der Dateiseite) oder neu anlegen
  („Hinzufügen“ → „Neue Datei“, Unterordner mit `/` im Namen). Zeilenenden (CRLF oder LF)
  und ein BOM der bisherigen Datei bleiben erhalten; neue Dateien bekommen LF. Gibt es beim
  Speichern inzwischen einen neueren Stand, bleibt der eingegebene Text auf der Seite stehen.
- **PowerShell und Batch:** Neue `.ps1`, `.psm1` und `.psd1` bekommen UTF-8 mit
  BOM und CRLF, neue `.bat` und `.cmd` CRLF ohne BOM. Grund: Windows PowerShell 5.1 liest eine
  Datei ohne BOM als ANSI, Umlaute in Meldungen werden dann zu Zeichensalat; `cmd.exe` liest
  einen BOM als Zeichen. Ein Skript mit `#!` in der ersten Zeile (pwsh unter Linux) bekommt
  keinen BOM. Unter dem Editor steht, wie die Datei gespeichert ist (etwa „UTF-8 ohne BOM,
  LF“). Bei einer bestehenden PowerShell-Datei ohne BOM bietet die Seite „Mit BOM
  speichern“ an; das Häkchen ist gesetzt, wenn die Datei Zeichen außerhalb von ASCII
  enthält. Hochladen und Push ändern Dateien nie.
- **Hinweis auf Zugangsdaten:** Der Editor markiert Kennwörter, Token und private Schlüssel, die als
  Wert in der Datei stehen, gelb an der Zeile, in jeder Datei, auch ohne Syntaxprüfung. Beim
  Speichern fragt das Portal dann einmal nach („Trotzdem speichern“), wie bei einem Syntaxfehler.
  Erkannt werden unter anderem `$password = "…"`, `ConvertTo-SecureString "…"`, Parameter wie
  `-Password "…"`, `password: …` in YAML, INI und `.env`, `Password=…` in Verbindungszeichenfolgen,
  `https://name:kennwort@…`, `-----BEGIN … PRIVATE KEY-----` sowie Token von GitHub, GitLab, AWS und
  Slack. Platzhalter wie `$env:…`, `${…}`, `<…>`, `!secret …` oder `changeme` gelten nicht als Wert.
  Gemeldet werden nur Zeile, Spalte und Art, nie der Wert. Die Regeln sind bewusst eng: Ein Fund
  fehlt eher, als dass harmlose Zeilen gemeldet werden.
- **Änderungen ansehen:** Der Knopf unter dem Editor zeigt den Zeilenvergleich
  gegen den gespeicherten Stand und wie die Datei gespeichert würde (BOM, Zeilenenden).
  Solange die Vorschau offen ist, folgt sie dem Tippen.
- **Entwurf im Browser:** Ungespeicherter Text bleibt im Browser (localStorage)
  liegen, je Datei und Seite. Wer die Seite mit ungespeicherten Änderungen verlässt, bekommt
  die Rückfrage des Browsers. Kommt man wieder, bietet die Seite den Entwurf an
  („Entwurf wiederherstellen“ oder „Verwerfen“), mit dem Hinweis, wenn die Datei
  inzwischen anders gespeichert ist. Nach erfolgreichem Speichern ist der Entwurf weg;
  scheitert das Speichern (Sitzung abgelaufen, Netz weg), bleibt er. Entwürfe älter als
  sieben Tage löscht der Editor. Der Entwurf liegt im Browserprofil des Rechners: Auf einem
  geteilten Rechner nach der Arbeit „Verwerfen“ wählen oder speichern.
- **Code-Editor:** Statt des Textfelds steht ein Editor mit Zeilennummern, Farben je Sprache,
  Klammerpaaren und Suche (Strg+F, Ersetzen Strg+H). Tab rückt ein; Esc und danach Tab verlässt den
  Editor. Die Sprache folgt der Endung:

  | Sprache | Endungen | Syntaxprüfung |
  |---|---|---|
  | YAML | `.yml`, `.yaml` | ja (PyYAML) |
  | PowerShell | `.ps1`, `.psm1`, `.psd1` | ja, mit dem Parser von PowerShell; das Skript wird nicht ausgeführt |
  | Python | `.py` | ja, mit dem Parser von Python; das Skript wird nicht ausgeführt |
  | JSON | `.json` | ja |
  | XML | `.xml`, `.config`, `.ps1xml`, `.xaml`, `.xsd`, `.xsl`, `.xslt`, `.csproj`, `.props`, `.targets`, `.resx`, `.nuspec` | ja; Dateien mit Entity-Deklarationen in der DTD gelten als Fehler und werden nicht ausgewertet |
  | TOML | `.toml` | ja |
  | INI | `.ini` | ja, grob: Eintrag vor dem ersten Abschnitt, doppelte Abschnitte und Schlüssel |
  | Shell | `.sh`, `.bash` | nur im Docker-Betrieb (`bash -n`) |
  | Markdown, SQL, Batch | `.md`, `.sql`, `.bat`, `.cmd` | nein, nur Farben |

  Geprüft wird nach jeder Tipp-Pause (gut eine Sekunde) und mit „Prüfen“; Fehler stehen an
  der Zeile und unter dem Editor. Beim Speichern prüft der Server noch einmal. Findet er
  einen Fehler, speichert er nicht, sondern zeigt die Fehler mit Zeile und Spalte und den
  Knopf „Trotzdem speichern“ (bei einer neuen Datei „Trotzdem anlegen“). PowerShell prüft
  der Server mit `pwsh`, unter Windows ersatzweise mit `powershell.exe`; das Docker-Image
  bringt `pwsh` mit (`deploy/pwsh.json`). Fehlt beides, sagt der Editor „nicht verfügbar“,
  und gespeichert wird ohne Prüfung. Ohne JavaScript bleibt das einfache Textfeld; geprüft
  wird dann nur beim Speichern.
- **Hinweise:** Gut vier Sekunden nach der letzten Eingabe prüft der Editor
  PowerShell zusätzlich mit [PSScriptAnalyzer](https://github.com/PowerShell/PSScriptAnalyzer)
  und Python mit [pyflakes](https://github.com/PyCQA/pyflakes), jeweils mit deren Standardregeln.
  Die Funde stehen als Hinweis (blau) an der Zeile mit Regelname, unter dem Editor die Anzahl.
  Sie halten das Speichern nicht auf. Syntaxfehler meldet nur die Syntaxprüfung. Höchstens 100
  Hinweise je Datei, Zeitlimit 40 Sekunden. Docker-Image und Windows-Paket bringen das Modul mit
  (`deploy/psscriptanalyzer.json`), unter Windows im Ordner `powershell-module` der Installation.
  Fehlt es dort, nimmt das Portal ein auf dem Server installiertes PSScriptAnalyzer.
- **Löschen** einer Datei und **Wiederherstellen** eines früheren Stands einer Datei ergeben
  ebenfalls je einen neuen Stand; der Verlauf bleibt.
- **Gleichzeitige Änderung:** Gibt es beim Speichern inzwischen einen neueren Stand, lehnt
  das Portal ab, statt ihn zu überschreiben.
- Als Autor steht der Anzeigename mit der Adresse `<Benutzername>@<Host des Portals>`.

## Lesen und suchen

- **Zeilenlinks:** Die Zeilennummer einer Datei ist ein Link (`#L12`); die Zeile wird
  markiert, die Adresse lässt sich weitergeben.
- **Markdown** (`.md`, `.markdown`) erscheint gerendert, ohne HTML; „Quelltext“ zeigt den Text.
- **Datei finden:** Suche nach Teilen des Pfads, mit „im Inhalt suchen“ auch in Textdateien
  bis 512 KiB. Höchstens 200 Treffer, 20.000 Dateien und 64 MiB gelesener Text je Suche;
  darüber bricht sie ab und sagt das.
- **Blame:** je Zeile der Stand, der sie zuletzt geändert hat. Nur für Textdateien bis 512 KiB
  mit höchstens 500 Ständen; Umbenennungen werden nicht verfolgt.

## Merge Requests

Ein Merge Request bittet darum, einen Branch nach `main` zu übernehmen. Bewusst schlank:
Ziel ist immer `main`, es gibt keine Freigaben, Prüfer oder Pipelines.

- **Anlegen:** Reiter „Merge Requests“ → „Neuer Merge Request“, oder auf der Seite
  „Branches“ bzw. über der Dateiliste eines Branches. Titel (Vorgabe: Kommentar des letzten
  Stands) und Beschreibung in Markdown. Je Branch gibt es höchstens einen offenen.
- **Ansehen:** Übersicht mit Beschreibung, Zustand und Kommentaren; „Stände“ zeigt, was
  nur der Branch hat, „Änderungen“ den Unterschied seit dem letzten gemeinsamen Stand.
- **Mergen** legt auf `main` einen Stand mit zwei Eltern an (wie `git merge --no-ff`).
  Zusammengeführt wird je Datei: Was nur der Branch seit dem gemeinsamen Stand geändert
  hat, kommt dazu. Haben `main` und der Branch **dieselbe Datei unterschiedlich**
  geändert, mergt das Portal nicht; die Seite nennt die Dateien und die Befehle, um per
  git zusammenzuführen und den Branch zu pushen. Danach geht es im Portal. Der Branch
  bleibt nach dem Mergen bestehen.
- **Schließen** beendet einen Merge Request ohne Mergen; „Wieder öffnen“ geht, solange
  der Branch existiert und kein anderer für ihn offen ist.
- **Nachrichten:** Anlegen, Kommentar, Mergen und Schließen gehen an die Beobachter
  ([benachrichtigungen.md](benachrichtigungen.md#git)).

## Aufgaben

Aufgaben der Anwendung [Aufgaben](aufgaben.md) übernehmen die Rolle von Issues:

- **Reiter „Aufgaben“** eines Repositorys: Aufgaben, die mit `#git/<Nummer>` darauf
  verweisen, und „Aufgabe anlegen“ mit dem Verweis in der Beschreibung. Die Nummer nennt
  der Reiter. Nur, wenn die Anwendung Aufgaben eingeschaltet ist und man sie öffnen darf.
- **Verweise als Links:** In Kommentaren zu Ständen und in Beschreibung und Kommentaren
  eines Merge Requests wird `#12` zum Link auf die Aufgabe 12, ebenso `#tasks/12` und die
  übrigen Verweise der Aufgaben (`#systems/3` …). Verlinkt wird nur, was man sehen darf;
  sonst bleibt der Text. Achtung bei importierten Repositories: `#12` aus einem anderen
  System (etwa „Merge pull request #12“) zeigt auf die Aufgabe 12 des Portals, falls es sie
  gibt.
- **Merge Requests als Ziel:** `#git/mr/<Nummer>` verweist aus jeder Anwendung
  auf einen Merge Request; die Nummer ist die im Portal (Vorschläge beim Tippen finden sie),
  nicht die mit „!“. Die Seite des Merge Requests zeigt „Aufgaben, die hierauf verweisen“.
- **Dateien als Ziel:** `#git/files/<Nummer>` verweist aus jeder Anwendung auf eine Datei. Die
  Auswahl beim Tippen sucht nach Pfad und Repository; die Nummer steht auch auf der Seite der
  Datei. Gezeigt wird der Stand auf `main`. Beim Umbenennen oder Verschieben ohne Änderung bleibt
  die Nummer an der Datei. Wird eine Datei zugleich umbenannt und geändert, gilt sie als neu und die
  alte als gelöscht. Der Verweis auf eine gelöschte Datei öffnet ihren Verlauf. Nummern bekommen
  alle Dateien auf `main` außer symbolischen Links und Submodulen. Ändert sich eine Datei, auf die
  ein Dokument verweist, ist das Dokument neu zu prüfen
  ([dokumentation.md](dokumentation.md#dateien-im-git)).
- **Rückverweise:** Beschreibung und Kommentare eines Merge Requests und Kommentare zu Ständen
  erscheinen auf dem Ziel unter „Weitere Einträge, die hierauf verweisen“. Bei Ständen zählen nur
  ausgeschriebene Verweise (`#tasks/12`), festgehalten beim Push und beim Speichern
  ([aufgaben.md](aufgaben.md#verweise-in-notizen-anderer-anwendungen)). Ein Stand, der nach einem
  überschriebenen Verlauf nicht mehr existiert, bleibt dort stehen.
- **Vorschläge beim Tippen von `#`** in „Kommentar zum Stand“ und in Beschreibung und
  Kommentar eines Merge Requests.
- Die Portal-Suche und die Vorschläge beim Tippen von `#` finden Repositories nach Name,
  Beschreibung und Team (archivierte nicht), auch Merge Requests nach Titel,
  Branch und Nummer.

## Mit git arbeiten

Adresse: `<Adresse des Portals>/git/<Name>.git`. `git` fragt nach Benutzername und Passwort:
der Benutzername des Portals und als Passwort ein **persönliches Token**. Das Passwort des
Portals gilt hier nicht.

```text
git clone https://portal.firma.example/git/skripte.git
```

- **Token** legt jeder unter „Meine Token“ selbst an: Name, Laufzeit 30, 90 oder 365 Tage
  oder „läuft nicht ab“, nur lesen oder lesen und schreiben. Das Portal zeigt es einmal und
  speichert nur eine Prüfsumme. Höchstens 20 gültige Token je Benutzer. Ein Token ohne
  Ablauf ist für Aufträge gedacht, die unbeaufsichtigt laufen; geht es verloren, gilt es,
  bis man es widerruft.
- **Ein Token kann nie mehr als sein Besitzer:** Es gilt für die Repositories, die er im
  Portal sieht. Wer in der Anwendung nur liest, bekommt kein schreibendes Token. Gesperrte
  Konten, Konten mit fälligem Passwortwechsel und AD-Konten, die nicht mehr in einer
  berechtigten Gruppe sind, werden abgewiesen.
- **Fehlversuche:** Nach zehn falschen Anmeldungen in 15 Minuten nimmt das Portal von dieser
  Adresse vorübergehend keine Anmeldung für `git` mehr an.
- **Push:** Angenommen werden Branches und Tags (`refs/heads/`, `refs/tags/`). Wer schreiben
  darf, darf auch einen Verlauf überschreiben (`--force`) und Branches löschen. Das Portal
  hält jeden gesetzten Branch fest: wer, wann, von welchem auf welchen Stand, und ob dabei
  Verlauf überschrieben wurde. Das steht im Änderungsprotokoll und auf der Verlaufsseite.
- **Hinweis auf Zugangsdaten beim Push:** Der Push wird immer angenommen. Stehen in den neuen
  Ständen mögliche Zugangsdaten, meldet `git push` sie als Zeilen mit `remote:` (Pfad, Zeile,
  Spalte, Art; nie der Wert). Geprüft wird jeder neue Stand gegen seinen Vorgänger, auch einer,
  dessen Kennwort ein späterer Stand im selben Push wieder entfernt: Im Verlauf steht es trotzdem.
  Bei einem neuen Branch zählt nur, was nicht schon auf `main` liegt; höchstens 200 Stände und 2000
  Dateien je Push. Dieselben Regeln wie im Editor.
- **Hooks:** Skripte im Ordner `hooks` eines Repositorys führt das Portal nie aus.
- **Nur Smart-HTTP:** Klonen und Pushen laufen über HTTP(S). SSH gibt es nicht.

## Beobachten

Wer ein Repository beobachtet, bekommt bei jedem neuen Stand auf `main` eine Nachricht an
sein Standardziel: [benachrichtigungen.md](benachrichtigungen.md#git).

## Rechte

| Wer | Darf |
|---|---|
| Nur-Lesen | sehen, herunterladen, klonen (lesendes Token), beobachten |
| Benutzer | zusätzlich Repositories anlegen, hochladen, löschen, wiederherstellen, pushen; Merge Requests anlegen, kommentieren, mergen, schließen |
| Leitung des Teams, Admins | zusätzlich Beschreibung ändern, archivieren |
| Admins | zusätzlich ein archiviertes Repository endgültig löschen |

Sichtbar ist ein Repository nur für Benutzer, die sein Team sehen. Für alle anderen
gibt es das Repository nicht, auch nicht für `git`.

## Einstellungen

| Einstellung | Wo | Vorgabe | Bedeutung |
|---|---|---|---|
| Größter Push und größte hochgeladene Datei (`GIT_MAX_PUSH_MB`) | Verwaltung → Git | 50 | 1 bis 2048 MiB. Gilt je Push mit `git` und je Datei beim Hochladen im Browser. Nur im Portal, nicht in portal.env |

**Hinter einem Webserver** gilt zusätzlich dessen Grenze für die Größe einer Anfrage:

- **IIS:** Die `web.config` des Portals lässt unter `/git` Anfragen bis zur
  Obergrenze der Einstellung zu; für alle anderen Adressen bleibt es bei rund 21 MiB.
  `install.ps1` schreibt die Datei bei jedem Update neu.
- **Anderer Reverse-Proxy** (nginx, Traefik): die Grenze für `/git/` dort passend setzen,
  bei nginx `client_max_body_size`.

## Grenzen

- Inhaltliche Hinweise nur für PowerShell und Python, nur mit den Standardregeln der Werkzeuge
  und nur als Warnung.
- Hochladen im Browser prüft nicht auf Zugangsdaten, nur der Editor und der Push.
- Merge Requests nur nach `main`, ohne Freigaben und ohne Auflösen von Konflikten im
  Browser; keine Rechte je Branch, kein Schutz von `main` vor Überschreiben.
- Im Browser wird Text bis 512 KiB gezeigt; größere und binäre Dateien nur zum Herunterladen.
- Ein ZIP gibt es bis 2 GiB und 20000 Dateien.
- Kein Git LFS, keine Submodule in der Anzeige.
