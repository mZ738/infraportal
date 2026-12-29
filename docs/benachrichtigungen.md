# Persönliche Benachrichtigungen

Jeder Benutzer hinterlegt **eigene Ziele** (E-Mail, Teams, Webhook) und **abonniert**, was ihn
betrifft: einen Bereich ganz oder einzelne Einträge, auf Wunsch nur ein Team oder bestimmte
Mandanten. Die Alarme kommen aus dem [Monitoring](monitoring.md); ohne die Anwendung Monitoring gibt
es diese Seiten nicht.

## Wo

| Seite | Wer | Inhalt |
|---|---|---|
| Glocke in der Kopfzeile → **Mein Konto → Benachrichtigungen** (`/account/notifications`) | jeder angemeldete Benutzer | was ankommt und was nicht, eigene Ziele und Abonnements |
| **Hinweis auf der Startseite einer Anwendung** | wer zu ihr nichts abonniert hat | kurze Auswahl zum Abonnieren |
| **Glocke am Eintrag** (Listen und Detailseiten) | jeder, der den Bereich sehen darf | einen Eintrag mit einem Klick abonnieren oder abmelden |
| **Verwaltung → Benachrichtigungen** (`/admin/notifications`) | Admins | alle Benutzer, Ziele und Abonnements; von dort Ziele und Abonnements eines Benutzers bzw. eines Ziels der Verwaltung pflegen |
| **Monitoring → Ziele** | die Rollen des Monitorings; den Link sehen nur Admins | Hinweis „nur Abonniertes“ an Zielen der Verwaltung mit Abonnements, Link zu deren Abonnements |

Die Zahl an der Glocke oben zählt die eingeschalteten eigenen Abonnements.

Die Seite beginnt mit dem Reiter **Was bekomme ich?**. Danach folgen die übrigen in der
Reihenfolge der Voraussetzung: **Ziele**, **Abonnements**, **Aufgaben**, **Meine Server** und
**Berichte**; ein Reiter fehlt, wenn es seinen Abschnitt für das Konto nicht gibt. „Ziel anlegen“ steht im Reiter Ziele als Knopf über der
Liste und ist offen, solange es kein Ziel gibt. Die Seite eines Benutzers in der Verwaltung hat
dieselben Reiter; die Übersicht der Verwaltung hat die Reiter Benutzer, Ziele des Monitorings,
Eigene Ziele und Wochenübersicht. Jeder Reiter hat eine Adresse, etwa
`/account/notifications#abonnements`.

## Was bekomme ich?

Der erste Reiter hat eine Zeile je Anwendung, die das Konto öffnen darf:

