# Lizenzen und Zugänge

Die Anwendung führt Lizenzen (Anzahl gekauft und genutzt, Ablauf) und Zugänge
(Token, API-Schlüssel, Dienstkonten mit Ablauf) mit den Servern, auf denen sie gebraucht werden,
und meldet über das Monitoring, was abläuft oder aufgebraucht ist. Dienstkonten aus dem AD und
das PAT der Azure-DevOps-Anbindung kommen automatisch. Gespeichert werden nur Angaben, **nie der
Wert eines Tokens oder Passworts**.

## Seiten

| Seite | Inhalt |
|---|---|
| Übersicht (`/licenses/`) | Zahlen (Lizenzen, Zugänge, Warnung, kritisch, abgelaufen, überbucht), was abläuft, Auslastung |
| Lizenzen (`/licenses/licenses`) | Liste nach Ablauf, Filter nach Stufe und Text, CSV-Export, anlegen und bearbeiten |
| Pools (`/licenses/pools`) | Lizenzpools: gekauft, genutzt, Stufe, Lizenzen; CSV-Export, anlegen und bearbeiten; Seite des Pools mit Aufschlüsselung und Verlauf |
| Zugänge (`/licenses/credentials`) | Liste nach Ablauf, Filter nach Stufe, Herkunft und Text, „Deaktivierte ausblenden“, CSV-Export, anlegen und bearbeiten |
| Konten ohne Zugang (`/licenses/konten`) | Konten in Windows-Diensten und geplanten Aufgaben, die in keinem Zugang stehen; Filter, CSV-Export |
| Abrufe (`/licenses/fetches`) | Stand der Quellen, letzte Abrufe, „Jetzt abrufen“ |

Auf der Seite eines Servers in „Server / Systeme“ stehen seine Lizenzen und Zugänge, wenn man
diese Anwendung sieht: als Verweise in der Übersicht und als Tabellen im Reiter „Lizenzen“
([systeme.md](systeme.md), „Reiter anderer Anwendungen“). Wird ein Server gelöscht,
verschwindet er aus Lizenzen und Zugängen.

Das Laufzeitende einer Lizenz und der Ablauf eines Zugangs stehen auch im Kalender des
Portals (`/calendar`, Symbol in der Leiste oben) und in dessen Abo: [kalender.md](kalender.md).

## Lizenzen und Zugänge

**Lizenz:** Produkt, Hersteller, Art (Abo, Kauf mit Wartung, sonstige), Anzahl gekauft und
genutzt, Beginn, Ablauf bzw. Ende der Wartung, Lizenznummer, Mandant, Vertragsnummer,
Kündigungsfrist, Zuständig, Team, Server/Systeme, eigene Fristen, Bemerkung. Im Formular stehen
Lizenznummer, Vertragsnummer, Kündigungsfrist, Mandant, Lizenzpool und eigene Fristen unter „Weitere
Angaben“, beim Zugang Server/Systeme und eigene Fristen; der Bereich ist offen, sobald dort ein Wert
steht.

**Zugang:** Name, Art (Token, API-Schlüssel, Dienstkonto, Passwort mit Ablauf), System bzw.
Dienst, Besitzer, Team, Ablauf, Server/Systeme, eigene Fristen, Bemerkung; dazu Herkunft (von Hand, AD,
Azure DevOps), zuletzt gesehen und ein Hinweis der Quelle.

**Aufgabe vor dem Ablauf:** Für eine Lizenz oder einen Zugang mit Ablauf legt die Anwendung
Aufgaben von selbst eine Aufgabe an, zugewiesen an „Zuständig“ bzw. „Besitzer“. Bei einer
Lizenz mit Kündigungsfrist ist sie am Kündigungstermin fällig, wenn die Frist genau eine Dauer
nennt („3 Monate zum Laufzeitende“). Nach der Verlängerung oder dem Löschen erledigt sie sich
selbst. Vorlauf und Schalter stehen unter Verwaltung → Aufgaben; in der Vorgabe sind beide
Schalter aus: [aufgaben.md](aufgaben.md), „Aufgaben aus Abläufen“.

Server wählt man aus dem Inventar („Server / Systeme“), mehrere mit Komma. Einen Namen, den es
dort nicht gibt, nimmt das Formular nicht an.

