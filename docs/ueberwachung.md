# Überwachung der Adressen

Teil des Zertifikatsinventars, Reiter **Überwachung** unter `/certmanager/monitoring`. Das Portal fragt an
jeder Adresse ab, welches Zertifikat sie ausliefert, und vergleicht es mit dem Inventar. Es braucht dafür
keine zusätzliche Software. Einstellungen: [konfiguration.md](konfiguration.md), API: [api.md](api.md).

## Was geprüft wird

- **Ziele entstehen automatisch** aus den DNS-Namen und IP-Adressen (SAN) der Zertifikate, je `Name:443`.
  Ein Zertifikat ohne DNS-Namen und IP-Adresse im SAN bekommt kein automatisches Ziel, weil Port
  und Dienst unklar sind (z. B. SAP-Zertifikate aus STRUST). Seit 1.25.0 steht sein Common Name
  dann im Feld „Adresse eintragen“ am Zertifikat; den Port prüft man und trägt das Ziel von Hand
  ein.
  Ausgenommen sind archivierte, ersetzte und CA-Zertifikate sowie die Status in `MONITOR_SKIP_STATUSES`
  (Standard `Gelöscht,Ersetzt`). Fällt ein Zertifikat weg, verschwinden seine automatischen Ziele.
- **Nur lokal gültige Namen bekommen kein Ziel:** `localhost`, `*.localhost`, `*.localdomain`, Loopback
  (`127.0.0.1`, `::1`), Link-Local (`fe80::…`, `169.254.…`) und `0.0.0.0`. Selbstsignierte Zertifikate von
  Firewalls, Controllern und Hypervisoren tragen sie oft im SAN, vom Portal aus zeigen sie nie auf das
  Gerät. `.local` bleibt prüfbar, weil viele Active-Directory-Domänen so heißen. Ziele dieser Art aus
  älteren Versionen verschwinden beim nächsten Lauf.
- **Wildcards** wie `*.example.com` lassen sich nicht abfragen. Die konkreten Hosts trägt man von Hand ein,
  im Reiter oder am Zertifikat unter „Ausgeliefert an“. Ein Wildcard-Zertifikat gilt dann als erwartet für
  jeden passenden Host.
- **Von Hand** lassen sich beliebige Host-Port-Paare eintragen, auch mit anderem Port als 443:
  „Ziel eintragen“ ist ein Knopf über der Liste der Ziele und klappt dort auf.
- Das Portal baut eine TLS-Verbindung auf und liest das vorgezeigte Zertifikat. Ob es gültig oder
  vertrauenswürdig ist, wird bewusst nicht geprüft: Gefragt ist nur, welches ausgeliefert wird.

| Ergebnis | Bedeutung |
|---|---|
| passt | Das ausgelieferte Zertifikat steht im Inventar und passt zum Host |
| anderes Zertifikat | Ein Zertifikat aus dem Inventar, aber nicht eines, das auf diesen Host passt |
| nicht im Inventar | Unbekanntes Zertifikat, etwa ein neues, das noch nicht hochgeladen ist |
| nicht erreichbar | Name nicht auflösbar, Verbindung abgelehnt, Zeitüberschreitung oder TLS gescheitert |
| Adresse nicht erlaubt | Der Name löst nur auf Adressen außerhalb der erlaubten Netze auf, siehe unten |
| pausiert | Wird nicht mehr geprüft, siehe unten |

Die Spalte **Server** (seit 1.28.0) verlinkt die Server des Firewall-Managements, die zur Adresse
gehören: gleiche Adresse oder gleicher Name, auch nur der Teil vor dem ersten Punkt. Sie erscheint
nur, wenn das Firewall-Management läuft und der Benutzer Zugang dazu hat.

