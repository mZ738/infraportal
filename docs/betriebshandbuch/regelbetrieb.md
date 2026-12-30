# Regelbetrieb

Was im laufenden Betrieb regelmäßig zu tun ist. Das Portal erledigt das meiste selbst; die Arbeit
des Betriebs besteht darin, nachzusehen, dass es das tut, und die wenigen Dinge zu erledigen, die
außerhalb des Portals liegen. Die Befehle je Variante stehen in Teil B (Docker) und Teil C
(Windows).

## Was das Portal selbst erledigt

| Aufgabe | Takt | Einstellen unter |
|---|---|---|
| Backup der Datenbank, mit Integritätsprüfung; 14 Backups bleiben | alle 24 Stunden | Verwaltung → Betrieb, Abschnitt „Backup“ |
| Aufräumen alter Einträge (Änderungsprotokoll, Verläufe) | regelmäßig | Verwaltung → Betrieb, Abschnitt „Aufbewahrung“, und je Anwendung |
| Abrufe aus angebundenen Systemen | je Anwendung | Seite der Anwendung in der Verwaltung |
| Konfiguration von Prometheus und Alertmanager schreiben | bei jeder Änderung | Anwendung Monitoring, Seite „Zustand“ |
| Benachrichtigungen und Alarme | sobald fällig | Anwendung Monitoring, Verwaltung → Benachrichtigungen |
| Sitzungen nach Leerlauf und Höchstdauer beenden | laufend | Verwaltung → Anmeldung und Sicherheit, Abschnitt „Sitzungen und Konten“ |

Den letzten Lauf der regelmäßigen Aufgaben zeigt die Seite **Info** unter „Letzte Läufe“.

## Täglich

- **Alarme ansehen.** Die Ziele des Monitorings (E-Mail, Teams, Webhook) bekommen sie von selbst;
  die Anwendung Monitoring zeigt den Stand. Der Alarm „Prometheus erreicht das Portal nicht“
  betrifft das Portal selbst.
- **Lebenszeichen.** Bleibt das tägliche Lebenszeichen des Monitorings aus, läuft der Versand
  nicht: Kapitel „Störungsbehebung“.

Ein Ausfall des Portals fällt dem Portal selbst nicht auf. Wer Verfügbarkeit zusichert, lässt
`https://<Portal>/healthz` von außen prüfen (Betreiberblatt, „Überwachung“).

## Wöchentlich

- **Seite Info** ansehen: letzter Lauf des Backups ohne Fehler, Hinweis auf eine veraltete SQLite,
  Größe der Datenbank.
- **Kopie der Backups** prüfen: Liegt das Backup von gestern am zweiten Ort (Freigabe, Sicherung
  des Hosts)? Der Job, der kopiert, gehört nicht zum Portal und meldet sich dort nicht.
- **Verwaltung → Team fehlt** durchsehen, wenn mit Teams gearbeitet wird.

## Monatlich

- **Updates.** Neue Version des Portals prüfen und einplanen (Abschnitt „Updates einspielen“).
  Unter Docker dazu die Updates des Hosts, unter Windows die Windows-Updates.
- **Benutzer.** Unter **Verwaltung → Benutzer** Konten ohne Bedarf sperren oder löschen, Admins
  zählen, unter **Verwaltung → Berechtigungen** die Rollen je Anwendung durchsehen.
- **Änderungsprotokoll** (**Verwaltung → Änderungsprotokoll**) stichprobenhaft durchsehen:
  geänderte Einstellungen, neue Admins, Importe.
- **Platz.** Freier Platz auf dem Datenträger der Datenbank und der Backups.

## Vierteljährlich und jährlich

- **Ablaufende Zugänge.** Zugriffstoken für Azure DevOps, Passwörter der Lesekonten,
  Zertifikat des Portals. Die Anwendung „Lizenzen und Zugänge“ kann solche Fristen führen und
  melden; das Zertifikat des Portals lässt sich im Zertifikatsinventar und in der Überwachung der
  Adressen führen.
- **Wiederherstellungstest.** Ein Backup auf einer Testinstanz einspielen, wie im Kapitel
  „Notfall und Wiederanlauf“ beschrieben, und Datum, Dauer und Ergebnis im Betreiberblatt
  festhalten. Ein Backup, das nie zurückgespielt wurde, ist nicht geprüft.
- **Betreiberblatt** durchgehen: Ansprechpartner, Ablageorte, Freischaltungen.
- **Softwareliste** der laufenden Version (Anhang) zur Kenntnis nehmen, wenn die
  Informationssicherheit eine Freigabe je Version verlangt.

## Updates einspielen

1. **Lesen**, was sich ändert: Im Portal zeigt **Mehr → Info** die laufende Version und führt
   über „Release-Notizen“ zu den Änderungen jeder Version. Die Notizen der neuen Version stehen
   beim Release des Pakets. Auf Abschnitte achten, die einen Handgriff verlangen.
2. **Testen**, wo es eine Testinstanz gibt: dort zuerst einspielen.
3. **Ankündigen**: Ein Update unterbricht das Portal kurz. Im Monitoring für die Dauer eine
   Wartung eintragen, damit das Update keine Alarme auslöst; das automatische Update unter Windows
   schaltet den Alarm des Portals selbst stumm.
4. **Einspielen** nach dem Kapitel „Installation und Update“ der eigenen Variante. Die Sicherung
   vor dem Update gehört dazu: Unter Windows macht sie der Installer, unter Docker ist sie ein
   eigener Befehl.
5. **Prüfen**: `healthz`, Anmeldung, Seite Info (Version, Schema), ein Blick in jede genutzte
   Anwendung. Das Änderungsprotokoll zeigt „Backup vor Update“ und „Update x → y“.
6. **Zurück**, wenn nötig: Portal anhalten, die Sicherung „vor-update“ einspielen, erst dann die
   bisherige Version installieren (Windows mit `-SkipBackup`). Ohne diese Sicherung startet eine
   ältere Version nicht, wenn das Update das Schema der Datenbank erhöht hat; in umgekehrter
   Reihenfolge bricht der Installer unter Windows ab. Die Schritte stehen im Kapitel
   „Installation und Update“ der eigenen Variante.

Sicherheitskorrekturen des Portals nennt der CHANGELOG als solche; sie sollten nicht bis zum
nächsten Wartungsfenster warten. Meldeweg für Lücken: `SECURITY.md` im Repository.

## Benutzer und Berechtigungen

Anlegen, Rollen, Sperren, Teams und die Anmeldung mit dem AD-Konto beschreibt das Kapitel
„Betrieb“. Für den Regelbetrieb gilt:

- Neue Benutzer bekommen die Rollen, die sie brauchen, je Anwendung; „Admin“ nur, wer die
  Verwaltung braucht.
- Wer geht, wird gesperrt oder gelöscht; seine Sitzungen enden damit sofort. Mit der Anmeldung
  über das AD-Konto folgt das Portal dem AD: Ein dort gesperrtes Konto kommt nicht mehr hinein.
- Mindestens zwei Admins führen, davon einer mit lokaler Anmeldung, damit ein Ausfall des AD
  niemanden aussperrt.

## Änderungen an Einstellungen und Anbindungen

Jede Änderung unter **Verwaltung** gilt sofort und steht im Änderungsprotokoll. Vor einer Änderung
an einer Anbindung (Konto, Adresse, Token) den alten Wert kennen oder notieren, soweit er kein
Geheimnis ist: Geheimnisse zeigt das Portal nach dem Speichern nicht wieder an. Nach der Änderung
die Verbindung prüfen, wo die Seite eine Prüfung anbietet.
