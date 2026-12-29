# Automic

Die Anwendung liest die Läufe eines Mandanten aus Broadcom Automic Automation über
die AE REST API, zeigt fehlgeschlagene, hängende und ausbleibende Jobs und meldet sie über das
Monitoring. Objekte aus einer Freigabeliste lassen sich aus dem Portal starten.

## Seiten

| Seite | Inhalt |
|---|---|
| Übersicht | Kennzahlen der letzten 24 Stunden; darunter als Reiter mit Zähler die Listen „Fehlgeschlagen“, „Läuft zu lange“, „Ungewöhnliche Laufzeit“, „Bleibt aus“. Vorn steht der erste Reiter mit Einträgen |
| Läufe | alle Läufe mit Filtern nach Objektname, Zustand, Typ und Zeitraum (1 Stunde bis 7 Tage) |
| Lauf | ein Lauf mit Zustand, Zeiten und Agent (mit Link auf den Server, siehe „Agent und Server“), mit „Sonst“ (Median und Spanne der letzten gelungenen Läufe) und den Knöpfen „Abbrechen …“ bzw. „Neu starten …“; darunter seine **Ausgabe**: die Reports, die Automic für ihn nennt, und der Inhalt des gewählten |
| Jobs | alle Objekte mit gespeicherten Läufen, solche mit Befund zuerst; Löschen (siehe „Job löschen“). Der Name öffnet den Verlauf |
| Verlauf eines Jobs | Laufzeit der Läufe als Kurve, übliche Dauer, Erfolgsquote, letzte Fehler, Median je Tag (siehe „Verlauf je Job und Ranglisten“) |
| Ranglisten | „Scheitert am häufigsten“ und „Wird langsamer“ |
| Starten | die Objekte der Freigabeliste mit ihrer Beschreibung; „Starten …“ öffnet eine Rückfrage |
| Abrufe | die letzten Abrufe, „Jetzt abrufen“ und „Verbindung prüfen“ |

Mit eingetragener Adresse der AWI steht in der Kopfzeile der Knopf **AWI öffnen** (neues
Fenster).

**Ausgabe eines Laufs**: Der Objektname in der Liste „Läufe“ öffnet die Seite des
Laufs. Erst dieser Aufruf fragt Automic nach den Reports des Laufs
(`GET /<Mandant>/executions/<run_id>/reports`) und zeigt sie als Knöpfe (`REP`, `ACT`, `PLOG` …,
je nach Lauf). Ein Klick liest den Inhalt (`…/reports/<Typ>`) und zeigt ihn als Text. Nichts davon
wird im Portal gespeichert; für alle Läufe im Voraus geladen wird nichts. Gezeigt werden die
ersten 50 Seiten und höchstens 400.000 Zeichen, danach verweist ein Hinweis auf die AWI. Reports,
die Automic nicht in seiner Datenbank hält (externe), liefert die API nicht; ihr Knopf ist
ausgegraut. Die Seite gibt es nur für Läufe, die das Portal gelesen hat.

Gezeigt und gemeldet werden die Typen `JOBS`, `JOBP` und `JSCH` (einstellbar). Andere Typen,
etwa `REPORT` oder `C_HOSTG`, zeigt die Liste nur über den Filter „Alle Typen“ bzw. den Typ; sie
lösen nie einen Alarm aus.

## Abruf

Das Portal fragt alle 5 Minuten (einstellbar) `GET /ae/api/v1/<Mandant>/executions` ab, mit
`include_deactivated=true`, 500 Läufen je Seite und `start_at_run_id` zum Blättern.

- **Erster Abruf:** alle Läufe, die in den letzten 30 Tagen (Aufbewahrung) aktiviert wurden.
- **Danach:** beendet seit dem letzten gelungenen Abruf (mit 10 Minuten Überlappung) und alles,
  was in den letzten 24 Stunden aktiviert wurde. Jeder Lauf steht einmal in der Datenbank und
  wird bei jedem Abruf auf den neuesten Stand gebracht.
- Scheitert ein Abruf, bleibt der gespeicherte Stand. Die Meldung nennt nur den HTTP-Status oder
  den Typ des Fehlers, nie den Text der Antwort oder den Token.

