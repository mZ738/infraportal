# Dokumentation

Anleitungen, Betriebshandbücher und Notfallpläne je Team, als Ordnerbaum auf einer Freigabe. Neue
Dokumente schreibt man im Portal als Markdown; vorhandene Word-, PDF- und Bilddateien bleiben, wo
sie sind, und werden gezeigt und durchsucht. Jedes Dokument hat eine zuständige Person und ein Datum
„geprüft bis“; läuft es ab, bekommt die Person eine Aufgabe.

Die Anwendung liegt unter `/docs/`. Ein- und ausgeschaltet wird sie unter Verwaltung →
Anwendungen; ausgeschaltet bleiben Dateien und Daten erhalten.

## Ablage

- **Ordner der Dokumente** (`DOCS_ROOT`): ein UNC-Pfad oder absoluter Pfad, z. B.
  `\\server\doku`. Ohne eigenes Konto liest und schreibt das Portal mit dem Konto, unter dem
  es läuft.
- **Konto für die Freigabe** (`DOCS_SHARE_USER`, `DOCS_SHARE_PASSWORD`): Ist eins
  eingetragen, greift das Portal auf UNC-Pfade über SMB mit diesem Konto zu, unter Windows wie
  im Container; das gilt für den Ordner der Dokumente und den des Notfall-Exports. Das Konto
  braucht dort Lese- und Schreibrechte. Signieren ist Pflicht, wie bei der Anwendung Software.
  Programme, die einen Pfad brauchen (Tesseract, Word-Ansicht, Text aus PDF), bekommen eine
  temporäre Kopie, die danach gelöscht wird.
- **Der oberste Ordner ist das Team.** Er bestimmt, wer die Dokumente darunter sieht.
  Ein Team legt man auf der Freigabe an, nicht im Portal.
- **`_Versionen`**: Je Team legt das Portal einen Ordner `_Versionen` an, der den Baum
  spiegelt. Jedes Speichern im Portal legt dort den Stand als
  `v<Nummer>_<Zeitpunkt>_<Benutzer>.md` ab.
- **`_Vorlagen`**: Markdown-Dateien in diesem Ordner eines Teams stehen beim Anlegen
  zur Wahl. `{{Titel}}`, `{{Datum}}` und `{{Benutzer}}` werden ersetzt.
- **Änderungen auf der Freigabe** (Explorer, Word) erkennt das Portal beim nächsten Öffnen
  einer Seite, je Team höchstens alle 30 Sekunden. Umbenennen, Verschieben und Löschen
  geschehen auf der Freigabe; wird eine Datei verschoben und bleibt ihr Inhalt gleich, behält
  das Dokument seine Nummer.

Dokumente sind Markdown-, Word- und PDF-Dateien. Bilder und andere Dateien werden gezeigt
oder heruntergeladen, haben aber keine Nummer, keinen Status und keine Prüfung.

**Word als Seite:** Eine `.docx`-Datei zeigt das Portal als Seite, nur lesend: Überschriften,
Absätze, Fett und Kursiv, Listen, Tabellen, Links und eingebettete Bilder (PNG, JPEG, GIF,
WebP). Schrift, Farben, Seitenränder, Kopf- und Fußzeilen fehlen; bearbeitet wird in Word.
Zeigen kann das Portal Dateien bis 25 MiB; das alte Format `.doc` nur zum Herunterladen.

**Dateien hochladen:** Auf der Seite eines Ordners nimmt „Dateien hochladen“ bis zu 20 Dateien
jeder Art an, je höchstens 20 MiB. Word, PDF und Markdown werden sofort Dokumente mit Nummer;
zuständig ist, wer hochlädt. Eine vorhandene Datei wird nie ersetzt: Ein zweites `Plan.docx`
heißt `Plan (2).docx`. Zeichen, die in Dateinamen nicht gehen, werden zu `-`. Ändern,
Umbenennen und Löschen geschehen weiter auf der Freigabe. Jede hochgeladene Datei steht im
Änderungsprotokoll.

## Seiten

| Seite | Adresse | Inhalt |
|---|---|---|
| Übersicht | `/docs/` | Teams, Suchfeld, zuletzt geändert, beobachtete Dokumente, Zahlen der Pflegeliste (auch: für Maschinen schlecht lesbar) |
| Ordner | `/docs/view/<Pfad>` | Inhalt des Ordners, Dokument und Ordner anlegen, Notfall-Export, Einstellungen des Ordners |
| Dokument | `/docs/view/<Pfad>` | Kopf mit Titel, Marken und Knöpfen; darunter Reiter: Dokument, Angaben und Prüfung, Verweise, Rückmeldung (siehe „Aufbau der Seiten“) |
| PDF im Rahmen | `/docs/pdf/<Pfad>` | das PDF zum Anzeigen im Reiter „Dokument“ (siehe „PDF anzeigen“) |
| Nummer | `/docs/<Nummer>` | leitet auf den heutigen Pfad des Dokuments |
| Bearbeiten | `/docs/edit/<Pfad>` | Text ändern, Vorschau, Anmerkung zur Änderung |
| Verlauf | `/docs/history/<Pfad>` | Versionen mit Vergleich; einen früheren Stand zurückholen |
| Suche | `/docs/search` | Suche im Text mit Filtern |
| Schlagwörter und Archiv | `/docs/list` | Dokumente zu einem Schlagwort; archivierte Dokumente |
| Pflegeliste | `/docs/care` | Reiter mit Zähler: Zuordnen, Prüfung, Anträge, Fehler, Dateien und Verweise, Doku-Lücken, Notfall-Export, Maschinenlesbar |
| Änderungsantrag | `/docs/change/<Nummer>` | Vergleich mit dem heutigen Stand, annehmen, ablehnen, zurückziehen |
| Notfall-Export | `/docs/export/<Ordner>` | ZIP des Ordners zum Herunterladen |
| Produkte | `/docs/produkte` | eine Seite je Produkt der Server, siehe „Produkte“ |

Links steht der Ordnerbaum des geöffneten Teams. Ordner mit Inhalt klappen über das Dreieck auf und
zu; offen ist zu Beginn nur der Weg zur gezeigten Seite. Der Name eines Ordners führt zu seiner
Seite.

## Produkte