Das **Team** einer Adresse (seit 3.45.0, unter der Adresse und in der API als `team`) hat
kein eigenes Feld: Es kommt vom Zertifikat, das ihr zugeordnet ist, sonst vom ausgelieferten,
sonst vom ersten erwarteten Zertifikat mit Team. Hat keins eins, steht „fehlt“; dann hilft
es, das Team am Zertifikat nachzutragen. Der Alarm „AdresseLiefertAnderesZertifikat“ trägt
es seit 3.45.0 als Label `sachgebiet`. Es kommt aus der eigenen Reihe
`portal_endpoint_team{endpoint,sachgebiet}`, nicht aus der des Urteils: Die Regel liest dessen
letzten Wert über sieben Tage, ein Label daran ließe nach einem Wechsel des Teams eine zweite
Reihe tagelang anschlagen. Adressen ohne Team schlagen ohne Label an.

In der Zertifikatsliste zeigt `⚠ n`, dass n Adressen eines Zertifikats nicht erreichbar sind oder ein
anderes Zertifikat ausliefern. `live n` heißt, dass es an n Adressen ausgeliefert wird.

## Zertifikatswechsel melden

Aus, solange nicht eingeschaltet: Verwaltung → Zertifikatsinventar → Überwachung der Adressen →
**Zertifikatswechsel melden** (`MONITOR_NOTIFY`: „aus“ oder „ein“). **Seit 3.0.0 meldet der
Alertmanager des [Monitorings](monitoring.md)** an dessen Ziele. Die Wahl zwischen E-Mail und
Webhook gibt es seit 3.22.0 nicht mehr; die alten Werte `email`, `webhook` und `all` zählen
als „ein“.

- **Gemeldet wird** ein Ziel, das „anderes Zertifikat“ oder „nicht im Inventar“ liefert, als
  Warnung „Adresse liefert anderes Zertifikat“, und die Rückkehr zu „passt“ als Entwarnung.
- **Nicht gemeldet wird** „nicht erreichbar“, „Adresse nicht erlaubt“ und „pausiert“. Über solche
  Ziele gibt es kein Urteil: Der zuletzt geprüfte Stand bleibt bis zu 7 Tage stehen, ohne
  Meldung oder Entwarnung.
- Bündeln, Erinnern, Quittieren und Wartung wie bei allen Alarmen des Monitorings. Tickets legt
  die Überwachung nicht an.

## Liste scannen (seit 3.68.0)

„Liste scannen …“ auf der Seite Überwachung prüft eine eingefügte Liste von Adressen **einmal**,
ohne etwas anzulegen:

- Eingabe je Zeile, durch Komma, Semikolon oder Leerzeichen getrennt: `host`, `host:port`,
  `10.0.0.15:636`, `[fd00::15]:8443`, eine IPv6-Adresse ohne Port oder eine URL wie
  `https://host:9443/pfad` (Schema und Pfad fallen weg). Ohne Port gilt 443, doppelte Einträge
  zählen einmal. Ungültige Einträge stehen unter „Übersprungen“, die übrigen werden geprüft.
- Höchstens 50 Adressen, je Adresse höchstens 5 Sekunden (oder `MONITOR_TIMEOUT_SECONDS`, wenn
  kleiner), 8 parallel: Ein Scan dauert damit höchstens etwa 35 Sekunden und läuft im Vordergrund.
- Es gelten dieselben **erlaubten Adressen** wie für die Ziele (unten).
- Das Ergebnis nennt je Adresse: erreichbar oder nicht (mit Grund), das ausgelieferte Zertifikat
  (Subject, Ablauf), ob es im Inventar steht (Link) und ob die Adresse schon überwacht wird.
- **Als Überwachungsziele anlegen:** die angekreuzten Adressen werden Ziele wie von Hand
  eingetragen.
- **Ins Inventar übernehmen …:** prüft die angekreuzten Adressen noch einmal und öffnet für jedes
  Zertifikat, das noch nicht im Inventar steht, den Prüfdialog wie beim Hochladen, eines nach dem
  anderen („Gefunden beim Scan host:port“, „1 von 3“). „Überspringen“ lässt eines aus, „Alle
  abbrechen“ verwirft die übrigen. Ein Zertifikat, das an mehreren Adressen ausgeliefert wird,
  kommt einmal.
