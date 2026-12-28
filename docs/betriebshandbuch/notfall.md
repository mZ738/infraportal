# Notfall und Wiederanlauf

Dieses Kapitel gilt, wenn das Portal nicht mehr durch die Handgriffe aus „Störungsbehebung“ in
Gang kommt: Server oder Host verloren, Datenbank beschädigt, Daten versehentlich gelöscht.

## Einordnung

Das Portal ist ein Werkzeug der Verwaltung. Fällt es aus, laufen die verwalteten Systeme weiter:
Server, Zertifikate, Firewalls, AD und Azure DevOps hängen nicht vom Portal ab.

| Fällt aus | Folge |
|---|---|
| Portal | keine Anmeldung, keine Seiten, keine API. Skripte, die an die API melden, scheitern und sollten später wiederholen. |
| Portal, während das Monitoring-Bündel läuft | Prometheus meldet „Prometheus erreicht das Portal nicht“; die übrigen Alarme sind solange unterdrückt. |
| ganzer Server bzw. Host | auch das Monitoring und sein Versand stehen. Es kommt **kein** Alarm: Diesen Fall bemerkt nur eine Prüfung von außen. |
| angebundenes System (AD, Mailserver, Azure DevOps) | Das Portal läuft; betroffen sind die Funktionen, die das System brauchen. Mit AD-Anmeldung melden sich nur lokale Admins an. |

Wie lange der Ausfall tragbar ist (RTO) und wie viel Verlust an Daten (RPO), legt der Betreiber
fest und trägt es im Betreiberblatt ein. Technisch gilt: Mit dem täglichen Backup gehen im
schlimmsten Fall die Änderungen eines Tages verloren; wer weniger tragen kann, verkürzt den
Abstand unter **Verwaltung → Betrieb**, Abschnitt „Backup“.

## Was für den Wiederanlauf bereitliegen muss

| Was | Woher | Ohne das |
|---|---|---|
| Backup der Datenbank (`portal-<Zeit>.sqlite3`), dazu `portal-<Zeit>-git.zip`, falls vorhanden | zweiter Ablageort der Backups | sind alle Daten verloren |
| Schlüsseldatei `portal.key` | getrennter Ablageort | sind alle Passwörter und Tokens der Anbindungen neu einzugeben |
| Installationspaket bzw. Image der Version des Backups oder einer neueren | Ablage des Betreibers, Release | lässt sich das Backup nicht einspielen, wenn nur eine ältere Version vorliegt |
| `portal.env`; Docker: auch `.env` und `docker-compose.yml`; Windows: ggf. `install.config.psd1` | Sicherung der Konfiguration | sind die Start-Werte neu zu setzen |
| Zertifikat mit privatem Schlüssel | Zertifikatsverwaltung des Betreibers | ist ein neues Zertifikat auszustellen |
| Betreiberblatt | Dokumentation des Betreibers | fehlen Ansprechpartner, Ablageorte und Freischaltungen |
| dieses Handbuch | liegt im Portal; für den Notfall eine Kopie außerhalb des Portals ablegen | – |

Alle Ablageorte dürfen nicht auf dem Server des Portals selbst liegen.

## Fälle

### Der Server bzw. Host ist verloren

Neu aufbauen und das Backup einspielen: Kapitel „Betriebsaufgaben“ der eigenen Variante,
Abschnitt „Wiederanlauf auf einem neuen Host“ bzw. „… Server“. Danach die Prüfung unten.

### Die Datenbank ist beschädigt

Anzeichen: Das Portal startet nicht oder antwortet mit Fehlern, das Protokoll nennt einen
Datenbankfehler, `healthz` liefert nicht `200`.

1. Portal anhalten.
2. Die beschädigte Datei samt `-wal` und `-shm` zur Seite legen, nicht löschen: Sie ist der
   einzige Stand mit den Änderungen seit dem letzten Backup.
3. Das letzte Backup einspielen (Kapitel „Betriebsaufgaben“, „Wiederherstellen“). Jedes Backup hat
   beim Schreiben eine Integritätsprüfung bestanden.
4. Starten und prüfen.