## Alarme

Die Grenzen rechnet das Portal; Prometheus prüft nur, ob es eine Reihe gibt. Wohin die Meldung
geht, bestimmen die Ziele der Anwendung Monitoring.

| Alarm | Stufe | Wann |
|---|---|---|
| `AutomicJobFehler` | kritisch | Lauf beendet mit `1800`, `1850`, `1851` oder blockiert (`1560`, `1562`). Bleibt, bis ein später aktivierter Lauf desselben Objekts mit `1900` endet, höchstens 24 Stunden |
| `AutomicJobLaeuftZuLange` | Warnung | Laufzeit über der Schätzung von Automic (`estimated_runtime`) mal 3, mindestens 15 Minuten; ohne Schätzung über 4 Stunden. Nie für `JSCH` und schlafende Läufe (`1701`) |
| `AutomicStille` | kritisch | im Mandanten wurde seit 30 Minuten kein Lauf aktiviert, obwohl der Abruf gelingt |
| `AutomicJobLaeuftLaengerAlsSonst` | Warnung | ein laufender Job liegt über der Grenze seiner eigenen Statistik (siehe unten). Nicht für Läufe, die schon `AutomicJobLaeuftZuLange` melden |
| `AutomicJobKuerzerAlsSonst` | Warnung | der jüngste gelungene Lauf eines Objekts endete deutlich früher als sonst; steht so lange wie ein Fehllauf (Einstellung „Fehllauf melden für“, Vorgabe 24 Stunden) |
| `AutomicJobBleibtAus` | Warnung | ein regelmäßig laufender Job (`JOBS`, `JOBP`) wurde länger als 2 × üblicher Abstand + 15 Minuten nicht aktiviert (10 Minuten bestätigt) |
| `AutomicNichtErreichbar` | kritisch | der Abruf scheitert dreimal in Folge; `reason` ist `anmeldung` (HTTP 401/403) oder `erreichbarkeit` |

**Fehllauf als geklärt markieren:** Ein Fehllauf lässt sich nicht „beheben“; der
Alarm stünde sonst, bis ein späterer Lauf gelingt oder 24 Stunden um sind. In der Übersicht
(Liste „Fehlgeschlagen“, Spalte „Klären“) und in der Alarmliste des Monitorings gibt es deshalb
„Als geklärt markieren“, mit freiwilligem Grund (höchstens 300 Zeichen).

- Geklärt wird **je Objekt** bis zum jüngsten Fehllauf (Zeitpunkt der Aktivierung). Ein später
  aktivierter Lauf, der scheitert, meldet sich wieder.
- Geklärte Läufe stehen unter „Geklärt (n)“ mit Benutzer, Zeitpunkt und Grund; „Wieder öffnen“
  nimmt die Markierung zurück.
- **Blockierte** Läufe (`1560`, `1562`) lassen sich nicht klären: Sie enden erst in Automic.
- Markieren darf die Rolle „Benutzer“.
- Steht der Alarm gerade, bekommen seine Ziele einen Hinweis „Geklärt: …“ mit Benutzer und
  Grund ([monitoring.md](monitoring.md), „Ich kümmere mich und Hinweise an die Ziele“).

Der Alarm trägt die Annotation `occurred` (Ende des Laufs, sonst seine Aktivierung), aus der die
Spalte „Seit“ der Alarmliste stammt.

**Eigene Laufzeitstatistik:** Je Objekt nimmt das Portal die letzten 30 mit
`1900` beendeten Läufe aus dem gespeicherten Verlauf, mindestens 10, sonst gibt es keine
Statistik. Daraus Median und Quartile; der Quartilsabstand (IQR) misst die Streuung.

- **Länger als sonst:** über Q3 + 3 × IQR, mindestens aber Median + 5 Minuten. Die Regel
  „Schätzung × 3“ von `AutomicJobLaeuftZuLange` bleibt daneben bestehen.
- **Kürzer als sonst:** unter Q1 − 3 × IQR und zugleich unter dem halben Median; nur für Objekte
  mit einem Median ab 2 Minuten. Der geprüfte Lauf zählt nicht zu seiner eigenen Statistik.
