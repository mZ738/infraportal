# Konfiguration

Ein Admin stellt fast alles im Portal ein, unter **Verwaltung**. In `portal.env` (bzw. der Umgebung)
stehen nur die **Start-Werte**, die der Prozess braucht, bevor er die Datenbank liest oder die der
Installer setzt:

| Start-Wert | Bedeutung |
|---|---|
| `DATABASE_PATH` | Datenbank |
| `SECRET_KEY_FILE` | Schlüsseldatei für die Secrets; ohne Eintrag `portal.key` neben der Datenbank |
| `LOG_FILE`, `LOG_LEVEL` | Protokoll |
| `HOST`, `PORT`, `FORWARDED_ALLOW_IPS` | Adresse des Prozesses, vertrauenswürdiger Proxy |
| `COOKIE_SECURE` | Cookies nur über HTTPS |
| `BOOTSTRAP_ADMIN_USERNAME`, `BOOTSTRAP_ADMIN_PASSWORD` | erster Admin bei automatisierten Installationen |
| `PORTAL_ENV_FILE` | Pfad der `portal.env`, statt `--env-file` |
| `AUTO_UPDATE_DIR` | Austauschordner für das automatische Update (nur Windows, setzt der Installer); ohne Eintrag gibt es die Funktion nicht |
| `MONITORING_CONFIG_DIR`, `MONITORING_PROMETHEUS_URL`, `MONITORING_ALERTMANAGER_URL`, `MONITORING_SCRAPE_URL`, `MONITORING_BLACKBOX_URL`, `MONITORING_GRAFANA_URL`, `MONITORING_GRAFANA_PUBLIC_URL` | Lage des Monitoring-Bündels; setzen der Installer bzw. `docker-compose.yml` |

Ungültige Start-Werte brechen den Start ab. Die Vorlagen: [deploy/docker](../deploy/docker/portal.env.example),
[deploy/windows-iis](../deploy/windows-iis/portal.env.example).

## Einstellungen im Portal

Die Verwaltung hat links eine Seitenleiste mit einem Suchfeld darüber. Unter „Benutzer und Zugriff“
stehen **Benutzer**, **Berechtigungen**, **Standard-Berechtigungen** (Rollen je Team),
**Sitzungen**, **Änderungsprotokoll** und **Benachrichtigungen** (Ziele und Abonnements aller
Benutzer). Unter „Portal“ stehen die vier Seiten der portalweiten Einstellungen, **Anwendungen** und
**Team fehlt** (Einträge ohne Team), darunter je Gruppe die eingeschalteten Anwendungen. Jede Gruppe
der Seitenleiste klappt auf und zu; offen ist die Gruppe der aktuellen Seite. Im Folgenden heißt
jede dieser Seiten weiter „Reiter“. Ein Reiter speichert nur seine eigenen Werte; das gilt sofort,
ohne Neustart, und steht im Änderungsprotokoll.

Die portalweiten Einstellungen sind nach dem geteilt, was andere Systeme auch trennen:

