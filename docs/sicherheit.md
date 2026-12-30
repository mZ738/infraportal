# Sicherheitsmodell

Meldeweg für Lücken: [SECURITY.md](../SECURITY.md).

- Ersteinrichtung: nur mit Einmal-Code vom Server, gedrosselt, und nur solange es keinen Benutzer
  gibt. Prüfung und Anlage laufen in einer Transaktion, von zwei gleichzeitigen gewinnt eine.
- Anmeldung: scrypt, Drosselung je IP+Benutzer (5) und je IP (30) in 15 Minuten, höchstens
  4 Passwortprüfungen gleichzeitig. Sitzungstoken nur als SHA-256-Hash gespeichert, Cookies
  `HttpOnly`, `Secure`, `SameSite=Lax` bzw. `Strict`.
- Die Zähler der Drosselung (Anmeldung, API, Git) liegen im Speicher des Prozesses. Sie gelten
  deshalb nur, solange das Portal in einem Prozess läuft, und beginnen nach einem Neustart von vorn.
  Mehr als ein Prozess ist nicht vorgesehen: [betrieb.md](betrieb.md), „Ein Prozess je Datenbank“.
- Sitzungen enden serverseitig nach `SESSION_IDLE_MINUTES` ohne Aktivität und spätestens nach
  `SESSION_TTL_HOURS`, standardmäßig 30 Minuten und 8 Stunden. Ein gesperrtes Konto verliert sie
  sofort. Gespeichert werden zu jeder Sitzung Adresse und Browser (für die Übersicht), nie das
  Token im Klartext.
- Gesperrt, inaktiv oder „lokale Anmeldung nicht erlaubt“ meldet die Anmeldeseite nur, wenn das
  Passwort stimmt; sonst immer dieselbe Meldung.
- **Anmeldung mit dem AD-Konto** (aus, solange nicht eingeschaltet): Das Passwort prüft ein LDAPS-Bind
  als der Benutzer mit Channel Binding; das Portal speichert es nicht. Zugang nur für aktive Konten
  in einer konfigurierten Gruppe, laufend nachgeprüft (antwortet das AD nicht, läuft die Sitzung
  weiter; das Portal fragt die Domäne dann 60 Sekunden lang nicht erneut). Eigene Drosselung (3
  Fehlversuche je Name in 15 Minuten) gegen eine Kontosperre im AD. Details:
  [betrieb.md](betrieb.md), „Anmeldung mit dem AD-Konto“.
- Rollen setzt der Server für jede schreibende Anfrage zentral durch, nicht nur die Oberfläche.
- Jede Seite und jede statische Datei der Anwendungen liegt hinter der Anmeldung; nur `/healthz`,
  die Anmeldeseite, die Seiten „Hinweise“ (`/about`) und „Lizenzen“ (`/info/licenses`, ohne
  Anmeldung ohne Versionen der mitgelieferten Software) und die gemeinsamen statischen Dateien unter
  `/-/static/` sind offen (Stylesheets, Symbol, `combobox.js`, `permalink.js` und `fold.js`:
  Oberflächen-Code ohne Daten). Ihre Adressen tragen eine Kennung statt der Versionsnummer, damit
  die Anmeldeseite die Version nicht verrät. Ein Admin kann die Version auf der Anmeldeseite
  einblenden (`LOGIN_SHOW_VERSION`, Standard aus); gedacht für ein nur intern erreichbares Portal.
  Den Namen des Portals zeigt die Anmeldeseite immer (Kopfzeile). „Hinweise“ zeigt ohne Anmeldung
  nur den Namen und die Texte, die ein Admin dafür hinterlegt (`PORTAL_ENVIRONMENT`,
  `LOGIN_CONTACT`, `LOGIN_NOTICE`); dort gehört nichts hin, was nicht jeder lesen darf.
- Zusätzlich ist das Kalender-Abo `/kalender/<Kalender>/<Schlüssel>.ics` ohne Sitzung erreichbar:
  Statt der Anmeldung trägt der Link einen zufälligen Schlüssel (256 Bit), gespeichert ist nur sein
  SHA-256. Ohne gültigen Schlüssel antwortet es mit 404; geliefert wird mit den aktuellen Rechten
  des Benutzers ([zertifikate.md](zertifikate.md), „Kalender“). Dasselbe gilt für das Abo des
  Kalenders des Portals, `/kalender/alle/<Schlüssel>.ics` ([kalender.md](kalender.md)). Dieser Link
  nimmt Filter als Zusatz an (`nur`, `aus`, `team`). Sie engen nur ein: Rechte und Teams des
  Benutzers gelten zuerst, und eine Eingabe steht weder im Kalender noch in einer Kopfzeile der
  Antwort (Name und Dateiname entstehen aus festen Kennungen und der im Portal bekannten
  Schreibweise des Teams).
