# Tickets in Azure DevOps

Das Portal legt Tickets (Arbeitselemente) in Azure DevOps Server (on-premises) oder Azure DevOps
Services an. Die Anbindung ist **zentral**: Adresse, Zugriffstoken und Feldnamen stehen einmal unter
**Verwaltung > Portal > Anbindungen**, Abschnitt „Azure DevOps“ (seit 1.19.0; vorher `portal.env`), das
Zertifikatsinventar, das Firewall-Management und die Anwendung [Tickets](tickets.md) (seit 3.15.0)
nutzen sie gemeinsam. Das Token wird verschlüsselt
gespeichert.

Projekt, Zuweisung, übergeordnetes Element, Schwellen und Automatik gehen auch im Portal unter
**Verwaltung > Zertifikatsinventar** bzw. **Verwaltung > Firewall-Management**.

Ohne `AZDO_URL` und `AZDO_PAT` ist die Anbindung aus. Ticket-Nummern lassen sich
dann weiter von Hand an einem Zertifikat eintragen, nur ohne Link.

## Anbindung (`AZDO_*`)

Die Namen sind die Schlüssel der Felder im Portal.

| Schlüssel | Bedeutung | Standard |
|---|---|---|
| `AZDO_URL` | Adresse der Sammlung bzw. Organisation, ohne Projekt, z. B. `https://devops.example.com/Sammlung` | – |
| `AZDO_PAT` | Persönliches Zugriffstoken mit dem Recht „Arbeitselemente: Lesen und Schreiben“ | – |
| `AZDO_WORK_ITEM_TYPE` | Typ des Arbeitselements, so wie er im Prozess heißt, auf einem deutschen Server z. B. `Aufgabe` | `Task` (bis 4.14.x `Aufgabe`) |
| `AZDO_FIELD_DESCRIPTION` | Referenzname des Felds für die Beschreibung (HTML) | `System.Description` |
| `AZDO_FIELD_DUE_DATE` | Referenzname des Felds für das Fertigstellungsdatum; leer = keins | leer |
| `AZDO_FIELD_TENANT` | Referenzname des Mandantenfelds; leer = keins | leer |
| `AZDO_TENANT` | Fester Wert des Mandantenfelds | leer |
| `AZDO_FIXED_FIELDS` | Weitere Felder mit festem Wert als JSON-Objekt, z. B. `{"Custom.Mandant": "Mandant A"}` | – |
| `AZDO_API_VERSION` | Version der REST-API | `7.0` |
| `AZDO_CA_FILE` | CA-Bündel (PEM) für das Zertifikat des Servers | Zertifikatsspeicher des Systems |

- **Update auf 5.0.0:** Eine Installation, die Azure DevOps schon benutzt und keinen eigenen Typ
  eingetragen hat, behält `Aufgabe`; die Migration trägt den Wert als Einstellung ein (Zeile
  „Einstellung übernehmen“ im Änderungsprotokoll). `Task` gilt nur für neue Installationen.
- Adresse und Token gehören zusammen: Fehlt eines, lehnt das Portal das Speichern mit einer Meldung ab.
- **Seit 1.19.0 neutrale Standards:** Bis 1.18 waren Beschreibungs-, Fälligkeits- und Mandantenfeld
  sowie der Mandant mit Werten einer bestimmten Umgebung vorbelegt. Wer sich darauf verlassen hat,
  trägt die Feldnamen und den Mandanten nach dem Update im Portal ein; aus `portal.env` übernommene
  Werte gelten unverändert.
- **Projekt, Zuweisung und übergeordnetes Element legt jede Anwendung selbst fest**
  (`CERT_TICKETS_*`, `FIREWALL_TICKETS_*`). Ohne Projekt legt die Anwendung keine Tickets an.
  Bereichs- und Iterationspfad sind der Name des Projekts.
- **Der Link zu einem Ticket** lautet `<AZDO_URL>/<Projekt>/_workitems/edit/<Nummer>/`.
- Eigene Felder des Prozesses tragen einen eigenen Referenznamen. Er steht in Azure DevOps in den
  Projekteinstellungen unter Prozess am Feld. Pflichtfelder ohne Vorgabe gehören in
  `AZDO_FIXED_FIELDS`, sonst lehnt der Server das Ticket ab.