- Gilt für die gemeldeten Typen außer `JSCH`; schlafende, blockierte und fehlgeschlagene Läufe
  sind ausgenommen.

**Job löschen:** Ist ein Job in Automic abgeschaltet, meldet das Portal ihn sonst als ausbleibend,
und ein letzter Fehllauf bleibt bis zu 24 Stunden stehen. Auf der Seite „Jobs“, in der Übersicht und
auf der Seite eines Laufs lässt er sich deshalb löschen (Rolle „Benutzer“, mit Rückfrage und
freiwilligem Grund; auf „Jobs“ bis zu 100 auf einmal).

- Gelöscht werden seine gespeicherten Läufe, seine Tageswerte und „geklärt“. Damit enden alle Alarme dieses Jobs. In
  der Alarmliste und auf der Startseite fehlen sie sofort; Prometheus und Alertmanager folgen mit
  der nächsten Auswertung. Wer schon benachrichtigt wurde, bekommt dann noch die Entwarnung.
- Läufe, die bis zum Löschen aktiviert wurden, übergeht der Abruf, auch wenn sie noch laufen. Für
  `AutomicStille` zählt ihre Aktivierung weiter.
- Wird der Job später in Automic wieder aktiviert, erscheint er von selbst wieder, meldet Fehler und
  lernt Takt und Statistik neu.
- In Automic ändert sich nichts. Auch die Freigabeliste unter „Starten“ und die Beschreibung bleiben.
- Meldet ein Skript des Jobs seinen Stand selbst ([monitoring.md](monitoring.md), „Gemeldete
  Prüfungen“), bietet die Rückfrage Prüfungen mit ähnlichem Namen zum Mitlöschen an, sofern der
  Benutzer sie im Monitoring löschen darf. Vorausgewählt ist keine.

**Kein eigenes „Quittieren“:** „Quittieren“ eines Fehllaufs ist „Als geklärt markieren“ (oben); in
Automic selbst wird dabei nichts geändert.

**Üblicher Abstand:** Median der Abstände zwischen den Aktivierungen eines Objekts im
gespeicherten Verlauf. Einen Takt bekommt nur ein Job mit mindestens 5 Läufen, einem Median bis 7
Tage und einer Streuung (Quartilsabstand) bis 100 % des Medians. Läuft der Job gerade, bleibt er
nicht aus. Die Übersicht nennt, wie viele Jobs einen Takt haben.

**Stille:** Eine geplante Wartung von Automic gehört als Wartungsfenster ins Monitoring. Vor dem
Scharfschalten an einigen Tagen Verlauf prüfen, wie ruhig die ruhigste Zeit des Mandanten ist,
und die Grenze danach einstellen (0 schaltet den Alarm ab).

Messwerte (`/api/v1/monitoring/metrics`): `portal_automic_configured`,
`portal_automic_fetch_ok`, `portal_automic_fetch_failures{reason}`,
`portal_automic_last_fetch_timestamp_seconds`, `portal_automic_last_activation_timestamp_seconds`,
`portal_automic_runs_last_day{type,state}`, `portal_automic_runs_last_hour{type,state}`,
`portal_automic_run_failed{name,type,run_id,status,status_text}`,
`portal_automic_run_failed_timestamp_seconds{run_id}` (Unixzeit),
`portal_automic_run_overdue_seconds{name,type,run_id,limit_seconds}`,
`portal_automic_job_absent_seconds{name,type,usual_seconds}`, `portal_automic_jobs_watched`,
`portal_automic_run_unusual_seconds{name,type,run_id,kind,median_seconds,sachgebiet}` (`kind` ist
`lang` oder `kurz`). Die Reihen mit `name` tragen dazu `server` und `server_id`, wenn der Agent zu
einem Server gehört (Abschnitt „Agent und Server“); ohne Zuordnung fehlen beide. Objektnamen stehen
nur in den Reihen betroffener Läufe und Jobs. Das Grafana-Dashboard heißt „Portal: Automic“.

## Verlauf je Job und Ranglisten

Der Objektname in „Jobs“ und in der Übersicht und der Knopf „Verlauf des Jobs“ auf der Seite eines
Laufs öffnen den Verlauf (`/automic/jobs/verlauf?name=…`):