**Team** (Pflicht im Formular): an Lizenzen, Pools und Zugängen, mit Vorschlägen aus der
gemeinsamen Vorschlagsliste „Team“ ([vorschlagslisten.md](vorschlagslisten.md)); wer dort
einen Wert umbenennt, ändert ihn auch hier. Die Listen Lizenzen und Zugänge filtern danach, die
Suche findet es, der CSV-Export hat am Ende die Spalte „Sachgebiet“. Alarme zu einem Eintrag
tragen es als Label `sachgebiet` (für persönliche Abonnements). Es bestimmt außerdem, wer den
Eintrag sieht, wenn Benutzer auf Teams eingeschränkt sind. Eine Lizenz in
einem Pool hat dasselbe Team wie der Pool; der Pool nimmt keine Lizenz mit einem anderen
Team auf. Ein älterer Eintrag ohne Team bleibt, bis ihn jemand bearbeitet; eine Lizenz
ohne Team darf im Pool bleiben. Die Meldung über die API (`/api/v1/licenses/report`) kann ein Team
mitbringen (`team`); es gilt nur, solange die Lizenz noch keins hat.

**Mandant**: an Lizenzen, mehrere mit Komma, mit Vorschlägen aus der gemeinsamen
Vorschlagsliste „Mandant“ wie an Zertifikaten und Servern; Umbenennen dort ändert ihn auch hier.
Die Liste zeigt ihn als Spalte, die Suche findet ihn und die Lizenznummer, der CSV-Export hat am
Ende die Spalten „Mandant“ und „Lizenznummer“.

**Nutzung im Verlauf**: Jede Änderung von „Anzahl gekauft“ oder „Anzahl genutzt“
legt einen Punkt an, ebenso die Anlage einer Lizenz. Die Seite der Lizenz zeigt den Verlauf als
Stufenlinie (genutzt, gekauft gestrichelt) und als Tabelle, neueste zuerst. Grafana zeigt den
Verlauf der letzten 40 Tage (Panel „Nutzung im Verlauf“); der vollständige steht im Portal.

**Gemeldete Lizenzen**: Kennt ein Programm seine Zahlen selbst (etwa im Protokoll
eines Laufs), meldet ein Skript sie per API (`POST /api/v1/licenses/report`, siehe „API“). Je
Herkunft (`source`) und Schlüssel (`key`) entsteht mit der ersten Meldung eine Lizenz; Produkt
ist das gemeldete Produkt, sonst der gemeldete Name, Art „sonstige“. Danach ändert eine Meldung
„Anzahl gekauft“ und „Anzahl genutzt“ (fehlt eine Zahl, bleibt die alte) und legt wie das
Formular einen Punkt im Verlauf an, wenn sich eine Zahl ändert. Im Formular sind die beiden
Zahlen gesperrt. Die Meldung kann außerdem Produkt, Hersteller, Lizenznummer und
Ablauf liefern: Jede Meldung setzt sie, im Formular sind sie dann ebenfalls gesperrt (liefert
eine spätere Meldung ein Feld nicht mehr, bleibt der Wert und das Feld ist wieder frei). Mandant
und Team setzt die Meldung nur, solange sie leer sind; danach pflegt man sie im Portal.
Den Mandanten ordnet das Portal der Vorschlagsliste „Mandant“ zu: Ein gleicher Eintrag gewinnt,
sonst der eine Eintrag, der den gemeldeten Wert als eigenes Wort enthält („Nord“ →
„12 Nord“; Wörter trennen Leerzeichen, Komma, Klammern und Ähnliches, nicht der Bindestrich; bei
„Nord-12“ oder „12-Nord“, also Wort mit angehängter Nummer, zählt beides auch einzeln). Trifft er
keinen oder mehrere, bleibt der Mandant leer und wird von Hand nachgetragen. Zuständig, Server und
Fristen pflegt man wie bei jeder Lizenz. Kommt länger als „Gemeldete Lizenz veraltet nach“ (Vorgabe
1440 Minuten) keine Meldung, steht die Lizenz als „Meldung veraltet“ in der Übersicht und es gibt
den Alarm `LizenzMeldungVeraltet`. Ob der Lauf des Skripts selbst geklappt hat (Exit-Code, fehlendes
Protokoll), gehört nicht an die Lizenz: Das meldet das Skript als gemeldete Prüfung an die Anwendung
Monitoring ([monitoring.md](monitoring.md), „Gemeldete Prüfungen“). Löschen geht; meldet das Skript
die Lizenz weiter, entsteht sie neu. Beispielskript:
[`deploy/skripte/lizenzen-melden.ps1`](../deploy/skripte/lizenzen-melden.ps1).