Unter „Produkte“ wählt man ein Produkt; die Liste kommt **nur aus den Produkten der Server** (Feld
„Produkte“ am Server). Je Team, in dem ein Server das Produkt hat, gibt es eine Seite
`<Team>/Produkte/<Produkt>.md`, ein gewöhnliches Markdown-Dokument im Ordnerbaum. Das Team des
Servers muss so heißen wie der oberste Ordner der Ablage (Groß-/Kleinschreibung egal); Server
anderer Teams zählen nicht.

- Gibt es die Seite, zeigt „Produkte“ sie direkt an, mit „Seite öffnen“ und „Bearbeiten“.
- Fehlt sie, legt „Seite anlegen“ sie an (Rolle „Benutzer“, wie jedes Dokument), samt Ordner
  `Produkte`, mit den Abschnitten „Fehler“, „Behebung“ und „Hinweise“. Danach gilt, was für jedes
  neue Dokument gilt: Entwurf, zuständig ist, wer angelegt hat.
- Gefunden wird die Seite wie jedes Dokument über die Suche der Dokumentation und die Suche des
  Portals.
- Ein Produktname mit einem Zeichen, das in Dateinamen nicht geht (etwa `/`), bekommt keine
  Seite über „Produkte“; dann über „Dokument anlegen“ unter einem anderen Namen.

## Schreiben

Markdown: `# Überschrift`, `- Liste`, `1. Schritt`, `**fett**`, `` `Code` ``, Tabellen,
Links auf Dateien im selben Ordner und Bilder in der üblichen Schreibweise (Text in eckigen,
Dateiname in runden Klammern; vor einem Bild ein Ausrufezeichen). Die Beispiele stehen unter
dem Textfeld. HTML im Dokument bleibt Text.

Gelesen wird nach CommonMark (Bibliothek markdown-it-py), dazu Tabellen, Durchgestrichenes
(`~~alt~~`) und Kästchen (`- [ ]`, `- [x]`). Damit stimmt auch Markdown aus anderen Werkzeugen:
`_kursiv_`, Absätze und Codeblöcke in einem Listenpunkt (eingerückt), Links mit Titel, Tabellen
mit Ausrichtung (`:--`, `:-:`, `--:`). Ein Dateiname mit Leerzeichen steht im Link in spitzen
Klammern: `[Plan](<Mein Plan.md>)`. Ein Link auf etwas, das es im Ordnerbaum nicht gibt, bleibt
als Text stehen; nach außen führen nur Adressen mit `http://`, `https://` und `mailto:`.

**Formatiert schreiben:** Über dem Text stehen zwei Knöpfe, „Formatiert“ und
„Quelltext“. „Formatiert“ ist die Vorgabe: Man schreibt wie in einer Textverarbeitung und
sieht Überschriften, Listen, Tabellen und Hinweisboxen so, wie das Dokument sie zeigt.

- **Eingabe** beginnt einen neuen Absatz, **Umschalt+Eingabe** eine neue Zeile im selben
  Absatz. In einer Liste beginnt Eingabe den nächsten Punkt, Tab rückt ihn ein, Umschalt+Tab
  aus. In einer Tabelle springt Tab in die nächste Zelle.
- **Knöpfe der Leiste** wirken auf die Markierung. Steht die Schreibmarke in einer Tabelle,
  kommen „+ Zeile“, „− Zeile“, „+ Spalte“, „− Spalte“ und „Tabelle löschen“ dazu.
- **Beim Tippen:** `# `, `## `, `- `, `1. `, `> ` und `[ ] ` am Zeilenanfang wirken sofort.
- **Gespeichert wird Markdown.** Was man nicht ändert, bleibt Zeichen für Zeichen stehen:
  Der Editor schreibt nur die Blöcke neu, die sich geändert haben (einen Absatz, eine Liste,
  eine Tabelle). Ein geänderter Block bekommt die einheitliche Schreibweise des Editors, zum
  Beispiel `-` als Listenzeichen und Tabellen ohne aufgefüllte Spalten.
- **„Quelltext“** zeigt das Markdown im Textfeld. Das Portal merkt sich die Wahl im Browser.
- **Verweise mit `#`:** `#` öffnet in beiden Ansichten die Auswahl, worauf verwiesen wird; nach der
  Art sucht die Eingabe in den Einträgen. Pfeiltasten wählen, Eingabe oder Tab übernimmt, Escape
  schließt. In Code kommt keine Auswahl. Bilder über `#Bilder/` gibt es nur unter „Quelltext“.
- Ohne JavaScript bleibt das Textfeld; die Knöpfe erscheinen dann nicht.

Die Rechtschreibprüfung ist die des Browsers. Der Editor lädt nichts aus dem Internet; seine
Module liegen im Portal und stehen in der Softwareliste des Betriebshandbuchs.

**Werkzeugleiste:** Über dem Textfeld stehen Knöpfe wie in einer Textverarbeitung: Text
markieren und „Fett“, „Kursiv“, „Gestrichen“, „Überschrift 1“ bis „3“, „Liste“, „1. 2. 3.“,
„Kästchen“, „Link“ oder „Code“ wählen; „Tabelle“ und „Hinweisbox“ fügen ein Muster ein.
Derselbe Knopf nimmt die Auszeichnung wieder weg. Tasten: Strg+B fett, Strg+I kursiv, Strg+K
Link. Unter „Quelltext“ zeigt das Textfeld Markdown; wie es aussieht, zeigt die Vorschau. Schriftgröße
und Unterstreichen gibt es in Markdown nicht: Für Größe stehen die Überschriften. Die Leiste
braucht JavaScript; ohne bleibt sie verborgen.

**Hinweisboxen:** Ein Zitat, dessen erste Zeile eine Marke trägt, wird als Kasten gezeigt:

```markdown
> [!WARNUNG]
> Erst die USV prüfen, dann den Speicher einschalten.
```

Marken: `[!HINWEIS]`, `[!TIPP]`, `[!WICHTIG]`, `[!WARNUNG]`, `[!ACHTUNG]` (auch `NOTE`, `TIP`,
`IMPORTANT`, `WARNING`, `CAUTION`). Hinter der Marke kann eine eigene Überschrift stehen.