- Unter Windows vertraut das Portal dem Zertifikatsspeicher des Systems. Im Container braucht eine
  interne CA `AZDO_CA_FILE`.
- Das Token steht nie in Protokoll, Fehlermeldung oder Oberfläche. Über `http://` ginge es
  unverschlüsselt über das Netz; das Portal warnt dann beim Start.

Angelegt wird mit einem einzigen `PATCH`-Aufruf, die Verknüpfung zum
übergeordneten Element ist darin enthalten. Die
[Dokumentation zu Version 7.0](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/create?view=azure-devops-server-rest-7.0)
nennt `POST`.

**Anhänge (seit 4.6.0):** Die Anwendung Tickets lädt Bilder aus ihrem Formular vor dem Anlegen
hoch, je Bild ein Aufruf
`POST <AZDO_URL>/<Projekt>/_apis/wit/attachments?fileName=<Name>&api-version=<Version>` mit
`Content-Type: application/octet-stream`
([Attachments - Create](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/attachments/create?view=azure-devops-server-rest-7.0)),
ohne Hochladen in Teilen. Die Adresse aus der Antwort hängt das Ticket als `AttachedFile` an und
nennt sie als Bildquelle in der Beschreibung. Dafür genügt dasselbe Recht wie zum Anlegen,
„Arbeitselemente: Lesen und Schreiben“ (`vso.work_write`). Einzelheiten:
[tickets.md](tickets.md), „Bilder am Ticket“.

## Eigenes Zugriffstoken je Benutzer (seit 4.2.0)

Wer angemeldet im Portal ein Ticket anlegt, braucht ein **eigenes Zugriffstoken**. Hinterlegt
wird es unter **Konto**, Abschnitt „Azure DevOps“. Es braucht „Arbeitselemente: Lesen und
Schreiben“, am besten zusätzlich „Identität: Lesen“ (Scope „Identity (Read)“, siehe unten).
Angelegt wird es in Azure DevOps: oben rechts auf das eigene Profil, dann „Sicherheit“ →
„Persönliche Zugriffstoken“. Tickets, die diese Person im Portal auslöst, entstehen mit ihrem
Token, und Azure DevOps nennt sie als Ersteller.

**Kein Ticket ohne eigenes Token:** Ohne hinterlegtes Token legt eine angemeldete Person kein
Ticket an. Das gemeinsame Token des technischen Kontos (`AZDO_PAT`) springt dafür nicht ein.

| Wo | Mit eigenem Token | Ohne |
|---|---|---|
| Tickets: Aufgabe anlegen (auch aus einer Aufgabe heraus), Bilder am Ticket | Person | abgelehnt |
| Tickets → Spezialfunktionen: Aufgaben zu einer User Story, Import starten und fortsetzen | Person | abgelehnt |
| Firewall-Regeln: „Gemeinsames Ticket erstellen“ und „Ticket erneut anlegen“ | Person | abgelehnt |
| Zertifikatsinventar → Tickets, Knopf „Ticket(s) jetzt anlegen“ | Person | abgelehnt |
| AD-Vergleich, fehlende Gruppen beantragen | Person | abgelehnt |
| Lesen: Hierarchie, Ticket-Übersicht, Ticket-Angaben an Aufgaben, Vorschau eines Imports, Prüfung und Probeanlage der Verwaltung, Verbindungstest | – | technisches Konto (`AZDO_PAT`) |
| Zeitplan, Kommandozeile, API für Skripte | – | immer technisches Konto |

**Ein Ablauf für alle Stellen** (`devopstickets.py`): Zugang der Person holen, senden, Ergebnis
festhalten. Was daraus folgt, gilt in jeder der Anwendungen oben gleich:

- **Ohne eigenes Token** antwortet das Portal mit HTTP 403 und dem Weg zu „Konto“; Azure DevOps
  wird nicht gefragt. Das gilt auch für die Spezialfunktionen (bis 4.11.0 dort HTTP 400). Firewall
  („Ticket erneut anlegen“) und AD-Vergleich leiten wie bisher auf die Seite mit dem Hinweis um.
- **Ein Token, das sich nicht lesen lässt** (Schlüsseldatei getauscht, Adresse von Azure DevOps
  geändert, Adresse ohne https), ist ein Fehlschlag wie eine Ablehnung: HTTP 502 mit dem Grund.
