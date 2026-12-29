# Tickets

Anwendung unter `/tickets/`: eine Aufgabe in Azure DevOps anlegen, unter einer User
Story, die man sich über die Hierarchie der Arbeitselemente auswählt. Die gewählten Mandanten
werden die Tags der Aufgabe.

## Einrichten

1. **Anbindung** unter Verwaltung → Anbindungen, Abschnitt „Azure DevOps“: Adresse der Sammlung und
   Zugriffstoken, siehe [azure-devops.md](azure-devops.md). Das Token braucht „Arbeitselemente:
   Lesen und Schreiben“ in jedem Projekt, in dem ein eingetragenes Epic liegt. Es ist dieselbe
   Anbindung, die Zertifikatsinventar und Firewall-Management nutzen.
2. **Epics** unter Verwaltung → Tickets: die Nummern der Epics, eine je Zeile. Mehr ist nicht
   einzutragen. Projekt, Titel und alles unter dem Epic liest das Portal aus Azure DevOps.
   Welches Team zu einem Epic gehört, legt ein Admin unter **Tickets → Epics und Prüfung**
   fest, siehe „Epics und Teams“.
3. **Mandanten** stehen in der gemeinsamen [Vorschlagsliste „Mandant“](vorschlagslisten.md).
4. **Tickets → Epics und Prüfung** (nur Admins) zeigt, ob die Epics gefunden werden, welche Felder Azure
   DevOps für den Aufgabentyp verlangt und ob das Portal sie füllt. Die **Probeanlage** lässt
   Azure DevOps eine Aufgabe prüfen, ohne sie zu speichern.
5. **Rechte** je Benutzer unter Verwaltung → Benutzer: Benutzer (darf anlegen), Nur-Lesen (sieht
   Auswahl und angelegte Aufgaben) oder kein Zugriff.

## Ablauf

1. **Epic wählen.** Zur Auswahl stehen die eingetragenen Epics, zuerst die der eigenen
   Teams.
2. **Weiter nach unten wählen**, eine Liste je Ebene, bis zu einer User Story. Die Listen heißen
   so, wie die Typen im Projekt heißen: „Feature“ oder „Funktion“, „User Story“. Stehen in einer
   Ebene verschiedene Typen, nennt die Liste beide und jeder Eintrag seinen Typ.
3. **Tickets unter der Story:** Ist die User Story gewählt, zeigt die Seite, was schon an ihr
   hängt, frisch gelesen (zuerst und ohne Formular).
4. **„Neues Ticket“** rechts neben der Auswahl öffnet das **Formular:** Titel,
   Beschreibung, Mandanten, optional „Zugewiesen an“ und die Fälligkeit
   (als `TT.MM.JJJJ`; `JJJJ-MM-TT` geht auch). Die Fälligkeit ist Pflicht, sobald Azure DevOps ihr
   Feld im Projekt für den Aufgabentyp verlangt. Die Tickets unter der Story stehen daneben;
   „Abbrechen“ schließt das Formular. Wer aus einer Aufgabe kommt, sieht das Formular sofort.
   „Zugewiesen an“ ist eine Auswahl: „niemand“ und alle nicht gesperrten Benutzer, bei denen ein
   Konto in Azure DevOps eingetragen ist. Das Portal liest es mit dem eigenen Zugriffstoken der
   Person, wenn sie es unter **Konto**, Abschnitt „Azure DevOps“, speichert (siehe
   [azure-devops.md](azure-devops.md), „Eigenes Konto für ‚Zugewiesen an‘“); von Hand trägt es
   niemand ein, die Verwaltung kann es nur leeren. Die Liste zeigt den Namen aus dem AD, sonst den
   Benutzernamen, und dahinter das Konto. Hat noch niemand ein Konto, ist es ein Textfeld. Das
   Formular nimmt **Bilder** an, siehe „Bilder am Ticket“. Gibt es Formularvorlagen, steht ihre
   Auswahl oben im Formular, siehe „Formularvorlagen“.
5. **„Aufgabe anlegen“:** Die Aufgabe entsteht in Azure DevOps und **öffnet sich in einem neuen
   Tab**. Die Seite im Portal zeigt die Bestätigung mit Link; die Auswahl bleibt für die nächste
   Aufgabe unter derselben Story stehen.

