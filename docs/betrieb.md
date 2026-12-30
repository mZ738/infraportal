# Betrieb

## Ersteinrichtung

Beim ersten Öffnen führt jeder Weg auf die Seite **Ersteinrichtung**. Sie fragt nach dem
Einrichtungscode und legt den ersten Admin an, danach ist sie zu.

Den Code hat nur, wer auf den Server kommt:

| Wo | Wie |
|---|---|
| Befehl | `infraportal setup-code` |
| Protokoll | Zeile `Einrichtungscode:` beim Start, Docker: `docker compose logs portal` |
| Windows | Ausgabe von `install.ps1` |

Der Code übersteht Neustarts und ist nach der Einrichtung ungültig. Für eine automatisierte
Installation ohne Browser: `infraportal create-user <name> --password-env NAME` oder
`BOOTSTRAP_ADMIN_USERNAME` und `BOOTSTRAP_ADMIN_PASSWORD`.

## Benutzer und Rollen

| Rolle | Darf |
|---|---|
| Admin (`admin`) | alles, dazu **Verwaltung**: Benutzer und Änderungsprotokoll |
| Benutzer (`user`) | mit den Anwendungen und Vorschlagslisten arbeiten |
| Nur-Lesen (`viewer`) | alles sehen, nur das eigene Passwort ändern. Ausnahmen: an eigenen Aufgaben arbeiten ([aufgaben.md](aufgaben.md), „Rollen“); an Windows-Servern einen Dienst starten und den Server neu starten, jeweils mit einem Administratorkonto des Servers ([systeme.md](systeme.md)); das eigene Kalender-Abo der Zertifikate erzeugen und beenden ([zertifikate.md](zertifikate.md)), ebenso das Abo des Kalenders des Portals ([kalender.md](kalender.md)); unter Mein Konto Design und Benachrichtigungen einstellen, ebenso die Bausteine der eigenen Startseite ([startseite.md](startseite.md)) |

Der erste Benutzer wird Admin, jeder weitere ohne Angabe Benutzer. Der letzte Admin kann seine Rolle
nicht abgeben. Ein neues Passwort oder eine neue Rolle beendet die Sitzungen des Kontos. Notfall
über die Kommandozeile: `infraportal set-role <name> admin`.

### Rolle je Anwendung

Admins sehen und dürfen in allen Anwendungen alles. Für alle anderen gilt **je Anwendung** eine
eigene Rolle: Benutzer, Nur-Lesen oder **kein Zugriff**. „Benutzer“ darf in der Anwendung
schreiben, „Nur-Lesen“ nicht. Einstellen lässt sie sich unter Verwaltung → Benutzer (Benutzer
aufklappen, Abschnitt „Anwendungen“) oder mit `set-app-role`.

„Benutzer anlegen“ steht als Knopf über der Liste und klappt das Formular dort auf.
Die Benutzerliste zeigt 20 Benutzer je Seite. Die Suche findet Benutzername, Name aus dem AD,
AD-Konto und Konto in Azure DevOps; mehrere Wörter müssen alle vorkommen. Ein einzelner Treffer
ist gleich aufgeklappt.

Die Zeile **„Azure DevOps“** im Abschnitt „Anwendungen“ zeigt das Konto des
Benutzers in Azure DevOps (`DOMÄNE\konto` oder E-Mail-Adresse). Wer eines hat, ist in der
Anwendung Tickets unter „Zugewiesen an“ wählbar ([tickets.md](tickets.md)). Eintragen lässt es sich
hier nicht: Das Portal liest es mit dem Zugriffstoken, das der Benutzer unter „Konto“ hinterlegt
([azure-devops.md](azure-devops.md)). „Konto leeren“ nimmt ihn aus der Auswahl. Es gilt auch für
AD-Benutzer und kommt nicht aus der Anmeldung.

- **Kein Zugriff:** Die Anwendung fehlt im Menü und auf der Startseite (sie zeigt nur die
  Anwendungen, die der Benutzer nutzen darf), ihre Adressen antworten
  `403` mit der Seite „Kein Zugriff auf <Anwendung>“: wer freischaltet und welche Anwendungen der
  Benutzer nutzen darf. Der Versuch steht im Änderungsprotokoll. Ohne jede Anwendung erklärt die
  Startseite das Gleiche. Führt der Rücksprung nach der Anmeldung in eine Anwendung ohne Recht,
  landet der Benutzer auf der Startseite.
- **Neue Benutzer** bekommen ihre Rolle in allen Anwendungen; danach lässt sie sich je Anwendung
  einschränken. Die Rolle (Benutzer ↔ Nur-Lesen) zu ändern, ändert sie in allen Anwendungen, auf die
  das Konto Zugriff hat. Wird ein Admin herabgestuft, bekommt er die neue Rolle in allen Anwendungen.
- Eine Änderung je Anwendung gilt sofort, ohne neue Anmeldung.
- API-Übersicht, Info und Konto richten sich weiter nach der allgemeinen Rolle.
- **Vorschlagslisten** richten sich nach der Rolle in den Anwendungen, die die Liste verwenden:
  lesen, wer eine davon nutzen darf; ändern mit der Rolle „Benutzer“ in einer davon; „auch in den
  Einträgen umbenennen“ nur mit dieser Rolle in jeder betroffenen Anwendung. Die API selbst arbeitet
  mit Tokens und kennt keine Benutzer.

### Benutzer filtern

Die Seiten **Benutzer** und **Berechtigungen** haben neben der Suche zwei Auswahlfelder; alle
drei gelten zusammen und bleiben beim Blättern und nach dem Speichern erhalten:

- **Team:** nur die Mitglieder eines Teams. Zur Wahl stehen die Liste „Team“
  und alle Teams, die ein Benutzer hat.
- **Zeigen:** „ohne Team“, „ohne Berechtigung“, „ohne Team und ohne Berechtigung“
  oder „ohne Team oder ohne Berechtigung“. Ohne Berechtigung ist, wer in keiner
  eingeschalteten Anwendung eine Rolle hat. Admins haben immer alle Anwendungen und zählen dort
  nie mit; ohne Team können auch sie sein.

### Passwortänderung verlangen

Ein Admin kann je Benutzer verlangen, dass er sein Passwort bei der nächsten Anmeldung selbst ändert.
Das geht beim Anlegen und beim Setzen eines Passworts (Häkchen, vorausgewählt) oder mit dem Schalter
„Passwortänderung verlangen“ in der Liste. Bis zur Änderung führt jede Seite zur Konto-Seite, nur
Abmelden bleibt möglich. Die API und eine Anmeldung mit dem AD-Konto sind davon nicht betroffen.
Kommandozeile: `create-user --must-change-password`, `set-password --must-change-password`,
`require-password-change <name>` (mit `--off` aufheben).

### Konten sperren und inaktive Konten

**Sperren** statt Löschen: Das Konto kann sich nicht mehr anmelden, seine Sitzungen enden sofort,
Name und Einträge im Änderungsprotokoll und in den AD-Aufträgen bleiben. **Freigeben** macht es
wieder nutzbar. Den letzten aktiven Admin und das eigene Konto sperrt man nicht. Die Liste zeigt die
letzte Anmeldung jedes Benutzers.