- **Der Grund einer Ablehnung steht auf der Seite**, in allen Anwendungen: HTTP-Status und
  Meldung von Azure DevOps, nie ein Zugriffstoken. Firewall und AD-Vergleich verwiesen bis 4.11.0
  nur auf das Log. Weil beide nach dem Senden umleiten, merkt sich das Portal den Grund zehn
  Minuten lang für diese Person; in der Adresse steht nur ein zufälliger Schlüssel (`grund=`).
  Nach einem Neustart des Portals in dieser Zeit nennt die Seite stattdessen das
  Änderungsprotokoll.
- **Änderungsprotokoll:** je angelegtem Ticket ein Eintrag mit der Nummer (`#4711 …`), je
  Fehlschlag einer mit dem Grund und dem Ergebnis „fehlgeschlagen“.

| Wo | Aktion im Änderungsprotokoll |
|---|---|
| Tickets: Formular und Aufgaben zu einer User Story | „Aufgabe in Azure DevOps anlegen“, je Aufgabe |
| Tickets: Import | „Ticket-Import: Elemente anlegen“, ein Eintrag je Lauf mit den Nummern als Bereiche |
| Zertifikatsinventar → Tickets | „Zertifikats-Ticket anlegen“, je Zertifikat; dazu wie bisher „Ticket-Lauf starten“ |
| Firewall | „Firewall-Ticket anlegen“ (beim Speichern der Regeln), „Firewall-Ticket erneut anlegen“ |
| AD-Vergleich | „AD-Gruppen beantragen“ |

Der Import schreibt mit Absicht keinen Eintrag je Element: Ein Lauf legt bis zu mehrere hundert
an, die Nummern je Element stehen auf der Seite des Imports. Läufe ohne Person (Zeitplan,
Kommandozeile, API) schreiben diese Einträge nicht: Für sie hat sich nichts geändert.

- **Hinweis vor dem Absenden:** Wer anlegen darf und kein eigenes Token hat, sieht an den
  betroffenen Formularen einen gelben Hinweis mit dem Weg zu „Konto“. In der Firewall ist der
  Schalter „Gemeinsames Ticket erstellen“ dann aus; die Regeln lassen sich ohne Ticket speichern.
- **Tickets sperrt die Seite:** In der Anwendung Tickets steht statt des Hinweises ein Pop-up über
  dem Anlege-Formular und den Spezialfunktionen, das sich nicht schließen lässt. Hinaus führen
  „Token hinterlegen“, „Angelegte Tickets ansehen“ und „Zur Startseite“. Wo man nur liest
  („Angelegt“, „Epics und Prüfung“), bleibt es der Hinweis. Derselbe Baustein sperrt die
  Anwendung Aufgaben ohne Benachrichtigungsziel (`templates/_gate.html`, `static/gate.js`).
- **Meine Aufgaben:** Mit der Wahl „Tickets“ oder „Beides“ liest die Seite die offenen, einem
  selbst zugewiesenen Tickets nur mit dem eigenen Token und ordnet sie nach dem Feld für die
  Fälligkeit (`AZDO_FIELD_DUE_DATE`); siehe [Aufgaben](aufgaben.md).
- **Tagesübersicht der Aufgaben (seit 4.9.0):** Wer den Schalter dafür unter Mein Konto →
  Benachrichtigungen setzt, bekommt seine überfälligen, heute fälligen und liegengebliebenen
  Tickets in der Tagesübersicht. Gelesen wird im Hintergrund, ohne Sitzung, ebenfalls nur mit
  dem eigenen Token; ohne eigenes Token geht keine Anfrage raus.
- **Ablehnung am Server:** Ein Formular, das trotzdem ein Ticket verlangt, lehnt das Portal ab,
  bevor es Azure DevOps fragt. Es entsteht nichts; in der Firewall werden dann auch die Regeln
  nicht gespeichert, die Eingaben bleiben im Formular stehen.