**Bilder einfügen:** Ein Bild steht an jeder Stelle im Text, wo seine Schreibweise steht
(Ausrufezeichen, Beschreibung in eckigen, Pfad in runden Klammern). Der Pfad zählt vom Ordner
des Dokuments aus, etwa `Bilder/Plan.png` oder `../Strom/Zaehler.png`. Das
Portal hilft auf drei Wegen, jeweils an der Schreibmarke:

- **Hochladen:** Der Knopf „Bild“ in der Werkzeugleiste öffnet die Ablage. Dort steht der
  Ordner für neue Bilder, vorgegeben ist der Unterordner `Bilder` neben dem Dokument; das
  Portal legt ihn beim ersten Bild an. Jeder andere Ordner desselben Teams ist wählbar.
- **Strg+V und Ziehen:** Ein Bild aus der Zwischenablage (etwa ein Bildschirmfoto) oder eine
  in den Text gezogene Bilddatei wird ebenso hochgeladen, in den Ordner, der in der Ablage
  gewählt ist. Ein Bild ohne eigenen Namen heißt `Bild <Datum> <Uhrzeit>`.
  Liegt neben dem Bild auch Text in der Zwischenablage (Word, Excel), wird der Text eingefügt.
- **`#Bilder/`:** Nach `#Bilder/` und einem Teil des Pfads schlägt das Textfeld die Bilder des
  Teams vor, die im Ordner des Dokuments zuerst. Die Wahl setzt das Markdown ein. Nur unter
  „Quelltext“; die beiden anderen Wege gehen in beiden Ansichten.

Erlaubt sind PNG, JPEG, GIF und WebP bis 10 MiB; geprüft wird der Inhalt, nicht nur die
Endung. Ein vorhandenes Bild wird nie überschrieben: Ein zweites `Plan.png` heißt
`Plan (2).png`. Hochladen dürfen alle, die im Team schreiben dürfen, auch in Ordnern
mit Änderungsanträgen; dort kommt der Verweis im Text erst mit der Freigabe ins Dokument.
Jedes hochgeladene Bild steht im Änderungsprotokoll. Ohne JavaScript schreibt man den Verweis
von Hand.

**Zeichnungen:** Der Knopf „Zeichnung“ öffnet das Zeichenprogramm draw.io in einem Fenster über dem
Editor, für Netzpläne, Abläufe und Aufbauten. Es gehört zum Portal und lädt nichts aus dem Internet.

- „Speichern und schließen“ legt die Zeichnung als `<Name>.drawio.png` im Unterordner `Bilder` ab und
  setzt sie ins Dokument. Es ist ein gewöhnliches Bild, in dem die bearbeitbare Fassung steckt; das
  Programm draw.io öffnet die Datei ebenfalls.
- **Ändern:** im formatierten Text doppelt auf die Zeichnung klicken; unter „Quelltext“ die
  Schreibmarke in den Verweis setzen und „Zeichnung“ wählen. Der neue Stand gilt sofort überall, wo
  die Zeichnung steht, auch wenn das Dokument selbst nicht gespeichert wird.
- **Symbole:** Links stehen Allgemein, Ablaufdiagramm, Netzwerk, Rack, SAP, Active Directory und Citrix
  bereit. Weitere Bibliotheken wie Azure blendet „Mehr Shapes“ ein, bis das Fenster geschlossen wird;
  die Suche oben links findet auch Symbole aus nicht eingeblendeten.
- Jeder Stand liegt unter `_Versionen`. Hat jemand die Zeichnung inzwischen geändert, wird nichts
  überschrieben; das Fenster bleibt offen.
- In Ordnern mit Änderungsanträgen bekommt eine geänderte Zeichnung eine eigene Datei. Das Dokument
  zeigt sie erst mit der Freigabe.

Das Zeichenprogramm läuft in einem abgeschotteten Rahmen ohne Zugriff auf die Anmeldung und die
Seiten des Portals. Fehlen seine Dateien, fehlt der Knopf.

**Vorschau:** zeigt den Text unter dem Formular, ohne zu speichern.

**Verweise mit `#`:** `#docs/12` verweist auf ein Dokument, `#tasks/7` auf eine Aufgabe,
ebenso auf Server, Zertifikate, Lizenzen und Firewallregeln (Vorschläge beim Tippen von `#`).
Am Ziel steht „Dokumente, die hierauf verweisen“.

**Gleichzeitiges Bearbeiten:** Hat sich die Datei geändert, seit das Formular geöffnet wurde,
speichert das Portal nicht und zeigt den Hinweis; der eigene Text bleibt im Formular.


### Dateien im Git

`#git/files/12` verweist auf eine Datei der Anwendung Git, etwa ein Skript. Die Auswahl nach `#`
bietet „Git-Datei“ an und sucht nach Pfad und Repository.

- **Wer sie sieht:** Den Namen und den Link sieht nur, wer die Anwendung Git öffnen darf und das
  Sachgebiet des Repositorys sieht. Alle anderen sehen `#git/files/12` als Text.
- **Wer verlinken darf:** Neu auf eine Datei verweist nur, wer sie öffnen darf; sonst speichert das
  Portal nicht, und der Text bleibt im Formular. Verweise, die schon im Dokument stehen, stören beim
  Bearbeiten nicht. Eine Datei, die direkt auf der Freigabe geändert wird, prüft das Portal nicht.
- **Wenn sich die Datei auf `main` ändert:** Ein geprüftes Dokument gilt wieder als ungeprüft, und
  die zuständige Person bekommt eine Aufgabe, fällig in 14 Tagen. Oben im Dokument steht, welche
  Dateien sich geändert haben. „Als geprüft bestätigen“ erledigt die Aufgabe. Solange sie offen
  ist, entsteht keine zweite. Wer sie ohne Bestätigung schließt, bekommt bei der nächsten Änderung
  eine neue.
- **Was als Änderung zählt:** jeder andere Inhalt, auch nur Leerzeichen oder Zeilenenden, und das
  Löschen der Datei oder ihres Repositorys. Umbenennen ohne Änderung zählt nicht, Stände auf anderen
  Branches zählen erst nach dem Merge.
- **Sonderfälle:** „in Arbeit“ bleibt stehen, die Aufgabe entsteht trotzdem. Ohne zuständige Person
  entsteht sie, sobald eine eingetragen ist. Archivierte Dokumente ruhen, bis sie wieder aus dem
  Archiv kommen. Ohne die Anwendung Aufgaben ändert sich nur der Status.