**Aus einer Aufgabe heraus** (Anwendung [Aufgaben](aufgaben.md), „Ticket aus einer
Aufgabe“): Der Knopf „Ticket anlegen“ an einer Aufgabe öffnet diese Seite mit `?task=<Nummer>`.
Das Formular bleibt leer, nichts aus der Aufgabe wird übernommen; ein Hinweis nennt die Aufgabe.
Im Formular steht der Abschnitt „An der Aufgabe“: das Ticket als Punkt in die
Checkliste der Aufgabe aufnehmen und wählen, was geschieht, wenn ein Ticket den letzten offenen
Punkt abhakt ([Aufgaben](aufgaben.md), „Tickets als Punkte der Checkliste“).
Nach dem Anlegen vermerkt das Portal das Ticket an der Aufgabe (Abschnitt „Tickets“, Kommentar,
Verlauf) und führt dorthin zurück statt zur Bestätigung hier. Die Herkunft prüft der Server: Die
Aufgabe muss es geben, und man muss sie sehen, die Anwendung Aufgaben öffnen und hier anlegen
dürfen, sonst 404, und nichts entsteht. Ohne `task` in der Adresse und bei ausgeschalteter Anwendung
Aufgaben entfällt das alles. Die Aufgabe steht in `ticket_orders.task_id`; die Seite „Angelegt“
filtert nicht nach Team, sie zeigt jedem die selbst angelegten Tickets, Admins alle (siehe „Was die
Aufgabe bekommt“).

Beide Ketten gehen ohne Einstellung: Epic → User Story → Aufgabe und Epic → Feature → User Story
→ Aufgabe. Auch Epics unter Epics werden gelesen.

## Formularvorlagen

Für wiederkehrende Tickets: Eine Formularvorlage füllt das Formular „Ticket anlegen“. Gepflegt
werden sie auf der Seite **Formularvorlagen** (`/tickets/templates`) der Anwendung; das Portal
liefert keine mit und liest keine aus Azure DevOps.

| Feld der Vorlage | Wirkung im Formular |
|---|---|
| Name | steht in der Auswahl; je Team nur einmal, Groß- und Kleinschreibung zählt nicht |
| Team | die Vorlagen der eigenen Teams stehen in der Auswahl oben; leer = für alle |
| Titel | füllt den Titel |
| Beschreibung | füllt die Beschreibung, zum Beispiel als Gerüst mit Zwischenüberschriften |
| Mandanten | hakt sie an; ein Name, den die Vorschlagsliste nicht mehr kennt, bleibt weg |
| Fällig in Tagen | setzt die Fälligkeit, gezählt ab dem Tag der Übernahme; wirkt nur, wenn das Formular ein Feld für die Fälligkeit hat |

- **Schon Eingetragenes bleibt stehen.** „Übernehmen“ füllt nur leere Felder, und die Meldung
  nennt, was unverändert blieb. „Zugewiesen an“ und Bilder ändert eine Vorlage nie. Ohne
  JavaScript lädt die Seite neu; gewählte Bilder sind dann neu auszuwählen.
- Projekt, Bereich und Typ stehen nicht in der Vorlage: Sie folgen aus der gewählten User Story
  und den Einstellungen.
- Anlegen, ändern und löschen darf, wer in der Anwendung schreiben darf, auch die Vorlagen für
  alle. Wer auf Teams eingeschränkt ist, sieht die Vorlagen für alle und die der eigenen Teams und
  ändert nur letztere. Nur-Lesen sieht die Liste. Jede Änderung steht im Änderungsprotokoll.
- Höchstens 200 Vorlagen je Team, ebenso viele für alle.
- Etwas anderes sind die **Ticket-Vorlagen** der Verwaltung: Sie bestimmen den Text der Tickets,
  die das Portal zu Zertifikaten, Firewall-Regeln und AD-Gruppen erzeugt
  ([azure-devops.md](azure-devops.md)).

## Bilder am Ticket

Das Feld „Bilder“ unter der Beschreibung nimmt Screenshots an: über die Dateiauswahl (mehrere
auf einmal) oder mit **Strg+V** aus der Zwischenablage. Jedes gewählte Bild steht mit Vorschau,
Name und Größe darunter und lässt sich einzeln entfernen.

