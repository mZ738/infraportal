# Software

Anwendung unter `/software/`: Ordner mit Installern (MSI oder EXE), die jeweils
höchste Version darin und welche inventarisierten Server eine ältere Version installiert haben. Das
Portal installiert ein Produkt auch auf einem Server.

## Produkte und Ordner

- **Ein Produkt ist ein Ordner**, z. B. `\\dateiserver.example.com\software\notepad++`. Gelesen werden die `.msi`-
  und `.exe`-Dateien direkt darin, nicht in Unterordnern, höchstens 100.
- **Einzeln angelegt (Vorgabe):** Ein Admin legt jedes Produkt mit Name, Ordner und
  **Team** an („Produkt anlegen“). Es wird sofort eingelesen.
- **Team** (freiwillig): Wert aus der gemeinsamen Vorschlagsliste „Team“
  ([vorschlagslisten.md](vorschlagslisten.md)); es bestimmt, wer das Produkt sieht, wenn Benutzer
  auf Teams eingeschränkt sind. **Ohne Team ist es Standard-Software:** Alle sehen das Produkt und
  installieren es, aber nur auf den Servern, die sie sehen, bei Eingeschränkten also auf denen ihrer
  Teams. Ändern, Zuordnung bestätigen, Parameter setzen und löschen dürfen Standard-Software nur
  Benutzer ohne Einschränkung; einlesen dürfen alle mit Schreibrecht. Eingeschränkte geben beim
  Bearbeiten ein eigenes Team an. Produkte aus dem Stammordner kommen ohne Team, sind also zunächst
  Standard-Software.
- **Auswahl bearbeiten**: Wer schreiben darf, kreuzt in der Produktliste Produkte
  an (oder „alle … Treffer“, hier alle Produkte) und setzt für alle das Team (leer =
  Standard-Software); die Liste zeigt es als Spalte. Eingeschränkte setzen nur ein eigenes, und
  die Vorschau überspringt für sie Standard-Software. Erst eine Vorschau, dann „Bestätigen“; ein Eintrag im
  Änderungsprotokoll je Sammeländerung.
- **Stammordner (wahlweise):** Ist unter Verwaltung → Software ein Stammordner
  gesetzt, wird beim Einlesen jeder seiner Unterordner ein Produkt. Ein entferntes Produkt aus dem
  Stammordner bleibt ausgeblendet; legt ein Admin denselben Ordner von Hand an, kommt es zurück.
- **Löschen:** Die Bestätigung nennt die Dokumente und Notizen, die auf das Produkt verweisen;
  danach bekommen die Zuständigen eine Aufgabe
  ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)).
- **Pfade:** UNC (`\\server\freigabe\ordner`, gelesen über SMB mit dem Lesekonto) oder ein
  absoluter lokaler Pfad (`/mnt/software` im Container, `D:\Software` unter Windows).

## Einlesen

- Das Portal lädt jede Datei einmal in einen eigenen Ordner unter Temp, bildet die SHA-256-Prüfsumme
  und liest die Angaben, ohne die Datei auszuführen; danach löscht es die Kopie. Unveränderte
  Dateien (gleiche Größe und Änderungszeit) lädt es beim nächsten Lauf nicht erneut.
- **MSI** (`pymsi`): ProductVersion, ProductName, Manufacturer, ProductCode, UpgradeCode.
- **EXE** (`pefile`): numerische Dateiversion, Produktname und Firma aus der Versionsressource;
  die Art (NSIS, Inno Setup, InstallShield) am Manifest oder an einer Kennung im Dateianfang.
- **Verglichen** wird die numerische Version auf vier Stellen, fehlende Stellen zählen als 0; bei
  MSI nur drei, weil Windows Installer die vierte nicht beachtet. Den Text „ProductVersion“ einer
  EXE nutzt das Portal nicht: Notepad++ 8.9.9.1 meldet dort `8.991`.
  Nennt die Registry genau drei Stellen und stimmen sie mit dem Paket überein
  (`8.9.9` gegen `8.9.9.1`), gilt die Installation als aktuell. Manche EXE tragen die vierte
  Stelle nicht ein. Ist wirklich `8.9.9.0` installiert und `8.9.9.1` verfügbar, fällt das
  deshalb nicht auf.
- **Zeitplan:** eine Minute nach dem Start, dann im eingestellten Abstand (Vorgabe 24 Stunden);
  „Alle Ordner jetzt einlesen“ und „Jetzt einlesen“ je Produkt für Admins.
- **Fehler** stehen beim Produkt („Lesefehler“ mit Grund, etwa `STATUS_ACCESS_DENIED`) oder bei der
  einzelnen Datei („Version nicht lesbar“, „größer als … MB“). Die bisher gelesenen Dateien
  bleiben stehen, wenn der Ordner einmal nicht erreichbar ist.

## Zuordnung zur installierten Software

Die installierte Software kommt aus [Server / Systeme](systeme.md). Ein Produkt passt zu einem
Eintrag, wenn

1. eine MSI-Datei im Ordner denselben **UpgradeCode** trägt wie der installierte Eintrag. Das gilt
   ohne Bestätigung, weil der UpgradeCode über Versionen gleich bleibt; oder