**Weitere Kennzahlen**: Kennt das Programm neben „gekauft“ und „genutzt“ noch
andere Zahlen (etwa wie viele Datensätze einer Art ein Lauf gelesen hat), schickt die Meldung sie
je Lizenz unter `figures` mit. Die Seite der Lizenz zeigt sie im Abschnitt „Weitere Kennzahlen“:
je Kennzahl den aktuellen Wert und seit wann er gilt, darunter den Verlauf, sobald sich ein Wert
geändert hat (ein Punkt je Änderung, höchstens die letzten 200). Die Liste „Lizenzen“ zeigt die
aktuellen Werte klein unter dem Produktnamen (`Konten 31`), ohne Verlauf. Die Kennzahlen sind
nur zum Ansehen: Sie zählen nicht zur Auslastung, nicht im Pool, stehen nicht in der Übersicht, im
CSV-Export und in den Messwerten und lösen keinen Alarm aus. Nennt eine spätere Meldung eine Kennzahl nicht mehr,
bleibt ihr letzter Wert stehen; weg ist sie erst mit der Lizenz. „Verlauf der Nutzung
aufbewahren“ gilt auch für diesen Verlauf.

**Lizenzpools**: Teilen sich mehrere Lizenzen einen gekauften Bestand (etwa je
Mandant gemeldete Lizenzen eines Produkts mit gemeinsamem Kontingent), fasst ein Pool sie
zusammen. Man legt ihn unter „Pools“ an (Name, Zuständig, Team, Bemerkung, optional eine eigene
Warnschwelle in Prozent) und kreuzt die Lizenzen an; im Lizenzformular wählt das Feld
„Lizenzpool“ ihn ebenso. Eine Lizenz gehört höchstens einem Pool; wer sie in einem anderen
ankreuzt, nimmt sie aus dem alten heraus. Gemeldete Lizenzen können Mitglied sein, die Meldung
ändert daran nichts.

- **Gekauft** des Pools ist der gemeinsame Wert der Lizenzen; Lizenzen ohne Wert zählen nicht.
  *Annahme:* Nennen sie verschiedene Werte, rechnet der Pool mit dem **höchsten**, steht
  mindestens auf Warnung, zeigt die abweichenden Lizenzen und meldet `LizenzpoolUneinheitlich`.
- **Genutzt** ist die Summe; Lizenzen ohne Wert zählen 0 (die Seite des Pools nennt sie).
- Warnschwelle (Vorgabe `LICENSES_USAGE_WARN_PERCENT`) und Überbuchung gelten für den Pool. Die
  Lizenzen darin melden keine eigene Auslastung mehr (die Liste zeigt ihre Prozentzahl weiter),
  ihr Ablauf meldet weiter.
- Der **Verlauf** des Pools wird aus dem seiner heutigen Lizenzen berechnet: an jeder Änderung
  einer Lizenz gekauft = höchster, genutzt = Summe der letzten Stände. Wer früher im Pool war,
  zählt nicht.
- Pool löschen: Die Lizenzen bleiben, ohne Pool, und melden ihre Auslastung wieder selbst.
- Die Bestätigung beim Löschen einer Lizenz, eines Pools und eines Zugangs nennt die Dokumente und
  Notizen, die darauf verweisen; danach bekommen die Zuständigen eine Aufgabe
  ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)).

### Wo läuft dieses Konto?

Die Seite eines Zugangs der Art „Dienstkonto“ oder „Passwort mit Ablauf“ zeigt die Windows-Dienste und
geplanten Aufgaben, die laut Inventar ([systeme.md](systeme.md)) unter diesem Konto laufen: Server, Name,
Stand und Zeitpunkt der Meldung. So ist vor einem neuen Kennwort zu sehen, wo es einzutragen ist.
Voraussetzung ist, dass der **Name des Zugangs der Kontoname** ist, am besten mit Domäne; bei
Konten aus dem AD zählt das Konto dort. Einzutragen ist nichts weiter.

- **Schreibweisen:** `BEISPIEL\svc`, `svc@beispiel.example.org` und Groß- oder Kleinschreibung
  sind dasselbe Konto. Kurzer und voller Name einer Domäne passen zusammen, wenn der kurze der
  erste Teil des vollen ist. Passt nur der Name, etwa weil eine Seite keine Domäne nennt, steht
  „Domäne unsicher“ dabei.