- **Im Ticket stehen die Bilder am Ende des Beschreibungstextes**, in der gewählten Reihenfolge,
  und zusätzlich als Anhang am Arbeitselement. Das Textfeld bleibt reiner Text; mitten im Text
  steht kein Bild. Das Formular sagt das am Feld.
- **Grenzen:** höchstens 5 Bilder, je höchstens 5 MiB, zusammen höchstens 20 MiB. So bleibt die
  Anfrage unter der Grenze, die IIS für das Portal setzt (21 MiB); ein anderer Reverse-Proxy
  muss für `/tickets/` ebenso viel durchlassen.
- **Formate:** PNG, JPEG, GIF und WebP. Das Portal prüft den Anfang der Datei, nicht Name oder
  gemeldeten Typ. SVG und alles andere lehnt es ab.
- **Name im Ticket:** der Dateiname ohne Pfad und ohne Sonderzeichen, mit der Endung, die zum
  Inhalt passt. Ein Bild aus der Zwischenablage heißt „Screenshot 1“, „Screenshot 2“ und so
  weiter. Der Name ist auch der Alternativtext des Bildes.
- **Ablauf:** Zuerst prüft das Portal alle Eingaben, dann lädt es die Bilder nach Azure DevOps
  (`POST <Sammlung>/<Projekt>/_apis/wit/attachments`, je Bild ein Aufruf), dann legt es die
  Aufgabe an. Nimmt Azure DevOps ein Bild nicht an, entsteht keine Aufgabe, und die Meldung
  steht am Feld. Schon hochgeladene Bilder bleiben dann ohne Ticket in Azure DevOps liegen;
  das Portal löscht sie nicht.
- **Nach einer Ablehnung** bleibt der eingegebene Text stehen. Mit JavaScript bleiben auch die
  Bilder gewählt. Ohne JavaScript lädt die Seite neu, und die Bilder sind neu auszuwählen; die
  Meldung sagt das. Ohne JavaScript gibt es nur die Dateiauswahl, ohne Strg+V und Vorschau.
- Hochgeladen wird mit demselben Zugriffstoken wie beim Anlegen (eigenes, sonst das technische
  Konto); das Recht „Arbeitselemente: Lesen und Schreiben“ genügt.
- Bilder gibt es nur am Formular. Die Spezialfunktionen und der Import aus einer JSON-Datei
  nehmen keine an.

## Epics und Teams

Ein Admin ordnet unter „Epics und Prüfung“ jedem Epic höchstens ein Team zu. Ein Epic ohne
Team gilt für alle; ohne jede Zuordnung bleibt alles wie vorher.

| Wer | Auswahl |
|---|---|
| gehört Teams an | Epics der eigenen Teams, dann die ohne Team; „Alle Epics zeigen“ ergänzt die übrigen |
| ist auf Teams eingeschränkt | dasselbe, aber ohne „Alle Epics zeigen“; auch über die Adresse oder ein selbst gebautes Formular legt er unter fremden Epics nichts an |
| gehört keinem Team an | alle Epics |

- Für Admins gilt dasselbe wie für andere, sie sind nie eingeschränkt.
- Öffnet man den Link eines Kollegen auf ein fremdes Epic, zeigt die Seite von selbst alle Epics.
- **Spezialfunktionen** richten sich nicht nach dem Team: Sie arbeiten mit einer Nummer aus
  Azure DevOps, und es gilt, was der Zugang der Person dort darf.
- Wird das Team in der Vorschlagsliste mit „auch an Datensätzen“ umbenannt, zieht die
  Zuordnung mit.

## Was die Aufgabe bekommt