2. ein Admin eine **Regel** bestätigt hat: Name des Uninstall-Schlüssels (z. B. `Notepad++`,
   `Git_is1`) **oder** Anfang des Anzeigenamens, wahlweise mit Hersteller.

Ohne beides steht das Produkt auf „Zuordnung prüfen“ und zeigt keine Updates. Die Seite des
Produkts schlägt Regeln aus dem Inventar vor: Anwendungen, deren Name den Produktnamen oder den
Produktnamen aus der Datei enthält, gruppiert nach Schlüssel, Namensanfang ohne Version und
Hersteller. „Übernehmen“ bestätigt einen Vorschlag; „Regel von Hand“ erlaubt eigene Werte.

Der Hersteller in der Registry weicht oft von der Firma in der Datei ab (Notepad++: „Notepad++
Team“ installiert, „Don HO …“ in der EXE). Die Regel nutzt deshalb die Angaben aus dem Inventar.

Die Inventarisierung meldet dafür je Anwendung den Namen des Uninstall-Schlüssels und
bei MSI den UpgradeCode. Systeme zeigen beides erst nach ihrer nächsten Abfrage oder Meldung; bis
dahin passt nur eine Regel über den Namen.

## Seiten

**CSV-Export** (in allen Anwendungen gleich: UTF-8 mit BOM für Excel, Semikolon,
Schutz vor Formeln): „Verfügbare Updates“ (`/software/updates.csv`) und die Produkte
(`/software/products.csv`).

- **Produkte:** Verfügbare Version, auf wie vielen Servern installiert, wie viele mit Update,
  Stand der Zuordnung, letztes Einlesen.
- **Produkt:** Dateien mit Version, Art, Hersteller, UpgradeCode, Größe und SHA-256; Zuordnung mit
  Vorschlägen; Server mit installierter Version und Stand („Update auf …“, „aktuell“, „neuer als
  der Ordner“, „Version nicht vergleichbar“).
- **Verfügbare Updates:** alle Server mit älterer Version, je Produkt; darunter die Produkte ohne
  Zuordnung.
- **Server / Systeme:** Die Seite eines Systems zeigt „Verfügbare Updates“ mit Verweis auf das
  Produkt, wenn der Benutzer die Anwendung Software sieht. In der Tabelle der installierten
  Anwendungen steht neben jeder mit Update „Update auf …“; der Knopf öffnet die Installation mit
  diesem Server vorgewählt.
- **Soll/Ist**: siehe unten.

## Soll/Ist

Beim Produkt steht im Abschnitt **Soll**, auf welche Server es gehört. Es gibt drei Wege, die
sich ergänzen:

- **auf allen Windows-Servern**;
- **Pflicht im Team** – Server, deren Team in der Liste steht;
- **Pflicht bei Produkt** – Server, an denen eines dieser Produkte eingetragen ist.

Team und Produkte eines Servers kommen aus seinem Eintrag im Firewall-Management, der mit
dem System verknüpft ist; ein eigenes Rollenfeld gibt es nicht. Groß- und Kleinschreibung zählen
nicht. In Frage kommen dieselben Server wie bei der Installation: Windows mit einer Meldung im
Inventar.

**Ist** ist die letzte Inventarisierung, verglichen über dieselbe Zuordnung wie bei den Updates
(UpgradeCode oder bestätigte Regel). Ein Produkt ohne Zuordnung steht als „nicht prüfbar“ da.

Die Seite **Soll/Ist** (`/software/soll`) zeigt je Produkt, auf wie vielen Servern es sein soll
und wo es fehlt, und darunter alle Lücken je Server mit dem Grund. **Nachinstallieren** öffnet
die gewohnte Installation dieser Anwendung mit den fehlenden Servern vorgewählt (höchstens 100);
installiert wird erst dort, mit Konto und Passwort. SCCM ist nicht beteiligt.

Das Soll ändert, wer schreiben darf; bei Standard-Software (ohne Team) nur Benutzer ohne
Einschränkung. Jede Änderung steht als „Software-Soll ändern“ im Änderungsprotokoll. Neue Spalten
`software_products.required_all`, `required_teams`, `required_products` (Migration 107).

## Installation auf Servern

Auf der Seite eines Produkts, Abschnitt „Installation“, oder über „Aktualisieren“ in der Liste
„Installiert auf“. Installiert wird immer die Datei mit der höchsten Version im Ordner, auf
Windows-Servern, die in „Server / Systeme“ eine Meldung haben.

**Mehrere Server:** Die Seite „installieren“ zeigt die Server als Ankreuzliste mit der bisher
installierten Version (höchstens 100 je Start); „Alle Server mit Update vorwählen“ kreuzt sie
an. Über der Liste steht das Feld „Server suchen“: Es blendet beim Tippen die Server
aus, die nicht passen (Name und Stand, etwa „Update möglich“). Angekreuzte Server bleiben immer
sichtbar, damit nichts installiert wird, das gerade nicht zu sehen ist; Enter im Suchfeld
startet nichts, Esc leert es. Das Feld braucht JavaScript, ohne bleibt die Liste vollständig.
Je Server entsteht ein Auftrag. Die Aufträge laufen **nacheinander** mit demselben Konto und
Passwort, ein wartender steht als „wartet“ in der Liste. Schlägt einer fehl, geht es mit dem
nächsten weiter. **Ausnahme:** Weist ein Server die
Anmeldung ab, starten die übrigen nicht und stehen als „nicht gestartet“ da; dasselbe Konto
würde dort ebenso scheitern und nur auf die Kontosperre zählen. Die Übersicht eines Starts
(`/software/jobs?batch=<Nummer>`) zeigt alle seine Server und lädt neu, solange einer offen ist.

