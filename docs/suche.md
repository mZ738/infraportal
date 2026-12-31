# Suche über alle Anwendungen

In der Leiste oben steht ein Suchfeld; die Ergebnisse zeigt `/search`. Die Suche
durchsucht, was das Portal gespeichert hat, und fragt weder das Active Directory noch Azure
DevOps ab.

## Was durchsucht wird

| Anwendung | Art | Spalten |
|---|---|---|
| Server / Systeme | Server | Name, FQDN, Betriebssystem |
| Server / Systeme | Adresse | IP-Adresse |
| Firewall-Management | Server | Name, Beschreibung, Anwendungen, Team, Produkte |
| Firewall-Management | Adresse | IP-Adresse, Netz, VLAN |
| Firewall-Management | Regel | Gegenstelle, Beschreibung, Ports, Ticketnummer |
| Zertifikatsinventar | Zertifikat | Common Name, Subject, Bezeichnung, Seriennummer, Fingerabdruck, Aussteller |
| Software | Produkt | Name, Ordner (ohne ausgeblendete) |
| Lizenzen und Zugänge | Lizenz | Produkt, Hersteller, Lizenznummer, Verantwortlich, Team, Mandant |
| Lizenzen und Zugänge | Lizenzpool | Name, Verantwortlich, Team |
| Lizenzen und Zugänge | Zugang | Name, Dienst, Inhaber, Team |
| SAP | SAP-System, Datenbank | SID, Beschreibung, Umgebung; Host, Datenbankname |
| Schwachstellen | Schwachstelle, Host | Name, CVE, Plugin-Nummer, Familie; Name, DNS-Name, IP |
| Ticket-Übersicht | Liegengebliebenes Ticket | Titel, Nummer, Projekt |
| Tickets | Angelegte Aufgabe | Titel, Nummer, Projekt, Mandanten |
| Aufgaben | Aufgabe | Titel, Nummer, Team, Mandant |
| Dokumentation | Dokument | Titel, Pfad, Schlagwörter, Nummer; ohne archivierte und fehlende. Den Text der Dokumente durchsucht die Suche der Anwendung ([dokumentation.md](dokumentation.md)) |
| Git | Git-Repository | Name, Beschreibung, Team, Nummer; ohne archivierte |
| Git | Git-Datei | Pfad, Repository, Nummer; Stand auf `main`, ohne gelöschte Dateien und archivierte Repositories. Der Inhalt wird nicht durchsucht |
| Monitoring | Gemeldete Prüfung | Name, meldender Rechner, Team, Nummer; nicht der gemeldete Text |
| AD-Gruppen-Wächter | Beobachtete Gruppe | Name, Domäne, Team, Nummer; die gespeicherte Zeile der Gruppe, nicht ihre Mitglieder und Änderungen |
| AD-Berechtigungen | AD-Gruppe | Gruppe, Applikation, Mandant und Nummer aus der Auswahl der Anwendung; der Treffer öffnet das Auftragsformular mit dieser Auswahl |
| SAP Package Bereitstellung | Punkt | Punkt, System, Mandant, Name der Checkliste, Nummer; offene zuerst. Der Treffer öffnet die Checkliste beim Punkt |
| Neuigkeiten | Beitrag | Titel und Text; der Treffer öffnet `/news` beim Beitrag |

Lizenzen, Lizenzpools, Zugänge und Aufgaben sind dabei (Verweise per #, [aufgaben.md](aufgaben.md)).
Bemerkungen an Lizenzen und Zugängen sowie Beschreibung und Kommentare einer Aufgabe durchsucht die
Suche nicht.

Nicht durchsucht: das Active Directory selbst (Benutzer, Gruppen, Mitglieder), Aufträge der
AD-Berechtigungen, Mitglieder und Änderungen im AD-Gruppen-Wächter, installierte Software je
Server, Protokolle. Aus dem Monitoring fehlen Alarme, Stummschaltungen, Wartungsfenster,
Ziele und die Prüfungen der Erreichbarkeit (die hängen am Server, und den findet die Suche).
Automic fehlt ganz: Läufe löscht das Portal nach der Aufbewahrungsfrist, und ein Objekt hat
dort keine eigene Zeile mit Nummer ([automic.md](automic.md), „Bekannte Grenzen“). AD-Vergleich und
Berichte fehlen ebenfalls: Der AD-Vergleich fragt das AD live und speichert nur seine
Sollvorlagen, Berichte rechnen aus den Daten der anderen Anwendungen und haben keine eigenen
Einträge außer den Abos je Person.

## Regeln

- **Rechte:** Jeder sieht nur Treffer aus Anwendungen, die er öffnen darf; ausgeschaltete
  Anwendungen fehlen. Wer auf Teams eingeschränkt ist, findet nur Einträge seiner
  Teams.
- **Team ohne eigene Spalte:** Eine AD-Gruppe der AD-Berechtigungen folgt dem
  Team ihrer Applikation. Ein Punkt der SAP Package Bereitstellung hat keines; wer
  eingeschränkt ist, findet ihn, außer er hängt an einer Aufgabe eines fremden Teams
  (wie in der Anwendung selbst).
- **Neuigkeiten** findet, wer sie auf `/news` sieht: Beiträge zu „Portal allgemein“ jeder,
  Beiträge zu einer Anwendung, wer sie öffnen darf, Entwürfe nur Admins
  ([neuigkeiten.md](neuigkeiten.md)).
- **Rolle:** Die Suche fragt nur, ob jemand die Anwendung öffnen darf. Die Seite einer
  beobachteten Gruppe (AD-Gruppen-Wächter) öffnet nur die Rolle „Benutzer“; mit „Nur-Lesen“
  findet man die Gruppe, ihre Seite antwortet aber mit „Zugriff verweigert“.
- **Mehrere Wörter** müssen alle vorkommen, in beliebigen Spalten derselben Zeile.
- **Mindestens zwei Zeichen.** `%` und `_` sind Text, keine Platzhalter.
- **Je Art höchstens acht Treffer**; darüber sagt die Seite, dass ein weiteres Wort eingrenzt.
- Groß- und Kleinschreibung zählen nicht, außer bei Umlauten (SQLite vergleicht nur ASCII
  ohne Rücksicht auf die Schreibung).
- Treffer zu Tickets öffnen Azure DevOps in einem neuen Tab; ohne Anbindung gibt es sie nicht.

## Vorschläge für Verweise in Aufgaben

Die Vorschläge für `#`-Verweise der Anwendung [Aufgaben](aufgaben.md) nutzen dieselben Abfragen
(`portalsearch.py`) mit denselben Regeln, je Art des Eintrags getrennt. Abweichend genügt dort
ein Zeichen, und ohne Eingabe stehen die ersten Einträge da. Neuigkeiten sind kein Ziel eines
Verweises und stehen dort nicht.

Im Titel eines Treffers der Art „Aufgabe“ stehen `#`-Verweise als Namen der Einträge, in der
Suche wie in den Vorschlägen, aber nur für Anwendungen, die der Suchende öffnen darf, und nur
für Einträge seines Teams; sonst bleibt der Text `#systems/12` stehen.
