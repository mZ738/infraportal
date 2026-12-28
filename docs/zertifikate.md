# Zertifikatsinventar

Anwendung des Portals unter `/certmanager/`, ein- und ausschaltbar unter Verwaltung → Anwendungen. Einstellungen: [konfiguration.md](konfiguration.md), Betrieb: [betrieb.md](betrieb.md), Vorschlagslisten: [vorschlagslisten.md](vorschlagslisten.md).

## Funktionen

**CSV-Export** (seit 1.43.0 in allen Anwendungen gleich: UTF-8 mit BOM für Excel, Semikolon,
Schutz vor Formeln): die Übersicht mit den gewählten Filtern (`/certmanager/certificates.csv`).

- Upload von **PEM, DER (.crt/.cer), PKCS#7 (.p7b) und PKCS#12 (.pfx/.p12, auch
  passwortgeschützt)**. Bei Ketten wird das erste Zertifikat übernommen. Aus PKCS#12 wird nur das
  Zertifikat übernommen; **privater Schlüssel und Passwort werden verworfen** und weder gespeichert
  noch geloggt. PEM-Dateien mit privatem Schlüssel werden abgelehnt.
- **Rollout auf Server (seit 3.62.0):** Beim Hochladen und beim Ersetzen fragt das Formular
  „Danach auf Server ausrollen“, wenn der Benutzer die Anwendung „Software“ sieht. Mit dem
  Haken braucht es eine .pfx/.p12-Datei samt privatem Schlüssel. Datei und Passwort bleiben
  dann höchstens 30 Minuten im Arbeitsspeicher des Portals (nie in der Datenbank, in einer
  Datei oder im Log) und gehören nur dem Benutzer, der hochgeladen hat. Nach dem Speichern
  führt das Portal zur Auswahl der IIS-Bindungen; der Auftrag selbst steht in
  [software.md](software.md), Abschnitt „Zertifikat auf Server ausrollen“. „Abbrechen“ im
  Prüfdialog und „Nicht ausrollen“ verwerfen die Datei sofort, ein Neustart des Portals auch.
  Für ein Zertifikat, das schon im Inventar steht, gibt es auf seiner Seite „Auf Server
  ausrollen“: Die Datei kommt dort noch einmal, weil das Inventar sie nie gespeichert hat, und
  muss genau dieses Zertifikat enthalten. Ohne den Haken bleibt alles wie bisher.
- Ausgelesen werden: Subject/CN, SANs (DNS, IP, E-Mail, URI), Aussteller, Seriennummer,
  Gültigkeit, Schlüsseltyp/-größe, Signaturalgorithmus, Key Usage, Extended Key Usage,
  CA-Flag, selbstsigniert, SHA-256-Fingerprint.
- Nach dem Hochladen öffnet sich ein **Prüfdialog** mit den ausgelesenen Daten und den Feldern
  Bezeichnung, Art, Status, Team, Verantwortlich, Produkte, Mandant, Externe Abhängigkeit
  (Ja/Nein, auch als Spalte in der Übersicht), Server / System, Anwendung, Zweck, Workflow (Beschreibung des
  Deployments) und Notizen. Gespeichert wird erst nach Bestätigung; nicht bestätigte Uploads
  verfallen nach 30 Minuten. Seit 3.45.0 ist das **Team** Pflicht, beim Hochladen wie beim
  Bearbeiten (es bestimmt, wer das Zertifikat sieht, wenn Benutzer auf Teams eingeschränkt
  sind); ein älteres Zertifikat ohne Team bleibt, bis es jemand bearbeitet.
- **Erneuerung** (seit 3.68.0): ACME, ADCS (Autoenrollment), manuell oder nicht angegeben; eine
  Auswahl, kein freier Text. ACME und ADCS erneuern sich selbst. Steht ein solches Zertifikat
  **14 Tage vor Ablauf** noch im Inventar (nicht ersetzt, nicht archiviert), meldet das
  Monitoring den kritischen Alarm „Zertifikat: Erneuerung ausgeblieben“
  (`ZertifikatErneuerungAusgeblieben`), unabhängig von den Stufen der Ablauf-Alarme. Er endet,
  sobald das neue Zertifikat das alte ersetzt. Die Übersicht filtert nach Erneuerung, die CSV
  hat eine Spalte dafür, die Sammelbearbeitung setzt sie, und die API liefert das Feld
  `renewal`.