- **Laufzeit der Läufe:** die letzten 100 gelungenen Läufe als Kurve, dazu die übliche Dauer (Median
  der letzten 30, ab 10 Läufen). Gescheiterte Läufe (`1800`, `1850`, `1851`) zählen nirgends zur
  Laufzeit: Sie enden oft früh oder hängen lange.
- **Erfolgsquote:** gelungene Läufe an allen gelungenen und gescheiterten der letzten 30 Tage und
  seit Beginn der Tageswerte. Sie wird abgerundet, 100 % steht nur ohne Fehllauf da. Läufe mit
  einem anderen Endzustand zählen nicht mit.
- **Letzte Fehler:** die letzten zehn, je mit Link auf den Lauf und seine Ausgabe.
- **Verlauf je Tag:** Median der Laufzeit je Tag als Kurve. Jede Kurve hat ihre Werte als Tabelle.

**Tageswerte:** Die Läufe selbst fallen nach der Aufbewahrung weg (`AUTOMIC_KEEP_DAYS`). Für Trends
hält das Portal je Objekt und Tag die Zahl der beendeten, gelungenen und gescheiterten Läufe und den
Median der Laufzeit fest, 180 Tage lang (mindestens so lange wie die Läufe). Der Tag ist der Tag
der Aktivierung in der Zeitzone des Portals. Jeder Abruf rechnet die berührten Tage aus den
gespeicherten Läufen neu; derselbe Lauf in mehreren Abrufen zählt einmal. Erfasst werden die Typen
aus `AUTOMIC_TYPES`. Der erste Abruf füllt die Tageswerte aus den schon gespeicherten Läufen.

**Ranglisten** (höchstens 20 Einträge, nur Jobs mit gespeicherten Läufen):

- **Scheitert am häufigsten:** nach Zahl der Fehlläufe in 7, 30 oder 90 Tagen, bei Gleichstand
  zuerst, wer seltener gelang.
- **Wird langsamer:** Median der Tagesmediane der letzten 14 Tage gegen die 60 Tage davor. Gezeigt
  wird, was mindestens 20 % und mindestens eine Minute länger dauert. Nötig sind 3 Tage mit
  gelungenen Läufen jetzt und 5 davor; ein Job, der nur wöchentlich läuft, erscheint deshalb nicht.
  Zeitpläne (`JSCH`) fehlen.

Beides meldet nichts und löst keinen Alarm aus.

## Starten

- Nur Objekte der Freigabeliste, nur mit der Rolle „Benutzer“ in der Anwendung, nur nach der
  Rückfrage. Gestartet wird sofort und ohne Eingaben; Objekte mit PromptSets gehören nicht auf die
  Liste. Abbrechen und Neustart eines Laufs: siehe unten.
- Auch das Team zählt: Wer auf Teams eingeschränkt ist, sieht und startet nur Objekte, deren Name
  nach `AUTOMIC_TEAM_RULES` zu einem seiner Teams gehört. Ein Objekt ohne passende Regel bleibt ihm
  verborgen. Ein fremdes Objekt behandelt das Portal wie eines, das nicht auf der Liste steht
  (Eintrag „nicht freigegeben“ im Änderungsprotokoll).
- Anfrage: `POST /ae/api/v1/<Mandant>/executions` mit `object_name` und
  `execution_option: execute` (Version 26.1); weicht
  eine andere Version ab, lehnt sie mit HTTP 400 ab und nichts wird ausgeführt.
- Das Ergebnis nennt die `run_id` des neuen Laufs; er erscheint nach dem nächsten Abruf in der
  Liste.
- **Beschreibung**: Admins tragen auf „Starten“ je Objekt einen Text ein, der sagt,
  was das Objekt tut (bis 300 Zeichen, „Speichern“ je Zeile; leer gespeichert entfernt ihn).
  Alle sehen ihn vor dem Objektnamen, in der Rückfrage als Überschrift und in der Meldung nach
  dem Start als „Beschreibung (OBJEKT)“. Jede Änderung steht im Änderungsprotokoll. Die
  Beschreibung gehört zum Objektnamen: Fällt ein Objekt aus der Freigabeliste, bleibt sie
  gespeichert und erscheint wieder, wenn es zurückkommt.

