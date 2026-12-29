# Vorschlagslisten

Alle Listen werden an einer Stelle gepflegt: **Vorschlagslisten** im Menü **Mehr** rechts in der Leiste. Die
Anwendungen schlagen die Einträge beim Ausfüllen vor, dazu die bereits verwendeten Werte. Eingaben
außerhalb der Liste bleiben möglich.

| Liste | Genutzt von | Mehrere Werte je Eintrag |
|---|---|---|
| Mandant | beide, die Formularvorlagen der Tickets, dazu die AD-Berechtigungen für die Namen ihrer Mandanten (ein Name je Mandant) | ja |
| Team | Zertifikatsinventar, Server / Systeme (Stammdaten der Server), Lizenzen und Zugänge (Lizenz, Pool, Zugang), Software (Produkt), AD-Überwachung (Gruppe), AD-Berechtigungen (Applikation), SAP (System), Monitoring (gemeldete Prüfung) und Tickets (Epic, Formularvorlage). Umbenennen wirkt in allen | nein |
| Umgebung | Server / Systeme (Stammdaten der Server); vorbelegt mit Test, Entwicklung, Qualitätssicherung, Produktion | nein |
| Produkte | beide | ja |
| Anwendungen | beide | ja |
| Server / System | beide; im Firewall-Management beim Anlegen von Regeln. Die Liste ist die Liste der Systeme in „Server / Systeme“. Die Seite zeigt sie nur an: Angelegt und umbenannt wird in Server / Systeme (ohne diese im Firewall-Management); der Import über die API legt ebenfalls Server an, mit Inventarisierung „automatisch“ (von Hand angelegte: „keine“) | ja |
| SAP-System | SAP Package Bereitstellung, auch die Zuordnung zur Checkliste; dazu die SIDs aus der Anwendung SAP. Umbenennen ändert die Punkte der Checklisten, nicht die SID in der Anwendung SAP | nein |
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
- **Änderungsprotokoll**: Ergänzen, Umbenennen und Entfernen stehen mit Liste und
  Werten darin, z. B. „Vorschlagsliste umbenennen – Mandant: Alt → Neu“; über 200 Zeichen endet
  das Ziel mit „…“. Änderungen per API stehen weiter mit Methode und Adresse darin.
