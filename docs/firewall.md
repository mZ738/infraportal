# Firewall-Management

Anwendung des Portals unter `/firewall/`, ein- und ausschaltbar unter Verwaltung → Anwendungen. Einstellungen: [konfiguration.md](konfiguration.md), Betrieb: [betrieb.md](betrieb.md), Vorschlagslisten: [vorschlagslisten.md](vorschlagslisten.md).

## Funktionen

- **Regeln und Client-Netze** pflegt man hier, **Server** gehören zu [Server / Systeme](systeme.md):
  Dort legt man sie an, bearbeitet und löscht sie, auch mehrere auf einmal. Die Stammdaten eines
  Servers lassen sich auch hier ändern, mit „Stammdaten bearbeiten“ auf seiner Seite und beim Anlegen
  von Regeln. Es ist dasselbe Formular und derselbe Datensatz wie in Server / Systeme; eine zweite
  Kopie gibt es nicht. Nötig ist die Rolle „Benutzer“ auch in Server / Systeme; wer sie nicht hat,
  liest stattdessen, wer es darf.
- **Regeln anlegen** (Knopf oben rechts): einen vorhandenen Server wählen, dann geht es zu seinen
  Regeln. Ein Kurzname wird mit den DNS-Suchsuffixen ergänzt. Hat der Server noch keine Stammdaten
  (etwa nur gemeldet) oder keine IP-Adresse, öffnet sich zuerst sein Formular; nach dem Speichern geht
  es mit den Regeln weiter. Einen unbekannten Namen kann man von hier aus als neuen Server anlegen.
- **Alle Regeln löschen** auf der Seite eines Servers entfernt nach Rückfrage alle seine Regeln; der
  Server und seine Stammdaten bleiben.
- **Ohne Server / Systeme:** Ist jene Anwendung ausgeschaltet, legt man Server hier an, bearbeitet
  und löscht sie hier (samt ihren Regeln), und „Auswahl bearbeiten“ gilt auch für Server. „Server
  anlegen“ schlägt die Einträge der Liste Server / System vor, zu denen es noch keinen Server gibt.
- **Regeln bearbeiten:** Neue und bestehende Regeln eines Servers stehen auf einer eigenen Seite und
  werden gemeinsam gespeichert. Fehler stehen oben als Übersicht mit Sprunglinks und an dem Feld,
  das sie betreffen. **Hin- und Rückweg** (mit JavaScript) übernimmt eine neue Regel in die nächste
  freie Zeile, mit getauschter Quelle und Ziel; beide werden vor dem Speichern angezeigt.
- **Einzelne Regel:** „Bearbeiten“ und „Löschen“ stehen an jeder Regel, die das Portal zeigt: am
  eigenen Server, unter „Regeln anderer Server“, in der Netzsuche, der Matrix, der Portprüfung, dem
  Regel-Check, beim Bestätigen und im Reiter „Firewall“ der Seite eines Servers in Server / Systeme.
  Die Regel bleibt bei dem Server, an dem sie eingetragen ist; das Formular nennt ihn. Danach geht es
  zurück zur Ausgangsseite samt ihren Filtern. Es gelten dieselben Rechte wie bei „Regeln
  bearbeiten“. Betrifft die Meldung ein Ticket, führt sie zum Server der Regel.
- **Tickets in Azure DevOps:** Die neuen Ports eines Vorgangs landen auf Wunsch in einem gemeinsamen
  Ticket, die Nummer steht als Link an jeder betroffenen Regel: [azure-devops.md](azure-devops.md).
- **Server** mit **Server / System** (vollständiger Name, eindeutig, Groß-/Kleinschreibung egal; ein
  FQDN und zugleich ein Eintrag in „Server / Systeme“, siehe [systeme.md](systeme.md)), einer oder
  mehreren **Adressen** (je IP-Adresse, optional Netz (CIDR) und VLAN-ID (1–4094), z. B.
  Netzwerkkarten in verschiedenen VLANs), **Anwendung** (was genau dort läuft, z. B. eine SAP-SID;
  mehrere mit Komma), **Team** (Pflicht, siehe [systeme.md](systeme.md)), **Umgebung**
  (Vorschlagsliste mit Test, Entwicklung, Qualitätssicherung, Produktion), **Produkte** (mehrere,
  kommagetrennt, max. 20) und **Notizen** (max. 20 000 Zeichen). Wird ein Server gelöscht, gehen
  seine Regeln mit. Die Bestätigung vor jedem Löschen (Regel, alle Regeln, Client-Netz) nennt die
  Dokumente und Notizen, die darauf verweisen; danach bekommen die Zuständigen eine Aufgabe
  ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)).