- **Lokale Konten** (`.\svc`, `SERVER\svc`) gelten je Server. Trägt der Zugang Server, zählen nur
  Dienste dort.
- **Eingebaute Konten** (LocalSystem, NT AUTHORITY, NT SERVICE, IIS APPPOOL und die deutschen Namen)
  zählen nicht.

„Konten ohne Zugang“ nennt die übrigen Konten mit ihren Diensten und Aufgaben; „Zugang anlegen“
öffnet das Formular mit Name, Art und bei lokalen Konten dem Server. Passt ein Zugang nur
unsicher, steht er unter „Vielleicht“.

Beides sieht nur, wer auch „Server / Systeme“ öffnen darf, und nur für Server der eigenen Teams.
Zugänge anderer Teams zählen beim Abgleich mit, werden aber nicht genannt: Ein Konto, das nur
dort steht, erscheint nicht in „Konten ohne Zugang“.

**Was nicht zu sehen ist:** Geplante Aufgaben liest die Abfrage nur mit Administratorrechten; die
Seite nennt die Server, auf denen sie fehlen. Kennwörter in Skripten und Konfigurationsdateien
sieht das Portal nicht. Eine leere Liste beweist also nicht, dass ein Konto ungenutzt ist.

### Auswahl bearbeiten

Wer schreiben darf, sieht in den Listen Lizenzen, Lizenzpools und Zugänge vor jeder Zeile einen
Haken und, sobald mindestens einer gesetzt ist (ohne JavaScript immer), über der
Tabelle die Leiste **Auswahl bearbeiten**. So lässt sich nach dem Filtern ein
Feld für viele Einträge auf einmal setzen:

1. Zeilen ankreuzen; der Haken im Tabellenkopf wählt alle angezeigten. Die Listen zeigen immer
   alle Treffer des Filters. Statt der Haken nimmt **„alle … Treffer des Filters“** den Filter
   selbst mit; das passt auch für sehr viele Einträge.
2. Feld und neuen Wert wählen, bei Feldern mit mehreren Werten (Mandant) auch die Änderung:
   **hinzufügen** (Vorgabe), **ersetzen durch** oder **entfernen**.
3. **Vorschau**: wie viele sich ändern, wie viele gleich bleiben und welche übersprungen werden,
   je Eintrag bisher → neu. Erst **Bestätigen** schreibt, und nur die Änderung, die in der Vorschau
   stand. Ein Eintrag im Änderungsprotokoll je Sammeländerung.

| Liste | Felder |
|---|---|
| Lizenzen | Team, Mandant, Zuständig, Pool (Name; leer nimmt aus dem Pool) |
| Lizenzpools | Team, Zuständig |
| Zugänge | Team, Besitzer |

- Das **Team** ist Pflicht und lässt sich nicht leeren; wer auf Teams eingeschränkt
  ist, setzt nur eigene und sieht (und wählt) nur Einträge eigener Teams.
- **Übersprungen** werden Lizenzen in einem Pool mit anderem Team, Lizenzen, deren
  Team nicht zum gewählten Pool passt, und Pools mit Lizenzen eines anderen Teams.
  Ein Pool gibt ein neues Team an seine Lizenzen ohne Team weiter.
- Gemeldete Lizenzen und Zugänge aus dem AD oder Azure DevOps lassen sich hier wie im Formular
  ändern: Team, Mandant, Zuständig, Pool und Besitzer liefert keine Quelle (eine Meldung
  setzt Mandant und Team nur, solange sie leer sind).

## Automatische Quellen

Abruf alle 6 Stunden (`LICENSES_FETCH_HOURS`) und mit „Jetzt abrufen“. Quellen: Dienstkonten und
die Konten der Anbindungen aus dem AD und das PAT der Azure-DevOps-Anbindung. Scheitert eine Quelle,
bleibt ihr Stand; nach drei gescheiterten Abrufen in Folge meldet das Monitoring.

**Dienstkonten im AD** (mit dem AD-Zugang unter Anbindungen). Ausgewählt wird ohne Kommas, weil
das Portal Listen mit Komma speichert:

| Auswahl | Schreibweise | Bedeutung |
|---|---|---|
| OU | `firma.example/Dienste/Konten` | alle Benutzerkonten und gMSA darunter |
| Gruppe | `firma.example\G-Dienstkonten` | Mitglieder, auch über verschachtelte Gruppen |
| Muster | `firma.example\svc_*` | Anmeldename mit `*` |

