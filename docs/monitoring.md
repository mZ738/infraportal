# Monitoring

Seit 3.0.0. Das Portal liefert **Prometheus** und **Alertmanager** mit und ist deren einzige
Oberfläche zum Bedienen (Anwendung **Monitoring**); seit 3.38.0 auf Wunsch dazu **Grafana** zum
Ansehen (Abschnitt „Grafana im Bündel“). Alle Benachrichtigungen laufen über den Alertmanager: Alarme
aus den Prüfungen der Server, freier Platz und Prognose der Laufwerke, Patch-Stand, ablaufende
Zertifikate des Inventars und Zertifikatswechsel überwachter Adressen.  Seit 3.44.0 hinterlegt jeder Benutzer eigene
Ziele und abonniert Bereiche oder einzelne Einträge: [benachrichtigungen.md](benachrichtigungen.md).

## So hängt es zusammen

| Teil | Aufgabe |
|---|---|
| Portal | stellt die Messwerte unter `/api/v1/monitoring/metrics` bereit, schreibt die Konfiguration von Prometheus und Alertmanager, zeigt Alarme, Wartung, Ziele und Zustand |
| Prometheus | fragt das Portal jede Minute ab, wertet die Alarmregeln aus, hält 40 Tage Verlauf |
| Alertmanager | bündelt, unterdrückt, erinnert und verschickt E-Mail, Teams und Webhook |

- **Docker:** zwei weitere Container im selben Compose-Projekt, nur im Netz `apps` erreichbar. Das
  Volume `monitoring-config` teilen sich alle drei; das Portal schreibt, die beiden lesen.
- **Windows/IIS:** die offiziellen Windows-Programme im Paket, als Aufgaben der Aufgabenplanung
  `infraportal-prometheus` und `infraportal-alertmanager` unter „Lokaler Dienst“, nur auf
  `127.0.0.1` (Ports 9090 und 9093). Konfiguration unter `…\infraportal\monitoring`, Daten unter
  `…\infraportal\monitoring-daten`.
- Prometheus und Alertmanager sind nur lokal erreichbar; bedient wird über das Portal.
  Prometheus verlangt seit 3.3.0 eine Anmeldung und lässt sich für Grafana über HTTPS öffnen
  (nächster Abschnitt). Der Alertmanager hat keine eigene Anmeldung und bleibt intern.

Wo das Bündel liegt, setzt die Installation in der Umgebung bzw. `portal.env`:
`MONITORING_CONFIG_DIR`, `MONITORING_PROMETHEUS_URL`, `MONITORING_ALERTMANAGER_URL`,
`MONITORING_SCRAPE_URL`. Fehlt einer der vier Werte, bleibt das Monitoring aus und die Anwendung
sagt das.

## Prometheus für Grafana (seit 3.3.0)

Ein Grafana, auch ein außerhalb betriebenes, kann das Prometheus des Portals direkt abfragen:
über HTTPS mit dem Zertifikat des Portals, auf einem eigenen Port, mit Anmeldung.

| Was | Wert |
|---|---|
| Adresse | `https://<Name des Portals>:<Port>` |
| Anmeldung | Basic Auth, Benutzer `token`, Passwort das Lese-Token des Portals: ein API-Token der Art „nur lesen“ für die Anwendung Monitoring (Seite API → Tokens, siehe [api.md](api.md)) |
| Erlaubt | nur lesende Abfragen (Liste unten) |

- **Anmeldung:** Prometheus prüft sie selbst (`prometheus/web.yml`, vom Portal geschrieben). Dort
  stehen nur bcrypt-Hashes, nie ein Passwort. Zwei Benutzer: `token` für alle, die lesen, und
  `portal` für die eigenen Aufrufe des Portals (Passwort erzeugt das Portal, Datei
  `secrets/prometheus-password`). Ohne Lese-Token gibt es den Benutzer `token` nicht. Gibt es
  mehrere solche Tokens, gilt das älteste, das weder gesperrt noch abgelaufen ist (seit 4.0.0;
  bis 3.x war es `API_READ_TOKEN`, das beim Update übernommen wird).
- **Token wechseln:** Ein neues Lese-Token gilt nach dem nächsten Abgleich auch für Prometheus
  (spätestens nach `MONITORING_SYNC_MINUTES`, sofort mit „Jetzt abgleichen“).
- **Grenze:** bcrypt prüft höchstens 72 Zeichen. Ein längeres Lese-Token nimmt das Portal für
  Prometheus nicht; die Seite „Zustand“ nennt das als Hinweis.
- **Nur lesend:** Prometheus kennt keine Lese-Rolle. Wer angemeldet ist, dürfte es auch neu laden
  oder beenden (`/-/reload`, `/-/quit`). Deshalb lässt der vorgeschaltete Webserver nur diese
  Adressen durch, alles andere beantwortet er mit 404:

  ```
  ^api/v1/(query|query_range|query_exemplars|format_query|parse_query|labels|label/[^/]+/values|series|metadata|rules|alerts|targets|status/buildinfo)$
  ```

- **Windows/IIS:** `install.ps1` legt die Website `<SiteName>-prometheus` an: derselbe Name und
  dasselbe Zertifikat wie das Portal, der private Schlüssel bleibt im Zertifikatsspeicher. Dazu
  eine Firewall-Regel für den Port. **Seit 3.4.1 ohne Angabe immer auf Port 9443**, bei jeder
  Installation und jedem Update (in 3.3.0 und 3.4.0 nur mit `-PrometheusPort <Port>`). Ein
  anderer Port: `-PrometheusPort <Port>` oder `PrometheusPort` in der Konfigurationsdatei;
  `-PrometheusPort 0` schaltet es ab und entfernt Website und Regel. Lässt es sich nicht
  einrichten (das Portal hat keine HTTPS-Bindung, der Port ist belegt), warnt `install.ps1` und
  läuft weiter. Nach einem Zertifikatswechsel des Portals `install.ps1` erneut ausführen: Die
  zweite Website übernimmt das Zertifikat dabei.
- **Docker:** Das Zertifikat hält der vorgeschaltete Proxy. Er bekommt einen zweiten Eingang auf
  dem gewünschten Port, leitet die Adressen der Liste an `prometheus:9090` im Netz `apps` weiter
  und weist alles andere ab. Die Anmeldung reicht er unverändert durch.

### Datenquelle in Grafana

Connections → Data sources → Add data source → **Prometheus**. Die Alarmzustände (`ALERTS`) und
alle Reihen `portal_*` stehen danach bereit.

| Abschnitt | Einstellung | Wert |
|---|---|---|
| Connection | Prometheus server URL | `https://<Name des Portals>:<Port>` |
| Authentication | Authentication method | **Basic authentication**, User `token`, Password das Lese-Token des Portals |
| Authentication | TLS settings | nichts ankreuzen; stammt das Zertifikat von einer eigenen CA, „Add self-signed certificate“ mit dem CA-Zertifikat. „Skip TLS certificate validation“ bleibt aus |
| Alerting | Manage alerts via Alerting UI | **aus**: Alarme verwaltet das Portal, Grafana kann an diesem Prometheus nichts ändern |
| Alerting | Allow as recording rules target | **aus**: bräuchte Schreibzugriff, den der Port nicht durchlässt |
| Interval behaviour | Scrape interval | **`1m`** (Vorgabe `15s`): Prometheus fragt das Portal einmal je Minute ab. Mit `15s` rechnet Grafana Verläufe zu fein und zeigt Lücken |
| Interval behaviour | Query timeout | `60s` (Vorgabe) |
| Query editor | Default editor | nach Geschmack: „Builder“ zum Zusammenklicken, „Code“ für fertige Abfragen |
| Query editor | Disable metrics lookup | aus (Vorgabe) |
| Performance | Prometheus type | **Prometheus**, dazu die höchste angebotene Version (das Bündel bringt Prometheus 3 mit) |
| Performance | Cache level | `Low` (Vorgabe): die Werte ändern sich jede Minute |
| Performance | Incremental querying (beta) | aus (Vorgabe) |
| Performance | Disable recording rules (beta) | aus (Vorgabe); das Portal nutzt keine |
| Other | Custom query parameters | leer |
| Other | HTTP method | `POST` (Vorgabe) |
| Other | Series limit | `40000` (Vorgabe) |
| Other | Use series endpoint | aus (Vorgabe) |

Zu ändern sind damit nur die Adresse, die Anmeldung und **Scrape interval auf `1m`**. „Save &
test“ meldet danach Erfolg. Meldet es 401, stimmt das
Lese-Token nicht (oder es ist länger als 72 Zeichen, siehe oben); 404 heißt, die Adresse trägt
einen Pfad, der nicht durchgelassen wird (die URL endet am Port, ohne `/api/v1`).

Fertige Dashboards für diese Datenquelle (seit 3.4.0): [deploy/grafana/](../deploy/grafana/README.md).
Seit 3.38.0 lassen sich Datenquelle und Dashboards dort auch per Provisioning einbinden; dann
entfällt diese Tabelle, und ein Update des Portals bringt die Dashboards ohne Import mit.

## Grafana im Bündel (seit 3.38.0)

Das Portal liefert Grafana OSS mit, richtet es ein und meldet an.

| Was | Wie |
|---|---|
| Öffnen | Anwendung Monitoring, Knopf **Grafana** (neuer Tab). Zugang hat, wer die Anwendung Monitoring sehen darf |
| Anmeldung | über das Portal, ohne zweites Passwort (OAuth 2.0 mit PKCE; das Portal ist der Anbieter). Anmeldeformular und anonymer Zugang sind aus |
| Rolle | jede Person **Viewer**: Dashboards und Alarme ansehen, nichts ändern. Quittieren und Wartung bleiben im Portal, mit Änderungsprotokoll |
| Dashboards | die zwölf des Portals (seit 3.41.0 mit „Lizenzen und Zugänge“) im Ordner „Infrastruktur-Portal“, schreibgeschützt; kommen mit jedem Update |
| Datenquellen | „Infrastruktur-Portal“ (Prometheus) und „Alertmanager“, beide vom Portal angelegt und nicht änderbar |
| Alarme | Alerting → Active notifications bzw. Silences, oben „Alertmanager“ wählen; direkt: `<Grafana>/alerting/groups?alertmanager=Alertmanager` (der Name der Datenquelle, nicht die uid) |
| Sitzung | endet wie die des Portals (`SESSION_IDLE_MINUTES`, `SESSION_TTL_HOURS`); danach meldet der Knopf neu an. Abmelden in Grafana führt zurück ins Portal |

**Was das Portal schreibt** (unter `MONITORING_CONFIG_DIR/grafana`): `grafana.ini`, die
Datenquellen und den Dashboard-Ordner unter `provisioning/`, die Dashboards unter `dashboards/`.
Unter `secrets/` liegen das Kennwort des Grafana-Admins, Grafanas Schlüssel und das Secret der
Anmeldung; Grafana liest sie über `$__file{…}`. Dashboards liest Grafana jede Minute neu, die
Datenquellen lässt das Portal neu laden. **`grafana.ini` liest Grafana nur beim Start:** Ist sie
neuer als der Start, steht unter Zustand „Neustart nötig“.