- **Client-Netze** („Client-Netz anlegen“ oben rechts): für Freischaltungen, die für
  ein ganzes Netz gelten, auch wenn sein Bereich unbekannt ist. Ein Client-Netz hat einen freien
  **Namen** (z. B. „Clients Standort Nord“), optional **IP oder Netz** (leer = unbekannt; `0.0.0.0`
  wird abgelehnt), **Art des Netzes** (Vorschlagsliste mit Clients intern, VPN, Dienstleister /
  Partner, Extern), **Verantwortlich**, **Mandant** und **Notizen**.
  - Es steht **nur im Firewall-Management**, nicht in Server / Systeme; keine Inventarisierung,
    kein Team, keine Umgebung, keine Produkte. Das Formular von Server / Systeme kennt es
    nicht.
  - Regeln wie bei einem Server. Ohne bekannten Bereich steht auf der eigenen Seite der Name des
    Netzes, auch im Ticket und im Export, und die IP-Version wird nicht verglichen. Ist der
    Bereich eingetragen, muss er zur IP-Version der Regeln passen; die Suche nach einem Netz und
    „Regeln anderer Server“ finden ihn dann.
  - In der Übersicht trägt es das Kennzeichen „Client-Netz“. Statt Team, Produkte und
    Anwendung zeigen die Spalten Art, Verantwortlich und Mandant, mit dieser Vorsilbe
    in der Zelle. Filter: **Server / Client-Netze**
    und **Bereich bekannt / unbekannt**; der Filter Mandant wirkt auch über den Mandanten des Netzes.
  - Ein Client-Netz gehört keinem Team.
  - **Auf Teams eingeschränkte Benutzer** sehen jedes Client-Netz, ändern es
    aber nicht: kein „Client-Netz anlegen“, kein Bearbeiten, Löschen oder „Regeln bearbeiten“,
    in der Sammelbearbeitung wird es übersprungen; der direkte Aufruf ergibt 403. Von den
    Regeln des Netzes sehen sie die, deren Gegenstück genau eine Adresse eines Servers ihrer
    Teams ist (ein Gegenstück als Netz zählt nicht), dazu die Regeln ihrer Server, die das Netz
    nennen ([betrieb.md](betrieb.md#auf-teams-einschränken)).
  - IPv4 und IPv6; Eingaben werden normalisiert (z. B. `2001:DB8:0::1` → `2001:db8::1`,
    `10.0.0.0/255.255.255.0` → `10.0.0.0/24`).
  - Ist ein Netz angegeben, muss die IP-Adresse darin liegen. Ein Netz mit gesetzten Hostbits
    (`10.0.0.5/24`) wird mit Korrekturvorschlag abgelehnt.
  - Weitere Adressen stehen im Formular unter „Weitere Angaben“ (offen, sobald
    es eine gibt); eine Zeile leeren entfernt die Adresse,
    solange keine Regel sie nutzt. Eine Adresse darf je Server nur einmal vorkommen.
- **Firewall-Regeln** je Server: Jede Regel gilt für eine **Adresse des Servers** (Auswahl im
  Editor, sobald er mehrere hat; sonst die einzige). Der Server ist entweder **Quelle** oder **Ziel**, dazu das
  **Gegenstück** (IP-Adresse oder Netz), **Protokoll** (TCP/UDP), **Ports** (einzeln `443`, Bereich
  `8000-8100` oder Liste `22, 443, 8000-8100`; sortiert gespeichert, benachbarte zusammengefasst), **Mandant** (mehrere, kommagetrennt, max. 20), **Ticket-Nr.**
  (Ticketnummer, max. 50 Zeichen), **Formular-Link** und **Zweck** (Kurzbeschreibung).
  - Ticket-Nr. und Formular-Link stehen in der Regeltabelle direkt neben jeder Freischaltung; der
    Link öffnet in einem neuen Tab. Erlaubt sind nur absolute `http://`- bzw. `https://`-Adressen
    (kein `javascript:`, `data:`, `file:` …).
  - Der Port ist immer der **Zielport**: Ist der Server Quelle, der Port beim Gegenstück; ist er
    Ziel, der Port auf dem Server.
  - Die Regeltabelle zeigt Quelle und Ziel ausgeschrieben, die Server-IP ist hervorgehoben.
    Ausgehende Regeln (Server = Quelle) stehen zuerst.
  - Geprüft wird: gleiche IP-Version wie der Server, Gegenstück ist nicht der Server selbst,
    keine doppelte Regel. `/32` bzw. `/128` wird zur einfachen Adresse.
    Als doppelt gilt nur die genau gleiche Portliste. Überschneiden sich die Ports zweier sonst
    gleicher Regeln (443 neben 400-500), wird gespeichert, und die Seite des Servers weist
    darauf hin.
  - Die IP-Version eines Servers lässt sich nicht ändern, solange Regeln der bisherigen Version
    existieren.
  - **IP oder Netz unbekannt**: Mit dem Haken unter dem Feld gilt das Gegenstück
    als Freitext, höchstens 100 Zeichen, z. B. „Netz Standort Nord“. Ohne Haken bleibt die
    Prüfung streng, damit ein Tippfehler in einer Adresse nicht als Freitext gespeichert wird;
    eine Adresse oder ein Netz mit Haken wird abgelehnt. Die Tabellen zeigen solche Regeln mit
    dem Kennzeichen „IP unbekannt“. Für sie entfallen der Vergleich der IP-Version und der
    Vergleich mit der Adresse des Servers; die Suche nach einem Netz und „Regeln anderer
    Server“ können sie nicht finden, die Textsuche findet sie über den Namen. Ist die Adresse
    später bekannt: Regel bearbeiten, Adresse eintragen, Haken entfernen. Gespeichert wird im
    selben Feld wie bisher, ohne Schema-Update.
- **Suche nach Netz-Zugehörigkeit**: Ist der Suchbegriff eine IP-Adresse oder ein Netz
  (`10.0.20.7`, `10.0.20.0/24`, `2001:db8::/48`), zeigt die Übersicht alle **Regeln, die diese
  Adresse bzw. dieses Netz betreffen**:
  - das Gegenstück enthält die Adresse bzw. überschneidet sich mit dem Netz
    (`10.0.20.7` findet Regeln mit `10.0.20.0/24`, aber nicht mit `10.0.20.70`), oder
  - die Adresse des Servers, für die die Regel gilt, liegt darin.

  Darunter stehen die betroffenen Server. Gesetzte Hostbits werden bei der Suche ignoriert
  (`10.0.20.7/24` sucht in `10.0.20.0/24`).
- **Textsuche** für alles andere über Server / System, IP, Netz, Team, Produkte, Anwendung, Notizen
  sowie Gegenstück, Mandant, Ticket-Nr. und Zweck der Regeln (Teiltreffer, z. B. `10.0.20` oder
  `web`). Die VLAN-ID wird exakt gesucht: `20`, `VLAN 20` oder `vlan20` finden VLAN 20, aber
  nicht 120.
- **Sortieren und Filtern** (wie im Zertifikatsinventar): Ein Klick auf einen
  Spaltenkopf (Server / System, IP-Adresse, Netz, VLAN, Team, Produkte, Regeln) sortiert
  danach, ein zweiter kehrt die Richtung um; IP-Adressen und Netze werden numerisch sortiert,
  IPv4 vor IPv6 (bei mehreren Adressen nach der ersten). Filter für Team, Produkt, Mandant
  (aus den Regeln) und VLAN (jede Adresse); mit JavaScript wirken Suche und Filter
  sofort. Alles steht in der Adresse und lässt sich als Link weitergeben.
- **Nur Server mit Regeln:** Die Übersicht zeigt alle Client-Netze, aber nur Server mit mindestens
  einer Regel, auch bei Suche und Filtern. Server ohne Regeln stehen in Server / Systeme und in der
  Auswahl von „Regeln anlegen“. Ist Server / Systeme ausgeschaltet, zeigt die Übersicht alle Server.
  Der Querverweis aus anderen Anwendungen (`/servers/lookup`) öffnet auch einen Server ohne Regeln.
- **Große Bestände:** Die Übersicht zeigt 200 Einträge je Seite. Die Regeln zu einem Netz haben
  eigene Seiten. Suche, Filter und Sortierung gelten immer für alle Einträge; der CSV-Export enthält
  alle Treffer der Suche.
- **Auswahlfelder mit Vorschlagsliste** (wie im Zertifikatsinventar) für Team, Produkte
  und Mandant: Über den Pfeil rechts im Feld (oder Pfeiltaste ↓) öffnet sich jederzeit die
  vollständige Liste, beim Tippen wird gefiltert, freie Eingaben bleiben möglich. Bei Produkten
  und Mandanten wird die Auswahl kommagetrennt angehängt; bereits gewählte Einträge werden
  ausgeblendet. Ohne JavaScript greift die einfache Browser-Vorschlagsliste.
- Die **Vorschlagslisten** für Team, Produkte und Mandant werden im Portal gepflegt und
  gelten auch für das Zertifikatsinventar.
- **Adressen aus „Server / Systeme“**: Hat das System mit diesem Namen seine Daten gemeldet,
  nimmt „Adresse nachschlagen“ Adressen und Netz von dort statt aus dem DNS, und die Serveransicht
  weist auf Abweichungen hin: [systeme.md](systeme.md), „Nutzung in den anderen Anwendungen“.
- **Adresse nachschlagen**: Der Knopf unter dem Namen sucht die IP-Adresse per DNS
  und trägt sie ins leere Feld ein; eine schon eingetragene Adresse bleibt. Bei mehreren Adressen
  nennt die Seite alle, und „Alle Adressen übernehmen“ trägt die übrigen unter „Weitere
  Adressen“ ein. Liegt die Adresse im Netz eines erfassten Servers, übernimmt das Formular
  dessen Netz und VLAN zum Prüfen. Gespeichert wird erst mit „Anlegen“ oder „Speichern“.
  Kurze Namen ergänzt das Portal um die Suffixe aus Verwaltung → Firewall-Management → Server
  (`DNS_SEARCH_SUFFIXES`), der Reihe nach, zuletzt ohne Suffix. Je Name wartet es höchstens zwei
  Sekunden.
- **Weitere Adressen:** Das Formular zeigt unter „Weitere Angaben“ eine leere Zeile. Ist sie
  ausgefüllt, erscheint die nächste, bis zu 16 Adressen je Server. Ohne JavaScript
  kommt die nächste leere Zeile nach dem Speichern.
- **Hinweis nach dem Speichern:** Zeigt der Name laut DNS auf eine andere Adresse als die
  eingetragenen oder ist er nicht auflösbar, steht das auf der Serverseite. Der Server ist
  trotzdem gespeichert; nicht jeder Server hat einen DNS-Eintrag.
- **Überwachung in der Serveransicht**: Läuft das Zertifikatsinventar mit Überwachung, zeigt der
  Server die Überwachungsziele, die zu ihm gehören: gleiche Adresse (die zuletzt aufgelöste des
  Ziels) oder gleicher Name, auch nur der Teil vor dem ersten Punkt. Die Spalte „Zuordnung über“
  nennt den Grund. Sichtbar nur für Benutzer mit Zugang zum Zertifikatsinventar. Einen festen
  Verweis in der Datenbank gibt es nicht.
- **Einheitliche Feldnamen mit dem Zertifikatsinventar:** Server / System, Team, Produkte,
  Notizen und Zweck heißen in beiden Apps gleich; Fehlermeldungen sind gleich formuliert.
- **Verlinkte Gegenstücke**: Entspricht ein Gegenstück genau der IP-Adresse eines erfassten
  Servers, steht dessen Name als Link daneben (in der Serveransicht und in der Netzsuche).
  Netze werden nicht verlinkt.
  Umgekehrt zeigt die Serveransicht die Regeln anderer Server, deren Gegenstück dieser Server
  ist (Netze, die seine Adresse enthalten, eingeklappt darunter).
- **Reiter der Serveransicht:** Unter dem Kopf stehen „Firewall-Regeln“ (vorn), „Regeln anderer
  Server“, „Überwachung“ und „Verweise“ (Aufgaben, Dokumente und weitere Einträge, die auf den
  Server verweisen) als Reiter, mit Zähler. Ein Reiter fehlt, wenn es seinen Bereich für den
  Benutzer nicht gibt.
- **CSV-Export** der Regeln: in der Übersicht alle bzw. passend zur aktuellen Suche
  (`/export/rules.csv?q=…`), auf der Serverseite die Regeln dieses Servers
  (`/servers/<Nr.>/rules.csv`). Excel-kompatibel (UTF-8 mit BOM, Semikolon); Spalten: Server /
  System, Server-IP, Server-Netz, Server-VLAN, Team, Produkte, Anwendung, Server ist, Quelle, Ziel, Protokoll,
  Port, Mandant, Ticket-Nr., Formular-Link, Zweck, Gegenstück-Server. Zellen, die mit
  `=`, `+`, `-`, `@` oder Tab beginnen, erhalten ein vorangestelltes `'` (Schutz vor
  Formel-Injection).
- **Client-Netze bearbeiten**: Wer schreiben darf, kreuzt in der Übersicht Client-Netze an
  (Kopf-Haken: alle der Seite; „alle … Treffer des Filters“: auch die übrigen Seiten) und setzt für
  alle „Verantwortlich“ oder den Mandanten (hinzufügen, ersetzen oder entfernen). Die Stammdaten
  mehrerer Server setzt „Auswahl bearbeiten“ in [Server / Systeme](systeme.md). Bei einer Netzsuche lassen sich die gefundenen **Regeln** ebenso ankreuzen und ihr
  Mandant setzen. Erst eine Vorschau (bisher → neu, übersprungen mit Grund), dann „Bestätigen“;
  ein Eintrag im Änderungsprotokoll je Sammeländerung.
- **Direktlinks** (`<BASE_URL>/firewall/servers/<Nr.>`), auch über die Anmeldung hinweg.
- Strikte Content-Security-Policy; JavaScript nur für „Link kopieren“, die Vorschlagslisten, die
  Sofortsuche und die Haken der Sammelbearbeitung.

### Kommunikationsmatrix

Schaltfläche **Matrix**: wer mit wem spricht, als Tabelle und als Netzgraph.

- **Matrix:** Zeilen sind Quellen, Spalten Ziele, eine Zelle zählt die Regeln; ein Klick zeigt
  die Regeln darunter. Gruppiert nach **Team**, **Netz** oder **Server**. Die Filter
  **Team**, **Produkt** und **Umgebung** beschränken auf Regeln der Server mit diesem Wert;
  zusammen gelten alle gewählten.
- Die eigene Seite einer Regel ist ihr Server. Ein Gegenstück, das die Adresse eines erfassten
  Servers oder das Netz eines Client-Netzes ist, zählt als dieses. Sonst gilt es nach Team
  als „Unbekannt / extern“, nach Netz als das bekannte Netz, in dem es liegt (oder das Netz
  selbst), nach Server als die Adresse bzw. das Netz selbst.
- Mit Portprüfung zeigt jede Zelle ihren Stand: ✓ alle Regeln bestätigt offen, ◐ teilweise
  bestätigt, ! mindestens eine Regel nicht offen.
- **Netzgraph:** dieselben Gruppen als Knoten auf einem Kreis, Pfeile von Quelle zu Ziel, je mehr
  Regeln, desto dicker, Farbe wie in der Matrix; ein Klick auf einen Pfeil zeigt die Regeln.
  Bis 40 Gruppen; darüber gröber gruppieren oder filtern.
- Höchstens 60 Zeilen bzw. Spalten; darüber steht ein Hinweis.
- Jeden Server einzeln, zusammen mit Abhängigkeiten und von Hand gepflegten Verbindungen, zeigt
  Server / Systeme → **Verbindungen**; dort steht auch, wozu eine Regel fehlt
  ([systeme.md](systeme.md#verbindungen-zwischen-servern)).

### Portprüfung

Prüft, ob die Firewall eine Regel wirklich durchlässt: Das Portal meldet sich mit dem Konto der
Inventarisierung auf dem **Quellserver** an (WinRM bzw. SSH, wie die Inventarisierung) und baut
von dort eine TCP-Verbindung zum Ziel auf. Das Konto braucht dafür keine weiteren Rechte.
Windows nutzt `System.Net.Sockets.TcpClient`, Linux `bash` mit `/dev/tcp` (sonst `nc`).

- **Prüfbar** ist eine Regel mit Protokoll TCP, einer einzelnen Zieladresse (kein Netz, kein
  Freitext) und einer Quelle, die ein Server mit verknüpftem System auf Inventarisierung
  „automatisch“ ist. Ist der Server Ziel der Regel, ist das Gegenstück die Quelle; es muss dann
  die Adresse eines solchen Servers sein. Bei Bereichen zählt der erste Port, je Regel höchstens
  acht Ports. UDP ist nicht prüfbar.
- **Ergebnis je Port:** offen, abgewiesen (Verbindung abgelehnt: meist lässt die Firewall durch und
  kein Dienst hört, manche Firewalls weisen aber auch so ab) oder keine Antwort (3 Sekunden).
  Unter Linux mit `nc` statt `bash` heißt beides „abgewiesen“. **Bestätigt** ist eine Regel, wenn
  alle geprüften Ports offen sind.
- **Nächtliche Prüfung nur mit Schalter:** „Regeln nachts automatisch prüfen“
  (`FIREWALL_PORTCHECK_NIGHTLY`, Einstellungen des Firewall-Managements), Vorgabe aus. „Jetzt
  prüfen“ braucht den Schalter nicht.
- **Nur bis zur Bestätigung:** Mit dem Schalter prüft das Portal nachts zwischen 01:00 und 05:00 Uhr
  (Anzeige-Zeitzone) jede unbestätigte Regel höchstens alle 20 Stunden. Ist eine Regel einmal
  bestätigt, prüft es sie nicht mehr von selbst. Die Bestätigung gilt für Quelle, Ziel und Ports
  zum Zeitpunkt der Prüfung; ändert sich davon etwas, ist die Regel wieder unbestätigt.
- **„Jetzt prüfen“** an der Regel (Detailseite des Servers, Spalte „Portprüfung“) oder auf der
  Seite **Portprüfung** geht immer, mit der Rolle „Benutzer“. Findet eine erneute Prüfung die Regel
  nicht offen, ist die Bestätigung weg und die Regel wird wieder nachts geprüft.
- **Seite Portprüfung:** alle Regeln nach Stand, ein Reiter mit Zähler je Stand (nicht offen,
  Prüfung gescheitert, noch nicht geprüft, bestätigt offen), dazu im Reiter „Nicht prüfbar“ die
  Gründe, warum Regeln nicht prüfbar sind. Vorn steht der erste Reiter mit Einträgen.
- Vor jeder Prüfung gilt dieselbe Vorprüfung wie bei der Inventarisierung: Name auflösbar,
  Adresse im erlaubten Netz, Konto bzw. SSH-Schlüssel hinterlegt. Fehler kommen ohne Rohmeldung
  zurück. Die Läufe stehen unter Info → Letzte Läufe („Portprüfung der Firewall-Regeln“).
- Gespeichert wird je Regel das letzte Ergebnis (Tabelle `firewall_rule_checks`, Migration 105).
- Nur mit der Anwendung Server / Systeme; ohne sie fehlt die Verknüpfung zum System.

### Regel-Check

Schaltfläche **Regel-Check**: welche eingetragenen Regeln überflüssig oder riskant sind. Das Portal
vergleicht nur sein Verzeichnis; es fragt keine Firewall ab und ändert nichts.

| Befund | Wann |
|---|---|
| sehr großes Netz | Quelle oder Ziel ist ein Netz ab /16 (IPv6: /48) oder größer |
| Verwaltungsport für ein Netz | SSH, SMB, RDP, VNC oder WinRM aus einem Netz größer als /24 (IPv6: /64) |
| unverschlüsselter Fernzugang | FTP, Telnet, TFTP, rexec, rlogin oder rsh |
| sehr viele Ports | mehr als 1000 Ports in einer Regel |
| schon abgedeckt | eine andere Regel desselben Servers erlaubt schon alles, was diese erlaubt (gleiche Adresse, Richtung und Protokoll) |

- **Akzeptieren:** Mit einer Begründung (höchstens 500 Zeichen) wandert der Befund in den Reiter
  „Akzeptiert“, mit Name und Zeitpunkt. Ändern sich Quelle, Ziel, Ports oder der Befund, steht die
  Regel wieder unter „Auffällig“. „Wieder öffnen“ nimmt die Annahme zurück.
- **CSV exportieren:** alle Befunde samt Begründung.
- Regeln mit unbekannter IP lassen sich nur nach ihren Ports beurteilen. Abgedeckt meldet das
  Portal nur, wenn eine einzelne Regel genügt, nicht mehrere zusammen, und nicht über zwei Server
  hinweg.

### Regeln bestätigen

Damit niemand vergessene Regeln stehen lässt, bestätigt jemand regelmäßig, was noch gebraucht wird.

- **„Regeln bestätigen“** auf der Seite des Servers: ankreuzen, was noch gebraucht wird. Was
  offen bleibt, ändert sich nicht; Überflüssiges dort löschen. Das geht immer, auch ohne Abstand.
- **Abstand:** „Regeln bestätigen lassen alle (Monate)“ (`FIREWALL_REVIEW_MONTHS`), Vorgabe 0 = aus.
  Fällig ist eine Regel, wenn ihre letzte Bestätigung so lange her ist, ohne Bestätigung ab dem
  Anlegen. Eine Änderung an der Regel zählt nicht als Bestätigung. Beim ersten Einschalten sind
  deshalb alle Regeln fällig, die älter als der Abstand sind.
- **Aufgabe:** Mit der Anwendung Aufgaben entsteht je Server eine Aufgabe für alle fälligen Regeln
  ([aufgaben.md](aufgaben.md), „Aufgaben aus Abläufen“).
- Der Reiter „Zu bestätigen“ im Regel-Check zeigt alle fälligen Regeln, auch die der Client-Netze;
  diese bekommen keine Aufgabe, weil sie keinem Team gehören.

## Einstellungen

Verwaltung → Firewall-Management: Abstand der Bestätigungen, Tickets, Ticket-Vorlage, Kachel auf der Startseite. Alle Einstellungen des Portals:
[konfiguration.md](konfiguration.md).

## Rollen

Admins dürfen alles. Für alle anderen gilt die Rolle in dieser Anwendung (Verwaltung → Benutzer):
„Benutzer“ liest und schreibt, „Nur-Lesen“ liest, „Kein Zugriff“ sieht die Anwendung nicht.
Einzelheiten: [betrieb.md](betrieb.md), „Rolle je Anwendung“.

## Änderungsprotokoll

Jede gelungene Aktion steht mit Namen und Ziel im Änderungsprotokoll (Verwaltung →
Änderungsprotokoll): „Client-Netz anlegen“, „Client-Netz ändern“, „Client-Netz löschen“,
„Firewall-Regeln speichern“, „Firewall-Regel löschen“, „Firewall-Regeln löschen“ (alle eines Servers,
mit der Zahl), „Firewall-Ticket anlegen“ und „Firewall-Ticket erneut anlegen“ (mit
der Ticketnummer; ein Fehlschlag steht mit dem Grund und dem Ergebnis „fehlgeschlagen“ dabei),
„Firewall-Ticket verwerfen“, „Firewall-Regeln bestätigen“ (Server und Zahl), „Firewall-Befund
akzeptieren“, „Firewall-Befund wieder öffnen“, „Firewall-Port prüfen“ (nur „Jetzt prüfen“; die nächtlichen Läufe
stehen unter Letzte Läufe) und „Client-Netze: Sammeländerung“ bzw. „Regeln: Sammeländerung“ (Feld,
Wert, Zahl und Namen, übersprungene; gekürzt auf 200 Zeichen), dazu „Server anlegen“ und „Server ändern“. Ohne
Server / Systeme kommen „Server löschen“ und „Server: Sammeländerung“ dazu. Abgewiesene und gescheiterte Anfragen
stehen mit Methode und Pfad darin.

## API

| Endpunkt | Wirkung |
|---|---|
| `GET /api/v1/firewall/servers` | Server mit Adressen und Zahl der Regeln lesen |
| `POST /api/v1/firewall/servers/<Nr.>/rules/<Nr.>/ticket` | Ticket mit allen Ports einer Regel anlegen |

Anmeldung, Tokens und Antworten: [api.md](api.md).

## Grenzen

- Das Portal konfiguriert keine Firewall. Es führt Server und Regeln als Verzeichnis und legt
  auf Wunsch Tickets an.
