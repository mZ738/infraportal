# Außerbetriebnahme

Wird das Portal abgelöst oder eine Instanz endgültig entfernt, bleiben ohne diese Schritte Konten,
Freischaltungen und Kopien der Daten zurück.

## Vorher

1. **Daten sichern oder übergeben.** Was aufbewahrt werden muss, entscheidet der Betreiber. Die
   Anwendungen exportieren viele ihrer Listen als CSV; die vollständigen Daten enthält ein letztes
   Backup (`infraportal backup`). Die Repositories der Anwendung Git lassen sich mit `git clone`
   abholen, die Dokumente der Anwendung Dokumentation liegen im Ordner aus `DOCS_ROOT` und bleiben
   dort.
2. **Benutzer und angebundene Stellen informieren.** Skripte, die an die API melden, abschalten.
3. **Benachrichtigungen beenden:** Ziele im Monitoring entfernen, damit beim Abbau keine Alarme
   hinausgehen.

## Abbau

1. Portal entfernen: Kapitel „Betriebsaufgaben“ der eigenen Variante, Abschnitt „Entfernen“. Erst
   mit `-RemoveData` (Windows) bzw. `down -v` (Docker) sind Datenbank, Schlüsseldatei und die
   lokalen Backups gelöscht.
2. **Kopien löschen,** die außerhalb liegen: Backups am zweiten Ablageort, die getrennt
   abgelegte Schlüsseldatei, Sicherungen von `portal.env`, entpackte Pakete. Backups enthalten
   Passwort-Hashes und Zertifikate; zusammen mit der Schlüsseldatei auch die Passwörter und Tokens
   der Anbindungen. Solange eine Aufbewahrung verlangt ist, Backup und Schlüsseldatei weiter
   getrennt halten.

## Danach

- **Konten und Tokens zurückziehen,** die nur das Portal genutzt hat: AD-Lesekonto, Zugriffstoken
  für Azure DevOps, Konten für WinRM und SSH samt dem öffentlichen SSH-Schlüssel des Portals auf
  den Linux-Servern, Lesekonten der Freigaben, Konto am Mailserver, Zugänge zu weiteren Systemen.
  Ein gMSA des Diensts löschen.
- **Freischaltungen** in der Firewall zurücknehmen (Betreiberblatt, „Anbindungen“).
- **DNS-Eintrag** und **Zertifikat** des Portals entfernen bzw. widerrufen; beim Reverse Proxy den
  Eingang entfernen.
- Unter Windows bleiben IIS, URL Rewrite und ARR installiert. Wer sie nicht mehr braucht, entfernt
  sie über die Windows-Features bzw. „Programme und Features“.
- Betreiberblatt abschließen: Datum der Außerbetriebnahme, wo das letzte Backup liegt und bis wann
  es aufbewahrt wird.