## Abbrechen und Neustart

- Auf der Seite eines Laufs: ein laufender Lauf (ohne Ende) bietet „Abbrechen …“, ein beendeter
  „Neu starten …“. Beides nur mit der Rolle „Benutzer“, nur nach einer Rückfrage und für jeden
  Lauf, den das Portal gelesen hat, nicht nur für Objekte der Freigabeliste.
- Anfrage: `POST /ae/api/v1/<Mandant>/executions/<run_id>/status`, Rumpf
  `{"action": "cancel", "cancel": {"recursive": true}}` (Kindaufgaben werden mit abgebrochen) bzw.
  `{"action": "restart"}`. Beim Neustart nennt Automic die `run_id` des neuen Laufs; die Meldung
  zeigt sie, er erscheint nach dem nächsten Abruf in der Liste.
- Quelle: OpenAPI-Referenz 24.4, Schema `InChangeExecutionStatusBody` (`action` mit den Werten
  `restart` und `cancel`). Die Beispiele derselben Seite schreiben `"CANCEL"`/`"RESTART"` groß;
  das Portal folgt dem Schema. Lehnt der Server ab, zeigt die
  Rückfrage den Fehler und das Änderungsprotokoll „fehlgeschlagen“.

## Einstellungen

Unter Verwaltung → Anbindungen, Abschnitt „Verbindung zu Automic“:

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Adresse der REST API (`AUTOMIC_URL`) | leer | mit `https://` bis einschließlich `/ae/api/v1`; leer = kein Abruf |
| Mandant (`AUTOMIC_CLIENT`) | 0 | Nummer des Mandanten |
| Token (`AUTOMIC_TOKEN`) | leer | Token eines Automic-Benutzers dieses Mandanten, als `Authorization: Bearer`; verschlüsselt gespeichert. Muss neu eingegeben werden, wenn sich die Adresse ändert |
| Zertifikat von Automic prüfen (`AUTOMIC_VERIFY_TLS`) | an | |
| Zeitgrenze einer Anfrage (`AUTOMIC_TIMEOUT_SECONDS`) | 60 | Sekunden |
| Adresse der AWI (`AUTOMIC_AWI_URL`) | leer | gesetzt: Knopf „AWI öffnen“ |

Unter Verwaltung → Automic:

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Abruf alle (`AUTOMIC_INTERVAL_MINUTES`) | 5 | Minuten; 0 = nur „Jetzt abrufen“ |
| Läufe aufbewahren (`AUTOMIC_KEEP_DAYS`) | 30 | Tage; zugleich Verlauf für den Takt |
| Angezeigte und gemeldete Typen (`AUTOMIC_TYPES`) | JOBS, JOBP, JSCH | einer je Zeile |
| Fehler bleiben gemeldet (`AUTOMIC_FAILED_HOURS`) | 24 | Stunden |
| Läuft zu lange: Schätzung mal (`AUTOMIC_OVERDUE_FACTOR`) | 3 | |
| Läuft zu lange: mindestens (`AUTOMIC_OVERDUE_MIN_MINUTES`) | 15 | Minuten |
| Läuft zu lange ohne Schätzung (`AUTOMIC_OVERDUE_HOURS`) | 4 | Stunden |
| Stille im Mandanten (`AUTOMIC_SILENCE_MINUTES`) | 30 | Minuten; 0 = kein Alarm |
| Job bleibt aus: üblicher Abstand mal (`AUTOMIC_ABSENT_FACTOR`) | 2 | |
| Job bleibt aus: plus (`AUTOMIC_ABSENT_GRACE_MINUTES`) | 15 | Minuten |
| Job bleibt aus: ab so vielen Läufen (`AUTOMIC_ABSENT_MIN_RUNS`) | 5 | |
| Job bleibt aus: üblicher Abstand höchstens (`AUTOMIC_ABSENT_MAX_DAYS`) | 7 | Tage |
| Job bleibt aus: Streuung höchstens (`AUTOMIC_ABSENT_MAX_SPREAD`) | 100 | Prozent des Medians |
| Startbare Objekte (`AUTOMIC_STARTABLE`) | leer | ein Objektname je Zeile |
| Team nach Objektname (`AUTOMIC_TEAM_RULES`) | leer | eine Regel „Muster = Team“ je Zeile, siehe unten |
| Teile vor dem Servernamen (`AUTOMIC_AGENT_PARTS`) | 0 | 0 bis 9; 0 = der ganze Name des Agenten ist der Servername, siehe „Agent und Server“ |
| Trennzeichen im Namen des Agenten (`AUTOMIC_AGENT_SEPARATOR`) | `_` | 1 bis 5 Zeichen ohne Leerzeichen; zählt ab einem Teil vor dem Servernamen |