- **Gelöschte Dateien** stehen in der Pflegeliste unter „Verweise ins Leere“.

Das gilt nur für Verweise mit `#`. Eine eingefügte Adresse (`https://…/git/r/…`) ist ein gewöhnlicher
Link und löst nichts aus.

## Prüfung

Jedes Dokument hat einen Status („in Arbeit“, „ungeprüft“, „geprüft“), eine zuständige
Person und ein Datum „geprüft bis“.

- „Geprüft“ entsteht durch „Als geprüft bestätigen“ oder durch einen angenommenen
  Änderungsantrag. Ändert sich der Inhalt danach, gilt das Dokument wieder als ungeprüft.
- Vorgeschlagen wird ein Datum in 12 Monaten; der Abstand ist je Ordner einstellbar
  (1 bis 60 Monate) und gilt für die Ordner darunter.
- 14 Tage vor dem Datum legt das Portal für die zuständige Person die Aufgabe „Dokument
  prüfen: …“ an, fällig am Datum ([aufgaben.md](aufgaben.md)). Die Bestätigung erledigt sie.
  Ist die zuständige Person im Team des Dokuments nicht wählbar (gesperrt, nie
  angemeldet, kein Zugang zur Anwendung Aufgaben, anderes Team), bleibt die Aufgabe ohne
  verantwortliche Person im Team; ihr Verlauf nennt den Grund.
  Ohne die Anwendung Aufgaben entsteht keine Aufgabe; die Pflegeliste zeigt die Fristen.
- Wer ein Dokument im Portal anlegt, ist zuständig. Vorhandene Dateien ohne Person und Datum
  stehen in der Pflegeliste unter „Noch zuzuordnen“ und lassen sich dort in einem Zug
  zuordnen.

## Änderungsanträge

Ist für einen Ordner „Änderungen gibt die Leitung frei“ eingestellt, speichert „Bearbeiten“
den Text als Antrag; das Dokument bleibt, wie es ist. Die Leitung des Teams (und
Admins) sieht den Vergleich und nimmt an oder lehnt mit Begründung ab. Annehmen schreibt den
Text als Version der Person, die ihn vorgeschlagen hat, und gilt als Prüfung. Wer den Antrag
gestellt hat, kann ihn zurückziehen. Die Leitung selbst speichert direkt.

Angenommen wird nur auf den Stand, den die Seite gezeigt hat. Wurde das Dokument seitdem geändert,
bleibt der Antrag offen, und die Seite zeigt den Vergleich mit dem neuen Stand.

## Rückmeldung und Beobachten

- **Fehler melden** und **„War das hilfreich?“**: für alle, die das Dokument lesen dürfen,
  auch mit der Rolle „Nur-Lesen“. Meldungen stehen am Dokument und in der Pflegeliste.
- **Beobachten:** Beobachtete Dokumente stehen auf der Übersicht; geänderte sind markiert,
  bis man sie öffnet.
- **Nachrichten** gehen über das Standardziel der Person ([benachrichtigungen.md](benachrichtigungen.md)):
  an Beobachter nach dem Speichern im Portal, an die zuständige Person bei einer
  Fehlermeldung, an die Leitung bei einem neuen Antrag, an den Antragsteller bei der
  Entscheidung. Änderungen direkt auf der Freigabe lösen keine Nachricht aus.

## Suche

Alle Suchwörter müssen vorkommen: im Text, im Namen, im Pfad oder in den Schlagwörtern. Groß
und Klein spielt keine Rolle. Filter: Team, Status, Art, Schlagwort, zuständige Person,
Archiv. Durchsucht wird der Text von Markdown, Word (`.docx`) und PDF. Die Seiten eines
gescannten PDF liest die Texterkennung im stündlichen Lauf (siehe „Gescannte PDF“). Ein PDF
mit Kennwort, das alte Word-Format (`.doc`) und ein gescanntes PDF, das nicht erkannt wurde
(keine Texterkennung eingerichtet, Sonderform, noch nicht gelesen), findet die Suche nur
über Name und Schlagwort; die Pflegeliste nennt solche Dateien im Reiter „Maschinenlesbar“
mit der Stufe „nicht lesbar“. Neuer Text ist spätestens nach dem stündlichen Lauf auffindbar, bei
kleinen Dateien sofort.

Dokumente stehen auch in der Suche des Portals ([suche.md](suche.md)), dort nach Titel, Pfad,
Schlagwort und Nummer.

## Aufbau der Seiten

Pflegeliste und Dokumentseite haben Reiter aus dem gemeinsamen Baustein. Ohne JavaScript stehen alle
Bereiche untereinander, und die Reiter sind Sprungmarken.

**Dokument** (Markdown, Word und PDF gleich): Im Kopf stehen Titel, Marken und die Knöpfe
(Bearbeiten, Verlauf, Herunterladen). Die Marken sagen den Stand der Prüfung, „Prüfung
überfällig“ und die Stufe „Für Maschinen“; sie stehen nur dort. Darunter die Reiter:

| Reiter | Adresse | Inhalt |
|---|---|---|
| Dokument | `#dokument` | der Inhalt, bei Markdown daneben das Inhaltsverzeichnis |
| Angaben und Prüfung | `#angaben` | zuständige Person, „geprüft bis“, was für Maschinen zu tun ist, „Prüfen oder ändern“; Nummer, Ort, Größe, Versionen, Schlagwörter, Archivieren |
| Verweise (Zahl) | `#verweise` | Verweise im Dokument; Aufgaben, Dokumente und weitere Einträge, die hierauf verweisen |
| Rückmeldung (offene Meldungen) | `#rueckmeldung` | „War das hilfreich?“, Fehler melden, gemeldete Fehler, Beobachten |

Vorn steht „Dokument“; nach dem Speichern eines Formulars ist dessen Reiter offen. Ein Bild
oder eine andere Datei, die kein Dokument ist, hat keine Reiter.

**Pflegeliste:** Kopf und Wahl des Teams stehen oben und gelten für alle Reiter. Vorn
steht der erste Reiter mit Einträgen; einen leeren erkennt man am Zähler 0.