- **Aufgabe vor dem Ablauf:** Für ein Zertifikat mit Erneuerung „manuell“ legt die Anwendung
  Aufgaben vor dem Ablauf von selbst eine Aufgabe an, bei ACME und ADCS erst, wenn die
  Erneuerung ausgeblieben ist. Die Funktion ist in der Vorgabe aus (Verwaltung → Aufgaben).
  Zuständig ist die verantwortliche Person des Servers aus „Server / System“, sonst seine
  Vertretung. Ist das Zertifikat ersetzt, archiviert oder gelöscht, erledigt sich die
  Aufgabe selbst: [aufgaben.md](aufgaben.md), „Aufgaben aus Abläufen“.
- **Externe Abhängigkeit** gilt in beide Richtungen: Das Zertifikat wird von Externen genutzt
  oder von Externen bereitgestellt (Dienstleister, Partner, Kunde).
- **Anwendung** (seit 1.29.0) nennt, was genau dort läuft, z. B. eine SAP-SID; „Produkte“ bleibt
  für das Produkt. Mehrere Einträge mit Komma, eigene Vorschlagsliste, in der Übersicht Spalte,
  Filter und Sortierung.
- **Auswahl bearbeiten** (seit 3.46.0): Wer schreiben darf, kreuzt in der Übersicht Zertifikate
  an (Kopf-Haken: alle der Seite; „alle … Treffer des Filters“: auch die übrigen Seiten) und setzt
  für alle ein Feld: Team, Art, Status, Verantwortlich, Mandant, Anwendung, Produkte (die
  drei: hinzufügen, ersetzen oder entfernen) oder seit 3.68.0 Erneuerung. Geprüft wird wie im Formular; das
  Team lässt sich nicht leeren. „Server / System“ fehlt bewusst, weil daran die
  Verknüpfung mit Server / Systeme hängt. Erst eine Vorschau (bisher → neu), dann „Bestätigen“;
  ein Eintrag im Änderungsprotokoll je Sammeländerung.
- **Server / System** nimmt mehrere Einträge (kommagetrennt, max. 20). Jeder Eintrag ist einzeln
  mit dem Firewall-Management verknüpft, und der Filter findet ein Zertifikat über jeden davon.
  Seit 1.34.0 ist jeder Eintrag ein vollständiger Name (FQDN) und ein System in
  [„Server / Systeme“](systeme.md). Seit 2.5.0 nur ein **vorhandener** Server: Ein unbekannter
  Name wird abgelehnt, „Server anlegen“ neben dem Feld öffnet das Formular in Server / Systeme
  in einem neuen Tab. Bis 2.4.x entstand ein fehlender Server beim Speichern, und ein geänderter
  Name ließ den alten ohne Bezug zurück. Ein Kurzname wird über die DNS-Suffixe ergänzt, ein
  schon gespeicherter älterer Eintrag bleibt erlaubt. Läuft weder Server / Systeme noch das
  Firewall-Management, entsteht ein fehlender Server wie bisher beim Speichern.
- **Bearbeiten**: Die manuell gepflegten Felder lassen sich jederzeit auf der Seite „Angaben
  bearbeiten“ ändern (bis 1.23.0 ein Dialog). Daten aus
  dem Zertifikat selbst (Namen, Gültigkeit, Aussteller …) sind bewusst nicht editierbar.
- **Ersetzen**: Neues Zertifikat hochladen, die bisherigen Angaben sind auf der Prüfseite
  vorausgefüllt.
  Das alte Zertifikat wird archiviert, erhält den Status „Ersetzt“ und wird mit dem neuen
  verknüpft (Historie bleibt erhalten, keine Benachrichtigungen mehr für das alte).
