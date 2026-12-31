# Aufgaben

Aufgaben je Team planen und abarbeiten: Jede Aufgabe hat genau eine verantwortliche Person, weitere
können mitwirken, und der Fortschritt steht in Prozent daran. Verantwortliche und Mitwirkende
bekommen eine Tagesübersicht und eine Nachricht, wenn jemand sie einträgt. Aufgaben verweisen mit
`#` auf Einträge anderer Anwendungen, aus einer Aufgabe heraus lässt sich ein Ticket anlegen, und
eine Aufgabe kann sich wiederholen: täglich, werktags, wöchentlich, alle zwei Wochen, monatlich (auch an
einem Wochentag oder nach dem Patchday), vierteljährlich, halbjährlich oder jährlich.

Die Anwendung liegt unter `/tasks/` in der Gruppe „Aufträge“. Ein- und ausgeschaltet wird sie
unter Verwaltung → Anwendungen; ausgeschaltet bleiben ihre Daten erhalten.

## Seiten

| Seite | Adresse | Inhalt |
|---|---|---|
| Meine Aufgaben | `/tasks/` | nicht erledigte Aufgaben, für die man verantwortlich ist, aus allen sichtbaren Teams, gruppiert nach Überfällig, Heute, Diese Woche (bis Sonntag), Später und Ohne Datum; Status direkt in der Zeile, Fortschritt als Balken mit Zahl. Auch als Kanban (`?view=kanban`): die vier Statusspalten nur mit den eigenen Aufgaben, Karten mit Team statt Person, Ziehen ändert den Status, Zuweisen geht dort nicht; erledigte stehen 14 Tage in der letzten Spalte. Darunter in beiden Ansichten der Abschnitt „Ich wirke mit“ als Liste (nicht bei der Wahl „Tickets“). Mit angebundenem Azure DevOps wählt man oben „Aufgaben | Tickets | Beides“: die eigenen Tickets aus Azure DevOps allein oder zusammen mit den Aufgaben, in beiden Ansichten (siehe „Meine Tickets in Azure DevOps“) |
| Team | `/tasks/board` | Board eines Teams: Zeilen je Person (Vorgabe) oder Kanban (`?view=kanban`); mit dem Filter „nur blockierte“ (`?blocked=1`) |
| Liste | `/tasks/list` | dieselben Aufgaben eines Teams wie im Board als Tabelle, mit Filtern und Sammeländerung; siehe „Liste und Sammeländerung“ |
| Aufgabe | `/tasks/<Nummer>` | Kopf mit Titel, Marken, Status, Zuweisung und Fortschritt; darunter die Reiter „Aufgabe“ (Beschreibung, Checkliste, Kommentare), „Angaben“ (Beginn, Wiederholung mit Vorgängerin und Folgeaufgabe, Mitwirkende, Blockiert), „Verweise“ (Tickets, Dokumente) und „Verlauf“ |
| Zeitstrahl | `/tasks/timeline` | nicht erledigte Aufgaben eines Teams je Person über zwölf Monate; siehe „Zeitstrahl, Kalender und Auslastung“ |
| Kalender | `/tasks/calendar` | zwölf Monatsblätter mit der Zahl der fälligen Aufgaben je Tag (`?day=JJJJ-MM-TT` oder `?month=JJJJ-MM` listet die Aufgaben) |
| Auslastung | `/tasks/load` | Zahl der Aufgaben je Person und Monat; nur für Admins und die Leitung des Teams, sonst 403 |
| Archiv | `/tasks/archive` | erledigte Aufgaben, die älter als 14 Tage sind, durchsuchbar, mit Seiten |
| Aufgabe anlegen | `/tasks/new` | Formular, zweispaltig: Mitwirkende, Beginn, Wiederholung, Mandant und „Verweise mit #“ stehen unter „Weitere Angaben“ (offen, sobald dort ein Wert oder ein Fehler steht), „Anlegen“ bleibt am unteren Fensterrand sichtbar; vom Board aus ist das Team vorbelegt, von der Seite eines Eintrags aus der Verweis (`?ref=systems/12`), mit `?template=<Nummer>` eine Aufgabenvorlage |
| Vorlagen | `/tasks/templates` | Aufgabenvorlagen und Checklisten-Vorlagen je Team; siehe „Vorlagen“ |

## Aufgabe