- **Speichern nur mit Konto:** Beim Speichern fragt das Portal Azure DevOps mit dem neuen Token
  und liest, wem es gehört. Gespeichert wird das Token nur, wenn Azure DevOps das Konto **mit
  Domäne** nennt (`DOMÄNE\konto` oder E-Mail-Adresse). Sonst wird nichts gespeichert, und die
  Meldung nennt den Grund:
  - Azure DevOps nimmt das Token nicht an oder ist nicht erreichbar (geprüft wird das Lesen
    einer Liste, Recht „Arbeitselemente: Lesen“),
  - Azure DevOps nennt zum Token kein Konto,
  - Azure DevOps nennt das Konto ohne Domäne (siehe „Domäne“ unten).

  Ob das Token auch schreiben darf, zeigt erst das erste Ticket.
- **Kein stiller Wechsel:** Ist ein Token hinterlegt, aber abgelaufen, scheitert das Ticket mit
  einem Hinweis auf „Konto“. Es entsteht nicht ersatzweise unter dem technischen Konto.
- **Nur über `https://`** (seit 4.10.0): Ist `AZDO_URL` mit `http://` eingetragen, nimmt das
  Portal kein persönliches Token an und verwendet auch kein hinterlegtes. Das technische Konto
  bleibt davon unberührt (siehe „Anbindung“).
- **Höchstens fünf Prüfungen in 15 Minuten** (seit 4.10.0): Jedes neue Token prüft das Portal
  gegen Azure DevOps, ebenso „Konto neu lesen“. Je Person sind fünf Versuche in 15 Minuten
  möglich; ein gespeichertes Token zählt nicht mit. Die Grenze gilt je Prozess des Portals.
- **An die Person gebunden** (seit 4.10.0): Im verschlüsselten Wert stehen Benutzer und Adresse.
  Ein Wert, der in die Zeile einer anderen Person kopiert wird, gilt nicht. Werte von vor
  4.10.0 bindet das Portal beim ersten Gebrauch nach dem Start an ihre Zeile; ein später
  auftauchender ungebundener Wert gilt erst nach einem Neustart. Wer Datenbank **und**
  Schlüsseldatei hat, ist dadurch nicht aufgehalten.
- **Sperren löscht das Token** (seit 4.10.0): Wird ein Benutzer gesperrt, entfernt das Portal
  sein Token. Nach dem Freigeben trägt er es neu ein; sein Konto für „Zugewiesen an“ bleibt.
- **Token entfernen:** Danach legt die Person im Portal kein Ticket mehr an. Ihr Konto für
  „Zugewiesen an“ bleibt eingetragen; andere weisen ihr weiter Tickets zu.
- **Ablaufdatum** (seit 4.3.0, freiwillig): Azure DevOps nennt es beim Erstellen des Tokens. Mit
  Datum erinnert das Portal 14 und 3 Tage vorher und am Ablauftag, ab 8 Uhr, an das persönliche
  [Standardziel](benachrichtigungen.md). Zusätzlich steht der Hinweis ab 14 Tagen vorher auf der
  Startseite und in „Tickets“; wer kein Ziel hat, sieht nur ihn. Das Datum lässt sich ändern, ohne
  das Token neu einzugeben. Wer ein Datum einträgt, das schon näher liegt, bekommt erst die
  nächste Erinnerung. Das Portal kann es nicht selbst auslesen: Dafür bräuchte das Token
  mehr Rechte als „Arbeitselemente“.
- Ändert ein Admin die Adresse von Azure DevOps, trägt jeder sein Token neu ein: Es geht nur an
  die Adresse, für die es eingetragen wurde.
- Ohne `AZDO_URL` und `AZDO_PAT` ist die Anbindung aus, auch für Benutzer mit eigenem Token.

## Eigenes Konto für „Zugewiesen an“ (seit 4.6.0)

Wer in „Tickets“ unter „Zugewiesen an“ wählbar sein soll, braucht ein eingetragenes Konto in
Azure DevOps. **Das Konto trägt niemand mehr von Hand ein:** Das Portal liest es mit dem
eigenen Zugriffstoken der Person. Unter **Konto**, Abschnitt „Azure DevOps“, wird es nur noch
angezeigt.

- **Beim Speichern des Tokens:** Das Portal fragt ab, wem das Token gehört, und trägt dieses
  Konto ein. Es ersetzt jedes frühere, auch ein von Hand eingetragenes.
- **Aus Azure DevOps lesen:** Der Knopf im Konto fragt mit dem hinterlegten Token erneut ab und
  trägt das Konto ein, sofern Azure DevOps es mit Domäne nennt; sonst bleibt das bisherige.