- Scannen dürfen Admin und Benutzer; das Änderungsprotokoll nennt „Adressen scannen“ (Zahl der
  Adressen und der erreichbaren) und „Überwachungsziele aus Scan anlegen“ (die Adressen).

## Takt und Pausieren

- Jedes Ziel wird alle `MONITOR_INTERVAL_HOURS` Stunden geprüft (Standard 6). Der Hintergrundlauf startet
  alle 15 Minuten und prüft nur die fälligen Ziele.
- „Jetzt alle aktiven Ziele prüfen“ startet sofort einen Lauf **im Hintergrund**, die Seite wartet nicht
  darauf. Jedes nicht erreichbare Ziel kostet bis zu `MONITOR_TIMEOUT_SECONDS`, bei vielen solchen Zielen
  dauert ein Lauf Minuten, und ein Proxy mit 100 Sekunden Zeitgrenze davor bräche die Anfrage ab. Unter
  „Letzter Lauf“ steht „läuft gerade“ und nach dem Neuladen das Ergebnis. Es läuft immer nur ein Lauf; ein
  zweiter Klick wird abgewiesen, der Takt wartet.
- **Ein Ziel, das `MONITOR_PAUSE_AFTER_DAYS` Tage (Standard 7) ohne einen einzigen Erfolg war, wird
  pausiert.** Das steht im Änderungsprotokoll mit dem Akteur „Überwachung“.
- Ein automatisch pausiertes Ziel wird alle `MONITOR_RETRY_DAYS` Tage (Standard 30) einmal neu versucht.
  Antwortet es, ist es wieder aktiv. `0` schaltet den neuen Versuch ab.
- Von Hand pausierte Ziele werden nie neu versucht. „Aktivieren“ setzt die Frist zurück, das Ziel wird
  beim nächsten Lauf geprüft.
- „Adresse nicht erlaubt“ zählt nicht als Ausfall und führt nicht zum Pausieren.

## Erlaubte Adressen

Das Portal verbindet sich nur mit privaten Adressen: 10/8, 172.16/12, 192.168/16, fc00::/7 und die
übrigen Bereiche, die Python als privat führt. Link-Local (darunter `169.254.169.254`) und Multicast sind
immer gesperrt. **Loopback** (`127.0.0.0/8`, `::1`) und reservierte Adressen sind gesperrt, solange ein Admin
sie nicht ausdrücklich freigibt: Loopback wäre der Server des Portals selbst mit seinen internen Diensten.
Bis 1.12.0 war `127.0.0.1` erlaubt und `::1` gesperrt. Öffentliche Adressen eigener Server gibt ein Admin
über `MONITOR_ALLOWED_NETWORKS` frei, als CIDR, im Portal eines pro Zeile, `0.0.0.0/0` ist nicht erlaubt.

Grund: Jeder mit Schreibrechten kann Ziele eintragen. Ohne Beschränkung könnte er das Portal Verbindungen
zu beliebigen Adressen aufbauen lassen (Server-Side Request Forgery). Geprüft wird die aufgelöste Adresse,
verbunden wird genau mit ihr, damit ein zweiter DNS-Abruf nicht woanders hinführt.

## Rollen

Admin und Benutzer tragen Ziele ein, scannen eine Liste (seit 3.68.0), pausieren, aktivieren und löschen. Nur-Lesen sieht den Reiter und
die Ergebnisse. Automatisch entstandene Ziele lassen sich nicht löschen, nur pausieren.

## Grenzen

- Geprüft wird vom Server des Portals aus. Was er wegen einer Firewall nicht erreicht, erscheint als
  „nicht erreichbar“ und wird nach der Frist pausiert.
- Server, die nur alte TLS-Versionen (1.0 und 1.1) sprechen, scheitern an der Aushandlung.
- Höchstens 2000 Ziele.
