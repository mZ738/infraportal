# Störungsbehebung

## Vorgehen

1. **Eingrenzen:** Antwortet `healthz`? Läuft der Prozess bzw. der Container? Was steht im
   Protokoll des Portals zur Zeit der Störung?
2. **Zustand sichern,** bevor etwas geändert wird: Protokollausschnitt, Uhrzeit, betroffene
   Benutzer, zuletzt geänderte Einstellungen (**Verwaltung → Änderungsprotokoll**).
3. **Beheben** nach der Tabelle unten. Ein Neustart des Portals ist ungefährlich; er beendet
   keine Sitzungen und verliert keine Daten.
4. **Festhalten,** was es war. Liegt es am Portal, ist es ein Fall für eine Meldung an die
   Entwicklung: Version, Variante, Ausschnitt des Protokolls ohne Zugangsdaten und ohne Namen.

Wo Protokolle liegen und wie neu gestartet wird, steht je Variante im Kapitel
„Betriebsaufgaben“ (Teil B für Docker, Teil C für Windows).

Protokolle können Benutzernamen, Servernamen und Adressen enthalten. Vor dem Weitergeben
durchsehen.

## Das Portal ist nicht erreichbar

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Browser: Zeitüberschreitung oder Verbindung abgelehnt | Reverse Proxy bzw. IIS läuft nicht, DNS zeigt woandershin, Firewall | Proxy bzw. Website prüfen; vom Server selbst `http://127.0.0.1:8090/healthz` aufrufen |
| Fehler 502 oder 503 vom Proxy bzw. IIS | Das Portal läuft nicht oder startet gerade | Zustand der Aufgabe bzw. des Containers ansehen, Protokoll lesen, neu starten |
| Zertifikatswarnung im Browser | Zertifikat abgelaufen oder falscher Name | Zertifikat erneuern (Windows: `install.ps1 -CertificateThumbprint`, Docker: am Proxy) |
| Portal startet nicht, Protokoll nennt einen Start-Wert | ungültiger Wert in `portal.env` | Wert berichtigen; `infraportal check` prüft die Konfiguration vor dem Start |
| Portal startet nicht nach einem Rückweg auf eine ältere Version | Datenbank hat schon das Schema der neueren Version | Sicherung „vor-update“ einspielen (Kapitel „Betrieb“, „Vor einem Update“) |
| Windows: Nach einem Rückweg laufen Prometheus, Alertmanager, Blackbox oder Grafana nicht; der Installer brach an `infraportal check` ab | Paket der älteren Version installiert, bevor die Sicherung „vor-update“ eingespielt war | Aufgabe `infraportal` stoppen, Sicherung einspielen, das Paket mit `-SkipBackup` noch einmal installieren |
| Seite „Gerade viel los …“, HTTP 503 mit `Retry-After` | Ein Schreibzugriff wartet länger als 10 Sekunden auf einen anderen | kurz warten und wiederholen; tritt es gehäuft auf, die laufenden Abrufe und Importe ansehen |
| Nur über die IP-Adresse nicht erreichbar (Windows) | Die Bindung gilt nur für den Namen | über den Namen aufrufen; Kapitel „Installation und Update unter Windows“, „Stolpersteine“ |

## Anmeldung

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Anmeldung im Browser geht nicht, obwohl das Passwort stimmt; Test über `http://` | Cookies tragen `Secure` | über HTTPS aufrufen |
| „Zu viele Fehlversuche. Bitte später erneut versuchen.“ | Drosselung: 5 Fehlversuche je Adresse und Benutzer, 30 je Adresse in 15 Minuten | warten. Trifft es alle zugleich, sieht das Portal nur die Adresse des Proxys: `FORWARDED_ALLOW_IPS` bzw. unter Docker `APPS_GATEWAY` prüfen |
| Ein Admin hat sein Passwort vergessen | – | ein anderer Admin setzt es unter **Verwaltung → Benutzer**, oder auf dem Server `infraportal set-password <name>` |
| Kein Admin kommt mehr hinein | – | auf dem Server `infraportal set-password <name>` oder `infraportal set-role <name> admin` |
| Anmeldung mit dem AD-Konto: „AD nicht erreichbar“ | Domänencontroller nicht erreichbar, Zertifikat des DC nicht vertraut, Lesekonto gesperrt | Verbindung zu TCP 636 und 3269 prüfen, **Verwaltung → Anbindungen**, Abschnitt „AD-Zugang“; unter Windows `ad-log-pruefen.ps1`. Lokale Admins melden sich weiter an |
| AD-Benutzer kommt nicht hinein, andere schon | nicht in der Zugangsgruppe oder im AD gesperrt | Mitgliedschaft und Konto im AD prüfen |
| Benutzer muss sich ständig neu anmelden | Sitzung endet nach Leerlauf oder Höchstdauer | **Verwaltung → Anmeldung und Sicherheit**, Abschnitt „Sitzungen und Konten“ |

Die Befehle auf dem Server stehen im Kapitel „Betrieb“, Abschnitt „Befehle“; unter Docker mit
`docker compose exec portal` davor, unter Windows über das Python des Pakets.