| Reiter | Abschnitte |
|---|---|
| Allgemein | Titel, Zeitzone, Adresse des Portals, Umgebung, Bezeichnung für ein Team; Anmeldeseite (Version zeigen, Kontakt, Nutzungshinweis); unter Windows Automatisches Update ([Abschnitt unten](#automatisches-update)) |
| Anmeldung und Sicherheit | Sitzungen und Konten (Höchstdauer, Leerlauf, Sperre inaktiver Konten), Anmeldung mit dem AD-Konto. Die Tokens der API für Skripte stehen auf der Seite API ([api.md](api.md)) |
| Anbindungen | Azure DevOps, AD-Zugang, Mailserver, Namen der Server (DNS-Suffixe); dazu die Zugänge einzelner Anwendungen: Verbindung zum Security Center, Verbindung zu Automic, Zugang zu Windows-Servern, Zugang zu Linux-Servern (SSH, mit dem Schlüssel des Portals), Lesekonto der Software-Freigaben, Konto der Dokumentations-Freigabe. Jede nennt, welche Anwendung sie nutzt; die Zugänge einer ausgeschalteten Anwendung fehlen |
| Betrieb | Backup (Ordner, Anzahl, Abstand), Aufbewahrung des Änderungsprotokolls |
| Anwendungen | ein/aus, Reihenfolge, Gruppe, Titel und Beschreibung der Kachel |
| Zertifikatsinventar | Tickets, Benachrichtigungen (an/aus, Stufen, Status ohne Meldung; wohin, steht bei den Zielen des Monitorings), Überwachung, Hochladen (größte Datei), Ticket-Vorlage |
| Firewall-Management | Tickets, Ticket-Vorlage |
| Server / Systeme | Aufbewahrung des Verlaufs, Patch-Stand, Speicherplatz-Prognose, Prüfungen (Support-Ende, Defender, Ausnahmen für Dienste und Aufgaben, Warnfrist und Ausnahmen für Laufzeiten), Inventarisierung durch das Portal (an/aus, Zeitplan, erlaubte Netze), Ordnergrößen. Konto, Passwort, Verfahren, HTTPS und SSH stehen unter Anbindungen |
| Monitoring | Schwellen der Alarme (Laufwerk, Prognose, CPU, Arbeitsspeicher), Benachrichtigung (Sammeln, Erinnern, Abgleich, Heartbeat, gemeldete Prüfungen, Wochenübersicht) |
| Schwachstellen | Abruf aus dem Security Center (Uhrzeiten, Aufbewahrung, Schweregrad), Fristen und Behebung, Alarm und Metriken. Die Verbindung steht unter Anbindungen |
| SAP | Berichte des Skripts (Abstand, Team nach SID), Bewertung (Lizenz, Backups, Zertifikate, Kurzdumps, IDocs) |
| AD-Vergleich | Tickets für fehlende AD-Gruppen (Projekt, Zugewiesen an, übergeordnetes Element), Ticket-Vorlage; der AD-Zugang steht unter Anbindungen |
| Tickets | Hierarchie in Azure DevOps (Epics, Typen, Zustände, Aufbewahrung des gelesenen Stands), Neue Aufgabe (Typ, Mandant als Pflicht, Aufgaben zur User Story) |
| Ticket-Übersicht | Welche Tickets (Projekte, ausgenommene Zustände, Typen, Tag), Fristen je Priorität (Feld, Stufen, Frist ohne Priorität), Abruf aus Azure DevOps (Abstand) |
| AD-Gruppen-Wächter | Beobachtete Gruppen (Liste, verschachtelte Mitglieder), Prüfung und Alarm (Abstand, Warnung, Dauer, Aufbewahrung) |
| Automic | Abruf aus Automic (Abstand, Aufbewahrung, Typen), Alarme zu Läufen (Grenzen für Fehler, Hänger, Stille, Ausbleiben), Startbare Objekte, Agent und Server (wo der Servername im Namen eines Agenten steht). Die Verbindung steht unter Anbindungen |
| Lizenzen und Zugänge | Fristen und Alarme (Warnung, kritisch, Auslastung, gescheiterte Abrufe), Abruf der automatischen Quellen (Abstand), Dienstkonten im AD (OUs, Gruppen, Muster; ohne Kommas, z. B. `firma.example/Dienste` und `firma.example\svc_*`), PAT der Azure-DevOps-Anbindung (Abfrage, Ablauf von Hand). AD-Zugang und Azure DevOps stehen unter Anbindungen |
| Aufgaben | Tagesübersicht (Uhrzeit, `TASKS_DAILY_TIME`), Meine Aufgaben: Tickets aus Azure DevOps (Spalte je Ticket-Status, `TASKS_TICKET_STATES`), Ticketnummer vermerken (Mindest- und Höchstzahl der Stellen, `TASKS_TICKET_MIN_DIGITS`, `TASKS_TICKET_MAX_DIGITS`), Aufgaben aus Abläufen (je Art Schalter, Vorgabe aus, und Vorlauf, `TASKS_EXPIRY_…`): [aufgaben.md](aufgaben.md) |
| Dokumentation | Ablage (Ordner der Dokumente, Ordner für den täglichen Notfall-Export), Texterkennung aus Fotos (Sprachen; Pfad des Programms Tesseract, falls die mitgelieferte Bibliothek fehlt): [dokumentation.md](dokumentation.md). Das Konto der Freigabe steht unter Anbindungen |
| Git | Grenzen (größter Push und größte hochgeladene Datei, `GIT_MAX_PUSH_MB`) |
| Software | Freigaben und Installation: Stammordner, Abstand des Einlesens, größte Datei, Zeitgrenze der Verbindung, Zeitgrenze einer Installation, Neuabfrage nach „SCCM neu abfragen“, Installationsfenster je Umgebung. Das Lesekonto der Freigaben steht unter Anbindungen |
| AD-Berechtigungen | Ablage der Aufträge, Wartezeit, Mandanten, Applikationen, AD-Gruppen |

**Titel und Beschreibung der Kachel** (unter **Anwendungen**): Titel (höchstens 60 Zeichen) und
Beschreibung (höchstens 120 Zeichen). Leer heißt Vorgabe. Der Titel gilt auch in der Leiste oben und
in der Verwaltung. Die Adresse der Anwendung und die Überschrift in der Anwendung selbst ändern sich
nicht. Schlüssel: `TILE_TITLE_<ANWENDUNG>` und `TILE_DESCRIPTION_<ANWENDUNG>`, z. B.
`TILE_TITLE_SYSTEMS`; nur im Portal, nicht in `portal.env`.

**Suche**: Das Feld über der Seitenleiste durchsucht Titel, Hilfetext, Gruppe und
Seite aller Einstellungen; mehrere Wörter müssen alle vorkommen. Ein Treffer öffnet die Seite,
klappt die Gruppe auf und hebt die Zeile hervor.

**Verweise an den Gruppen**: Eine Anbindung nennt unter ihrer Überschrift, welche
Anwendungen sie nutzen. Umgekehrt nennt die Gruppe einer Anwendung, woher ihre Verbindung kommt
(„Verbindung: Anbindungen → Azure DevOps“).

Ein leeres Feld bedeutet den Standard. Die Befehle (`certificate-tickets` usw.) lesen dieselben Werte
aus der Datenbank.

### Passwörter und Tokens

Alle Felder der Art Secret (Passwörter, Tokens, Schlüssel, z. B. `AZDO_PAT`,
`AD_BIND_PASSWORD`; vollständige Liste: `SECRET_KEYS` in `runtime_settings.py`) zeigen nur
„gesetzt“ oder „nicht gesetzt“. Ein leeres Feld
lässt den Wert unverändert, das Häkchen **entfernen** löscht ihn. Gespeichert wird verschlüsselt
(Fernet: AES-128-CBC mit HMAC-SHA256) mit dem Schlüssel aus `SECRET_KEY_FILE`. Der Wert erscheint nie
auf einer Seite, im Änderungsprotokoll steht nur „(geändert)“ oder „(entfernt)“.

- **Schlüsseldatei:** Unter Windows legt der Installer sie als `config\portal.key` an (Administratoren,
  SYSTEM, lesend der Dienst). Unter Docker entsteht `/data/portal.key` beim ersten gespeicherten
  Secret; getrennt von den Daten ist sie besser aufgehoben, z. B. als Docker-Secret mit
  `SECRET_KEY_FILE`.
- **Backup:** Eine Datenbanksicherung allein verrät keine Secrets. Zum Wiederherstellen gehört die
  Schlüsseldatei dazu, sie mit sichern, aber getrennt aufbewahren.
- **Schlüssel verloren oder falsch:** Das Portal startet, die betroffenen Secrets gelten als nicht
  gesetzt, und Verwaltung > Portal > Allgemein nennt sie. Neu eingeben genügt.

### Übernahme aus portal.env

Beim ersten Start übernimmt das Portal jede Einstellung aus `portal.env` bzw. der Umgebung
einmalig in die Datenbank; Passwörter und Tokens verschlüsselt. Ein Merker in der Datenbank
verhindert eine zweite Übernahme. Unter Windows trägt der Installer die übernommenen Zeilen danach
aus `portal.env` aus (ohne Wert, als Kommentar). Unter Docker die Zeilen von Hand entfernen.

## portal.env ohne Neustart neu einlesen

Das betrifft nur die Start-Werte. Andere Einstellungen in der Datei gelten nicht; die Prüfung meldet
sie als ignoriert, und Verwaltung > Portal > Allgemein nennt die Zeilen.

Läuft das Portal mit `--env-file` (Windows-Paket), hat die Seite **Verwaltung > Portal >
Allgemein** die Karte **Konfigurationsdatei** mit zwei Schritten:

1. **Konfiguration prüfen** liest die Datei und prüft sie wie beim Start. Die Seite nennt die
   geänderten Schlüssel, nie ihre Werte. Übernommen wird noch nichts.
2. Erst danach erscheint **Neu einlesen**. Es übernimmt genau den geprüften Stand: Hat sich die
   Datei seitdem geändert, lehnt das Portal ab. Die Anwendung baut sich neu auf, angemeldete
   Benutzer bleiben angemeldet. Scheitert der Neuaufbau, gilt die bisherige Konfiguration weiter.

`HOST`, `PORT`, `LOG_FILE`, `LOG_LEVEL`, `FORWARDED_ALLOW_IPS` und `DATABASE_PATH` gelten nur beim
Start. Die Prüfung nennt sie gesondert, und sie bleiben bis zum Neustart beim bisherigen Wert.
Umgebungsvariablen gewinnen wie beim Start vor der Datei. Beide Schritte stehen im
Änderungsprotokoll. In Docker liegt `portal.env` in der Umgebung des Containers; dort gibt es die
Karte nicht, eine Änderung braucht `docker compose up -d`.

## Anwendungen auswählen

Es sind immer alle Anwendungen installiert. Unter **Verwaltung → Anwendungen** schaltet ein Admin
jede ein oder aus und legt mit den Pfeilen die Reihenfolge in der Leiste und auf der Startseite
fest. Das gilt sofort und steht im Änderungsprotokoll. Eine Anwendung aus einem späteren Update ist
eingeschaltet und steht am Ende. Gespeichert wird die Auswahl im Portal (`APPS_DISABLED`,
`APPS_ORDER`), nicht in `portal.env`.

- Eine ausgeschaltete Anwendung hat keine Adressen, keinen Menüeintrag, keinen Reiter in der
  Verwaltung und keine eigenen Vorschlagslisten. Ihre Zeitpläne laufen nicht.
- Ihre Tabellen sind trotzdem in der Datenbank; Einschalten braucht keine Installation.
- Querverweise zwischen Zertifikaten und Servern erscheinen nur, wenn beide aktiv sind.

Die Einstellungen eines Reiters stehen in Gruppen, die sich ein- und ausklappen lassen. Bis drei
Gruppen sind alle offen, darüber alle zu; eine Gruppe mit einem Fehler ist immer offen. „Alle
aufklappen“ und „Alle einklappen“ stehen darüber, und das Portal merkt sich je Reiter für die
Sitzung des Browsers, was offen war. „Speichern“ steht in einer eigenen Karte unter den Gruppen und
speichert alle Einstellungen des Reiters, auch die eingeklappten.

### Berechtigungen

**Verwaltung → Berechtigungen** zeigt alle Benutzer (mit Suche, 50 je Seite) als Zeilen und die
eingeschalteten Anwendungen nach Gruppe als Spalten. In jeder Zelle steht die Rolle: Kein
Zugriff, Nur-Lesen oder Benutzer. Beliebig viele Zellen ändern und einmal speichern. Die Zeile
„alle angezeigten“ setzt eine Anwendung für alle Benutzer der Seite, die keine Admins sind; mit
einer Suche also nur für die Treffer. Admins haben immer alle Anwendungen und stehen ohne Felder
da. Jede Änderung gilt sofort und steht je Benutzer im Änderungsprotokoll. Einzelne Rollen lassen
sich weiter unter **Benutzer** setzen.

Das **„i“** an jeder Spalte zeigt, was die Rollen in dieser Anwendung bedeuten: was
„Nur-Lesen“ sieht, was „Benutzer“ zusätzlich darf und was dort Admins vorbehalten bleibt. In
AD-Vergleich und Berichte unterscheiden sich „Nur-Lesen“ und „Benutzer“ nicht. Die Texte stehen
in `src/infraportal/role_info.py`.

Die **Reiter über der Tabelle** zeigen nur die Anwendungen einer Gruppe: „Alle“ und
je Gruppe einer, in der Adresse als `group` (`/admin/permissions?group=Inventar`). Gespeichert
werden dann nur die gezeigten Anwendungen; die übrigen bleiben, wie sie sind. Suche und Blättern
behalten die Gruppe. Die Tabelle rollt seitlich in ihrem Rahmen.

### Gruppen

Auf derselben Seite steht je Anwendung das Feld **Gruppe**. Die Gruppen entstehen allein aus
diesen Namen: Anwendungen mit demselben Namen (Groß- und Kleinschreibung egal) stehen zusammen,
ein neuer Name ergibt eine neue Gruppe, eine Gruppe ohne Anwendung gibt es nicht. Ein leeres Feld
nimmt die Vorgabe.

| Vorgabe | Anwendungen |
|---|---|
| Inventar | Zertifikatsinventar, Server / Systeme, Software, Lizenzen und Zugänge |
| Sicherheit und Betrieb | Firewall-Management, Monitoring, Schwachstellen, SAP, AD-Gruppen-Wächter, Automic |
| Aufträge | AD-Berechtigungen, Tickets, AD-Vergleich, Ticket-Übersicht, Aufgaben, SAP Package Bereitstellung |
| Auswertung | Berichte |
| Dokumentation | Dokumentation, Git |

Die Gruppen gelten an drei Stellen:

- **Startseite:** je Gruppe eine Überschrift, darunter die Kacheln mit Symbol.
- **Leiste oben:** je Gruppe ein Aufklappmenü. Wer höchstens vier Anwendungen sieht oder nur
  eine Gruppe hat, bekommt die Anwendungen einzeln.
- **Verwaltung:** die Seitenleiste.

Die Gruppen stehen in der Reihenfolge ihrer ersten Anwendung; innerhalb der Gruppe gilt die
Reihenfolge der Pfeile. Gespeichert wird je Anwendung `TILE_GROUP_<KENNUNG>`, nur wenn der Name
von der Vorgabe abweicht. Höchstens 40 Zeichen.

### Darstellung je Konto

Unter **Konto → Darstellung** stellt jeder Benutzer für sein Konto ein, wie das Portal aussieht.
Alles dort ist ein Formular und wirkt nach „Darstellung speichern“, auf jedem Gerät und auch für
Konten, die nur lesen dürfen. Auch die Adresse `/account#design` führt dorthin.

- **Design:** „Wie das System“ (hell oder dunkel nach Windows bzw. Browser, die Vorgabe),
  **Hell**, **Grau** oder **Dunkel**. Die Anmeldeseite folgt immer dem System.
- **Stil der Startseite**: **Karten** (Vorgabe: Symbol, Name und Beschreibung je
  Anwendung), **Lichtschein** (wie Karten; ein Schein im Farbton der Anwendung folgt dem Zeiger),
  **Kompakt** (je Gruppe eine Reihe kleiner Symbole mit Namen; die Beschreibung erscheint
  bei Zeiger oder Tastaturfokus in der Zeile darunter) oder **Klassisch** (schlichte Karten ohne
  Schatten, der Name in der Akzentfarbe, nichts bewegt sich). Auf einem Gerät ohne Zeiger zeigt
  „Kompakt“ nur die Namen. Alle Konten beginnen mit „Karten“.
- **Hintergrundbild:** siehe „Hintergrundbild je Design“ unten.
- **Akzentfarbe**: Blau (Vorgabe), Petrol, Violett, Beere, Orange oder Grün. Sie
  färbt Links, Hauptknopf, aktiven Reiter und Fokusrahmen, in den Anwendungen wie im Portal. Die
  Farben der Anwendungen und die für Fehler und Warnungen bleiben.
- **Bewegung**: „Wie das System“ (an, außer Windows oder der Browser verlangen
  weniger Bewegung) oder „Aus“. Betrifft das Einblenden und Anheben der Kacheln der Startseite
  und das Hereingleiten der Leiste „Neuigkeiten“.
- Jede Änderung steht im Änderungsprotokoll („Eigene Darstellung setzen“).

Die Seite **Konto** hat Reiter: Passwort, Darstellung, Startseite, Azure DevOps und Sitzung.
Der Reiter „Startseite“ (`/account#start`) enthält die Standardseite und die Bausteine der eigenen
Startseite ([startseite.md](startseite.md)). Ein Reiter fehlt, wenn es den Abschnitt für das Konto
nicht gibt: „Passwort“ bei der Anmeldung mit dem AD-Konto, „Azure DevOps“ ohne die Anbindung. Jeder
Reiter hat eine Adresse, etwa `/account#devops`.

### Standardseite je Konto

Unter **Konto → Startseite**, Abschnitt „Standardseite“, wählt jeder Benutzer, welche Seite
sich nach der Anmeldung
öffnet: eine Anwendung oder eine ihrer Unterseiten, zum Beispiel „Tickets“ → „Spezialfunktionen“.
Ohne Wahl öffnet sich die Startseite. Auch Konten, die nur lesen dürfen, stellen das für sich ein.

- **Auswahl:** zwei Felder. „Anwendung“ nennt die Startseite und die freigegebenen Anwendungen;
  „Unterseite“ nennt die Unterseiten der gewählten Anwendung aus deren Kopfzeile, ohne Wahl
  öffnet sich die Übersicht der Anwendung. Beide enthalten nur, was das Konto öffnen darf: Seiten,
  die die Rolle „Benutzer“ brauchen (Tickets → Spezialfunktionen) oder nur Admins offenstehen
  (Tickets → Epics und Prüfung), fehlen bei allen anderen. Nicht zur Auswahl stehen Knöpfe, die
  etwas anlegen, die das Portal verlassen oder die es nur mit einer eingerichteten Anbindung gibt.
- **Ohne JavaScript:** Das Feld „Unterseite“ zeigt dann die Unterseiten aller Anwendungen, nach
  Anwendung gruppiert. Passt die Unterseite nicht zur gewählten Anwendung, speichert das Portal
  nichts und meldet das. Mit „Startseite“ bleibt „Unterseite“ auf „Übersicht der Anwendung“.
- **Wann sie gilt:** nach der Anmeldung, wenn kein bestimmtes Ziel verlangt war. Wer einen Link
  auf eine Seite des Portals öffnet und sich dafür anmeldet, landet auf dieser Seite. Eine
  verlangte Passwortänderung geht vor. Die Startseite bleibt über „Portal“ oben links erreichbar.
- **Berechtigung:** Das Portal prüft die Wahl beim Speichern und bei jeder Anmeldung gegen die
  Liste des Kontos. Ist die Anwendung inzwischen ausgeschaltet oder nicht mehr freigegeben, oder
  reicht die Rolle nicht mehr, öffnet sich die Startseite; die Wahl bleibt gespeichert und gilt
  wieder, sobald die Seite wieder offensteht.
- Jede Änderung steht im Änderungsprotokoll („Eigene Standardseite setzen“).

### Bezeichnung für ein Team

Benutzer und Einträge gehören zu einem **Team**. Wie das heißt, wählt ein Admin unter
**Verwaltung → Allgemein**, „Bezeichnung für ein Team“ (`TEAM_TERM`):

| Wahl | Im Text | Für |
|---|---|---|
| Team | das Team, die Teams | Vorgabe einer neuen Installation |
| Sachgebiet | das Sachgebiet, die Sachgebiete | |
| Referat | das Referat, die Referate | |
| Dezernat | das Dezernat, die Dezernate | |

Die Wahl gilt sofort, ohne Neustart, für alle Seiten, Meldungen, E-Mails, Nachrichten, Berichte
und das mitgelieferte Dashboard. Diese Dokumentation schreibt „Team“.

**Unabhängig von der Wahl** bleiben:

- technische Namen: das Label `sachgebiet` der Metriken und Alarme, die Felder der API, die
  Platzhalter der Ticket-Vorlagen und die Spalte „Sachgebiet“ der CSV-Exporte. Skripte, Regeln
  und eigene Dashboards laufen deshalb nach einer anderen Wahl weiter.
- schon geschriebene Texte, etwa im Änderungsprotokoll, in Verläufen und in versendeten Nachrichten.
- die Adressen: Sie enthalten `team`. Alte Adressen und Links (`/admin/sachgebiete`,
  `?sachgebiet=…`) führen weiter zum Ziel.

### Automatisches Update

Der Abschnitt steht unter **Verwaltung → Portal → Allgemein**, sobald der Installer das automatische
Update eingerichtet hat (`AUTO_UPDATE_DIR`). Unter Docker gibt es ihn nicht. Was wann geschieht:
[betrieb.md](betrieb.md#automatisches-update).

| Einstellung | Schlüssel | Vorgabe |
|---|---|---|
| Neue Pakete automatisch installieren | `AUTO_UPDATE_ENABLED` | an |
| Uhrzeit des Updates (HH:MM, Zeitzone des Portals) | `AUTO_UPDATE_TIME` | `20:00` |
| Ankündigung mindestens (Stunden vorher, 1 bis 336) | `AUTO_UPDATE_NOTICE_HOURS` | `24` |
| Erlaubte Wochentage | `AUTO_UPDATE_DAYS` | alle |

Ändert sich Uhrzeit, Vorlauf, Wochentag oder Zeitzone, plant das Portal ein schon angekündigtes
Update neu, wieder mit dem vollen Vorlauf.

### Hintergrundbild je Design

Unter **Verwaltung > Portal > Allgemein**, Abschnitt „Hintergrundbild“, legt die
Verwaltung je Design (Hell, Grau, Dunkel) fest: **Kein Bild** (Vorgabe), **Mitgeliefertes Bild**
oder **Eigenes Bild**. Ein eigenes Bild ist PNG, JPEG oder WebP bis 5 MB, am besten 1920 × 1080
oder größer; SVG nimmt das Portal nicht an. Wer eine Datei wählt, legt damit „Eigenes Bild“ fest;
„Eigenes Bild“ ohne neue Datei behält das bisherige. Die Änderung gilt sofort und steht im
Änderungsprotokoll.

Das Bild liegt hinter allen Seiten des Portals und der Anwendungen, nicht auf der
Anmeldeseite und nicht im Druck. „Wie das System“ nimmt das Bild von Hell oder Dunkel. Unter
**Konto → Darstellung** wählt jeder Benutzer **Bild der Verwaltung** (Vorgabe),
**Mitgeliefertes Bild** oder **Kein Bild**. Die Wahl gilt im jeweils aktiven Design; „Bild der Verwaltung“ zeigt
kein Bild, wo die Verwaltung keins festgelegt hat.

Auf der Startseite steht jede Schrift auf deckender Fläche: Überschriften und Fußzeile auf einer
Plakette, im Stil „Kompakt“ jede Reihe auf einer Karte. Auf den übrigen Seiten steht Text teils
direkt auf dem Hintergrund (Überschriften, Fußzeile). Ein eigenes Bild sollte deshalb ruhig und
blass sein und zur Grundfarbe des Designs passen. Die mitgelieferten Bilder erzeugt
`deploy/skripte/hintergruende.py`; ein Test prüft, dass die Dateien dazu passen.