Ein Konto zählt, wenn es auf eine OU, eine Gruppe oder ein Muster passt. Ablauf ist, was zuerst
abläuft: das Konto (`accountExpires`) oder das Kennwort (`msDS-UserPasswordExpiryTimeComputed`).
„Kennwort läuft nie ab“, Smartcard-Pflicht und gMSA (Windows wechselt das Kennwort selbst) zählen
nur mit dem Kontoablauf. Deaktivierte Konten stehen in der Liste, melden aber nichts. Ein Konto,
das die Quelle nicht mehr liefert, bleibt als „nicht mehr gefunden“ stehen. Was man von Hand
ergänzt (Besitzer, Server, Fristen, Bemerkung), überschreibt der nächste Abruf nicht.

**Konten der Anbindungen im AD** („Komplett AD“, `LICENSES_AD_CONNECTIONS`, Vorgabe an): die
Konten von AD-Zugang (`AD_BIND_USER`), Windows-Servern (`INVENTORY_USER`), Software-Freigaben
(`SOFTWARE_SHARE_USER`) und Mailserver (`SMTP_USERNAME`), mit denselben Attributen und
Rückfallstufen wie die Dienstkonten. Gesucht wird nach `name@domäne` (UPN, in dieser Domäne
zuerst), `DOMÄNE\name` und `name` (Anmeldename) in den bekannten Domänen: denen der Auswahl oben
und der des AD-Zugangs. Nicht gefunden oder mehrdeutig ist kein Fehler, sondern ein Hinweis unter
Abrufe. Ein Konto, das auch Dienstkonto ist, steht einmal da; System bzw. Dienst nennt die
Anbindung. Passwörter liest das Portal dafür nie.

**Sperre der AD-Konten**: Ein eigener kurzer Prüflauf, Vorgabe alle 5 Minuten
(`LICENSES_LOCKOUT_MINUTES`, 0 = aus), liest für alle schon bekannten AD-Konten (Dienstkonten und
Konten der Anbindungen; nicht deaktivierte, nicht verschwundene), ob sie nach zu vielen falschen
Kennwörtern gesperrt sind. Je Domäne eine Suche für bis zu 50 Konten. Gesperrt heißt Alarm
`ZugangGesperrt` (kritisch) und „gesperrt seit …“ am Zugang; mit dem Entsperren im AD verschwindet
beides beim nächsten Lauf. Quellen (Microsoft-Doku):