| Reiter | Adresse | Inhalt | Weitere Sprungmarken darin |
|---|---|---|---|
| Zuordnen | `#zuzuordnen` | ohne zuständige Person oder ohne „geprüft bis“ | – |
| Prüfung | `#pruefung` | überfällig, darunter fällig in den nächsten 30 Tagen | `#ueberfaellig`, `#bald` |
| Anträge | `#antraege` | offene Änderungsanträge | – |
| Fehler | `#meldungen` | gemeldete Fehler | – |
| Dateien und Verweise | `#dateien` | Datei fehlt; Verweise ins Leere | `#fehlend`, `#verweise` |
| Doku-Lücken | `#luecken` | Server und Produkte ohne Dokument, siehe „Doku-Lücken“. Nur, wer auch „Server / Systeme“ oder das Firewall-Management öffnen darf | `#server-ohne-dokument`, `#produkte-ohne-dokument` |
| Notfall-Export | `#export` | Stand je Team; der Zähler nennt, was fehlt oder zu alt ist. Nur mit eingerichtetem Export | – |
| Maschinenlesbar | `#maschinenlesbar` | Stufe „nicht lesbar“ oder „mit Hinweisen“, mit Gründen | – |

Kein Dokument steht aus demselben Grund in zwei Reitern: Wem die zuständige Person fehlt,
steht unter „Zuordnen“, eine überfällige Prüfung unter „Prüfung“, ein Verweis ins Leere unter
„Dateien und Verweise“. Die Prüfung „Maschinenlesbar“ zählt nichts davon. Die Übersicht führt
mit jeder ihrer Zahlen in den passenden Reiter.

## Doku-Lücken

Der Reiter „Doku-Lücken“ der Pflegeliste nennt, wozu es kein Dokument gibt:

- **Server ohne Dokument:** Kein Dokument verweist mit `#systems/<Nummer>` oder
  `#firewall/servers/<Nummer>` auf ihn. Client-Netze zählen nicht.
- **Produkte ohne Dokument:** Produkte der Server, für die es keine Seite
  `<Team>/Produkte/<Produkt>.md` gibt, auf deren gleichnamiges Software-Produkt kein Dokument
  verweist (`#software/products/<Nummer>`) und auf keinen deren Server.

Es zählen die Verweise aus Markdown-Dokumenten aller Teams, auch wenn man sie selbst nicht sieht;
archivierte und fehlende Dokumente zählen nicht. Gezeigt werden nur Server der eigenen Teams.
Filtern lässt sich nach Team (Wahl oben auf der Seite), Umgebung und Produkt.

„Dokument anlegen“ (Rolle „Benutzer“) öffnet bei einem Server das Formular mit Name und Ordner; das neue
Dokument enthält gleich den Verweis auf den Server und schließt die Lücke. Bei einem Produkt
führt der Knopf auf dessen Seite unter „Produkte“ mit „Seite anlegen“. Er fehlt, wenn es zum Team
der Server keinen Ordner gibt, den man sieht.

Der Reiter ist nur eine Anzeige: keine Aufgabe, keine Nachricht. Nach denselben Regeln prüft der
[Reifegrad](reifegrad.md) der Server „Dokumentation vorhanden“; dort genügt ein Dokument zum Server
oder zu einem seiner Produkte.

## PDF anzeigen

Ein PDF zeigt der Reiter „Dokument“ im Betrachter des Browsers, in einem Rahmen so hoch wie
das Fenster. Der Umschalter „PDF | Text“ darüber wählt die zweite Ansicht
(`?ansicht=text`): der herausgelesene Text, also das, was die Suche findet und was die
Prüfung „Für Maschinen“ bewertet. Lässt sich kein Text gewinnen, steht dort der Grund.
„PDF in neuem Tab öffnen“ zeigt die Datei allein.

- **Schmal (bis 720 px)** steht in der Ansicht „PDF“ statt des Rahmens der herausgelesene Text
  (höchstens 20.000 Zeichen, der Rest unter „Text“); das PDF selbst öffnet der Knopf. Gemessen
  mit Edge bei 390 px: Der Betrachter schneidet die Seite ab und ist kaum bedienbar; und nicht
  jeder Browser auf dem Handy bettet ein PDF ein.
- **Auslieferung:** `/docs/pdf/<Pfad>` liefert nur, was auf `.pdf` endet und mit `%PDF-`
  beginnt, immer als `application/pdf` und `inline`, mit den Rechten des Herunterladens
  (Anmeldung, Team). „Herunterladen“ (`/docs/raw/…`) bleibt ein Download.
- **Sicherheit:** Was dafür gelockert ist und warum, steht in
  [sicherheit.md](sicherheit.md) unter „Antwortköpfe“.
- Bleibt der Rahmen leer, bettet der Browser kein PDF ein; ein Satz unter dem Rahmen nennt
  dann die beiden Auswege.

## Für Maschinen lesbar

Später soll ein Programm (etwa ein Chatbot) aus den Dokumenten arbeiten können. Das Portal
prüft deshalb jedes Dokument mit festen Regeln und zeigt eine Stufe: **gut**, **mit
Hinweisen** oder **nicht lesbar**, je mit einem Zeichen und, wo etwas auffällt, mit Sätzen,
die sagen, was zu tun ist. Es wertet kein Sprachmodell aus, und das Portal stellt die
Dokumente damit noch keinem Programm bereit.

- **Am Dokument** steht die Stufe als Marke im Kopf („Für Maschinen: mit Hinweisen“). Gibt
  es Gründe, führt die Marke zu ihnen in den Reiter „Angaben und Prüfung“.
- **In der Pflegeliste** nennt der Reiter „Maschinenlesbar“ alle Dokumente mit Hinweisen oder
  ohne lesbaren Text, „nicht lesbar“ zuerst. Die Übersicht zählt sie („3 von 40 für Maschinen
  schlecht lesbar“). Archivierte Dokumente zählen nicht.
- **Geprüft wird** beim Lesen des Textes für die Suche: nach dem Speichern oder Hochladen bei
  kleinen Dateien sofort, sonst im stündlichen Lauf. Das Ergebnis zum Inhalt wird je Stand der
  Datei gespeichert. Bis dahin steht am Dokument „noch nicht geprüft“. Der Titel wird beim Anzeigen
  gelesen: Ein umbenanntes Dokument verliert den Hinweis sofort.
