# AD-Vergleich

Anwendung unter `/adcompare/` (seit 3.20.0): die AD-Gruppen eines Benutzers anzeigen oder die
zweier Benutzer nebeneinander vergleichen. Seit 3.22.0 auch von der Gruppe aus (Reiter
„Gruppen“): die Mitglieder einer Gruppe oder die zweier Gruppen nebeneinander, und beide
Ansichten als CSV. Nur lesend; sie ändert im AD nichts und speichert nichts im Portal.

## Bedienung

1. **Benutzer 1:** die Domäne auswählen, dann Konto oder Name eingeben. Die Liste der Domänen
   stammt aus den Mandanten der [AD-Berechtigungen](ad-berechtigungen.md) und nennt deren
   Namen. Ab zwei Zeichen schlägt die Seite beim Tippen Konten dieser Domäne vor (Konto,
   Vor-, Nach- oder Anzeigename beginnt so; höchstens zehn); mit den Pfeiltasten und Enter
   oder per Klick übernehmen. Beim Absenden sucht das Portal wie in den AD-Berechtigungen:
   erst das Konto, dann der Name; liegt das Konto in einer anderen Domäne des Forests, findet
   es der Global Catalog.
2. **Benutzer 2** ist freiwillig. Ohne ihn zeigt die Seite die Gruppen des einen Benutzers.
3. **Schalter:** „auch Gruppen zeigen, die über andere Gruppen geerbt sind“ blendet die
   verschachtelten dazu ein, markiert als „indirekt“ mit der Gruppe, über die sie geerbt sind.
   „nur Unterschiede“ lässt die gleichen Zeilen weg.

Die Adresse der Seite enthält die Eingaben und lässt sich weitergeben.

## Von der Gruppe aus (seit 3.22.0)

Der Reiter **Gruppen** dreht den Blick um:

1. **Gruppe 1:** die Domäne auswählen, dann den genauen Namen der Gruppe eingeben. Ab zwei
   Zeichen schlägt die Seite Gruppen dieser Domäne vor, deren Name so beginnt (höchstens
   zehn). Beim Absenden zählt der genaue Name; liegt die Gruppe in einer anderen Domäne des
   Forests, findet sie der Global Catalog.
2. **Gruppe 2** ist freiwillig. Ohne sie zeigt die Seite die Mitglieder der einen Gruppe.
3. **Schalter:** „auch Mitglieder zeigen, die über andere Gruppen geerbt sind“ nimmt die
   Mitglieder verschachtelter Gruppen dazu, markiert als „indirekt“ mit dem Weg. „nur
   Unterschiede“ lässt weg, wer in beiden Gruppen ist.

| Ergebnis | Bedeutung |
|---|---|
| in beiden | ein Konto dieses Namens ist in beiden Gruppen |
| nur links / nur rechts | das Konto ist nur in einer der beiden |

**Verglichen wird der Kontoname**, ohne Groß- und Kleinschreibung. Liegen die Gruppen in
verschiedenen Domänen, ist das eine Annahme: Ein gleicher Kontoname muss dort nicht dieselbe
Person sein. Die Seite weist darauf hin; geprüft wird es nicht.

Gezählt werden Benutzerkonten. Rechner fehlen, ebenso Mitglieder aus anderen Domänen, die sich
nicht nachschlagen lassen. Die Mitglieder liest dieselbe Abfrage wie in den
AD-Berechtigungen.

## CSV-Export (seit 3.22.0)

Über jedem Ergebnis steht **CSV exportieren**. Die Datei enthält, was die Seite gerade zeigt,
mit denselben Schaltern (also auch „nur Unterschiede“): Semikolon, UTF-8 mit BOM, für Excel.

| Ansicht | Spalten |
|---|---|
| ein Benutzer | Gruppe, Domäne, Geerbt über |
| zwei Benutzer | Konto 1, Konto 2 (je die Gruppe), Ergebnis |
| eine Gruppe | Konto, Name, Geerbt über |
| zwei Gruppen | Konto, Name, Gruppe 1, Gruppe 2 (je „ja“), Ergebnis |

## Wann zwei Gruppen in einer Zeile stehen

Über Domänen hinweg heißen gleiche Gruppen oft gleich bis auf eine Nummer, etwa
`app1-lesen-01` und `app1-lesen-02`. Zwei Gruppen gehören zusammen, wenn ihre
Namen gleich sind, sobald man jede Ziffernfolge durch einen Platzhalter ersetzt
(`app#-lesen-#`); Groß- und Kleinschreibung zählen nicht.

| Ergebnis | Bedeutung |
|---|---|
| gleich | beide Benutzer sind in einer Gruppe dieses Namens |
| nur die Nummer weicht ab | gleiche Gruppe, andere Nummer; die abweichende Nummer ist hervorgehoben |
| nur links / nur rechts | die Gruppe (oder ihr Gegenstück) hat nur einer der beiden |

Hat ein Benutzer mehrere Gruppen desselben Musters (`app-lesen-01`, `app-lesen-02`), stehen zuerst
die namensgleichen Paare zusammen, dann die übrigen der Reihe nach.

## Sollvorlagen (seit 3.69.0)

Eine **Sollvorlage** nennt die Gruppen, die ein Benutzer für eine Aufgabe haben soll, eine je
Zeile mit dem genauen Namen wie im AD. Gepflegt werden sie im Reiter **Sollvorlagen**: „Neue
Vorlage“ ist ein Knopf über der Liste und klappt dort auf, ebenso „Bearbeiten“ einer Vorlage.