| Feld | Wert |
|---|---|
| Übergeordnetes Element | die gewählte User Story |
| Projekt, Bereich, Iteration | wie bei der User Story |
| Typ | Verwaltung → Tickets, „Typ der neuen Aufgabe“; leer = der Typ aus Verwaltung → Anbindungen (Vorgabe `Task`) |
| Tags | die gewählten Mandanten, einer oder mehrere |
| Titel | wie eingegeben, höchstens 255 Zeichen |
| Beschreibung | der eingegebene Text, Zeile für Zeile; HTML in der Eingabe wird nicht ausgeführt, sondern als Text gezeigt. Dahinter die Bilder, eines je Zeile |
| Anhänge | die Bilder aus dem Formular; ohne Bild keiner |
| Zugewiesen an | das Konto des gewählten Benutzers, wie unter Verwaltung → Benutzer eingetragen (ohne Benutzer mit Konto: wie eingegeben); „niemand“ lässt die Aufgabe nicht zugewiesen (das Portal trägt niemanden von sich aus ein) |
| Fälligkeit | in das Feld, das unter Verwaltung → Anbindungen als „Feld für die Fälligkeit“ eingetragen ist; ohne Eintrag gibt es das Feld im Formular nicht. Verlangt Azure DevOps das Feld, verlangt es auch das Formular |
| Feste Felder | Mandantenfeld und „Weitere feste Felder“ aus Verwaltung → Anbindungen, wie bei allen Tickets des Portals |

Als Ersteller nennt Azure DevOps das Konto des Zugriffstokens: die Person selbst. Angelegt wird
nur mit dem eigenen Zugriffstoken, das sie unter „Konto“ hinterlegt hat
([azure-devops.md](azure-devops.md)); ohne lehnt das Portal ab. Wer die Aufgabe im Portal angelegt
hat, steht nur im Portal: auf der Seite „Angelegt“ und im Änderungsprotokoll, nicht in der
Beschreibung der Aufgabe.

Die Seite „Angelegt“ zeigt jedem die Tickets, die er selbst im Portal angelegt hat; Admins sehen
alle, mit der Spalte „Angelegt von“. Maßgeblich ist der Benutzername in `ticket_orders.username`,
verglichen ohne Groß-/Kleinschreibung. Dasselbe gilt für die Bestätigung nach dem Anlegen (die
Nummer des Eintrags steht in der Adresse; eine fremde wirkt wie eine unbekannte) und für die Suche
über alle Anwendungen. Der Abschnitt „Tickets“ an einer Aufgabe nennt ihre Tickets weiter jedem, der
die Aufgabe sieht.

**Status** und **Zugewiesen an** liest die Seite beim Öffnen aus Azure DevOps, in einer Anfrage für
alle gezeigten Tickets (höchstens 200, die neuesten) und mit dem Zugang der Anbindung. Der Stand ist
höchstens zwei Minuten alt, gespeichert wird er nicht. „—“ heißt: Azure DevOps liefert das Ticket
nicht. Antwortet Azure DevOps nicht, bleibt die Liste vollständig: Ein Hinweis steht darüber, die
Spalte Status entfällt, und „Zugewiesen an“ zeigt den Stand beim Anlegen. Eine Minute lang fragt das
Portal dann nicht erneut.

## Spezialfunktionen

Der Knopf **Spezialfunktionen** steht oben in der Anwendung, für alle, die anlegen dürfen. Beide
Funktionen arbeiten mit einer Nummer aus Azure DevOps und nicht nur unter den eingetragenen Epics:
Es gilt, was der Zugang der Person dort darf. Angelegt wird nur mit ihrem eigenen Token; die
Vorschau eines Imports liest ohne eigenes Token mit dem technischen Konto. Ohne eigenes Token
lehnt das Portal das Anlegen mit HTTP 403 ab, wie das Formular.

### Aufgaben zur User Story anlegen

Nummer der User Story eintragen, „Aufgaben zur User Story anlegen“. Unter der Story entsteht je
eingestelltem Namen eine Aufgabe, in der Vorgabe „Umsetzung: <Titel>“ und „Test: <Titel>“. Die Seite
nennt die Namen.

- **Welche Aufgaben das sind**, stellt ein Admin unter Verwaltung → Tickets ein
  („Aufgaben zur User Story“, `TICKETS_STORY_TASKS`): ein Name je Zeile, 1 bis 10 Namen, je
  höchstens 60 Zeichen, kein Komma im Namen. Doppelte Namen zählen einmal, eine leere Liste ist
  die Vorgabe. Ist der Titel mit dem Namen davor länger als 255 Zeichen (Grenze von Azure DevOps),
  wird er am Ende gekürzt.

- Aus der Story kommen Beschreibung, „Zugewiesen an“, Fälligkeit, Mandant, Story Points, Priorität,
  Bereich und Iteration. Mandant heißt: das Mandantenfeld und die Tags, die in der Vorschlagsliste
  „Mandant“ stehen. Andere Tags bleiben weg.