## Einstellungen und Anbindungen

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Verwaltung meldet „Secrets nicht lesbar, bitte neu eingeben“ | Schlüsseldatei fehlt oder passt nicht zur Datenbank (nach Wiederherstellung auf einem anderen Server) | die richtige `portal.key` zurücklegen und neu starten, oder die genannten Passwörter und Tokens neu eingeben |
| Verwaltung nennt Zeilen aus `portal.env`, die nicht mehr gelten | Einstellung steht seit 1.19.0 nur noch im Portal | Zeile aus `portal.env` entfernen, Wert im Portal prüfen |
| Geänderter Start-Wert wirkt nicht | braucht Neustart oder „Neu einlesen“ | Kapitel „Konfiguration“ |
| Tickets werden nicht angelegt | Zugriffstoken für Azure DevOps abgelaufen oder ohne Recht | **Verwaltung → Anbindungen**, Abschnitt „Azure DevOps“; `infraportal certificate-tickets --validate` |
| Abruf einer Anwendung scheitert | Konto gesperrt, Passwort abgelaufen, Firewall, Zertifikat der Gegenstelle | Meldung auf der Seite der Anwendung lesen; sie nennt Typ und Gegenstelle, nie das Passwort |
| Eine Anwendung fehlt im Menü | ausgeschaltet, oder der Benutzer hat dort die Rolle „Kein Zugriff“ | **Verwaltung → Anwendungen**, **Verwaltung → Berechtigungen** |

## Monitoring und Benachrichtigungen

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Keine Benachrichtigung kommt an, auch keine Testnachricht | Ziel nimmt nicht an (Mailserver, Webhook) | Protokoll des Alertmanagers: Zeilen `Notify for alerts failed` nennen Ziel und Antwort |
| E-Mail-Ziel meldet fehlenden Mailserver | kein Mailserver eingetragen | **Verwaltung → Anbindungen**, Abschnitt „Mailserver“ |
| Anwendung Monitoring sagt, das Monitoring sei aus | einer der vier Werte `MONITORING_*` fehlt, etwa nach einem Update nur des Images ohne die neue `docker-compose.yml` | `docker-compose.yml` bzw. `portal.env` der Version verwenden |
| Tägliches Lebenszeichen bleibt aus (Windows) | Prometheus oder Alertmanager ist beendet; die Aufgabenplanung startet nicht neu. Seit 4.13.0 startet das Portal die Aufgabe selbst (Wächter), gibt aber nach drei Versuchen auf | Anwendung Monitoring, Seite „Zustand“, Abschnitt „Wächter der Dienste“ nennt den Grund; Protokoll des Dienstes lesen, Ursache beheben, Aufgabe von Hand starten |
| Alarm „Prometheus erreicht das Portal nicht“ | Portal steht oder antwortet nicht | wie „Das Portal ist nicht erreichbar“ |
| Alarm bleibt nach dem Entfernen einer Adresse stehen | letzter Stand bleibt bis zu 7 Tage | quittieren |
| Von Hand geänderte Konfiguration von Prometheus ist wieder weg | Das Portal schreibt sie beim Abgleich neu | Änderungen im Portal vornehmen, nicht in den Dateien |

## Backup

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Seite Info zeigt beim Backup einen Fehler oder einen alten Lauf | Ordner nicht beschreibbar, Datenträger voll | Ordner unter **Verwaltung → Betrieb**, Abschnitt „Backup“, und freien Platz prüfen; `infraportal backup` von Hand zeigt die Meldung |
| Backups fehlen am zweiten Ort | Der Kopierjob läuft nicht oder wertet den Rückgabewert von `robocopy` falsch | Kapitel „Betrieb“, „Backups auf eine Freigabe kopieren“ |
| Backup lässt sich nicht einspielen: Portal lehnt die Datenbank ab | Backup stammt von einer neueren Version | die Version des Backups oder eine neuere installieren |
| Update unter Windows bricht ab, bisherige Version läuft weiter | Die Sicherung vor dem Update ist gescheitert | Meldung des Installers lesen, Platz und Rechte prüfen; `-SkipBackup` nur bewusst |

## Leistung

| Anzeichen | Wahrscheinliche Ursache | Was tun |
|---|---|---|
| Seite Info warnt vor der SQLite-Version | Geladen ist eine ältere SQLite als die, die das Paket mitbringt | das unveränderte Paket bzw. Image der Version verwenden |
| Uploads scheitern am Proxy | Grenzwert des Proxys kleiner als der des Portals | Grenzwert des Proxys anpassen (Kapitel „Installation und Update unter Docker“, „Reverse Proxy“) |
| Zeitüberschreitung bei langen Abrufen (Windows) | Zeitgrenze von ARR | Der Installer setzt mindestens 90 Sekunden; eigene, kleinere Werte zurücknehmen |

## Wenn nichts davon passt

Portal neu starten, Protokoll ab dem Start lesen, `infraportal check` ausführen. Hilft das nicht:
Zustand sichern wie oben und den Fall mit Version, Variante und Protokollausschnitt an die
Entwicklung melden. Bis zur Klärung ist der Rückweg auf den Stand des letzten Backups möglich
(Kapitel „Notfall und Wiederanlauf“); er kostet die Änderungen seit diesem Backup.