- Unter **Benutzer** steht bei einem einzelnen Benutzer die Auswahl „Abgleich mit Sollvorlage“.
  Die Seite zeigt je Gruppe der Vorlage: **direkt**, **geerbt über …** (zählt als vorhanden)
  oder **fehlt**. Verglichen wird der Name ohne Groß- und Kleinschreibung. Bei zwei Benutzern
  gibt es keinen Abgleich.
- **„… fehlende Gruppen als ein Ticket beantragen“** legt in Azure DevOps **ein** Ticket mit
  allen fehlenden Gruppen an. Vorher liest das Portal das AD noch einmal und nimmt nur, was dann
  noch fehlt. **Ins AD schreibt das Portal nichts**; wer die Gruppen setzt, entscheidet der Ablauf
  hinter dem Ticket. Einstellungen: [azure-devops.md](azure-devops.md), „Tickets für fehlende
  AD-Gruppen“. Ohne Projekt zeigt die Seite den Abgleich, aber keinen Knopf. Das Ticket
  entsteht mit dem eigenen Zugriffstoken der Person; ohne hinterlegtes Token lehnt das Portal
  ab und zeigt den Weg zu „Konto“.
- Unter dem Abgleich steht, was für dieses Konto schon beantragt wurde (Datum, Vorlage, Anzahl,
  wer, Ticket); bereits beantragte Gruppen sind markiert.
- Pflegen und Beantragen braucht die Rolle „Benutzer“ in AD-Vergleich, Ansehen reicht
  „Nur-Lesen“. Im Änderungsprotokoll stehen „AD-Sollvorlage anlegen/ändern/löschen“ und
  „AD-Gruppen beantragen“: nach Erfolg mit der Ticketnummer, gescheiterte mit dem Grund und
  dem Ergebnis „fehlgeschlagen“ (bis 4.11.0 „Fehler“, ohne Grund und ohne Nummer).
- Tabellen `ad_target_templates` und `ad_target_requests` (Migration 108).

## Was gelesen wird

- Die Gruppen kommen vom Domänencontroller der Domäne, in der das Konto liegt: Gruppen, die das
  Konto als Mitglied führen, dann Ebene für Ebene die Gruppen dieser Gruppen.
- **Nicht enthalten:** die primäre Gruppe eines Kontos (meist „Domänen-Benutzer“) und
  domänenlokale Gruppen anderer Domänen.
- Höchstens 2000 Gruppen je Benutzer; darüber sagt die Seite, dass die Liste unvollständig ist.

## Einrichtung und Rechte

- Die Anwendung nutzt den **AD-Zugang** unter Verwaltung → Anbindungen; ohne ihn sagt sie das
  auf der Seite. Eigene Einstellungen hat sie seit 3.69.0 nur für die Tickets der Sollvorlagen
  (Verwaltung → AD-Vergleich).
- Die Domänen zur Auswahl stammen aus den Mandanten der AD-Berechtigungen (mit ihrem Namen),
  den Domänen der AD-Anmeldung und der Domäne des Dienstkontos. Eine weitere Domäne kommt
  dazu, indem man unter Verwaltung → AD-Berechtigungen einen Mandanten dafür anlegt oder sie
  als Domäne der AD-Anmeldung führt.
- **Gefragt wird nur eine Domäne dieser Auswahl** (Groß- und Kleinschreibung egal). Für jede
  andere, auch von Hand in die Adresse geschrieben, antwortet die Seite „Bitte eine Domäne
  wählen.“; die Vorschläge beim Tippen bleiben leer, der Export ergibt 404, und das Portal
  baut keine Verbindung auf. Bis 4.11.0 nahm die Anwendung jeden Namen mit Punkt an, auch
  einen fremden Host oder eine IP-Adresse, und meldete sich dort mit dem Dienstkonto an; das
  ging mit jeder Rolle, auch „Nur-Lesen“. Kennt das Portal gar keine Domäne, ist die Auswahl
  leer und gesperrt (bis 4.11.0 ein Textfeld).
- Nutzen darf sie, wer unter Verwaltung → Berechtigungen eine Rolle in „AD-Vergleich“ hat;
  „Nur-Lesen“ genügt.
- **Jede Abfrage steht im Änderungsprotokoll** („AD-Gruppen ansehen“ mit Konto und Domäne,
  „AD-Gruppenmitglieder ansehen“ mit Gruppe und Domäne, beim Export „… exportieren“), weil
  sie zeigt, wer in welchen Gruppen ist. Die Vorschläge beim Tippen nennen nur Konto und
  Namen bzw. den Namen der Gruppe und stehen nicht im Protokoll.

## Bekannte Grenzen

Die Tests laufen gegen den Test-Server von `ldap3` und ein nachgebautes Verzeichnis. Von Aufbau und
Konfiguration des Verzeichnisses hängt ab und ist nach der Einrichtung zu prüfen:

- Findet die Suche das Konto in der gewählten Domäne und über den Global Catalog?
- Stimmen die direkten Gruppen mit „Mitglied von“ in der AD-Verwaltung überein (bis auf die
  primäre Gruppe)?
- Kommen die geerbten Gruppen vollständig, auch bei tiefer Verschachtelung?
- Wie lange dauert die Abfrage bei einem Konto mit sehr vielen Gruppen?
- Reiter „Gruppen“: Findet die Suche die Gruppe über ihren Namen, und stimmen die direkten
  Mitglieder mit „Mitglieder“ in der AD-Verwaltung überein?
- Darf das Dienstkonto die Gruppen der Domäne für die Vorschläge beim Tippen lesen?