- **Kennt der Aufgabentyp ein Feld nicht, bleibt es weg**, und die Seite nennt es. Im
  mitgelieferten Agile-Prozess haben Aufgaben kein Feld für Story Points; wer sie dort will, nimmt
  das Feld in Azure DevOps in den Typ auf.
- Gibt es eine davon schon (gleicher Titel unter der Story), bleibt sie unverändert. Ein zweiter
  Klick legt also nichts doppelt an, und nach einem Fehler entstehen nur die fehlenden.

### Tickets aus einer JSON-Datei

```json
{
  "formatVersion": 1,
  "parent": { "id": 123456 },
  "items": [
    { "type": "Feature", "title": "Feature 1", "description": "Text",
      "children": [
        { "type": "User Story", "title": "Story 1",
          "children": [ { "type": "Task", "title": "Aufgabe 1" } ] }
      ] }
  ]
}
```

1. **Hochladen und prüfen:** Das Portal liest die Datei (höchstens 2 MB, 2000 Elemente, 8 Ebenen) und
   das Element aus `parent.id`. Die Vorschau zeigt Umfang und Struktur, Angaben, die das Portal nicht
   kennt, und Titel, die es unter dem Element schon gibt. Angelegt ist noch nichts.
   **Typen zuordnen**: Steht in `type` ein Typ, den das Projekt nicht genau so kennt,
   etwa „Task“ in einem deutschen Projekt, fragt die Vorschau zuerst, als welcher vorhandene Typ
   die Elemente entstehen. Vorgeschlagen ist der deutsche Name (Task → Aufgabe, Bug → Fehler,
   Issue → Problem), für „Task“ sonst der Aufgabentyp der Anbindung. Erst danach kommen die Felder.
2. **Felder in Azure DevOps**: Das Mandantenfeld und jedes Pflichtfeld ohne Vorgabe,
   mit den Werten, die Azure DevOps am jeweiligen Typ erlaubt. Hat ein Feld an der User Story eine
   andere Liste als am Feature, steht es zweimal da. Vorbelegt ist der Wert des Elements aus
   `parent.id`, soweit die Liste ihn kennt. Als Mandantenfeld gilt das Feld aus Verwaltung →
   Anbindungen; ist dort keins eingetragen, das Feld mit dem Namen „Mandant“. Bleibt es leer und ist
   genau ein Mandant als Tag gewählt, nimmt das Portal ihn, wenn die Liste ihn so kennt.
   **Für alle Elemente**, freiwillig: Mandant als Tag, „Zugewiesen an“, Fälligkeit. Verlangt ein
   Typ die Fälligkeit, ist sie Pflicht.
3. **Anlegen:** Zuerst prüft Azure DevOps je Typ ein Element, ohne es zu speichern. Danach entstehen
   die Elemente der Reihe nach, jedes unter dem Element, in dem es in der Datei steht. Projekt,
   Bereich und Iteration kommen vom Element aus `parent.id`. Die Seite zeigt den Fortschritt; der
   Import läuft weiter, wenn man sie schließt.

`type` heißt am besten so, wie der Typ im Projekt heißt (deutscher Server: „Aufgabe“ statt „Task“); andere Namen ordnet die Vorschau zu.
`description` ist Text; HTML darin erscheint als Text. Projekt, Typ und Titel des Elements liest das
Portal aus Azure DevOps, nicht aus der Datei.

**Anhalten und Fortsetzen:** Beim ersten Fehler hält der Import an, ebenso über „Anhalten“ und nach
einem Neustart des Portals. „Fortsetzen“ legt nur an, was fehlt. Bleibt bei einem Element offen, ob
Azure DevOps es noch angelegt hat, sucht das Portal es zuerst unter seinem Elternteil. Rückgängig
machen lässt sich ein Import nicht; Angelegtes löscht man in Azure DevOps.

Eine Vorschau sieht nur, wer sie hochgeladen hat; gestartete Importe sehen alle, die anlegen dürfen.
Anhalten und fortsetzen kann nur, wer hochgeladen hat. Die Seite „Angelegt“ führt die drei
Aufgaben auf, die Elemente eines Imports nicht: Sie haben ihren eigenen Verlauf beim Import.

## Was in den Listen steht