- [`msDS-User-Account-Control-Computed`](https://learn.microsoft.com/en-us/windows/win32/adschema/a-msds-user-account-control-computed):
  „much like userAccountControl, but the attribute's value can contain additional bits that are
  not persisted“; Bit `0x0010` = `UF_LOCKOUT`.
- [`lockoutTime`](https://learn.microsoft.com/en-us/windows/win32/adschema/a-lockouttime):
  „A value of zero means that the account is not currently locked out.“ Der Wert bleibt bis zur
  nächsten erfolgreichen Anmeldung stehen, auch nach Ablauf der Sperre; gesperrt ist das Konto,
  solange `lockoutTime` plus Sperrdauer in der Zukunft liegt. Daraus kommt „gesperrt seit“.
- [`badPwdCount`](https://learn.microsoft.com/en-us/windows/win32/adschema/a-badpwdcount) zählt je
  Domänencontroller und wird nicht repliziert; das Portal nutzt es nicht.

Stufen wie beim Kennwortablauf: das berechnete Attribut aus der Suche; fehlt es, je Konto
nachlesen (zählt gegen `LICENSES_AD_BASE_READS`); sonst `lockoutTime` plus `lockoutDuration` der
Domäne. Unter Abrufe steht der Prüflauf als „AD-Sperre“, aber nur, wenn er scheitert, und die erste
gelungene Prüfung danach; die Seite „Abrufe“ nennt oben den letzten Lauf.

**PAT der Azure-DevOps-Anbindung:**

- **Azure DevOps Server (on-premises)**: Das Portal ruft
  keine Schnittstelle auf. Es gilt „PAT läuft ab am“ (`LICENSES_AZDO_PAT_EXPIRES`); der Eintrag
  erscheint als Zugang mit Herkunft „Azure DevOps“ und meldet wie jeder andere. Nach dem Erneuern
  des PAT das Datum mitändern.
- **Azure DevOps Services** (`dev.azure.com`, `*.visualstudio.com`): Das Portal fragt die
  PAT-Lifecycle-API mit dem PAT der Anbindung. Lehnt sie ab (401/403) oder nennt sie mehr als ein
  aktives Token, gilt das Datum von Hand; geraten wird nicht.
- Die Abschaltung globaler PATs, die Microsoft angekündigt hat, betrifft nur den Cloud-Dienst.
- **Im Eintrag pflegbar:** Das Feld „Ablauf“ des Eintrags „PAT der Azure-DevOps-Anbindung“ ist für
  alle mit der Rolle „Benutzer“ bearbeitbar, solange die API nicht gefragt wird, also bei
  ausgeschaltetem „Ablauf über die API lesen“ oder ohne Adresse von Azure DevOps Services.
  Gespeichert wird es als „PAT läuft ab am“, beides ist dieselbe Angabe; das Änderungsprotokoll
  nennt das Datum. Wird die API gefragt, bleibt das Feld gesperrt, mit Verweis auf den Schalter.

**Token der Automic-Anbindung:** ein normaler Zugang von Hand, z. B. Name „Token der
Automic-Anbindung“, Art Token, System „Automic“.

**Datumseingabe:** überall im Portal als `TT.MM.JJJJ` (Textfeld statt Datumsauswahl des Browsers,
deren Anzeige der Browsersprache folgt). `JJJJ-MM-TT` wird auch angenommen.

## Alarme

| Alarm | Stufe | Wann |
|---|---|---|
| `LizenzLaeuftAb`, `ZugangLaeuftAb` | Warnung | bis `LICENSES_WARN_DAYS` (60) Tage vor dem Ablauf |
| `LizenzLaeuftAb`, `ZugangLaeuftAb` | kritisch | bis `LICENSES_CRITICAL_DAYS` (14) Tage vorher und danach |
| `LizenzFastAufgebraucht` | Warnung | ab `LICENSES_USAGE_WARN_PERCENT` (90 %) genutzt; bei einem Lizenzpool dessen eigene Schwelle (Text „Lizenzpool …“) |
| `LizenzUeberbucht` | kritisch | mehr genutzt als gekauft; Lizenz oder Lizenzpool |
| `LizenzpoolUneinheitlich` | Warnung | die Lizenzen eines Pools nennen verschiedene Werte für gekauft |
| `ZugangQuelleScheitert` | Warnung | ab `LICENSES_FAILURES_ALERT` (3) gescheiterten Abrufen einer Quelle in Folge (Quelle `adlock`: Prüfung auf Sperre) |
| `ZugangGesperrt` | kritisch | AD-Konto gesperrt; Entwarnung mit dem Entsperren |
| `LizenzMeldungVeraltet` | Warnung | gemeldete Lizenz: länger als `LICENSES_REPORT_STALE_MINUTES` (1440) Minuten keine Meldung |

Eigene Fristen je Eintrag gehen der Vorgabe vor. Die Meldung nennt Zuständig bzw. Besitzer und
die Server. Wohin sie geht, Wartungsfenster und Quittieren: Anwendung Monitoring.

## Einstellungen

Unter Verwaltung → Lizenzen und Zugänge:

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Warnung vor dem Ablauf (`LICENSES_WARN_DAYS`) | 60 | Tage |
| Kritisch vor dem Ablauf (`LICENSES_CRITICAL_DAYS`) | 14 | Tage; höchstens so groß wie die Warnung |
| Lizenz fast aufgebraucht ab (`LICENSES_USAGE_WARN_PERCENT`) | 90 | Prozent |
| Alarm nach gescheiterten Abrufen (`LICENSES_FAILURES_ALERT`) | 3 | 0 = kein Alarm |
| Verlauf der Nutzung aufbewahren (`LICENSES_HISTORY_DAYS`) | 0 | Tage; 0 = unbegrenzt; der letzte Stand vor der Grenze bleibt |
| Gemeldete Lizenz veraltet nach (`LICENSES_REPORT_STALE_MINUTES`) | 1440 | Minuten ohne Meldung; 0 = nie veraltet |
| Abruf alle (`LICENSES_FETCH_HOURS`) | 6 | Stunden; 0 = nur „Jetzt abrufen“ |
| Sperre der AD-Konten prüfen alle (`LICENSES_LOCKOUT_MINUTES`) | 5 | Minuten; 0 = aus |
| OUs mit Dienstkonten (`LICENSES_AD_OUS`) | leer | je Zeile `Domäne/OU/…` |
| Gruppen mit Dienstkonten (`LICENSES_AD_GROUPS`) | leer | je Zeile `Domäne\Gruppe` |
| Anmeldenamen von Dienstkonten (`LICENSES_AD_PATTERNS`) | leer | je Zeile `Domäne\Muster` mit `*` |
| Auch die Konten der Anbindungen (`LICENSES_AD_CONNECTIONS`) | an | „Komplett AD“ |
| Kennwortablauf einzeln nachlesen (`LICENSES_AD_BASE_READS`) | 200 | Konten je Abruf |
| Ablauf über die API lesen (`LICENSES_AZDO_LOOKUP`) | an | nur bei Azure DevOps Services |
| PAT läuft ab am (`LICENSES_AZDO_PAT_EXPIRES`) | leer | `TT.MM.JJJJ` |

AD-Zugang und Azure-DevOps-Anbindung selbst stehen unter Verwaltung → Anbindungen.

## Rollen

| Rolle in der Anwendung | Darf |
|---|---|
| Nur-Lesen | alle Seiten ansehen, CSV-Export |
| Benutzer | zusätzlich Lizenzen, Lizenzpools und Zugänge anlegen, ändern, löschen; „Jetzt abrufen“ |
| Admin | Einstellungen in der Verwaltung |

## Änderungsprotokoll

| Aktion | Ziel |
|---|---|
| Lizenz anlegen, ändern, löschen | Produkt und Nummer |
| Zugang anlegen, ändern, löschen | Name und Nummer |
| Lizenzpool anlegen, ändern, löschen | Name und Nummer |
| Lizenzen / Lizenzpools / Zugänge: Sammeländerung | Feld, Wert, Zahl und Namen der geänderten, Zahl der übersprungenen (gekürzt auf 200 Zeichen) |
| Lizenzen exportieren, Lizenzpools exportieren, Zugänge exportieren | Zahl der Zeilen |
| Konten ohne Zugang exportieren | Zahl der Konten |
| Lizenzen und Zugänge abrufen | AD und Azure DevOps (gestartet, läuft schon) |
| Lizenzen melden (Akteur „API-Token“) | Herkunft, Zahl neu angelegter und aktualisierter Lizenzen |

## API

`POST /api/v1/licenses/report` (braucht ein API-Token mit Schreibrecht für Lizenzen und Zugänge,
siehe [api.md](api.md)): Lizenzzahlen melden.

```json
{
  "source": "Beispielprogramm",
  "entries": [
    {"key": "M1", "name": "Mandant 1", "purchased": 500, "used": 412},
    {"key": "M2", "name": "Mandant 2", "purchased": null, "used": 37},
    {"key": "M3", "purchased": 80, "used": 61, "product": "Programm",
     "vendor": "Beispiel GmbH", "license_number": "99000001", "ends_on": "2027-08-31",
     "tenant": "Nord", "team": "Betrieb", "figures": {"Konten": 31}}
  ]
}
```

`source` und `key` (je höchstens 200 Zeichen) bilden den Schlüssel; `name` gilt nur beim
Anlegen (ohne `name` der `key`); `purchased` und `used` sind ganze Zahlen oder `null` (nicht
ermittelt, der letzte Wert bleibt). Optional: `product`, `vendor`, `license_number` (Text) und
`ends_on` (`JJJJ-MM-TT`) setzt jede Meldung und sperrt sie im Formular; fehlt eines oder ist es
`null`, bleibt der Wert. `tenant` (ein Mandant, wird der Vorschlagsliste zugeordnet) und `team`
(Team) gelten nur, solange die Lizenz dort leer ist. Ebenfalls optional `figures`: ein Objekt mit
bis zu 10 weiteren Kennzahlen, Name (höchstens 60 Zeichen) → ganze Zahl; `null` lässt eine aus.
Siehe „Weitere Kennzahlen“. Höchstens 1 MB und 1000 Lizenzen; JSON mit BOM (Windows PowerShell 5.1)
wird angenommen. Antwort `{"added": 1, "updated": 1}`; ließ sich ein `tenant` nicht eindeutig
zuordnen, dazu `"tenants_unresolved": ["M2"]` mit den Schlüsseln. Ein Fehler nennt das Feld (HTTP
422).

Die Messwerte stehen unter `/api/v1/monitoring/metrics`
(`portal_licenses_*`); Grafana-Dashboard „Portal: Lizenzen und Zugänge“. Für alle Lizenzen
`portal_licenses_purchased` und `portal_licenses_used` (Labels `id`, `name`; ohne Zahl keine Reihe);
`portal_licenses_usage_percent` trägt die Zahlen nicht als Labels. Dazu `portal_licenses_locked` (1
je gesperrtem AD-Konto, Labels `id`, `name`, `responsible`, `servers`; nur gesperrte haben eine
Reihe) und `portal_licenses_locked_accounts` (Zahl). Für gemeldete Lizenzen:
`portal_licenses_report_stale_hours` (Stunden seit der letzten Meldung, nur veraltete; Labels `id`,
`name`, `source`, `responsible`) und `portal_licenses_reports` (Zahl je `state` ok, stale).
Lizenzpools: je Pool eine Reihe in `portal_licenses_purchased` und `portal_licenses_used` mit
`kind="pool"` und `id="pool-<n>"` (die Reihen der Lizenzen bleiben unverändert), in
`portal_licenses_usage_percent` ab der Warnschwelle ebenso mit `kind="pool"`;
`portal_licenses_pool_mismatch` (1 je Pool mit abweichendem gekauft) und
`portal_licenses_entries{kind="pool"}`. Heißen Pool und Lizenz gleich, legt Grafana sie in der
Auswahl zusammen; Namen daher verschieden halten. Pools gibt es nicht über die API.

## Bekannte Grenzen

Die Tests laufen gegen nachgebaute Gegenstellen für AD und Azure DevOps. Von Version und
Konfiguration der Gegenstelle hängen diese Punkte ab:

- **Ablauf der Kennwörter:** Ob der Domänencontroller `msDS-UserPasswordExpiryTimeComputed` bei
  einer Suche über einen Teilbaum liefert, ist nicht belegt. Fehlt es, liest das Portal bis zu
  `LICENSES_AD_BASE_READS` Konten einzeln nach und rechnet den Rest aus `pwdLastSet` und
  `maxPwdAge` der Domäne. Diese Rechnung kennt keine Fine-Grained Password Policies
  (`msDS-ResultantPSO`); sie steht als Hinweis am Zugang.
- Welche Leserechte das Lesekonto für diese Attribute braucht, ist nicht gemessen.
- **Sperre:** Ob `msDS-User-Account-Control-Computed` bei der Suche über den Teilbaum kommt, ist
  ebenso unbelegt (Rückfallstufen wie oben). Die dritte Stufe nimmt die Sperrdauer der Domäne;
  Fine-Grained Password Policies kennt sie nicht. Annahme, nicht in der gelesenen Doku belegt:
  `lockoutDuration` 0 oder `0x8000000000000000` heißt „gesperrt, bis ein Admin entsperrt“. Ist
  die Sperrdauer nicht lesbar, meldet die dritte Stufe nichts (lieber kein Alarm als ein falscher).
  Ein Konto, das erst der nächste Abruf (alle 6 Stunden) findet, wird erst danach geprüft.
- Gruppen: nur Mitglieder derselben Domäne; höchstens 200 verschachtelte Gruppen und 5.000 Konten
  je Abruf.
- Ob die PAT-Lifecycle-API von Azure DevOps Services ein PAT annimmt, widerspricht sich in der
  Doku; für Azure DevOps Server gibt es sie nicht (dort gilt nur das Datum von Hand).
- **Wo läuft dieses Konto?** Die Konten von IIS-Anwendungspools meldet das Inventar nicht, ebenso
  Aufgaben unter `\Microsoft\`. Steht statt des Namens eine SID in der Aufgabe, wird sie nicht
  aufgelöst. Ein kurzer Domänenname, der anders lautet als der Anfang des vollen, passt nur
  unsicher.
- Das Feld Server/Systeme nimmt höchstens rund 2.000 Zeichen (etwa 100 Server).
- Kein Import; die Listen gibt es nur als CSV-Export. Der Verlauf der Nutzung steht nicht im
  Export, nur auf der Seite der Lizenz.
- Der Verlauf zeigt, wann jemand die Zahlen eingetragen hat, nicht, wann sie wirklich galten.
- Lizenzpool: Bei abweichenden Werten gilt als gekauft der höchste (Annahme). Der
  Verlauf eines Pools kennt nur die heutigen Mitglieder; ein Wechsel der Mitglieder verschiebt
  ihn rückwirkend. Höchstens 500 Lizenzen je Formular.