- Alle Felder außer Workflow, Notizen und Bezeichnung schlagen bekannte Werte vor (gepflegt im
  Portal unter *Vorschlagslisten*): Über den Pfeil rechts im Feld (oder Pfeiltaste ↓) öffnet sich jederzeit die
  vollständige Liste zum Auswählen – auch wenn schon etwas eingetragen ist –, beim Tippen wird
  gefiltert, freie Eingaben bleiben möglich; **Produkte**, **Mandant** und **Server / System** sind
  kommagetrennte Listen (max. 20). Die Übersicht lässt
  sich nach Art, Team, Mandant (seit 1.27.0) und Status filtern. Der manuelle Status ist unabhängig von der Ampel,
  die immer aus dem Ablaufdatum berechnet wird.
- **Sortierung:** Standardmäßig nach Resttagen (kürzeste Restlaufzeit zuerst). Ein Klick auf einen
  Spaltenkopf (Name, Team, Produkte, Mandant, Status, Extern, Aussteller, Gültig bis, Resttage)
  sortiert danach, ein zweiter Klick kehrt die Richtung um. Leere Werte und archivierte
  Zertifikate stehen immer am Ende. Sortierung und Filter stehen in der URL und lassen sich als
  Link weitergeben. 200 Zertifikate je Seite (bis 1.23.0 „Weitere anzeigen“).
- **Liste scannen (seit 3.68.0):** eine Liste Host:Port einmal prüfen und fehlende Zertifikate
  von dort übernehmen, siehe [ueberwachung.md](ueberwachung.md#liste-scannen-seit-3680).
- Duplikaterkennung über den Fingerprint.
- Suche über alle Felder inkl. Notizen (max. 200 Zeichen je Feld, Notizen max. 20 000).
- Archivieren (keine Benachrichtigungen mehr) und Löschen mit Bestätigung. Seit 3.65.0 nennt
  die Bestätigung Dokumente und Notizen, die auf das Zertifikat verweisen; danach bekommen die
  Zuständigen eine Aufgabe ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen-seit-3650)).
- PEM-Download des gespeicherten Zertifikats.
- **Direktlinks:** Jedes Zertifikat hat einen dauerhaften Link
  (`<BASE_URL>/certmanager/certificates/<Nr.>`),
  der auf der Detailseite angezeigt und per Knopf kopiert werden kann. Wer nicht angemeldet ist,
  landet nach der Anmeldung direkt auf dem verlinkten Zertifikat (nur app-interne Ziele, kein
  Open Redirect). Gilt auch für die Links in Ablauf-E-Mails.
- **Tickets in Azure DevOps:** je bald ablaufendem Zertifikat genau ein Ticket, die Nummer steht
  als Link am Zertifikat und bleibt beim Ersetzen am ersetzten Zertifikat:
  [azure-devops.md](azure-devops.md).
- Benachrichtigung je Zertifikat und Kanal **genau einmal pro Stufe** (Standard 30/14/7/1 Tage
  plus „abgelaufen“). Fehlgeschlagener Versand wird beim nächsten Lauf wiederholt.
- Strikte Content-Security-Policy; JavaScript nur als lokale Ergänzung für die Vorschlagslisten
  (ohne JavaScript greift die einfache Browser-Vorschlagsliste).

## Kalender (seit 3.68.0)

Die Seite **Kalender** (`/certmanager/kalender`, Knopf in der Leiste der Anwendung) zeigt:

- **Zeitstrahl:** je Monat für die nächsten zwölf Monate die Zahl der Zertifikate, die dann
  ablaufen. Ein Klick auf einen Monat zeigt ihn im Raster.
- **Monatsraster** von Montag bis Sonntag mit jedem Zertifikat an seinem Ablauftag, farbig nach
  Dringlichkeit (abgelaufen, höchstens 7 Tage, innerhalb der Warnfrist, später) und mit Link zur
  Detailseite. Blättern mit „Vormonat“ und „Folgemonat“, `?monat=JJJJ-MM` als Adresse. Schmal
  wird daraus eine Liste der Tage mit Abläufen.