- Die eingetragenen Epics stehen immer da.
- Darunter fehlen Elemente in einem Endzustand (Vorgabe: `Closed`, `Removed`, `Done`,
  `Geschlossen`, `Entfernt`, `Erledigt`; Verwaltung → Tickets).
- Aufgaben oder Fehler, die direkt an einem Feature hängen, stehen nicht in den Listen: Darunter
  entsteht nichts.
- Ein Feature ohne offene User Story steht da; das Portal sagt dann, dass darunter nichts wählbar
  ist. Die Story legt man in Azure DevOps an und lädt die Hierarchie neu.
- Der gelesene Stand gilt fünf Minuten (einstellbar). **„Hierarchie neu laden“** liest sofort.
- Gelesen werden höchstens 3000 Elemente und acht Ebenen; ist mehr da, sagt die Seite das.

## Einstellungen (Verwaltung → Tickets)

| Einstellung | Schlüssel | Vorgabe |
|---|---|---|
| Epics | `TICKETS_EPICS` | leer |
| Aufgaben entstehen unter (Typ) | `TICKETS_PARENT_TYPES` | `User Story` |
| Nicht zur Auswahl in diesen Zuständen | `TICKETS_HIDDEN_STATES` | `Closed`, `Removed`, `Done`, `Geschlossen`, `Entfernt`, `Erledigt` |
| Hierarchie neu lesen nach (Minuten) | `TICKETS_CACHE_MINUTES` | 5 |
| Typ der neuen Aufgabe | `TICKETS_TASK_TYPE` | leer = zentraler Typ |
| Mandant ist Pflicht | `TICKETS_TENANT_REQUIRED` | aus |
| Aufgaben zur User Story | `TICKETS_STORY_TASKS` | `Umsetzung`, `Test` |
| Feld der Story Points | `TICKETS_FIELD_POINTS` | `Microsoft.VSTS.Scheduling.StoryPoints` |
| Feld der Priorität | `TICKETS_FIELD_PRIORITY` | `Microsoft.VSTS.Common.Priority` |

**Bestand:** Installationen, die Azure DevOps schon vor diesen Vorgaben benutzten, haben andere
Werte als Einstellung eingetragen, soweit keine gesetzt war (je Wert eine Zeile „Einstellung
übernehmen“ im Änderungsprotokoll):

| Einstellung | Bestand | neue Installation |
|---|---|---|
| Typ der Arbeitselemente (Verwaltung → Anbindungen) | `Aufgabe` | `Task` |
| Mandant ist Pflicht | an | aus |
| Aufgaben zur User Story | `Test`, `Umsetzung`, `Transport/Dokumentation` | `Umsetzung`, `Test` |

Heißt die Ebene über den Aufgaben im Projekt anders (etwa „Product Backlog Item“), gehört ihr
Name in „Aufgaben entstehen unter“. Mehrere Namen sind möglich, etwa für zwei Projekte mit
verschiedenen Prozessen.

## Pflichtfelder

Verlangt der Prozess ein Feld, das das Portal nicht füllt, lehnt Azure DevOps die Aufgabe ab; die
Meldung von Azure DevOps steht dann auf der Seite, und nichts ist entstanden.

- **Tickets → Prüfung** listet je Projekt die Felder, die Azure DevOps für den Aufgabentyp als
  Pflicht meldet, und ob das Portal, das Formular oder eine Vorgabe sie füllt. „Offen“ gehört
  mit festem Wert nach Verwaltung → Anbindungen, „Weitere feste Felder“ (`AZDO_FIXED_FIELDS`).
- **Ein Pflichtdatum** (ein Termin, der je Aufgabe verschieden ist) trägst du unter Verwaltung →
  Anbindungen, Abschnitt „Azure DevOps“, als „Feld für die Fälligkeit“ (`AZDO_FIELD_DUE_DATE`) ein. Das Formular verlangt die
  Fälligkeit dann, und die Prüfung zeigt das Feld als „im Formular“. Dasselbe Feld nutzen die
  Tickets für Zertifikate und Firewall-Regeln; es muss also in deren Typ ebenfalls vorhanden
  sein.
- Bereichs-ID und Iterations-ID (`System.AreaId`, `System.IterationId`) leitet Azure DevOps aus
  den Pfaden ab, die das Portal setzt; die Prüfung zählt sie als gefüllt.