- **Das kommt:** jede Art Nachricht mit Grund (Abonnement, verantwortlich für einen Server,
  beobachtet in Dokumentation und Git, automatisch bei Aufgaben, Abo eines Berichts, eigenes
  Zugriffstoken für Azure DevOps), Ziel und Takt. Trifft ein Alarm auf mehrere Gründe zu, stehen alle da;
  er kommt trotzdem [je Ziel nur einmal](#wie-es-im-alertmanager-aussieht).
- **Das kommt nicht:** nicht abonnierte Bereiche mit „Abonnieren“, ausgeschaltete Schalter und
  Abonnements, die nicht wirken, mit dem Grund (ausgeschaltet, Ziel ausgeschaltet, Berechtigung
  fehlt, fremdes Team, Monitoring nicht eingerichtet).
- Anwendungen ohne persönliche Nachrichten stehen am Ende mit „verschickt keine
  Benachrichtigungen“.
- Fehlt das Standardziel oder ist es ausgeschaltet, steht das als Warnung darüber, und was dorthin
  ginge, steht unter „Das kommt nicht“.

Admins sehen den Reiter auch auf der Seite eines Benutzers in der Verwaltung und können dort für ihn
abonnieren.

## Hinweis und kurze Auswahl

Hat eine Person zu einer Anwendung kein wirksames Abonnement, steht auf deren Startseite „Du
bekommst zu … keine Benachrichtigungen“. Wer für Server verantwortlich ist und deren Alarme
bekommt, liest stattdessen, dass nur diese kommen.

- **Wo:** Anwendungen mit abonnierbarem Bereich (Tabelle unten), sofern der Bereich in dieser
  Installation etwas meldet. Ohne Prometheus und Alertmanager steht der Hinweis nur bei den
  Schwachstellen, deren Meldung das Portal selbst verschickt.
- **„Abonnieren“** klappt eine kurze Auswahl auf: eigene Teams oder alles, sofort oder wöchentlich,
  „Warnung und kritisch“ oder „nur kritisch“; in Server / Systeme dazu die Bereiche Server und Sicherheit.
  Vorbelegt sind eigene Teams, sofort, Warnung und kritisch. Mit mehreren Teams entsteht je Team ein
  Abonnement. Bei den Schwachstellen gibt es Takt und Stufe nicht. Auf Teams eingeschränkte
  Benutzer haben nur ihre Teams; ihr Abonnement folgt ihnen, wenn sie sich ändern. „Mehr Auswahl“
  führt zum vollen Formular.
- Das Abonnement geht an das Standardziel, sonst an das erste eingeschaltete. **Ohne Ziel** führt
  die Auswahl zuerst zu „Ziel anlegen“ und danach zurück.
- Der Hinweis verschwindet mit jedem wirksamen Abonnement der Anwendung, auch einem über die
  Glocke, oder mit **„Nicht mehr zeigen“**: je Person und Anwendung, dauerhaft. „Wieder zeigen“
  steht in der Zeile der Anwendung im Reiter „Was bekomme ich?“.

## Eigene Ziele

- Arten und Prüfung wie bei den Zielen der Verwaltung ([monitoring.md](monitoring.md), „Ziele“):
  E-Mail über den Mailserver des Portals, Teams über einen Workflow, Webhook mit optionalem
  Bearer-Token. Adresse und Token sind verschlüsselt gespeichert und werden nie wieder angezeigt.
- Eine Adresse wird **nicht bestätigt**. Jede Änderung steht im
  Änderungsprotokoll, und Admins sehen alle Ziele.
- Höchstens 20 Ziele je Benutzer. Das erste ist das **Standardziel**; die Glocke am Eintrag
  abonniert dorthin. Wird das Standardziel gelöscht, rückt das nächste nach.
- **Testnachricht** wie bei den Zielen der Verwaltung: sofort, nur an dieses Ziel, ohne
  Entwarnung.
- Löschen eines Ziels löscht alle Abonnements an dieses Ziel; die Seite fragt nach.

## Abonnements

| Bereich | Auswahl einzelner Einträge | Mandant | Team | Anwendung, deren Leserecht nötig ist |
|---|---|---|---|---|
| Lizenzen und Zugänge | Lizenzen, Pools, Zugänge | – | ja | Lizenzen und Zugänge |
| Zertifikate | Zertifikate, Server | ja | ja | Zertifikate |
| Automic | Jobs | – | ja | Automic |
| Monitoring (gemeldete Prüfungen) | Prüfungen, Meldender Rechner | – | ja | Monitoring |
| Server | Server | ja | ja | Server / Systeme |
| Sicherheit | Server | ja | ja | Server / Systeme |
| AD-Gruppen | Gruppen | – | ja | AD-Gruppen-Wächter |
| SAP | Systeme (SID) | – | ja | SAP |
| Schwachstellen | – | – | ja | Schwachstellen |

- Ohne Auswahl gilt das Abonnement für den ganzen Bereich. Filter sind optional; leer heißt
  „alle“. Mehrere Filter gelten zusammen (Team **und** Mandant **und** Auswahl).
- **Bekommt:** „Warnung und kritisch“ oder „nur kritisch“.
- **Was kommt:** Das Formular zeigt unter „Das kommt als Benachrichtigung“ die
  Meldungen des Bereichs mit ihrer Stufe, schon bei der Wahl des Bereichs aufklappbar je Bereich.
  Die Liste stammt aus den Regeln, die das Portal gerade an Prometheus gibt: Sie zeigt nur, was
  in dieser Installation eingeschaltet ist. Beim Ändern eines Abonnements mit „nur kritisch“
  sind Meldungen, die nur als Warnung kommen, grau markiert.
- **Art:** „sofort“ (jeder Alarm einzeln, über den Alertmanager) oder „wöchentlich“
  (Wochenübersicht, siehe unten).
- Bündeln, Erinnern, Entwarnung, Wartung und Quittieren gelten wie bei den Zielen der Verwaltung.
- **Nach einer Wartung** kommt eine Nachricht mit den Alarmen, die schon vorher gemeldet waren und
  noch offen sind; neue meldet der Alertmanager selbst ([monitoring.md](monitoring.md#nach-der-wartung)).
- Höchstens 200 Abonnements je Benutzer bzw. Ziel und 200 Einträge je Abonnement.
- **Nur, wer den Bereich sehen darf** (mindestens „Nur-Lesen“ in der Anwendung oder Admin). Fehlt
  das Recht später, bleibt das Abonnement stehen, wird aber nicht mehr ausgeliefert; die Übersicht
  zeigt es als „ohne Berechtigung“. Ein deaktiviertes Konto bekommt nichts.
- Betriebsalarme des Portals (Portal nicht abfragbar, Prüfer oder Zulieferer meldet nicht,
  übergeordneter Server nicht erreichbar, Backup oder ein Hintergrundlauf scheitert,
  Lebenszeichen) sind nicht abonnierbar; sie bleiben bei
  den Zielen der Verwaltung.

## Schwachstellen: neuer kritischer Fund

Der Bereich „Schwachstellen“ meldet keinen Alarm aus Prometheus, sondern ein Ereignis: Bringt ein
Abruf aus dem Security Center neue kritische Funde, verschickt das Portal selbst **eine
Sammelmeldung je Abruf und Team** an jedes Ziel, das den Bereich abonniert hat. Was als
neu und als kritisch gilt und was die Meldung nennt: [schwachstellen.md](schwachstellen.md),
„Alarm: neuer kritischer Fund“.

- **Abonnieren:** „Neues Abonnement für“ → Schwachstellen; wahlweise ein Team. Stufe und
  Art gibt es hier nicht zu wählen: Die Meldung kommt immer sofort und zählt als kritisch. Eine
  Auswahl einzelner Server und eine Glocke am Eintrag gibt es nicht.
- **Wer was bekommt:** wie bei den Alarmen. Ein Abonnement mit Team bekommt nur die
  Meldung dieses Teams; eines ohne bekommt je Team eine und dazu die Meldung „ohne
  Team“. Auf Teams eingeschränkte Benutzer bekommen nur die Meldungen ihrer
  Teams, die „ohne Team“ nie. Treffen mehrere Abonnements eines Ziels dieselbe
  Meldung, kommt sie einmal.
- **Ziele der Verwaltung** lassen sich genauso abonnieren. Anders als ein Abonnement eines
  Alarm-Bereichs schränkt dieses nicht ein, welche Alarme das Ziel sonst bekommt.
- **Versand durch das Portal selbst**, wie die Wochenübersicht: E-Mail, Adaptive Card für Teams,
  Webhook mit `"type": "portal.vulnerabilities.critical"`, `day` (Tag des Abrufs), `title`,
  `text`, einem Abschnitt mit den Funden (`items` mit `text`, `link`, `severity`; `more` für die
  nicht genannten) und `links` zur Liste. Prometheus und Alertmanager braucht es dafür nicht.
- Kein Bündeln, kein Erinnern, keine Entwarnung, kein Quittieren; Wartungsfenster und
  Stummschaltungen wirken nicht. In der Wochenübersicht steht der Bereich nicht, „wöchentlich“
  lässt sich dafür nicht speichern.
- Scheitert der Versand an ein Ziel, steht das im Protokoll des Portals; ein zweiter Versuch
  folgt nicht.

## Aufgaben

Die Anwendung [Aufgaben](aufgaben.md) schickt eine Tagesübersicht an Werktagen und
eine Sofortnachricht, wenn jemand anderes einem eine Aufgabe zuweist, einen als
Mitwirkenden einträgt oder in einem Kommentar mit „@“ erwähnt. Beides geht an das
**Standardziel**, ohne Abonnement. Unter Mein Konto → Benachrichtigungen steht dafür der
Abschnitt **„Aufgaben“** mit zwei Schaltern (vorgegeben an), nur für Benutzer, die die Anwendung
nutzen dürfen. Mit angebundenem Azure DevOps steht dort ein dritter Schalter
(vorgegeben aus): die eigenen Tickets aus Azure DevOps in der Tagesübersicht, soweit überfällig,
heute fällig oder liegengeblieben. Die Uhrzeit stellt ein Admin unter Verwaltung → Aufgaben
ein. Dargestellt wird
wie die Wochenübersicht (E-Mail mit Text und HTML, Adaptive Card für Teams); an einen Webhook geht
`type` `portal.tasks.daily`, `portal.tasks.assigned`, `portal.tasks.contributor` (Mitwirkung) bzw.
`portal.tasks.mentioned` (Erwähnung)
mit `day` statt `week` und dazu `links`.

## Alarme meiner Server

Wer an einem Server als verantwortliche Person oder Vertretung eingetragen ist
([systeme.md](systeme.md), „Verantwortliche“), bekommt dessen Alarme an das **Standardziel**,
ohne Abonnement und zusätzlich zu allen Abonnements: kritisch und Warnung. Trifft ein Abonnement
an dasselbe Ziel denselben Alarm, kommt er trotzdem nur einmal. Unter Mein Konto →
Benachrichtigungen stellt jede Person im Abschnitt **„Alarme meiner Server“** ein, ob kritisch
und Warnung (Vorgabe), **nur kritisch** oder keine; Admins können das unter „Für andere“ für
einen Benutzer einstellen. Der Abschnitt erscheint nur für Benutzer, die die Anwendung Server /
Systeme sehen dürfen.

- Gemeint sind die Alarme mit dem Label `server_id` dieses Servers: die Prüfungen am Server
  (Abfrage, Patch-Stand, Neustart, Laufwerke, Dienste, Aufgaben, Zertifikate auf dem Server,
  Defender, Support-Ende), Auslastung und Erreichbarkeit. Ein Umbenennen des Servers ändert
  daran nichts. Alarme des Zertifikatsinventars gehören nicht dazu.
- Dazu kommen die Alarme aus Automic, deren Lauf auf diesem Server lief (Fehler, zu lange,
  ungewöhnliche Laufzeit, Job bleibt aus): Der Name des Agenten nennt den Server
  ([automic.md](automic.md), „Agent und Server“). Person und Vertretung bekommen sie auch ohne
  die Anwendung Automic.
- Ohne eingeschaltetes Standardziel geht nichts raus. Gesperrte Konten und Personen, die den
  Server nicht mehr sehen dürfen (Anwendung entzogen, auf ein anderes Team eingeschränkt),
  bekommen nichts; der Eintrag am Server bleibt.
- Ein Wartungsfenster oder eine Stummschaltung schweigt auch diese Alarme. Was nach einer Wartung
  noch offen ist, meldet das Portal auch hier ([monitoring.md](monitoring.md#nach-der-wartung)).
- Änderungen an Verantwortlichen wirken ab dem nächsten Abgleich des Monitorings (Verwaltung →
  Monitoring, „alle … Minuten“), die Einstellung hier sofort.

## Dokumentation

Die Anwendung [Dokumentation](dokumentation.md) schickt Nachrichten an das **Standardziel** der
Person, ohne Abonnement: an Beobachter, wenn ein beobachtetes Dokument im Portal gespeichert wurde;
an die zuständige Person, wenn jemand einen Fehler meldet; an die Leitung des Teams bei einem neuen
Änderungsantrag und an den Antragsteller bei der Entscheidung. Wer kein Standardziel hat, bekommt
nichts. Dargestellt wird wie die Wochenübersicht; an einen Webhook geht `type`
`portal.docs.changed`, `portal.docs.report` bzw. `portal.docs.change`. Die Aufgabe „Dokument prüfen“
14 Tage vor „geprüft bis“ läuft über die Anwendung Aufgaben und deren Nachrichten.

## Git

Die Anwendung [Git](git.md) schickt eine Nachricht an das **Standardziel** aller,
die ein Repository beobachten, wenn es auf `main` einen neuen Stand gibt, ob über das Portal
oder per `git push`. Wer den Stand selbst angelegt hat, bekommt nichts. An einen Webhook geht
`type` `portal.git.changed`.

Sie bekommen außerdem eine Nachricht, wenn ein Merge Request angelegt, kommentiert, gemergt oder
geschlossen wird (`type` `portal.git.merge_request`); auch hier nicht die Person, die es getan hat.

## Eigenes Zugriffstoken für Azure DevOps

Wer unter „Konto“ ein Zugriffstoken mit Ablaufdatum hinterlegt, bekommt 14 und 3 Tage
vorher und am Ablauftag eine Nachricht an das **Standardziel**, ohne Abonnement
([azure-devops.md](azure-devops.md)). An einen Webhook geht `type` `portal.devops.token` mit `day`.
Der letzte Lauf mit Versand steht unter Info.

## Wochenübersicht

Abonnements „wöchentlich“ bekommen einmal je Woche eine Zusammenfassung statt einzelner Alarme.

- **Wann:** Verwaltung → Monitoring, Abschnitt „Benachrichtigung“, „Wochenübersicht: Wochentag“ und
  „Uhrzeit“ (`MONITORING_WEEKLY_DAY`, `MONITORING_WEEKLY_TIME`; Vorgabe Montag 07:00, Zeitzone des
  Portals). Ab dieser Uhrzeit prüft das Portal jede Minute, was fällig ist.
- **Je Ziel eine Nachricht** mit allen Abonnements „wöchentlich“ an dieses Ziel, ein Abschnitt je
  Abonnement und Inhalt. Ohne Inhalt geht nichts raus.
- **Wiederholung:** Scheitert der Versand an ein Ziel, versucht das Portal es am selben Tag alle
  30 Minuten erneut. Läuft das Portal an dem Tag nicht, entfällt die Woche.
- **Versand durch das Portal selbst**, nicht über den Alertmanager (der kennt keine
  Zusammenfassung über Zeit): E-Mail über den Mailserver der Einstellungen, Teams als Adaptive
  Card an den Workflow, Webhook als JSON (`"type": "portal.weekly"`, Woche, Besitzer, Abschnitte
  mit Einträgen, der einleitende Text in `text`; Bearer-Token wie hinterlegt).
- **Vorschau:** Mein Konto → Benachrichtigungen → „Vorschau ansehen“ zeigt die eigene Übersicht,
  wie sie jetzt aussähe (ohne zu versenden).
- **Verwaltung → Benachrichtigungen:** Zeitpunkt, nächster Versand, „Jetzt an alle senden“
  (unabhängig vom Takt; der geplante Versand der Woche bleibt) und die letzten Versände je Ziel
  mit Ergebnis und Zahl der Versuche. Das Protokoll nennt nie eine Adresse; Einträge älter als
  400 Tage entfallen.

| Bereich | Offene Alarme | Vorschau |
|---|---|---|
| Lizenzen und Zugänge | ja | Ablauf in den nächsten 90 Tagen |
| Zertifikate | ja | Ablauf in den nächsten 60 Tagen |
| AD-Gruppen | ja | Änderungen der letzten 7 Tage |
| Automic, Monitoring, SAP, Server, Sicherheit | ja (darunter Support-Ende, Patchday, Fehler und ausgebliebene Läufe, soweit als Alarm offen) | – |

Offene Alarme kommen aus dem Alertmanager, gefiltert wie bei „sofort“; „nur kritisch“ zeigt nur
kritische, quittierte stehen mit „(quittiert)“ da. Die Vorschau filtert nach Auswahl, Team und
Mandant, nicht nach Schweregrad. Ist der Alertmanager nicht erreichbar, nennt die Übersicht das im
Abschnitt statt Alarme zu zeigen. Je Abschnitt höchstens 50 Zeilen, der Rest als Zahl.

## Berichte abonnieren

Mein Konto → Benachrichtigungen, Abschnitt „Berichte“: ein Bericht ([berichte.md](berichte.md))
als Nachricht. Den Abschnitt sieht, wer die Berichte öffnen darf.

- **Bericht:** Management-Summary, Übersicht, Schwachstellenbericht oder Ticketbericht. Zur Wahl
  stehen nur Berichte, die das Konto öffnen darf.

- **Takt:** wöchentlich für die abgeschlossene Vorwoche, zu Tag und Uhrzeit der Wochenübersicht;
  monatlich für den Vormonat, am Ersten zur selben Uhrzeit. Scheitert der Versand, versucht das
  Portal es am selben Tag alle 30 Minuten erneut; läuft es an dem Tag nicht, entfällt der
  Zeitraum.
- **Team** wahlweise; Eingeschränkte wählen nur ihre eigenen. Der Ticketbericht hat keinen
  Teamfilter. Wird ein Team umbenannt, folgt der Filter.
- **Inhalt** wie im Portal für den Besitzer: nur Anwendungen, die er öffnen darf, und nur seine
  Teams, wenn er eingeschränkt ist. Die Rechte gelten zum Zeitpunkt des Versands: Ohne Zugriff
  auf die Berichte oder auf die Anwendung des Berichts geht nichts raus, das Abo zeigt dann den
  Grund.
- **Management-Summary:** per E-Mail Ampeln und Sätze, Link zur Seite, die Summary als PDF im
  Anhang; an Microsoft Teams nur Gesamtampel, Ampel je Bereich und ein Knopf zur Seite.
- **Übrige Berichte:** die Kernzahlen und der Link, in E-Mail und Microsoft Teams gleich, ohne
  PDF. Übersicht: die Zahlen je Anwendung. Schwachstellen: offene Funde je Schweregrad mit
  Veränderung. Tickets: offen und abgeschlossen je Projekt.
- **Webhook:** JSON mit `"type": "portal.report"`, `report` (`zusammenfassung`, `uebersicht`,
  `schwachstellen`, `tickets`), `period`, `kind` (`week`/`month`), `team`, `title` und `link`;
  Bearer-Token wie hinterlegt. Die Management-Summary trägt dazu `light` und `areas` (je `area`,
  `title`, `light`), die übrigen `blocks` (je `title` und `figures` mit `label`, `value`, `note`)
  und `notes`.
- Je Abo „Jetzt senden“ (letzter abgeschlossener Zeitraum, ändert den Takt nicht),
  „Ausschalten“ und „Löschen“; der letzte Versand steht mit Ergebnis daneben. Höchstens 20 Abos je
  Benutzer. Wird das Ziel gelöscht, entfallen seine Abos. Jede Änderung steht im
  Änderungsprotokoll.

## `#`-Verweise in Nachrichten

Steht in einem Text ein Verweis wie `#docs/12` oder `#tasks/7`, zeigt eine Nachricht den Namen
des Ziels statt der Schreibweise:

| Wo | E-Mail und Teams | Webhook |
|---|---|---|
| einleitender Text (z. B. der Grund einer Quittierung) | Name als Link ins Portal | Text unverändert |
| Titel und Zeilen (sind selbst Überschrift oder Link) | Name; der Link steht unter „Verweise“ | Text unverändert |
| alle aufgelösten Verweise | in der Textfassung der E-Mail als Liste „Verweise“ | unter `links`, je Eintrag `text`, `link` und `ref` (Schreibweise im Text) |

- **Wer was sieht:** Aufgelöst wird für den Besitzer des Ziels, nach denselben Regeln wie auf
  einer Seite des Portals. Die Anwendung muss eingeschaltet sein, er muss sie öffnen dürfen, und
  ist er auf Teams eingeschränkt, gilt das auch hier. Alles andere bleibt Rohtext.
- **Ziele der Verwaltung** haben keinen Besitzer. Dort bleibt jeder Verweis Rohtext, damit kein
  Name in einen Kanal gelangt, dessen Leser das Portal nicht kennt.
- **Ohne `BASE_URL`** gibt es keinen Link, nur den Namen.
- **Welche Nachrichten:** alle, die das Portal selbst verschickt (Wochenübersicht, Aufgaben,
  Dokumentation, Git, Hinweise zu einem Alarm, „neuer kritischer Fund“). Die Alarme selbst
  verschickt der Alertmanager; ihre Texte kommen aus den Regeln und enthalten keine Verweise.

## Glocke am Eintrag

| Zustand | Bedeutung | Klick |
|---|---|---|
| Umriss | nicht abonniert | abonniert diesen Eintrag an das Standardziel (Warnung und kritisch, sofort) |
| gefüllt, Knopf | über die Glocke abonniert (Abonnement mit genau diesem Eintrag, ohne Filter) | meldet ab |
| gefüllt, ohne Knopf | abgedeckt durch ein Abonnement des ganzen Bereichs oder eines mit mehreren Einträgen | – (ändern unter Mein Konto → Benachrichtigungen) |

Ohne eigenes Ziel führt der Klick zu Mein Konto → Benachrichtigungen, „Ziel anlegen“. Der Zustand steht auch im
Tooltip und für Screenreader im Knopf (`aria-pressed`), nicht nur in der Form des Symbols.

Die Glocke steht an Lizenzen, Pools und Zugängen (Liste und Seite), Zertifikaten und Servern
(Seite), gemeldete Prüfungen und Automic-Jobs (Liste) sowie AD-Gruppen (Liste und Seite).

## Für andere (Admins)

- **Benutzer:** Ein Admin legt Ziele und Abonnements für jeden Benutzer an und ändert sie. Es
  gelten dieselben Grenzen wie für den Benutzer selbst (nur Bereiche, die er sehen darf). Das
  Änderungsprotokoll nennt den Admin und „für &lt;Benutzer&gt;“.
- **Ziele der Verwaltung** (Funktionspostfach, Teams-Kanal): Abonnements mit denselben Filtern.
  Ein Ziel **ohne** Abonnement bekommt alle Alarme (nach Schweregrad). Hat es
  mindestens ein eingeschaltetes Abonnement „sofort“, bekommt es **nur noch**, was seine
  Abonnements treffen. Lebenszeichen und Testnachricht bleiben unverändert.

## Wie es im Alertmanager aussieht

Je eigenes Ziel ein Empfänger `benutzer-<Benutzer>-ziel-<Ziel>` (und `…-test` für die
Testnachricht). Je Ziel mit Routen gibt es einen Block, vor den Routen der Ziele der Verwaltung:
eine Route mit `source="portal"` und `continue: true` an den Empfänger `keiner` (stellt nichts
zu), darunter die Routen des Ziels ohne `continue`. Im Block gewinnt die erste passende Route,
**jeder Alarm kommt je Ziel einmal**; danach läuft er weiter zu den übrigen Zielen. Passt keine,
endet er im Block ohne Nachricht. Ein Ziel der Verwaltung mit Abonnements hat denselben Aufbau.

Im Block steht je Abonnement „sofort“ eine Route je Schweregrad. Die Matcher nutzen die Labels der Alarme
([monitoring.md](monitoring.md), „Alarme und Schwellen“): `bereich`, `sachgebiet`, `mandanten`
und die Kennung des Eintrags (`objekt`, `pool`, `certificate_id`, `server_id`, `name`, `id`,
`collector`, `domain` und `group`). Werte kommen nur aus den Tabellen des Portals, Zeichen mit
Bedeutung im regulären Ausdruck sind maskiert.

Dazu je verantwortlicher Person, Server und Schweregrad eine Route an das Standardziel mit den
Matchern `source="portal"`, `server_id="<Nummer>"` und `severity`, im selben Block vor den
Abonnements. Alle Routen eines Blocks erinnern je Schweregrad im selben Abstand; welche zuerst
passt, ändert an der Nachricht nichts.

## Änderungsprotokoll

„Benachrichtigung: Ziel anlegen/ändern/löschen“, „Standardziel wählen“, „Testnachricht senden“,
„abonnieren“, „Abonnement ändern“, „Abonnement einschalten/ausschalten“, „abmelden“,
„Wochenübersicht jetzt senden“, „Alarme meiner Server einstellen“, „Hinweis ausblenden“,
„Hinweis wieder zeigen“; bei Änderungen für andere mit
„(für &lt;Name&gt;)“. Adressen und Tokens stehen nie darin.

## Grenzen

- Eine eingetragene Adresse kann jedes Ziel außerhalb sein; wer einen Bereich sehen darf, kann
  dessen Alarme dorthin leiten. Ausgehende Verbindungen gelten wie bei den Zielen der Verwaltung.
- Ein Abonnement mit Filter auf Mandant oder Team trifft nur Alarme, die das Label tragen.
  Einträge ohne Team bzw. ohne Mandant fallen dann heraus.
- **Auf Teams eingeschränkte Benutzer** ([betrieb.md](betrieb.md)): Ihre Abonnements, sofort wie
  wöchentlich, treffen zusätzlich nur Alarme und Einträge ihrer Teams; im Feld „Team“ ist nur ein
  eigenes erlaubt. Alarme ohne Team, etwa „Automic nicht erreichbar“ oder ein veralteter Abruf der
  Schwachstellen, erreichen sie nie. Die Liste der Abonnements zeigt die Einschränkung in der Spalte
  „Team“.
- Alarme ohne `bereich` (Betrieb des Portals) laufen nie über Abonnements.
- Der Bereich „Schwachstellen“ kennt nur das Ereignis „neuer kritischer Fund“. Der Alarm
  „SchwachstellenAbrufScheitert“ gehört zum Betrieb und bleibt bei den Zielen der Verwaltung.
- „Einmal je Ziel“ gilt für die Alarme „sofort“. Dieselbe Adresse in zwei Zielen sind zwei Ziele.
  Ein Alarm, der sofort kam und noch offen ist, steht mit einem Abonnement „wöchentlich“ auch in der
  Wochenübersicht. Ändert sich, welche Route zuerst passt (Abonnement gelöscht, Verantwortung
  übergeben), meldet der Alertmanager offene Alarme noch einmal.
- Die Wochenübersicht zeigt Fehler von Automic und gemeldeten Prüfungen der Woche nur, solange sie als
  Alarm offen sind; einen Verlauf behobener Alarme gibt es nicht. Ebenso Support-Ende und Patchday
  nur im Rahmen ihrer Alarme, nicht mit eigenem Vorlauf.