- **Bestand:** Konten, die vor dieser Regel eingetragen wurden (auch von Hand), bleiben stehen,
  bis die Person ein Token speichert. Wer ein Token hat, aber kein Konto oder eines ohne Domäne,
  sieht im Konto den Hinweis, „Aus Azure DevOps lesen“ zu drücken.
- **Verwaltung → Benutzer** zeigt das Konto nur noch an. Ein Admin kann es leeren („Konto
  leeren“, Protokoll „Azure-DevOps-Konto leeren“); das nimmt die Person aus der Auswahl
  „Zugewiesen an“. Einen Wert setzen kann auch ein Admin nicht.
- Gelesen wird `GET <Sammlung>/_apis/connectionData`, Feld `authenticatedUser`. Diese Adresse
  steht nicht in der REST-Referenz des Herstellers; seine eigenen Client-Bibliotheken nutzen
  sie. Aus Domäne und Konto wird `DOMÄNE\konto`, eine E-Mail-Adresse bleibt, wie sie ist.
- **Domäne (seit 4.7.2):** Ein Azure DevOps Server (on-premises) nennt in `connectionData` nur das Konto
  ohne Domäne. Das Portal fragt dann zwei weitere Stellen, bis eine die Domäne nennt:
  1. die Identität zum Token (`GET <Sammlung>/_apis/identities?identityIds=…`, „Identities -
     Read Identities“). Das eigene Token braucht dafür den Scope „Identity (Read)“.
  2. ein Arbeitselement, das dem Konto zugewiesen ist (`[System.AssignedTo] = @Me`, ein
     Treffer): Dort steht das Konto so, wie Azure DevOps es unter „Zugewiesen an“ führt. Der
     Eintrag gilt nur, wenn er dieselbe Identität nennt oder auf das Konto endet.

  Nennt keine der beiden die Domäne, speichert das Portal weder Token noch Konto. Abhilfe: das
  Token mit dem Scope „Identity (Read)“ neu erstellen oder sich in Azure DevOps ein Ticket
  zuweisen lassen, dann das Token noch einmal speichern.
- Jede Änderung steht im Protokoll („Eigenes Azure-DevOps-Konto setzen“).

## Tickets für Zertifikate

Ein Ticket bekommt jedes Zertifikat, das

- in weniger als `CERT_TICKETS_THRESHOLD_DAYS` Tagen abläuft und noch gültig ist,
- nicht archiviert ist (ein ersetztes Zertifikat ist archiviert),
- keinen Status aus `CERT_TICKETS_SKIP_STATUSES` trägt und
- **noch kein Ticket hat.** Mit Ticket entsteht nie ein zweites.

| Variable | Bedeutung | Standard |
|---|---|---|
| `CERT_TICKETS_PROJECT` | Projekt der Tickets; ohne Projekt keine Tickets | – |
| `CERT_TICKETS_ASSIGNED_TO` | Zugewiesen an, z. B. `FIRMA\jdoe` oder eine E-Mail-Adresse | – |
| `CERT_TICKETS_PARENT_ID` | Nummer des übergeordneten Arbeitselements | – |
| `CERT_TICKETS_THRESHOLD_DAYS` | Ticket ab so vielen Tagen vor dem Ablauf | `45` |
| `CERT_TICKETS_DUE_DAYS_BEFORE_EXPIRY` | Fälligkeit des Tickets: so viele Tage vor dem Ablauf | `1` |
| `CERT_TICKETS_SKIP_STATUSES` | Status ohne Ticket, Liste (im Portal einer pro Zeile) | `Gelöscht,Ersetzt` |
| `CERT_TICKETS_AUTO` | Das Portal legt selbst regelmäßig an | `false` |
| `CERT_TICKETS_INTERVAL_MINUTES` | Abstand der automatischen Läufe | `60` |

**Inhalt des Tickets**

Titel und Beschreibung stehen in der **Ticket-Vorlage**. Ein Admin bearbeitet sie im Portal unter
**Verwaltung > Zertifikatsinventar**, Karte Ticket-Vorlage (seit 1.16.0, vorher eine Datei). Die
Platzhalter sind dort am Anfang beschrieben. Beim Speichern prüft das Portal die Vorlage und lehnt
einen unbekannten Platzhalter ab. Die Änderung gilt ab dem nächsten Lauf ohne Neustart und steht im
Änderungsprotokoll. **Mitgelieferte Vorlage wiederherstellen** verwirft die eigene.