- Regeln, die ein Feld nur unter Bedingungen verlangen, stehen nicht in dieser Liste. Die findet
  die **Probeanlage**: Azure DevOps prüft eine Aufgabe unter dem gewählten Element mit allen
  Regeln und speichert nichts.

## Sicherheit

- Das Zugriffstoken steht nie in Seite, Protokoll oder Fehlermeldung.
- Anlegen, Neuladen und Probeanlage verlangen das Formular-Token; anlegen darf nur, wer in der
  Anwendung schreiben darf. Die Prüfung sehen nur Admins.
- Das Formular legt nur unter Elementen, an, die unter einem eingetragenen Epic hängen
  (die Spezialfunktionen auch darüber hinaus). Eine von Hand
  geänderte Nummer in der Adresse führt zu keiner Aufgabe.
- Mandanten kommen nur aus der Vorschlagsliste. Ein Name mit Komma oder Semikolon taugt nicht als
  Tag und wird abgelehnt.
- Bilder: Als Bildquelle kommt nur die Adresse ins Ticket, die Azure DevOps für den
  Anhang nennt, und nur, wenn sie unter der eingetragenen Adresse von Azure DevOps liegt
  (gleiches Schema, gleicher Host und Port, Pfad der Sammlung). Sonst entsteht keine Aufgabe.
  Die Vorschau im Formular bleibt im Browser; die Content-Security-Policy ist unverändert.
- Jede Anlage, auch eine abgelehnte, und jede Probeanlage steht im Änderungsprotokoll, mit der
  Nummer des Tickets. Das gilt auch für die Aufgaben zu einer User Story (je Aufgabe ein Eintrag
  „Aufgabe in Azure DevOps anlegen“, dazu „Aufgaben zu User Story anlegen“); ein
  Import schreibt am Ende jedes Laufs einen Eintrag „Ticket-Import: Elemente anlegen“ mit den
  Nummern als Bereiche. Bei einer
  abgelehnten steht der Grund dabei (HTTP-Status und Meldung von Azure DevOps), dazu
  eine Zeile `POST /tickets/create` mit `HTTP 502`: Das ist die Antwort des Portals auf die
  Ablehnung, nicht der Status von Azure DevOps.

## Bekannte Grenzen

Die Tests laufen gegen ein nachgebautes Azure DevOps nach der Doku des Herstellers. Von Version und
Konfiguration der Gegenstelle hängen diese Punkte ab und sind nach der Einrichtung zu prüfen:

- **Lesen ohne Projekt in der Adresse:** Das Portal fragt
  `GET <Sammlung>/_apis/wit/workitems?ids=…&$expand=relations&errorPolicy=omit`. Die Doku führt
  das Projekt dort als optional. Die Prüfung zeigt sofort, ob die Epics gefunden werden.
- **Typnamen:** Ob die Ebene über den Aufgaben wirklich „User Story“ heißt und der Aufgabentyp
  „Task“ (Vorgabe) oder „Aufgabe“ (deutscher Server).
- **Zustände:** Ob die Endzustände so heißen wie in der Vorgabe.
- **Tags:** Mehrere Tags gehen mit Semikolon in das Feld `System.Tags` (so zeigen es die
  Beispiele der Doku). Gibt es einen Mandanten noch nicht als Tag, braucht das Konto des Tokens
  das Recht „Tagdefinition erstellen“.
- **Zugewiesen an:** In welcher Schreibweise Azure DevOps ein Konto annimmt
  (`DOMÄNE\konto`, E-Mail-Adresse oder Anzeigename).
- **Pflichtfelder:** Was die Prüfung als „offen“ zeigt und was die Probeanlage meldet.
- **Bilder:** Ob Azure DevOps den Anhang annimmt und die Bilder in der Beschreibung
  zeigt. Die Adresse des Anhangs muss unter `AZDO_URL` liegen: Meldet der Server sich unter
  einem anderen Namen als dort eingetragen, lehnt das Portal das Bild ab. Die Antwort mit 200
  oder 201 gilt als Erfolg.
- **Neuer Tab:** Ob der Browser den Tab öffnet. Blockt er Pop-ups für das Portal, bleibt der Link
  in der Bestätigung.