## Team

Läufe haben kein eigenes Team; es ergibt sich aus dem Objektnamen über die Regeln
`AUTOMIC_TEAM_RULES`, eine je Zeile, etwa `JOBS.FI.* = Finanzen`. `*` steht für beliebigen Text,
Groß- und Kleinschreibung zählen nicht, die erste passende Regel gilt. Mit Regeln zeigen Übersicht
und Läufe das Team unter dem Objektnamen, ohne passende Regel „Team fehlt“. Die
Alarme zu Fehlern, Hängern und ausbleibenden Jobs tragen das Label `sachgebiet`, wenn eine Regel
passt. Eine geänderte Regel wirkt sofort, auch für ältere Läufe. Das Team bestimmt, wer
die Läufe sieht und wer ein Objekt startet, wenn Benutzer auf Teams eingeschränkt sind.

## Agent und Server

Im Namen eines Agenten steht der Server, auf dem er läuft. Darüber ordnet das Portal einen
Lauf dem Server aus Server / Systeme zu ([systeme.md](systeme.md)). Wo der Servername im Namen
des Agenten steht, ist eine Einstellung (Verwaltung → Automic, Abschnitt „Agent
und Server“): Der Name des Agenten wird am **Trennzeichen** geteilt, und so viele **Teile vor
dem Servernamen** gehören nicht dazu.

| Trennzeichen | Teile vor dem Servernamen | Agent | Servername |
|---|---|---|---|
| (gleichgültig) | 0 (Vorgabe) | `APP01.EXAMPLE.COM` | `app01.example.com` |
| `_` | 2 | `AGENT_X_APP01.EXAMPLE.COM` | `app01.example.com` |
| `-` | 1 | `AG-APP01.EXAMPLE.COM` | `app01.example.com` |

- **Vorgabe:** 0 Teile, der ganze Name des Agenten ist der Servername. Das Trennzeichen zählt
  erst ab einem Teil.
- **Bestand:** Installationen, die Automic schon vor dieser Einstellung nutzten, haben „Trennzeichen
  `_`, 2 Teile“ eingetragen (Migration 137, Eintrag „Einstellung übernehmen“ im Änderungsprotokoll).
  Eine neue Installation beginnt mit der Vorgabe. Ein geleertes Feld heißt Vorgabe, auch im Bestand.
- **Vergleich:** der Servername aus dem Agenten, ohne Rücksicht auf Groß- und
  Kleinschreibung, gegen den Namen des Servers und gegen den vollen Namen, den der Server
  selbst meldet. Weitere Trennzeichen nach den Teilen davor gehören zum Namen des Servers. Nur
  der volle Name zählt, kein Kurzname.
- **Keine Zuordnung**, wenn der Agent weniger Trennzeichen hat als Teile eingestellt sind, kein
  Server so heißt oder mehr als einer passt. Der Lauf hat dann keinen Link auf einen Server und
  keine Labels dazu.
- **Geänderte Einstellung:** Sie wirkt sofort und für alle Läufe, auch ältere; am Lauf selbst
  ist nichts gespeichert. Offene Alarme, deren Zuordnung sich dadurch ändert, enden einmal und
  beginnen mit den neuen Labels neu (siehe unten).
- **Anzeige:** In der Übersicht („Fehlgeschlagen“, „Läuft zu lange“), in der Liste „Läufe“ und
  auf der Seite des Laufs ist der Agent ein Link auf die Seite des Servers; darunter stehen
  verantwortliche Person und Vertretung, sonst „keine verantwortliche Person“. Wer die
  Anwendung Server / Systeme nicht öffnen darf oder auf Teams eingeschränkt ist und den
  Server deshalb nicht sieht, bekommt den Agenten als Text ohne Person.