**Voraussetzungen:** `BASE_URL` im Portal (Grafana schickt den Browser zur Anmeldung dorthin) und
HTTPS vor Grafana (das Sitzungs-Cookie ist `secure`).

- **Docker:** in `.env` `COMPOSE_PROFILES=grafana` und `GRAFANA_PUBLIC_URL` setzen,
  `docker compose up -d`. Als Unterseite (seit 3.39.0) `https://<Portal>/grafana`: Der Proxy reicht
  `/grafana/` unverändert an `127.0.0.1:3000` weiter. Sonst `https://<Name>[:<Port>]` mit eigenem
  Eingang am Proxy (`GRAFANA_PORT` ändert den Port am Host). WebSockets
  braucht es nicht: Grafana Live ist aus. Neustart nach einer geänderten `grafana.ini`:
  `docker compose restart grafana`.
- **Windows/IIS:** `install.ps1` legt die Aufgabe `infraportal-grafana` (127.0.0.1:3000) an und
  macht Grafana seit 3.39.0 zur **Unterseite** `https://<HostName>/grafana/` der Website des Portals
  (Regel in deren `web.config`); kein weiterer Port, keine Firewall-Regel. Eine Website auf Port
  3443 von 3.38 entfernt das Update samt Regel. Daten unter
  `…\infraportal\monitoring-daten\grafana`. Eigener Port wie bis 3.38: `-GrafanaPort <Port>`;
  `-GrafanaPort 0` schaltet Grafana ab und entfernt Aufgabe, Website und Regel. Ohne HTTPS am Portal richtet `install.ps1` Grafana nicht ein. Neustart:
  `Stop-ScheduledTask infraportal-grafana; Start-ScheduledTask infraportal-grafana`.
- **Notfall:** Das Kennwort des Grafana-Admins (Konto `infraportal-admin`; bis 3.38.0 `admin`, das Portal benennt es um) steht in `secrets/grafana-admin-password`. Es
  gilt nur für Grafanas API (Basic Auth); das Anmeldeformular ist aus. Das Portal nutzt es, um die
  Datenquellen neu zu laden und den Start von Grafana zu lesen.

**Grenzen:** Die Anmeldung über das Portal gibt es nur für das mitgelieferte Grafana. Ein
vorhandenes Grafana außerhalb bindet die Dashboards wie oben beschrieben ein.

## Die Anwendung Monitoring

