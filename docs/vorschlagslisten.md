# Vorschlagslisten

Alle Listen werden an einer Stelle gepflegt: **Vorschlagslisten** im Menü **Mehr** rechts in der Leiste. Die
Anwendungen schlagen die Einträge beim Ausfüllen vor, dazu die bereits verwendeten Werte. Eingaben
außerhalb der Liste bleiben möglich.

| Liste | Genutzt von | Mehrere Werte je Eintrag |
|---|---|---|
| Mandant | beide, dazu die AD-Berechtigungen für die Namen ihrer Mandanten (ein Name je Mandant) | ja |
| Team | Zertifikatsinventar, Firewall-Management (Server), seit 3.44.0 Lizenzen und Zugänge (Lizenz, Pool, Zugang), seit 3.45.0 Software (Produkt), AD-Überwachung (Gruppe), AD-Berechtigungen (Applikation), SAP (System) und Monitoring (gemeldete Prüfung), seit 4.4.0 Tickets (Epic). Umbenennen wirkt in allen | nein |
| Umgebung | Firewall-Management, am Server (seit 2.6.0); vorbelegt mit Test, Entwicklung, Qualitätssicherung, Produktion | nein |
| Produkte | beide | ja |
| Anwendungen (seit 1.29.0) | beide | ja |
| Server / System | beide; im Firewall-Management als Vorschlag für den Servernamen. Seit 1.34.0 ist die Liste die Liste der Systeme in „Server / Systeme“. Seit 2.5.0 zeigt die Seite sie nur an: Angelegt und umbenannt wird in Server / Systeme (ohne diese im Firewall-Management); der Import über die API legt weiter Server an, seit 2.13.0 mit Inventarisierung „automatisch“ (von Hand angelegte: „keine“) | ja |
| SAP-System (seit 4.4.0) | SAP Package Bereitstellung, seit 4.5.0 auch die Zuordnung zur Checkliste; dazu die SIDs aus der Anwendung SAP. Umbenennen ändert die Punkte der Checklisten, nicht die SID in der Anwendung SAP | nein |
| Art, Status, Verantwortlich, Zweck | Zertifikatsinventar | nein |

- **Hinzufügen:** mehrere Einträge auf einmal möglich, einer je Zeile.
- **Umbenennen:** optional auch an allen bestehenden Datensätzen der Anwendungen, in einer
  Transaktion. Das gilt auch für den Namen eines Firewall-Servers und eines AD-Mandanten; gibt es den
  neuen Namen schon, wird nichts geändert. Abgelegte AD-Aufträge behalten den damaligen Namen.
- **AD-Berechtigungen:** Ein neuer Mandant kommt auch in die Liste Mandant,
  damit alle Anwendungen dieselben Namen verwenden.
- **Per API füllen:** `POST /api/v1/suggestions/<Liste>` nimmt eine Textdatei mit einem Eintrag je
  Zeile an und legt nie Dopplungen an: [docs/api.md](api.md#vorschlagslisten-füllen).
- **Entfernen:** betrifft nur den Vorschlag, verwendete Werte bleiben.
- **Verwendet, aber nicht in der Liste:** frei eingegebene Werte lassen sich einzeln oder alle
  übernehmen.
- **Änderungsprotokoll** (seit 3.45.0): Ergänzen, Umbenennen und Entfernen stehen mit Liste und
  Werten darin, z. B. „Vorschlagsliste umbenennen – Mandant: Alt → Neu“; über 200 Zeichen endet
  das Ziel mit „…“. Änderungen per API stehen weiter mit Methode und Adresse darin.