- **Alarme:** Die Reihen zugeordneter Läufe tragen die Labels `server` (Name) und `server_id`
  (Nummer des Systems), damit auch `AutomicJobFehler`, `AutomicJobLaeuftZuLange`,
  `AutomicJobLaeuftLaengerAlsSonst`, `AutomicJobKuerzerAlsSonst` und `AutomicJobBleibtAus`. Über
  `server_id` gehören sie zum Server: Sie stehen im Baustein „Alarme meiner Server“ der
  Startseite und gehen an das Standardziel von Person und Vertretung
  ([benachrichtigungen.md](benachrichtigungen.md), „Alarme meiner Server“). `AutomicJobBleibtAus`
  betrifft einen Job, keinen Lauf; es zählt der Agent des zuletzt aktivierten Laufs.
- Das Label `sachgebiet` kommt weiter aus dem Objektnamen (Abschnitt „Team“), nicht vom
  Server. Abonnements, Stummschaltungen und „Als geklärt markieren“ greifen wie bisher: Sie
  hängen an `name` bzw. an den Labels, die schon da waren.
- Ohne die Anwendung Server / Systeme gibt es keine Zuordnung.

Was dabei zu beachten ist:

- Das Label steht an der Reihe, nicht in der Regel. Wird ein Server angelegt, umbenannt oder
  gelöscht, während ein Alarm seines Agenten offen ist, endet der Alarm deshalb einmal und beginnt
  mit den neuen Labels neu (eine weitere Meldung). Dasselbe geschieht, wenn Trennzeichen oder Teile
  vor dem Servernamen geändert werden.
- Person und Vertretung bekommen die Alarme ihres Servers, auch wenn sie die Anwendung Automic
  nicht öffnen dürfen oder das Team des Objekts nicht ihres ist. Die Meldung nennt
  Objektname, Typ, Status und Nummer des Laufs.
- Der Baustein der Startseite zeigt einem auf Teams Eingeschränkten nur Alarme mit dem
  Label eines eigenen Teams. Für Automic ist das das Team des Objekts: Ohne
  passende Regel in `AUTOMIC_TEAM_RULES` sieht er den Alarm dort nicht, bekommt ihn aber an
  sein Standardziel.

## Rollen

| Rolle in der Anwendung | Darf |
|---|---|
| Nur-Lesen | alle Seiten ansehen, auch die Ausgabe eines Laufs |
| Benutzer | zusätzlich freigegebene Objekte starten, Läufe abbrechen und neu starten, Fehlläufe klären, Jobs löschen, „Jetzt abrufen“, „Verbindung prüfen“ |
| Admin | Anbindung und Freigabeliste in der Verwaltung |

## Änderungsprotokoll

| Aktion | Ziel | Ergebnis |
|---|---|---|
| Automic-Objekt starten | Objektname, bei Erfolg mit der `run_id` | gestartet, fehlgeschlagen, nicht freigegeben |
| Automic-Lauf abbrechen | Objektname und Lauf | abgebrochen, fehlgeschlagen, nicht erlaubt |
| Automic-Lauf neu starten | Objektname und Lauf, bei Erfolg mit dem neuen Lauf | neu gestartet, fehlgeschlagen, nicht erlaubt |
| Läufe aus Automic abrufen | Automic | gestartet, läuft schon |
| Automic-Fehllauf als geklärt markieren | Objektname und „bis“-Zeitpunkt (UTC) | geklärt |
| Automic-Fehllauf wieder öffnen | Objektname | geöffnet |
| Automic-Job löschen | Objektname, Zahl der Läufe und Grund | gelöscht |
| Verbindung zu Automic prüfen | Automic | ok, fehlgeschlagen |

## API

Keine eigenen Endpunkte. Die Messwerte stehen unter `/api/v1/monitoring/metrics`.

## Bekannte Grenzen

