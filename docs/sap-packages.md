# SAP Package Bereitstellung

Seit 4.1.0. Die Anwendung (`/sappackages/`) führt Checklisten für die Bereitstellung von
Support Packages. Dieselben Punkte gelten bei jeder Bereitstellung wieder; ein Knopf setzt die
Liste dafür zurück. Bis 4.5 waren es fest zwei, seit 4.6.0 sind es beliebig viele mit eigenen
Namen (siehe [Listen](#listen)).

## Checklisten

Eine neue Installation beginnt mit der Liste **SAP Support Packages** und sechs Beispielpunkten.
Sie gehören noch zu keinem System („ohne System“): über „Bearbeiten“ einem System zuordnen und
anpassen, oder löschen. Vorhandene Listen und Punkte ändert das Update auf 5.0.0 nicht.

Oben wählt man die Checkliste und danach das **System** (seit 4.4.0). Erst dann erscheint die
Liste: die Punkte dieser Checkliste für dieses System. „Punkt anlegen“ übernimmt beides ins
Formular. Die Punkte stehen sortiert nach dem finalen Datum. Ein Klick auf „Fällig am“ kehrt die
Reihenfolge um; Punkte ohne Datum stehen immer am Ende. Ein Punkt, dessen Datum vorbei ist und der
nicht erledigt ist, ist als „überfällig“ gekennzeichnet.

| Feld | Bedeutung |
|---|---|
| System | das SAP-System, Pflicht (seit 4.4.0) |
| Punkt | kurzer Name, Pflicht |
| Beschreibung | freier Text; klappt in der Liste mit einem Klick auf den Punkt auf (seit 4.13.0) |
| Verantwortlich | ein Benutzer des Portals mit Zugriff auf diese Anwendung |
| Finales Datum | Eingabe als TT.MM.JJJJ |
| Mandant | einer oder mehrere, mit Komma getrennt, aus der gemeinsamen [Vorschlagsliste](vorschlagslisten.md) |
| Status | Offen, In Arbeit oder Erledigt; lässt sich auch direkt in der Liste setzen |
| Ticket | Nummer eines Tickets; mit eingerichteter Anbindung an [Azure DevOps](azure-devops.md) ein Link |
| Aufgabe | Nummer einer Aufgabe aus der Anwendung [Aufgaben](aufgaben.md); die Liste zeigt ihren Titel als Link |

Ein Punkt mit mehreren Mandanten hat einen gemeinsamen Status. Sollen Mandanten getrennt
abgehakt werden, legt man je Mandant einen Punkt an.

**Suche und Verweise:** Die [Suche](suche.md) findet einen Punkt nach Name, System, Mandant
und Checkliste, offene zuerst, und öffnet die Checkliste beim Punkt. In Aufgaben und Notizen
verweist `#sappackages/12` auf den Punkt ([aufgaben.md](aufgaben.md#verweise-mit-)); sein
Formular zeigt „Aufgaben, die hierauf verweisen“ mit dem Knopf „Aufgabe anlegen“. Das ist
die Gegenrichtung zum Feld „Aufgabe“: Dort nennt der Punkt eine Aufgabe, hier nennen beliebig
viele Aufgaben den Punkt. „Alle auf Offen setzen“ ändert nur den Status, die Nummern bleiben.

## Listen

Seit 4.6.0 pflegt man die Checklisten unter **Listen** (Knopf oben rechts, neben „Systeme“):

- **Name** ändern: Die Punkte bleiben in ihrer Liste; nur die Anzeige ändert sich. Zwei Namen
  dürfen sich nicht gleichen (Groß- und Kleinschreibung zählt nicht).
- **Reihenfolge**: eine Zahl je Liste; danach richtet sich die Auswahl oben.
- **Neue Checkliste**: Name ins Feld darunter, sie steht am Ende.
- **Löschen** geht nur bei einer Liste ohne Punkte. Die Zuordnung ihrer Systeme verschwindet mit
  ihr; diese Systeme stehen danach in allen Listen.

Gibt es keine Liste mehr, zeigt die Startseite der Anwendung einen Hinweis auf „Listen“. Höchstens
50 Listen, Namen bis 100 Zeichen. Auch die mitgelieferte Liste lässt sich umbenennen oder, leer,
löschen.

## Systeme

Zur Auswahl stehen, in dieser Reihenfolge:

1. die Einträge der [Vorschlagsliste](vorschlagslisten.md) **SAP-System**, die man unter Mehr →
   Vorschlagslisten pflegt,
2. die SIDs aus der Anwendung [SAP](sap.md), sofern sie eingeschaltet ist, und Namen, die schon an
   einem Punkt stehen.

Seit 4.5.0 gehört ein System zu **einer** Checkliste und steht dann nur dort zur Wahl. Das legt
man unter **Systeme** fest (seit 4.6.0 Knopf oben rechts, vorher neben „Anzeigen“): je System
eine Checkliste oder „alle“ (bis 4.5: „beide“). Ohne Zuordnung, also auch bei neuen SIDs aus der
Anwendung SAP, steht ein System in allen. Die Seite zeigt je System die Zahl seiner Punkte in
jeder Checkliste. Seit 4.6.0 gibt es weiterhin genau eine Checkliste je System.

- Hat ein System schon Punkte in einer anderen Checkliste, bleibt es dort wählbar, damit sie
  erreichbar bleiben. Neue Punkte nimmt diese Checkliste für das System nicht mehr an.
- Sehen darf die Seite jeder mit Zugriff auf die Anwendung, ändern nur die Rolle „Benutzer“.
- Wird das System in der Vorschlagsliste mit „auch an Datensätzen“ umbenannt, zieht die
  Zuordnung mit. Gibt es den neuen Namen schon mit einer eigenen Zuordnung, lehnt die Liste das
  Umbenennen ab.

Die Beispielpunkte und Punkte aus der Zeit vor 4.4.0 haben noch kein System. Solange es welche
gibt, bietet die Auswahl **ohne System** an; über „Bearbeiten“ bekommt ein Punkt sein System.

## Alle auf Offen setzen

Der Knopf wirkt nur auf die gewählte Checkliste und das gewählte System und fragt vorher nach. An jedem Punkt:

- Status wird „Offen“.
- Finales Datum, Ticket und Aufgabe werden geleert.
- Punkt, Beschreibung und Verantwortliche bleiben.
- Auf der Seite lassen sich **Mandanten für die neue Runde** ankreuzen. Sie ersetzen die Mandanten
  an jedem Punkt der Checkliste. Ohne Auswahl bleiben die bisherigen stehen.

Das lässt sich nicht rückgängig machen; das Ticket und die Aufgabe selbst ändern sich nicht.

## Einstellungen

Keine eigenen. Titel, Beschreibung und Gruppe der Kachel stehen wie bei jeder Anwendung unter
Verwaltung → Anwendungen.

## Rollen

- **Nur-Lesen** sieht alle Checklisten, auch die Seiten „Listen“ und „Systeme“.
- **Benutzer** legt Punkte an, bearbeitet und löscht sie, setzt den Status und setzt eine
  Checkliste zurück; seit 4.6.0 pflegt er auch die Listen.

Den Titel einer verknüpften Aufgabe sieht nur, wer die Aufgabe selbst sehen darf; sonst steht dort
nur ihre Nummer.

Ein Punkt hat kein eigenes Team. Wer auf Teams eingeschränkt ist, sieht alle
Punkte außer denen, die an einer Aufgabe eines fremden Teams hängen; so auch in der
Suche und in Verweisen ([suche.md](suche.md)). „Alle auf Offen setzen“ setzt für ihn die
Punkte zurück, die er sieht; ein verborgener Punkt bleibt, wie er ist. Bis 4.11.0 brach das
Zurücksetzen mit „Nicht gefunden“ ab, sobald die Liste einen solchen Punkt enthielt.

## Änderungsprotokoll

„SAP-Package-Punkt anlegen“, „SAP-Package-Punkt ändern“, „SAP-Package-Punkt löschen“,
„SAP-Package-Status ändern“ und „SAP Packages: alle auf Offen setzen“, jeweils mit der Checkliste,
dem System und dem Punkt bzw. den gewählten Mandanten. Seit 4.5.0 dazu „SAP-Package-Systeme
zuordnen“ mit jedem geänderten System und seiner neuen Checkliste, seit 4.6.0
„SAP-Package-Listen ändern“ mit jeder Umbenennung, neuen und gelöschten Liste und gegebenenfalls
der neuen Reihenfolge.

## API

Keine.

## Grenzen

- Ein System gehört zu höchstens einer Checkliste, nicht zu einer Auswahl von mehreren.
- Punkte lassen sich nicht in eine andere Checkliste kopieren; verschieben geht über
  „Bearbeiten“, einzeln.
- Jedes System hat seine eigenen Punkte; Punkte lassen sich nicht von einem System auf ein anderes
  kopieren.
- Keine Benachrichtigung an Verantwortliche und keine Erinnerung an das Datum.
- Der Stand einer abgeschlossenen Runde wird beim Zurücksetzen nicht aufgehoben. Dass und wann
  zurückgesetzt wurde, steht im Änderungsprotokoll.
- Der Status des Tickets oder der Aufgabe wird nicht übernommen.
- Ob es die Nummer eines Tickets gibt, prüft das Portal nicht.