- **Bewertet wird nur, was keine andere Stelle zeigt:** Text, Gliederung, Bilder, Titel.
  Schlagwörter, zuständige Person, „geprüft bis“ und Verweise ins Leere stehen am Dokument
  und in ihren Reitern der Pflegeliste; die Stufe hängt nicht an ihnen. Sie ist damit für jeden Benutzer dieselbe.

| Regel | Stufe | Schwelle | Markdown | Word (`.docx`) | PDF |
|---|---|---|---|---|---|
| Kein Text zu gewinnen (defekt, Kennwort, gescannt und nicht erkannt, größer als 50 MiB) | nicht lesbar | Vermerk beim Lesen | ja | ja | ja |
| Format ohne Textauszug (altes Word-Format `.doc`) | nicht lesbar | – | – | nur `.doc` | – |
| Dokument ohne Text | nicht lesbar | 0 Zeichen | ja | ja | – (zählt als gescannt) |
| Kaum Text je Seite | Hinweis | unter 40 Zeichen je Seite | nein | nein | ja, wenn keine Seite gescannt ist |
| Gescannte Seiten: Text aus der Texterkennung, oder Seiten unerkannt | Hinweis | ab 1 gescannten Seite; nennt, wie viele Seiten erkannt sind und welche warum nicht | – | – | ja, nur mit Texterkennung |
| Keine Überschrift | Hinweis | ab 1500 Zeichen Text | ja | ja, nach Formatvorlage | nein |
| Überschriftenebene übersprungen | Hinweis | Sprung um mehr als eine Ebene | ja | ja | nein |
| Langer Abschnitt ohne Zwischenüberschrift | Hinweis | über 6000 Zeichen | ja | ja | nein |
| Bild ohne Beschreibung | Hinweis | ab 1 Bild | ja | nein | nein |
| Überwiegend Bilder | Hinweis | ab 3 Bildern, unter 150 Zeichen je Bild | ja | ja | nein |
| Titel sagt nichts („Dokument1“, „Neu“, „Scan_0001“) | Hinweis | Allerweltswort mit Nummer, oder unter 3 Buchstaben | ja | ja | ja |

„Nicht lesbar“ ist ein Dokument nur, wenn gar kein Text herauskommt. Ein gescanntes PDF, dessen
Text die Texterkennung geliefert hat, ist „mit Hinweisen“ und nie „gut“: Erkannter Text kann
Fehler enthalten (siehe „Gescannte PDF“).

„Nein“ heißt: Das Portal kann es bei diesem Format nicht feststellen und behauptet nichts.
In Word zählt als Überschrift nur, was eine Formatvorlage für Überschriften trägt; fett
gesetzter Text ist für ein Programm keine. Ob ein Bild eine Tabelle zeigt, prüft das Portal
nicht. Die Schwellwerte stehen als Konstanten in `docs/readability.py`; wer sie ändert, zählt
dort `RULES_VERSION` hoch, dann prüft der stündliche Lauf alle Dokumente neu.

## Text aus Fotos