Die Tests laufen gegen eine nachgebaute AE REST API (Aufbau der Antworten nach Referenz 24.4 bzw.
Doku 26.1). Von Version und Konfiguration des Automation-Systems hängen diese Punkte ab:

- **Agent und Server:** Dass der Name eines Agenten den vollen Servernamen enthält,
  hängt von der Namensgebung ab. Die Einstellung deckt Namen ab, in denen der
  Servername am Ende steht, mit einer festen Zahl von Teilen davor. Was dahinter noch folgt,
  ein Kurzname ohne Domäne oder ein von Agent zu Agent wechselnder Aufbau bleibt ohne
  Zuordnung; geraten wird nicht.
- **Statuscodes:** Die Codes für Fehler (`1800`, `1850`, `1851`) und Blockade (`1560`, `1562`)
  stammen aus der Doku der Version 26.1.
- **Start:** Die Feldnamen der Anfrage (`object_name`, `execution_option`) entsprechen Version 26.1.
- **Ausgabe eines Laufs:** nach der Referenz 24.4 gebaut, die für beide Adressen eine
  nackte Liste nennt. Das Portal liest auch ein Objekt mit der Liste unter `data` und
  eine einzelne Seite als Objekt; bei jedem anderen Aufbau nennt die Meldung die Feldnamen der
  Antwort (nie deren Inhalt), damit sich der Aufbau nachtragen lässt. Aus der Referenz stammen die
  beiden Adressen, die Felder `type`, `is_db`, `page` und `content` sowie `max_results` und
  `start_at` („Seiten mit Nummer > start_at“, Vorgabe 1; das Portal fragt deshalb mit
  `start_at=0`). Ob eine Version `start_at=0` annimmt, wie groß eine Seite ist und welches Recht
  der Automic-Benutzer zum Lesen der Reports braucht, ist offen; ein fehlendes Recht zeigt sich
  als „Anmeldung abgelehnt (HTTP 403)“ auf der Seite des Laufs.
- Die Ausgabe eines Jobs kann Vertrauliches enthalten (Pfade, Kontonamen, im schlechten Fall
  Kennwörter aus einem Skript). Sie sieht jeder, der die Anwendung öffnen darf, auch mit der
  Rolle „Nur-Lesen“. Wer das nicht will, gibt dem Automic-Benutzer des Portals kein Recht auf
  Reports.
- **Abbrechen und Neustart:** gebaut nach der Referenz 24.4; Schreibweise des Werts von `action`
  siehe oben. Neu gestartet wird ohne `RestartOptions` (Wiederanlaufpunkt, Queue), also mit den
  Vorgaben von Automic. Welches Recht der Automic-Benutzer dafür braucht, ist nicht ermittelt.
- Die eigene Laufzeitstatistik kennt nur Läufe, die das Portal gespeichert hat; nach der
  Einrichtung dauert es mindestens 10 gelungene Läufe je Objekt, bis sie greift.
- Welches Recht der Automic-Benutzer für den Start braucht, ist nicht einzeln ermittelt; ein
  fehlendes Recht zeigt sich als „Anmeldung abgelehnt (HTTP 403)“.
- Von Hand gestartete Läufe zählen beim gelernten Takt mit; ob `start_type` sie erkennbar macht,
  ist nicht geprüft.
- Einen Zeitplan, der einen Job gar nicht mehr anstößt, erkennt das Portal nur, wenn der Job
  vorher regelmäßig lief (Takt) oder der ganze Mandant still ist.
- Der Knopf „AWI öffnen“ führt zur Startseite der AWI, nicht zu einem einzelnen Lauf.
- **Keine Treffer in der [Suche](suche.md) und kein `#`-Verweis.** Ein Lauf hat eine Nummer
  und eine Seite, wird aber nach der Aufbewahrung gelöscht (`AUTOMIC_KEEP_DAYS`); ein Verweis
  darauf liefe ins Leere. Ein Objekt gibt es im Portal nur als Name an seinen Läufen, an der
  Beschreibung unter „Starten“ und an „geklärt“: keine Zeile mit eigener Nummer. Seine Seite
  „Verlauf“ findet der Name, sie endet mit den Läufen und Tageswerten. Ein Verweis auf ein Objekt bräuchte eine eigene Tabelle der Objekte.