| Feld | Bedeutung |
|---|---|
| Nummer | vergibt das Portal beim Anlegen, nicht änderbar; dieselbe wie in der Adresse `/tasks/<Nummer>`. Sie steht als `#12` hinter dem Titel: auf der Seite der Aufgabe, auf jeder Karte und in den Listen (Meine Aufgaben, Archiv, Zeitstrahl, Kalender, „Aufgaben, die hierauf verweisen“). Das ist nur die Anzeige; der Verweis im Text heißt `#tasks/12` (siehe „Verweise mit #“) |
| Titel | Pflicht, höchstens 200 Zeichen |
| Team | Pflicht; bestimmt, wer die Aufgabe sieht und wem sie zugewiesen werden kann. Vorschläge aus der gemeinsamen Liste „Team“ |
| Verantwortlich | Pflicht, genau eine Person; im Formular „Aufgabe anlegen“ ist vorgegeben, wer anlegt (wenn er im Team wählbar ist). Siehe „Verantwortlich“ |
| Mitwirkende | optional, mehrere (höchstens 20), nie die verantwortliche Person. Siehe „Mitwirkende“ |
| Fortschritt | 0 bis 100 %; mit Checkliste gerechnet, sonst von Hand in Schritten von 10 %. Nicht im Formular, sondern auf der Seite der Aufgabe. Siehe „Fortschritt“ |
| Status | Offen (noch nicht begonnen), In Arbeit, Wartet, Erledigt; bei „Wartet“ ein Freitext „wartet auf“. **Wartet** heißt: Der Ball liegt woanders (Kunde, Lieferant, Freigabe, Ticket). Die Bedeutung steht als Hinweis unter dem Feld |
| Blockiert | kein Status: kommt zu jedem nicht erledigten hinzu. Man würde weiterarbeiten, kann aber nicht. Nicht im Formular, sondern auf der Seite der Aufgabe. Siehe „Blockiert“ |
| Fällig am | optional, `TT.MM.JJJJ`; Pflicht, wenn die Aufgabe sich wiederholt (bei „an einem Wochentag“ und „nach dem Patchday“ setzt das Portal ein leeres Feld auf den nächsten Termin der Regel) |
| Beginn | optional, `TT.MM.JJJJ`, nicht nach der Fälligkeit. Für den Zeitstrahl; ohne Angabe gilt der Tag, an dem die Aufgabe zum ersten Mal nicht mehr „Offen“ war |
| Wiederholung | keine (Vorgabe), täglich, werktags (Mo bis Fr), wöchentlich, alle zwei Wochen, monatlich, monatlich an einem Wochentag, monatlich nach dem Patchday, vierteljährlich, halbjährlich oder jährlich; siehe „Wiederkehrende Aufgaben“ |
| Priorität | normal oder hoch |
| Mandant | optional, aus der Vorschlagsliste „Mandant“, mehrere mit Komma |
| Beschreibung | optional, höchstens 4000 Zeichen |

**Wählbare Personen:** Benutzer, die sich schon einmal angemeldet haben, nicht gesperrt sind,
Zugriff auf die Anwendung haben (Rolle „Nur-Lesen“ oder „Benutzer“, oder Admin) und zum
Team der Aufgabe gehören. Die Teams eines Benutzers setzt ein Admin unter Verwaltung →
Benutzer, auch für Admins und ohne den Benutzer darauf einzuschränken
([betrieb.md](betrieb.md), „Teams eines Benutzers“). Es zählt nur diese Zugehörigkeit: Wer kein Team
hat, ist nirgends wählbar und steht in keinem Board, auch ein Admin nicht. Ohne Skript aktualisiert
das Formular die Liste nicht, wenn man das Team ändert; das Portal prüft die Personen beim
Speichern. Dieselbe Regel gilt für Mitwirkende. Bleibt eine Person eingetragen, die nicht mehr
wählbar ist (gesperrt, anderes Team), steht sie als „gesperrt“ oder „nicht mehr wählbar“ da, bis
jemand sie ändert.

**Checkliste:** höchstens 50 Punkte, je höchstens 200 Zeichen; abhaken, hinzufügen, nach oben
und unten schieben, löschen. Der Text eines Punkts lässt sich nachträglich ändern (siehe „Punkt
bearbeiten“ unten). Ein Punkt kann an ein Ticket gebunden sein und hakt sich dann mit ihm ab (siehe
„Tickets als Punkte der Checkliste“). Die Punkte einer Checklisten-Vorlage lassen sich einfügen
(siehe „Vorlagen“).

**Punkt bearbeiten:** Am Punkt steht „bearbeiten“. Die Seite lädt neu
(`/tasks/<n>?edit=<p>`) und zeigt den Text des Punkts in einem Feld, mit „Speichern“ und
„Abbrechen“; das geht ohne JavaScript. Es gelten dieselben Grenzen wie beim Hinzufügen
(nicht leer, höchstens 200 Zeichen, Leerraum wird zusammengezogen); ist der Text leer oder zu
lang, bleibt das Feld offen und der Punkt, wie er war. Haken, Platz in der Reihenfolge und ein
gebundenes Ticket bleiben; der Fortschritt ändert sich nicht. Bearbeiten darf, wer die
Checkliste pflegt: die Rolle „Benutzer“ und die Leitung des Teams der Aufgabe, nicht
Mitwirkende mit „Nur-Lesen“. Ein unveränderter Text schreibt nichts, auch nicht ins
Änderungsprotokoll. Gespeichert wird mit `POST /tasks/<n>/checklist/<p>/edit`.

**Kommentare:** höchstens 500 je Aufgabe, je höchstens 4000 Zeichen. Nicht änderbar; löschen kann
nur, wer ihn geschrieben hat, auch kein Admin.

**Erwähnen:** „@“ und ein Name im Kommentar erwähnen eine Person; sie bekommt sofort eine
Nachricht (siehe „Benachrichtigungen“).

- Erwähnen lässt sich, wer im Team der Aufgabe wählbar ist, also auch, wer sie sehen darf. Beim
  Tippen von „@“ öffnet sich dieselbe Auswahl wie bei „#“; ohne JavaScript steht die Liste unter
  „Erwähnen mit @“.
- Es gilt der Anzeigename, auch mit Leerzeichen („@Anna Beispiel“), oder der Benutzername
  („@anna“); Groß- und Kleinschreibung zählt nicht, der längste passende Name gewinnt. Tragen zwei
  Personen denselben Anzeigenamen, geht nur der Benutzername; die Auswahl setzt ihn dann ein.
- Aufgelöst wird beim Speichern. Angezeigt wird danach immer der heutige Anzeigename. Was niemanden
  meint, bleibt Text, auch eine E-Mail-Adresse.

**Verlauf:** Anlegen sowie jede Änderung an Status, verantwortlicher Person, Mitwirkenden
(hinzugefügt, entfernt), Fortschritt, Fälligkeit und Wiederholung mit Zeit, Benutzer, altem und
neuem Wert, dazu „Ticket angelegt“ und „Folgeaufgabe angelegt“. Er
steht an der Aufgabe (Tabelle `task_events`), damit ihn auch sieht, wer das Änderungsprotokoll
der Verwaltung nicht öffnen darf.

**Löschen:** Bestätigungsseite; Checkliste, Kommentare, Mitwirkende und Verlauf werden
mitgelöscht. Von einer wiederkehrenden Aufgabe wird nur diese eine gelöscht, nicht ihre
Vorgängerinnen und nicht die Folgeaufgabe.

## Verantwortlich

Eine Aufgabe hat immer eine verantwortliche Person.

- **Pflicht auf jedem Weg:** Formular (anlegen und bearbeiten), „Zuweisen“ auf der Seite der
  Aufgabe und an der Karte, Ziehen im Board. Ohne Person meldet das Formular „Bitte die
  verantwortliche Person wählen.“; die übrigen Wege lehnen ab (400). „Niemand“ gibt es als
  Auswahl und als Zeile im Board nicht mehr.
- **Vorgabe:** Im Formular „Aufgabe anlegen“ ist gewählt, wer anlegt, wenn er im Team
  wählbar ist; sonst ist nichts gewählt.
- **Altbestand:** Das Update trägt bei Aufgaben ohne Person ein, wer sie angelegt hat, wenn es
  den Benutzer noch gibt und er im Team wählbar ist; im Verlauf steht das mit „Portal“ als
  Benutzer. Die übrigen bleiben ohne Person. Dasselbe gilt später, wenn ein Admin den Benutzer
  löscht, der verantwortlich war.
- **„Ohne Verantwortlichen“:** Solche Aufgaben tragen ein Warnzeichen mit diesem Text (Karte,
  Seite der Aufgabe, Archiv, „Aufgaben, die hierauf verweisen“). Im Board stehen sie in einer
  eigenen Zeile ganz oben, die es nur gibt, solange es solche Aufgaben gibt. Wer eine davon
  bearbeitet, muss zum Speichern eine Person wählen; in die Zeile lässt sich nichts ziehen.
- **Gesperrte Benutzer:** Ihre Aufgaben bleiben bei ihnen. Zeile und Karte im Board, die Listen
  und die Seite der Aufgabe zeigen am Namen ein Schloss mit dem Text „gesperrt“.
- **Wechsel:** Wer verantwortlich wird und bisher mitwirkte, wirkt nicht mehr mit (Eintrag im
  Verlauf). Die bisher verantwortliche Person wirkt danach von selbst mit (Eintrag „war
  verantwortlich“ im Verlauf) und lässt sich wie alle Mitwirkenden wieder entfernen. Das
  gilt nicht für gesperrte Benutzer und nicht über die Obergrenze von 20 hinaus; eine
  Sofortnachricht gibt es dafür nicht.

## Mitwirkende

Mehrere Personen je Aufgabe, wählbar wie die
verantwortliche Person (siehe „Wählbare Personen“), höchstens 20, nie die verantwortliche
Person selbst.

- **Eintragen:** im Formular unter „Weitere Angaben“ (Haken je Person) oder auf der Seite der
  Aufgabe unter
  „Mitwirkende“ (hinzufügen, entfernen), beides mit Rolle „Benutzer“. Eine Person, die nicht
  mehr wählbar ist, bleibt eingetragen, bis jemand sie entfernt; neu wählen lässt sie sich nicht.
- **„Ich wirke mit“:** eigener Abschnitt in „Meine Aufgaben“ unter den eigenen Aufgaben, eine
  Liste nach Fälligkeit mit verantwortlicher Person, Status und Fortschritt.
- **Rechte:** Mitwirkende haken Punkte der Checkliste ab, kommentieren, löschen eigene
  Kommentare und setzen den Fortschritt, auch mit Rolle „Nur-Lesen“. Den **Status** ändert
  weiter nur die verantwortliche Person oder die Rolle „Benutzer“ (siehe „Rollen“).
- **Board:** Die Karte steht nur in der Zeile der verantwortlichen Person. Mitwirkende stehen
  als Kürzel auf der Karte („mit AB BM“), der volle Name als Hinweis beim Zeigen und als Text
  für Bildschirmleser.
- **Folgeaufgabe:** übernimmt die Mitwirkenden der erledigten Aufgabe.
- **Benutzer gelöscht:** seine Mitwirkungen verschwinden mit ihm (Tabelle `task_contributors`).

## Blockiert

Eine Aufgabe, die nicht erledigt ist, kann zusätzlich zu ihrem Status **blockiert** sein: Man würde
weiterarbeiten, kann aber nicht. Das grenzt sich von „Wartet“ ab, wo der Ball woanders liegt; beides
geht zusammen.

- **Setzen** auf der Seite der Aufgabe im Reiter „Angaben“ unter „Blockiert“: ein Grund
  (Pflicht, höchstens 300 Zeichen, `#`-Verweise wie überall) und wahlweise Aufgaben, von denen
  sie abhängt (höchstens 10). Wer den Status ändern darf, darf auch blockieren und aufheben,
  also auch die verantwortliche Person mit „Nur-Lesen“.
- **Abhängige Aufgaben suchen**: Das Feld „Abhängig von“ sucht beim Tippen nach
  Titel oder Nummer und zeigt Treffer mit Titel; gewählte Aufgaben stehen als Chips mit „×“
  darüber. Pfeiltasten und Enter wählen, eine reine Nummer übernimmt Enter direkt. Ohne
  JavaScript bleibt es das Textfeld mit Nummern (`12, 15`).
- **Ticket in Azure DevOps**: Das Feld „Wartet auf
  Ticket“ nimmt nur die Nummer eines Tickets (`123456` oder `#123456`); es erscheint, wenn
  Azure DevOps eingerichtet ist. Das Portal holt den Zustand selbst – beim Abgleich der Tickets
  alle 5 Minuten und beim Öffnen der Aufgabe. Ist das Ticket erledigt oder geschlossen, hebt es
  die Blockade auf („Blockade aufgehoben: Ticket 123456 ist erledigt. Grund war: …“). Hängt die
  Aufgabe zusätzlich von Aufgaben ab, müssen beide fertig sein: Das Portal vermerkt das erledigte
  Ticket als Kommentar und die Blockade wartet auf die übrigen Aufgaben. Der Hinweis oben auf
  der Seite zeigt Titel, Zustand und Zuständige des Tickets mit Link.
- **Abhängige Aufgaben** müssen für die Person sichtbar und noch nicht erledigt sein; eine
  Aufgabe hängt nicht von sich selbst ab, und Ringe (A wartet auf B, B auf A) lehnt das Portal
  ab. Sie dürfen in einem anderen Team liegen.
- **Aufheben** von Hand („Blockade aufheben“), durch „Erledigt“ oder **von selbst**: Sind alle
  abhängigen Aufgaben erledigt, hebt das Portal die Blockade auf und schreibt einen Kommentar
  („Blockade aufgehoben: #tasks/12 erledigt. Grund war: …“). Der Kommentar erscheint in der
  Tagesübersicht unter „Neue Kommentare“. Das gilt auch, wenn die abhängige Aufgabe in einem
  Team liegt, das die erledigende Person nicht sieht.
- **Anzeige:** Die Karte im Board und in „Meine Aufgaben“ (Kanban) ist gelb und zeigt
  „Blockiert: Grund · abhängig von …“ mit Warnsymbol, die Zeile in „Meine Aufgaben“ ebenso. Die
  Seite der Aufgabe zeigt oben einen gelben Hinweis mit den abhängigen Aufgaben und ihrem
  Status (unsichtbare nur als Zahl). Im Zeitstrahl ist der Balken gelb wie bei „Wartet“, der
  Text sagt „blockiert“. Das Board hat den Filter „nur blockierte“ mit der Zahl im Team.
- **Verlauf:** Feld „Blockiert“ mit altem und neuem Grund (mit Ticket: „… (wartet auf Ticket
  123456)“); „aufgehoben“ beim Aufheben.
- **Gelöschte abhängige Aufgabe:** fällt aus der Liste; die Blockade bleibt, bis sie von Hand
  aufgehoben wird oder die übrigen abhängigen Aufgaben erledigt sind.

## Fortschritt

Jede Aufgabe zeigt ihren Fortschritt als Balken mit Zahl
(Element `<progress>` mit Beschriftung für Bildschirmleser, daneben „50 %“): auf der Karte, in
„Meine Aufgaben“ samt „Ich wirke mit“ und auf der Seite der Aufgabe.

| Aufgabe | Fortschritt |
|---|---|
| mit Checkliste | gerechnet: erledigte Punkte durch alle Punkte, kaufmännisch gerundet (2 von 4 = 50 %, 1 von 3 = 33 %). Es gibt dann kein Feld; im Kopf steht der Wert mit „aus der Checkliste“ |
| ohne Checkliste | von Hand in Schritten von 10 % (0 bis 100), im Kopf der Seite der Aufgabe |
| alle Punkte abgehakt, Einstellung „zur Prüfung“ | 90 %, bis die Aufgabe erledigt ist |
| erledigt | immer 100 % |

- Wird eine erledigte Aufgabe wieder geöffnet, gilt wieder der gerechnete oder der zuletzt
  gesetzte Wert. An einer erledigten Aufgabe lässt sich der Wert nicht setzen.
- Der von Hand gesetzte Wert bleibt gespeichert (`tasks.progress`), auch während eine
  Checkliste ihn ablöst: Wird der letzte Punkt gelöscht, gilt er wieder.
- 100 % von Hand erledigt die Aufgabe nicht; der Status bleibt, wie er ist.
- **Ändern dürfen** die verantwortliche Person, Mitwirkende (beide auch mit „Nur-Lesen“) und
  die Rolle „Benutzer“.
- Jede Änderung steht im Verlauf („Fortschritt: 30 % → 50 %“), auch wenn ein abgehakter,
  hinzugefügter oder gelöschter Punkt den gerechneten Wert ändert.
- Einen Durchschnitt je Person oder Team gibt es nicht.
- Die Folgeaufgabe einer wiederkehrenden Aufgabe beginnt bei 0 %.

## Wiederkehrende Aufgaben

Das Feld **Wiederholung** im Formular (unter „Weitere Angaben“) macht aus einer Aufgabe eine
wiederkehrende: täglich, „werktags (Mo bis Fr)“, wöchentlich, „alle zwei Wochen“, monatlich,
„monatlich an einem Wochentag“, „monatlich nach dem Patchday“, vierteljährlich, halbjährlich oder
„jährlich“. Sie braucht eine Fälligkeit; ohne Datum meldet das Formular den Fehler am Feld „Fällig
am“.

Zwei Takte tragen eine eigene Regel, die das Formular nach der Auswahl abfragt:

- **monatlich an einem Wochentag:** erster bis vierter oder letzter, dazu der Wochentag („am
  zweiten Dienstag im Monat“),
- **monatlich nach dem Patchday:** 0 bis 27 Tage nach dem Patchday („Patchday + 3 Tage“).
  Patchday ist der zweite Dienstag im Monat.

Bei diesen beiden darf „Fällig am“ leer bleiben: Das Portal trägt den nächsten Termin der Regel
ein, heute eingeschlossen. Ein eingetragenes Datum gilt auch, wenn es nicht auf der Regel liegt;
erst die Folgeaufgabe folgt ihr dann.

**Beim Erledigen** legt das Portal genau eine **Folgeaufgabe** an, in derselben Transaktion wie
die Statusänderung. Das gilt auf jedem Weg: Detailseite, Auswahl in „Meine Aufgaben“, „Ändern“
an der Karte, Ziehen im Board, Formular „Bearbeiten“ (auch wenn dasselbe Formular Fälligkeit
oder Wiederholung ändert: es zählt der neue Stand), eine gleich als erledigt angelegte Aufgabe
und „Nur-Lesen“ an einer eigenen Aufgabe. Die Meldung lautet dann „Erledigt. Die Folgeaufgabe
mit der nächsten Fälligkeit ist angelegt.“; nach dem Ziehen lädt das Board dafür neu.

| Die Folgeaufgabe | |
|---|---|
| übernimmt | Titel, Beschreibung, Team, verantwortliche Person, Mitwirkende, Priorität, Mandant, Wiederholung und die Punkte der Checkliste in ihrer Reihenfolge, alle ohne Haken |
| übernimmt nicht | Kommentare, Tickets, Verlauf, „wartet auf“, Fortschritt (beginnt bei 0 %) |
| Status | Offen |
| Angelegt von | wer erledigt hat |
| Verweise | `#`-Verweise aus Titel und Beschreibung zählen für die Folgeaufgabe wie für jede neue Aufgabe (Suche, „Aufgaben, die hierauf verweisen“) |

**Neue Fälligkeit** = alte Fälligkeit plus Abstand; der Takt hängt an der Fälligkeit, nicht am
Tag des Erledigens.

| Wiederholung | Nächste Fälligkeit |
|---|---|
| täglich | der folgende Kalendertag, auch Samstag und Sonntag |
| werktags (Mo bis Fr) | wie täglich, aber Samstag und Sonntag werden übersprungen: der nächste Tag von Montag bis Freitag (Freitag → Montag). Liegt die Fälligkeit selbst auf einem Wochenende, folgt der Montag. **Feiertage kennt das Portal nicht**: Ein Feiertag von Montag bis Freitag ist ein Termin wie jeder andere |
| wöchentlich | derselbe Wochentag der folgenden Woche |
| alle zwei Wochen | derselbe Wochentag 14 Kalendertage später, auch über Monats- und Jahreswechsel |
| monatlich | derselbe Tag im folgenden Monat; gibt es ihn dort nicht, der letzte Tag des Monats (31.01. → 28.02., im Schaltjahr 29.02.). Das Portal merkt sich den gewünschten Tag: Nach dem 28.02. folgt wieder der 31.03. Er richtet sich neu aus, sobald jemand Fälligkeit oder Wiederholung von Hand ändert |
| monatlich an einem Wochentag | der nächste Termin der Regel nach der bisherigen Fälligkeit, zum Beispiel vom zweiten Dienstag im Dezember auf den zweiten Dienstag im Januar |
| monatlich nach dem Patchday | der nächste Patchday plus Tage nach der bisherigen Fälligkeit; mit vielen Tagen kann er im Folgemonat des Patchdays liegen |
| vierteljährlich, halbjährlich | derselbe Tag drei oder sechs Monate später, am Monatsende wie bei „monatlich“ |
| jährlich | derselbe Tag und Monat im folgenden Jahr. Vom 29.02. aus folgt in einem Jahr ohne Schalttag der 28.02.; das Portal merkt sich den 29. wie bei „monatlich“, im nächsten Schaltjahr ist es wieder der 29.02. |

Liegt das Ergebnis nicht nach heute (eine lange überfällige Aufgabe wird erledigt), geht das
Portal im selben Takt weiter, bis die Fälligkeit in der Zukunft liegt. Es entsteht also eine
Folgeaufgabe, kein Stapel überfälliger. „Heute“ ist der Tag in der Zeitzone des Portals.
Gerechnet wird mit Kalendertagen, nicht mit Stunden: Die Zeitumstellung verschiebt keinen
Termin. Bei „werktags“ folgt auf eine überfällig erledigte Aufgabe der nächste Tag von Montag
bis Freitag nach heute.

**Nur eine je Aufgabe:** Die erledigte Aufgabe merkt sich, dass ihre Folgeaufgabe entstanden
ist (`tasks.recurred_at`). Wird sie wieder geöffnet und erneut erledigt, entsteht keine zweite,
auch dann nicht, wenn die Folgeaufgabe inzwischen gelöscht wurde. Die Folgeaufgabe wiederholt
sich ihrerseits weiter.

**Anzeige:** ein Symbol (zwei Pfeile im Kreis) mit dem Namen des Takts („täglich“, „werktags (Mo
bis Fr)“, „alle zwei Wochen“ …) auf der Karte, in „Meine Aufgaben“ und auf der Detailseite, nie nur als Farbe. Hat
eine Aufgabe ihre Folgeaufgabe schon, steht das Zeichen in Listen nur noch an der
Folgeaufgabe. Die Detailseite zeigt unter „Wiederholung“ den Link zur **Folgeaufgabe** mit
deren Fälligkeit und an der Folgeaufgabe **„Folgt auf …“** mit dem Link zurück, jeweils nur,
wenn man die andere Aufgabe sehen darf. Im Verlauf der erledigten Aufgabe steht „Folgeaufgabe
angelegt“ mit Nummer und Fälligkeit, im Verlauf der neuen „Angelegt … folgt auf #…“.

**Wiederholung beenden:** der Knopf an einer offenen wiederkehrenden Aufgabe (Rolle
„Benutzer“) oder „keine“ im Formular. Die Aufgabe bleibt, beim Erledigen entsteht nichts mehr.

**Benachrichtigung:** Für eine automatisch angelegte Folgeaufgabe gibt es keine
Sofortnachricht, auch nicht an die Mitwirkenden. In der Tagesübersicht steht sie unter „Neu
zugewiesen“, wenn jemand anderes als die verantwortliche Person die Vorgängerin erledigt hat
(er gilt als der, der zugewiesen und die Mitwirkenden eingetragen hat); erledigt die Person
selbst, erscheint sie dort nicht, aber wie jede Aufgabe unter „Heute fällig“ und „Überfällig“.

Ist die verantwortliche Person der Vorgängerin nicht mehr wählbar (gesperrt, anderes
Team), übernimmt die Folgeaufgabe sie trotzdem; sie steht dann wie sonst als „gesperrt“
oder „nicht mehr wählbar“ im Board. Hatte die Vorgängerin keine verantwortliche Person
(Altbestand), hat auch die Folgeaufgabe keine und trägt das Warnzeichen.

## Verweise mit #

In **Titel, Beschreibung und Kommentaren** verweist `#`, die Art des Eintrags und seine Nummer auf
einen Eintrag einer anderen Anwendung. Gespeichert wird der Text, wie er dasteht; mehrere Verweise
je Aufgabe sind möglich. Der Verweis ist, wo es eine eigene Seite gibt, die Adresse dieser Seite.

| Verweis | Eintrag | Anwendung | Führt zu |
|---|---|---|---|
| `#systems/12` | Server | Server / Systeme | `/systems/systems/12` (auch `#systems/systems/12`) |
| `#certmanager/certificates/12` | Zertifikat | Zertifikatsinventar | `/certmanager/certificates/12` |
| `#licenses/licenses/12` | Lizenz | Lizenzen und Zugänge | `/licenses/licenses/12` |
| `#licenses/pools/12` | Lizenzpool | Lizenzen und Zugänge | `/licenses/pools/12` |
| `#licenses/credentials/12` | Zugang | Lizenzen und Zugänge | `/licenses/credentials/12` |
| `#firewall/servers/12` | Server im Firewall-Management | Firewall-Management | `/firewall/servers/12` |
| `#firewall/rules/12` | Firewall-Regel | Firewall-Management | die Regeln ihres Servers (`/firewall/servers/<Server>#rules`); eine Regel hat keine eigene Seite |
| `#software/products/12` | Software-Produkt | Software | `/software/products/12` |
| `#tasks/12` | Aufgabe | Aufgaben | `/tasks/12` |
| `#docs/12` | Dokument | Dokumentation | `/docs/12` |
| `#git/12` | Git-Repository | Git | `/git/r/<Name>/` (die Nummer bleibt, der Name steht in der Adresse) |
| `#git/files/12` | Git-Datei | Git | `/git/files/12`, leitet zur Datei auf `main` weiter; Name „Repository/Pfad“, bei einer gelöschten Datei mit „(gelöscht)“ |
| `#git/mr/12` | Merge Request | Git | `/git/r/<Name>/merge_requests/<Nummer im Repository>` (die Nummer im Portal, nicht die mit „!“, damit der Verweis ohne Repository eindeutig ist) |
| `#sap/12` | SAP-System | SAP | `/sap/systems/<SID>` (angezeigt wird die SID) |
| `#vulnerabilities/hosts/12` | Host | Schwachstellen | `/vulnerabilities/hosts/12` |
| `#vulnerabilities/plugins/156032` | Schwachstelle | Schwachstellen | `/vulnerabilities/plugins/156032` (die Nummer des Plugins in Tenable) |
| `#monitoring/push/12` | Gemeldete Prüfung | Monitoring | `/monitoring/push/12` |
| `#adwatch/gruppen/12` | Beobachtete AD-Gruppe | AD-Gruppen-Wächter | `/adwatch/gruppen/12` (angezeigt wird `Gruppe@Domäne`; die Seite öffnet nur die Rolle „Benutzer“) |
| `#adperm/groups/12` | AD-Gruppe aus der Auswahl | AD-Berechtigungen | das Auftragsformular mit Mandant, Applikation und dieser Gruppe (`/adperm/?tenant=…&application=…&group=12`); eine Gruppe hat keine eigene Seite |
| `#sappackages/12` | Punkt einer Checkliste | SAP Package Bereitstellung | `/sappackages/12` (das Formular des Punkts; es öffnet nur die Rolle „Benutzer“) |

**Anzeige:** ein Link mit dem **Namen** des Eintrags (Servername, Common Name, Produkt, Titel, bei
einer Regel „Server ↔ Gegenstelle (Protokoll Ports)“). Nur den Text `#systems/12`, ohne Namen und
ohne Link, sieht,

- wer die Anwendung des Eintrags nicht öffnen darf oder sie ausgeschaltet ist,
- wessen Einschränkung nach Team den Eintrag verbirgt,
- jeder, wenn es den Eintrag nicht mehr gibt.

In Listen, auf Karten und im Seitentitel steht der Name als Text (der Titel ist dort selbst der
Link zur Aufgabe); ebenso im Abschnitt „Aufgaben, die hierauf verweisen“ und im Hinweis des
Ticket-Formulars. Verweist eine Aufgabe auf eine andere, deren Titel selbst verweist, stehen dort
die Namen nach denselben Regeln, eine Ebene tief: Ein Verweis auf eine weitere Aufgabe bleibt
Text. Auch die Treffer der Suche und die Vorschläge der Art „Aufgabe“ zeigen im Titel die Namen
nach den Rechten dessen, der sucht.
Benachrichtigungen, das Änderungsprotokoll und das Formular zeigen immer den
gespeicherten Text, nie den Namen. Ein Verweis gilt nicht mitten im Wort, in einer Adresse
(`…/seite#systems/12`) oder mit weiterem Pfad (`#systems/12/edit`); HTML in der Eingabe wird als
Text gezeigt.

**Nummern bleiben vergeben**: Die Nummer eines gelöschten Eintrags bekommt kein
neuer Eintrag derselben Art.

**Vorschläge beim Tippen:** In den drei Feldern öffnet `#` eine Liste der Arten, auf die man
verweisen kann: nur Anwendungen, die eingeschaltet sind und die man öffnen darf. Nach der Wahl
(oder nach `#systems/`) sucht jede weitere Eingabe in den Einträgen dieser Art, mit der
[Portal-Suche](suche.md) und ihren Regeln (Rechte, Einschränkung nach Team, höchstens acht
Treffer); ohne Eingabe stehen die ersten Einträge da. Die Wahl setzt den Verweis ein.
Pfeiltasten wählen, Enter oder Tab übernimmt, Escape schließt; die Liste ist für Bildschirmleser
als Auswahlliste ausgezeichnet. Ohne JavaScript tippt man den Verweis von Hand; unter dem Feld
nennt „Verweise mit #“ die möglichen Arten. Die Liste fragt `GET /refs?target=<Art>&q=<Text>`
(JSON, nur lesend); für eine Art, die man nicht öffnen darf, antwortet der Weg mit 404.

## Verweise in Notizen anderer Anwendungen

Dasselbe `#` gilt in freien Texten außerhalb von Aufgaben und Dokumentation, mit Anzeige als Link,
„Verweise mit #“ und Vorschlägen beim Tippen:

| Anwendung | Feld |
|---|---|
| Server / Systeme | Notizen eines Servers |
| Firewall-Management | Notizen eines Servers und eines Netzes, Zweck einer Regel |
| Zertifikatsinventar | Workflow und Notizen |
| Lizenzen und Zugänge | Notiz einer Lizenz, eines Pools, eines Zugangs (die Seite ist ein Formular; unter dem Feld stehen die Verweise als Links) |
| Monitoring | Grund einer Quittierung und einer Wartung; der Grund lässt sich unter „Quittiert“ und „Wartung“ nachträglich ändern ([monitoring.md](monitoring.md)) |
| Git | Beschreibung und Kommentare eines Merge Requests, Kommentar zum Stand ([git.md](git.md#aufgaben)); dort gilt `#12` allein als Aufgabe 12 |

Das Ziel zeigt diese Einträge im Abschnitt **„Weitere Einträge, die hierauf verweisen“** mit Art
und Name, nach denselben Regeln wie oben (Rechte, Einschränkung nach Team). Ein Server im
Firewall-Management, der zu einem Server in Server / Systeme gehört, erscheint als dieser.
Gesucht wird beim Öffnen der Seite in den Notizen selbst, es gibt keine eigene Tabelle dafür.
Ausnahme sind Stände der Anwendung Git: Ihre Verweise hält das Portal beim Push und beim
Speichern in `git_commit_refs` fest, nur ausgeschriebene (`#tasks/12`, nicht `#12` allein, das
in einem gepushten Stand auch eine Nummer eines anderen Systems sein kann). Eine Quittierung
erscheint dort, solange sie aktiv ist; das Portal fragt den Alertmanager höchstens alle 30 Sekunden
und wartet höchstens 2 Sekunden. Antwortet er nicht, fehlen nur die Quittierungen. So zeigt eine
Aufgabe die Meldungen, die mit `#tasks/12` an ihr hängen.

## Aufgaben, die hierauf verweisen

Die Seite eines Servers, eines Zertifikats, einer Lizenz, eines Lizenzpools, eines Zugangs, eines
Servers im Firewall-Management (dort auch Verweise auf seine Regeln), eines Software-Produkts,
eines Dokuments, (Reiter „Aufgaben“) eines Git-Repositorys und eines
Merge Requests, eines SAP-Systems, eines Hosts und einer Schwachstelle zeigt den Abschnitt
„Aufgaben, die hierauf verweisen“: Titel, Status, verantwortliche Person,
Fälligkeit und Team, offene zuerst, höchstens 200. Ebenso die Seite einer gemeldeten
Prüfung (Monitoring), einer beobachteten Gruppe (AD-Gruppen-Wächter), das Formular eines
Punkts (SAP Package Bereitstellung) und das Auftragsformular der AD-Berechtigungen, sobald
dort eine Gruppe gewählt ist.

- Nur, wenn die Anwendung Aufgaben eingeschaltet ist und man sie öffnen darf; gezeigt werden nur
  Aufgaben, die man sehen darf (Einschränkung nach Team).
- Mit Rolle „Benutzer“ in Aufgaben steht dort **„Aufgabe anlegen“**: Das Formular öffnet sich mit
  dem Verweis in der Beschreibung.
- Grundlage ist die Tabelle `task_links` (Aufgabe, Art, Nummer). Sie wird bei jeder Änderung an
  Titel, Beschreibung oder Kommentaren der Aufgabe neu berechnet, auch wenn ein Kommentar
  gelöscht wird, und mit der Aufgabe gelöscht.

## Aufgaben nach dem Löschen

Wird ein Eintrag gelöscht, führen `#`-Verweise darauf ins Leere. Das Portal sagt das vorher und
legt danach Aufgaben an, damit jemand die Verweise anpasst.

**Vorher** zeigt die Bestätigung, welche Dokumente und Notizen anderer Anwendungen auf den
Eintrag verweisen, mit Namen und Link, soweit man sie öffnen darf. Was man nicht öffnen darf,
steht nur als Zahl da. Dazu kommt, wie viele offene Aufgaben ihn nennen.

**Danach**, mit eingeschalteter Anwendung Aufgaben:

- Je zuständige Person entsteht eine Aufgabe **„<Art> <Name> gelöscht: Verweise prüfen“**. Jeder
  verweisende Eintrag ist ein Punkt der Checkliste mit Art, Name und Verweis, z. B.
  `Dokument „Wiederanlauf“ (#docs/14): Verweis auf Server srv01 anpassen`. Die Beschreibung sagt, wer wann gelöscht hat; der gelöschte Eintrag steht dort nur
  mit Namen, nicht als neuer Verweis.
- Zuständig ist die Person des Dokuments. Für Dokumente ohne zuständige Person und für Notizen ist
  es die Person, die gelöscht hat. Das gilt auch, wenn die zuständige Person im Team der
  Aufgabe nicht wählbar ist (dieselbe Regel wie im Formular, „Wählbare Personen“ oben:
  gesperrt, nie angemeldet, kein Zugang zur Anwendung Aufgaben, anderes Team). Ist auch
  die Person, die gelöscht hat, dort nicht wählbar, bleibt die Aufgabe ohne verantwortliche
  Person im Team.
- Team der Aufgabe: das des Dokuments, bei Notizen das des Eintrags, dem die Notiz gehört.
  Sonst gilt das des gelöschten Eintrags, zuletzt das erste der Person, die gelöscht hat. Gesucht
  wird ohne Einschränkung nach Team: Ein Dokument, das die löschende Person nicht sieht,
  bekommt seine Aufgabe trotzdem.
- Die zuständige Person bekommt eine Nachricht wie bei einer Zuweisung, außer sie hat selbst
  gelöscht.
- **Offene Aufgaben**, die auf den Eintrag verweisen, bekommen einen Kommentar des Portals: wer
  wann gelöscht hat und dass der Verweis nicht mehr weiterführt. Erledigte bleiben unberührt.

| Gelöscht wird | Mit gelöscht und mitgezählt |
|---|---|
| Server (Server / Systeme) | seine Stammdaten und Firewall-Regeln |
| Zertifikat | – |
| Client-Netz (Firewall-Management) | seine Regeln |
| Firewall-Regel, einzeln oder alle eines Servers | – |
| Lizenz, Lizenzpool, Zugang | – |
| Software-Produkt | – |
| SAP-System | – |
| Git-Repository (endgültig) | seine Merge Requests |
| Dokument: Datei fehlt seit 7 Tagen | – |

**Dokumente** löscht das Portal nicht; archivierte bleiben über Verweise erreichbar. Fehlt die
Datei eines Dokuments seit sieben Tagen auf der Freigabe, legt der stündliche Lauf der
Dokumentation die Aufgaben an, einmal je Dokument. Statt der löschenden Person springt dann die
zuständige Person des fehlenden Dokuments ein. Ist auch sie nicht wählbar oder gibt es keine,
entsteht die Aufgabe ohne verantwortliche Person im Team des fehlenden Dokuments. Die Verweise
stehen außerdem in der Pflegeliste „Verweise auf fehlende Dokumente“. Taucht die Datei wieder auf,
gilt das Dokument wieder als vorhanden.

Ohne die Anwendung Aufgaben bleibt es beim Hinweis vor dem Löschen.

## Aufgaben aus Abläufen

Läuft ein Zertifikat, eine Lizenz oder ein Zugang ab, legt das Portal von selbst eine Aufgabe
an und erledigt sie wieder, sobald der Eintrag verlängert, ersetzt oder gelöscht ist.

**Vorgabe: aus.** Nach einem Update entsteht nichts von selbst. Jede Art wird einzeln unter
Verwaltung → Aufgaben eingeschaltet; beim ersten Lauf danach entsteht eine Aufgabe für alles,
was gerade im Vorlauf liegt.

| Art | Aufgabe entsteht für | Fällig am | Zuständig |
|---|---|---|---|
| Zertifikat | Erneuerung „manuell“ im Vorlauf; ACME und ADCS erst, wenn die Erneuerung ausgeblieben ist (14 Tage vor Ablauf noch im Inventar, wie der Alarm in [zertifikate.md](zertifikate.md)); ohne Angabe zur Erneuerung nie. Nur nicht archivierte Zertifikate, deren Status Benachrichtigungen nicht ausschließt | Ablauftag | verantwortliche Person eines Servers aus „Server / System“ (in der Reihenfolge des Felds); ist keine wählbar, die Vertretung eines dieser Server (dieselbe Reihenfolge) |
| Lizenz | Lizenzen mit Ablauf | Ablauftag; mit Kündigungsfrist der Kündigungstermin | wer unter „Zuständig“ steht |
| Zugang | Zugänge mit Ablauf, nicht deaktiviert und nicht „nicht mehr gefunden“ | Ablauftag | wer unter „Besitzer“ steht |
| Firewall-Regeln | alle Regeln eines Servers, die länger als der eingestellte Abstand niemand bestätigt hat ([firewall.md](firewall.md), „Regeln bestätigen“); eine Aufgabe je Server | 30 Tage nach dem Anlegen | verantwortliche Person des Servers, sonst seine Vertretung |

- **Vorlauf und Schalter:** je Art unter Verwaltung → Aufgaben, Gruppe „Aufgaben aus
  Abläufen“ (siehe „Einstellungen“). Die Aufgabe entsteht, sobald die Fälligkeit höchstens
  so viele Tage entfernt ist. Was schon abgelaufen ist, bekommt keine Aufgabe mehr: Sonst
  entstünde beim ersten Lauf für jeden alten Eintrag eine.
- **Höchstens eine Aufgabe je Eintrag und Ablaufdatum:** Das Portal merkt sich Art, Nummer und
  Ablaufdatum (Tabelle `task_expiry`), auch über Neustarts. Erledigt oder löscht ein Mensch die
  Aufgabe, entsteht für dasselbe Ablaufdatum keine neue. Ein neues Ablaufdatum (nach einer
  Verlängerung) darf später wieder eine auslösen.
- **Firewall-Regeln:** Der Schalter ist der Abstand unter Verwaltung → Firewall-Management. Solange
  zu einem Server eine solche Aufgabe offen ist, entsteht keine zweite. Sie erledigt sich, sobald
  alle fälligen Regeln bestätigt oder gelöscht sind oder der Abstand auf 0 steht.
- **Kündigungstermin:** Die Kündigungsfrist ist ein freier Text. Das Portal rechnet nur, wenn
  er genau eine Dauer nennt (Zahl und Tag, Woche, Monat oder Jahr, etwa „3 Monate zum
  Laufzeitende“): Kündigungstermin = Ablauftag minus diese Dauer. Sonst, oder wenn der Termin
  schon vorbei ist, ist die Aufgabe am Ablauftag fällig; die Frist steht in der Beschreibung.
- **Zuweisung:** an die zuständige Person, wenn sie im Team des Eintrags wählbar ist
  (dieselbe Regel wie im Formular: Portal-Benutzer mit Zugang zur Anwendung Aufgaben, nicht
  gesperrt, im Team). „Zuständig“ und „Besitzer“ sind freier Text: Er zählt, wenn er
  genau einem Benutzer gehört (Benutzername oder Anzeigename). Sonst bleibt die Aufgabe ohne
  verantwortliche Person im Team des Eintrags. Die Tagesübersicht nennt sie der Person
  unter „Neu zugewiesen“; eine Sofortnachricht gibt es nicht.
- **Vertretung beim Zertifikat:** Erst zählen die verantwortlichen Personen aller verknüpften
  Server, dann deren Vertretungen, jeweils mit derselben Prüfung. Bekommt die Vertretung die
  Aufgabe, steht das in der Beschreibung („Zugewiesen an die Vertretung des Servers: …“) und
  im Verlauf („zugewiesen an … (Vertretung des Servers)“).
- **Einträge ohne Team** bekommen keine Aufgabe (eine Aufgabe ohne Team gibt es
  nicht); der Lauf zählt sie unter Info als „ohne Team übersprungen“.
- **Die Aufgabe:** Titel wie „Zertifikat srv-app-01.example.org läuft am 31.01.2027 ab“, in
  der Beschreibung ein `#`-Verweis auf den Eintrag und seine wichtigen Angaben. Der Eintrag
  zeigt sie damit unter „Aufgaben, die hierauf verweisen“. „Angelegt von“ ist „Portal
  (Ablauf)“; an der Aufgabe und auf ihrer Karte steht die Marke „automatisch angelegt“, in den
  Angaben die Zeile „Herkunft“.
- **Erledigt sich selbst:** Ist das Zertifikat ersetzt oder archiviert, hat der Eintrag ein
  anderes oder kein Ablaufdatum mehr, oder ist er gelöscht, setzt das Portal die noch nicht
  erledigte Aufgabe auf „Erledigt“. Der Grund steht im Verlauf („Automatisch: erledigt: Lizenz
  verlängert, neues Ablaufdatum …“). Das gilt auch, wenn die Art inzwischen abgeschaltet ist.
  Liegt das neue Ablaufdatum wieder im Vorlauf, entsteht dafür eine neue Aufgabe.
- **Wann:** Das Portal prüft stündlich und arbeitet einmal am Tag (Zeitzone des Portals), nur
  wenn die Anwendung Aufgaben und die Anwendung der Art eingeschaltet sind. Der letzte Lauf
  steht unter Info („Aufgaben aus Abläufen“): angelegt, erledigt, übersprungen, dazu
  „ausgeschaltet: Zertifikate, Lizenzen, Zugänge (Verwaltung → Aufgaben)“ für jede Art,
  deren Schalter aus ist. Scheitert er, versucht es das Portal in der nächsten Stunde erneut.

## Ticket aus einer Aufgabe

Für Aufgaben, die an ein anderes Team gehen. **„Ticket anlegen“** an der Aufgabe sieht, wer in der
Anwendung [Tickets](tickets.md) die Rolle „Benutzer“ hat (oder Admin ist).

1. Der Knopf öffnet die Anwendung Tickets **ohne Vorausfüllung**: Titel, Beschreibung und
   Mandant des Tickets trägt man dort ein. Mit geht nur die Nummer der Aufgabe als Herkunft; ein
   Hinweis oben nennt die Aufgabe.
2. Nach dem Anlegen steht das Ticket im Abschnitt **„Tickets“** der Aufgabe: Nummer mit Link nach
   Azure DevOps (neuer Tab), Zeitpunkt, wer es angelegt hat. Dazu schreibt das Portal den
   Kommentar „Ticket … angelegt von …“ (Verfasser „Portal“, nicht löschbar) und einen Eintrag im
   Verlauf.
3. Danach führt das Portal zurück zur Aufgabe. Mit JavaScript öffnet sich das Ticket wie sonst
   in einem neuen Tab.

Mehrere Tickets je Aufgabe sind möglich. Den Abschnitt „Tickets“ sieht jeder, der die Aufgabe
sieht, auch ohne Rolle in Tickets. Der Server prüft die Herkunft bei jedem Schritt: Die Aufgabe
muss es geben, und man muss sie sehen und Aufgaben öffnen dürfen, sonst 404, und es entsteht
nichts. Die Zuordnung steht in `ticket_orders.task_id`; wird die Aufgabe gelöscht, bleibt das
Ticket auf der Seite „Angelegt“ der Anwendung Tickets stehen.

## Ticket von Hand vermerken

Für ein Ticket, das **nicht über das Portal** angelegt wurde: Im Abschnitt „Tickets“ der Aufgabe
die **Ticketnummer** eintragen und „Vermerken“ wählen. Ein `#` davor ist erlaubt, alles andere
lehnt das Portal ab. Wie viele Stellen die Nummer hat, stellt ein Admin unter Verwaltung → Aufgaben
ein (Vorgabe 1 bis 9; siehe „Einstellungen“); eine Null am Anfang gilt nicht.

- Das Portal legt dabei nichts an, ändert das Ticket nicht und fragt Azure DevOps beim
  Vermerken nicht. Es prüft also nicht, ob es die Nummer dort gibt; man sieht das aber in der Liste
  (Striche statt Angaben, siehe unten).
- In der Liste steht das Ticket mit der Herkunft „von Hand vermerkt“, dem Zeitpunkt und wer es
  eingetragen hat; die Tickets aus der Aufgabe heraus stehen als „aus der Aufgabe angelegt“.
- Ist Azure DevOps angebunden, führt die Nummer zum Ticket. Das Projekt kennt das Portal bei
  einem vermerkten Ticket nicht; die Adresse geht deshalb über die Sammlung
  (`…/_workitems/edit/<Nummer>/`).
- „entfernen“ löscht nur den Vermerk. Jede Nummer steht je Aufgabe einmal, höchstens 50 je
  Aufgabe. Vermerken und Entfernen stehen im Verlauf der Aufgabe.
- Vermerken und entfernen darf, wer an der Aufgabe arbeiten darf: Rolle „Benutzer“, die
  verantwortliche Person und Mitwirkende (auch mit „Nur-Lesen“). Den Abschnitt „Tickets“ sehen
  sie deshalb immer, auch ohne Rolle in der Anwendung Tickets.
- Eine Folgeaufgabe (Wiederholung) übernimmt die Vermerke nicht.

## Tickets als Punkte der Checkliste

Ein Ticket kann ein **Punkt der Checkliste** sein, der sich mit dem Ticket abhakt. Gewählt wird das
je Ticket, an zwei Stellen:

- beim **Anlegen aus der Aufgabe**: im Formular der Anwendung Tickets, Abschnitt „An der Aufgabe“,
- beim **Vermerken von Hand**: unter dem Feld der Ticketnummer.

Ohne die Auswahl bleibt es beim Vermerk im Abschnitt „Tickets“.

- Der Punkt heißt „Ticket #<Nummer>: <Titel>“. Den Titel eines vermerkten Tickets liest das Portal
  aus Azure DevOps; ist es nicht lesbar, steht nur die Nummer.
- **Abgehakt** wird, sobald das Ticket **erledigt oder geschlossen** ist: Der Zustand hat in
  Azure DevOps die Kategorie „Resolved“ oder „Completed“. Liefert der Server keine Kategorien,
  entscheidet der Name (Closed, Done, Resolved, Geschlossen, Erledigt, Gelöst). Ein entferntes
  Ticket („Removed“) zählt nicht. Wird das Ticket wieder geöffnet, geht der Haken zurück.
- **Von Hand** lässt sich der Punkt nicht abhaken; verschieben und löschen geht wie bei jedem Punkt,
  ebenso den Text ändern (er bleibt an das Ticket gebunden). Daneben stehen der Link zum Ticket und
  sein Zustand.
- Das Portal gleicht **beim Öffnen der Aufgabe** ab und sonst **alle fünf Minuten** im
  Hintergrund, nur für nicht erledigte Aufgaben. Antwortet Azure DevOps nicht, bleibt alles, wie
  es ist. Im Verlauf steht die Änderung des Fortschritts mit „Portal“ als Urheber.
- Wird der Vermerk eines Tickets entfernt, geht sein Punkt mit. Eine Folgeaufgabe
  (Wiederholung) übernimmt solche Punkte nicht.

**Was danach geschieht**, ist eine Einstellung der Aufgabe: „Wenn ein Ticket den letzten offenen
Punkt abhakt“.

| Auswahl | Wirkung |
|---|---|
| Nichts weiter (Vorgabe) | die Checkliste ist vollständig, der Fortschritt steht bei 100 %, der Status bleibt |
| Aufgabe erledigen | Status „Erledigt“, gesetzt vom Portal; eine wiederkehrende Aufgabe bekommt ihre Folgeaufgabe |
| Aufgabe zur Prüfung (90 %) | die Aufgabe bleibt offen, der Fortschritt steht bei 90 %, ein Hinweis bittet um Prüfung; erledigen bleibt Handarbeit |

- Die Einstellung gilt **für die ganze Aufgabe**, auch bei mehreren Tickets. In beiden Formularen
  steht „wie eingestellt“ voran; nur eine ausdrückliche Auswahl ändert sie, die letzte gilt. An
  der Checkliste ändert sie, wer die Aufgabe bearbeiten darf.
- Sie greift erst, wenn **kein Punkt mehr offen** ist, und nur, wenn ein Ticket den letzten Punkt
  abhakt. Punkte von Hand zählen mit: Solange einer offen ist, geschieht nichts. Hakt jemand den
  letzten Punkt von Hand ab, erledigt das die Aufgabe nicht.
- Tickets ohne Punkt zählen nicht, auch wenn sie geschlossen sind.
- Ein Kommentar des Portals nennt das Ticket und was geschah. Eine Benachrichtigung geht dabei
  nicht hinaus.

## Angaben zu den Tickets

Ist Azure DevOps angebunden, zeigt der Abschnitt „Tickets“ zu jedem Ticket, wie die Anwendung
Tickets: **Typ**, **Status**, **Mandant** und **Zugewiesen an**, dazu den Titel unter der Nummer.
Gilt für angelegte und von Hand vermerkte Tickets.

- Das Portal liest die Angaben beim Öffnen der Aufgabe aus Azure DevOps, nur für deren Tickets,
  und speichert sie nicht. Ein Zwischenspeicher hält sie zwei Minuten.
- **Mandant** ist ein Tag des Tickets, der in der Vorschlagsliste „Mandant“ steht; die
  Anwendung Tickets setzt den Mandanten so. Andere Tags erscheinen nicht.
- „niemand“ unter „Zugewiesen an“: Das Ticket ist niemandem zugewiesen. Striche in allen
  Spalten: Azure DevOps liefert das Ticket nicht (es gibt die Nummer nicht, oder das Token der
  Anbindung sieht das Projekt nicht).
- Antwortet Azure DevOps nicht, steht ein Hinweis unter der Tabelle; die Tickets stehen
  trotzdem da. Das Portal fragt dann eine Minute lang nicht erneut, damit die Seite nicht jedes
  Mal auf das Zeitlimit wartet.
- Ohne Anbindung (oder mit einer, die nur anlegen kann) fehlen die vier Spalten.

## Meine Tickets in Azure DevOps

Auf „Meine Aufgaben“ wählt jeder oben, was die Seite zeigt: neben
„Liste | Kanban“ steht, mit angebundenem Azure DevOps, die Gruppe **„Aufgaben | Tickets |
Beides“**. Tickets sind die **offenen Tickets, die einem in Azure DevOps zugewiesen sind**. Nur
Anzeige; in Azure DevOps ändert das Portal dabei nichts. Die Tickets folgen der Darstellung der
Seite.

| Wahl | Liste | Kanban |
|---|---|---|
| Aufgaben (Vorgabe) | die eigenen Aufgaben nach Fälligkeit | die vier Statusspalten, Ziehen ändert den Status |
| Tickets | nur die Tickets, in denselben Gruppen nach Fälligkeit | je Status in Azure DevOps eine Spalte, nur lesend |
| Beides | eine Liste: je Gruppe Aufgaben und Tickets gemischt, mit der Spalte „Art“ | ein Board: die Tickets stehen in den Spalten der Aufgaben |

- **Wahl:** drei Knöpfe eines Formulars (`POST /tasks/content`), ohne JavaScript. Sie gilt je
  Benutzer und steht in der Datenbank (`task_user_options.mine_content`), nicht im Browser. Vorgabe
  ist „Aufgaben“; dann fragt das Portal Azure DevOps nicht. Die Überschrift der Seite zählt, was
  gezeigt wird. „Ich wirke mit“ steht bei „Aufgaben“ und „Beides“ darunter, bei „Tickets“ nicht.
- **Eigenes Zugriffstoken:** Gelesen wird mit dem Token, das man unter Konto, Abschnitt „Azure
  DevOps“, hinterlegt hat ([azure-devops.md](azure-devops.md)), mit der Abfrage
  `[System.AssignedTo] = @Me`. Auf das gemeinsame Token der Anbindung fällt das Portal hier nie
  zurück: `@Me` wäre dann das technische Konto. Ohne eigenes Token steht oben unter der Wahl ein
  Hinweis mit Link zum Konto, und es geht keine Anfrage raus.
- **Offen** ist ein Ticket, dessen Zustand nicht unter „Nicht in diesen Zuständen“ der
  Ticket-Übersicht steht (`TICKETBOARD_EXCLUDED_STATES`, [ticket-uebersicht.md](ticket-uebersicht.md)).
  Ausgenommene Typen und das ausgenommene Tag der Übersicht gelten hier nicht.
- **Priorität** ist das Feld, das die Ticket-Übersicht einstellt (`TICKETBOARD_FIELD_PRIORITY`).
  Gibt es das Feld in der Sammlung nicht, bleibt die Spalte leer. Ob es dieses Feld und das für
  die Fälligkeit gibt, fragt das Portal höchstens einmal je Stunde.
- **Fälligkeit** ist das Feld der Anbindung („Feld für die Fälligkeit“, `AZDO_FIELD_DUE_DATE`,
  [azure-devops.md](azure-devops.md)), dasselbe, das die Ticket-Übersicht als Termin liest. Der
  Tag gilt in der Zeitzone der Anzeige.
- **Gruppen nach Fälligkeit** wie bei den Aufgaben, mit denselben Grenzen: Überfällig, Heute,
  Diese Woche (bis Sonntag), Später, Ohne Datum. Leere Gruppen fehlen. An einem überfälligen
  Ticket steht „überfällig seit n Tagen“ mit dem Datum, an einem heute fälligen „heute fällig“.
  Ist in der Anbindung kein Feld eingestellt oder gibt es das eingestellte in der Sammlung
  nicht, stehen alle Tickets unter „Ohne Datum“, und eine Zeile oben unter der Wahl nennt den
  Grund.
- **Reihenfolge der Tickets:** nach Fälligkeit (ohne Datum zuletzt), dann nach Priorität, dann
  zuletzt geändert zuerst. Die Rangfolge der Prioritäten ergibt sich aus den Fristen der
  Ticket-Übersicht (`TICKETBOARD_DAYS_BY_PRIORITY`): kürzeste Frist zuerst. Tickets ohne
  Priorität oder mit einer, die dort nicht steht, kommen danach.
- **Marke „liegengeblieben“:** wie in der Ticket-Übersicht. Erreichen die Tage ohne Änderung die
  Frist der Priorität (`TICKETBOARD_DAYS_BY_PRIORITY`, sonst `TICKETBOARD_DAYS_DEFAULT`), steht
  am Ticket „liegengeblieben, n Tage ohne Änderung“. Die Marke ändert die Reihenfolge nicht und
  hängt nicht am Fälligkeitsfeld. Sie steht in jeder der Ansichten.
- **Tickets als Liste:** je Gruppe eine Tabelle mit Nummer und Titel (beide Link zum Ticket,
  neuer Tab), Fälligkeit, Status und Priorität.
- **Beides als Liste:** je Gruppe **eine** Tabelle mit den Spalten Art, Titel, Fällig, Status,
  Priorität, Team, Mandant und Fortschritt. „Art“ nennt mit Symbol und Wort „Aufgabe“ oder
  „Ticket“. In der Gruppe steht alles nach Datum; am selben Tag die Aufgaben vor den Tickets,
  jede Art in ihrer eigenen Reihenfolge. Der Titel einer Aufgabe führt zur Aufgabe, der eines
  Tickets nach Azure DevOps (neuer Tab). Aufgaben behalten das Formular „Status setzen“ in der
  Zeile; bei Tickets steht der Status aus Azure DevOps, und Team, Mandant und Fortschritt
  sind „—“. „Priorität“ ist bei Aufgaben „hoch“ oder „—“, bei Tickets der Wert des Felds.
- **Tickets als Kanban:** je Status eine Spalte, in der Reihenfolge, in der die Status in den
  sortierten Tickets zuerst vorkommen (ein Ticket ohne Status steht unter „Ohne Status“). Eine
  Karte nennt Titel (Link zum Ticket), Nummer, Priorität, Fälligkeit und die Marken. Das Board
  ist nur lesend: Karten lassen sich nicht verschieben.
- **Beides als Kanban:** das Board der Aufgaben mit seinen vier Spalten; in jeder Spalte stehen
  nach den Aufgaben die Tickets, die dorthin gehören. Vorgabe: Tickets mit dem Status „Neu“,
  „New“ oder „To Do“ stehen unter „Offen“, alle anderen unter „In Arbeit“. Die Zuordnung stellt
  ein Admin unter Verwaltung → Aufgaben ein (`TASKS_TICKET_STATES`, siehe „Einstellungen“); ein
  Status, der dort nicht steht, kommt nach „In Arbeit“, und in „Erledigt“ steht nie ein Ticket.
  Die Karte eines Tickets trägt Symbol und Wort „Ticket“ und den echten Status aus Azure DevOps;
  ihr Titel öffnet das Ticket im neuen Tab. Aufgaben lassen sich ziehen, Tickets nicht
  (`static/board.js` zieht nur Karten von Aufgaben). Die Zähler der Spalten zählen beide Arten.
- Auf schmalen Bildschirmen stehen die Spalten beider Boards untereinander.
- **Begrenzung:** höchstens 50 Tickets, die ersten nach der Reihenfolge oben; gibt es mehr,
  steht das klein unter der Liste bzw. dem Board. Je Abruf liest das Portal alle offenen
  Tickets in Blöcken zu je 200 (höchstens 5.000) und sortiert sie danach; ein überfälliges
  steht damit immer vorn. Alle Ansichten zeigen dieselben Tickets.
- **Zwischenspeicher:** Das Ergebnis gilt je Person drei Minuten (im Arbeitsspeicher, „Tickets:
  Stand …“ unter der Liste bzw. dem Board). Der Wechsel zwischen „Tickets“ und „Beides“ oder
  zwischen Liste und Kanban liest nicht neu; wer von „Aufgaben“ auf eine Wahl mit Tickets
  schaltet, liest sofort neu. Der Zwischenspeicher gilt nur für das Token, mit dem gelesen
  wurde: Nach dem Entfernen zeigt das Portal nichts Gemerktes, nach dem Wechsel liest es neu.
- **Fehler:** Lehnt Azure DevOps das Token ab oder antwortet es nicht, steht oben unter der Wahl
  eine Meldung (mit dem HTTP-Status, ohne die Meldung der Gegenstelle); bei „Beides“ bleiben die
  Aufgaben sichtbar. Das Portal fragt dann eine Minute lang nicht erneut.
- Ohne Anbindung an Azure DevOps (oder mit einer, die nur anlegen kann) gibt es die Gruppe
  „Aufgaben | Tickets | Beides“ nicht; die Seite zeigt die Aufgaben.

## Vorlagen

Es gibt zwei Arten von Vorlagen, jede mit eigener Liste auf der Seite „Vorlagen“
(`/tasks/templates`, Filter nach Team). Eine Vorlage gehört zu **einem Team**; ihr
Name ist je Team und Art eindeutig (Groß- und Kleinschreibung zählt nicht).

| Art | Enthält | Wirkt |
|---|---|---|
| Aufgabenvorlage | Name, Titel, Beschreibung, Priorität, Mandant, Wiederholung, „fällig in N Tagen“ (0 bis 3650, leer = kein Termin, bei „an einem Wochentag“ und „nach dem Patchday“ der nächste Termin der Regel), auf Wunsch den Verweis auf eine Checklisten-Vorlage desselben Teams | belegt „Aufgabe anlegen“ vor |
| Checklisten-Vorlage | Name und Punkte (je Zeile einer, höchstens 50, je höchstens 200 Zeichen) | Punkte kommen an eine Aufgabe |

**Aufgabe aus einer Vorlage:** Im Formular „Aufgabe anlegen“ steht oben die Auswahl „Vorlage“
mit „Übernehmen“. Das Formular wird neu belegt, auch das Team; schon Eingetragenes geht
dabei verloren. „Fällig am“ ist der Tag des Anlegens plus N Tage. Alles bleibt änderbar,
verantwortliche Person und Status kommen nicht aus der Vorlage. Verweist die Vorlage auf eine
Checklisten-Vorlage, kommen deren Punkte beim Anlegen ohne Haken dazu, solange das Team
das der Vorlage bleibt. Das Protokoll nennt die Vorlage. Die Aufgabe merkt sich die Vorlage
nicht: Spätere Änderungen an der Vorlage ändern keine Aufgabe.

**Checkliste aus einer Vorlage:** Auf der Seite der Aufgabe steht im Abschnitt „Checkliste“
„Aus Vorlage einfügen“ mit den Checklisten-Vorlagen des Teams der Aufgabe. Die Punkte
kommen ans Ende, ohne Haken; vorhandene Punkte bleiben. Hätte die Checkliste danach mehr als
50 Punkte, kommt keiner dazu.

**Aus einer Aufgabe speichern:**

- „Als Vorlage speichern“ (Aktionsleiste der Aufgabe): Titel, Beschreibung, Priorität, Mandant,
  Wiederholung und der Abstand zwischen Anlegen und Fälligkeit in Tagen (nicht bei „an einem
  Wochentag“ und „nach dem Patchday“, dort bestimmt die Regel den Termin). Hat die Aufgabe
  Punkte, entsteht zugleich eine Checklisten-Vorlage gleichen Namens, auf die die
  Aufgabenvorlage verweist. Nicht übernommen werden verantwortliche Person, Mitwirkende,
  Status, Beginn, Kommentare, Tickets und Verlauf.
- „Checkliste als Vorlage speichern“ (Abschnitt „Checkliste“): nur die Punkte, ohne Haken.
- An ein Ticket gebundene Punkte bleiben in beiden Fällen weg.

**Löschen und ändern:** Wird eine Checklisten-Vorlage gelöscht, bleiben Aufgabenvorlagen, die
auf sie verweisen, bestehen und verlieren nur den Verweis; die Übersicht nennt vorher, wie
viele das sind. Wechselt eine Checklisten-Vorlage das Team, fällt der Verweis ebenso weg.
Je Team und Art höchstens 200 Vorlagen.

**Rechte:** Sehen kann die Vorlagen, wer das Team sieht (siehe „Einschränkung nach
Team“). Anlegen, ändern, löschen, einfügen und „Als Vorlage speichern“ darf, wer im
Team Aufgaben anlegen darf: Rolle „Benutzer“ oder Leitung des Teams. Sonst 403;
eine Vorlage eines nicht sichtbaren Teams gibt es für den Benutzer nicht (404).

## Board

Oben die Auswahl des Teams (nur die, die man sieht: aus den Aufgaben und der
Vorschlagsliste, bei eingeschränkten Benutzern die eigenen) und der Umschalter „Zeilen je Person“
und „Kanban“, dazu „Zeitstrahl“, „Kalender“ und (für Admins und die Leitung) „Auslastung“.

- **Zeilen je Person:** eine Zeile je wählbarer Person des Teams, dazu jede Person, die dort
  noch Aufgaben verantwortet (eine gesperrte mit Schloss und „gesperrt“). Je Zeile die Zahl
  offener und überfälliger Aufgaben und die vier Spalten. Gibt es Aufgaben ohne verantwortliche
  Person, steht ganz oben die Zeile „Ohne Verantwortlichen“ mit Warnzeichen; sonst fehlt sie.
- **Kanban:** die vier Spalten mit den Karten aller Personen.

Jede Karte zeigt Titel, Nummer, Fälligkeit, verantwortliche Person, den Fortschritt
als Balken mit Zahl und die Mitwirkenden als Kürzel. Sie steht nur in der Zeile der verantwortlichen Person.

Die Spalte „Erledigt“ zeigt Aufgaben 14 Tage lang, danach stehen sie im Archiv.

**Karten ziehen**: Mit der Maus eine Karte in eine andere Spalte ziehen ändert den Status, in
„Zeilen je Person“ in die Zeile einer anderen Person zusätzlich die verantwortliche Person. Das
Ergebnis (was sich geändert hat, oder der Grund, warum nicht) steht über dem Board in einem Bereich,
den auch Bildschirmleser ansagen. Wird dabei eine wiederkehrende Aufgabe erledigt, lädt das Board
neu und zeigt die Folgeaufgabe. Dasselbe geht mit der Tastatur und ohne JavaScript über „Ändern“ an
der Karte; das Skript schickt genau diese Formulare (gleiche Wege, gleiches CSRF-Token), die Rechte
prüft der Server.

- „Nur-Lesen“ zieht nur Karten, für die er verantwortlich ist, und nur innerhalb seiner Zeile
  (Status). Karten, an denen er nur mitwirkt, zieht er nicht.
- In die Zeile einer Person, die im Team nicht mehr wählbar ist, und in die Zeile „Ohne
  Verantwortlichen“ lässt sich nichts ziehen.
- Wirkte die neue verantwortliche Person bisher an der Aufgabe mit, lädt das Board nach dem
  Ziehen neu (ihr Kürzel entfällt).
- Auf Touch-Geräten gibt es kein Ziehen; dort bleibt „Ändern“.

## Liste und Sammeländerung

„Liste“ im Umschalter des Boards zeigt die Aufgaben des Teams als Tabelle, nach Fälligkeit, 100 je
Seite; erledigte stehen wie im Board 14 Tage. **Filter:** Status, verantwortliche Person (auch
„ohne Verantwortlichen“), Priorität, „nur überfällige“ und Text (Titel, Beschreibung, Mandant,
`#Nummer`). Sie stehen in der Adresse und lassen sich als Lesezeichen speichern.

**Sammeländerung:** Aufgaben ankreuzen (oder „alle Treffer des Filters“), Feld und neuen Wert
wählen, „Vorschau …“, dann „Bestätigen“. Erst das schreibt. Die Vorschau nennt je Aufgabe den alten
und neuen Wert und warum eine übersprungen wird.

| Feld | Wert | Übersprungen wird |
|---|---|---|
| Verantwortlich | Name aus der Vorschlagsliste; bei gleichen Anzeigenamen der Benutzername | wessen Team die Person nicht als wählbar kennt |
| Fällig am | `TT.MM.JJJJ`, leer = ohne Fälligkeit | wiederkehrende Aufgaben ohne Datum; Aufgaben, deren Beginn danach läge |
| Priorität | normal, hoch | – |
| Status | Offen, In Arbeit, Wartet, Erledigt | – |

Es gelten dieselben Regeln wie an der einzelnen Aufgabe: Verlauf je Aufgabe, beim Erledigen
Folgeaufgabe und Aufheben von Blockaden, die bisher verantwortliche Person wirkt danach mit. Alles
wird zusammen gespeichert oder gar nicht. „Wartet“ setzt keinen Text für „Wartet auf“.

Ändern dürfen die Rolle „Benutzer“ und die Leitung des Teams; die übrigen sehen nur die Liste. Wer
durch eine Sammeländerung verantwortlich wird, bekommt **eine** Nachricht mit allen Aufgaben (höchstens
50 Zeilen, der Rest als Zahl), nicht eine je Aufgabe.

## Zeitstrahl, Kalender und Auslastung

Drei Darstellungen eines Teams über **zwölf Monate ab dem Ersten des laufenden Monats**.
Zeitstrahl und Kalender sieht, wer das Board des Teams sieht.

**Zeitstrahl** (`/tasks/timeline`): je verantwortlicher Person eine Gruppe, je nicht erledigter
Aufgabe eine Zeile; alle Monate sind gleich breit, die senkrechte Linie ist heute.

| Aufgabe hat | Darstellung |
|---|---|
| Beginn und Fälligkeit | Balken vom Beginn bis zur Fälligkeit |
| nur eine Fälligkeit | Punkt an der Fälligkeit |
| nur einen Beginn | gestrichelter Balken vom Beginn bis heute |
| Fälligkeit vor dem Zeitraum | Pfeil am linken Rand; die Aufgabe bleibt stehen, bis sie erledigt ist |
| Fälligkeit nach dem Zeitraum, Beginn darin | Balken bis zum rechten Rand |
| weder Beginn noch Fälligkeit | Liste „Ohne Beginn und ohne Fälligkeit“ unter dem Zeitstrahl |
| alles erst nach dem Zeitraum | Liste „Erst nach dem gezeigten Zeitraum“ |

Der **Beginn** ist das Feld „Beginn“ der Aufgabe, sonst der Tag, an dem sie zum ersten Mal nicht
mehr „Offen“ war (`tasks.started_at`, Tag in UTC; bleibt stehen, auch wenn die Aufgabe wieder
„Offen“ wird). Farben: Blau für offen oder in Arbeit, Gelb für „Wartet“ oder blockiert, Rot für überfällig;
Rot schlägt Gelb. Die Bedeutung steht immer auch als Text in der Zeile.

**Kalender** (`/tasks/calendar`): zwölf Monatsblätter. Je Tag die Zahl der fälligen Aufgaben,
getrennt nach offen, überfällig und erledigt (erledigte 14 Tage lang, danach im Archiv), dazu
gestrichelt die vorausberechneten Termine wiederkehrender Aufgaben: Die Folgeaufgabe entsteht
erst beim Erledigen, der Takt hängt an der jetzigen Fälligkeit. Ein Klick auf einen Tag oder
einen Monatsnamen listet die Aufgaben darunter. Über den Blättern stehen die überfälligen
Aufgaben aus früheren Monaten, darunter die Aufgaben ohne Fälligkeit.

Nicht erledigte Aufgaben mit Fälligkeit stehen auch im Kalender des Portals (`/calendar`,
Symbol in der Leiste oben), über alle sichtbaren Teams und zusammen mit Abläufen und
Wartungen: [kalender.md](kalender.md).

**Auslastung** (`/tasks/load`): nur für Admins und die Leitung des Teams (siehe „Rollen“).
Je wählbarer Person des Teams und je Person, die dort noch Aufgaben hat:

- **Heute:** offen (alle nicht erledigten), davon überfällig, fällig in den nächsten 14 Tagen,
  wartet, wirkt mit.
- **Zwölf Monate:** die nicht erledigten Aufgaben nach dem Monat der Fälligkeit, dazu „früher“
  (Fälligkeit vor dem Zeitraum, rot umrandet), „später“, „ohne Datum“ und die Summe. In
  Klammern die Aufgaben, an denen die Person mitwirkt. Je mehr eigene Aufgaben, desto dunkler
  die Zelle (Stufen bei 1, 3, 5, 7 und 9).

Gezählt wird die **Zahl der Aufgaben**, kein Aufwand; eine Grenze, ab der jemand als überlastet
gilt, gibt es nicht.

## Benachrichtigungen

Beides geht an das **Standardziel** der Person unter Mein Konto → Benachrichtigungen (E-Mail,
Teams-Workflow oder Webhook, dieselben persönlichen Ziele wie für Abonnements). Die persönlichen
Ziele gehören zur Anwendung Monitoring; ist sie abgeschaltet, geht nichts raus.

**Tagesübersicht:** an Werktagen (Montag bis Freitag) ab der Uhrzeit unter Verwaltung → Aufgaben (`TASKS_DAILY_TIME`, Vorgabe 07:00, Zeitzone des Portals) eine Nachricht
je Person mit den Abschnitten

| Abschnitt | Inhalt |
|---|---|
| Überfällig | eigene, nicht erledigte Aufgaben mit Fälligkeit vor heute |
| Heute fällig | eigene, nicht erledigte Aufgaben mit Fälligkeit heute |
| Neu zugewiesen | seit der letzten Übersicht von jemand anderem zugewiesen (nicht: selbst zugewiesen); auch eine Folgeaufgabe, deren Vorgängerin jemand anderes erledigt hat |
| Neue Kommentare | Kommentare anderer seit der letzten Übersicht an eigenen Aufgaben, je Aufgabe Anzahl und Verfasser, ohne den Text |
| Ich wirke mit | nicht erledigte Aufgaben anderer, an denen man mitwirkt: überfällig, heute fällig oder seit der letzten Übersicht von jemand anderem eingetragen; je Zeile die verantwortliche Person |

„Eigene“ Aufgaben sind die, für die man verantwortlich ist. Hat eine Aufgabe schon Fortschritt,
steht er hinter der Zeile („…, 50 %“); bei 0 % steht nichts. Dazu ein Link zu „Meine Aufgaben“.
Ist nichts davon zu melden, geht nichts raus.

- „Seit der letzten Übersicht“ heißt seit dem letzten erfolgreichen Lauf für diese Person (auch
  einem ohne Inhalt), höchstens 7 Tage zurück; vor der ersten Übersicht seit der Uhrzeit am
  Werktag davor.
- Eingeschränkte Personen bekommen nur Aufgaben ihrer Teams gemeldet.
- Je Tag und Person höchstens eine Übersicht. Scheitert der Versand, versucht das Portal es am
  selben Tag alle 30 Minuten erneut. Läuft das Portal an einem Tag nicht, entfällt er; startet es
  nach der Uhrzeit, kommt die Übersicht noch am selben Tag.
- Der letzte Lauf steht unter Info („Tagesübersicht der Aufgaben“): gesendet, ohne Inhalt,
  gescheitert. Gründe nennen nur die Art des Fehlers, nie Adresse oder Token.

**Tickets in der Tagesübersicht**: Wer unter Mein Konto
→ Benachrichtigungen den Schalter „Tickets aus Azure DevOps in der Tagesübersicht“ setzt,
bekommt in derselben Nachricht seine [eigenen Tickets](#meine-tickets-in-azure-devops), soweit
sie einen Anlass haben. Der Schalter ist unabhängig von der Wahl „Aufgaben | Tickets | Beides“
auf „Meine Aufgaben“ und vorgegeben aus.

| Ticket | steht unter | Zeile |
|---|---|---|
| Fälligkeit vor heute | Überfällig, nach den Aufgaben | „Ticket 36: Titel, fällig seit 06.12.2026, Priorität Normal“ |
| Fälligkeit heute | Heute fällig, nach den Aufgaben | „Ticket 32: Titel, Priorität Hoch“ |
| liegengeblieben, weder überfällig noch heute fällig | Liegengebliebene Tickets (eigener Abschnitt nach „Heute fällig“) | „Ticket 33: Titel, Priorität Kritisch, liegengeblieben (4 Tage ohne Änderung)“ |
| offen, ohne Anlass | nirgends | |

- Jedes Ticket steht einmal. Ist ein überfälliges oder heute fälliges Ticket auch
  liegengeblieben, steht es bei der Fälligkeit mit dem Zusatz „liegengeblieben (n Tage ohne
  Änderung)“.
- Der Link einer Ticket-Zeile führt nach Azure DevOps, nicht ins Portal.
- Gerechnet wird wie auf „Meine Aufgaben“: dieselbe Fälligkeit (`AZDO_FIELD_DUE_DATE`),
  dieselben Fristen je Priorität für „liegengeblieben“, dieselben offenen Tickets. Ohne Feld für
  die Fälligkeit gibt es nur liegengebliebene Tickets.
- **Ein Ticket allein reicht als Anlass:** Die Übersicht geht auch raus, wenn keine Aufgabe
  etwas zu melden hat.
- **Ohne eigenes Zugriffstoken** fragt das Portal Azure DevOps nicht, und die Übersicht sagt
  dazu nichts. Mit Schalter aus geht ebenfalls keine Anfrage raus.
- **Azure DevOps nicht lesbar** (Token abgelehnt, nicht erreichbar, Zeit abgelaufen): Die
  Übersicht geht mit den Aufgaben raus und trägt in der Einleitung den Satz „Die Tickets aus
  Azure DevOps konnten nicht gelesen werden.“ Allein deswegen geht keine Nachricht raus, und das
  Portal versucht es an dem Tag nicht erneut. Im Protokoll des Servers stehen Benutzernummer
  und Art des Fehlers, nie Token oder Antwort von Azure DevOps; unter dem Lauf der Person steht
  „Tickets nicht lesbar“.
- **Wartezeit:** Das Portal liest die Tickets aller Empfänger vor dem Versand, bis zu vier
  Personen gleichzeitig, und wartet darauf insgesamt höchstens 45 Sekunden. Wer bis dahin
  fehlt, bekommt die Übersicht ohne Tickets mit dem Satz oben.
- **Begrenzung:** Berücksichtigt sind die Tickets, die auch „Meine Aufgaben“ zeigt (die ersten
  50 nach Fälligkeit aus höchstens 5.000 gelesenen). Hat jemand mehr offen, steht das in der
  Einleitung; liegengebliebene Tickets ohne Fälligkeit können dann fehlen.
- Der Schalter erscheint nur, wenn das Portal eigene Tickets lesen kann (wie die Wahl auf
  „Meine Aufgaben“). Wochenende, Uhrzeit, erneuter Versuch nach gescheitertem Versand und
  „höchstens eine Übersicht je Tag“ gelten unverändert.

**Sofortnachricht bei Zuweisung:** Weist jemand anderes einer Person eine Aufgabe zu (beim
Anlegen, beim Bearbeiten, über „Zuweisen“ an der Karte oder durch Ziehen in ihre Zeile),
bekommt sie eine kurze Nachricht mit Titel, Team, Fälligkeit, wer zugewiesen hat, und
Links zur Aufgabe und zu „Meine Aufgaben“. Nicht, wenn man sich selbst zuweist, und nicht, wenn
die Person gleich bleibt, und nicht für die Folgeaufgabe einer wiederkehrenden Aufgabe.
Weist eine Sammeländerung der Liste mehrere Aufgaben zu, ist es eine Nachricht mit allen. Die
Nachricht geht nach der Antwort raus; scheitert sie, bleibt die
Änderung gespeichert, und das Protokoll des Servers nennt nur die Art des Fehlers.

**Sofortnachricht an Mitwirkende:** Trägt jemand anderes eine Person als Mitwirkende ein (beim
Anlegen, beim Bearbeiten oder auf der Seite der Aufgabe), bekommt sie eine Nachricht mit Titel,
Team, verantwortlicher Person, Fälligkeit, wer eingetragen hat, und denselben Links.
Nicht, wenn man sich selbst einträgt, nicht für Personen, die schon mitwirkten, und nicht für
die Folgeaufgabe. Es gelten derselbe Schalter und dieselben Bedingungen wie für die Zuweisung.
Für das Entfernen und für Kommentare an Aufgaben, an denen man nur mitwirkt, gibt es keine
Nachricht, außer man ist darin erwähnt.

**Sofortnachricht bei Erwähnung:** Erwähnt jemand anderes eine Person in einem Kommentar mit „@“,
bekommt sie eine Nachricht mit Titel, Team, Fälligkeit, wer kommentiert hat, und einem Link zu den
Kommentaren, ohne den Text des Kommentars. Je Kommentar höchstens eine je Person, nie an sich
selbst und nur beim Speichern. Es gelten derselbe Schalter und dieselben Bedingungen wie für die
Zuweisung. Bekommt eine erwähnte Person nichts (kein Standardziel oder Schalter aus), sagt es die
Meldung nach dem Speichern; schon die Auswahl nennt „erhält keine Benachrichtigung“.

**Abschalten:** jeder für sich unter Mein Konto → Benachrichtigungen, Abschnitt „Aufgaben“, mit
zwei Schaltern (Tagesübersicht, Sofortnachricht), beide vorgegeben an; die Sofortnachricht gilt
für Zuweisung, Mitwirkung und Erwähnung. Ein Admin kann sie dort auch für einen Benutzer setzen. Der Abschnitt
erscheint nur, wenn man die Anwendung nutzen darf. Mit angebundenem Azure DevOps steht dort ein
dritter Schalter „Tickets aus Azure DevOps in der Tagesübersicht“, vorgegeben aus
(`task_notify_prefs.tickets`). Er zählt nicht für den Hinweis „erhält keine Benachrichtigung“. Alle
drei setzt auch die Rolle „Nur-Lesen“ für sich.

## Hinweis „erhält keine Benachrichtigung“

Personen, die nichts bekommen: ohne eingeschaltetes Standardziel unter Mein Konto →
Benachrichtigungen oder mit beiden Schaltern der Aufgaben aus. Ob das Ziel tatsächlich zustellt,
prüft das Portal nicht.

- An der verantwortlichen Person im Board (Zeile und Karte), auf der Aufgabe und im Formular,
  ebenso an jeder mitwirkenden Person auf der Aufgabe und im Formular: durchgestrichene
  Glocke mit dem Text „erhält keine Benachrichtigung“; in Auswahllisten nur der Text.
- In „Meine Aufgaben“ ein Hinweis mit Link zu Mein Konto → Benachrichtigungen, wenn man beide
  Schalter abgeschaltet hat.
- **Fehlt das eigene Standardziel, sperrt ein Pop-up jede Seite der Anwendung**. Es liegt über der abgedunkelten
  Seite und lässt sich nicht schließen: kein Kreuz, Esc und ein Klick daneben tun nichts.
  Hinaus führen „Ziel einrichten“ (Mein Konto → Benachrichtigungen, dort liegt beim Öffnen der
  Fokus) und „Zur Startseite“. Es erscheint auch auf Bestätigungs- und Fehlerseiten der
  Anwendung und für jede Rolle. Sobald ein eingeschaltetes Standardziel da ist, entfällt es.
  Ohne JavaScript steht derselbe Text mit beiden Links als Warnhinweis oben auf jeder Seite;
  sperren lässt sich die Seite dann nicht (`templates/_target_gate.html`; gemeinsamer Baustein:
  `templates/_gate.html`, `static/gate.js`).
- Die persönlichen Ziele gehören zur Anwendung Monitoring. Ist sie abgeschaltet, steht in „Meine
  Aufgaben“ und auf dem Board „Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet“,
  und die Hinweise an den Personen entfallen.

## Einschränkung nach Team

Wie in den übrigen Anwendungen: Ein eingeschränkter Benutzer sieht nur Aufgaben seiner
Teams (auch in „Meine Aufgaben“ und im Archiv), legt nur dort welche an und weist nur
Personen zu (verantwortlich oder mitwirkend), die dort wählbar sind. Checkliste, Kommentare,
Mitwirkende und Verlauf folgen ihrer Aufgabe: Wer an einer Aufgabe mitwirkt und ihr Team
nicht mehr sieht, sieht sie auch unter „Ich wirke mit“ und in der Tagesübersicht nicht mehr.
Eine Folgeaufgabe gehört zum Team ihrer Vorgängerin; die Wiederholung steht in Spalten
der Tabelle `tasks` und ändert an der Einschränkung nichts.
Eine Aufgabe ohne Team gibt es nicht; unter Verwaltung → Team fehlt erscheint die
Anwendung deshalb nicht.

## Einstellungen

| Einstellung | Wo | Vorgabe | Bedeutung |
|---|---|---|---|
| Uhrzeit der Tagesübersicht (`TASKS_DAILY_TIME`) | Verwaltung → Aufgaben, Gruppe „Tagesübersicht“ | 07:00 | HH:MM in der Zeitzone des Portals; nur im Portal, nicht in portal.env |
| Spalte je Ticket-Status (`TASKS_TICKET_STATES`) | Verwaltung → Aufgaben, Gruppe „Meine Aufgaben: Tickets aus Azure DevOps“ | `Neu=Offen`, `New=Offen`, `To Do=Offen` | je Zeile `Status=Spalte`: in welcher Spalte der Aufgaben ein offenes Ticket mit diesem Status steht, wenn „Meine Aufgaben“ als Kanban „Beides“ zeigt. Spalten: Offen, In Arbeit, Wartet; „Erledigt“ lehnt das Portal ab. Ein Status, der nicht in der Liste steht, kommt nach „In Arbeit“. Eine eigene Liste ersetzt die Vorgabe ganz. Groß- und Kleinschreibung zählen nicht; höchstens 50 Status. Nur im Portal, nicht in portal.env |
| Stellen einer vermerkten Ticketnummer (`TASKS_TICKET_MIN_DIGITS`, `TASKS_TICKET_MAX_DIGITS`) | Verwaltung → Aufgaben, Gruppe „Ticketnummer vermerken“ | 1 und 9 | Mindest- und Höchstzahl, je 1 bis 9, die Mindestzahl nicht größer als die Höchstzahl. Nur im Portal, nicht in portal.env |
| Aufgaben für ablaufende Zertifikate, Lizenzen, Zugänge anlegen (`TASKS_EXPIRY_CERTIFICATES`, `TASKS_EXPIRY_LICENSES`, `TASKS_EXPIRY_CREDENTIALS`) | Verwaltung → Aufgaben, Gruppe „Aufgaben aus Abläufen“ | aus | je Art ein Schalter; nur im Portal, nicht in portal.env |
| Vorlauf je Art (`TASKS_EXPIRY_CERTIFICATES_DAYS`, `TASKS_EXPIRY_LICENSES_DAYS`, `TASKS_EXPIRY_CREDENTIALS_DAYS`) | Verwaltung → Aufgaben, Gruppe „Aufgaben aus Abläufen“ | 30 | Tage vor der Fälligkeit, 1 bis 365; nur im Portal |

Die Gruppe „Tagesübersicht“ nennt, wohin die Nachrichten gehen, und bei abgeschaltetem
Monitoring „Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet“. Die Schalter je
Benutzer stehen unter Mein Konto
(siehe „Benachrichtigungen“).

## Rollen

| Rolle in der Anwendung | Darf |
|---|---|
| Nur-Lesen | alle Seiten ansehen; an einer Aufgabe mehr nur als verantwortliche Person oder als Mitwirkender (nächste Tabelle) |
| Benutzer | zusätzlich Aufgaben anlegen, bearbeiten und löschen, verantwortliche Person und Mitwirkende ändern, Wiederholung setzen und beenden, an jeder Aufgabe Status und Fortschritt ändern und kommentieren, Punkte der Checkliste hinzufügen, sortieren und löschen, ihren Text ändern |
| Admin | wie „Benutzer“; dazu die Uhrzeit der Tagesübersicht und die Schalter anderer Benutzer |

**Leitung eines Teams:** Wer unter Verwaltung → Benutzer bei einem
Team den Haken „Leitung“ hat ([betrieb.md](betrieb.md)), darf in diesem Team
Aufgaben anlegen, bearbeiten und zuweisen, Mitwirkende und Checkliste pflegen, Status und
Fortschritt ändern und kommentieren, auch mit der Rolle „Nur-Lesen“, und sieht dessen
Auslastung. Löschen bleibt der Rolle „Benutzer“; in anderen Teams gilt die Rolle. Der
`AccessGuard` lässt für Leitungen die Wege unter `/tasks/` durch (`web/common.py`,
`leader_post`); ob es das eigene Team ist, prüft die Anwendung (403, im Formular „Bitte
ein Team wählen, das du leitest.“). Admins gelten überall als Leitung.

Was jemand an **einer** Aufgabe darf, hängt außerdem von seinem Bezug zu ihr ab:

| Wer | Status ändern | Punkte abhaken | Kommentieren, eigene Kommentare löschen | Fortschritt setzen |
|---|---|---|---|---|
| Rolle „Benutzer“ (jede Aufgabe) | ja | ja | ja | ja |
| „Nur-Lesen“, verantwortlich | ja (auch erledigen; bei einer wiederkehrenden entsteht die Folgeaufgabe) | ja | ja | ja |
| „Nur-Lesen“, mitwirkend | nein (403) | ja | ja | ja |
| „Nur-Lesen“, unbeteiligt | nein (403) | nein (403) | nein (403) | nein (403) |

Der Fortschritt lässt sich nur ohne Checkliste von Hand setzen (siehe „Fortschritt“). Mitwirkende
ändern, verantwortliche Person ändern und bearbeiten bleibt der Rolle „Benutzer“ und der Leitung
des Teams, löschen der Rolle „Benutzer“.

Die Ausnahme für „Nur-Lesen“ steht im `AccessGuard` (`web/common.py`, `_ASSIGNEE_POSTS`) und gilt
genau für diese Wege: `POST /tasks/<n>/status`, `/tasks/<n>/progress`,
`/tasks/<n>/checklist/<p>/toggle`, `/tasks/<n>/comments` und `/tasks/<n>/comments/<k>/delete`, dazu
`/tasks/<n>/tickets` und `/tasks/<n>/tickets/<nummer>/delete` (Ticket von Hand vermerken). Den Bezug
zur Aufgabe prüft die Anwendung: Status nur für die verantwortliche Person, die übrigen Wege auch
für Mitwirkende; sonst 403.

Die Wahl „Aufgaben | Tickets | Beides“ auf „Meine Aufgaben“ setzt jede Rolle, auch
„Nur-Lesen“: Sie ist eine eigene Einstellung wie die unter Mein Konto (`POST /tasks/content`,
`web/common.py`, `_TASK_READER_POSTS`).

## Änderungsprotokoll

| Aktion | Ziel |
|---|---|
| Aufgabe anlegen, bearbeiten, löschen | Nummer und Team, beim Anlegen aus einer Vorlage mit deren Namen. Legt das Portal die Aufgabe an, steht dahinter `automatisch:` mit dem Anlass: ein Ablauf (Akteur „Portal (Ablauf)“), die fällige Prüfung oder die fehlende Datei eines Dokuments (Akteur „Dokumentation“), ein gelöschter Eintrag (Akteur ist, wer gelöscht hat) |
| Aufgabe: Status ändern | Nummer, alter und neuer Status |
| Aufgabe: verantwortliche Person ändern | Nummer und neue Person |
| Aufgaben: Sammeländerung | Feld, neuer Wert, Zahl und Nummern der geänderten Aufgaben, Zahl der übersprungenen (gekürzt auf 200 Zeichen) |
| Aufgabe: Mitwirkende hinzufügen, Mitwirkende entfernen | Nummer und Person |
| Aufgabe: Fortschritt ändern | Nummer, alter und neuer Wert (nur von Hand gesetzt; gerechnete Änderungen stehen im Verlauf der Aufgabe) |
| Aufgabe: Folgeaufgabe anlegen | Nummer der erledigten Aufgabe und der Folgeaufgabe |
| Aufgabe: Wiederholung beenden | Nummer |
| Aufgabe: Checkliste ergänzen, Checkliste sortieren, Punkt abhaken, Punkt Haken entfernen, Punkt löschen | Nummer |
| Aufgabe: Punkt ändern | Nummer, alter und neuer Text des Punkts, je auf 60 Zeichen gekürzt; nur, wenn sich der Text geändert hat |
| Aufgabe: Checkliste aus Vorlage | Nummer, Name der Vorlage und Zahl der Punkte |
| Aufgabenvorlage anlegen, ändern, löschen; Checklisten-Vorlage anlegen, ändern, löschen | Nummer, Name und Team der Vorlage, beim Speichern aus einer Aufgabe mit „aus Aufgabe #…“ |
| Aufgabe: kommentieren, Kommentar löschen | Nummer |
| Aufgabe: Ticket vermerken, Ticketvermerk entfernen | Nummer der Aufgabe und des Tickets |
| Aufgabe in Azure DevOps anlegen (Anwendung Tickets) | Ticket und Element darüber, bei einem Ticket aus einer Aufgabe mit „(aus Aufgabe #…)“ |
| Aufgaben: eigene Tickets anzeigen, Aufgaben: eigene Tickets ausblenden | Benutzername (nur, wenn die Wahl auf „Meine Aufgaben“ zwischen ohne Tickets („Aufgaben“) und mit Tickets („Tickets“, „Beides“) wechselt; das Lesen der Tickets und der Wechsel zwischen „Tickets“ und „Beides“ oder zwischen Liste und Kanban stehen nicht im Protokoll) |
| Benachrichtigung: Aufgaben einstellen (Mein Konto) | Stand der Schalter (Tagesübersicht, Zuweisung, mit angebundenem Azure DevOps auch „Tickets in der Tagesübersicht“), bei einem Admin für einen anderen „(für …)“ |

Aufgaben aus Abläufen stehen mit „Portal (Ablauf)“ als Benutzer im Protokoll: „Aufgabe
anlegen“ mit „automatisch: … läuft ab“ und „Aufgabe: Status ändern“ mit dem Grund.

Titel, Beschreibung, Punkte und Kommentare stehen nie im Protokoll; der Name einer Vorlage
steht dort.

## API

Keine. `GET /refs` gehört zur Oberfläche (Anmeldung des Portals, kein API-Token).

## Bekannte Grenzen

Die Anbindung an Azure DevOps ist mit einer nachgebauten REST-API getestet. Ob die Adresse eines von
Hand vermerkten Tickets ohne Projekt (`…/_workitems/edit/<Nummer>/`) öffnet, hängt von Version und
Konfiguration des Servers ab.

- Aufgaben aus Abläufen: Das Portal arbeitet einmal am Tag; eine Verlängerung erledigt die
  Aufgabe also spätestens am nächsten Tag. Wird eine Art abgeschaltet, ein Zugang deaktiviert
  oder der Status eines Zertifikats geändert, bleibt eine schon angelegte Aufgabe offen. Das
  Feld „Verantwortlich“ am Zertifikat bestimmt die Zuweisung nicht.
- Wiederholung nur in den angebotenen Takten: kein frei wählbarer Abstand, keine Auswahl
  mehrerer Wochentage und kein Enddatum. „Täglich“ zählt Kalendertage; die Tagesübersicht kommt trotzdem nur an
  Werktagen. „Werktags“ heißt Montag bis Freitag: Feiertage werden nicht übersprungen, auch
  keine regionalen.
- Die Folgeaufgabe entsteht nur beim Erledigen. Bleibt eine wiederkehrende Aufgabe offen,
  entsteht nichts Neues; eine Übersicht der ganzen Reihe gibt es nicht, nur die Links zur
  Vorgängerin und zur Folgeaufgabe.
- Die eigenen Tickets aus Azure DevOps auf „Meine Aufgaben“ sind nur Anzeige, auch als Board
  und auch zwischen den Aufgaben: kein Statuswechsel, kein Verschieben, kein Kommentar, keine
  Verknüpfung mit einer Aufgabe, keine Sofortnachricht (in der Tagesübersicht stehen sie nur
  mit dem eigenen Schalter dafür). Ob ein Ticket offen ist, entscheidet
  die Liste „Nicht in diesen Zuständen“ der Ticket-Übersicht, nicht die Kategorie des Zustands
  in Azure DevOps; auch die Spalten folgen dem Namen des Status (bei „Beides“ über
  `TASKS_TICKET_STATES`), nicht seiner Kategorie oder der Reihenfolge im Prozess. Bei mehr als
  5.000 offenen Tickets kann ein fälliges fehlen, wenn es nicht zu den 5.000 zuletzt
  geänderten gehört. Der Abruf läuft beim Öffnen der Seite und kann bei einer langsamen Gegenstelle
  bis zum Zeitlimit der Anbindung dauern.
- Das Pop-up ohne Standardziel prüft nur, ob ein eingeschaltetes Standardziel eingetragen ist,
  nicht, ob es zustellt. Antworten ohne Seite (Umleitungen, Dateien, die Antwort 422 auf eine
  unlesbare Nummer in der Adresse) tragen es nicht.
- `#`-Verweise gibt es auf die Arten der Tabelle oben. Punkte der Checkliste und „wartet auf“ werten Verweise nicht aus.
- Die Vorschläge suchen ohne Leerzeichen (ein Wort); die Liste steht unter dem Feld, nicht an
  der Schreibmarke.
- Nachrichten gehen nur an das Standardziel, nicht an weitere eigene Ziele. Feiertage kennt die
  Tagesübersicht nicht. Titel stehen in Nachrichten wie gespeichert: ein Verweis darin bleibt
  `#systems/12` und wird nicht zum Namen.
- Ziehen nur mit der Maus; nach dem Ziehen bleibt der Text „überfällig seit …“ an einer erledigten
  Karte stehen, bis man die Seite neu lädt.
- Die Personenlisten im Formular (verantwortlich, Mitwirkende) folgen einem geänderten
  Team erst beim Speichern.
- Aufgaben ohne verantwortliche Person kann es weiter geben: Altbestand, dessen Anleger nicht
  mehr wählbar ist, und Aufgaben eines gelöschten Benutzers. Das Portal kennzeichnet sie, weist
  sie aber nicht selbst jemandem zu.
- Fortschritt von Hand nur in Schritten von 10 %; Punkte der Checkliste zählen alle gleich
  (keine Gewichtung). Im Archiv steht kein Balken: Dort ist alles erledigt.
- Mitwirkende bekommen keine Nachricht über neue Kommentare (nur, wenn sie erwähnt sind) und
  keine, wenn sie entfernt werden.
- Die Sammeländerung ändert ein Feld auf einmal und nur Aufgaben eines Teams; Mitwirkende, Mandant
  und Wiederholung bleiben der einzelnen Aufgabe.
- Erwähnen geht nur in Kommentaren, nicht in Titel, Beschreibung oder Checkliste.
- Aufgaben nach dem Löschen: höchstens 50 Punkte je Aufgabe, der Rest steht als Zahl in der
  Beschreibung. Notizen zählen nur in den Feldern der Tabelle „Verweise in Notizen anderer
  Anwendungen“ und höchstens 50 je Art; Stände der Anwendung Git und Quittierungen im Monitoring
  bekommen keine Aufgabe. Keine Aufgabe entsteht auch beim Zusammenführen zweier Server
  (Umbenennen auf einen vorhandenen Namen: Verweise auf den aufgegebenen Server führen danach ins
  Leere) und für Hosts, die der Abruf aus Tenable entfernt.
- Kein CSV-Export.