Ein Foto vom Typenschild, vom Schaltschrank oder vom Whiteboard wird durchsuchbar: Das
Portal liest den Text aus Bildern (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`) und findet das
Bild danach in der Suche, Art „Foto“.

- **Wann:** neue und geänderte Bilder einmal in der Stunde; auf der Seite eines Bildes sofort
  mit „Text jetzt erkennen“ bzw. „Neu erkennen“.
- **Übernehmen:** „Als Dokument übernehmen“ legt neben dem Bild ein Dokument
  `<Bild> (Text).md` mit dem Bild und dem erkannten Text an und öffnet es zum Bearbeiten.
  Es ist ein Entwurf; zuständig ist, wer es anlegt.
- **Zeichnungen** (`.drawio.png`) brauchen keine Texterkennung: Das Portal liest ihre Beschriftungen
  genau so, wie sie in der Zeichnung stehen, gleich beim Speichern.
- **Wo:** auf dem Server des Portals. Kein Bild und kein Text geht an einen fremden Dienst.

> [!WICHTIG]
> Die Erkennung macht Fehler, bei Ziffern und Seriennummern ebenso wie bei Wörtern. Vor dem
> Verwenden mit dem Bild vergleichen. Handschrift liest sie kaum.

### Gescannte PDF

Ein gescanntes PDF hat keine Textebene: Jede Seite ist ein Bild. Ist die Texterkennung
eingerichtet, liest der stündliche Lauf solche Seiten und legt den Text für die Suche, die
Ansicht „Text“ und die Prüfung „Für Maschinen“ ab. Das PDF selbst bleibt unverändert; es
entsteht keine neue Datei.

- **Welche Seiten:** Seiten mit weniger als 20 Zeichen Text, die zu mindestens 80 % von
  Bildern bedeckt sind. Seiten mit Textebene bleiben, wie sie sind: In einem gemischten PDF
  kommt nur der Text der gescannten Seiten dazu.
- **Wann:** nur im stündlichen Lauf, nie beim Öffnen einer Seite, und je Stand der Datei
  einmal. Erneut gelesen wird ein PDF erst, wenn sich die Datei ändert; ein Grund wie
  „Zeitgrenze erreicht“ bleibt bis dahin stehen.
- **Kennzeichnung:** Über dem Text in der Ansicht „Text“ steht, wie viele Seiten aus der
  Texterkennung stammen und welche unerkannt blieben. Die Prüfung „Für Maschinen“ nennt
  dasselbe als Hinweis.
- **Grenzen je PDF:** höchstens 50 gescannte Seiten und 10 Minuten. Je Seite höchstens
  8 Einzelbilder und 25 Millionen Bildpunkte je Bild (DIN A4 bis etwa 500 dpi). Was darüber
  liegt, bleibt unerkannt und wird benannt, zum Beispiel „Seiten 51 bis 120 (mehr als 50
  gescannte Seiten)“.
- **Grenze je Lauf:** Nach 200 gescannten Seiten beginnt der Lauf kein weiteres PDF; der Rest
  folgt in der nächsten Stunde, die kleinsten Dateien zuerst.
- **Gelesen werden** Seitenbilder als JPEG, JPEG 2000 und Fax-Kodierung (CCITT) sowie
  unkomprimierte oder mit Flate gepackte Bilder in Grau, Schwarzweiß und RGB.
- **Nicht gelesen werden** JBIG2, Bilder mit Farbpalette, CMYK außer als JPEG, gedrehte
  Seiten, Seiten aus mehr als 8 Einzelbildern und Bilder, die in einem eingebetteten Formular
  liegen. Sie bleiben „nicht lesbar“, mit dem Grund in der Pflegeliste. Hat der Scanner eine
  Seite in Streifen zerlegt, geht Text an den Schnittkanten verloren.
- **Ohne Texterkennung** (weder Bibliothek noch Programm) bleibt alles wie zuvor: Ein
  gescanntes PDF steht als „nicht lesbar, vermutlich gescannt“ in der Pflegeliste.

Gemessen unter Windows mit tesserocr 2.13.0 und `tessdata_best` an 12 selbst
erzeugten, sauberen Scan-PDF: 11 gelesen, nicht gelesen das Bild mit Farbpalette. 20 Seiten
mit 300 dpi brauchten 119 s (rund 6 s je Seite), der Arbeitsspeicher stieg bis 314 MB. Echte
Scans (schief, verrauscht, Handschrift) sind nicht gemessen.

### Womit erkannt wird

Das Portal nimmt beim Start den ersten Weg, der auf dem Server vorhanden ist:

1. **Die Bibliothek `tesserocr`** mit Tesseract und den deutschen Sprachdaten
   (`tessdata_best`). Sie ist im Windows-Paket und im Docker-Image enthalten; es braucht kein
   eigenes Programm und keine Einstellung.
2. **Das Programm Tesseract**, wenn es auf dem Server installiert ist. Fehlt die Bibliothek,
   liest es alle Bilder. Ist sie da, liest es nur die Bilder, die die Bibliothek nicht öffnen
   kann („Bild nicht lesbar“); nach einer Zeitüberschreitung und bei „kein Text erkannt“
   wird es nicht gefragt. Das Docker-Image bringt es dafür mit. Gesucht wird es am
   eingestellten Pfad („Pfad des Programms Tesseract“), sonst im Suchpfad, unter
   Windows auch unter `Programme\Tesseract-OCR`. Unter Debian ohne Docker sind es die Pakete
   `tesseract-ocr` und `tesseract-ocr-deu`.
3. Fehlt beides, bleibt die Texterkennung aus: Auf der Seite eines Bildes steht „Die
   Texterkennung ist auf diesem Server nicht eingerichtet“; alles andere läuft weiter.

Welcher Weg gilt, steht für alle, die schreiben dürfen, auf der Seite eines Bildes
(„Texterkennung auf diesem Server: Bibliothek tesserocr …“, mit dem Zusatz „Programm
Tesseract als Rückfall“, wenn beide da sind) und beim Start im Protokoll des Portals. Ein
Wechsel wirkt nach einem Neustart des Portals.

- **Windows, abwählen:** `install.ps1 -SkipOcr` installiert die Bibliothek nicht und entfernt
  eine vorhandene samt DLLs und Sprachdaten (Ordner `texterkennung` im Installationsordner).
  Ohne den Schalter installiert jedes Update sie wieder. `-SkipTesseract` ist der alte Name
  desselben Schalters.
- **Weitere Sprachen:** Mitgeliefert ist Deutsch. Für `deu+eng` braucht die Bibliothek einen
  Ordner mit den Sprachdaten aller eingestellten Sprachen, den die Umgebungsvariable
  `TESSDATA_PREFIX` des Servers nennt; im Docker-Image zeigt sie auf `/opt/tessdata`. Fehlt
  eine Sprache, nimmt das Portal das Programm, sonst bleibt die Texterkennung aus.
- **Dateinamen mit Umlaut** liest die Bibliothek unter Windows aus einer Kopie im
  Temp-Ordner, die danach gelöscht wird.
- **GIF unter Linux:** Die Bibliothek für Linux bringt keine Unterstützung für GIF mit
  (aus dem Wheel ausgelesen, nicht im Image nachgemessen). Ein GIF liest dort
  das Programm; im Docker-Image ist es deshalb weiter enthalten. Ohne das Programm meldet
  ein solches Bild „Bild nicht lesbar“. Unter Windows liest die Bibliothek GIF selbst.

Gemessen mit tesserocr 2.13.0 (Tesseract 5.5.4) unter Windows an 32 erzeugten
Testbildern (Fließtext, Tabellen, Bildschirmfotos, Listen mit Hostnamen, Adressen und
Seriennummern; sauber, leicht gedreht, klein, verrauscht): 2,74 % falsche Zeichen, 182 von 232
Kennungen exakt, im Median 1,03 Sekunden je Bild. An echten Handyfotos ist nichts gemessen.

## Archivieren

„Archivieren“ nimmt ein Dokument aus Ordnerbaum, „Zuletzt geändert“, Suche, Rückverweisen
und Notfall-Export. Die Datei bleibt an ihrem Ort; über Adresse und Nummer bleibt das
Dokument erreichbar. „Aus dem Archiv holen“ macht es rückgängig. Gelöscht wird im Portal
nichts.

Fehlt die Datei eines Dokuments seit sieben Tagen auf der Freigabe, bekommen die Zuständigen der
Dokumente und Notizen, die darauf verweisen, eine Aufgabe; ohne zuständige Person die des fehlenden
Dokuments ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)).

## Notfall-Export

Für den Fall, dass das Portal nicht läuft.

- **Herunterladen:** Jeder Ordner hat „Notfall-Export (ZIP)“. Das Archiv enthält den Ordner
  mit allem darunter: jede Datei im Original, zu jedem Markdown-Dokument eine Seite
  `Name.md.html`, die jeder Browser ohne Netz öffnet, und `Inhalt.html` als Verzeichnis.
  Verweise zwischen den Dokumenten zeigen auf die Dateien im Archiv. Grenze: 2 GiB oder
  20000 Dateien je Export.
- **Täglich:** Ist „Ordner für den täglichen Notfall-Export“ eingestellt, schreibt das Portal
  einmal am Tag je Team `<Team>.zip` dorthin. Die Pflegeliste zeigt, wann zuletzt
  geschrieben wurde, und warnt ab zwei Tagen Alter.

> [!WICHTIG]
> Der Zielordner gehört auf einen anderen Server als das Portal und die Dokumente, sonst
> fehlt er im selben Ausfall. Wer dort lesen darf, liest alle Teams; die Rechte vergibt
> man an der Freigabe.

## Einschränkung nach Team

Wie in den übrigen Anwendungen: Ein eingeschränkter Benutzer sieht nur die obersten Ordner
seiner Teams, mit allem, was daran hängt (Suche, Pflegeliste samt „für Maschinen
schlecht lesbar“ und den Zahlen der Übersicht, Verweise, Export). Die
Nummer eines Dokuments aus einem fremden Team gibt es für ihn nicht (404).

## Einstellungen

| Einstellung | Wo | Vorgabe | Bedeutung |
|---|---|---|---|
| Ordner der Dokumente (`DOCS_ROOT`) | Verwaltung → Dokumentation, Gruppe „Ablage“ | leer | UNC-Pfad oder absoluter Pfad; leer zeigt die Anwendung nur den Hinweis, dass der Ordner fehlt. Nur im Portal, nicht in portal.env |
| Ordner für den täglichen Notfall-Export (`DOCS_EXPORT_DIR`) | ebenda | leer | UNC-Pfad oder absoluter Pfad außerhalb des Ordners der Dokumente; leer: kein täglicher Export. Nur im Portal, nicht in portal.env |
| Konto für die Freigabe (`DOCS_SHARE_USER`) | Verwaltung → Anbindungen, Gruppe „Konto der Dokumentations-Freigabe“ | leer | `DOMÄNE\benutzer` oder `benutzer@domäne`; gesetzt: UNC-Pfade über SMB mit diesem Konto. Leer: das Konto des Portal-Prozesses. Nur im Portal |
| Passwort (`DOCS_SHARE_PASSWORD`) | ebenda | leer | Verschlüsselt gespeichert. Gebunden an beide Ordner und das Konto: Ändert sich eins davon, muss es neu eingegeben oder vorher entfernt werden |
| Pfad des Programms Tesseract (`DOCS_TESSERACT`) | ebenda, Gruppe „Texterkennung aus Fotos“ | leer | Nur gebraucht, wenn die mitgelieferte Bibliothek fehlt (siehe „Womit erkannt wird“). Voller Pfad von `tesseract` bzw. `tesseract.exe`; leer: Das Portal sucht im Suchpfad des Servers, unter Windows auch unter `Programme\Tesseract-OCR`. Wirkt nach einem Neustart. Nur im Portal, nicht in portal.env |
| Sprachen der Texterkennung (`DOCS_OCR_LANGUAGES`) | ebenda | `deu` | Wie Tesseract sie nennt, mehrere mit `+` verbunden, z. B. `deu+eng`. Mitgeliefert sind die Sprachdaten für `deu`. Nur im Portal, nicht in portal.env |

Je Ordner, auf der Seite des Ordners (Admins und Leitung des Teams): Standardvorlage,
Abstand der Prüfung in Monaten, „Änderungen gibt die Leitung frei“. Die Angaben gelten auch
für die Ordner darunter, solange dort nichts anderes steht.

## Rollen

| Rolle in der Anwendung | Darf |
|---|---|
| Nur-Lesen | alles lesen, suchen, Notfall-Export herunterladen, Fehler melden, „hilfreich?“ beantworten, beobachten |
| Benutzer | dazu Dokumente und Ordner anlegen, bearbeiten, früheren Stand zurückholen, Schlagwörter vergeben, archivieren, Prüfung setzen und bestätigen, Meldungen erledigen |
| Leitung des Teams, Admin | dazu Ordner einstellen und über Änderungsanträge entscheiden; in freigabepflichtigen Ordnern direkt speichern und frühere Stände zurückholen |

Jede Schreibaktion steht im Änderungsprotokoll des Portals, ebenso der Abruf eines
Notfall-Exports.

## Grenzen

- Versioniert wird nur Markdown. Dass sich eine Word- oder PDF-Datei geändert hat, erkennt
  das Portal; den alten Stand hat es nicht.
- Wird eine Datei zugleich umbenannt und geändert, gilt sie als neues Dokument.
- „Für Maschinen lesbar“ sind feste Regeln über Text, Gliederung, Bilder und Titel. Ob der
  Inhalt stimmt, verständlich oder vollständig ist, prüfen sie nicht.
- PDF im Rahmen: Gemessen ist der Betrachter von Edge 159 und Chrome 159 unter Windows. Ob
  Firefox, Safari und die Browser der Handys das PDF mit den gesetzten Antwortköpfen im
  Rahmen zeigen, ist nicht geprüft; „PDF in neuem Tab öffnen“ und die Ansicht „Text“ bleiben.
- Text aus Fotos: höchstens 300 Bilder je stündlichem Lauf, 25 MiB und 90 Sekunden je Bild.
- Gescannte PDF: Grenzen und nicht gelesene Formen stehen unter „Gescannte PDF“. Gemessen ist
  nur an sauberen, selbst erzeugten Seiten; unter Linux ist nicht gemessen, ob die Bibliothek
  JPEG 2000 und die Fax-Kodierung öffnet (sonst liest sie das Programm Tesseract).
- Doku-Lücken: Verweise aus Word-, Excel- und PDF-Dateien zählen nicht, denn dort erkennt das Portal
  keine. Ein Dokument, das einen Server nur beim Namen nennt, zählt ebenso nicht. Ob das Dokument
  den Server wirklich beschreibt, prüft niemand. Je Liste stehen höchstens 500 Zeilen.
- Bilder hochladen: PNG, JPEG, GIF und WebP bis 10 MiB, nur in das Team des Dokuments.
  Hochgeladene Bilder umbenennen oder löschen: nur auf der Freigabe.
- Dateien hochladen: bis 20 Dateien je Mal, je höchstens 20 MiB (unter der Grenze, die IIS
  ab Werk setzt).
- Word als Seite: bis 25 MiB, Bilder darin bis 5 MiB einzeln und 25 MiB zusammen.
- Teams anlegen, Ordner und Dokumente umbenennen, verschieben und löschen: nur auf der
  Freigabe.
- Unter Windows/IIS läuft das Portal mit einem Konto, das im Netz anonym ist. Für eine
  Freigabe auf einem anderen Rechner gibt es das Konto für die Freigabe (siehe
  „Ablage“); ohne es braucht der Dienst selbst ein Konto mit Rechten dort.