Mit **Konten ohne Anmeldung sperren nach (Tagen)** (`USER_INACTIVE_DAYS`, Verwaltung > Portal > Anmeldung und Sicherheit,
Standard 0 = aus) sperrt die nächste Anmeldung ein Konto, das sich so lange nicht angemeldet hat.
Gezählt wird ab der letzten Anmeldung, sonst ab Anlage oder Freigabe. Admins sind ausgenommen, damit
sich niemand aussperrt. Dass ein Konto gesperrt ist, erfährt nur, wer das richtige Passwort eingibt.

### Sitzungen

Unter Verwaltung → Benutzer führt die Zahl der Sitzungen zur Liste je Benutzer: angemeldet,
zuletzt aktiv, Ablauf, Adresse und Browser. Ein Admin beendet dort einzelne oder alle Sitzungen.
Jeder Benutzer sieht seine eigenen unter **Konto** und kann die anderen beenden. Das Sitzungstoken
selbst erscheint nirgends.

Verwaltung → **Sitzungen** zeigt alle offenen Sitzungen aller Benutzer auf einen Blick, die zuletzt
aktive zuerst (Aktivität auf die Minute genau), mit Benutzer, Anmeldung, Ablauf, Adresse und Browser.
Ein Admin beendet dort einzelne Sitzungen, nie die eigene; das steht im Änderungsprotokoll.

### AD-Konto je Benutzer

Wer in den [AD-Berechtigungen](ad-berechtigungen.md) Aufträge sendet, braucht einen AD-Kontonamen am
Portal-Benutzer. Er steht als `StartUser` in der CSV, also als Auslöser für die Anwendung, die den
Auftrag umsetzt. Ein Admin trägt ihn unter Verwaltung → Benutzer ein (Feld „AD-Konto“) oder mit
`set-ad-account`. Ohne ihn lehnt die Anwendung das Senden ab. Der Benutzer selbst kann ihn nicht
ändern. Bei einem Benutzer, der sich mit dem AD anmeldet, kommt das Konto aus der Anmeldung und lässt
sich nicht ändern. Ebenso gibt es für ihn weder „Passwort setzen“ noch
„Passwortänderung verlangen“: Er meldet sich nie mit einem Portal-Passwort an.

Das **Änderungsprotokoll** hält fest, wer wann von welcher Adresse was getan hat: An- und Abmeldung,
Passwörter, Verwaltung und jede schreibende Aktion, auch per API und abgewiesene. Eine gelungene
Aktion steht in allen Anwendungen mit ihrem Namen und Ziel darin, etwa „Zertifikat löschen:
web01.firma.example“ oder „Server anlegen: db01.firma.example“. Mit Methode und Pfad („POST
/firewall/servers/new“) erscheinen nur abgewiesene und gescheiterte Anfragen, die API und Aktionen
ohne eigenen Namen (zum Beispiel die Vorschau eines Uploads). Formularinhalte stehen nicht darin.

### Teams eines Benutzers