Eine Vorlagendatei aus 1.15.0 und älter (`CERT_TICKETS_TEMPLATE_FILE` in `portal.env`) hat das
Portal bis 3.20 beim Start einmalig übernommen. Seit 3.21.0 zählt die Zeile nicht mehr; wer von
so alt aktualisiert, geht über 3.20 oder trägt die Vorlage im Portal ein. `infraportal ticket-template` gibt die mitgelieferte
Vorlage aus.

Mitgelieferter Aufbau:

- Titel: `Zertifikatablauf am <JJJJ-MM-TT>: <Produkte>`, ohne Produkte der Name des Zertifikats.
- Beschreibung: Seriennummer, Art, Ausgestellt von, Zweck, Systeme, Ausgestellt für, je eine
  Zeile `<div><b>Name:</b> Wert</div>`.
- Fälligkeit: Ablaufdatum minus `CERT_TICKETS_DUE_DAYS_BEFORE_EXPIRY`, frühestens heute.

**Die Nummer am Zertifikat**

- Die Nummer steht auf der Detailseite und in der Übersicht und ist ein Link zum Ticket.
- Über „Bearbeiten“ lässt sie sich von Hand eintragen, ändern oder leeren. Eine eingetragene
  Nummer verhindert ein neues Ticket; nach dem Leeren legt der nächste Lauf wieder eines an.
- **Beim Ersetzen bleibt die Nummer am ersetzten Zertifikat.** Das neue Zertifikat hat kein
  Ticket und bekommt sein eigenes, sobald es selbst fällig ist.

**Auslösen** (vier Wege, alle führen denselben Lauf aus):

| Weg | Aufruf |
|---|---|
| Automatisch | `CERT_TICKETS_AUTO=true`, das Portal prüft beim Start und danach im eingestellten Abstand |
| Im Portal | Zertifikatsinventar → **Tickets**: Liste der fälligen Zertifikate und ein Knopf zum Anlegen |
| Auf dem Server | `infraportal --env-file portal.env certificate-tickets` |
| Per Skript von einem anderen Rechner | `POST /api/v1/certmanager/tickets/run`, siehe [api.md](api.md) |

Scheitert ein Ticket, bricht der Lauf an dieser Stelle ab, meldet den Fehler und versucht es beim
nächsten Mal erneut. Bereits angelegte Tickets bleiben.

## Tickets für Firewall-Regeln

| Variable | Bedeutung | Standard |
|---|---|---|
| `FIREWALL_TICKETS_PROJECT` | Projekt der Tickets; ohne Projekt keine Tickets | – |
| `FIREWALL_TICKETS_ASSIGNED_TO` | Zugewiesen an | – |
| `FIREWALL_TICKETS_PARENT_ID` | Nummer des übergeordneten Arbeitselements | – |

Regeln werden auf der Seite **Regeln bearbeiten** (Knopf auf der Serverseite) angelegt und
geändert. Alle Zeilen
werden gemeinsam gespeichert, bei einem Fehler bleibt alles unverändert. Ist der Schalter
**Gemeinsames Ticket erstellen** an, entsteht ein Ticket mit den neuen Ports dieses Vorgangs:

| Änderung | Im Ticket |
|---|---|
| Neue Regel | alle Ports, Art `neu` |
| Ports erweitert (`443` → `443-445`, `22, 443` → `22, 443, 8080`) | nur `444-445` bzw. `8080`, Art `erweitert` |
| Andere Gegenstelle, anderes Protokoll oder andere Richtung | alle Ports, Art `neu` |
| Nur Ports entfernt oder nur andere Angaben | nicht im Ticket |
| Neue Ticket-Nr. in dieser Zeile eingetragen | nicht im Ticket, es gibt schon eines |

- Die Nummer steht als Link im Verlauf jeder betroffenen Regel. Eine Regel kann so mehrere Tickets
  haben. Das Feld Ticket-Nr. bleibt für von Hand eingetragene Tickets.
- Scheitert die Anlage, bleiben die Regeln gespeichert. Die Serverseite nennt den Grund aus
  Azure DevOps und zeigt **Ticket erneut anlegen** mit demselben Inhalt oder **Verwerfen**.
