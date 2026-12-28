# Rollen und Zuständigkeiten

## Rollen im Betrieb

Der Betrieb des Portals verteilt sich auf wenige Rollen. In einer kleinen Umgebung nimmt eine
Person mehrere wahr; festgelegt sein sollte trotzdem, wer es ist und wer vertritt.

| Rolle | Aufgaben | Braucht |
|---|---|---|
| Betrieb des Servers | Installation, Update, Zertifikat, Sicherung wegkopieren, Wiederanlauf, Protokolle | Administrator auf dem Server bzw. Zugriff auf den Docker-Host |
| Admin im Portal | Benutzer und Rollen, Einstellungen, Anbindungen, Anwendungen ein- und ausschalten, Änderungsprotokoll durchsehen | Rolle „Admin“ im Portal |
| Fachverantwortliche je Anwendung | Inhalte der Anwendung, Rollen der Benutzer in der Anwendung, Teams | Rolle „Benutzer“ in der Anwendung, für Einstellungen ein Admin |
| Informationssicherheit | Freigabe von Anbindungen und Konten, Durchsicht von Änderungsprotokoll und Softwareliste, Meldeweg für Lücken | lesender Zugriff, Änderungsprotokoll |
| Betreiber der angebundenen Systeme | Konten und Rechte in AD, Azure DevOps, Mailserver und weiteren Systemen, die das Portal nutzt | – |

Die Rollen **im Portal** (Admin, Benutzer, Nur-Lesen, je Anwendung abweichend) beschreibt das
Kapitel „Betrieb“, Abschnitt „Benutzer und Rollen“.

## Trennung der Aufgaben

- Admins im Portal brauchen keinen Zugriff auf den Server, und der Betrieb des Servers braucht
  keine Admin-Rolle im Portal. Die Befehle auf dem Server (`create-user`, `set-password`,
  `set-role`) können allerdings Benutzer anlegen und Rollen setzen: Wer auf den Server kommt, kann
  sich zum Admin machen. Der Zugang zum Server ist entsprechend zu schützen.
- Jede Änderung im Portal steht mit Benutzer und Zeit im Änderungsprotokoll
  (**Verwaltung → Änderungsprotokoll**). Von den Befehlen auf dem Server tragen sich dort nur
  die Sicherung vor einem Update, der Versionswechsel und der Import aus einer CSV ein (Benutzer
  `System`); die Benutzerbefehle (`create-user`, `set-password`, `set-role`, `delete-user`)
  hinterlassen dort keinen Eintrag. Wer sie nutzt, hält das selbst fest.
- Die Schlüsseldatei `portal.key` und die Backups zusammen genügen, um alle gespeicherten
  Passwörter und Tokens zu lesen. Beides getrennt aufbewahren und den Zugriff auf beides nicht
  derselben Rolle allein geben, wo die Größe der Umgebung das zulässt.

## Betreiberblatt

Die folgenden Angaben kennt nur der Betreiber. Sie gehören ausgefüllt zur Dokumentation des
Betriebs, nicht in das Repository des Portals. Passwörter und Tokens stehen nicht auf dem Blatt,
nur der Ort, an dem sie abgelegt sind.

### Installation

| Angabe | Wert |
|---|---|
| Variante (Docker oder Windows Server mit IIS) | |
| Adresse des Portals | |
| Server bzw. Docker-Host | |
| Umgebung (Produktion, Test) und Adresse der Testinstanz | |
| Zertifikat: ausstellende Stelle, Ablaufdatum, wer es erneuert | |
| Reverse Proxy (nur Docker): Produkt und wer ihn betreibt | |
| Konto des Diensts (Windows: „LOKALER DIENST“ oder gMSA) | |
| Eingeschaltete Anwendungen | |

### Ansprechpartner

| Rolle | Name, Vertretung, Erreichbarkeit |
|---|---|
| Betrieb des Servers | |
| Admin im Portal | |
| Informationssicherheit | |
| Fachverantwortliche je Anwendung | |
| Betreiber AD | |
| Betreiber Azure DevOps | |
| Betreiber Mailserver | |

### Sicherung und Wiederanlauf

| Angabe | Wert |
|---|---|
| Ordner der Backups des Portals (`BACKUP_DIR`) | |
| Wohin die Backups zusätzlich kopiert werden, wie oft und durch welchen Job | |
| Aufbewahrung der Kopien | |
| Ablageort der Schlüsseldatei `portal.key` (getrennt von den Backups) | |
| Ablageort der Sicherung von `portal.env` (Docker: auch `.env`, `docker-compose.yml`) | |
| Ablageort des Installationspakets der laufenden Version | |
| Höchster tragbarer Datenverlust (RPO) | |
| Höchste tragbare Ausfallzeit (RTO) | |
| Letzter Wiederherstellungstest: Datum, Ergebnis, Dauer | |

### Änderungen und Wartung

| Angabe | Wert |
|---|---|
| Wartungsfenster für Updates | |
| Wer ein Update freigibt | |
| Wie Benutzer über Wartung informiert werden | |
| Wo Updates vorab geprüft werden (Testinstanz) | |

### Anbindungen

| Anbindung | Konto (ohne Passwort), Ablageort der Zugangsdaten, zuständig |
|---|---|
| AD-Zugang (Lesekonto) | |
| Azure DevOps (Zugriffstoken, Ablaufdatum) | |
| Mailserver | |
| Zugang zu Windows-Servern | |
| Zugang zu Linux-Servern (SSH) | |
| Weitere (Security Center, Automic, Freigaben) | |
| Freischaltungen in der Firewall (Ziel, Port) | |

### Überwachung

| Angabe | Wert |
|---|---|
| Wer Alarme des Monitorings erhält (Ziele) | |
| Wer außerhalb des Portals prüft, ob das Portal läuft (`/healthz`) | |
| Wohin die Protokolle weitergeleitet werden, falls zentral gesammelt wird | |