Ob das Portal „Team“, „Sachgebiet“, „Referat“ oder „Dezernat“ schreibt, ist einstellbar
([konfiguration.md](konfiguration.md#bezeichnung-für-ein-team)).

Unter Verwaltung → Benutzer hat jeder Benutzer, auch ein Admin, den Abschnitt **Teams**:
die Teams aus der Vorschlagsliste, mehrere möglich. Das ist die Zugehörigkeit. Ob sie
einschränkt, legt der Schalter des Teams fest (siehe „Auf Teams einschränken“); am Benutzer selbst
gibt es dafür keine Angabe. Die Änderung steht im Änderungsprotokoll („Teams des Benutzers setzen“,
etwa „mmuster: Basis, Netz“).

Die Zugehörigkeit nutzen:

- **Aufgaben:** Eine Person wird nur in ihren Teams als verantwortlich oder mitwirkend
  angeboten und steht nur dort im Board ([aufgaben.md](aufgaben.md)). Eine Aufgabe nach dem
  Löschen eines Eintrags bekommt notfalls das erste Team der Person, die gelöscht hat.
- **Tickets:** Die Auswahl der Epics beginnt mit denen der eigenen Teams
  ([tickets.md](tickets.md), „Epics und Teams“).
- **Standard-Berechtigungen:** Ein neu zugeordnetes Team trägt seine Rollen ein (nächster
  Abschnitt).
- **Leitung:** Der Haken „Leitung“ setzt die Zugehörigkeit voraus (siehe unten).

### Team anfragen

Wer keinem Team angehört und kein Admin ist, fragt selbst eines an: im Einrichtungs-Dialog
(Schritt „Team“) oder unter Konto → **Team**. Zur Wahl stehen die bekannten
Teams, dieselbe Liste wie unter Verwaltung → Standard-Berechtigungen; Freitext gibt es
nicht. Niemand muss anfragen: Ohne Team gelten die eigenen Rollen ohne Einschränkung.

| Wer | Darf |
|---|---|
| Person ohne Team | eine Anfrage stellen, sie zurückziehen und ein anderes Team wählen; nach einer Ablehnung erneut anfragen, auch dasselbe Team |
| Mitglied des angefragten Teams, nicht gesperrt | genehmigen oder ablehnen, auch mit der Rolle Nur-Lesen und auch, wenn es selbst eingeschränkt ist |
| Admin | jede Anfrage genehmigen oder ablehnen |

- **Höchstens eine offene Anfrage** je Person. Über die eigene Anfrage entscheidet niemand selbst.
- **Seite „Anfragen“** (`/account/anfragen`): die offenen Anfragen, über die man entscheiden
  darf, mit Name, Konto, Team und Zeitpunkt. „Ablehnen“ nimmt einen freiwilligen Grund.
  Hat ein Team kein Mitglied, sehen nur Admins die Anfrage.
- **Hinweis:** In der Portalleiste erscheint ein Symbol mit der Zahl der offenen Anfragen,
  solange es welche gibt, auch in den Anwendungen. Verschickt wird nichts.
- **Genehmigung:** Die Person gehört danach zum Team. Die Genehmigung ordnet nur zu: Ob
  die Person damit eingeschränkt ist, folgt aus dem Schalter des Teams (siehe „Auf
  Teams einschränken“). Danach trägt das Portal die Standard-Berechtigungen des
  Teams ein, wie beim Zuordnen unter Verwaltung → Benutzer: nur anheben, nie herabstufen.
  Ohne Standard-Berechtigungen bleibt es bei der Zuordnung.
- **Inzwischen zugeordnet:** Hat ein Admin der Person vor der Entscheidung schon Teams
  gegeben, kommt das genehmigte dazu.
- **Rückmeldung:** Die Person sieht das Ergebnis einmalig als Meldung auf der nächsten Seite des
  Portals, bei einer Ablehnung mit Grund. Der Stand steht unter Konto → Team.
- **Zwei Entscheidungen zugleich:** Die erste gilt, die zweite meldet, dass die Anfrage nicht
  mehr offen ist.
- **Team entfällt:** Gibt es das Team nicht mehr (kein Mitglied, kein Vorschlag,
  keine Standard-Berechtigungen), verfällt die Anfrage; die Person erfährt es und kann ein
  anderes wählen.
- **Änderungsprotokoll:** „Team anfragen“, „Anfrage auf Team zurückziehen“,
  „Anfrage auf Team genehmigen“ und „Anfrage auf Team ablehnen“ (mit Grund), jeweils
  mit „Konto: Team“; wer entschieden hat, steht als Handelnder im Eintrag. Dazu wie beim
  Zuordnen „Standard-Berechtigungen des Teams eintragen“ und, vom Portal selbst, „Anfrage
  auf Team verfallen“.

Wird das Konto gelöscht, verschwinden seine Anfragen mit ihm.

### Standard-Berechtigungen je Team

Verwaltung → **Standard-Berechtigungen** legt je Team fest, welche Rolle seine Mitglieder
in welcher Anwendung bekommen: keine Vorgabe, Nur-Lesen oder Benutzer. Das ist eine Vorlage,
keine Vererbung.

- **Beim Zuordnen:** Bekommt ein Benutzer unter Verwaltung → Benutzer ein Team neu dazu,
  trägt das Portal dessen Rollen bei ihm ein. Es hebt nur an: Eine gleiche oder höhere Rolle
  bleibt. Kommen mehrere Teams zugleich dazu, gilt je Anwendung die höhere Vorgabe. Ein
  Team, das er schon hatte, löst nichts aus.
- **Danach** sind es gewöhnliche Rollen: Sie lassen sich einzeln ändern, und sie bleiben, wenn das
  Team beim Benutzer entfällt oder sich die Vorgabe ändert.
- **Bestehende Mitglieder:** Speichern ändert bei ihnen nichts. Am Team steht „Auf
  Mitglieder anwenden“ mit der Zahl der Betroffenen; die Vorschau zeigt je Benutzer die
  Anwendung, die bisherige und die neue Rolle. Erst „Rollen eintragen“ ändert etwas, wieder ohne
  jemanden herabzustufen.
- **Admins** bekommen nichts eingetragen, sie haben alle Anwendungen.
- **Änderungsprotokoll:** „Standard-Berechtigungen des Teams ändern“ (etwa „Basis:
  certmanager=user“) und je Benutzer „Standard-Berechtigungen des Teams eintragen“ (etwa
  „mmuster: certmanager=user“).

Code: `src/infraportal/teamdefaults.py`, Tabelle `team_default_roles`.

### Leitung eines Teams

Neben jedem Team steht der Haken **„Leitung“**. Er setzt die Zugehörigkeit voraus: Leitung
ohne Haken am Team lehnt das Portal ab. Wer ein Team leitet, sieht in der Anwendung
Aufgaben dessen Auslastung und darf dessen Aufgaben anlegen, zuweisen und bearbeiten, auch mit
der Rolle „Nur-Lesen“ ([aufgaben.md](aufgaben.md), „Rollen“). In anderen Anwendungen ändert der
Haken nichts. Admins gelten in jedem Team als Leitung, auch ohne Haken. Im
Änderungsprotokoll steht die Leitung mit im Eintrag „Teams des Benutzers setzen“ (etwa
„mmuster: Basis, Netz; Leitung: Basis“).

### Auf Teams einschränken

Die Einschränkung ist ein Schalter am **Team**, nicht am Benutzer. Verwaltung → **Teams**
(`/admin/teams`, nur Admins) zeigt je Team den Haken „eingeschränkt“, die Zahl der Mitglieder und
die Wirkung. Neue Teams sind offen.

| Benutzer | Sieht |
|---|---|
| Admin | immer alles |
| ohne Team | alles, was seine Rollen erlauben |
| alle seine Teams sind eingeschränkt | nur die Einträge genau dieser Teams |
| mindestens eines seiner Teams ist offen | alles: Das offene Team gewinnt |

Unter Verwaltung → Benutzer steht beim Benutzer, was aus seinen Teams folgt, und die Liste nennt es
im Wortlaut: „Mitglied: Basis“ und „sieht alle Teams“ gegen „eingeschränkt auf Basis“. Bekommt
jemand beim Zuordnen Standard-Berechtigungen und ist nicht eingeschränkt, sagt die Meldung das dazu.

Eine Änderung des Schalters gilt mit der nächsten Anfrage der Mitglieder und steht im
Änderungsprotokoll („Einschränkung des Teams ändern“, etwa „Basis: eingeschränkt“ oder
„Basis: offen“). Wird ein Team umbenannt, behält es seinen Schalter. Die Rollen je
Anwendung gelten weiter; die Einschränkung schneidet nur, welche Einträge sichtbar sind.
Abgeleitet wird sie an einer Stelle, `src/infraportal/teamrestrictions.py` (Tabelle
`team_restrictions`).

- **Sichtbar** sind nur Einträge der eigenen Teams: in Listen, Detailseiten (ein fremder
  Eintrag ergibt 404), Suche, Zählern, Exporten und Berichten. Was am Server hängt, folgt dem
  Server; Einträge ohne Team sieht ein Eingeschränkter nie (siehe „Team fehlt“).
  Drei Ausnahmen, alle nur zum Lesen: Standard-Software ([software.md](software.md)),
  Client-Netze und die Namen von Gegenstellen in den Verbindungen der Server.
- **Client-Netze** des Firewall-Managements: Ein Eingeschränkter sieht jedes Client-Netz mit seinem
  Bereich. Von den Regeln des Netzes sieht er die, deren Gegenstück genau eine Adresse eines Servers
  seiner Teams ist; Regeln zu fremden Servern bleiben verborgen. Anlegen, Ändern und Löschen von
  Client-Netzen und ihren Regeln lehnt das Portal für ihn ab (403), die Knöpfe dazu fehlen
  ([firewall.md](firewall.md)).
- **Verbindungen der Server**: Hat ein eigener Server eine Verbindung zu einem Server eines anderen
  Teams, steht dieser mit seinem Namen da, ohne Link und ohne weitere Angaben
  ([systeme.md](systeme.md#verbindungen-zwischen-servern)).
- **Automic, „Starten“**: Er sieht und startet nur Objekte der Freigabeliste, deren
  Name nach `AUTOMIC_TEAM_RULES` zu einem seiner Teams gehört. Ein anderes Objekt, auch
  eines ohne passende Regel, gilt für ihn als nicht freigegeben; der Versuch steht so im
  Änderungsprotokoll ([automic.md](automic.md)).
- **Verläufe über alle Teams**: Die Tagesstände der Schwachstellen
  (`vuln_daily`, `vuln_changes`) und des Reifegrads (`maturity_daily`) hält das Portal für alle
  zusammen fest. Ein Eingeschränkter bekommt sie nicht; an ihrer Stelle steht ein Hinweis: im
  Monats- und Wochenbericht, im Schwachstellenbericht, in der Management-Summary (Seite, PDF,
  Abo), in der Übersicht der Schwachstellen und beim Reifegrad. Den Reifegrad in den Berichten
  zeigt es ihm aus den Tagesständen seiner Teams (`report_daily`). Was aus seinen Funden und
  Servern gezählt wird, bleibt ([berichte.md](berichte.md)). Anmerkungen zu einem Bericht sieht er
  nur zu seinen Teams.
- **Protokolle mit Zahlen über alle Teams:** In Schwachstellen → Abrufe fehlen einem
  Eingeschränkten die Spalten „Offen“ und „Behoben“ und die Meldung eines gelungenen Abrufs
  (sie nennt dieselben Zahlen), in SAP → Berichte die Spalten „Datenbanken“, „Nicht
  erreichbar“ und „Gescheiterte Abfragen“; darüber steht ein Hinweis. „Verbindung prüfen“
  meldet ihm „Verbindung in Ordnung.“ ohne die Zahl der offenen Funde. Zeitpunkt, Ergebnis
  und die Meldung eines gescheiterten Abrufs bleiben.
- **SAP Package Bereitstellung:** Ein Punkt hat kein eigenes Team. Einem Eingeschränkten
  fehlen nur die Punkte mit einer Aufgabe eines fremden Teams; „Alle auf Offen setzen“
  lässt sie für ihn unberührt ([sap-packages.md](sap-packages.md)).
- **Anlegen und Ändern:** Im Feld „Team“ stehen nur die eigenen; ein anderes lehnt das
  Formular ab („Nur eigene Teams möglich“). Einen fremden Eintrag zu ändern oder zu löschen
  ergibt 404.
- **Alarme** im Monitoring: nur die mit Label `sachgebiet` eines eigenen Teams.
- **Nicht eingeschränkt:** Grafana, die API (ihre Tokens gelten je Anwendung, nicht je Team) und Hintergrundläufe
  (Abrufe, Scans, Abgleich der Monitoring-Konfiguration), auch wenn ein Eingeschränkter sie
  anstößt.
- **Benachrichtigungen:** Seine Abonnements und seine Wochenübersicht treffen nur Einträge seiner
  Teams ([benachrichtigungen.md](benachrichtigungen.md)).
- **Technik:** Jede Datenbankverbindung eines Eingeschränkten bekommt temporäre Views vor die
  Tabellen (lesen) und Trigger, die fremde Einträge abweisen (schreiben); die Abfragen der
  Anwendungen bleiben unverändert. Kosten: etwa 3,5 ms je lesender und 12 ms je schreibender
  Verbindung, nur für Eingeschränkte. Code: `src/infraportal/teamscope.py`.

### Team fehlt

Verwaltung → **Team fehlt** listet je eingeschalteter Anwendung die Einträge ohne
Team, mit Link auf den Eintrag; die Zahl steht in der Seitenleiste, solange etwas fehlt.
Ein Benutzer, der auf Teams eingeschränkt ist, sieht solche Einträge nie.
Software fehlt hier: Ein Produkt ohne Team ist Standard-Software, die alle sehen
([software.md](software.md)). Auch Client-Netze des Firewall-Managements fehlen hier: Sie haben kein
Team und sind für alle sichtbar, für Eingeschränkte nur zum Lesen ([firewall.md](firewall.md)).

- **Zuordnen:** Server, Zertifikate (ohne archivierte), Lizenzen, Pools, Zugänge,
  überwachte AD-Gruppen, Applikationen der AD-Berechtigungen, SAP-Systeme und
  gemeldete Prüfungen lassen sich hier ankreuzen und auf einmal einem Team zuordnen (höchstens
  500). Der Haken im Tabellenkopf wählt alle angezeigten an oder ab. Stehen mehr Einträge da, als
  angezeigt werden, gibt es darunter die Wahl „Alle … Einträge dieses Abschnitts“; sie nimmt
  auch die nicht angezeigten. Ein schon gesetztes Team ändert das nie. Lizenzen und Pools
  müssen zusammenpassen: Eine Lizenz in einem Pool mit anderem Team und ein Pool mit
  Lizenzen eines anderen Teams bleiben aus (die Meldung oben sagt es, das
  Änderungsprotokoll nennt die Zahl); ein Pool gibt sein Team an seine Lizenzen ohne
  Team weiter.
- **Regeln anwenden:** setzt SAP-Systeme und gemeldete Prüfungen ohne Team nach ihren
  Zuordnungsregeln (`SAP_TEAM_RULES`, `MONITORING_PUSH_TEAM_RULES`).
- **Ohne eigenes Feld:** Automic-Objekte ohne passende Regel (`AUTOMIC_TEAM_RULES`), Adressen
  der Zertifikats-Überwachung, deren Zertifikat kein Team hat, und Hosts der Schwachstellen
  ohne Server oder mit einem Server ohne Team. Abhilfe ist dort die Regel, das Team am
  Zertifikat bzw. am Server.
- Je Abschnitt stehen höchstens 500 Einträge; die Überschrift nennt alle.
- Änderungsprotokoll: „Team zuordnen“ (Team, Zahl und Namen, auch die Zahl der ausgelassenen),
  „Team-Regeln anwenden“ (Zahl je Anwendung).

## Anmeldung mit dem AD-Konto

Eingestellt wird sie nur unter **Verwaltung > Portal > Anmeldung und Sicherheit**, Abschnitt
„Anmeldung mit dem AD-Konto“.

| Einstellung | Bedeutung |
|---|---|
| AD-Anmeldung | an oder aus, Standard aus |
| Erlaubte Domänen | DNS-Namen, einer pro Zeile, z. B. `firma.example` |
| Zugang nur für Mitglieder von | `dns-domäne\Gruppe`, eine pro Zeile; verschachtelte Gruppen zählen |

Listenfelder nehmen einen Eintrag pro Zeile, ein Komma trennt ebenfalls. Leere und
doppelte Einträge fallen beim Speichern weg. Eine Liste darf bis zu 4000 Zeichen lang sein, ein
einzelner Wert 500. Gespeichert wird weiter mit Komma, in `portal.env` gilt also dieselbe Form.
| Anmeldung mit Portal-Passwort | `nur Admins` (Standard) oder `alle`, gilt nur bei eingeschalteter AD-Anmeldung |
| Laufende Sitzungen prüfen | Minuten, Standard 15, 0 = nur bei der Anmeldung |

Voraussetzung ist der AD-Zugang der [AD-Berechtigungen](ad-berechtigungen.md) (`AD_BIND_USER`,
`AD_BIND_PASSWORD`, bei Bedarf `AD_CA_FILE`). Er sucht Benutzer und Gruppen.

- **Anmelden** mit `benutzer@domäne` oder `DOMÄNE\benutzer` und dem Windows-Passwort. Gesucht
  wird nach der UPN und nach dem Kontonamen.
- **Grenze: UPN und Kontonamen dürfen im AD nicht kollidieren.** Das Portal meldet den
  eingegebenen Namen am AD an und sucht den Benutzer danach über den Kontonamen. Trägt ein Konto
  als UPN `anna@domäne` und heißt ein anderes mit Kontonamen `anna`, kann die Anmeldung dem
  falschen Konto gelten. Ein Windows-AD verhindert solche Paare nicht von selbst; die
  Verwaltungswerkzeuge warnen davor.
- **Ohne Domäne** (nur bei genau einer erlaubten Domäne): Ein Name ohne `@` und `\` meldet lokal an,
  wenn es ein nicht verknüpftes lokales Konto dieses Namens gibt, das sich lokal anmelden darf
  (typisch der Notfall-Admin). Jeder andere Name geht als `name@domäne` ans AD. Bei mehreren Domänen
  ist ein Name ohne Domäne immer ein lokales Konto.
- **Erste Anmeldung:** Ist **genau eine** Domäne erlaubt und hat ein noch nicht verknüpfter, nicht
  gesperrter Benutzer diesen AD-Kontonamen, wird er verknüpft und behält seine Rollen. Bei mehreren
  Domänen ist der Kontoname nicht eindeutig (er trägt keine Domäne), dann wird nie über ihn verknüpft.
  Sonst legt das Portal einen Benutzer **ohne Anwendungen und Rechte** an, und ein Admin vergibt sie
  unter Verwaltung → Benutzer. Beides steht im Änderungsprotokoll (`System`). Den AD-Kontonamen eines
  verknüpften Benutzers kann ein Admin nicht ändern.
- **Zugangsgruppe:** Verwaltung → Benutzer nennt bei AD-Benutzern, über welche der Gruppen aus
  `AUTH_AD_REQUIRE_GROUP` sie Zugang haben. Der Stand kommt aus der letzten
  Anmeldung oder Nachprüfung der Sitzung; vorher steht „noch nicht erfasst“.
- **Zugang** hat nur, wer im AD aktiv und in einer der Gruppen ist. Laufende Sitzungen prüft das Portal
  im eingestellten Abstand nach. Ist das AD nicht erreichbar oder liefert es die Gruppe leer, läuft
  eine Sitzung weiter, eine neue AD-Anmeldung geht nicht. Lokale Admins bleiben der Notzugang, auch
  wenn ihr verknüpftes AD-Konto deaktiviert ist: Das Portal-Passwort prüft das AD nicht.
- **„AD nicht erreichbar“** nennt im Änderungsprotokoll (Spalte Ziel) und im Protokoll den Schritt
  (NetBIOS-Name auflösen, Anmeldung, Konto suchen, Zugangsgruppe lesen) und die Ursache, das
  Protokoll dazu die Adressen, die der DNS-Name der Domäne liefert. Scheitert nur ein Teil der
  Anmeldungen, ist oft einer dieser Domänencontroller vom Server aus nicht erreichbar. Auswerten
  unter Windows: `ad-log-pruefen.ps1` aus dem Paket (`-Days`, `-Lines`, `-LogFile`).
- **Fehlversuche** mit einem AD-Namen bremst das Portal schon nach 3 in 15 Minuten je Adresse und
  Konto, gleich wie der Name geschrieben ist, weil sie auch auf die Kontosperre im AD zählen.
- Das Passwort ändert man in Windows. Die Konto-Seite zeigt bei einer AD-Anmeldung kein Passwortfeld.
- Ein im Portal gesperrter Benutzer kommt auch mit dem AD-Konto nicht hinein.
- **Name:** Vor- und Nachname (`givenName`, `sn`, sonst `displayName`) übernimmt das Portal bei
  jeder AD-Anmeldung. Er steht in der Benutzerliste, auf der Konto-Seite und oben rechts statt des
  Benutzernamens (der steht dort im Tooltip). Ein bestehendes Konto zeigt ihn ab seiner nächsten
  AD-Anmeldung.
- **Name statt Anmeldename:** Überall, wo eine Person steht („angelegt von“,
  „geändert von“, Verlauf, Kommentare, übernommene Alarme), zeigt das Portal den Anzeigenamen; der
  Anmeldename steht im Tooltip. Das Änderungsprotokoll, die Benutzerverwaltung und die Sitzungen
  zeigen beides. Tragen zwei Konten denselben Namen, steht der Anmeldename in Klammern dahinter.
  Konten ohne Namen und gelöschte Konten erscheinen mit dem Anmeldenamen. Gespeichert, in der API
  und in CSV-Dateien bleibt der Anmeldename. Der Filter „Benutzer“ im Protokoll findet beides.

## Info und Konto

Die Seite **Hinweise** (`/about`) ist ohne Anmeldung lesbar und zeigt Umgebung,
Kontakt bei Problemen mit der Anmeldung und Nutzungshinweis, soweit unter Verwaltung → Allgemein hinterlegt. Die Fußzeile verlinkt sie, sobald dort etwas steht.

Nach der Anmeldung steht die Version in der Fußzeile. Die Seite **Info** zeigt in vier Reitern
(Version, Laufzeit und Datenbank, Anbindungen, Letzte Läufe) Version, Commit,
Build-Datum, Python, SQLite, Schema, Größe der Datenbank, welche Anbindungen eingerichtet sind und
den letzten Lauf der regelmäßigen Aufgaben, nie einen Wert aus der Konfiguration. Von dort
öffnet sich auch das Betriebshandbuch der installierten Version als PDF. Die
Fußzeile führt außerdem zu **Lizenzen**: Lizenz des Portals, Liste der mitgelieferten Software
und Lizenztexte der fremden Bestandteile. Diese Seite ist auch ohne Anmeldung lesbar und auf der
Anmeldeseite verlinkt; Versionen zeigt sie dort nur mit `LOGIN_SHOW_VERSION`. Unter **Konto**
ändert jeder Benutzer sein Passwort. Danach sind seine anderen Sitzungen beendet. Dort sieht er auch,
wo er angemeldet ist, und kann andere Sitzungen beenden.

### Einrichtungs-Dialog nach der Anmeldung

Nach der Anmeldung führt das Portal ein Konto einmalig durch bis zu fünf Schritte. Die Seite hat
keine Portalleiste, zeigt oben „Schritt n von m“ und ist ohne JavaScript bedienbar.

| Schritt | Inhalt | Erscheint |
|---|---|---|
| Willkommen | Name, Rolle, nutzbare Anwendungen mit „nur lesen“ oder „lesen und schreiben“, Teams. Ohne Rechte: „Du hast noch keine Berechtigung“ und der Hinweis, dass ein Admin sie vergibt | bei der ersten Anmeldung |
| Team | Auswahl aus den bekannten Teams und „Anfragen“; mit offener Anfrage deren Stand (siehe „Team anfragen“) | sobald es mindestens ein Team gibt, für Konten ohne Team, die keine Admins sind und keine offene Anfrage haben |
| Design | Farben und Hintergrundbild, wie unter Konto → Design | bei der ersten Anmeldung |
| Benachrichtigungen | Standardziel für die Anwendung Aufgaben, wie unter Konto → Benachrichtigungen | sobald das Konto Aufgaben nutzen darf und kein eingeschaltetes Standardziel hat |
| Azure DevOps | eigenes Zugriffstoken, wie unter Konto → Azure DevOps; gespeichert wird nur nach bestandener Prüfung | sobald Azure DevOps mit `https` angebunden ist, das Konto in Tickets, Zertifikatsinventar, Firewall oder AD-Vergleich schreiben darf und kein Token hat |

- **Jeder Schritt lässt sich mit „Später“ übergehen.** Die Sperren bleiben, wie sie sind: Aufgaben
  öffnet sich erst mit einem Standardziel, ein Ticket legt nur an, wer ein eigenes Token hat.
- **Einmalig:** Ein gezeigter Schritt kommt nicht von selbst wieder. Bekommt ein Konto später ein
  Recht, bietet die nächste Anmeldung nur den dann fehlenden Schritt an.
- **Bestehende Konten** sehen nur die Schritte, die ihnen fehlen: Ziele, Token und einmalig „Team“,
  wenn sie keinem angehören. Wer alles hat, sieht nichts.
- **Passwortänderung zuerst:** Verlangt das Konto ein neues Passwort, beginnt der Dialog danach.
- **Kein Zwang:** Wer die Seite verlässt, wird nicht zurückgeleitet. Nach dem letzten Schritt
  öffnet sich das Ziel der Anmeldung, sonst die eigene Standardseite.
- **Erneut starten:** Konto → „Einrichtung erneut starten“ zeigt alle Schritte, die für das Konto
  gelten.

API-Token, die Skript-API und `healthz` berührt der Dialog nicht.

## Befehle

```bash
infraportal --env-file portal.env serve --host 127.0.0.1 --port 8090
infraportal --env-file portal.env setup-code             # Code der Ersteinrichtung anzeigen
infraportal --env-file portal.env create-user alice      # Passwort wird abgefragt
infraportal --env-file portal.env set-password alice     # beendet bestehende Sitzungen
infraportal --env-file portal.env set-role alice viewer  # admin, user oder viewer; beendet Sitzungen
infraportal --env-file portal.env set-app-role alice firewall none  # user, viewer oder none je Anwendung
infraportal --env-file portal.env set-ad-account alice amuster      # StartUser für AD-Aufträge; "" entfernt
infraportal --env-file portal.env require-password-change alice  # bei nächster Anmeldung ändern; --off hebt auf
infraportal --env-file portal.env delete-user alice      # Zugang sofort entziehen
infraportal --env-file portal.env list-users
infraportal --env-file portal.env check                  # Konfiguration prüfen, Datenbank migrieren
infraportal --env-file portal.env secret-key             # Schlüsseldatei für Secrets prüfen
infraportal --env-file portal.env secret-key --create    # anlegen, falls sie fehlt (Installer)
infraportal --env-file portal.env secret-key --rotate    # neuer Schlüssel vorn, Werte neu verschlüsselt
infraportal --env-file portal.env portal-env-cleanup --file portal.env  # Übernommenes austragen
infraportal --env-file portal.env certificate-tickets    # Tickets für fällige Zertifikate anlegen
infraportal --env-file portal.env certificate-tickets --dry-run    # nur anzeigen
infraportal --env-file portal.env import-server-fields --csv export.csv  # Produkte, Umgebung ergänzen: Vorschau
infraportal --env-file portal.env certificate-tickets --validate   # vom Server prüfen lassen
infraportal --env-file portal.env backup                 # Datenbank sichern und prüfen
infraportal --env-file portal.env backup --before-update 1.16.0   # vor einem Update, ohne Migration
infraportal ticket-template                  # mitgelieferte Ticket-Vorlage ausgeben
infraportal ticket-template --app firewall   # bearbeitet wird sie im Portal (Verwaltung)
```

Für Automatisierung nehmen `create-user` und `set-password` das Passwort mit `--password-stdin`
oder `--password-env NAME` entgegen; `create-user --if-no-users` legt nur an, wenn noch kein Benutzer
existiert, `create-user --role` setzt die Rolle. `--must-change-password` verlangt bei beiden die
Änderung bei der nächsten Anmeldung.

Die Konto-Befehle (`create-user`, `set-password`, `set-role`, `set-app-role`, `set-ad-account`,
`require-password-change`, `delete-user`) stehen im Änderungsprotokoll, Akteur „Kommandozeile
(<Konto des Betriebssystems>)“. Der Eintrag entsteht in derselben Transaktion wie die Änderung.

### Produkte und Umgebung aus einer CSV ergänzen

Für einen einmaligen Abgleich mit einer vorhandenen Liste. Der Befehl ergänzt an den Servern die
Felder **Produkte** und **Umgebung** aus einer CSV und ändert sonst nichts.

```bash
infraportal --env-file portal.env import-server-fields --csv export.csv --report bericht.csv
infraportal --env-file portal.env import-server-fields --csv export.csv --apply
```

- **Ohne `--apply` nur Vorschau:** Zahlen je Feld, die Werte, die ergänzt würden, und mit
  `--report` jede Entscheidung als CSV für Excel (wie jeder Export mit Schutz vor Formeln: Ein
  Wert, der mit `=`, `+`, `-` oder `@` beginnt, bekommt ein Apostroph voran). Geschrieben wird erst
  mit `--apply`; der Lauf steht dann im Änderungsprotokoll („Server aus CSV ergänzen“).
- **Nichts wird überschrieben:** Steht in einem Feld schon etwas, bleibt es. Ein zweiter Lauf
  ändert nichts mehr.
- **Spalten:** `Server`, `Produkte`, `Umgebung`, `Domäne`, so wie die Felder im Portal heißen;
  andere Namen mit `--server-column`, `--products-column`, `--environment-column`,
  `--domain-column`. Komma oder Semikolon als Trenner, UTF-8 oder Windows-1252.
- **Kurznamen:** Passt der Name der CSV auf den ersten Teil genau eines Servernamens, gilt der.
  Bei mehreren entscheidet die Domäne aus der CSV (Kurzname + „.“ + Domäne), sonst steht der
  Server als „mehrdeutig“ im Bericht. Ein vollständiger Name in der CSV passt nur auf sich.
- **Viele Zeilen je Server:** Produkte werden zu einer Liste ohne Doppelte; ein Komma in einer
  Zelle trennt wie im Formular zwei Produkte. Nennen die Zeilen verschiedene Umgebungen, bleibt
  die Umgebung leer und der Fall steht im Bericht.
- **Angelegt wird nichts:** Server, die das Portal nicht kennt, stehen als „nicht gefunden“ im
  Bericht. „Ohne Stammdaten“ heißt: in Server / Systeme bekannt, aber noch ohne Eintrag unter
  „Bearbeiten“ (IP-Adresse); nach dem Eintragen den Import wiederholen.

## Monitoring

`GET /healthz` antwortet ohne Anmeldung mit `200` und `ok`, sobald das Programm läuft und seine
Datenbank lesbar ist. Docker-Healthcheck und Windows-Installer nutzen ihn.

Das Portal liefert Prometheus und Alertmanager mit; Alarme, Ziele und Wartung stehen in der
Anwendung Monitoring: [monitoring.md](monitoring.md). Die Prometheus-Daten liegen im Volume
`prometheus-data` bzw. unter `…\infraportal\monitoring-daten`; sie gehören nicht ins Backup (Verlauf
von 40 Tagen, wird neu gefüllt). Stummschaltungen liegen im Alertmanager (`alertmanager-data`).

## Ein Prozess je Datenbank

Das Portal läuft in genau einem Prozess, und zu einer Datenbank gehört genau eine laufende Instanz.
Drosselung und die Anmeldung an Grafana halten ihren Stand im Speicher, und jeder Prozess startet
seine eigenen Hintergrundläufe. Deshalb keine zweite Instanz auf dieselbe Datenbank setzen, den
Container nicht vervielfachen und `WEB_CONCURRENCY` nicht setzen: Mit einem Wert über 1 startet das
Portal nicht.

## Backup

Mit `BACKUP_DIR` sichert das Portal selbst, standardmäßig alle 24 Stunden, und bewahrt 14 Backups
auf. Jede Kopie entsteht über die SQLite-Backup-API und bekommt ihren Namen erst nach bestandener
Integritätsprüfung. Von Hand: `infraportal backup`.

Jeder Lauf schreibt dazu `portal-<Zeit>-git.zip` mit den Repositories der Anwendung [Git](git.md),
wenn es welche gibt. Es trägt den Zeitstempel seines Backups und wird mit ihm weggeräumt. Vor einem
Update (`backup --before-update`) wird nur die Datenbank gesichert: Ein Update ändert die
Repositories nicht.

**Wiederherstellen:** Portal stoppen, `portal.sqlite3-wal` und `portal.sqlite3-shm` löschen, das
Backup als `portal.sqlite3` zurückkopieren, Portal starten. Ein Backup einer älteren Version wird
beim Start migriert. Das Backup einer neueren Version lehnt das Portal ab. Gehört ein
`portal-<Zeit>-git.zip` dazu: den Ordner `git` neben der Datenbank leeren und das ZIP dorthin
entpacken (es enthält je Repository einen Ordner `<Nummer>.git`). Datenbank und ZIP gehören
zusammen; ein Stand, der nach dem Backup gepusht wurde, fehlt danach.

**Die Schlüsseldatei gehört dazu.** Passwörter und Tokens aus der Verwaltung stehen verschlüsselt
in der Datenbank, der Schlüssel in `portal.key` (Docker: `/data/portal.key`, Windows:
`config\portal.key`, sonst `SECRET_KEY_FILE`). Das Backup enthält ihn mit Absicht nicht. Die
Datei ändert sich nur mit `secret-key --rotate`: einmal getrennt von den Backups sichern, nach
einem Wechsel erneut. Unter Docker liegt sie ohne `SECRET_KEY_FILE` im selben Volume wie die
Datenbank; empfohlen ist ein eigenes Volume oder Compose-Secret
([deploy/docker/README.md](../deploy/docker/README.md#tickets-und-api-einrichten-optional)).

**Schlüssel wechseln:** `secret-key --rotate` schreibt einen neuen Schlüssel als erste Zeile in die
Datei, verschlüsselt alle Secrets der Datenbank damit neu und behält die bisherigen Schlüssel
dahinter zum Lesen. Passt ein Wert nicht zur Datei, ändert der Befehl nichts. Ein laufendes Portal
liest die geänderte Datei beim nächsten Zugriff selbst. Fehlt sie nach einer
Wiederherstellung, startet das Portal, die Anmeldung geht, und unter **Verwaltung** steht
„Secrets nicht lesbar, bitte neu eingeben“ mit den Namen.

Der Ordner liegt auf demselben Datenträger, die Dateien also zusätzlich wegkopieren. Sie enthalten
Passwort-Hashes und Zertifikate.

### Backups auf eine Freigabe kopieren

Der Dienst kann unter einem gMSA laufen (`install.ps1 -ServiceAccount`,
[ANLEITUNG.md](../deploy/windows-iis/ANLEITUNG.md#5-installieren)); dann kann `BACKUP_DIR` eine
Freigabe sein, auf der das gMSA schreiben darf (nicht geprüft). Das Folgende gilt für die Vorgabe
„LOKALER DIENST“.

Unter Windows kann `BACKUP_DIR` dann **keine Freigabe** (`\\server\freigabe`) sein: Der Dienst läuft
als „LOKALER DIENST“, und dieses Konto meldet sich laut Microsoft im Netz anonym an, nicht mit dem
Computerkonto ([LocalService Account](https://learn.microsoft.com/en-us/windows/win32/services/localservice-account)).
Eine Freigabe, die das zuließe, müsste anonymes Schreiben erlauben; für Dateien mit
Passwort-Hashes und Zertifikaten ist das keine Lösung.

Der Weg: Das Portal sichert weiter in seinen lokalen Ordner, und ein eigener Job kopiert die
fertigen Backups auf die Freigabe. Er läuft unter einem Konto, das dort schreiben darf, etwa als
geplante Aufgabe oder als Job eines Schedulers (Automic) auf dem Portal-Server. Er braucht Leserecht
auf den Backup-Ordner, standardmäßig `C:\ProgramData\infraportal\data\backup`. `install.ps1` gibt
den Datenordner nur SYSTEM, Administratoren und dem Dienst selbst; ein anderes Konto braucht ein
eigenes Leserecht auf den Backup-Ordner (`icacls … /grant <Konto>:(OI)(CI)RX`). Ob dieses Recht ein
Update übersteht, ist nicht geprüft: nach dem nächsten Update den Job einmal ansehen.

```bat
robocopy "C:\ProgramData\infraportal\data\backup" "\\server\freigabe\infraportal" "portal-*.sqlite3" "portal-*-git.zip" /XO /R:2 /W:30 /NP /NDL
```

- **Nur fertige Backups:** Das Portal schreibt jede Kopie zuerst unter dem Namen
  `.portal-….sqlite3.tmp` und benennt sie erst nach bestandener Integritätsprüfung um. Das Muster
  `portal-*.sqlite3` erfasst also nur geprüfte Dateien, die regelmäßigen wie die vor einem Update.
  Für `portal-*-git.zip` (Repositories der Anwendung Git) gilt dasselbe.
- **`/XO`** kopiert nur, was auf der Freigabe fehlt oder älter ist; ein zweiter Lauf am selben Tag
  kopiert nichts.
- **Kein `/MIR`:** Spiegeln löscht auf der Freigabe, was lokal fehlt. Ist der lokale Ordner einmal
  leer (neuer Server, falscher Pfad), wäre auch die Kopie weg. Wie lange die Kopien auf der
  Freigabe bleiben, regelt deren Aufbewahrung; lokal behält das Portal 14.
- **Rückgabewert:** `robocopy` endet mit 0 bis 7, wenn nichts scheiterte, ab 8 mit mindestens
  einer nicht kopierten Datei
  ([Robocopy](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/robocopy)).
  Ein Job, der nur 0 als Erfolg wertet, meldet sonst bei jedem erfolgreichen Kopieren (1) einen
  Fehler. In einer Batchdatei:

  ```bat
  robocopy …
  if %ERRORLEVEL% GEQ 8 exit /b 1
  exit /b 0
  ```

- **Takt:** einmal täglich nach dem Backup des Portals (Vorgabe alle 24 Stunden; den letzten Lauf
  zeigt die Seite **Info**, verlinkt in der Fußzeile, unter „Backup“). Scheitert es oder bleibt es
  aus, meldet das [Monitoring](monitoring.md#eigene-läufe-des-portals).
- **Die Schlüsseldatei** `config\portal.key` gehört nicht in diesen Job: getrennt sichern (siehe oben),
  nach `secret-key --rotate` erneut. Ohne sie sind die Passwörter und Tokens aus der Verwaltung nach einer
  Wiederherstellung nicht lesbar.
- **Wiederherstellen von der Freigabe:** die gewünschte Datei zurück in den Backup-Ordner kopieren
  und weiter wie unter „Wiederherstellen“ oben.

Docker: Den Ordner `/data/backup` sichert der Docker-Host; dort lässt sich die Freigabe direkt
einbinden oder derselbe Kopierjob auf dem Host einrichten.

Einmalig in einen anderen Ordner: `infraportal backup --output <Ordner>`.

### Vor einem Update

`infraportal backup --before-update <bisherige Version>` sichert die Datenbank, **ohne** sie zu
migrieren, also im Schema der bisherigen Version. Nur damit kann eine ältere Version wieder
starten. Die Datei heißt `portal-vor-update-<Version>-<Zeit in UTC>.sqlite3` und liegt in `BACKUP_DIR`,
sonst in `backup` neben der Datenbank. Von diesen Sicherungen bleiben die letzten drei, die
regelmäßigen Backups zählen sie nicht mit. Ohne Datenbank (neue Installation) tut der Befehl
nichts. Das Änderungsprotokoll zeigt „Backup vor Update“ mit dem Benutzer `System`.

- **Windows:** `install.ps1` ruft das selbst auf, nachdem es das Portal gestoppt hat und bevor es
  die Programmdateien ersetzt, und legt dazu eine Kopie von `portal.env` ab. Scheitert die
  Sicherung, läuft die bisherige Version weiter (`-SkipBackup` überspringt sie).
- **Docker:** Der Start sichert selbst, bevor er die erste ausstehende Migration ausführt (siehe
  unten). Der Handschritt mit dem **neuen** Image nach `docker compose pull` und
  `docker compose stop portal`, vor `docker compose up -d`, bleibt möglich und nennt die bisherige
  Version im Dateinamen:
  `docker compose run --rm portal backup --before-update <bisherige Version>`. Siehe
  deploy/docker/README.md, „Update“.

**Sicherung beim Start.** Steht beim Start eine Migration aus, sichert das Portal
die Datenbank vorher wie oben, im Schema der bisherigen Version. Der Name trägt die zuletzt
gelaufene Version (sonst `schema<Nummer>`); das Änderungsprotokoll zeigt „Backup vor Migration“.
Liegt schon eine Sicherung vor dem Update desselben Schemas vor, die jünger als eine Stunde ist
(etwa von `install.ps1`), entfällt die zweite. Scheitert die Sicherung, startet das Portal nicht
und migriert nichts; die bisherige Version läuft mit derselben Datenbank weiter.

### Automatisches Update

Nur für die Installation unter Windows. Liegen das neue Paket und seine Prüfsummendatei im
eingerichteten Ordner, installiert der Server sie zum angekündigten Zeitpunkt selbst. Einrichten:
[deploy/windows-iis/ANLEITUNG.md](../deploy/windows-iis/ANLEITUNG.md), „Automatisches Update“.

**Ablauf**

1. Eine Aufgabe der Aufgabenplanung prüft alle 5 Minuten den Ordner und meldet dem Portal, was dort
   liegt.
2. Ist eine neuere Version bereit, plant das Portal den nächsten erlaubten Termin (Vorgabe 20:00 Uhr,
   mindestens 24 Stunden später). Der Termin bleibt, bis ein anderes Paket im Ordner liegt oder sich
   die [Einstellungen](konfiguration.md#automatisches-update) ändern.
3. Ab dann steht die Meldung „Morgen um 20:00 Uhr wird das Portal automatisch aktualisiert …“ auf der
   Anmeldeseite und als Streifen auf allen Seiten. Die Versionsnummer steht nur im Streifen, also nach
   der Anmeldung.
4. Zum Termin installiert die Aufgabe das Paket. Beginnt sie nicht innerhalb von zwei Stunden, etwa
   weil der Server aus war, plant das Portal neu, wieder mit vollem Vorlauf.
5. Das Ergebnis steht im Änderungsprotokoll und geht an das Standardziel jedes Admins
   (Konto → Benachrichtigungen; braucht die Anwendung Monitoring).

**Verwaltung → Portal → Allgemein, Karte „Automatisches Update“** zeigt Termin, Paket, Ordner und das
letzte Ergebnis. Meldet sich die Aufgabe länger als 30 Minuten nicht, steht dort ein Hinweis; das
Portal plant dann nichts Neues. Die Knöpfe gelten immer für das angezeigte Paket:

| Knopf | Wirkung |
|---|---|
| Aussetzen | Dieses Paket wird nicht installiert, die Meldung verschwindet. Ein anderes Paket plant das Portal wieder |
| Fortsetzen | hebt das Aussetzen auf und plant neu |
| Jetzt aktualisieren | beginnt nach Rückfrage in den nächsten Minuten, ohne Vorlauf |
| Erneut versuchen | nur nach einem gescheiterten Update: plant dasselbe Paket für genau einen weiteren Versuch |

Jeder Knopf und jeder geplante Termin steht im Änderungsprotokoll. Ein gescheitertes Paket versucht
der Server nicht von selbst noch einmal.

### Versionswechsel im Änderungsprotokoll

Startet eine andere Version als zuletzt, trägt das Portal „Update 1.16.0 → 1.17.0“ ein, bei einer
neuen Datenbank „Installation“, bei einer älteren Version „Wechsel auf ältere Version“.

## SQLite

Beide Pakete bringen eine eigene, aktuelle SQLite mit: Debian liefert 3.46, das Windows-Paket von
python.org 3.50. Beide enthalten den in der [SQLite-Doku](https://www.sqlite.org/wal.html) beschriebenen
WAL-Reset-Fehler. Die Seite **Info** zeigt die geladene Version und warnt bei einer zu alten. Aktualisieren:
[entwicklung.md](entwicklung.md#sqlite-aktualisieren).

**Belegte Datenbank**: Wartet ein Schreibzugriff länger als 10 Sekunden
(`busy_timeout`) auf einen anderen, antwortet das Portal mit HTTP 503 und `Retry-After: 5`, Seiten
mit der Fehlerseite „Gerade viel los …“. Ein Skript an der API sollte die Anfrage nach der genannten
Zeit wiederholen. Andere Datenbankfehler bleiben HTTP 500.