### Daten wurden versehentlich gelöscht oder falsch geändert

Das Änderungsprotokoll zeigt, wer wann was geändert hat. Einzelne Einträge lassen sich nicht aus
einem Backup zurückholen; eingespielt wird immer die ganze Datenbank. Zwei Wege:

- Das Backup auf einer **Testinstanz** einspielen, die Daten dort ablesen und im Portal von Hand
  nachtragen. Die laufenden Daten bleiben.
- Das Backup **zurückspielen**. Alle Änderungen aller Benutzer seit diesem Backup sind dann weg.

### Die Schlüsseldatei ist verloren

Das Portal läuft und die Anmeldung geht. Unter **Verwaltung** steht „Secrets nicht lesbar, bitte
neu eingeben“ mit den Namen: Passwörter und Tokens der Anbindungen neu eintragen. Die dann geltende
Schlüsseldatei danach sichern.

### Kein Admin kommt mehr hinein

Auf dem Server: `infraportal set-password <name>` oder `infraportal set-role <name> admin`
(Kapitel „Betrieb“, Abschnitt „Befehle“). Dafür genügt der Zugang zum Server.

### Verdacht auf unbefugten Zugriff

1. Sitzungen beenden: **Verwaltung → Sitzungen**; betroffene Konten sperren.
2. Zugangsdaten tauschen, die das Portal gespeichert hat oder die jemand gesehen haben kann:
   API-Tokens (**Verwaltung → Anmeldung und Sicherheit**), Konten und Tokens unter
   **Verwaltung → Anbindungen**. Wurden Backups **und** Schlüsseldatei abgegriffen, gelten alle
   dort gespeicherten Passwörter und Tokens als bekannt; die Backups enthalten außerdem
   Passwort-Hashes der lokalen Benutzer.
3. Änderungsprotokoll und Protokolle sichern, bevor ihre Aufbewahrung sie entfernt.
4. Die Informationssicherheit des Betreibers einbeziehen (Betreiberblatt). Eine Lücke im Portal
   selbst wird nach `SECURITY.md` im Repository gemeldet.

## Nach einem Wiederanlauf prüfen

1. `healthz` antwortet mit `200`; die Adresse des Portals ist von einem Arbeitsplatz erreichbar,
   ohne Zertifikatswarnung.
2. Anmeldung als Admin. Seite **Info**: Version, Schema, Größe der Datenbank und die
   Anbindungen passen.
3. **Verwaltung** zeigt keinen Hinweis auf nicht lesbare Secrets und keine überholten Zeilen aus
   `portal.env`.
4. Je genutzter Anwendung ein Blick: Die Daten bis zum Zeitpunkt des Backups sind da.
5. Anwendung Monitoring, Seite „Zustand“: Prometheus und Alertmanager laufen; eine Testnachricht
   an ein Ziel kommt an.
6. Ein Backup von Hand anstoßen: Es wird geschrieben, und der Kopierjob zum zweiten Ort läuft
   wieder.
7. Skripte und Systeme, die an die API melden, erreichen das Portal wieder.
8. Benutzer informieren: Was seit dem Zeitpunkt des Backups eingegeben wurde, fehlt und ist
   nachzutragen.

## Wiederherstellungstest

Der Test beweist, dass Backup, Schlüsseldatei, Paket und Anleitung zusammen genügen. Er läuft auf
einer eigenen Instanz, nie auf der produktiven:

1. Eine Testinstanz aufsetzen (unter Windows: Kapitel „Installation und Update unter Windows“,
   „Mehrere Instanzen auf einem Server“, besser ein eigener Server).
2. Backup und Schlüsseldatei vom zweiten Ablageort holen, nicht vom produktiven Server.
3. Einspielen und prüfen wie oben, Schritte 1 bis 4.
4. Auf der Testinstanz die Benachrichtigungen und Abrufe ausschalten oder die Ziele entfernen:
   Sie arbeitet sonst mit den echten Anbindungen und verschickt echte Nachrichten.
5. Datum, Dauer und Ergebnis im Betreiberblatt festhalten, die Testinstanz samt Daten entfernen.