- Prometheus des Monitorings verlangt eine Anmeldung (Basic Auth, nur bcrypt-Hashes in der
  Konfiguration) und lauscht nur intern. Über HTTPS erreichbar wird es nur, wenn die Installation es
  einschaltet, und dann nur für lesende Abfragen; das Passwort des Benutzers `token` ist das
  Lese-Token ([monitoring.md](monitoring.md)).
- API für Skripte (`/api/v1`): ohne Token aus, sonst nur mit `Authorization: Bearer`, Drosselung
  nach zehn Fehlversuchen je Adresse in 15 Minuten. Eine Sitzung gilt dort nicht, das Token öffnet
  keine Seite des Portals. Jeder Client hat sein eigenes Token mit Art (nur lesen,
  nur schreiben, beides), Anwendungen und Ablauf; Admins verwalten sie auf der Seite API. Die
  Werte liegen verschlüsselt in der Datenbank, damit Admins sie wieder anzeigen können; jedes
  Anzeigen steht im Audit-Log. Verglichen wird zeitkonstant, der Wert steht in keinem
  Protokoll. Lesende Endpunkte liefern kein PEM und keine Notizen. Einzelheiten:
  [api.md](api.md).
- Das Azure-DevOps-Token steht nie in Protokoll, Fehlermeldung oder Oberfläche.
- **AD-Berechtigungen:**
  - Das Portal liest das AD nur. Es meldet sich mit einem eigenen AD-Benutzer ausschließlich über
    LDAPS an (636, Global Catalog 3269, Zertifikatsprüfung an). Benutzereingaben in LDAP-Filtern
    werden nach RFC 4515 maskiert.
  - Schreiben auf eine Freigabe läuft per SMB 2/3 mit demselben Benutzer; Signieren ist Pflicht,
    verschlüsselt wird, sobald der Server es verlangt.
  - `AD_BIND_PASSWORD` steht verschlüsselt in der Datenbank (wie alle Secrets, siehe
    [konfiguration.md](konfiguration.md#passwörter-und-tokens)), nie in Oberfläche oder Protokoll.
    Fehler von AD und Dateiserver erscheinen nur mit Typ und Server, nie mit der Rohmeldung der
    Bibliothek, weil die Argumente wiederholen kann.
  - Der Auslöser eines Auftrags (`StartUser`) ist der AD-Kontoname, den ein Admin am Portal-Benutzer
    einträgt; der Benutzer kann ihn nicht selbst wählen. Senden dürfen nur Benutzer mit der Rolle
    „Benutzer“ in dieser Anwendung, die Konfiguration nur Admins.
  - Die Prüfung beim Tippen (`POST /adperm/resolve`) ändert nichts und steht deshalb nicht im
    Änderungsprotokoll; wer die Anwendung nicht nutzen darf, kommt auch dort nicht an.
- **Software installieren** (Anwendung Software): Das Portal kopiert eine Installationsdatei per
  SMB nach `C:\Windows\Temp` des Servers und startet sie über WinRM/PowerShell-Remoting, mit
  dem Konto, das der Benutzer für diesen Auftrag eingibt. Das Passwort steht in keiner Tabelle
  und keinem Protokoll. Vor dem Start wird die SHA-256 der Kopie mit dem Stand beim Einlesen
  verglichen. Werte gelangen nur als maskiertes Literal in den Befehl (alle Zeichen, die
  PowerShell als `'` liest). Den Ordner eines Produkts legt nur ein Admin fest:
  Das Lesekonto der Software meldet sich an dem Dateiserver an, den der Ordner nennt. Grenze:
  Wer in der Software die Rolle „Benutzer“ hat, bestimmt die Parameter eines Produkts und
  damit, womit ein Installierender die Datei startet.
- **Inventarisierung durch das Portal:** Das Inventarkonto meldet sich per WinRM an jedem Server
  an, der in Server / Systeme auf „automatisch“ steht und dessen Name auf eine private oder
  freigegebene Adresse zeigt. Server anlegen darf die Rolle „Benutzer“; das ist so gewollt.
  Das Inventarkonto baut auf diesen Servern außerdem TCP-Verbindungen zu Zielen von
  Firewall-Regeln auf (Portprüfung, [firewall.md](firewall.md)). Ziel ist immer eine einzelne
  Adresse aus einer gespeicherten Regel; Adresse und Ports gehen nur als geprüfte Zahlen bzw.
  IP-Adresse in das Skript. Die Rolle „Benutzer“ im Firewall-Management bestimmt also, wohin
  diese Server Verbindungen versuchen.
- Antwortköpfe auf jeder Antwort: `Content-Security-Policy` ohne fremde Quellen,
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`,
  `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy: same-origin` und
  `Cross-Origin-Embedder-Policy: require-corp`; mit `COOKIE_SECURE` dazu
  `Strict-Transport-Security`. Das Docker-Image enthält kein `pip`. Skripte: Seiten ohne Anmeldung
  (Anmeldeseite, Hinweise) laden keines. Nach der Anmeldung dürfen Portal und Anwendungen nur eigene
  Skript-Dateien laden (`script-src 'self'`); Skript-Text in der Seite und fremde Quellen sind
  überall verboten. Abrufen dürfen diese Skripte nur das Portal selbst (`connect-src 'self'`): in
  den Anwendungen für den Sofortfilter, auf den Seiten des Portals für die Leiste der
  [Neuigkeiten](neuigkeiten.md). **Eine Ausnahme vom Einbettungsverbot** (Dokumentation, PDF im
  Rahmen): Die Antwort von `/docs/pdf/<Pfad>` trägt `X-Frame-Options: SAMEORIGIN` und
  `Content-Security-Policy: default-src 'none'; frame-ancestors 'self'; sandbox`; die Seiten der
  Dokumentation tragen zusätzlich `frame-src 'self'`. Damit zeigt die Dokumentseite das PDF eines
  Dokuments im Betrachter des Browsers. Vertretbar, weil: nur eine Seite des Portals selbst darf
  einbetten, keine fremde; geliefert wird nur, was auf `.pdf` endet und mit `%PDF-` beginnt, immer
  als `application/pdf` mit `nosniff`, sodass der Browser den Inhalt nicht als Seite deutet; die
  Antwort lädt nichts nach und läuft in der Sandbox ohne Skript und ohne Formulare; es gelten
  Anmeldung und Team wie beim Herunterladen. Alle anderen Antworten, auch die Seiten der
  Dokumentation selbst, Bilder, Word und Markdown, bleiben bei `DENY` und `frame-ancestors 'none'`;
  `object-src` ist nirgends geöffnet. Gemessen mit Edge 159 und Chrome 159: Der Betrachter braucht
  keine weitere Quelle. Tests: `tests/docs/test_pdf_ansicht.py`.
- Passwörter: mindestens 15 Zeichen, nicht auf der mitgelieferten Liste häufiger
  Passwörter (rund 16.000 Einträge ab 15 Zeichen aus SecLists, Herkunft und Lizenz in
  `haeufige-passwoerter-LIZENZ.txt` im Paket), mindestens fünf verschiedene Zeichen. Keine
  Vorgaben zu Zeichenarten und kein erzwungener Wechsel, wie NIST SP 800-63B-4 es empfiehlt.
  Nicht geprüft wird, ob das Passwort den Benutzernamen enthält.
- Das Sitzungs-Cookie heißt über HTTPS `__Host-portal_session`: nur für diesen
  Hostnamen, nur verschlüsselt, `HttpOnly`, `SameSite=Lax`.
- Secret und Ziel: Ändert ein Admin die Adresse von Azure DevOps, den Mailserver
  (auch Port oder Verschlüsselung) oder die Webhook-Adresse, verlangt das Portal das zugehörige
  Secret neu. Grenze: Die Domänen der AD-Berechtigungen legt ebenfalls ein Admin fest; an sie
  meldet sich der AD-Benutzer des Portals an. Der AD-Vergleich fragt nur diese Domänen, die
  der AD-Anmeldung und die des Dienstkontos, nie eine frei eingegebene
  ([ad-vergleich.md](ad-vergleich.md)).
- Eigene Zugriffstoken der Benutzer für Azure DevOps liegen verschlüsselt in der
  Datenbank; niemand kann sie wieder anzeigen, auch kein Admin. Jedes geht nur an die Adresse,
  für die es eingetragen wurde.
- Abhängigkeiten werden beim Bau von Image und Windows-Paket gegen Prüfsummen geprüft
  (`--require-hashes`).
- **Abschaltbare Prüfungen:** Die Zertifikatsprüfung ausgehender Verbindungen ist Vorgabe und
  lässt sich je Ziel abschalten (`AD_TLS_VERIFY`, `INVENTORY_VERIFY_TLS`, `SMTP_SECURITY=none`).
  Die Überwachung der Adressen im Zertifikatsinventar prüft bewusst ohne Zertifikatsprüfung,
  weil sie das Zertifikat nur liest; sie verbindet nur zu privaten oder freigegebenen Netzen
  und meldet dem Benutzer, ob ein Port antwortet.
- **Vorschlagslisten** ändert nur, wer in einer Anwendung der Liste die Rolle „Benutzer“ hat
  (siehe [betrieb.md](betrieb.md#benutzer-und-rollen)).
- CSRF-Token für alle Formulare; Rücksprungziele nur pfadabsolut (kein Open Redirect).
- Sicherheits-Header auf allen Seiten; bei `COOKIE_SECURE=true` zusätzlich
  `Strict-Transport-Security`.

## Automatisches Update

Nur unter Windows und nur, wenn der Installer es eingerichtet hat. Installiert wird von einer Aufgabe
der Aufgabenplanung als `SYSTEM`; das Portal läuft mit einem Konto ohne diese Rechte. Beide tauschen
nur zwei Dateien aus, jede hat genau einen Schreiber:

- **`status.json`** schreibt die Aufgabe. Das Portal liest sie wie jede fremde Eingabe: Größe
  begrenzt, jedes Feld geprüft; eine kaputte Datei ist ein angezeigter Zustand, kein Fehler.
- **`plan.json`** schreibt das Portal: ob, wann und welche Prüfsumme. Den Ordner der Pakete nennt sie
  nie. Wer das Portal übernimmt, kann damit den Zeitpunkt eines Updates bestimmen, der Aufgabe aber
  kein eigenes Paket unterschieben.

Entscheidend ist deshalb, **wer in den Ordner der Pakete schreiben darf**: Diese Personen bestimmen,
was als `SYSTEM` läuft. Die Prüfsumme daneben erkennt eine beschädigte Datei, nicht eine böswillige.
Aussetzen, Fortsetzen, sofort starten und wiederholen dürfen nur Admins, mit CSRF-Token und Eintrag im
Änderungsprotokoll. Die Anmeldeseite nennt den Termin, aber keine Version.

## Änderungsprotokoll

Hält fest, wer wann von welcher Adresse was getan hat, siehe [betrieb.md](betrieb.md#benutzer-und-rollen).
Einsehen dürfen es Admins, in der Oberfläche lässt es sich nicht ändern. Formularinhalte, Passwörter und
Codes stehen nicht darin.

Kontoänderungen (Verwaltung und Kommandozeile) schreiben ihren Eintrag in derselben
Transaktion wie die Änderung: Scheitert der Eintrag, scheitert auch die Änderung. Die übrigen
Aktionen protokollieren danach; was dabei verloren geht, zählt der Messwert
`portal_audit_entries_lost` (Monitoring, je Prozess seit dem Start).

### Hash-Kette

- **Kette:** Jeder Eintrag trägt in `audit_log.hash` einen SHA-256-Hash über den Hash des
  vorigen Eintrags und seine eigenen Felder (Nummer, Zeit, Wer, Von, Was, Ziel, Ergebnis).
  Einträge, die eine Migration in SQL schreibt, bekommen ihren Hash beim nächsten Start oder
  Schreiben.
- **Trigger:** Die Datenbank lehnt Ändern und Löschen von Einträgen ab, auch an der Anwendung
  vorbei. Ausnahme ist die Aufbewahrung: Sie entfernt nur von vorn und legt den Hash des
  letzten entfernten Eintrags als Anker in `audit_chain` ab.
- **Prüfen:** Verwaltung → Änderungsprotokoll → „Kette prüfen“ rechnet die Kette vom Anker an
  nach. Ergebnis „Kette intakt“ mit der Zahl der Einträge, oder „Kette unterbrochen bei
  Eintrag n“ mit Grund (Hash passt nicht, Eintrag ohne Hash mitten in der Kette). Ein
  gelöschter Eintrag zeigt sich als Bruch beim nächsten.
- **Grenze:** Die Kette hat keinen geheimen Schlüssel (Annahme der Umsetzung: kein weiteres
  Geheimnis, das gesichert werden muss). Wer Schreibzugriff auf die Datenbankdatei hat und das
  Verfahren kennt, kann Trigger entfernen und die Kette neu berechnen. Sie macht Eingriffe und
  Beschädigungen sichtbar, verhindert sie aber nicht; dafür bleibt der Schutz der Datei
  ([betrieb.md](betrieb.md)). Eine regelmäßige Prüfung mit Alarm gibt es nicht, nur den Knopf.