Maßgeblich ist der Ablauftag in der Zeitzone der Anzeige (`DISPLAY_TIMEZONE`). Archivierte
Zertifikate stehen nicht im Kalender.

Die Abläufe stehen auch im Kalender des Portals (`/calendar`, Symbol in der Leiste oben),
zusammen mit Lizenzen, Zugängen, Wartungen und Aufgaben, und in dessen Abo:
[kalender.md](kalender.md).

**Kalender-Abo (ICS):** Oben auf der Seite klappt der Knopf „Im eigenen Kalender abonnieren“
(mit Abo: „Kalender-Abo verwalten“) auf; „Abo-Link erzeugen“ erzeugt dort einen persönlichen
Link der Form `/kalender/zertifikate/<Schlüssel>.ics` für Outlook, Thunderbird oder das Telefon. Je
Zertifikat steht dort ein ganztägiger Termin am Ablauftag mit Server, Team, Erneuerung,
Aussteller und Link zur Detailseite; dazu bis zu 90 Tage abgelaufene, nicht archivierte
Zertifikate. Seit 4.13.0 steht der Link zusätzlich als letzte Zeile im Text des Termins („Im
Portal öffnen: https://…“), weil Outlook die Eigenschaft `URL` nicht auswertet
([kalender.md](kalender.md), „Link im Termin“). Filter am Link kennt nur das Abo des Kalenders
des Portals, nicht dieses.

- Der Link braucht keine Anmeldung, weil Kalenderprogramme keine Sitzung haben. Er wird nur
  einmal angezeigt; gespeichert ist nur sein SHA-256 (Tabelle `calendar_feeds`, Migration 103).
- Er liefert, was der Benutzer im Moment des Abrufs sehen darf: Ist das Konto gesperrt, ohne
  Zugang zur Anwendung, muss es das Passwort ändern oder hat ein AD-Konto keine Zugangsgruppe
  mehr (Nachprüfung wie beim Git-Token), antwortet der Link mit 404. Eine Einschränkung auf
  Teams gilt wie in einer Sitzung.
- Je Benutzer gibt es einen Link; ein neuer macht den alten ungültig, „Abo beenden“ löscht ihn.
  Der Kalender zeigt, wann der Link erzeugt und zuletzt abgerufen wurde (höchstens stündlich
  nachgeführt).
- Auch „Nur-Lesen“ darf einen Link erzeugen und beenden; das ändert nur das eigene Konto.
- Der Schlüssel steht in der Adresse und damit in Zugriffslogs eines Proxys. Für einen Link nach
  außen `BASE_URL` mit `https` setzen; ohne HTTPS weist die Seite darauf hin.

## CSR-Vorlage (seit 3.68.0)

Die Seite **CSR-Vorlage** (`/certmanager/csr`, Knopf in der Leiste) erzeugt die Konfiguration, mit
der ein Server **selbst** Schlüssel und Zertifikatsanforderung erstellt. Das Portal erzeugt keinen
Schlüssel und bekommt keinen zu sehen; gespeichert wird nichts, die Seite liest nur (auch
„Nur-Lesen“ darf sie nutzen).

- Angaben: Common Name (DNS-Name oder IP-Adresse; steht immer auch im SAN), weitere Namen
  (DNS, auch Wildcard, und IP-Adressen, höchstens 100), O, OU, L, ST, C, Schlüssel (RSA 2048,
  3072 oder 4096 Bit, ECDSA P-256 oder P-384; Standard RSA 3072 nach BSI TR-02102-1),
  Verwendung (TLS-Server, -Client oder beides), Zertifikatvorlage der Windows-CA (optional) und
  „Schlüssel exportierbar“ (nur certreq). Komma, Semikolon, Anführungszeichen, `=`, `+` und
  Backslash sind in den Namensfeldern nicht erlaubt, weil sie in beiden Formaten etwas bedeuten.
- **Windows:** `<name>.inf` für `certreq -new <name>.inf <name>.req` (Schlüssel im Speicher des
  Computers, `MachineKeySet = TRUE`), danach `certreq -accept <name>.cer`. Die Datei kommt in
  UTF-16: certreq liest eine INF ohne BOM als ANSI und verfälscht Umlaute, mit UTF-8-BOM bricht
  es ab (geprüft unter Windows 11). ECDSA nutzt den „Microsoft Software Key Storage Provider“,
  RSA den „Microsoft RSA SChannel Cryptographic Provider“.
- **OpenSSL:** `<name>.cnf` für `openssl req -new … -nodes -keyout <name>.key -out <name>.csr
  -config <name>.cnf`; die Seite zeigt den vollständigen Befehl.
- Auf der Detailseite eines Zertifikats füllt **„CSR-Vorlage zum Erneuern“** das Formular mit
  Namen, Subject, Schlüsseltyp und Verwendung des bisherigen Zertifikats vor.

### Direkt auf dem Windows-Server (seit 3.68.0)

Unter der Vorschau für Windows steht **„Auf Server erzeugen“** (nur mit Schreibrecht in der
Anwendung). Angaben: Server (vollständiger DNS-Name), Team, Konto mit lokalen
Administratorrechten auf dem Server und sein Passwort.

1. Das Portal führt per WinRM `certreq -new` auf dem Server aus, wie „Dienst starten“ in
   Server / Systeme ([systeme.md](systeme.md)): dieselben WinRM-Einstellungen, dieselbe Prüfung
   der Adresse (nur erlaubte Netze). Der Schlüssel entsteht im Speicher des Computers und bleibt
   dort; ins Portal kommt nur die Anforderung.
2. Die Seite der Anforderung (`/certmanager/anforderungen/<Nummer>`) zeigt die CSR zum
   Einreichen bei der CA. Offene Anforderungen stehen unten auf der Seite CSR-Vorlage.
3. Das ausgestellte Zertifikat (.cer, .crt, .pem, .p7b) dort hochladen und **„Auf Server
   annehmen“**: Das Portal prüft, dass der öffentliche Schlüssel zur Anforderung passt, und führt
   `certreq -accept -machine` aus. Kann Windows die Kette zur CA nicht bilden, nennt die Meldung,
   dass Zwischen- oder Stammzertifikat auf dem Server fehlen.
4. Danach folgt der Prüfdialog wie beim Hochladen; kam die Anforderung über „CSR-Vorlage zum
   Erneuern“, ersetzt das neue Zertifikat das alte.

- Das Passwort steht nirgends: nicht in der Datenbank, nicht im Änderungsprotokoll, nicht in
  einer Meldung. Daten gehen nur als Base64 zum Server, Arbeitsdateien liegen in einem eigenen
  Ordner unter `%TEMP%` und werden danach gelöscht.
- „Verwerfen“ schließt eine Anforderung nur im Portal. Auf dem Server bleibt sie samt Schlüssel
  unter „Zertifikatregistrierungsanforderungen“ (certlm.msc), bis sie dort gelöscht wird.
- Anforderungen tragen ein Team wie Zertifikate; Eingeschränkte sehen nur ihre
  (Tabelle `certificate_requests`, Migration 104).

## Benachrichtigungen

**Seit 3.0.0 verschickt der Alertmanager des [Monitorings](monitoring.md)**, nicht mehr das
Zertifikatsinventar selbst. Je Zertifikat in einer Stufe entsteht ein Alarm „Zertifikat läuft
ab“; abgelaufen und die kleinste Stufe sind kritisch, die übrigen Stufen Warnungen. Seit 3.68.0
kommt für Zertifikate mit Erneuerung ACME oder ADCS ab 14 Tagen vor Ablauf „Erneuerung
ausgeblieben“ dazu (kritisch, Messwert `portal_certificate_renewal_missing`, Wert = Tage bis zum
Ablauf, Label `erneuerung`). Erreicht ein
Zertifikat die nächste Stufe, kommt eine neue Nachricht. Wohin, steht bei den Zielen der
Anwendung Monitoring.

| Variable | Bedeutung | Standard |
|---|---|---|
| `NOTIFY_ENABLED` | Alarme zu ablaufenden Zertifikaten an/aus | `true` |
| `NOTIFY_THRESHOLDS_DAYS` | Stufen in Tagen | `30,14,7,1` |
| `NOTIFY_SKIP_STATUSES` | Status ohne Benachrichtigung, Liste | `Gelöscht` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY` | Mailserver für den Alertmanager: `starttls` (587), `tls` (465) oder `none` (25) | –, nach Sicherung, `starttls` |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | optional, nur gemeinsam | – |
| `SMTP_FROM` | Absender | – |
| `SMTP_TO`, `WEBHOOK_URL`, `WEBHOOK_BEARER_TOKEN` | seit 3.21.0 entfernt (bis 3.20 einmalige Übernahme als Ziele des Monitorings) | – |
| `BASE_URL` | für Links in den Nachrichten, ohne Pfad | – |

**Bruch in 3.0.0:** Der Webhook liefert das JSON des Alertmanagers statt des eigenen Formats
(`event: certificate_expiry`, `event: monitor_change`); wer ihn auswertet, stellt um. Den Befehl
`infraportal notify-now` gibt es nicht mehr.

## Einstellungen

Verwaltung → Zertifikatsinventar: Tickets, Benachrichtigungen (an/aus, Stufen; Ziele und Mailserver stehen beim Monitoring bzw. unter Anbindungen), Überwachung, Ticket-Vorlage,
Kachel auf der Startseite. Alle Einstellungen des Portals:
[konfiguration.md](konfiguration.md).

## Rollen

Admins dürfen alles. Für alle anderen gilt die Rolle in dieser Anwendung (Verwaltung → Benutzer):
„Benutzer“ liest und schreibt, „Nur-Lesen“ liest, „Kein Zugriff“ sieht die Anwendung nicht.
Einzelheiten: [betrieb.md](betrieb.md), „Rolle je Anwendung“.

## Änderungsprotokoll

Jede gelungene Aktion steht mit Namen und Ziel im Änderungsprotokoll (Verwaltung →
Änderungsprotokoll): „Zertifikat hinzufügen“, „Zertifikat ersetzen“, „Zertifikat ändern“, „Zertifikat
archivieren“, „Zertifikat reaktivieren“, „Zertifikat löschen“, „Überwachungsziel anlegen“,
„… pausieren“, „… fortsetzen“, „… löschen“, „Überwachung jetzt prüfen“, seit 3.68.0 „Adressen
scannen“, „Überwachungsziele aus Scan anlegen“, „Kalender-Abo: Link erzeugen“ und
„Kalender-Abo: beenden“, „CSR auf Server erzeugen“, „Zertifikat auf Server annehmen“ und
„Zertifikatsanforderung verwerfen“ (Server, Name und Konto, nie das Passwort), „Ticket-Lauf
starten“, je Ticket „Zertifikats-Ticket anlegen“ (mit der Ticketnummer, ein Fehlschlag mit dem
Grund) und
seit 3.46.0 „Zertifikate: Sammeländerung“ (Feld, Wert, Zahl und Namen). Abgewiesene und gescheiterte Anfragen stehen mit
Methode und Pfad darin.

## API

| Endpunkt | Wirkung |
|---|---|
| `GET /api/v1/certmanager/certificates` | Zertifikate lesen |
| `GET /api/v1/certmanager/monitoring` | Ziele der Überwachung mit ausgeliefertem Zertifikat |
| `POST /api/v1/certmanager/tickets/run` | Tickets für fällige Zertifikate anlegen |

Anmeldung, Tokens und Antworten: [api.md](api.md).

## Grenzen

- Das Portal stellt keine Zertifikate aus und erneuert keine; es führt den Bestand.
- Private Schlüssel speichert es nicht: PEM-Dateien mit privatem Schlüssel werden abgelehnt, aus
  PKCS#12 wird nur das Zertifikat übernommen. Für einen Rollout (seit 3.62.0) liegt die Datei
  höchstens 30 Minuten im Arbeitsspeicher, siehe oben.