| Seite | Inhalt |
|---|---|
| Alarme | offene Alarme nach Schweregrad, seit 5.0.0 mit Filtern und Aktionen für mehrere Alarme (siehe „Alarme filtern und gemeinsam bearbeiten“ unten); **Quittieren** legt eine Stummschaltung genau für diesen Alarm an (1 Stunde bis 30 Tage oder unbegrenzt; der Grund ist freiwillig, bei „unbegrenzt“ Pflicht. Unbegrenzt gilt, bis jemand die Stummschaltung aufhebt; im Alertmanager sind das zehn Jahre). Seit 3.55.0 stehen quittierte Alarme nicht mehr hier, sondern unter „Quittiert“; die Seite nennt ihre Zahl. **Spalte „Seit“** (seit 3.63.0): Bei „Unerwarteter Neustart“ und „Geplante Aufgabe fehlgeschlagen“ steht dort der Zeitpunkt des Ereignisses, mit dem Zusatz „Zeitpunkt des Ereignisses“; bei allen anderen der früheste Beginn des Alarms, den das Portal gesehen hat. Das Portal liest die aktiven Alarme dafür jede Minute und merkt sich den Beginn je Alarm (Name und Labels). Prometheus und der Alertmanager lassen einen Alarm nach einem Neustart neu beginnen, etwa beim Update des Portals; „Seit“ bleibt dann beim ersten Beginn und nennt darunter „im Alertmanager neu seit …“. Als beendet gilt ein Alarm, wenn er 60 Minuten nicht mehr aktiv war; beginnt er früher wieder, behält er seinen ersten Beginn. Für Alarme, die vor 3.63.0 begannen, kennt das Portal nur den Beginn, den der Alertmanager beim Update noch nannte |
| Quittiert (seit 3.55.0) | Alarme mit Stummschaltung, seit 5.0.0 mit denselben Filtern wie „Alarme“: Stufe, Alarm, Server, seit wann, quittiert von, bis, Grund. **Wieder öffnen** hebt die Stummschaltung auf, der Alarm steht dann wieder unter „Alarme“ und wird gemeldet. Auch Alarme eines Servers in Wartung stehen hier; der Grund zeigt, welche Stummschaltung greift. Seit 4.7.0 stehen bei Einschränkung auf Teams nur die Stummschaltungen dabei, die den Benutzer betreffen (siehe unten). Seit 3.57.0: **Grund ändern** (auch unter „Wartung“) ersetzt nur den Text, Dauer und Geltung bleiben; `#`-Verweise im Grund, etwa `#tasks/12` für die Aufgabe, an der die Meldung hängt, erscheinen als Link, und das Ziel listet die aktive Quittierung unter „Weitere Einträge, die hierauf verweisen“ ([aufgaben.md](aufgaben.md#verweise-in-notizen-anderer-anwendungen)) |
| Erreichbarkeit (seit 3.9.0) | `/monitoring/probes`: jede Prüfung des Blackbox Exporters mit letztem Ergebnis und Dauer (siehe „Erreichbarkeit“ unten) |
| Gemeldete Prüfungen (bis 3.48.0 „Push-Prüfungen“) | von Skripten per API gemeldete Prüfungen mit Stand, Text, Team, letzter Meldung und „veraltet“; löschen (seit 3.42.0); Seite je Prüfung mit Team (seit 3.45.0) |
| Verfügbarkeit (seit 3.11.0) | `/monitoring/availability`: Anteil erfolgreicher Heartbeats je Server und Monat, mit Ausfall und Wartung, als CSV (siehe „Verfügbarkeit“ unten) |
| Runbooks (seit 3.66.0) | Anleitung je Alarmart, je Server abweichend (siehe unten) |
| Wartung | Wartung für einen Server einplanen (Beginn, Dauer, Grund), Stummschaltungen ansehen und aufheben; seit 3.66.0 auch **Wartungsfenster**, die sich wiederholen; seit 4.6.0 beides auch für **alle Server** oder **ein Team** (siehe unten) |
| Ziele | E-Mail, Teams (Workflow) und Webhook anlegen, ändern, löschen (mit Bestätigung), **Testnachricht senden** |
| Zustand | letzter Abgleich, Fehler, Prometheus (Version, Konfiguration geladen, Abfrage des Portals), Alertmanager (Version, Startzeit); „Jetzt abgleichen“ |

### Alarme filtern und gemeinsam bearbeiten (seit 5.0.0)

**Filter:** Stufe, Alarmart, Server, Team, „In Arbeit bei“ (niemand, mir, anderen) und eine
Suche über Alarmtext, Hinweis, Alarmart und Server (alle Wörter müssen vorkommen). Sie stehen in
der Adresse, also in Lesezeichen und Links: `/monitoring/?team=Basis&severity=critical`. Weitere
Namen: `q`, `alertname`, `server`, `claim` (`none`, `me`, `others`). Die Auswahllisten enthalten
nur, was in den sichtbaren Alarmen vorkommt.

**Folgealarme:** Passt nur ein Folgealarm zum Filter, bleibt seine Ursache als Zeile stehen
(„Ursache eines Treffers“, aufgeklappt, Treffer zuerst). Einen Haken hat sie dann nicht: „Alle“
trifft nur, was zum Filter passt.

**Mehrere auf einmal:** Mit der Rolle „Benutzer“ trägt jede Zeile einen Haken; der Haken im Kopf
wählt alle gezeigten. Darüber erscheint die Leiste mit Grund, Dauer und den Aktionen:

| Aktion | Regeln |
|---|---|
| Quittieren | ein Grund und eine Dauer für alle; „unbegrenzt“ verlangt einen Grund. Folgealarme unter einer Ursache werden nicht mitquittiert |
| Ich kümmere mich | Hat schon jemand anderes einen der Alarme, zeigt das Portal zuerst, wer. Danach übernimmt man alle oder nimmt nur die freien an |
| Abgeben | nur Alarme, die man selbst hat |
| Als geklärt markieren | nur unerwartete Neustarts, geplante Aufgaben, Automic-Fehlläufe und Änderungen an AD-Gruppen. Verlangt für jeden Alarm die Rolle „Benutzer“ in der Anwendung des Befunds |

- Jeder Alarm läuft für sich. Was nicht geht (nicht mehr aktiv, Rolle fehlt, Alertmanager
  antwortet mit einem Fehler), bleibt unverändert und steht danach mit Grund auf der Seite
  „Ergebnis“; die übrigen sind erledigt.
- Höchstens 100 Alarme je Aktion: Je Alarm geht ein Aufruf an den Alertmanager oder eine
  Auswertung der Anwendung. Nach 30 Sekunden beginnt kein weiterer Alarm mehr.
- Im Änderungsprotokoll steht je Alarm ein Eintrag wie bei einer einzelnen Aktion.
- Die Ziele bekommen einen Hinweis für alle Alarme zusammen (siehe
  [unten](#ich-kümmere-mich-und-hinweise-an-die-ziele-seit-3630)).

**Neuladen:** Die Seite lädt jede Minute neu und behält den Filter. Solange ein Haken gesetzt oder
ein Grund angefangen ist, wartet sie und sagt das. Ohne JavaScript lädt sie immer.

## Erreichbarkeit (seit 3.9.0)

Der Blackbox Exporter des Bündels prüft jede Minute die Server mit Inventarisierung
„automatisch“. Was er prüft, steht im Portal; es schreibt ihm Ziele und Module.

| Prüfung | Was | Alarm |
|---|---|---|
| **Heartbeat** | Verbindung zum Port der Abfrage: WinRM (`INVENTORY_PORT`) bzw. SSH (`INVENTORY_SSH_PORT`). Läuft für jeden Server auf „automatisch“, ohne Eintrag | `ServerNichtErreichbar`, kritisch nach 3 Minuten |
| **Port (TCP)** | frei wählbare Ports des Servers | `PortNichtErreichbar`, kritisch nach 3 Minuten |
| **HTTP(S)** | eine Adresse: Status 2xx oder die erwarteten Codes, wahlweise ein Text, der vorkommen, und einer, der fehlen muss; Weiterleitungen folgt die Prüfung, bei HTTPS mit gültigem Zertifikat – beides abschaltbar (seit 3.64.0, siehe unten) | `HttpPruefungScheitert`, kritisch nach 3 Minuten; `HttpLangsam`, Warnung, wenn die Antwort 5 Minuten lang über 2 Sekunden braucht; `HttpZertifikatLaeuftAb`, Warnung unter 20 Tagen, kritisch unter 3 |
| **Ping** | ICMP | `PingFehlt`, nur Warnung: Ein gesperrtes ICMP meldet keinen Server als ausgefallen |

- **Eintragen:** auf der Serverseite in „Server / Systeme“, Abschnitt „Erreichbarkeit“ (Port,
  Adresse mit Bedingungen, Ping), höchstens 20 je Server. Schreiben darf, wer in der Anwendung
  Monitoring „Benutzer“ ist. Die Seite **Erreichbarkeit** der Anwendung Monitoring zeigt jede
  Prüfung mit letztem Ergebnis und Dauer.
- **Erlaubte Netze:** Geprüft wird nur, was die erlaubten Netze zulassen (private Adressen,
  dazu `INVENTORY_ALLOWED_NETWORKS` und `MONITOR_ALLOWED_NETWORKS`). Ein Server, dessen
  gemeldete Adressen nicht alle erlaubt sind, bekommt keine Prüfung; eine HTTP-Adresse, deren
  Name sich nicht auflösen lässt oder nach außen zeigt, wird nicht angenommen.
- **Unterdrückung:** Ist der Heartbeat eines Servers rot, bleiben seine übrigen Alarme still.
  „Hängt ab von“ auf der Serverseite nennt den Server davor (Hypervisor, Gateway): Fällt der
  aus, bleiben die Alarme der abhängigen Server still, seit 3.67.0 alle (Laufwerke, Dienste,
  Aufgaben …), nicht nur die der Erreichbarkeit, und über die ganze Kette: Fällt das Gateway vor
  dem Hypervisor aus, schweigen auch die Server auf dem Hypervisor.
  Seit 3.69.0 hängen auch **SAP-Systeme** von den Servern ihrer HANA-Datenbanken ab: Fällt
  einer davon oder ein Server in seiner Kette aus, schweigen alle Alarme des SAP-Systems (Label
  `sid`). Welcher Server dazugehört, zeigt Server / Systeme → Abhängigkeiten
  ([systeme.md](systeme.md)).
- **Folgealarme unter der Ursache** (seit 3.67.0): Die Alarmliste zeigt unterdrückte Alarme
  nicht mehr nur als Zahl, sondern eingeklappt unter dem Alarm, der sie auslöst („3 Folgealarme
  – still, solange die Ursache besteht“). Ist die Ursache selbst unterdrückt, hängen sie unter
  der obersten sichtbaren Ursache. Ist die Ursache quittiert oder schon beendet, steht der
  Folgealarm einzeln mit dem Zustand „unterdrückt“ in der Liste. „Alle einzeln zeigen“ listet
  wie bisher alles untereinander. Folgealarme schickt der Alertmanager nicht.
- **Flattern:** Wechselt eine Prüfung in 30 Minuten mindestens viermal, meldet
  `PruefungFlattert` eine Warnung.
- **Unbekannt statt ausgefallen:** Antwortet der Blackbox Exporter selbst nicht, meldet
  `PrueferNichtErreichbar` eine Warnung; ein Ausfall des Servers ist das nicht.
- **Wartung:** Geplante Arbeiten trägt man wie bisher unter „Wartung“ ein; das gilt auch für
  diese Alarme.
- **Wer prüft:** Docker: der Container `blackbox`. Windows: die Aufgabe `infraportal-blackbox`
  unter „LOKALER DIENST“ auf `127.0.0.1:9115`. Ping braucht in beiden Fällen keine
  zusätzlichen Rechte.
- **Messwerte:** `probe_success`, `probe_duration_seconds` und die übrigen Reihen des Blackbox
  Exporters mit den Labels `server`, `server_id`, `check` (`heartbeat`, `port`, `http`,
  `ping`), `probe` und gegebenenfalls `parent`.

### Bedingungen der HTTP(S)-Prüfung und „Testen“ (seit 3.64.0)

Unter der Adresse stehen im Formular die Bedingungen; alle sind optional, die Vorgaben ergeben
die Prüfung von vorher.

| Feld | Bedeutung | Beispiel |
|---|---|---|
| Erwartete Statuscodes | dreistellige Codes oder Klassen, durch Komma getrennt, höchstens 10; leer heißt 2xx | `200,401` für eine Seite mit Anmeldung, `3xx` für eine Weiterleitung |
| Muss vorkommen | Text, der in der Antwort stehen muss (bisher „Suchwort“) | `OK` |
| Darf nicht vorkommen | Text, der nicht in der Antwort stehen darf | `Fehler`, `Wartungsmodus` |
| Weiterleitungen nicht folgen | Die Antwort der Adresse selbst zählt; nur so lässt sich `301`/`302` erwarten | Startseite leitet nach `/login` |
| Zertifikat nicht prüfen | für interne Seiten mit eigenem Zertifikat; der Ablauf des Zertifikats wird weiter gemeldet (`HttpZertifikatLaeuftAb`) | Gerät mit selbst signiertem Zertifikat |

- **Texte** gelten wörtlich, mit Groß- und Kleinschreibung, in den ersten 1 MiB der Antwort
  (Sammelskripte; der Blackbox Exporter liest die ganze Antwort). Derselbe Text kann nicht
  zugleich vorkommen und fehlen müssen.
- **Testen:** Der Knopf neben „Anlegen“ ruft die Adresse einmal ab und sagt, ob die Prüfung so
  **alarmieren würde** und warum (Status, Texte, Weiterleitung, Zertifikat), dazu Dauer und
  Zertifikat mit Ablaufdatum. Gespeichert wird dabei nichts; „So anlegen“ übernimmt die Eingabe.
  Eingetragene HTTP(S)-Prüfungen haben in der Tabelle denselben Knopf. Testen darf, wer
  anlegen darf.
- **Vom Portal aus:** Getestet wird vom Portal selbst, ohne Proxy, höchstens 10 Sekunden, nur
  in den erlaubten Netzen, auch bei jeder Weiterleitung. Der Blackbox Exporter (unter Docker
  ein eigener Container) oder bei Servern auf „extern“ der Zulieferer kann anderes sehen, etwa
  wegen Namensauflösung, Firewall oder vertrauenswürdiger Zertifizierungsstellen.
- **Hinweise ohne Alarm der Prüfung:** Antwortet die Seite langsamer als 2 Sekunden, nennt das
  Ergebnis `HttpLangsam`; läuft das Zertifikat in weniger als 20 Tagen ab,
  `HttpZertifikatLaeuftAb`.
- **Blackbox Exporter:** Jede Prüfung mit eigener Bedingung bekommt ein eigenes Modul
  (`http_keyword_<id>`, der Name aus 3.9.0 bleibt): `valid_status_codes`,
  `fail_if_body_not_matches_regexp`, `fail_if_body_matches_regexp`, `follow_redirects: false`,
  `tls_config.insecure_skip_verify: true`. Geprüft mit Blackbox Exporter v0.30.0.

### Server auf „extern“: der Zulieferer prüft (seit 3.10.0)

Server mit Inventarisierung „extern“ erreicht das Portal nicht selbst. Für sie prüft der
**Zulieferer**: der Verwaltungsrechner, auf dem das Sammelskript läuft. Mit dem Schalter
`-Heartbeat` (Windows) bzw. `--heartbeat` (Linux) holt es seine Prüfaufträge vom Portal, prüft
und meldet die Ergebnisse.

```powershell
.\system-abfrage.ps1 -Heartbeat -PortalUrl https://portal.example.org -TokenFile .\token.txt
```

```sh
python3 linux-abfrage.py --heartbeat --portal-url https://portal.example.org --token-file token.txt
```

- **Einrichten:** als eigene geplante Aufgabe bzw. Cron-Eintrag **jede Minute**, neben der
  vollen Abfrage und dem kurzen Lauf. Der Heartbeat-Lauf braucht nur sein API-Token und das Netz zu
  den Servern, kein Konto auf ihnen.
- **Was geprüft wird:** dasselbe wie bei „automatisch“: der Heartbeat auf den Port der Abfrage
  ohne Eintrag, dazu die auf der Serverseite eingetragenen Ports, Adressen und Ping. Die
  Prüfaufträge enthalten nur Ziele, keine Zugangsdaten.
- **Bedingungen der HTTP(S)-Prüfung** (seit 3.64.0): Die Aufträge tragen zusätzlich
  `status_codes`, `absent`, `follow_redirects` und `verify_tls`. Sie wirken erst mit den
  Sammelskripten ab 3.64.0; ältere Skripte prüfen weiter Status 2xx und das Suchwort. Die
  Skripte also mit dem Portal neu verteilen. Das Windows-Skript übersetzt für „Zertifikat
  nicht prüfen“ einen kleinen C#-Typ (`Add-Type`); geprüft unter Windows PowerShell 5.1 und
  PowerShell 7.
- **Dieselben Alarme:** Die Ergebnisse stehen als `portal_probe_success` in den Messwerten des
  Portals, mit denselben Labels wie beim Blackbox Exporter und zusätzlich `collector`. Die
  Regeln (`ServerNichtErreichbar` usw.) decken beide Wege ab.
- **Zuordnung:** Ein Server gehört dem Zulieferer, der zuerst für ihn meldet (Heartbeat oder
  Meldung des Servers, Feld `collector`). Nur der bekommt ihn als Auftrag. Meldet ein anderer
  denselben Server, wird das angenommen; die Zuordnung bleibt.
- **Ohne Verbindung zum Portal** (seit 3.34.0): Erreicht der Rechner, der prüft, das Portal
  nicht, laufen Aufträge und Ergebnisse über einen zweiten Rechner, als Ausgabe eines Skripts:
  [uebergabe.md](uebergabe.md).
- **Takt** (seit 3.34.0): `MONITORING_HEARTBEAT_MINUTES` (Verwaltung → Monitoring, Vorgabe 1,
  1 bis 60) nennt, wie oft externe Zulieferer melden. Daraus folgt die Frist im nächsten Punkt:
  drei Läufe plus eine Minute, bei 5 also 16 Minuten. Die Prüfungen des Bündels bleiben bei
  einer Minute.
- **Zulieferer meldet nicht:** Bleibt die Meldung eines Zulieferers vier Minuten aus (drei
  Läufe und etwas Spiel), zählen seine Ergebnisse nicht mehr, und der Alarm
  `ZuliefererMeldetNicht` (kritisch) steht an. Er unterdrückt die Alarme der Erreichbarkeit
  seiner Server: Ihr Zustand ist dann unbekannt, nicht „ausgefallen“. Ihre übrigen Alarme
  (Laufwerke, Dienste usw.) bleiben.
- **Rückfall auf dem Zulieferer:** Erreicht das Skript das Portal nicht, endet es mit Ergebnis
  3, schreibt den Grund nach `heartbeat-fehler.txt` im Ausgabeordner und, wenn es darf, einen
  Fehler ins Anwendungsprotokoll (Windows, Quelle „InfraportalHeartbeat“, Ereignis 900) bzw.
  ins Syslog (Linux). Nach dem nächsten gelungenen Lauf ist die Datei wieder weg.
- **Grenze:** Der Name des Zulieferers ist eine Angabe des Skripts und nicht geprüft. Wer
  ein API-Token mit Schreibrecht für Server / Systeme hat, kann für jeden Server melden; das ist derselbe Stand wie bei den Meldungen
  der Server.
- Die Seite „Erreichbarkeit“ zeigt die Ergebnisse beider Wege und darunter die Zulieferer mit
  ihrer letzten Meldung.

## Gemeldete Prüfungen (seit 3.42.0)

Für alles, was nur ein Skript beurteilen kann, etwa ob ein geplanter Lauf erfolgreich war: Das
Skript meldet den Stand per API, das Portal merkt sich je Name den letzten und alarmiert.

`POST /api/v1/monitoring/checks` (braucht ein API-Token mit Schreibrecht für Monitoring):

```json
{
  "collector": "verwaltung01.firma.example",
  "checks": [
    {"name": "Lauf Mandant 1", "status": "ok", "message": "Exit-Code 0", "interval_minutes": 360},
    {"name": "Lauf Mandant 2", "status": "critical", "message": "kein aktuelles Protokoll"}
  ]
}
```

- `collector`: Name des meldenden Rechners (wie beim Zulieferer, am besten der FQDN).
- `name`: Schlüssel der Prüfung, höchstens 200 Zeichen, Groß- und Kleinschreibung egal. Die
  erste Meldung legt die Prüfung an.
- `status`: `ok`, `warning` oder `critical`; `message` optional, höchstens 500 Zeichen.
- `interval_minutes` optional: erwarteter Abstand bis zur nächsten Meldung; ohne gilt
  „Gemeldete Prüfungen melden sich alle“ (`MONITORING_PUSH_INTERVAL_MINUTES`, Vorgabe 1440).
- `team` optional (seit 3.45.0): Team der Prüfung, höchstens 200 Zeichen. Es gilt bei jeder
  Meldung, die es mitschickt.
- Höchstens 1 MB und 500 Prüfungen je Aufruf. Antwort mit `added`, `updated` und
  `default_interval_minutes`; ein Fehler nennt das Feld (HTTP 422).

**Alarme:** `PruefungMeldetFehler` mit dem gemeldeten Stand als Schweregrad (Warnung bzw.
kritisch) und dem Text; Entwarnung mit der nächsten Meldung `ok`. `PruefungVeraltet` (kritisch),
wenn die Meldung das Anderthalbfache des erwarteten Abstands ausbleibt: Ein verspäteter Lauf ist
noch kein Alarm, ein ausgefallener schon. Ändert sich der Text einer fehlschlagenden Prüfung,
beginnt ein neuer Alarm (der Text ist ein Label).

Die Seite **Gemeldete Prüfungen** (bis 3.48.0 „Push-Prüfungen“) zeigt Befunde zuerst, mit Stand, Text, letzter Meldung, „seit“ (wann
der Stand begann), Abstand und meldendem Rechner. Löschen (Rolle „Benutzer“) entfernt die Prüfung
samt Alarm; meldet das Skript sie weiter, entsteht sie neu. `GET /api/v1/monitoring/checks` liefert
dieselbe Liste (Lese-Token genügt). Messwerte: `portal_push_check_problem` (nur warning/critical,
Labels `id`, `name`, `collector`, `status`, `message`), `portal_push_check_stale_minutes` (nur
veraltete, Label `expected`) und `portal_push_checks` (Zahl je `state`); die ersten beiden tragen
seit 3.45.0 `sachgebiet`, wenn die Prüfung eins hat.

**Team** (seit 3.45.0): Bestimmt, wer die Prüfung sieht, wenn Benutzer auf Teams
eingeschränkt sind.
Es kommt aus `team` in der Meldung; fehlt das, bekommt eine neue Prüfung es aus den Regeln unter
Verwaltung → Monitoring → „Gemeldete Prüfungen: Team nach Name“ (`MONITORING_PUSH_TEAM_RULES`, eine
Regel „Muster = Team“ je Zeile, `*` für beliebigen Text, die erste passende gilt). Spätere
Meldungen ohne `team` ändern es nicht. Ein Klick auf den Namen öffnet die Seite der Prüfung; dort
setzt es ein Benutzer mit der Rolle „Benutzer“ von Hand (Pflicht, im Änderungsprotokoll „Gemeldete Prüfung:
Team setzen“). Schickt das Skript ein anderes `team`, gilt mit der nächsten Meldung wieder
dieses.

**Suche und Verweise:** Die [Suche](suche.md) findet eine gemeldete Prüfung nach Name,
meldendem Rechner und Team. In Aufgaben und Notizen verweist `#monitoring/push/12` auf
sie ([aufgaben.md](aufgaben.md#verweise-mit-)); ihre Seite zeigt „Aufgaben, die hierauf
verweisen“ mit dem Knopf „Aufgabe anlegen“. Die Nummer bleibt, solange die Prüfung besteht:
Wird sie gelöscht und meldet das Skript weiter, entsteht sie mit neuer Nummer, und alte
Verweise bleiben Text. Alarme, Stummschaltungen, Wartungsfenster und Ziele sind weder in der
Suche noch Ziel eines Verweises: Alarme und Stummschaltungen liegen im Alertmanager, ein
Wartungsfenster hat keine eigene Seite (es öffnet sich innerhalb von „Wartung“), und eine
Prüfung der Erreichbarkeit gehört zu ihrem Server (`#systems/12`).

Beispielskript, das Lizenzzahlen und den Stand des Laufs zugleich meldet:
[`deploy/skripte/lizenzen-melden.ps1`](../deploy/skripte/lizenzen-melden.ps1).

## Verfügbarkeit (seit 3.11.0)

Die Seite **Verfügbarkeit** zeigt je Server und Monat, in wie viel Prozent der Minuten der
Heartbeat erfolgreich war, dazu Ausfall, gemessene Zeit und Wartung in Minuten; als CSV
exportierbar. Sie gilt für Server auf „automatisch“ und auf „extern“.

- **Wartung zählt nicht:** Minuten, in denen für den Server eine Wartung eingetragen ist (Seite
  „Wartung“), fallen heraus; seit 4.6.0 auch die einer Wartung für alle Server oder für sein
  Team. Quittierte Alarme sind keine Wartung. Das Portal merkt sich
  Wartungen bei jedem Abgleich, weil der Alertmanager abgelaufene nach einigen Tagen löscht.
- **Minuten ohne Messung zählen nicht**, weder als Ausfall noch als Erfolg: Steht Prometheus
  oder meldet ein Zulieferer nicht, sinkt „Gemessen“. Ein hoher Wert bei wenig gemessener Zeit
  sagt deshalb wenig.
- **Berechnet wird je abgeschlossenem Tag** (Kalendertag der Zeitzone des Portals), kurz nach
  Mitternacht. War das Portal aus, holt es bis zu 35 Tage nach; Prometheus hält 40. Der laufende
  Tag fehlt. Aufbewahrt werden die Tage 800 Tage.
- **Gelöschte Server** verschwinden auch aus vergangenen Monaten.
- **Grafana:** Das Dashboard „Portal: Verfügbarkeit“ rechnet dasselbe für einen frei gewählten
  Zeitraum direkt aus Prometheus, mit einem Wert alle 5 Minuten. Kleine Unterschiede zur Seite
  im Portal sind deshalb normal. Wartung kennt es über `portal_maintenance`.

## Wartungsfenster (seit 3.66.0)

Ein **Wartungsfenster** ist eine Wartung, die sich wiederholt, etwa die monatlichen Updates
eines Servers. Es steht unter „Wartung“ und auf der Seite des Servers (Abschnitt
„Wartungsfenster“, mit den nächsten Terminen und einem Link zum Bearbeiten). Die Termine der
Wartungsfenster und die einmaligen Wartungen stehen auch im Kalender des Portals (`/calendar`,
Symbol in der Leiste oben): [kalender.md](kalender.md).

Die Seite „Wartung“ hat zwei Reiter: **Stummschaltungen** (aktive und geplante,
darüber der Knopf „Wartung einplanen“) und **Wartungsfenster** (die Liste, darüber der Knopf
„Wartungsfenster anlegen“). Das Formular klappt beim Knopf auf; ohne Einträge, nach einem
Fehler, beim Bearbeiten und mit vorgewähltem Server steht es offen. Nach einer Aktion an einem
Wartungsfenster zeigt die Seite dessen Reiter (`/monitoring/silences?tab=wartungsfenster`).
Ohne JavaScript stehen beide Bereiche untereinander.

| Angabe | Bedeutung |
|---|---|
| Server | genau einer; je Server bis zu 10 Wartungsfenster. Seit 4.6.0 auch „Alle Server“ oder ein Team (siehe unten) |
| Rhythmus | **täglich**, **wöchentlich** an gewählten Wochentagen, **monatlich** am ersten bis vierten oder letzten Wochentag (etwa „am letzten Samstag“), **Patchday** plus 0 bis 27 Tage. Patchday ist der zweite Dienstag im Monat |
| Uhrzeit, Dauer | Beginn auf volle Viertelstunden, Dauer von 0:15 bis 24:00 in Schritten von 15 Minuten. Die Zeit gilt in der Zeitzone des Portals, auch über die Umstellung auf Sommer- oder Winterzeit; die Dauer ist echte Zeit |
| Gilt ab, gilt bis | ab einem Tag; ohne Ende gilt das Fenster unbegrenzt |
| Grund | Pflicht, mit `#`-Verweisen wie bei der Wartung |

- **So wirkt es:** Der Alertmanager kennt keine Wiederholung. Das Portal legt deshalb bei jedem
  Abgleich (und gleich nach dem Speichern) die Stummschaltungen der nächsten sieben Tage an, je
  Termin genau eine, mit dem Grund „Wartungsfenster: …“. Ab da ist ein Termin eine gewöhnliche
  Wartung: Er steht unter „Aktive und geplante Stummschaltungen“, die Alarme des Servers
  schweigen, und die Minuten zählen im Verfügbarkeitsbericht nicht als Ausfall. Eine
  Stummschaltung, die jemand dort aufhebt, legt das Portal nicht wieder an.
- **Einen Termin aussetzen:** In der Liste der nächsten Termine steht je Termin „Aussetzen“; die
  Stummschaltung des Termins wird aufgehoben, auch wenn er gerade läuft. „Wieder aufnehmen“
  plant ihn wieder ein.
- **Ändern und löschen:** Das Portal hebt die künftigen Stummschaltungen des Fensters auf und
  plant nach dem Ändern neu. Ein Termin, der gerade läuft, endet wie geplant. Wird der Server
  gelöscht, gehen seine Wartungsfenster mit.
- **Alertmanager nicht erreichbar:** Dann holt der nächste Abgleich das Anlegen nach. Steht das
  Bündel länger als sieben Tage, fehlen Stummschaltungen für die Zeit, in der es stand.
- **Rechte:** wie die Wartung: Ansehen mit Zugang zum Monitoring, Anlegen und Ändern mit der
  Rolle „Benutzer“, nur für Server der eigenen Teams.

## Wartung für alle Server oder ein Team (seit 4.6.0)

Die Auswahl „Server“ beider Formulare unter „Wartung“ (einmalige Wartung und Wartungsfenster)
bietet zusätzlich **Alle Server** und je Team, das mindestens einen Server hat,
**Team …**.

| Auswahl | Gilt für | Stummschaltung im Alertmanager |
|---|---|---|
| ein Server | diesen Server (wie bisher) | `server="<Name>"` |
| Alle Server | jeden Alarm, der einen Server nennt, auch den eines Servers, der erst später dazukommt | `server=~".+"` |
| Team X | die Alarme der Server, die dem Team zugeordnet sind | `server=~".+"`, `sachgebiet=~"(?i:X)"` |

- **Was schweigt:** nur Alarme mit dem Label `server`. Alarme ohne Server (Zertifikate des
  Inventars, Lizenzen, gemeldete Prüfungen, Automic, AD-Gruppen) laufen weiter, auch wenn sie
  dasselbe Team tragen.
- **Team eines Servers ändert sich, neuer Server:** Maßgeblich ist das Label `sachgebiet`
  am Alarm, das Team des Servers. Der Alertmanager prüft es bei jedem Alarm; eine schon
  angelegte Stummschaltung gilt deshalb für einen Server, der dazukommt oder in das Team
  wechselt, sobald seine Alarme das neue Label tragen (nach dem nächsten Abgleich und der
  nächsten Abfrage durch Prometheus, in der Regel wenige Minuten), und für einen Server, der
  das Team verlässt, ebenso schnell nicht mehr. Nachgezogen wird dafür nichts.
  Groß-/Kleinschreibung des Teams zählt nicht. Ein Server ohne Team gehört zu keinem.
- **Team wird umbenannt** (Seite „Vorschlagslisten“, Umbenennen mit „gilt auch für
  bestehende Einträge“): Das Wartungsfenster trägt danach den neuen Namen. Seine künftigen
  Stummschaltungen ersetzt der nächste Abgleich; eine gerade laufende und eine einmalige
  Wartung gelten weiter für den alten Namen und treffen dann nichts mehr. Wird das Team
  nur an den Servern einzeln geändert, bleibt das Wartungsfenster beim alten Namen.
- **Auf der Seite des Servers** (Server / Systeme, Abschnitt „Wartungsfenster“) stehen diese
  Fenster bei jedem betroffenen Server mit, gekennzeichnet mit „alle Server“ oder
  „Team X“. In der Liste der Wartungsfenster stehen sie zuerst.
- **Verfügbarkeit:** Die Minuten zählen für jeden betroffenen Server nicht als Ausfall. Welche
  Server zu einem Team gehören, entscheidet sich beim Rechnen des Tages (kurz nach
  Mitternacht): Wechselt ein Server am Tag der Wartung das Team, zählt für den ganzen Tag
  das neue. `portal_maintenance` nennt während der Wartung jeden betroffenen Server.
- **Rechte:** Anlegen, Ändern, Löschen, einen Termin aussetzen und die Stummschaltung aufheben
  oder ihren Grund ändern darf, wer im Monitoring die Rolle „Benutzer“ hat **und nicht auf
  Teams eingeschränkt ist**, dazu Admins. Wer eingeschränkt ist, sieht diese Wartungen
  und Fenster (auch die fremder Teams, mit deren Namen), hat aber weder die Auswahl noch
  die Knöpfe; eine solche Anfrage weist das Portal mit 403 ab. Für einzelne Server bleibt alles
  wie bisher.
- **Stummschaltungen bei Einschränkung auf Teams (seit 4.7.0):** Stummschaltungen
  liegen im Alertmanager, nicht in der Datenbank des Portals. Wer auf Teams
  eingeschränkt ist, sieht unter „Wartung“ und „Quittiert“ nur die, die ihn betreffen, und
  nur diese hebt er auf oder ändert ihren Grund:
  - **ein Server** (`server="<Name>"`): wenn er den Server sieht;
  - **alle Server oder ein Team** (Wartung, auch die eines fremden Teams):
    sichtbar, aber nicht änderbar (403, wie seit 4.6.0);
  - **Quittierungen und andere mit weiteren Matchern:** maßgeblich sind `server="<Name>"`
    und `sachgebiet="<Name>"` (auch `sachgebiet=~"(?i:<Name>)"`). Jeder davon muss zu
    einem sichtbaren Server bzw. einem eigenen Team passen, mindestens einen muss es
    geben. Eine Quittierung aus dem Portal trägt alle Labels ihres Alarms, also beide;
  - **ohne erkennbaren Bezug** (nur `alertname`, ein regulärer Ausdruck über mehrere
    Server, von Hand im Alertmanager angelegt): verborgen. Greift eine solche bei einem
    Alarm unter „Quittiert“, steht der Alarm dort ohne sie („—“);
  - **mit einem Matcher auf Ungleichheit** (`server!="<Name>"`, von Hand im Alertmanager
    angelegt; seit 4.7.1): Sie gilt für alle Server außer dem genannten und zählt deshalb
    wie eine für mehrere Server: sichtbar, aber nicht änderbar (403). Bis 4.7.0 las das
    Portal `isEqual` nicht, zeigte sie als `server=<Name>` und rechnete sie als Wartung
    dieses einen Servers.

  Aufheben und „Grund ändern“ einer verborgenen oder unbekannten Stummschaltung beantwortet
  das Portal mit 404, wie bei einem fremden Eintrag. Für alle anderen Benutzer und Admins
  ändert sich nichts. Bis 4.6 sah ein Eingeschränkter alle Stummschaltungen und konnte die
  eines fremden Servers aufheben.
- **Obergrenze:** bis zu 10 Wartungsfenster für „Alle Server“ und je Team.
- **Im Änderungsprotokoll** steht als Ziel „alle Server“ oder „Team X“ statt des Servers.
- **Grenzen:** Von Hand im Alertmanager angelegte Stummschaltungen mit genau diesen Matchern
  zählen ebenfalls als Wartung. Eine Stummschaltung für mehrere Server ist eine einzige: Wer
  sie aufhebt, hebt sie für alle betroffenen Server auf.

## Runbooks (seit 3.66.0)

Ein **Runbook** sagt, was bei einem Alarm zu tun ist. Die Seite „Runbooks“ listet alle Alarmarten
der eingeschalteten Anwendungen (Name der Regel und Beschreibung).

Die Seite hat zwei Reiter. **Je Alarmart** zeigt eine Zeile je Alarmart: Name,
„gesetzt“ mit dem Ziel oder „nicht gesetzt“ und die Zahl der abweichenden Server; „Ändern“ bzw.
„Eintragen“ klappt Beschreibung und Formular in der Zeile auf, und nach dem Speichern bleibt
diese Zeile offen. **Je Server abweichend** zeigt die Abweichungen, darüber den Knopf
„Abweichung eintragen“.

- **Je Alarmart** gibt es eine Vorgabe; **je Server** kann ein anderes Ziel gelten. Für einen
  Server ohne eigenen Eintrag gilt die Vorgabe; gibt es keine Vorgabe, haben nur die Server mit
  Eintrag einen Link.
- **Ziel** ist ein Dokument des Portals, `#docs/12` oder mit Abschnitt `#docs/12#neustart`, oder
  eine Adresse mit `https://`. Andere Verweise, `http://` und Adressen mit Leerzeichen oder
  Zeichen wie `{ } " < >` lehnt das Portal ab.
- **So wirkt es:** Das Portal schreibt die Annotation `runbook_url` in die Regeln von Prometheus
  und gleicht nach jeder Änderung ab. Ein Dokument wird dabei zur vollen Adresse im Portal
  (`BASE_URL` + `/docs/12`); ohne `BASE_URL` bleibt nur der Pfad, und Links in E-Mails gehen ins
  Leere. Abweichungen je Server löst Prometheus über das Label `server` auf.
- **Wo der Link steht:** in der Alarmliste und unter „Quittiert“ („Runbook“ neben „Öffnen“), in
  jeder Benachrichtigung (Teams, Webhook, E-Mail als Text und HTML, auch an eigene Ziele) und
  am Alarm im Alertmanager, den Grafana über seine Datenquelle liest.
- **Rechte:** Ansehen mit Zugang zum Monitoring. Die Vorgabe je Alarmart gilt für alle
  Teams; sie pflegt (seit 4.7.0) die Rolle „Benutzer“ nur, wenn sie **nicht auf
  Teams eingeschränkt ist**, dazu Admins. Wer eingeschränkt ist, sieht die Vorgaben
  ohne Formular; eine solche Anfrage weist das Portal mit 403 ab. Abweichungen je Server
  setzt und entfernt er weiter, nur für Server der eigenen Teams. Bis 4.6 genügte für
  die Vorgabe die Rolle „Benutzer“ (wie bei den Zielen).
- Ein Alarm, der schon läuft, trägt einen geänderten Link nach der nächsten Auswertung der
  Regel (meist innerhalb einer Minute).

## Ziele

- **E-Mail:** Empfänger mit Komma getrennt. Der Mailserver kommt aus Verwaltung → Anbindungen,
  Abschnitt „Mailserver“ (`SMTP_*`; bis 3.12.0 beim Zertifikatsinventar). Ohne Mailserver nennt der Zustand das Ziel
  als nicht nutzbar. Die Nachricht hat seit 3.50.2 einen HTML-Teil (Stufe farbig, „Öffnen“ und
  „Im Portal ansehen und quittieren“ als Links) und einen Nur-Text-Teil ohne Markdown; bis 3.50.1
  kam der Text für Teams als Rohtext an. Der Absender darf einen Namen tragen:
  `Infrastruktur-Portal <portal@firma.example>` (im Versand zählt die Adresse in den Klammern).
- **Teams:** Im Kanal oder Gruppenchat einen Workflow „Beim Empfang einer Teams-Webhook-Anforderung“
  → „Karte in einem Chat oder Kanal veröffentlichen“ anlegen und dessen Adresse eintragen. Die
  Nachricht ist eine Adaptive Card mit Link ins Portal. Quittieren geht nur im Portal; Karten über
  einen Webhook können keinen Knopf auswerten.
- **Webhook:** JSON im Format des Alertmanagers, optional mit Bearer-Token. Token und
  Lebenszeichen stehen im Formular unter „Weitere Angaben“.
- **Bekommt:** „Warnung und kritisch“ oder „nur kritisch“.
- **Lebenszeichen:** Das Ziel bekommt einmal am Tag „Überwachung läuft“. Bleibt es aus, ist
  Prometheus, Alertmanager oder der Versand gestört.
- **Testnachricht:** geht sofort und nur an dieses Ziel, ohne Entwarnung hinterher. Ist das Ziel
  aus oder im Alertmanager nicht eingerichtet (z. B. E-Mail ohne Mailserver), sagt die Seite das,
  statt Erfolg zu melden.

Adresse und Token sind Secrets: verschlüsselt in der Datenbank, nie wieder angezeigt, für den
Alertmanager als Datei im Ordner des Bündels (`secrets/`).

**Abonnements an Zielen (seit 3.44.0):** Ein Ziel ohne Abonnement bekommt alle Alarme nach
Schweregrad. Hat es eingeschaltete Abonnements „sofort“, bekommt es nur noch, was diese treffen;
die Liste zeigt es als „nur Abonniertes“. Pflege unter Verwaltung → Benachrichtigungen
([benachrichtigungen.md](benachrichtigungen.md)).

**Beim Update von 2.x:** Bis 3.20 legte das Portal die bisherigen Empfänger (`SMTP_TO`) und den
Webhook (`WEBHOOK_URL`, `WEBHOOK_BEARER_TOKEN`) beim ersten Start einmal als Ziele „E-Mail
(übernommen)“ und „Webhook (übernommen)“ an. Seit 3.21.0 gibt es diese Übernahme und die drei
Einstellungen nicht mehr; das Update löscht gespeicherte Werte. Wer von 2.x kommt, aktualisiert
zuerst auf 3.20 oder legt die Ziele hier von Hand an.

## Alarme und Schwellen

| Alarm | Warnung | Kritisch |
|---|---|---|
| Dienst „automatisch“ steht (2.15.0) | – | ja |
| Zertifikat auf dem Server abgelaufen | – | ja |
| Zertifikat auf dem Server läuft bald ab | ja | – |
| Defender-Echtzeitschutz aus | – | ja |
| übrige Defender-Befunde, geplante Aufgabe fehlgeschlagen, unerwarteter Neustart, Support-Ende | ja | – |
| Laufzeit (PHP, Java, .NET) ohne Support (`LaufzeitOhneSupport`) oder mit Support-Ende innerhalb von `SYSTEMS_RUNTIME_WARN_DAYS` (`LaufzeitSupportEndet`), seit 3.72.0; ohne Ausnahmen und als geklärt Markiertes ([systeme.md](systeme.md), „Laufzeiten“) | ja | – |
| Laufwerk: freier Platz | unter `MONITORING_DISK_WARN_PERCENT` (10 %) | unter `MONITORING_DISK_CRITICAL_PERCENT` (5 %) |
| CPU-Auslastung im Mittel (seit 3.60.0, `CpuAuslastungHoch`) | über `MONITORING_CPU_WARN_PERCENT` (90 %) für `MONITORING_CPU_WARN_MINUTES` (15) | über `MONITORING_CPU_CRITICAL_PERCENT` (95 %) für `MONITORING_CPU_CRITICAL_MINUTES` (30) |
| Arbeitsspeicher verfügbar (seit 3.60.0, `ArbeitsspeicherKnapp`) | unter `MONITORING_MEMORY_WARN_PERCENT` (10 %) für `MONITORING_MEMORY_WARN_MINUTES` (15) | unter `MONITORING_MEMORY_CRITICAL_PERCENT` (5 %) für `MONITORING_MEMORY_CRITICAL_MINUTES` (10) |
| CPU ungewöhnlich hoch gegenüber den letzten 7 Tagen (seit 3.60.0, `CpuAuslastungUngewoehnlich`) | nur mit `MONITORING_CPU_DYNAMIC_FACTOR` größer 0 (Vorgabe 0 = aus) | – |
| Laufwerk: Prognose „voll in“ | bis `SYSTEMS_FORECAST_WARN_DAYS` (30 Tage) | bis `MONITORING_FORECAST_CRITICAL_DAYS` (7 Tage), nur sichere Prognose |
| Patchday fehlt | nach `SYSTEMS_PATCH_GRACE_DAYS` | – |
| Meldung bzw. Abfrage bleibt 7 Tage aus, Abfrage scheitert | ja | – |
| Zertifikat des Inventars, sobald es die größte Stufe aus `NOTIFY_THRESHOLDS_DAYS` erreicht | mehr Tage als die kleinste Stufe | bis zur kleinsten Stufe und abgelaufen |
| Adresse liefert anderes oder unbekanntes Zertifikat (`MONITOR_NOTIFY` „ein“) | ja | – |
| Prometheus erreicht das Portal 3 Minuten nicht | – | ja |
| Automic (seit 3.40.0): Lauf zu lang, Job bleibt aus | ja | – |
| Automic: Lauf fehlgeschlagen oder blockiert, Stille im Mandanten, Abruf scheitert dreimal | – | ja |
| Lizenzen und Zugänge (seit 3.41.0): Ablauf | bis `LICENSES_WARN_DAYS` (60 Tage), je Eintrag änderbar | bis `LICENSES_CRITICAL_DAYS` (14 Tage) und abgelaufen |
| Lizenzen und Zugänge: Lizenz genutzt | ab `LICENSES_USAGE_WARN_PERCENT` (90 %) | mehr als gekauft |
| Lizenzen und Zugänge: automatische Quelle scheitert | ab `LICENSES_FAILURES_ALERT` (3) in Folge | – |
| Lizenzen und Zugänge: AD-Konto gesperrt (seit 3.42.0, `ZugangGesperrt`) | – | gesperrt; Prüfung alle `LICENSES_LOCKOUT_MINUTES` (5) Minuten |
| Lizenzen und Zugänge: gemeldete Lizenz ohne Meldung (seit 3.42.0, `LizenzMeldungVeraltet`) | nach `LICENSES_REPORT_STALE_MINUTES` (1440) | – |
| Gemeldete Prüfung meldet Befund (seit 3.42.0, `PruefungMeldetFehler`) | `status` warning | `status` critical |
| Gemeldete Prüfung ohne Meldung (seit 3.42.0, `PruefungVeraltet`) | – | nach dem Anderthalbfachen des erwarteten Abstands |
| SAP (seit 3.45.0): Prüfung einer Datenbank mit Warnung (`SapWarnung`), Bericht bleibt aus (`SapBerichtBleibtAus`, drei Intervalle) | ja | – |
| SAP: Prüfung einer Datenbank mit Fehler (`SapFehler`) | – | ja |

- Labels für Abonnements (seit 3.44.0): Jeder Alarm, den Benutzer abonnieren können, trägt
  `bereich` (`lizenzen`, `zertifikate`, `automic`, `push`, `server`, `sicherheit`, `ad`); die
  Betriebsalarme des Portals tragen es nicht. Dazu `sachgebiet` (Team des Eintrags bzw.
  des Servers) und bei Lizenzen `pool` (`pool-<n>`), beide nur, wenn sie gesetzt sind. Die
  Ziele des Blackbox Exporters tragen ebenso `sachgebiet`. Dazu `mandanten` (Server und
  Zertifikate, Form `|A|B|`) und `objekt` (Lizenzen `lizenz-<n>`, Zugänge `zugang-<n>`), ebenfalls
  nur, wenn gesetzt. Abonnements filtern darauf ([benachrichtigungen.md](benachrichtigungen.md)).
- Kritisch verdrängt die Warnung derselben Sache (z. B. desselben Laufwerks).
- Auslastung (seit 3.60.0):
  - Die Prozentwerte lassen sich je Server überschreiben oder abschalten (Seite des Servers,
    „Schwellen dieses Servers ändern“). Dazu stellt das Portal die Schwelle je Server selbst als
    Reihe bereit (`portal_system_load_threshold_ratio`); die Regel vergleicht jeden Server mit
    seiner eigenen. Ein Server ohne diese Reihe wird nicht überwacht.
  - Die CPU-Auslastung ist ein Mittelwert zwischen zwei Läufen des Servers
    ([systeme.md](systeme.md), „Auslastung“), der Arbeitsspeicher der Stand des letzten Laufs.
    Zwischen zwei Läufen steht der letzte Wert: Ist eine Haltezeit kürzer als der Abstand des
    kurzen Laufs (`INVENTORY_STATE_MINUTES`, Vorgabe 15), genügt eine Messung für den Alarm.
    Wer mehrere Messungen in Folge verlangen will, stellt den kurzen Lauf auf 5 Minuten.
  - Ein Stand, der älter ist als eine Stunde, geht nicht mehr an Prometheus und löst nichts aus.
  - Verbreitete Regelsätze warnen
    früher (CPU über 80 % für 10 Minuten, Arbeitsspeicher unter 10 % verfügbar).
  - Dynamische Warnung: über dem Mittel der letzten 7 Tage desselben Servers plus
    `MONITORING_CPU_DYNAMIC_FACTOR` Standardabweichungen, mindestens 15 Prozentpunkte darüber,
    über `MONITORING_CPU_DYNAMIC_MIN_PERCENT` (50 %) und `MONITORING_CPU_DYNAMIC_MINUTES` (30)
    lang; erst ab 3 Tagen Verlauf. Die Werte sind Startwerte ohne Erfahrung aus dem Betrieb:
    Regelmäßige Spitzen (Sicherung, Patchlauf) können melden, solange sie im Mittel der Woche
    untergehen. Server, deren Auslastung nicht überwacht wird, bleiben auch hier außen vor.
- Bündeln: `MONITORING_GROUP_WAIT_SECONDS` (30 s) sammeln, Nachträge zur selben Gruppe frühestens
  nach `MONITORING_GROUP_INTERVAL_MINUTES` (5 min). Gruppe = Server und Alarm.
- Erinnern: kritisch alle `MONITORING_REPEAT_CRITICAL_MINUTES` (60), Warnung alle
  `MONITORING_REPEAT_WARNING_HOURS` (24).
- Entwarnung: Jede Nachricht nennt auch, was behoben ist.
- Über einen Ausfall des Portals (z. B. ein Update mit Migration) bleiben Alarme 30 Minuten
  bestehen, statt als behoben gemeldet zu werden. Erreicht Prometheus das Portal länger nicht,
  meldet nur „Prometheus erreicht das Portal nicht“; die übrigen Alarme sind solange unterdrückt.
- Ein Zertifikat des Inventars meldet sich einmal als Warnung und einmal als kritisch, nicht bei
  jeder Stufe neu (seit 3.0.3); dazwischen erinnert der Alertmanager im eingestellten Takt.

### Ich kümmere mich und Hinweise an die Ziele (seit 3.63.0)

**„Ich kümmere mich“** (Alarmliste, Spalte „Zustand“) zeigt allen, wer sich eines Alarms
angenommen hat: „in Arbeit bei … seit …“. Der Alarm bleibt offen und erinnert weiter wie
eingestellt; wer Ruhe will, quittiert zusätzlich. „Abgeben“ gibt ihn frei (nur wer ihn hat),
jeder andere mit der Rolle „Benutzer“ kann „Übernehmen“. Die Annahme endet von selbst, wenn
der Alarm als beendet gilt (60 Minuten nicht mehr aktiv).

**Hinweise:** Vier Handlungen lösen eine Nachricht an die Ziele des Alarms aus.

| Handlung | Titel der Nachricht | Inhalt |
|---|---|---|
| Als geklärt markieren (Server / Systeme, Automic, AD-Gruppen-Wächter, Alarmliste) | „Geklärt: …“ | wer, wann, Grund |
| Quittieren | „Quittiert (bis … / unbegrenzt): …“ | wer, wann, bis wann, Grund |
| Ich kümmere mich, Übernehmen | „In Arbeit: …“ | wer, seit wann, von wem übernommen |
| Abgeben | „Wieder frei: …“ | wer, wann |

An einen Webhook geht JSON mit `type` `portal.alert.cleared`, `.acked`, `.claimed` bzw.
`.released`, dem Titel in `title` und dem Inhalt der Spalte rechts als Satz in `text`
(seit 3.63.1; in 3.63.0 fehlte `text`, Grund und Person standen nur in E-Mail und Teams).

- **Empfänger** sind genau die Ziele, an die der Alertmanager den Alarm leitet (Ziele der
  Verwaltung nach Stufe, persönliche Abonnements „sofort“). Er nennt sie je Alarm (Feld
  `receivers` der API, gemessen mit Alertmanager 0.35.1); das Portal bildet die Routen nicht
  nach. Ausgeschaltete Ziele bekommen nichts.
- Das Portal verschickt selbst (E-Mail, Teams, Webhook), in der Form der Wochenübersicht; an
  einen Webhook mit `type` `portal.alert.cleared`, `.acked`, `.claimed` oder `.released`.
- **Mehrere Alarme auf einmal** (seit 5.0.0) ergeben je Ziel eine Nachricht, etwa „Quittiert (bis
  …): 12 Alarme“, mit Person, Zeitpunkt, Grund, Dauer und der Liste der Alarme (höchstens 20, dann
  „… und 12 weitere“). Jedes Ziel sieht und zählt nur die Alarme, die es auch einzeln bekäme;
  bleibt für ein Ziel nur einer, bekommt es die Nachricht für einzelne. Ein Webhook erhält
  denselben Aufbau und `type`; unter `sections` stehen dann mehrere `items`, in `more` die Zahl
  der nicht genannten.
- **Ohne aktiven Alarm gibt es keinen Hinweis:** Wer einen Befund klärt, zu dem (noch) kein
  Alarm steht, oder das Bündel nicht eingerichtet hat, löst nichts aus.
- Der Versand läuft neben der Anfrage. Scheitert er an einem Ziel, steht das im Protokoll des
  Dienstes („Hinweis … an Ziel …“), nicht auf der Seite; die übrigen Ziele bekommen ihn.
- Nach „geklärt“ schickt der Alertmanager wie bisher seine eigene Entwarnung („Behoben“),
  sobald der Alarm endet. „Wieder öffnen“ und das Aufheben einer Quittierung lösen keinen
  Hinweis aus.

### Alarme auf der Startseite (seit 4.10.0)

Der Baustein „Alarme meiner Server“ der Startseite ([startseite.md](startseite.md)) zeigt die
offenen Alarme der Server, bei denen der Benutzer verantwortliche Person oder Vertretung ist
(Label `server_id`). Seit 4.13.0 tragen es auch die Alarme aus Automic, deren Agent zu einem
Server gehört ([automic.md](automic.md), „Agent und Server“). Er fragt den Alertmanager nicht bei
jedem Aufruf:

- **Zwischenspeicher:** ein Stand für alle Benutzer im Speicher des Prozesses, höchstens 60
  Sekunden alt. Gefiltert wird je Benutzer beim Anzeigen, mit der Einschränkung auf
  Teams wie in der Anwendung.
- **Zeitlimit:** 2 Sekunden statt der 10 Sekunden der Anwendung. Scheitert die Abfrage, zeigt
  der Baustein den letzten Stand mit Uhrzeit und einen Hinweis mit Art und HTTP-Status; der
  Fehlversuch gilt ebenfalls 60 Sekunden.
- Die Seiten der Anwendung Monitoring nutzen den Zwischenspeicher nicht. Sie fragen wie bisher
  bei jedem Aufruf, und nur sie führen den frühesten Beginn eines Alarms nach.

## Abgleich

Das Portal schreibt die Konfiguration beim Start und danach alle `MONITORING_SYNC_MINUTES` (5)
neu, sobald sich etwas geändert hat, und lädt Prometheus bzw. Alertmanager dann neu
(`/-/reload`). Nach dem Speichern eines Ziels geschieht das sofort. Die Dateien tragen oben einen
Hinweis, dass sie erzeugt sind; Änderungen von Hand gehen beim nächsten Abgleich verloren.

## Einstellungen

Verwaltung → Monitoring: Schwellen der Alarme (freier Platz, kritische Prognose),
Benachrichtigung (Sammeln, Nachträge, Erinnern, Abgleich; seit 3.44.0 Wochentag und Uhrzeit der
Wochenübersicht, [benachrichtigungen.md](benachrichtigungen.md)) und seit 4.13.0 Dienste des
Bündels (Wächter unter Windows, siehe [Grenzen](#wächter-der-dienste-unter-windows-seit-4130)).
Sie gelten nach dem Speichern sofort. Die Lage des Bündels (`MONITORING_*`, siehe oben) setzt die Installation; der Mailserver
steht unter Anbindungen → Mailserver.

## Rollen

Wie in den anderen Anwendungen zählt die Rolle in der Anwendung Monitoring: „Nur-Lesen“ sieht
Alarme, Wartung, Ziele und Zustand; „Benutzer“ quittiert, plant Wartung, hebt Stummschaltungen
auf, pflegt und testet Ziele und gleicht ab (seit 3.0.3; in 3.0.0 bis 3.0.2 waren Ziele und
Abgleich Admins vorbehalten). Wartung für alle Server oder ein Team (seit 4.6.0) plant
und ändert nur, wer nicht auf Teams eingeschränkt ist; dasselbe gilt für die
Runbook-Vorgabe je Alarmart (seit 4.7.0) und seit 4.7.1 für Ziele (anlegen, ändern, löschen,
testen) und „Monitoring abgleichen“, weil beides für alle Teams gilt; die Liste der
Ziele sieht weiter jeder mit Zugang. Wer eingeschränkt ist, sieht und ändert nur die
Stummschaltungen, die seine Server oder Teams betreffen (seit 4.7.0, siehe
[Wartung für alle Server oder ein Team](#wartung-für-alle-server-oder-ein-team-seit-460)).
Adresse und Token eines Ziels zeigt die Oberfläche niemandem.

## Änderungsprotokoll

Mit Namen und Ziel: „Alarm quittieren“, „Alarm annehmen“, „Alarm abgeben“ (beide seit 3.63.0), „Wartung einplanen“, „Wartungsfenster anlegen/ändern/löschen“, „Wartungstermin aussetzen/wieder aufnehmen“, „Runbook der Alarmart setzen/entfernen“, „Runbook je Server setzen/entfernen“ (alle seit 3.66.0), „Stummschaltung aufheben“, „Grund
einer Stummschaltung ändern“ (seit 3.57.0), „Ziel des
Monitorings anlegen/ändern/löschen“, „Testnachricht senden“, „Monitoring abgleichen“,
„Gemeldete Prüfung löschen“ (seit 3.42.0), „Gemeldete Prüfung: Team setzen“ (seit 3.45.0); bis 3.48.0 hießen beide „Push-Prüfung …“, ältere Einträge behalten den Namen. Adressen
und Tokens stehen nie darin. Eigene Ziele und Abonnements: [benachrichtigungen.md](benachrichtigungen.md).
Ohne Zutun eines Benutzers, als „System“ (seit 4.13.0, nur Windows): „Monitoring-Dienst neu starten“ und
„Monitoring-Dienst läuft wieder“ des Wächters.

## API

`GET /api/v1/monitoring/metrics`: Messwerte im Textformat von Prometheus. Das mitgelieferte
Prometheus meldet sich mit einem eigenen Token an (Datei `secrets/scrape-token` im Ordner des
Bündels, beim ersten Start erzeugt); ein API-Token mit Leserecht für Monitoring genügt ebenso, etwa für
ein vorhandenes Prometheus.

Seit 3.42.0: `POST /api/v1/monitoring/checks` (Prüfungen melden, Token mit Schreibrecht) und
`GET /api/v1/monitoring/checks` (Liste, Lese-Token genügt); siehe „Gemeldete Prüfungen“.

## Entscheidungen

- **Klären aus der Alarmliste** (5.0.0): Die Anwendungen bieten dem Monitoring an, wie sie ihren
  Befund klären (`alertnotes.AlertNotes.offer`). Verworfen: die Formulare der Anwendungen vom
  Browser aus nacheinander abschicken (braucht JavaScript, kein gemeinsames Ergebnis) und ein
  direkter Zugriff des Monitorings auf ihre Tabellen (umginge Rolle und Protokoll der Anwendung).
- **Ergebnisseite statt Meldung** (5.0.0): Eine Meldung in der Adresse kann nicht je Alarm sagen,
  was offen blieb. Gelingt alles, führt die Aktion deshalb zurück zur Liste, sonst zum Ergebnis.

## Bekannte Grenzen

Die Tests laufen gegen nachgebaute Gegenstellen für Prometheus, Alertmanager und Versandziele. Ob
Teams, Webhook-Empfänger oder Mailserver eine Meldung annehmen und ob Grafana die Annotation mit dem
Runbook-Link in seiner Alarmansicht zeigt, hängt von Version und Konfiguration der Gegenstelle ab.


- Erreichbarkeit per Heartbeat, Ports, HTTP(S) und Ping für Server
  auf „automatisch“ (seit 3.9.0) und auf „extern“ (seit 3.10.0); Verfügbarkeitsbericht
  (seit 3.11.0).
- Im Heartbeat-Lauf der Skripte gibt es keinen Alarm zum Ablauf eines HTTPS-Zertifikats und
  keinen zu langsamen Antworten; beides gibt es nur für Server auf „automatisch“.
- Wartungsfenster gibt es je Server, seit 4.6.0 auch für alle Server und je Team, nicht je Alarm. Bis 3.65 gab es keine wiederkehrende Wartung.
- Der Ablauf eines HTTPS-Zertifikats wird für jede HTTP-Prüfung gemeldet, auch wenn das
  Zertifikat im Zertifikatsinventar steht und dort schon gemeldet wird.
- Server mit Inventarisierung „keine“ erzeugen keinen Alarm (seit 3.1.0): Niemand prüft sie, ihr
  gespeicherter Stand altert nur. „Abfrage scheitert“ gibt es nur für Server auf „automatisch“.
- Seit 3.60.0 `DienstWartetAufVoraussetzung` (Warnung, nach 5 Minuten): Der automatische Start
  eines Dienstes wartet auf einen anderen Dienst, der nicht läuft und den das Portal nicht gerade
  selbst startet. Der Alarm nennt Dienst, Server und die fehlende Voraussetzung (Reihe
  `portal_system_service_waiting`). Einstellen: [systeme.md](systeme.md), „Voraussetzungen“.
- Geplante Aufgaben melden sich seit 3.1.0 je Aufgabe: Der Alarm nennt Aufgabe, Ergebnis (Code
  und Bedeutung) und die letzte Ausführung (UTC) und entwarnt einzeln. Die Reihe dazu ist
  `portal_system_task_failed` (Wert = letzte Ausführung als Unixzeit); den Verlauf der Läufe
  zeigt die Seite des Servers, nicht der Alarm.
- `UnerwarteterNeustart` nennt seit 3.63.0 den Zeitpunkt des jüngsten Ereignisses (Reihe
  `portal_system_restart_timestamp_seconds`, Unixzeit). Der Alarm endet 7 Tage nach dem
  Ereignis oder sobald es auf der Seite des Servers als geklärt markiert ist; dasselbe gibt es
  für den Fehllauf einer geplanten Aufgabe ([systeme.md](systeme.md), „Befund als geklärt
  markieren“). Beide Alarme tragen die Annotation `occurred` (Unixzeit des Ereignisses), aus
  der die Spalte „Seit“ der Alarmliste stammt.
- Ebenso seit 3.63.0: `AutomicJobFehler` ([automic.md](automic.md)) und `AdGruppeGeaendert`
  ([ad-gruppen-waechter.md](ad-gruppen-waechter.md)) lassen sich als geklärt markieren und
  tragen `occurred`. Der Zeitpunkt kommt dort aus einer zweiten Reihe
  (`portal_automic_run_failed_timestamp_seconds`,
  `portal_ad_group_last_change_timestamp_seconds`), die die Regel in der Annotation abfragt;
  fehlt die Reihe, zeigt „Seit“ den Beginn des Alarms.
- **Quittieren oder klären:** Eine Quittierung ist eine Stummschaltung auf Zeit. Sie hält auch
  ein neues Ereignis am selben Server stumm, und der Alarm kommt nach ihrem Ablauf zurück,
  solange der Befund besteht. Für die vier Ereignis-Alarme (unerwarteter Neustart, geplante
  Aufgabe, Automic-Fehllauf, geänderte AD-Gruppe) ist „Als geklärt markieren“ der passende Weg. Alle anderen Alarme beschreiben einen Zustand und enden mit dem Beheben.
- Befunde der Prüfungen (Dienst, geplante Aufgabe, Defender, Zertifikat auf dem Server) geben den
  Stand der letzten Abfrage oder Meldung wieder. Seit 3.2.0 liest ein kurzer Lauf Dienste,
  geplante Aufgaben, Laufwerke und Neustart alle 15 Minuten (`INVENTORY_STATE_MINUTES`; für
  Server auf „extern“ das Sammelskript mit `-State`): Läuft eine fehlgeschlagene Aufgabe wieder
  durch, geht der Alarm mit dem nächsten kurzen Lauf weg und dann nach bis zu 30 Minuten.
  Defender und Zertifikate auf dem Server bleiben beim Takt der vollen Abfrage (Standard 24
  Stunden).
- Teams zeigt in der Vorschau bei Workflows keinen Alarmtext (Grenze von Microsoft).
- Zertifikatswechsel einer Adresse: Ohne neues Urteil (nicht erreichbar, pausiert) bleibt der
  letzte Stand bis zu 7 Tage stehen. Wird eine Adresse aus der Überwachung entfernt, kann ihr Alarm
  deshalb noch bis zu 7 Tage anstehen; quittieren hilft.
- Fehlen die vier Werte `MONITORING_*` (etwa nach einem Update nur des Images ohne die neue
  `docker-compose.yml`), geht keine Benachrichtigung raus. Das Portal schreibt dann beim Start eine
  Warnung ins Protokoll, und die Anwendung zeigt einen Hinweis.
- **Windows:** Die Aufgabenplanung startet ein Programm nur neu, wenn es sich nicht starten
  lässt, nicht wenn es danach mit Fehler endet. Bis 4.12 blieb ein beendetes Programm aus, bis
  jemand die Aufgabe von Hand startete oder der Server neu startete. Seit 4.13.0 startet das
  Portal die Aufgabe selbst neu: [Wächter der Dienste unter Windows](#wächter-der-dienste-unter-windows-seit-4130).
  Endet das Programm jedes Mal wieder (z. B. bei einer fehlerhaften Konfiguration), gibt der
  Wächter nach drei Versuchen auf; sichtbar ist das auf der Seite Zustand und daran, dass das
  tägliche Lebenszeichen ausbleibt.

### Wächter der Dienste unter Windows (seit 4.13.0)

Unter Windows laufen die Dienste des Bündels als Aufgaben der Aufgabenplanung:
`infraportal-prometheus`, `infraportal-alertmanager`, `infraportal-blackbox` und
`infraportal-grafana`. Sie starten beim Hochfahren und durch `install.ps1`, nicht aber, wenn
ihr Programm später endet. Das Portal prüft deshalb jede Minute, ob die Programme auf ihrem
Port lauschen, und startet die Aufgabe eines ausgefallenen Dienstes neu.

- **Wann:** Lauscht ein Dienst bei zwei Prüfungen hintereinander nicht, startet das Portal
  seine Aufgabe (`schtasks.exe /Run`). Höchstens ein Versuch je Dienst in fünf Minuten,
  höchstens drei hintereinander; danach bleibt es bei der Meldung, bis der Dienst wieder
  antwortet. In den ersten fünf Minuten nach dem Start des Portals greift der Wächter nicht
  ein: Beim Hochfahren starten alle Aufgaben zugleich, und `install.ps1` hält die Dienste
  während eines Updates an und startet sie erst nach dem Portal.
- **Was er nicht tut:** Er beendet keinen Dienst. Ein Programm, das lauscht, aber mit Fehler
  oder langsam antwortet (Prometheus liest nach dem Start sein Protokoll ein), bleibt
  unberührt; dafür gibt es weiter die Seite Zustand. Das Portal selbst startet er nicht neu.
- **Wo es steht:** Monitoring → Zustand, Abschnitt „Wächter der Dienste“, nennt je Dienst „am …
  von selbst neu gestartet“ oder „Neustart gescheitert“ mit dem Grund (die Angaben gelten bis
  zum nächsten Neustart des Portals). Jeder Versuch steht im Änderungsprotokoll („Monitoring-Dienst
  neu starten“, Benutzer „System“, bei Fehlschlag mit Ergebnis „gescheitert“) und in
  `portal.log` (Zeilen mit „Wächter:“). Die Seite Info nennt den letzten Lauf („Wächter der
  Monitoring-Dienste“).
- **Grafana:** Grafana startet je Plugin einen eigenen Prozess (`gpx_*`, rund 15). Seit 4.14.1
  enden sie mit `grafana.exe`: Die Aufgabe startet Grafana über das Python des Pakets
  (`infraportal.runlogged`), das Grafana und alles, was Grafana startet, in ein Job-Objekt von
  Windows legt. Endet `grafana.exe` (beendet, abgestürzt), endet der Starter mit, und Windows
  beendet die Plugin-Prozesse; hält jemand die Aufgabe an (`Stop-ScheduledTask`, Update), endet
  der Starter und mit ihm Grafana samt Plugins. Bis 4.14.0 startete die Aufgabe `grafana.exe`
  direkt, und die Plugin-Prozesse blieben nach jedem Ende von `grafana.exe` liegen (nach einem Neustart durch den
  Wächter liefen sie doppelt); sie hielten Dateien des Pakets offen. Nach einem Update auf
  4.14.1 gilt die neue Art, sobald `install.ps1` gelaufen ist: Es legt die Aufgabe neu an und
  beendet vorher, was die alte Version liegen ließ.
- **Grafana, zweite Sicherung:** Vor einem Start räumt der Wächter weiter weg, was aus dem
  Grafana-Ordner des Pakets noch läuft, nie nach Namen. Läuft `grafana.exe` selbst noch, ohne zu
  lauschen (Migration der Datenbank nach einem Update, oder es hängt), beendet und startet der
  Wächter nichts und nennt das als Grund. Seit 4.14.1 schreibt er bei jedem Startversuch von
  Grafana (höchstens drei je Ausfall) nach `portal.log`, was er sah: „Wächter: N Prozesse aus
  dem Grafana-Ordner … gefunden“, je Prozess „beendet“ oder „nicht beendet“, und eine Warnung
  „… darf das Portal nicht lesen“ mit Name, Prozessnummer und Fehlernummer von Windows, wenn
  ein Prozess wie Grafana oder ein Plugin heißt (`grafana.exe`, `gpx_*`), das Konto des Portals
  seinen Pfad aber nicht lesen darf. Solche Prozesse beendet er nicht. Läuft das Portal nicht
  aus dem Windows-Paket, steht dort „kein Grafana-Ordner des Pakets“. Im Test mit 4.13.0
  beendete der Wächter nichts und schrieb keine Zeile; die Ursache war damit nicht zu sehen.
- **Rechte:** Portal und Dienste laufen unter demselben Konto („Lokaler Dienst“ oder gMSA). Die
  Aufgabenplanung gibt diesem Konto an einer Aufgabe nur Leserechte; `install.ps1` ergänzt je
  Monitoring-Aufgabe Lesen und Ausführen für das Konto, mehr nicht. Nach einem Update von
  einer Version vor 4.13.0 gilt das, sobald `install.ps1` gelaufen ist. Meldet der Wächter
  „Zugriff verweigert“, fehlt dieses Recht: `install.ps1` erneut ausführen und auf die Warnung
  „darf sie nicht starten“ achten.
- **Abschalten:** Verwaltung → Monitoring → „Ausgefallene Dienste von selbst neu starten“
  (`MONITORING_WATCHDOG`, Vorgabe an).
- **Anderer Aufgabenname:** Der Wächter kennt nur die vier Namen oben. Wer `install.ps1` mit
  eigenem `-TaskName` ausführt, hat ihn nicht; er meldet dann auch nichts.
- **Docker:** Dort gibt es den Wächter nicht. Die Dienste sind eigene Container, die Docker
  nach ihrer Neustart-Regel selbst neu startet.

### Protokolle von Prometheus, Alertmanager und Blackbox Exporter

Warum eine Benachrichtigung nicht ankam (auch eine Testnachricht), steht im Protokoll des
Alertmanagers, nicht in dem des Portals: Zeilen mit `Notify for alerts failed` nennen das Ziel und
die Antwort der Gegenstelle, bei E-Mail die des Mailservers.

- **Docker:** `docker compose logs alertmanager` (ebenso `prometheus`, `blackbox`).
- **Windows** (seit 3.50.0): `C:\ProgramData\infraportal\logs\alertmanager.log`, `prometheus.log`
  und `blackbox.log`, neben `portal.log`. Bis 3.49.0 ging die Ausgabe der drei Programme verloren.
  Jede Aufgabe startet ihr Programm über das Python des Pakets (`infraportal.runlogged`), das die
  Ausgabe an die Datei anhängt. Ist eine Datei beim Start der Aufgabe größer als 10 MB, wandert
  sie nach `<name>.log.1` (eine Vorgängerdatei); dazwischen wächst sie weiter. Grafana schreibt
  wie bisher nach `…\monitoring-daten\grafana\log`. Seit 4.14.1 startet auch Grafana über
  `infraportal.runlogged`, aber ohne Datei unter `logs`: Was Grafana auf die Konsole schreibt,
  steht schon in seinem eigenen Protokoll.
- Die Protokolle können Empfängeradressen und Adressen der Gegenstellen nennen; vor dem
  Weitergeben durchsehen.