- Beides verlangt das eigene Zugriffstoken der Person (siehe „Eigenes Zugriffstoken je
  Benutzer“); ohne ist der Schalter aus.
- Die Vorlage bearbeitet ein Admin unter **Verwaltung > Firewall-Management** wie bei den Zertifikaten. Eine
  Zeile, die mit `Regel:` beginnt, wiederholt sich je Regel. Eine Datei aus
  `FIREWALL_TICKETS_TEMPLATE_FILE` (1.15.0 und älter) übernahm das Portal bis 3.20 einmalig;
  seit 3.21.0 zählt sie nicht mehr.
  `infraportal ticket-template --app firewall` gibt die mitgelieferte aus.
- Fertigstellung: 30 Tage nach der Anlage. Der Tag der
  Anlage zählt in der Zeitzone des Portals (bis 4.11.0 in UTC), wie bei den Zertifikaten.

## Tickets für fehlende AD-Gruppen (seit 3.69.0)

| Variable | Bedeutung | Standard |
|---|---|---|
| `ADCOMPARE_TICKETS_PROJECT` | Projekt der Tickets; ohne Projekt lässt sich nichts beantragen | – |
| `ADCOMPARE_TICKETS_ASSIGNED_TO` | Zugewiesen an | – |
| `ADCOMPARE_TICKETS_PARENT_ID` | Nummer des übergeordneten Arbeitselements | – |

Die Sollvorlagen im [AD-Vergleich](ad-vergleich.md) legen auf Knopfdruck **ein** Ticket mit allen
Gruppen an, die einem Benutzer laut Vorlage fehlen. Die Vorlage des Tickets bearbeitet ein Admin
unter **Verwaltung > AD-Vergleich**; eine Zeile, die mit `Regel:` beginnt, wiederholt sich je
fehlender Gruppe. `infraportal ticket-template --app adcompare` gibt die mitgelieferte aus.
Fertigstellung: 14 Tage nach der Anlage; der Tag der Anlage zählt in der Zeitzone des Portals
(bis 4.11.0 in UTC). Scheitert die Anlage, nennt die Seite den Grund aus Azure DevOps.

## Erste Einrichtung

Die Automatik ist mit Absicht aus, damit beim ersten Start nichts ungefragt entsteht.

1. Unter **Verwaltung > Anbindungen** (bis 3.18: Portal), Abschnitt „Azure DevOps“, Adresse und Zugriffstoken eintragen und speichern (seit 1.19.0; das Token wird verschlüsselt gespeichert). `CERT_TICKETS_PROJECT` steht dort oder unter **Verwaltung > Zertifikatsinventar**. Der Knopf **Verbindung prüfen** unter Anbindungen prüft Adresse und Zugriffstoken; auf den Seiten Zertifikatsinventar und Firewall-Management prüft er das Projekt der Anwendung und, falls eingetragen, das übergeordnete Ticket. Er ändert nichts. Alternativ `infraportal --env-file portal.env check`.
2. `certificate-tickets --dry-run` zeigt, für welche Zertifikate ein Ticket entstünde.
3. Gibt es zu einem davon schon ein Ticket, die Nummer am Zertifikat eintragen.
4. `certificate-tickets --validate` lässt den Server ein Ticket prüfen, **ohne es zu speichern**.
   Das deckt falsches Token, falschen Typ und fehlende Pflichtfelder auf.
5. `certificate-tickets` legt an. Danach nach Wunsch `CERT_TICKETS_AUTO=true` setzen.

## Bekannte Grenzen

Die Tests laufen gegen eine nachgebaute REST-API von Azure DevOps. Von Version und Konfiguration der
Gegenstelle hängen diese Punkte ab:

- **Prozess:** Name des Arbeitselementtyps, Referenznamen eigener Felder und Pflichtfelder.
  „Verbindung prüfen“ und `certificate-tickets --validate` zeigen Abweichungen, ohne zu speichern.
- **Konto und Domäne:** `connectionData` steht nicht in der REST-Referenz des Herstellers. Welche
  der Stellen die Domäne nennt, hängt vom Server und vom Scope des Tokens ab.
- **Anlage:** Das Portal legt mit `PATCH` an, die Dokumentation zu Version 7.0 nennt `POST`.