**Eingrenzen nach Produkt und Umgebung:** Über der Liste stehen zwei Auswahlfelder mit den Produkten und
Umgebungen, die an den Servern eingetragen sind („Server / Systeme“, Formular des Servers).
„Eingrenzen“ zeigt nur die passenden Server und wählt die vor, auf denen eine ältere Version liegt;
„Alle gezeigten ankreuzen“ (braucht JavaScript) nimmt auch die übrigen der Liste. Ein Server ohne
Eintrag erscheint nur ohne Filter.

**Von Umgebung zu Umgebung:** siehe [unten](#von-umgebung-zu-umgebung).

1. Die Seite „installieren“ zeigt Datei, Version, den Aufruf auf dem Server und die bisher
   installierte Version und fragt nach **Konto und Passwort**. Das Konto ist mit dem angemeldeten
   Benutzer vorbelegt und änderbar (getrenntes Admin-Konto, lokales Konto). Es braucht lokale
   Administratorrechte auf dem Server. Ein lokales Konto des Servers steht als
   `SERVERNAME\benutzer`; ohne den Servernamen weist SMB die Anmeldung ab
   (`SMBAuthenticationError`).
2. Das Portal kopiert die Datei mit diesem Konto per SMB nach `\\<server>\C$\Windows\Temp`,
   vergleicht die SHA-256 der Kopie mit der beim Einlesen gebildeten und startet die Datei per
   WinRM lokal auf dem Server. Kein CredSSP, keine Delegation.
3. Es wartet auf das Ende, löscht die Datei und fragt den Server neu ab, wenn die
   Inventarisierung durch das Portal eingeschaltet ist. Die Seite des Auftrags zeigt Ergebnis,
   Rückgabecode und die Version vorher und nachher; sie lädt neu, solange der Auftrag läuft.

| Art | Aufruf | Erfolg |
|---|---|---|
| MSI | `msiexec.exe /i "<Datei>" /qn /norestart /l*v "C:\Windows\Temp\portal-install-<Nummer>.log"` | 0; 1641 und 3010 gelten als „installiert, Neustart ausstehend“ |
| NSIS | `<Datei> /S` | 0 |
| Inno Setup | `<Datei> /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-` | 0 |
| InstallShield, EXE unbekannter Art | erst mit eigenen Parametern | 0 |

- **Eigene Parameter** je Produkt ersetzen die Vorgabe der Art (höchstens 500 Zeichen, eine
  Zeile). Bei MSI ergänzt das Portal `/i <Datei>` und das Log.
- **Das Passwort** lebt nur im Speicher des Auftrags. Es steht in keiner Tabelle, keinem Log und
  keiner Fehlermeldung; Fehler der Verbindung erscheinen als Grund (z. B.
  `STATUS_ACCESS_DENIED`, „Anmeldung abgelehnt“), nie als Rohtext.
- **Kein Neustart:** Bei der Installation eines Produkts startet das Portal keinen Server
  neu; `/norestart` gehört zur Vorgabe. (Anders bei Updates über den SCCM-Client, siehe unten.)
- **Zeitgrenze** (Vorgabe 30 Minuten): Danach beendet das Portal das Programm auf dem Server und
  meldet den Auftrag als fehlgeschlagen. Ein Programm, das auf eine Eingabe wartet, endet so.
  Dabei endet der ganze Prozessbaum (`taskkill /T`), also auch ein Programm, das das
  Setup selbst gestartet hat. Nicht erfasst sind Aktionen, die der Windows-Installer-Dienst
  ausführt (MSI): Sie laufen in dessen Prozess, nicht als Kind des Setups.
- **Eine Installation je Server** zur selben Zeit; auch ein wartender Auftrag belegt seinen
  Server. Wird das Portal währenddessen neu gestartet, steht der laufende Auftrag danach als
  fehlgeschlagen mit unbekanntem Ergebnis da, wartende als „nicht gestartet“. Das Passwort ist
  dann weg; die übrigen Server brauchen einen neuen Start.
- **Zeitpunkt**: „Im nächsten Fenster“ (Vorgabe) startet je Server, sobald dessen Fenster offen ist;
  ist es offen, sofort. „Zum Zeitpunkt“ startet alle gewählten Server zu Datum und Uhrzeit
  (TT.MM.JJJJ HH:MM), die im Fenster jedes Servers liegen müssen. „Sofort, auch außerhalb des Fensters“ dürfen nur Admins; das
  Änderungsprotokoll nennt dann die Server, deren Fenster zu war. Ein Start liegt höchstens **72
  Stunden** in der Zukunft: Bis dahin lebt das Passwort nur im Speicher des Portals, nie in der
  Datenbank. Ist das Fenster beim Start eines Servers schon wieder zu (der vorige lief lange),
  wartet er auf das nächste; liegt das nach den 72 Stunden, steht er als „nicht gestartet“ da.
  Server mit offenem Fenster kommen zuerst an die Reihe. Wartende Aufträge lassen sich auf ihrer
  Seite einzeln oder für den ganzen Start **abbrechen** (Änderungsprotokoll „Software-Installation
  abbrechen“); laufende laufen zu Ende. Eine Änderung der Fenster gilt für neue Aufträge, nicht für
  schon wartende.
- **Voraussetzungen im Netz:** vom Portal zum Server SMB (445) und WinRM (Port, TLS und
  Anmeldeverfahren wie unter Verwaltung → Anbindungen, „Zugang zu Windows-Servern“);
  die Freigabe `C$` muss für das Konto erreichbar sein.
- **Installationen** (`/software/jobs`): die letzten 200 Aufträge mit Ergebnis, auch für
  „Nur-Lesen“.

## Updates über den SCCM-Client installieren

Einstieg ist die Patch-Suche in „Server / Systeme“: „Installieren, wo bereitgestellt“ öffnet
`/software/patches/<Artikel>/install`. Das Portal bringt dabei keine Datei auf den Server. Es
meldet sich per WinRM am Server an und beauftragt dessen Client des Configuration Manager
(`CCM_SoftwareUpdatesManager.InstallUpdates`), wie „Installieren“ im Softwarecenter.

- **Nur bereitgestellte Updates**: Der Client nimmt nur Updates
  an, die dem Server zugewiesen sind. Die Seite listet deshalb die Windows-Server, denen das
  Update laut der letzten vollen Abfrage bereitgestellt und noch offen ist. Ein Server, auf dem
  der Patch fehlt, ohne bereitgestellt zu sein, steht nicht in der Liste; dort muss das Update
  erst im Configuration Manager zugewiesen werden. Woher und was installiert wird, bestimmt
  weiter der Configuration Manager.
- **Eingrenzen nach Produkt und Umgebung**: Über der Liste stehen zwei Auswahlfelder mit den
  Produkten und Umgebungen, die an diesen Servern eingetragen sind („Server / Systeme“, Formular des
  Servers). „Eingrenzen“ zeigt nur die passenden Server und wählt sie neu vor. Ein Server ohne
  Eintrag erscheint nur ohne Filter. Die Felder fehlen, wenn an keinem der Server etwas eingetragen
  ist.
- **Vorgewählt** sind die Server, auf denen noch zu installieren ist. Wer nur auf den Neustart
  wartet, steht als „schon installiert“ dabei und ist nicht angekreuzt.
- **Zeitpunkt, Konto, Aufträge** wie bei der Installation eines Produkts: „im nächsten Fenster“
  (Vorgabe), „zum Zeitpunkt“, „sofort“ nur für Admins; je Server ein Auftrag, nacheinander;
  höchstens 100 Server je Start; wartende lassen sich abbrechen; weist ein Server die Anmeldung
  ab, starten die übrigen nicht. Ein Server trägt zur selben Zeit nur einen Auftrag, gleich
  welcher Art. Die Aufträge stehen mit denen der Produkte unter `/software/jobs`.
- **Neustart**: je Start wählbar, nur Admins. Mit dem Haken
  startet das Portal einen Server neu, wenn dessen Client nach der Installation einen Neustart
  verlangt **und** das Fenster des Servers in dem Moment offen ist (`shutdown.exe /r /t 60`,
  Grund „geplant, Hotfix“). Bei „sofort“ außerhalb des Fensters installiert das Portal also,
  startet aber nicht neu. Ohne Haken startet es nie neu; der Server steht dann als „Neustart
  ausstehend“ im Patch-Stand, und der Client startet nach seiner eigenen Frist. Ob der Server
  nach dem Neustart wieder erreichbar ist, prüft das Portal nicht.

| Ergebnis des Auftrags | Bedeutung |
|---|---|
| installiert | Der Client nennt das Update nicht mehr als offen |
| installiert, Neustart ausstehend | Der Client verlangt einen Neustart; mit Haken und offenem Fenster löst das Portal ihn aus |
| angestoßen, noch nicht abgeschlossen | Die Zeitgrenze (Vorgabe 30 Minuten, wie bei Produkten) ist erreicht, oder der Client wartet selbst (eigenes Wartungsfenster, Anmeldung). Das Portal bricht nichts ab, der Client arbeitet weiter; den Ausgang zeigt die nächste volle Abfrage des Servers |
| fehlgeschlagen | Der Client meldet einen Fehler (mit Code wie `0x80240020`) oder lehnt den Auftrag ab; oder WinRM scheitert |
| nicht gestartet | Der Client nennt das Update nicht mehr: inzwischen installiert oder nicht mehr bereitgestellt; oder abgebrochen |

Nach „installiert“ und „Neustart ausstehend“ fragt das Portal den Server neu ab, wenn die
Inventarisierung durch das Portal eingeschaltet ist; nicht nach einem ausgelösten Neustart.

**Voraussetzungen:** WinRM vom Portal zum Server (wie unter Verwaltung → Anbindungen), ein Konto
mit lokalen Administratorrechten, der Client des Configuration Manager auf dem Server. SMB wird
nicht gebraucht.

**Nicht gemessen:** Der Aufruf im Client ist mit einer Attrappe getestet, an keinem echten
Server. Annahmen: Der Client nimmt den Aufruf über WinRM an; ein früher gescheitertes Update
steht bis zum neuen Versuch noch auf „Fehler“, weshalb ein Fehler in den ersten 60 Sekunden
nicht als Ergebnis zählt; ob der Client außerhalb seines eigenen Wartungsfensters sofort
installiert oder wartet, hängt von der Bereitstellung ab.

## Von Umgebung zu Umgebung

Erst die Testumgebung, dann der Rest: Dabei hilft das Portal bei Produkten und bei Updates über den
SCCM-Client. Grundlage sind Produkt und Umgebung, wie sie am Server stehen. Die Namen der Umgebungen
sind frei; keiner hat eine besondere Bedeutung.

- **Hinweis vor dem Start:** Über dem Knopf „installieren“ steht je Produkt der gewählten Server, ob
  dieselbe Version schon in einer **anderen** Umgebung desselben Produkts installiert ist, auf welchen
  Servern und wann zuletzt. „Schon installiert“ heißt: Ein Auftrag des Portals ist dort gelungen, oder
  das Inventar meldet genau diese Version (dann ohne Zeitpunkt). Bei Updates zählen nur Aufträge des
  Portals. Der Hinweis sperrt nichts. Er fehlt für Produkte, die nur in einer Umgebung vorkommen, und
  für Server ohne Produkt oder Umgebung.
- **„Weiter mit den übrigen Umgebungen“** steht auf der Seite des Auftrags und in der Übersicht des
  Starts, wenn **alle** Server des Starts gelungen sind („installiert“ oder „Neustart ausstehend“).
  Der Knopf öffnet die Seite „installieren“ mit den Servern derselben Produkte in allen Umgebungen, die
  noch nicht dran waren, ohne die, auf denen die Version schon liegt (höchstens 100). Er startet
  nichts: Auswahl prüfen, Zeitpunkt wählen, Konto und Passwort neu eingeben. Liegt inzwischen eine andere
  Version im Ordner, fehlt der Knopf.
- **Einschränkung auf Teams:** Verglichen und vorgeschlagen werden nur Server, die der Benutzer sieht.

## Wartung während einer Installation

Mit „Alarme während einer Installation stummschalten“ (Verwaltung → Software, Vorgabe **aus**, braucht
die Anwendung [Monitoring](monitoring.md)) trägt das Portal zu jedem Auftrag eine Wartung für **diesen
einen Server** ein, sobald der Auftrag dort beginnt; ein wartender Auftrag schaltet noch nichts
stumm. Das gilt für die Installation eines Produkts und für Updates über den SCCM-Client, nicht für
„SCCM neu abfragen“ und das Ausrollen von Zertifikaten. Die Wartung steht wie jede andere unter
Monitoring → Wartung und lässt sich dort vorzeitig aufheben.

- **Ende:** wenn der Auftrag beendet ist und kein Alarm mehr offen ist, der erst durch ihn entstand.
  Die Regeln halten einen Alarm nach der Störung noch 30 Minuten; ohne dieses Warten käme zu jedem
  Neustart nachträglich ein „nicht erreichbar“. Besteht ein solcher Alarm länger als 35 Minuten nach
  dem Auftrag, ist er echt: Die Wartung endet, und er wird gemeldet.
- **Nach einem Neustart** zählt das erst, wenn der Server weg war, am Port für WinRM wieder
  antwortet und seitdem 5 Minuten vergangen sind. Das gilt für den Neustart, den das Portal bei einem
  Update auslöst, und für MSI-Pakete, die selbst neu starten (Rückgabecode 1641).
- **Obergrenze:** Zeitgrenze einer Installation plus 60 Minuten, höchstens zwei Stunden. Das Ende
  steht von Anfang an im Alertmanager. Ein Server bleibt also nie länger stumm, auch wenn das
  Portal ausfällt. Nach einem Neustart des Portals geht es mit dem gespeicherten Stand weiter.
- **Danach** meldet das Portal wie nach jeder Wartung, was noch offen ist:
  [Nach der Wartung](monitoring.md#nach-der-wartung).
- **Alertmanager nicht erreichbar:** Die Installation läuft trotzdem, mit Alarmen; im Protokoll des
  Portals steht eine Warnung.
- **Grenzen:** Arbeitet der SCCM-Client nach der Zeitgrenze weiter („angestoßen“), ist die Wartung
  dann schon zu Ende. Alarme, die bereits vor der Installation offen waren, sind währenddessen
  ebenfalls stumm.

## SCCM neu abfragen

Fehlt ein Patch an einem Server, oder nennt der Client ihn gar nicht („nicht gefunden“), kann der
Stand des Clients schlicht alt sein. Das Portal stößt dann im Client des Configuration Manager
zwei Aktionen an, wie „Aktionen“ in der Systemsteuerung des Clients:

| Aktion | Kennung | Aufruf |
|---|---|---|
| Update-Scan | `{00000000-0000-0000-0000-000000000113}` | `SMS_Client.TriggerSchedule` in `root\ccm` |
| Bewertung der Bereitstellungen | `{00000000-0000-0000-0000-000000000108}` | wie oben, danach |

Installiert wird dabei nichts.

- **Einstieg:** in der Patch-Suche der Knopf „SCCM neu abfragen“ je Zeile mit Stand „fehlt“ oder
  „nicht gefunden“ und oben „SCCM neu abfragen, wo er fehlt“; auf der Seite eines Servers bei
  den bereitgestellten Updates. Alle führen auf `/software/sccm-scan`. Die Knöpfe sieht, wer die
  Anwendung Software sieht; starten darf, wer dort schreiben darf.
- **Server wählen:** Mit einer KB-Nummer stehen die Windows-Server zur Wahl, an denen der Patch
  fehlt oder nicht gefunden wurde; vorgewählt sind die, an denen er fehlt. Ohne KB-Nummer (von
  der Seite eines Servers) stehen alle Windows-Server mit einer Meldung zur Wahl. Eingrenzen nach
  Produkt und Umgebung wie beim Installieren; höchstens 100 Server je Start.
- **Konto:** Konto und Passwort wie beim Installieren, nur für diesen Auftrag. Der Start erfolgt
  sofort; ein Installationsfenster gilt hier nicht, weil der Scan am Server nichts ändert.
- **Aufträge:** je Server ein Auftrag unter `/software/jobs`, nacheinander; ein Server trägt zur
  selben Zeit nur einen Auftrag, gleich welcher Art. Weist ein Server die Anmeldung ab, starten
  die übrigen nicht. Start und Ergebnis stehen im Änderungsprotokoll.
- **Danach:** Der Client braucht für Scan und Bewertung einige Minuten. Das Portal fragt den
  Server nach der eingestellten Zeit (Vorgabe 10 Minuten) voll neu ab; erst danach zeigt die
  Patch-Suche den neuen Stand. Ein Neustart des Portals in dieser Zeit verwirft die Abfrage; dann
  gilt die nächste reguläre. Ohne Inventarisierung durch das Portal bleibt es beim Anstoßen.

| Ergebnis des Auftrags | Bedeutung |
|---|---|
| angestoßen, noch nicht abgeschlossen | Der Client hat beide Aktionen angenommen; das Portal wartet nicht auf deren Ende |
| fehlgeschlagen | WinRM scheitert, oder der Client nimmt eine Aktion nicht an (kein Client auf dem Server, fehlende Rechte); die Meldung nennt die Aktion und den Typ des Fehlers |

**Nicht gemessen:** Der Ablauf ist mit einer Attrappe getestet, an keinem echten Client. An
einem Server ohne Client (Windows Server 2025) endete der Auftrag nach der Anmeldung
über WinRM mit „Der Client hat ‚Update-Scan‘ nicht angenommen (ManagementException)“.
Annahmen: Der Aufruf braucht lokale Administratorrechte; es genügt, die Bewertung direkt nach
dem Scan anzustoßen, ohne dessen Ende abzuwarten; zehn Minuten reichen dem Client in der Regel.

## Zertifikat auf Server ausrollen

Das Portal bringt ein Zertifikat samt privatem Schlüssel auf Windows-Server und stellt
IIS-Bindungen darauf um. Einstieg ist das Zertifikatsinventar: Beim Hochladen oder Ersetzen der
Haken „Danach auf Server ausrollen“, oder auf der Seite eines Zertifikats „Auf Server
ausrollen“ ([zertifikate.md](zertifikate.md)). Die Seite hier heißt „Zertifikat ausrollen“.

- **Was abgelöst wird:** Zur Wahl stehen die Zertifikate, die laut letzter Abfrage an einer
  HTTPS-Bindung eines Windows-Servers hängen (Speicher „Eigene Zertifikate“). Beim Ersetzen ist
  das bisherige Zertifikat vorgewählt.
- **Voraussetzung: Das Portal muss die Bindungen kennen.** Sie kommen aus der Inventarisierung,
  und IIS liest die Abfrage nur mit Administratorrechten auf dem Server
  ([systeme.md](systeme.md)). Nennt die Seite des Servers bei der letzten Abfrage
  „IIS (nicht lesbar)“, steht für ihn keine Bindung zur Wahl, auch wenn das Konto des Auftrags
  Administrator ist. Abhilfe: dem Abfragekonto die Rechte geben oder den Server über das
  Sammelskript melden lassen („extern“).
  Beobachtet mit Windows Server: Ein **lokales** Abfragekonto in der Gruppe der
  Administratoren reichte allein nicht, die Abfrage meldete weiter „IIS (nicht lesbar)“. Erst
  mit dem Registry-Wert `LocalAccountTokenFilterPolicy = 1` (unter
  `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System`) war sie vollständig.
  Der Wert gilt für alle lokalen Administratorkonten des Servers bei einer Anmeldung über das
  Netz. Mit einem Domänenkonto ist das nicht gemessen.
- **Bindungen:** Alle Bindungen mit dem abgelösten Zertifikat stehen je Server zum Ankreuzen
  und sind vorgewählt; höchstens 100 Server und 50 Bindungen je Server und Start.
- **Altes Zertifikat:** Auf Wunsch entfernt der Auftrag es samt privatem Schlüssel, aber nur,
  wenn alle gewählten Bindungen umgestellt sind und keine IIS-Bindung des Servers es mehr nutzt.
  Ohne den Haken bleibt es im Speicher; der Rückweg ist dann, die Bindung zurückzustellen.
- **Sites danach neu starten** (Vorgabe: aus): Ohne den Haken startet das Portal keine
  Site neu, die Bindung wechselt im laufenden Betrieb. Mit dem Haken stoppt und startet der
  Auftrag nach dem Umstellen jede Site einmal, an der er mindestens eine Bindung umgestellt hat.
  Offene Verbindungen brechen dabei kurz ab. Für das Zertifikat ist der Neustart nicht nötig.
  Anwendungspool und IIS-Dienst (W3SVC) laufen weiter, und eine Site, die vorher nicht gestartet
  war, bleibt so.
- **Konto:** eigenes Konto mit lokalen Administratorrechten und sein Passwort, wie beim
  Installieren. Nichts davon wird gespeichert.

Ablauf je Server, sofort und ohne Installationsfenster:

1. Die Datei und ihr Passwort (als zweite Datei) gehen über die Freigabe `C$` nach
   `C:\Windows\Temp`. Das Passwort steht bewusst nicht im Skript: Die Protokollierung von
   Skriptblöcken auf dem Server schriebe es sonst mit.
2. Per WinRM importiert `Import-PfxCertificate` nach `Cert:\LocalMachine\My`. Das Portal prüft,
   dass danach genau das erwartete Zertifikat mit privatem Schlüssel im Speicher liegt.
3. Jede gewählte Bindung, die noch das abgelöste Zertifikat trägt, wird umgestellt. Trägt sie
   inzwischen ein anderes, bleibt sie unverändert; trägt sie schon das neue, gilt sie als
   erledigt. Die Site läuft dabei weiter.
4. Nur mit „Sites danach neu starten“: `Stop-Website` und `Start-Website` je Site.
   Scheitert der Start, folgt nach zwei Sekunden ein zweiter Versuch. Das Entfernen des alten
   Zertifikats folgt danach und hängt nicht vom Neustart ab.
5. Beide Dateien werden gelöscht, im Skript gleich nach dem Import und noch einmal über die
   Freigabe.
6. Fragt das Portal Server selbst ab, folgt sofort eine neue Abfrage des Servers.

| Ergebnis | Bedeutung |
|---|---|
| installiert | importiert, alle gewählten Bindungen umgestellt und, wenn gewählt, die Sites neu gestartet |
| fehlgeschlagen | Anmeldung, Kopie oder Import gescheitert (dann ist keine Bindung geändert), oder mindestens eine Bindung nicht umgestellt; die Meldung nennt je Bindung den Grund und nur den Typ eines Fehlers. Ebenso, wenn der gewählte Neustart einer Site scheitert: Die Meldung sagt dann, ob die Site gestoppt ist oder weiterläuft; die umgestellten Bindungen bleiben umgestellt |

Mehrere Server laufen nacheinander. Weist ein Server die Anmeldung ab, starten die übrigen
nicht. Im Änderungsprotokoll stehen „Zertifikat-Rollout starten“ und je Server „Zertifikat-Rollout
beendet“, ohne Passwörter.

**Gemessen (Windows Server 2025, IIS 10):** Das Skript des Auftrags lief an einer
Testsite mit zwei Bindungen, eine ohne und eine mit SNI, als SYSTEM direkt auf dem Server.
Import mit Passwortdatei, Umstellen beider Bindungen und Entfernen des alten Zertifikats
gelangen; ein TLS-Handshake an beiden Ports lieferte danach das neue Zertifikat, ohne Neustart
der Site. Mit nur einer gewählten Bindung blieb das alte Zertifikat stehen, weil die andere es
noch nutzte. Mit einem veralteten Fingerabdruck als „abzulösen“ blieb jede Bindung unverändert;
das neue Zertifikat liegt dann trotzdem im Speicher, denn der Import geschieht vor der Prüfung
der Bindungen. Beide Dateien waren danach gelöscht.

**Geprüft:** der ganze Weg eines Auftrags über die Oberfläche an einem
Server mit IIS (Konto über WinRM, Dateien über `C$`): Der Auftrag endete mit „1 von 1
Bindungen umgestellt. Das alte Zertifikat ist entfernt.“, die Bindung trug danach das neue
Zertifikat, eine zweite, nicht gewählte Bindung blieb unverändert.

**Grenzen und nicht gemessen:** Nicht gemessen ist jede ältere Windows-Version, ein
Domänenkonto und der Neustart der Sites an einem echten IIS. Fehlt `RebindSslCertificate`,
nimmt das Skript `RemoveSslCertificate` und `AddSslCertificate` und stellt bei einem Fehler das
alte Zertifikat wieder ein; dieser Zweig ist ungemessen. Bindungen mit zentralem
Zertifikatsspeicher und Bindungen in einem anderen Speicher als „Eigene Zertifikate“ stehen
nicht zur Wahl. Zwischenzertifikate aus der Datei landen mit im selben Speicher. Andere Dienste
als IIS (RDP, SQL Server, WinRM) stellt das Portal nicht um; ob sie das alte Zertifikat nutzen,
prüft es vor dem Entfernen nicht. Ein Neustart des Portals verwirft die gehaltene Datei und
laufende Aufträge.

## Einstellungen

Verwaltung → Software; das Lesekonto steht unter Verwaltung → Anbindungen, „Lesekonto der
Software-Freigaben“:

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Lesekonto der Freigaben, Passwort | leer | `DOMÄNE\benutzer` oder `benutzer@domäne`; braucht nur Leserechte. Für lokale Pfade nicht nötig |
| Stammordner | leer | leer: Produkte einzeln anlegen; gesetzt: jeder Unterordner wird ein Produkt |
| Ordner einlesen alle (Stunden) | 24 | 1 bis 720 |
| Größte gelesene Datei (MB) | 2048 | größere Dateien erscheinen ohne Version |
| Zeitgrenze der Verbindung (Sekunden) | 30 | Aufbau der SMB-Verbindung |
| Zeitgrenze einer Installation (Minuten) | 30 | 1 bis 240; danach beendet das Portal das Programm samt Kindprozessen auf dem Server |
| Neuabfrage nach „SCCM neu abfragen“ (Minuten) | 10 | 1 bis 240; so lange nach dem Anstoßen des Clients fragt das Portal den Server voll neu ab |
| Alarme während einer Installation stummschalten | aus | siehe [Wartung während einer Installation](#wartung-während-einer-installation) |
| Installationsfenster je Umgebung | leer = jederzeit | eine Zeile je Umgebung des Servers (Feld „Umgebung“ am Server), siehe unten |

**Installationsfenster**, Schreibweise:

```text
Produktion: Mo-Fr 18:00-06:00; Sa-So
Test: jederzeit
*: täglich 20:00-22:00
```

- Regeln einer Zeile durch `;` getrennt; Tage `Mo` bis `So`, Bereiche wie `Mo-Fr`, `täglich`.
  Ohne Uhrzeit gilt der ganze Tag.
- Endet die Zeit vor ihrem Beginn, reicht sie in den nächsten Tag: `Mo-Fr 18:00-06:00` gilt von
  Montag 18 Uhr bis Samstag 6 Uhr jeweils über Nacht; mit `Sa-So` dazu ist das Fenster von
  Freitag 18 Uhr bis Montag 6 Uhr durchgehend offen.
- `*` gilt für alle Umgebungen ohne eigene Zeile und für Server ohne Umgebung; ohne `*` sind sie
  jederzeit offen. Umgebungen ohne Groß-/Kleinschreibung.
- Zeiten in der Zeitzone der Anzeige (`DISPLAY_TIMEZONE`). Keine Kommas (die Einstellung
  speichert Listen kommagetrennt). Ein Fehler nennt die Zeile.

## Rollen

Wer die Anwendung sieht, sieht Produkte, Dateien und Updates. Produkte anlegen, bearbeiten, löschen,
einlesen, die Zuordnung bestätigen, Parameter ändern und installieren darf, wer in der Anwendung die
Rolle „Benutzer“ hat; „Nur-Lesen“ nicht. Lesekonto und Stammordner stehen in der Verwaltung und
bleiben Admins vorbehalten. Jede dieser Aktionen steht im Änderungsprotokoll.

## Änderungsprotokoll

Jede gelungene Aktion steht mit Namen und Ziel im Änderungsprotokoll (Verwaltung →
Änderungsprotokoll): „Software-Produkt anlegen“, „… bearbeiten“, „… löschen“, „… einlesen“, „Software
einlesen“ (alle Ordner), „Software-Zuordnung bestätigen“ und „… zurücksetzen“, „Software-Parameter
ändern“, „Software-Installation starten“ (Produkt, Version, Server, Konto) und
„Software-Installation beendet“ (mit Ergebnis), „Wartung für Installation“ (Server und Produkt),
„Software: Sammeländerung“. Abgewiesene und
gescheiterte Anfragen stehen mit Methode und Pfad darin.

## API

| Endpunkt | Wirkung |
|---|---|
| `GET /api/v1/software/products` | Produkte mit verfügbarer Version und Zuordnung lesen |
| `GET /api/v1/software/updates` | Server mit älterer Version lesen |

Anmeldung, Tokens und Antworten: [api.md](api.md).

## Grenzen

- Mehrere Server laufen nacheinander, nicht gleichzeitig. Ein laufender Auftrag lässt sich nicht
  abbrechen; wartende lassen sich einzeln oder für den ganzen Start abbrechen.
  Deinstallieren kann das Portal nicht.
- Nur Windows-Installer (`.msi`, `.exe`); MSIX, ZIP-Pakete und Patches (`.msp`) erkennt das Portal
  nicht.
- Eine EXE ohne Versionsressource erscheint als „Version nicht lesbar“.
