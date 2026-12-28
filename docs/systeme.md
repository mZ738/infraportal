# Server / Systeme

Anwendung unter `/systems/` (seit 1.30.0, bis 1.32.0 unter dem Namen „Systeme“): je Server das Betriebssystem, der Patchstand, die Adressen
und die installierten Anwendungen mit Version. Die Daten kommen auf zwei Wegen: Das Portal fragt
die Server selbst ab (seit 1.36.0, „Inventarisierung durch das Portal“ unten), oder ein Skript
sendet sie über die [API](api.md).

Seit 1.33.0 ist die Anwendung außerdem die Liste aller Systeme, auf die das Firewall-Management
verweist, seit 1.34.0 auch das Zertifikatsinventar; der Name eines Systems ist der vollständige
Name (FQDN).

## Inventarisierung durch das Portal (seit 1.36.0)

- **Was:** Das Portal verbindet sich über WinRM (PowerShell-Remoting) mit jedem System, dessen
  Inventarisierung auf „automatisch“ steht, und führt dort denselben Abfrageblock aus wie das
  Sammelskript (`src/infraportal/systems/abfrage.ps1`). Systeme auf „extern“ oder „keine“ fragt es
  nicht ab.
- **Einschalten:** Verwaltung → Server / Systeme → „Inventarisierung durch das Portal“. Konto
  (`DOMÄNE\benutzer` oder `benutzer@domäne`), Passwort, Anmeldeverfahren (Negotiate, NTLM,
  Kerberos), HTTPS (Port 5986) oder HTTP (5985) und Prüfung des Server-Zertifikats stehen seit
  3.36.0 unter Verwaltung → Anbindungen → „Zugang zu Windows-Servern“.
- **Zeitplan:** Ein Lauf alle 15 Minuten nimmt die fälligen Systeme, je System im eingestellten
  Abstand (Vorgabe 24 Stunden). Nach einem Fehler versucht das Portal es im selben Abstand weiter;
  hält der Fehler 7 Tage an, pausiert es das System und versucht es nur noch alle 30 Tage. Eine
  Pause endet mit der nächsten erfolgreichen Abfrage. „Kein Konto hinterlegt“ und „Adresse nicht
  erlaubt“ sind Fragen der Einstellung und führen nie zur Pause. Ein Lauf fragt höchstens so
  viele Server zugleich ab wie unter „Gleichzeitige Abfragen“ eingestellt (seit 2.5.0, 1 bis 8,
  Vorgabe 4; 1 = einer nach dem anderen).
- **Erlaubte Adressen:** wie bei der Überwachung der Zertifikate nur private Adressen, dazu die
  unter „Zusätzlich erlaubte Netze“ eingetragenen. Soll das Portal seinen eigenen Rechner abfragen
  und löst dessen Name auf `127.0.0.1` auf, gehört `127.0.0.1/32` dorthin.
- **Status am System:** „Letzte Abfrage durch das Portal“ mit Ergebnis, Zeitpunkt, Grund und
  gekürzter Meldung, „schlägt fehl seit“, „pausiert seit“ und „zuletzt erfolgreich“. Die Übersicht
  zeigt fehlgeschlagene Systeme an der Spalte „Inventarisierung“ und hat dafür einen Filter.
  Seit 3.1.0 filtert sie außerdem nach der Art der Inventarisierung („automatisch“, „extern“,
  „keine“); der CSV-Export folgt dem Filter. „Fehlgeschlagen“ gilt nur für Server auf
  „automatisch“.
- **Gründe:**

  | Grund | Bedeutung |
  |---|---|
  | Kein Konto hinterlegt | Konto oder Passwort fehlt unter Verwaltung |
  | Name nicht auflösbar | Das DNS kennt den Namen des Systems nicht |
  | Adresse nicht erlaubt | Der Name zeigt auf eine öffentliche oder gesperrte Adresse |
  | Nicht erreichbar | Keine Verbindung zum WinRM-Port |
  | Zeitüberschreitung | Verbindung oder Antwort bleibt aus (auch: Port durch eine Firewall verworfen) |
  | Zertifikat des Servers abgelehnt | HTTPS mit einem Zertifikat, dem der Rechner des Portals nicht vertraut |
  | Anmeldung abgelehnt | Konto oder Passwort falsch, Konto gesperrt |
  | Keine Berechtigung | Anmeldung gelingt, das Konto darf die Abfrage nicht ausführen |
  | Abfrage fehlgeschlagen | Fehler im Abfrageblock oder ungültige Ausgabe |

- **Jetzt abfragen:** Admins fragen auf der Seite eines Systems sofort ab, in der Übersicht alle
  fälligen Systeme im Hintergrund.

### Was erfasst wird (seit 1.37.0 auch Hardware, Datenträger, Patchstand, Dienste)

| Angabe | Quelle | ohne Adminrechte |
|---|---|---|
| Betriebssystem, Version (z. B. 24H2), Build und Revision | WMI, sonst Registry | ja |
| Letztes Update | `Get-HotFix` (WMI) | nein |
| Letzter Neustart | WMI | nein |
| Neustart ausstehend | Registry (Windows Update, Komponentenwartung) | ja |
| Prozessor, logische Prozessoren | Registry, .NET | ja |
| Kerne | WMI | nein |
| Arbeitsspeicher | .NET | ja |
| Feste Laufwerke mit Größe und frei | .NET | ja |
| Größe ausgewählter Ordner (seit 2.11.0) | .NET | soweit das Konto die Ordner lesen darf |
| Installierte Software | Registry | ja |
| Adressen mit Präfix | `Get-NetIPAddress`, sonst .NET | ja |
| Dienste mit Starttyp und Konto | Registry | ja |
| Laufstatus der Dienste | Dienststeuerung | nein |
| Zertifikate im Computer-Speicher (My, WebHosting) mit SHA-256 (seit 1.38.0) | Zertifikatsspeicher | ja |
| Programmpfad der Dienste (seit 1.38.0) | Registry | ja |
| Start eines Dienstes über einen Auslöser (seit 2.15.0) | Registry (`TriggerInfo`) | ja |
| SHA-1-Fingerabdruck der Zertifikate (seit 2.15.0) | Zertifikatsspeicher | ja |
| Geplante Aufgaben außerhalb von `\Microsoft\` (seit 2.15.0) | Aufgabenplanung (COM) | nein |
| Verlauf der Aufgaben: je Aufgabe die letzten 20 Läufe aus 14 Tagen mit Ergebnis (seit 3.1.0) | Ereignisprotokoll `Microsoft-Windows-TaskScheduler/Operational` (Ereignisse 201, 101, 203) | nein |
| Unerwartete Neustarts der letzten 7 Tage, Ereignis 41 und 6008 (seit 2.15.0) | Systemprotokoll | nein |
| IIS-Sites mit Bindungen und gebundenem Zertifikat (seit 2.15.0) | `Microsoft.Web.Administration` | nein |
| Bereitgestellte Updates aus dem Client des Configuration Manager (seit 3.59.0) | WMI des Clients (`root\ccm\ClientSDK`) | nein |
| Bewertung aller Updates durch den Client (seit 3.59.0, für die Patch-Suche) | WMI des Clients (`root\ccm\SoftwareUpdates\UpdatesStore`) | nein |
| Installierte Patches (seit 3.59.0, für die Patch-Suche) | `Get-HotFix` (WMI) | nein |
| Defender: Modus, Echtzeitschutz, Stand der Signaturen (seit 2.15.0) | `Get-MpComputerStatus` (CIM), sonst Registry | ja, aus der Registry |
| CPU-Auslastung: Zähler der Leerlaufzeit (seit 3.60.0) | Leistungsindikator `Processor(_Total)\% Processor Time`, sonst WMI (`Win32_PerfRawData_PerfOS_Processor`) | gemessen (Windows Server, Konto nur in „Remoteverwaltungsbenutzer“): Der Zähler bleibt leer, der Arbeitsspeicher kommt. Nach Aufnahme in die Gruppe „Leistungsüberwachungsbenutzer“ (SID `S-1-5-32-558`) liefert der nächste kurze Lauf den Zähler, der übernächste die Auslastung. Administratorrechte braucht es dafür nicht |
| Verfügbarer Arbeitsspeicher (seit 3.60.0) | .NET (`ComputerInfo`) | ja |
| Laufzeiten PHP, Java, .NET, .NET Framework (seit 3.72.0, nur im langen Lauf) | Registry, Versionsangabe der Dateien, Datei `release`, Ordnernamen; siehe „Laufzeiten“ | ja, aber ohne die IIS-Konfiguration und ohne die Pfade laufender Prozesse |

**Zertifikate auf dem Server** (seit 1.38.0) gleicht das Portal über den SHA-256-Fingerabdruck
mit dem Zertifikatsinventar ab. Seit 2.17.0 lassen sich die, die das Inventar nicht kennt, auf
der Seite des Servers auswählen und übernehmen: je Zertifikat der Prüfdialog wie beim Hochladen,
vorausgefüllt mit dem Server. Dafür meldet die Abfrage zu Zertifikaten mit privatem Schlüssel
das Zertifikat selbst (nie den Schlüssel). Die Übersicht filtert Systeme mit Zertifikaten, die nicht im
Inventar stehen; gezählt werden nur solche mit privatem Schlüssel, weil ein Zertifikat ohne
Schlüssel meist ein Zwischen- oder Fremdzertifikat ist, das kein Dienst ausliefert. Umgekehrt
nennt die Seite eines Zertifikats, auf welchen Systemen es liegt.

**Dienste** zeigt die Seite eines Systems seit 1.38.0 standardmäßig ohne Windows-eigene: Das sind
Dienste, deren Programm im Windows-Ordner liegt (`%SystemRoot%`, `C:\Windows`), dazu Defender,
Media Player und Edge. Gemessen an Windows Server 2025: 211 von 222 Diensten liegen im
Windows-Ordner. Dienste von Windows-Rollen (z. B. IIS `W3SVC`) liegen ebenfalls dort und gelten
damit als Windows-Dienst.

Die Belegung jedes Laufwerks wird bei jeder Abfrage gespeichert und so lange aufbewahrt wie der
Verlauf (`SYSTEMS_HISTORY_DAYS`). Die Übersicht hebt Systeme mit einem Laufwerk ab 90 % hervor und
filtert danach. Eine neue Revision steht im Verlauf als Änderung des Betriebssystems; die erste
Revision nach dem Update auf 1.37.0 zählt nicht als Änderung.

### Rechte des Kontos

Gemessen an Windows Server 2025 mit einem lokalen Konto:

| Teil der Abfrage | nur „Remoteverwaltungsbenutzer“ | Administrator |
|---|---|---|
| Anmeldung über WinRM | ja | ja |
| Betriebssystem, Version, Build (Registry) | ja | ja |
| Installierte Software (Registry) | ja | ja |
| Adressen mit Präfix (.NET statt `Get-NetIPAddress`) | ja | ja |
| Letztes Update (`Get-HotFix`, WMI) | nein | ja |
| Letzter Neustart (WMI) | nein | ja |
| Domäne für den FQDN | ja (.NET) | ja (WMI) |
| Hardware ohne Kerne, Laufwerke, Patchstand, Dienste ohne Status (seit 1.37.0) | ja | ja |
| Kerne, Laufstatus der Dienste | nein | ja |

Seit 2.15.0, gemessen an Windows Server 2025 mit demselben Konto:

| Teil der Abfrage | nur „Remoteverwaltungsbenutzer“ | Administrator |
|---|---|---|
| Geplante Aufgaben | nein: Aufgaben anderer Konten sind unsichtbar (144 von 202, keine außerhalb von `\Microsoft\`) | ja |
| Systemprotokoll | nein (`UnauthorizedAccessException`) | ja |
| IIS-Konfiguration | nein: `ServerManager` liefert ohne Fehler keine Sites | ja |
| Defender über CIM | nein | ja |
| Defender aus der Registry | ja | ja |
| Auslöser der Dienste, Fingerabdruck der Zertifikate | ja | ja |

Damit ein Server ohne diese Rechte nicht gesund aussieht, meldet der Block Aufgaben,
Systemprotokoll und IIS ohne Administratorrechte gar nicht und nennt sie in `missing`. Die Seite
des Servers zeigt dann „nicht gemeldet“ und „Nicht gelesen“.

Fehlt etwas, ist die Abfrage trotzdem erfolgreich; am System steht etwa „Ohne: letzter Neustart,
letztes Update (nicht lesbar)“ (bis 2.14.0 „keine WMI-Rechte“, in 2.15.0 „fehlende Rechte“). Die WMI-Rechte lassen sich auch ohne Administratorrechte vergeben
(Namespace `root\cimv2`, „Konto aktivieren“ und „Remoteaktivierung“); das ist nicht geprüft.

Das Recht „Als Batchauftrag anmelden“ spielt für die Abfrage durch das Portal keine Rolle: Das
Portal meldet sich über das Netz an. Es zählt nur, wenn das Sammelskript als geplante Aufgabe läuft.

**Nicht geprüft:** ein Konto in einer Domäne und die Anmeldung mit Kerberos; das Portal unter
Docker mit NTLM gegen einen echten Server (geprüft ist der Weg von einem Windows-Rechner aus).

### Ordnergrößen (seit 2.11.0)

Verwaltung → Server / Systeme, „Ordner, deren Größe abgefragt wird“: ein Ordner pro Zeile, etwa
`C:\Temp`. Die Abfrage zählt auf jedem Server alle Dateien des Ordners samt Unterordnern;
die Seite eines Servers zeigt Größe und Zahl der Dateien im Abschnitt „Ordnergrößen“. Die Liste
gilt für alle Server; ein Ordner, den es auf einem Server nicht gibt, steht dort als „nicht
vorhanden“.

- Erlaubt sind lokale Ordner mit Laufwerksbuchstaben, höchstens 20. Kein ganzes Laufwerk, keine
  Freigabe (`\\server\…`), kein Komma und keine Anführungszeichen im Namen: Die Pfade gehen
  als Argumente in die PowerShell auf dem Server.
- Alle Ordner eines Servers zusammen haben 20 Sekunden; einstellbar unter „Zeit für die
  Ordnergrößen (Sekunden)“, 5 bis 600 (seit 2.12.0, in 2.11.0 fest 15). Jeder Ordner bekommt
  seinen Anteil an der Zeit; was die anderen nicht brauchen, geht in einem zweiten Durchgang an
  die Ordner, die nicht fertig wurden. Was bis zum Ende nicht gezählt ist, fehlt; die
  Größe steht dann als „mindestens“ mit dem Hinweis „unvollständig: Zeit abgelaufen“. Die
  Abfrage eines Servers dauert um höchstens diese Zeit länger.
- Anhalt: Auf einem Testserver brauchte ein Ordner mit 191.849 Dateien beim ersten Lauf
  28 Sekunden (rund 7.000 Dateien je Sekunde), bei den folgenden rund 7 Sekunden (27.000 je
  Sekunde), weil Windows die Verzeichnisse dann im Speicher hält. Es zählt die Zahl der
  Dateien, nicht ihre Größe.
- Unterordner, die das abfragende Konto nicht lesen darf, fehlen in der Summe („unvollständig:
  Teile nicht lesbar“). Einen Ordner, den das Konto gar nicht sehen darf, kann die Abfrage
  nicht von einem fehlenden unterscheiden.
- Verknüpfungen (Junctions, symbolische Links) folgt die Messung nicht.
- Gezeigt wird der Stand der letzten Abfrage; einen Verlauf gibt es nicht.
- Das Sammelskript bekommt die Ordner über `-FolderPath` und die Zeit über `-FolderSeconds`,
  nicht aus diesen Einstellungen.

## Linux-Server (seit 2.16.0)

Debian und die Red-Hat-Familie (RHEL, Rocky Linux, AlmaLinux, CentOS Stream, Oracle Linux)
fragt das Portal über SSH ab, in denselben zwei Wegen wie Windows: selbst (Inventarisierung
„automatisch“) oder über das Skript [linux-abfrage.py](../deploy/skripte/linux-abfrage.py) auf
einem Verwaltungsrechner, das die Daten an die API sendet. Beide führen auf dem Server denselben
Sammelteil aus ([linux-abfrage.sh](../deploy/skripte/linux-abfrage.sh), reines `sh`, liest nur).
Auf dem Server ist kein Python und kein Agent nötig.

### Was erfasst wird

| Angabe | Quelle |
|---|---|
| Betriebssystem, Version, Codename | `/etc/os-release` |
| Build | Kernel (`uname -r`) |
| Letzter Neustart | `/proc/uptime` |
| Letztes Update | jüngste Paketänderung (Debian: Dateilisten in `/var/lib/dpkg/info`, Red Hat: Installationszeit in rpm) |
| Neustart ausstehend | Debian: `/run/reboot-required`; Red Hat: `needs-restarting -r`, ohne das Werkzeug dieselbe Regel von Hand (Kernel, glibc, systemd und andere Kernpakete nach dem letzten Start installiert) |
| Prozessor, Kerne, logische Prozessoren, Arbeitsspeicher | `/proc/cpuinfo`, `lscpu`, `/proc/meminfo` |
| CPU-Auslastung (Zähler) und verfügbarer Arbeitsspeicher (seit 3.60.0) | `/proc/stat`, `/proc/meminfo` (`MemAvailable`) |
| Adressen mit Präfix | `ip -o addr` (global, ohne kurzlebige IPv6-Adressen und ohne Brücken von Containern) |
| Datenträger | `df -l` (lokale Dateisysteme), höchstens 64 |
| Pakete mit Version, Hersteller, Installationsdatum | `dpkg-query` bzw. `rpm -qa` |
| Dienste mit Zustand und Start | `systemctl` (ohne laufendes systemd fehlt der Teil) |
| Laufzeiten (seit 3.72.0): PHP aus den Paketen, Java aus den Dateien `release`, .NET aus den Ordnern unter `dotnet/shared`, dazu FPM-Pools, das Modul des Apache und ob Docker oder Podman vorhanden ist | Pakete, Dateien und Verzeichnisse; siehe „Laufzeiten“ |

Nicht erfasst: Zertifikate, geplante Aufgaben (cron, Timer), unerwartete Neustarts, Virenschutz.
Der Patch-Stand bleibt „nicht beurteilt“ wie bisher bei allem, was nicht Windows ist; nur ein
ausstehender Neustart wird gezeigt. Unter den Prüfungen zählen für Linux das Support-Ende und
**Dienste im Zustand `failed`**: Ein eingeschalteter Dienst, der nicht läuft (z. B. vom Typ
`oneshot`), ist unter Linux oft gewollt und zählt nicht.

### Rechte des Kontos

Gemessen an Debian 13, Debian 12, RHEL 8.10 und 9.9 (UBI), Rocky
Linux 9.9 und AlmaLinux 9.9 (auch mit systemd), je als root und als Konto ohne Rechte:

| Teil der Abfrage | Konto ohne besondere Rechte | root |
|---|---|---|
| Betriebssystem, Kernel, Neustart ausstehend, Hardware | ja | ja |
| Pakete mit Datum | ja | ja |
| Dienste mit Zustand | ja (nur die Benutzersitzungen anderer Konten fehlen) | ja |
| Datenträger, Adressen | ja | ja |

**Root und sudo sind nicht nötig.** Das Konto braucht eine Shell (`/bin/sh`) und die Anmeldung
mit einem Schlüssel.

### Konto anlegen

Auf jedem Linux-Server als root, für Debian und die Red-Hat-Familie gleich. `ssh-ed25519 AAAA…`
ist der öffentliche Schlüssel: für das Portal der aus Verwaltung → Anbindungen, „Zugang zu
Linux-Servern (SSH)“ (bis 3.35 unter Verwaltung → Server / Systeme), für das Skript der des Verwaltungsrechners.

```sh
useradd --create-home --shell /bin/sh --comment "Abfrage Infrastruktur-Portal" inventar
install -d -m 700 -o inventar -g inventar /home/inventar/.ssh
echo 'restrict,from="192.0.2.10" ssh-ed25519 AAAA... infraportal' > /home/inventar/.ssh/authorized_keys
chown inventar:inventar /home/inventar/.ssh/authorized_keys
chmod 600 /home/inventar/.ssh/authorized_keys
```

- `restrict` sperrt Weiterleitungen, Agent und Terminal (OpenSSH ab 7.2, also Debian 11 und
  RHEL 8 aufwärts); das Ausführen des Sammelteils bleibt erlaubt.
- `from=` lässt die Anmeldung nur von der Adresse des Portals bzw. des Verwaltungsrechners zu.
- `useradd` setzt kein Passwort: Eine Anmeldung mit Passwort ist nicht möglich.
- Das Heimverzeichnis gehört unter `/home`: Dort bekommt `.ssh` unter SELinux (RHEL) nach der
  Standardrichtlinie den passenden Kontext; unter `/var/lib` liest sshd `authorized_keys` dann
  nicht. Nicht gemessen (der Test lief in Containern ohne SELinux).
- Begrenzt sshd die Konten (`AllowUsers`, `AllowGroups`), dort `inventar` ergänzen.

### Abfrage durch das Portal

Verwaltung → Anbindungen, Abschnitt „Zugang zu Linux-Servern (SSH)“ (bis 3.35 unter Verwaltung →
Server / Systeme); eingeschaltet wird unter Verwaltung → Server / Systeme:

1. **„Schlüssel erzeugen“** bei „Linux: Schlüssel des Portals“. Das Portal erzeugt einen
   Ed25519-Schlüssel und speichert ihn verschlüsselt wie die anderen Secrets; der private Teil
   erscheint nie auf einer Seite. Angezeigt werden der öffentliche Schlüssel und sein
   Fingerabdruck.
2. Konto (`INVENTORY_SSH_USER`, Vorgabe `inventar`) und Port (`INVENTORY_SSH_PORT`, Vorgabe 22)
   prüfen.
3. Den öffentlichen Schlüssel auf den Servern eintragen (siehe oben) und die Server auf
   „automatisch“ stellen.

**Weg je Server:** Hat der Server schon gemeldet, entscheidet die Familie (Linux → SSH, Windows →
WinRM). Ohne Meldung gilt der eingerichtete Weg; sind beide eingerichtet, fragt das Portal über
SSH, wenn der WinRM-Port nicht antwortet und der SSH-Port schon. Die Seite des Servers zeigt
„über SSH“ oder „über WinRM“.

**Hostschlüssel:** Bei der ersten Verbindung merkt sich das Portal den Hostschlüssel des Servers
(Fingerabdruck auf der Seite des Servers). Zeigt der Server später einen anderen, fragt das
Portal ihn nicht ab („Hostschlüssel geändert“) und nennt den neuen Fingerabdruck. Nach einer
Neuinstallation nimmt ein Admin ihn mit „Neuen Hostschlüssel annehmen“ an; vorher auf dem Server
vergleichen: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

### Abfrage mit dem Skript

[linux-abfrage.py](../deploy/skripte/linux-abfrage.py) braucht Python 3.8 oder neuer und den
OpenSSH-Client, unter Windows wie unter Linux; `linux-abfrage.sh` liegt im selben Ordner.

```sh
python3 linux-abfrage.py --server-file server.txt --user inventar --identity ~/.ssh/inventar
python3 linux-abfrage.py --server-file server.txt --user inventar --identity ~/.ssh/inventar \
    --portal-url https://portal.firma.example --token-file token.txt
```

Serverliste: ein Server je Zeile, auch `benutzer@server` oder `server:port`; `localhost` fragt
den eigenen Rechner ohne SSH ab. Unbekannte Hostschlüssel lehnt SSH ab (`StrictHostKeyChecking`),
außer mit `--accept-new-hostkeys`. Ausgabe wie beim Windows-Skript: `systeme.csv`,
`software.csv`, `fehler.csv`, `sendefehler.csv`, `json/<name>.json`; Exit 2, wenn ein Server
fehlt oder nicht angenommen wurde. Das Token geht nur an eine `https://`-Adresse; eine eigene CA
mit `--ca-file`.

### Support-Ende

| System | Ende | Quelle |
|---|---|---|
| Debian 11, 12, 13 | 31.08.2026, 30.06.2028, 30.06.2030 (Ende der LTS) | [wiki.debian.org/LTS](https://wiki.debian.org/LTS) |
| RHEL, Rocky Linux, AlmaLinux 8, 9, 10 | 31.05.2029, 31.05.2032, 31.05.2035 (Ende der Maintenance Support Phase) | [endoflife.date](https://endoflife.date/rhel); Red Hat nennt künftige Termine selbst „close approximations“ |

Andere Systeme (Ubuntu, SUSE, Debian 10 und älter) bleiben ohne Angabe.

## Name, Herkunft und Inventarisierung (seit 1.33.0)

- **Ein System entsteht** durch eine Meldung über die API, dadurch, dass im Firewall-Management
  ein Server angelegt wird, durch einen Eintrag unter „Server / System“ an einem Zertifikat oder
  durch einen neuen Eintrag in der Vorschlagsliste „Server / System“ (die letzten beiden seit
  1.34.0). Ohne Meldung steht es mit „noch keine Daten“ in der Liste.
- **Der Name ist der FQDN**, klein geschrieben. Ein Kurzname wird ergänzt: bei einer Meldung aus
  ihrem Feld `fqdn`, sonst über die DNS-Suffixe des Portals (`DNS_SEARCH_SUFFIXES`, Verwaltung →
  Anbindungen, Abschnitt „Namen der Server“). Findet das DNS nichts, lehnt das Portal die Eingabe ab; die API antwortet mit 422.
- **Inventarisierung** je System: „automatisch“ (das Portal fragt den Server ab), „extern“
  (gesetzt, sobald eine Meldung über die API eintrifft) oder „keine“. Umgestellt wird sie seit
  3.51.0 im Dialog „Bearbeiten“ des Servers, zusammen mit „Extern erreichbar“ (bis 3.50 je ein
  eigenes kleines Formular auf der Seite des Servers); die Seite zeigt nur noch den Stand. Ist
  die Abfrage durch das Portal aus, ist der Wert eine Angabe ohne Wirkung.
- **Kopf der Seite eines Servers (seit 3.51.0):** Inventarisierung, letzte Abfrage durch das
  Portal, angelegt durch; mit Abstand darunter die Verweise in die anderen Anwendungen
  (Firewall-Management, Zertifikate, Lizenzen und Zugänge, Schwachstellen). „Extern
  erreichbar“ steht unter „Angaben zum Server“.
- **Ein- und ausklappbar (seit 3.51.0):** „Gemeldete Daten“, „Aufgaben, die hierauf
  verweisen“, „Erreichbarkeit“, „Geplante Aufgaben“ und „Zertifikate auf dem Server“, wie
  schon „Installierte Anwendungen“, „Dienste“ und „Verlauf“. Alle sind als Vorgabe
  eingeklappt; der Browser merkt sich je Server für die Sitzung, was aufgeklappt wurde. Ein
  Verweis in einen Abschnitt (z. B. „Zu den Aufgaben“ bei den Prüfungen) klappt ihn auf.
- **Vorgabe nach Herkunft (seit 2.13.0):**

  | So entsteht der Server | Inventarisierung |
  |---|---|
  | von Hand: „Server anlegen“, Firewall-Management, „Server / System“ an einem Zertifikat | keine |
  | über die API in die Vorschlagsliste (`POST /api/v1/suggestions/system`) | automatisch |
  | Meldung über die API (`POST /api/v1/systems/report`, Sammelskript) | extern |

  Kommt ein von Hand angelegter Server später über die API in die Vorschlagsliste, wechselt er
  einmalig auf „automatisch“, und seine Herkunft heißt „Vorschlagsliste über die API“. Ein
  „keine“, das ein Admin danach setzt, bleibt bei späteren Importen stehen. Server mit Meldung
  lässt der Import unverändert. Bis 2.12.0 standen alle neu angelegten Server auf
  „automatisch“; das Update ändert vorhandene Server nicht.
- **Server anlegen und bearbeiten** (seit 2.5.0, vorher nur im Firewall-Management): Knopf
  „Server anlegen“ in der Übersicht, „Bearbeiten“ auf der Seite eines Servers. Name (FQDN) und
  IP-Adresse sind Pflicht, seit 3.45.0 auch das **Team** (es bestimmt, wer den Server
  sieht, wenn Benutzer auf Teams eingeschränkt sind; ein älterer Server ohne Team
  bleibt, bis ihn jemand bearbeitet); dazu Netz, VLAN, weitere Adressen, Anwendungen,
  Produkte und Notizen wie bisher im Firewall-Management, das den Server danach zeigt.
  „Adresse nachschlagen“ nimmt die Adressen aus der Meldung, sonst aus dem DNS. Ein Server
  ohne Eintrag im Firewall-Management (etwa nur gemeldet) bekommt ihn mit dem ersten
  Speichern; ändert man dabei den Namen, wird er umbenannt. Die Seite eines Servers zeigt seit
  2.6.3 immer „Angaben zum Server“ (aus diesem Formular) und „Gemeldete Daten“ (aus der Abfrage),
  leere Felder mit „—“. Seit 2.6.0 stehen dabei die
  gemeldeten Adressen schon im Formular, und die Seite heißt „Server bearbeiten“. Firewall-Management und
  Zertifikatsinventar leiten ihre Knöpfe „Server anlegen“ hierher; ist Server / Systeme aus,
  bleibt das Formular im Firewall-Management. Dürfen: Rolle „Benutzer“ in Server / Systeme.
- **Name gibt es schon (seit 3.70.0):** Beim Anlegen sagt das Formular schon während der Eingabe
  „Gibt es schon: …“ mit Link zum vorhandenen Eintrag, auch wenn die Übersicht des
  Firewall-Managements ihn ausblendet (keine Regeln). Ein Kurzname wird dafür wie beim
  Speichern mit den DNS-Suchsuffixen ergänzt; gefragt wird nur die Datenbank des Portals
  (`/servers/new/name-check`). Speichern mit einem vorhandenen Namen lehnt das Portal weiter ab,
  jetzt mit dem Link „Vorhandenen Eintrag öffnen“ an der Meldung.
- **Umbenennen** kann ein Admin auf der Seite des Systems. Der Name gilt auch für den Server im
  Firewall-Management und an den Zertifikaten. Gibt es den neuen Namen schon, werden beide
  Systeme eines: Es bleiben die Daten der jüngeren Meldung, der Verlauf beider Systeme, die
  Zertifikate und der Server. Sind beide Server im Firewall-Management, lehnt das Portal ab.
- **Namen bereinigen:** Systeme aus der Zeit vor 1.33.0 können einen Kurznamen tragen. Sie sind als
  „Name unvollständig“ markiert. Die Seite „Namen bereinigen“ (Knopf in der Übersicht, nur Admins)
  schlägt den FQDN vor, aus der letzten Meldung und auf Wunsch aus dem DNS. Ein FQDN, der nur
  Großbuchstaben enthält (`SRV01.Firma.Example`), braucht das nicht: Seit 2.4.1 schreibt das
  Portal ihn beim Start selbst klein, mit Eintrag „Server umbenennen“ im Änderungsprotokoll.
- **Löschen:** Solange ein Server im Firewall-Management oder ein Zertifikat das System nennt,
  lässt es sich nicht löschen; die Meldung sagt, wo. Wird der Server gelöscht oder der Eintrag am
  Zertifikat entfernt, bleibt das System stehen.

## Funktionen

**CSV-Export** (seit 1.43.0 in allen Anwendungen gleich: UTF-8 mit BOM für Excel, Semikolon,
Schutz vor Formeln): die Serverliste bzw. die Treffer der Suche (`/systems/systems.csv`) und die Suche
nach einer Anwendung (`/systems/software.csv`), seit 3.72.0 die Laufzeiten
(`/systems/runtimes.csv`). In der Oberfläche heißt ein Eintrag seit 1.43.0
„Server“ statt „System“; der Name der Anwendung bleibt „Server / Systeme“.

- **Übersicht** aller gemeldeten Systeme mit Betriebssystem, Adressen, letztem Update, letztem
  Neustart, Zahl der Anwendungen und letzter Meldung. Die Suche findet Name, Betriebssystem,
  IP-Adresse, installierte Anwendungen und (seit 2.6.0) Produkte. 50 Server je Seite (bis 2.4.x
  200). Suche und Statusfilter wirken seit 2.6.0 beim Tippen, wie in den anderen Anwendungen.
  Die Spalten „Produkte“ und „Umgebung“ zeigen die Angaben des Servers aus dem Formular „Server
  anlegen/bearbeiten“.
- **Mandanten** (seit 3.42.0): Im Formular „Server anlegen/bearbeiten“ (unter „Weitere
  Angaben“) optional mehrere je
  Server, mit Komma getrennt und mit Vorschlägen aus der gemeinsamen Vorschlagsliste „Mandant“
  (verwendete Werte erscheinen dort von selbst). Spalte „Mandanten“ und Filter „Mandant“ in der
  Übersicht, Angabe auf der Seite des Systems, im Export und in `GET /api/v1/systems` (Feld
  `tenants`, nur lesend). Gepflegt werden sie nur im Formular: Abfragen, Meldungen der Skripte und
  der Heartbeat ändern sie nie. Gespeichert in derselben Spalte wie die Mandanten eines
  Client-Netzes; das Firewall-Management zeigt sie deshalb auch im Filter „Mandant“ seiner
  Serverliste.
- **Ein System:** Stammdaten, installierte Anwendungen mit Filter und der Verlauf. Seit 3.2.0 sind
  „Installierte Anwendungen“, „Dienste“ und „Verlauf“ zunächst eingeklappt; ein Klick auf die
  Überschrift klappt sie auf.
- **Server-Akte** (seit 3.67.0): Die Seite eines Servers ist in Reiter geteilt: Übersicht
  (Stammdaten, Angaben, Prüfungen), Betrieb (Datenträger, bereitgestellte Updates, Ordner,
  Dienste, geplante Aufgaben), Anwendungen (installierte Anwendungen und ihre Updates),
  Zertifikate (gemeldete Zertifikate und IIS), Überwachung (Zertifikatsüberwachung,
  Erreichbarkeit, Wartungsfenster) und Verlauf. Ein Reiter erscheint nur, wenn er Inhalt hat;
  Bereiche anderer Anwendungen (etwa die Erreichbarkeit aus dem Monitoring) nur für Benutzer mit
  Zugang zu ihnen. Die Reiterleiste bleibt beim Scrollen oben stehen und lässt sich mit den
  Pfeiltasten bedienen. Jeder Reiter hat einen Link: `#uebersicht`, `#betrieb`,
  `#anwendungen`, `#zertifikate`, `#ueberwachung`, `#verlauf`. Bisherige Sprungziele wie
  `#services`, `#updates` oder `#erreichbarkeit` öffnen den Reiter, in dem sie stehen. Ohne
  JavaScript stehen alle Bereiche untereinander wie bisher.
- **Reiter anderer Anwendungen:** Vor dem Verlauf stehen Reiter mit dem, was andere
  Anwendungen zu genau diesem Server wissen, jeder mit einem Zähler und einem Link:
  - **Schwachstellen** (`#schwachstellen`): offene Funde, gezählt je Schweregrad, die
    dringendsten zuerst mit Frist; die Schwachstelle und der gescannte Rechner verlinken in
    die Anwendung. Zuordnung wie dort: Rechner des Scanners, die der Abruf diesem Server
    zugeordnet hat ([schwachstellen.md](schwachstellen.md)).
  - **Firewall** (`#firewall`): zwei Listen. Zuerst die Regeln, die am Server eingetragen
    sind, mit Link zu seiner Seite im Firewall-Management. Darunter „Regeln anderer Server
    mit diesem Server als Gegenstück“: Regeln, die an einem anderen Server stehen und genau
    eine Adresse dieses Servers nennen, ermittelt wie auf der Seite des Servers im
    Firewall-Management. Jede Zeile verlinkt die Firewall-Seite des anderen Servers und,
    wenn er ein System ist, das der Benutzer sehen darf, dessen Server-Akte. Regeln über
    ein Netz, das die Adresse nur enthält, stehen weiter nur im Firewall-Management. Der
    Zähler am Reiter zählt beide Listen zusammen; der Reiter erscheint auch, wenn nur die
    zweite Liste etwas enthält.
  - **Lizenzen** (`#lizenzen`): Lizenzen und Zugänge, bei denen der Server im Feld
    „Server / Systeme“ steht.
  - **SAP** (`#sap`): SAP-Systeme, deren HANA-Datenbanken diesen Server als Host melden
    (voller Name oder eindeutiger Kurzname, wie unter „Abhängigkeiten“).

  Ein solcher Reiter erscheint nur, wenn der Benutzer die Anwendung sehen darf, sie
  eingeschaltet ist und es etwas zu zeigen gibt. Wer auf Teams eingeschränkt ist,
  sieht darin dasselbe wie in der Anwendung selbst: etwa keine Lizenz und kein SAP-System
  eines fremden Teams. Die Reiter zeigen nur an; je Liste höchstens 25 Zeilen, der
  Rest steht hinter dem Link in die Anwendung. Die Kurzverweise „Firewall-Management“,
  „Lizenzen und Zugänge“ und „Schwachstellen“ in der Übersicht nennen die Zahl und öffnen
  den Reiter derselben Seite; gibt es den Reiter für den Benutzer nicht, zeigen sie wie
  bisher in die Anwendung oder nennen, dass nichts erfasst ist. Für Automic gibt es keinen Reiter: Ein Lauf
  nennt nur den Namen seines Agenten, und das Portal kennt keine Zuordnung von Agenten zu
  Servern.
- **Verlauf:** Jede Meldung ersetzt den Bestand des Systems. Was gegenüber der vorigen Meldung neu
  ist, entfernt wurde oder die Version gewechselt hat, steht mit Zeitpunkt im Verlauf, ebenso ein
  Wechsel des Betriebssystems. Die erste Meldung eines Systems erzeugt keinen Verlauf.
- **Seit wann still:** Liegt die letzte Meldung sieben Tage oder länger zurück, steht das Alter
  neben dem Zeitpunkt. Eine Benachrichtigung dazu gibt es nicht.
- **Querverweise:** Die Seite eines Systems verlinkt den Server gleichen Namens im
  Firewall-Management, die Zertifikate mit diesem Eintrag unter „Server / System“ und die
  Überwachungsziele gleicher Adresse oder gleichen Namens. Sichtbar jeweils nur für Benutzer mit
  Zugang zur anderen Anwendung.
- **Anwendung suchen** (seit 1.31.0): Über alle Systeme, wo eine Anwendung installiert ist und in
  welcher Version. Der Name muss nur enthalten sein, die Version beginnt mit der Eingabe. Die
  Treffer lassen sich als CSV exportieren. Auf der Seite eines Systems führt der Name jeder
  Anwendung dorthin.
- **Aufbewahrung** (seit 1.31.0): Der Verlauf bleibt so viele Tage, wie unter Verwaltung →
  Server / Systeme eingestellt ist (`SYSTEMS_HISTORY_DAYS`, Standard 365, 30 bis 3650). Ältere Einträge
  entfernt das Portal beim Eingang der nächsten Meldung.
- **Löschen** kann nur ein Admin. Es entfernt das System samt Verlauf. Meldet es sich erneut,
  entsteht es neu. Seit 3.65.0 zeigt die Bestätigung, welche Dokumente und Notizen auf den
  Server verweisen; danach bekommen die Zuständigen eine Aufgabe ([aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen-seit-3650)).
- **Verantwortliche** (seit 3.66.0): Auf der Seite des Servers unter „Angaben zum Server“ eine
  verantwortliche Person, eine Vertretung (beides Benutzer des Portals) und ein freier Text,
  etwa für eine Gruppe oder einen Dienstleister (höchstens 200 Zeichen). Zur Auswahl steht, wer
  den Server sehen darf: Admins sowie Benutzer mit der Anwendung Server / Systeme und, wenn sie
  auf Teams eingeschränkt sind, mit dem Team des Servers. Eine Vertretung braucht
  eine Person. Ändern darf, wer in Server / Systeme schreiben darf. Die Übersicht nennt die
  Person unter dem Namen des Servers und filtert mit „Meine Server“ auf die, für die man Person
  oder Vertretung ist; der Filter gilt auch für Export und „Auswahl bearbeiten“, der Export hat
  die Spalten „Verantwortlich“ und „Vertretung“. Beide bekommen die Alarme des Servers an ihr
  Standardziel ([benachrichtigungen.md](benachrichtigungen.md#alarme-meiner-server-seit-3660)),
  und der [Reifegrad](reifegrad.md) verlangt eine Person. Wird ein Benutzer gelöscht, bleibt
  der Eintrag ohne ihn stehen.
  Seit 4.13.0:
  - Gezeigt wird der Name der Person aus dem AD, ohne einen solchen der Benutzername; tragen
    zwei Personen denselben Namen, steht der Benutzername in Klammern dabei.
  - **Die verantwortliche Person ist Pflicht.** Im Formular „Server anlegen“ und „Server
    bearbeiten“ steht das Feld „Verantwortlich“ oben, Vertretung und Text stehen unter
    „Weitere Angaben“. Für die Auswahl gilt das Team, das im Formular steht. Die Person
    lässt sich überall nur ersetzen, nicht entfernen: im Formular, auf der Seite des Servers
    und in „Auswahl bearbeiten“. Server, die die Inventarisierung, ein Import oder die API neu
    meldet, entstehen weiter ohne Person; das Formular des Firewall-Managements fragt sie nicht
    ab.
  - Der Filter „Ohne Verantwortliche“ in der Übersicht (mit Zähler) zeigt, wo die Person noch
    fehlt; er gilt auch für Export und „Auswahl bearbeiten“.
  - „Auswahl bearbeiten“ setzt mit den Feldern „Verantwortlich“ und „Vertretung“ eine Person
    für alle angekreuzten Server (Name aus der Vorschlagsliste; bei „Vertretung“ entfernt ein
    leeres Feld sie). Die Vorschau überspringt mit Grund: Server, die die Person nicht sehen
    darf; Server, auf denen sie schon die jeweils andere Rolle hat; bei „Vertretung“ Server
    ohne verantwortliche Person. Der freie Text bleibt unverändert.
- **Auswahl bearbeiten** (seit 3.46.0): In der Übersicht Server ankreuzen (oder „alle … Treffer
  des Filters“) und für alle Team, Umgebung, Mandant, Anwendungen, Produkte oder Netz und
  VLAN setzen, mit Vorschau und Bestätigen. Die Felder sind die des Serverformulars und gelten
  ebenso im Firewall-Management ([firewall.md](firewall.md), „Auswahl bearbeiten“). Ein System
  ohne Stammdaten (nur gemeldet, noch nie bearbeitet) wird übersprungen.

## Patch-Stand und Speicherplatz-Prognose (seit 2.1.0)

Beides sind Auswertungen der Daten, die die Inventarisierung ohnehin erhebt; die Seiten
selbst ändern nichts am Server (Installation eines Updates: Patch-Suche, unten).

**Seit 3.70.0 eine Seite „Patches“** (Knopf „Patches“ in der Kopfzeile) mit zwei Reitern: „Je
Server“ ist der Patch-Stand, „Je Patch“ die Patch-Suche (unten). Beide Adressen sind
geblieben. Bis 3.69.0 waren es zwei Knöpfe „Patch-Stand“ und „Patch
suchen“.

**Patch-Stand** (`/systems/patches`, Reiter „Je Server“ der Seite „Patches“; Export
`/systems/patches.csv`): je Server Build und Revision, die höchste Revision desselben Builds unter
allen Servern, letztes Update, ausstehender Neustart, Laufzeit seit dem letzten Neustart und der
Stand mit Begründung.

| Stand | Wann |
|---|---|
| Patchday fehlt | Die Revision ist niedriger als die höchste desselben Builds, und diese ist länger bekannt als die Karenz; oder das letzte Update liegt vor dem letzten Patchday, dessen Karenz abgelaufen ist. Der Patchday ist der zweite Dienstag des Monats und wird gerechnet, nicht abgefragt |
| Neustart ausstehend | Der Server meldet einen ausstehenden Neustart und der Patchday fehlt nicht; seit 3.59.0 auch: ein bereitgestelltes Update ist installiert und wartet auf den Neustart |
| Updates offen (seit 3.59.0) | Der Client des Configuration Manager meldet mindestens ein bereitgestelltes Update, das noch fehlt; die Begründung nennt die Zahl, davon mit Fehler und mit erreichter Frist. Im Reifegrad zählt der Patch-Stand erst als nicht erfüllt, wenn ein Fehler vorliegt oder eine Frist erreicht ist |
| aktuell | Nichts davon, und der Server ist beurteilbar |
| nicht beurteilbar | Keine Meldung; kein Windows; oder kein anderer Server meldet den Build und das Datum des letzten Updates ist nicht lesbar |

Die Serverliste filtert nach „Patchday fehlt“ und „Neustart ausstehend“. Die Seite eines Servers
nennt den Stand mit Begründung („Revision 30218, andere Server mit Build 26100 haben 32230 seit
21 Tagen“) und hebt eine lange Laufzeit hervor.

**Grenzen:** Haben alle Server eines Builds denselben Patchday verpasst und ist das Datum des
letzten Updates nicht lesbar (ohne WMI-Rechte bleibt es leer), fällt das nicht auf. Beurteilt
werden nur Windows-Server. Updates für Anwendungen zeigt die Anwendung [Software](software.md).

**Speicherplatz-Prognose:** Spalte „Voll in“ in der Serverliste (das Laufwerk, das zuerst voll
ist), Filter „Laufwerk voll in unter n Tagen“ und auf der Seite eines Servers je Laufwerk das
Wachstum je Tag und „voll in etwa n Tagen“ oder der Grund, warum es keine Prognose gibt. Gerechnet
wird eine Gerade durch die Belegung der letzten Tage (lineare Regression, wie `predict_linear` in
Prometheus).

- Mindestens 5 Messungen über mindestens 7 Tage, sonst „noch keine Prognose“.
- Nur bei Wachstum; steht oder fällt die Belegung, heißt es „wächst nicht“. Mehr als zehn Jahre
  voraus heißt „wächst sehr langsam“.
- Ändert sich die Belegung zwischen zwei Messungen um mehr als den eingestellten Anteil der Größe
  (Sicherung, Aufräumen) oder ändert sich die Größe des Laufwerks, zählt nur der Verlauf danach;
  die Seite nennt den Zeitpunkt.
- Streuen die Messwerte stark (Bestimmtheitsmaß unter 0,8), steht „unsicher“ dabei.

Wo Prometheus mit `windows_exporter` läuft, gehört die Prognose dorthin (feinere Messung,
Alarmierung). Die Fassung im Portal rechnet mit den Messungen der Inventarisierung, in der Vorgabe
eine je Tag. Benachrichtigt wird nicht.

| Einstellung (Verwaltung → Server / Systeme) | Vorgabe | Bereich |
|---|---|---|
| Karenz nach dem Patchday (`SYSTEMS_PATCH_GRACE_DAYS`) | 14 Tage | 0 bis 90, kleiner als die Laufzeit der nächsten Zeile |
| Laufzeit ohne Neustart hervorheben ab (`SYSTEMS_UPTIME_WARN_DAYS`) | 45 Tage | 1 bis 3650, größer als die Karenz |
| Fenster der Prognose (`SYSTEMS_FORECAST_WINDOW_DAYS`) | 30 Tage | 7 bis 365 |
| Hervorheben, wenn voll in weniger als (`SYSTEMS_FORECAST_WARN_DAYS`) | 30 Tage | 1 bis 365 |
| Sprung, ab dem die Prognose neu beginnt (`SYSTEMS_FORECAST_JUMP_PERCENT`) | 10 % | 1 bis 100 |

Karenz und Laufzeit zählen in ganzen Tagen und gelten am genannten Tag: Mit 14 Tagen Karenz ist
ein Server am 13. Tag nach dem Patchday noch „aktuell“ und am 14. „Patchday fehlt“; mit 45 Tagen
ist die Laufzeit ab dem 45. Tag hervorgehoben. Der Tag, an dem die Karenz endet, beginnt um
0 Uhr in der Zeitzone des Portals (`DISPLAY_TIMEZONE`; bis 4.11.0 um 0 Uhr UTC, in
Europe/Berlin also eine oder zwei Stunden später). Beide Werte wirken überall, wo der Patch-Stand
zählt: Übersicht, Serverliste und Filter, Seite des Servers, Exporte, Reifegrad, API und die
Metrik `portal_system_patch_missing` hinter dem Alarm `PatchdayFehlt`; die Alarmregel selbst
enthält keine Zahl. Die Übersicht nennt die eingestellten Tage im Text. Seit 3.72.0 lehnt das
Portal eine Karenz ab, die nicht kleiner ist als die Laufzeit, mit einer Meldung am Feld. Steht
im Bestand ein solches Paar, startet das Portal trotzdem, übergeht einen der beiden Werte
(es gilt dessen Vorgabe) und nennt das oben in der Verwaltung.

Der Export der Serverliste (`/systems/systems.csv`) hat seit 2.1.0 am Ende die Spalten „Voll in
Tagen“ und „Patch-Stand“, seit 2.6.0 danach „Produkte“ und „Umgebung“, seit 3.42.0 ganz am Ende
„Mandanten“ (mehrere mit Komma). Der Filter „Mandant“ der Übersicht wirkt auch im Export.

### Bereitgestellte Updates aus dem Configuration Manager (seit 3.59.0)

Läuft auf einem Server der Client des Configuration Manager (SCCM, Dienst `CcmExec`), liest die
volle Abfrage dessen Liste der Updates mit, die dem Server zugewiesen sind und noch fehlen: die
Klasse `CCM_SoftwareUpdate` im WMI des Clients, dieselbe Liste wie im Softwarecenter. Das Portal
braucht dafür keinen Zugang zum Server des Configuration Manager.

- **Seite des Servers, Abschnitt „Bereitgestellte Updates“:** je Update der Titel, die Nummer des
  Artikels (z. B. `KB5143580`) mit dem Link „Weitere Informationen“, der Zustand, die Frist und
  die Frist für den Neustart. Fehler und „Neustart nötig“ stehen oben und sind hervorgehoben; zu
  einem Fehler steht der Code des Clients (z. B. `0x80240020`).
- **„Frist erreicht“:** Die Frist ist vorbei und die Installation hat noch nicht begonnen. Der
  Client installiert ab der Frist, je nach Bereitstellung erst im Wartungsfenster.
- **Stand „Updates offen“:** Mit offenen Updates gilt ein Server nicht als „aktuell“ (siehe
  Tabelle der Stände oben).
- **Patch-Stand:** Meldet mindestens ein Server die Liste, zeigt die Übersicht die Spalte „Offene
  Updates“ mit der Zahl je Server und dem Verweis auf den Abschnitt; der Export trägt die Spalte
  „Offene Updates (SCCM)“. „—“ heißt: kein Client oder nicht lesbar, nicht „keine Updates“.
- **Stand:** der der letzten vollen Abfrage (Standard alle 24 Stunden); der kurze Lauf liest die
  Liste nicht. Jede volle Abfrage ersetzt sie.
- **Rechte:** Die Abfrage braucht WMI-Rechte. Ohne sie steht „SCCM-Updates“ unter „Nicht
  gelesen“. Ob ein Konto ohne Administratorrechte den Namensraum des Clients lesen darf, ist
  nicht gemessen.
- **Nur Anzeige:** Das Portal installiert diese Updates nicht und stößt beim Client nichts an.

Die Zustände stammen aus der Beschreibung der Klasse bei Microsoft (`EvaluationState`, 0 bis 23)
und stehen in `systems/updates.py`; einen Wert, den das Portal nicht kennt, zeigt es als
„Zustand <Zahl>“.

### Patch-Suche über alle Server (seit 3.59.0)

Der Reiter „Je Patch“ der Seite „Patches“ (`/systems/patch-search`, bis 3.69.0 der Knopf „Patch
suchen“) beantwortet: Auf welchen Servern
ist ein Patch installiert, und wo fehlt er. Gesucht wird nach der Nummer des Artikels
(`KB5143580` oder `5143580`) oder nach einem Teil des Titels. Passen mehrere Patches zum Text,
zeigt die Seite sie mit der Zahl der Server, auf denen sie installiert sind oder fehlen; ein
Patch öffnet die Server dazu.

**Ohne Suchtext (seit 3.64.0)** zeigt die Seite, was die Server melden: je Patch die Zahl der
Server, auf denen er fehlt, denen er bereitgestellt ist und auf denen er installiert ist.
Vorgabe ist die Auswahl „Fehlt auf einem Server“, daneben „Bereitgestellt“ (einem Server
zugewiesen und noch offen) und „Alle gemeldeten“. Zuerst steht, was den meisten Servern fehlt,
danach die jüngsten Artikel. Die Liste nennt nur, was der Client des Configuration Manager für
einen Server bewertet oder Windows als installiert aufführt, nicht den ganzen Katalog des
Configuration Manager. „CSV exportieren“ gibt die gewählte Auswahl aus.

Zwei Quellen je Server, beide aus der vollen Abfrage:

| Quelle | Was sie weiß | Rechte |
|---|---|---|
| Bewertung des Clients des Configuration Manager (`CCM_UpdateStatus` im WMI des Clients) | jedes Update, das der letzte Scan für den Server bewertet hat: installiert oder fehlt, auch ohne Bereitstellung | WMI |
| Liste von Windows (`Get-HotFix`) | nur installierte Patches mit Datum, deutlich weniger als der Client | WMI |

Beispiel an einem Server: Der Client bewertet 101 Updates (89 installiert, 12
fehlend), `Get-HotFix` nennt 4.

| Stand je Server | Bedeutung |
|---|---|
| fehlt | Der Scan des Clients bewertet den Patch an diesem Server als fehlend. Nennt der Client den Artikel mehrfach (je Produkt ein Update), fehlt der Patch, solange eines davon fehlt |
| installiert | Der Client bewertet ihn als installiert; ohne Bewertung des Clients: Windows nennt ihn in seiner Liste (dann mit Datum) |
| nicht gefunden | Der Server meldet seine Patches, nennt diesen aber nicht. Das ist nicht „fehlt“: Ein kumulatives Update ersetzt seine Vorgänger, und der Client bewertet nur, was sein Katalog für den Server kennt. Build und Revision daneben helfen beim Einordnen |
| keine Daten | Der Server meldet keine der beiden Listen: kein Client und keine WMI-Rechte, oder noch keine volle Abfrage seit 3.59.0 |

Die Spalte „Bereitstellung“ nennt den Zustand, wenn der Patch dem Server zugewiesen und noch
offen ist. Die Seite filtert nach dem Stand und exportiert die Treffer als CSV. Sie zeigt nur
Windows-Server, die Daten gemeldet haben. Die Seite eines Servers nennt unter „Bereitgestellte
Updates“ aufklappbar, was der Scan dort als fehlend bewertet; jede Nummer führt zur Suche.

**Installieren:** Ist der Patch mindestens einem Server bereitgestellt und sieht der Benutzer
die Anwendung Software, steht über der Liste „Installieren, wo bereitgestellt“. Der Knopf
führt in die Anwendung Software, die den Client des Configuration Manager auf den gewählten
Servern beauftragt: [software.md](software.md), „Updates über den SCCM-Client installieren“.
Ohne Bereitstellung kann das Portal einen Patch nicht installieren.

Grenzen: Der Stand je Server ist der der letzten vollen Abfrage. Das Datum der Installation
kennt nur die Liste von Windows. Titel stehen in der Sprache des Clients.

## Prüfungen (seit 2.15.0)

Aus der letzten Meldung prüft das Portal je Server sieben weitere Punkte (der siebte, „Laufzeit:
Support-Ende“, seit 3.72.0). Jeder hat in der
Serverliste einen Filterknopf (sobald ein Server betroffen ist) und ein Kennzeichen neben dem
Namen, die Seite des Servers zeigt sie im Abschnitt „Prüfungen“. Die Monitoring-API liefert sie
in `GET /api/v1/systems/health` und zählt sie in `GET /api/v1/overview`; der CSV-Export hat die
Spalte „Hinweise“. Enthielt die Meldung einen Teil nicht (älteres Sammelskript, fehlende
Rechte), gibt es dafür kein Kennzeichen.

| Kennzeichen | Regel |
|---|---|
| Dienst steht | Start „automatisch“, Status „gestoppt“. Seit 3.51.0 nicht, solange der automatische Start des Dienstes noch Versuche offen hat (siehe „Dienste starten und Server neu starten“). Nicht: Windows-Dienste (Programm im Windows-Ordner, Defender, Media Player, Edge), Dienste mit Start über einen Auslöser, Einträge der Ausnahmeliste. Braucht den Laufstatus, also Administratorrechte. Linux (seit 2.16.0): Dienste im Zustand `failed` |
| Support-Ende | Das Betriebssystem ist aus dem Support oder fällt innerhalb der Warnfrist heraus. Termine aus Microsoft Lifecycle (Stand 2026-11-20) als letzter Patchday: Windows Server 2012 und 2012 R2 (10.10.2023), 2016 (12.01.2027), 2019 (09.01.2029), 2022 (14.10.2031), 2025 (14.11.2034), Windows 10 (14.10.2025), Windows 11 je Version und Edition. LTSC, IoT und der Annual Channel bleiben ohne Angabe. Seit 2.16.0 auch Debian und die Red-Hat-Familie, siehe „Linux-Server“. Der Name entscheidet, weil Server und Windows 11 sich Builds teilen; nennt die Registry Windows 11 „Windows 10“ (ohne WMI-Rechte), gilt ab Build 22000 Windows 11 |
| Zertifikat läuft ab | Zertifikat mit privatem Schlüssel, nicht selbstsigniert, läuft in höchstens 30 Tagen ab; ein schon abgelaufenes nur, wenn IIS es noch bindet. Auch „Zertifikat nicht im Inventar“ zählt seit 2.15.0 keine selbstsignierten mehr |
| Geplante Aufgabe fehlgeschlagen | Eingeschaltete Aufgabe außerhalb von `\Microsoft\` (ohne die Update-Aufgaben von Edge und die Ausnahmeliste), deren letzte Ausführung mit einem Fehler endete. Erfolg sind 0 und die Zustandscodes `SCHED_S_*` des Taskplaners außer `0x00041306` (beendet). Seit 3.1.0 steht unter dem Code seine Bedeutung (z. B. „Datei nicht gefunden“, „Konto nicht angemeldet“), soweit bekannt, und die Zeile der Aufgabe klappt den Verlauf auf: Zahl der Läufe, wie viele fehlschlugen, wann zuletzt erfolgreich. Den Verlauf gibt es nur, wenn auf dem Server das Protokoll der Aufgabenplanung eingeschaltet ist („Verlauf für alle Aufgaben aktivieren“); sonst fehlt er ohne Hinweis. Im Verlauf steht der Rückgabewert eines Programms als Windows-Fehler verpackt (`exit 3` als `0x80070003`); die Seite nennt ihn deshalb „Rückgabewert oder Windows-Fehler 3“. Das Kennzeichen selbst richtet sich weiter nur nach der letzten Ausführung |
| Unerwarteter Neustart | Ereignis 41 (Kernel-Power) oder 6008 (EventLog) im Systemprotokoll, in den letzten 7 Tagen |
| Defender | Defender ist installiert, nicht im passiven Modus und hat den Echtzeitschutz aus oder Signaturen, die bei der Meldung älter sind als die Grenze |
| Laufzeit: Support-Ende (seit 3.72.0) | Eine Laufzeit (PHP, Java, .NET, .NET Framework) ist aus dem Support oder fällt innerhalb der Warnfrist heraus. Nicht: Zweige der Ausnahmeliste, als geklärt Markiertes und alles, dessen Support-Ende das Portal nicht kennt. Einzelheiten unter „Laufzeiten“. Die Monitoring-API und der Reifegrad führen diese Prüfung nicht |

Die Seite eines Servers zeigt dazu die geplanten Aufgaben mit letzter Ausführung und Ergebnis
und die IIS-Bindungen mit dem gebundenen Zertifikat, dessen Ablauf und dem Verweis ins
Zertifikatsinventar.

| Einstellung (Verwaltung → Server / Systeme → „Prüfungen“) | Vorgabe | Bereich |
|---|---|---|
| Support-Ende ankündigen ab (`SYSTEMS_SUPPORT_WARN_DAYS`) | 180 Tage vorher | 0 bis 1825 |
| Defender: Signaturen höchstens (`SYSTEMS_DEFENDER_SIGNATURE_DAYS`) | 7 Tage alt | 1 bis 90 |
| Dienste ohne Kennzeichen „steht“ (`SYSTEMS_SERVICE_EXCLUDE`) | leer | Name oder Anzeigename, `*` und `?` |
| Geplante Aufgaben ohne Kennzeichen (`SYSTEMS_TASK_EXCLUDE`) | leer | Pfad oder Name, `*` und `?` |
| Laufzeiten: Support-Ende ankündigen ab (`SYSTEMS_RUNTIME_WARN_DAYS`, seit 3.72.0) | 90 Tage vorher | 0 bis 1825 |
| Laufzeiten ohne Kennzeichen (`SYSTEMS_RUNTIME_EXCLUDE`, seit 3.72.0) | leer | Name und Zweig wie `PHP 8.1` oder `Java 8`, `*` und `?` (`Java *` nimmt Java ganz aus) |

Das Support-Ende von Betriebssystem und Laufzeiten zählt gegen den Tag in der Zeitzone des
Portals (`DISPLAY_TIMEZONE`): Am Tag nach dem Termin gilt der Support ab 0 Uhr dort als
beendet, in Prüfung, Filter der Laufzeiten, Metriken und Alarmen. Bis 4.11.0 wechselte der
Tag um 0 Uhr UTC.

### Überwachung je Dienst und je Aufgabe abwählen (seit 3.51.0)

Die beiden Ausnahmelisten oben gelten für alle Server. Daneben lässt sich die Überwachung
auf der Seite eines Servers für **einen Dienst** oder **eine geplante Aufgabe** ausschalten:
Spalte „Überwachung“ in den Listen „Dienste“ und „Geplante Aufgaben“, mit dem Knopf
„ausschalten“ bzw. „einschalten“.

- **Vorgabe ist „an“** für alles, auch für alles, was schon da war. Nichts ändert sich,
  solange niemand etwas abwählt.
- Bei „aus“ meldet die Prüfung „Dienst steht“ bzw. „Geplante Aufgaben“ den Eintrag an
  diesem Server nicht. Er fehlt dann im Kennzeichen, im Filter der Liste, im Reifegrad, in
  der API und in den Kennzahlen des [Monitorings](monitoring.md) und löst keinen Alarm aus.
- Den Schalter haben Dienste, die die Prüfung überhaupt ansieht: Start „automatisch“ ohne
  Auslöser, ohne Windows-eigene (unter Linux auch fehlgeschlagene). Bei allen anderen steht
  „—“. Bei den Aufgaben hat ihn jede gezeigte Aufgabe.
- Die Einstellung hängt am Namen des Dienstes bzw. am Pfad der Aufgabe und bleibt über
  jede Abfrage erhalten. Meldet der Server den Eintrag nicht mehr, wirkt sie nicht.
- Der automatische Start eines Dienstes ist davon unabhängig: Er läuft auch für einen
  Dienst, der nicht überwacht wird.
- Umschalten darf die Rolle „Benutzer“; „Nur-Lesen“ sieht nur den Stand. Jede Änderung
  steht als „Überwachung ändern“ im Änderungsprotokoll.

**Nicht gebaut:** eine Aufgabe, die hängt (läuft seit Tagen), als Kennzeichen; der Zeitplan
einer Aufgabe wird nicht ausgewertet.

### Befund als geklärt markieren (seit 3.63.0)

Ein unerwarteter Neustart und ein Fehllauf einer geplanten Aufgabe sind **Ereignisse**: Sie
lassen sich nicht beheben, nur klären. Ohne Zutun bleibt der Neustart 7 Tage als Befund stehen,
der Fehllauf, bis die Aufgabe wieder erfolgreich läuft. Auf der Seite des Servers und in der
Alarmliste des Monitorings gibt es deshalb **„Als geklärt markieren“**:

- **Unerwartete Neustarts** (Abschnitt „Prüfungen“): Das Portal merkt sich den Zeitpunkt des
  jüngsten Ereignisses. Alle Neustarts bis dahin zählen nicht mehr; die Seite nennt sie weiter,
  als „geklärt“. Ein **späterer** Neustart meldet sich wieder.
- **Geplante Aufgabe** (Liste „Geplante Aufgaben“, Spalte „Ergebnis“): Geklärt ist genau der
  letzte Fehllauf. Läuft die Aufgabe erneut mit einem Fehler, meldet sie sich wieder.
- Der Befund fehlt dann im Kennzeichen, im Filter der Liste, in der API und in den Kennzahlen
  des [Monitorings](monitoring.md); der Alarm endet mit der nächsten Auswertung. Das ist der
  Unterschied zum Quittieren eines Alarms: Eine Quittierung schaltet auf Zeit stumm, auch für
  ein neues Ereignis, und der Alarm kommt nach ihrem Ablauf zurück.
- Ein **Grund** ist freiwillig (höchstens 300 Zeichen). Die Seite zeigt, wer wann geklärt hat;
  **„Wieder öffnen“** nimmt die Markierung zurück.
- Steht der Alarm gerade, bekommen seine Ziele einen Hinweis „Geklärt: …“ mit Benutzer und
  Grund ([monitoring.md](monitoring.md), „Ich kümmere mich und Hinweise an die Ziele“).
- Markieren darf die Rolle „Benutzer“. Jede Änderung steht als „Befund als geklärt markieren“
  bzw. „Befund wieder öffnen“ im Änderungsprotokoll.
- Anders als „Überwachung ausschalten“ gilt die Markierung nur für das, was schon geschehen
  ist; die Prüfung selbst bleibt an.

**Nicht gebaut:** dasselbe für die anderen Prüfungen. Dienst, Support-Ende, Zertifikat und
Defender beschreiben einen Zustand; ihr Befund endet, sobald der Zustand behoben ist. Die eine
Ausnahme seit 3.72.0: eine Laufzeit ohne Support, siehe „Laufzeiten“.

## Laufzeiten: PHP, Java, .NET (seit 3.72.0)

Die Abfrage liest nur Metadaten und **startet keine der Laufzeiten**, auch nicht für ihre
Versionsangabe; ein Test hält fest, dass kein Skript einen solchen Aufruf enthält.

### Woran eine Laufzeit erkannt wird

| Laufzeit | Windows (`abfrage.ps1`, nur im langen Lauf) | Linux (`linux_abfrage.sh`) |
|---|---|---|
| PHP | `php-cgi.exe` oder `php.exe` in: den FastCGI-Anwendungen des IIS (`system.webServer/fastCgi`) und den Handlern der Sites (`system.webServer/handlers`), dem Programmpfad eines Dienstes, einem laufenden Prozess, dem Suchpfad des Systems, `C:\PHP` und `PHP` unter den Programmordnern (jeweils auch eine Ebene darunter). Version aus der Versionsangabe der Datei | Aus den Paketen, ein Eintrag je Zweig und Herkunft statt eines je Erweiterung: Debian und Ubuntu `php8.2-common`, `-cli`, `-fpm`, `-cgi`, `libapache2-mod-php8.2`; Red-Hat-Familie `php-common`, `-cli`, `-fpm`, `-cgi` und daneben `php83-php-…`. Das geht auch ohne den neuen Sammelteil |
| Java | Ordner mit `bin\java.exe`: unter `Java`, `Eclipse Adoptium`, `Microsoft`, `Zulu`, `Amazon Corretto`, `OpenJDK`, `RedHat` in den Programmordnern, `JAVA_HOME` und Suchpfad des Systems, Ziele der Installer, Schlüssel der Java-Installer in der Registry, Programmpfad eines Dienstes, laufender Prozess. Version und Hersteller aus der Datei `release`, ohne sie aus der Versionsangabe von `java.exe` | Dateien `release` unter `/usr/lib/jvm/*`, `/usr/java/*`, `/opt/*`, `/opt/*/*`, `/usr/local/*` (ohne Verweise) |
| .NET | Ordner je Version unter `dotnet\shared\Microsoft.NETCore.App` in den Programmordnern | dasselbe unter `/usr/lib/dotnet`, `/usr/lib64/dotnet`, `/usr/share/dotnet`, `/opt/dotnet` |
| .NET Framework | Registry `NET Framework Setup\NDP\v4\Full`: Die Zahl `Release` bestimmt die Version (Tabelle von Microsoft Learn), nicht der Versionstext | – |

Gespeichert je Laufzeit: Produkt, Zweig (z. B. 8.2, 17, 8.0), genaue Version, Hersteller bzw.
Build (bei PHP unter Windows mit „TS“ oder „NTS“, wenn die Bibliothek daneben es zeigt), Pfad,
Herkunft, woraus die Angabe gelesen wurde, wodurch und von wem sie genutzt wird, zuerst und
zuletzt gesehen.

| Herkunft | Bedeutung |
|---|---|
| Paket der Distribution | Maintainer (dpkg) bzw. Vendor (rpm) gehört zur Distribution des Servers |
| Paket aus einem fremden Repository | anderer Hersteller, oder Sury (`debsuryorg` in der Version) bzw. Remi (`Remi's RPM repository`, `.remi`) |
| Installer | Windows: Der Ordner liegt unter dem Ziel eines Installers oder steht in einem Schlüssel der Java-Installer |
| ZIP oder Kopie | Windows: keine Spur eines Installers |
| Bestandteil des Betriebssystems | .NET Framework |
| unbekannt | Paket ohne Hersteller, unbekannte Distribution, .NET unter Windows, Java oder .NET unter Linux ohne passendes Paket |

„Nutzung“ nennt, wodurch eine Laufzeit läuft: **IIS** (FastCGI-Anwendung oder Handler einer
Site, mit den Namen der Sites), **PHP-FPM** (ein Pool ist eingerichtet), **Apache-Modul**,
**Dienst** (Windows: Das Programm eines nicht abgeschalteten Dienstes ist die Laufzeit selbst;
Linux: Der Dienst `php8.2-fpm` bzw. `php-fpm` läuft), **laufender Prozess** (nur Windows mit
Administratorrechten). Leer heißt „nicht festgestellt“, nicht „ungenutzt“.

**Nicht gelesen ist nicht „keine“.** Die Seite des Servers unterscheidet: „Die letzte Abfrage
hat die Laufzeiten nicht gelesen“ (älteres Skript, Meldung ohne das Feld), „Keine Laufzeit
gefunden“ (gelesen, nichts da) und, was ohne Administratorrechte fehlt (`missing` nennt
„Laufzeiten: IIS-Konfiguration“ und „Laufzeiten: Prozesse“). Liest eine Abfrage die Laufzeiten
nicht, bleibt der letzte Stand mit seinem Datum stehen; PHP aus den Paketen folgt jeder Meldung.

### Support-Ende

Die Termine stehen fest im Code (`systems/runtime_support.py`, Stand im Feld „Termine“ der
Seiten) und werden mit jedem Release gepflegt; ein Test schlägt fehl, sobald eine Tabelle keinen
Zweig mehr kennt, der noch 90 Tage Support hat. **Welches Ende gilt, bestimmt die Herkunft:**

| Fall | Es gilt |
|---|---|
| Paket der Distribution, Debian | das Support-Ende der Distribution (wie in der Prüfung „Support-Ende“) |
| Paket der Distribution, RHEL, Rocky Linux, AlmaLinux | das Ende des Application Stream laut Red Hat; „Full Life“ heißt bis zum Ende der Distribution |
| alles andere von PHP und .NET | php.net bzw. Microsoft |
| Java, nicht aus der Distribution | je Hersteller: Eclipse Temurin (adoptium.net), Oracle JDK (Ende des Premier Support; der kostenpflichtige Extended Support steht als Hinweis daneben), Microsoft Build of OpenJDK |
| .NET Framework | bis 4.6.1 feste Termine von Microsoft, ab 4.6.2 das Support-Ende von Windows |
| unbekannter Zweig, unbekannter Java-Hersteller, Paket mit offener Herkunft, Distribution ohne bekannten Termin | **unbekannt**: kein Kennzeichen, kein Alarm |

Ein PHP 8.2 aus Debian 12 endet deshalb nicht am 31.12.2026 wie bei php.net, sondern mit
Debian 12.

### Anzeige, Filter, Export

- **Seite des Servers**, Reiter „Anwendungen“, Abschnitt „Laufzeiten“: je Laufzeit Version,
  Hersteller, Pfad, Herkunft, Nutzung und Support mit der Grundlage des Termins. Der Abschnitt
  „Prüfungen“ nennt, was offen ist.
- **Übersicht** `/systems/runtimes` (Knopf „Laufzeiten“): alle Laufzeiten aller Server, zu
  filtern nach Laufzeit, „Version kleiner als“ (vergleicht Zahlen: 8.10 ist größer als 8.3),
  Support (ohne Support, endet in … Tagen, im Support, unbekannt) und „nur genutzte“. Sie nennt
  auch, auf wie vielen Servern die Laufzeiten noch nicht gelesen wurden.
- **Export** `/systems/runtimes.csv` mit denselben Filtern: Server, Laufzeit, Version,
  Hersteller, Pfad, Herkunft, Nutzung, Genutzt von, Support bis, Support, Grundlage, Quelle,
  Zuerst gesehen, Zuletzt gesehen.
- **Serverliste**: Kennzeichen und Filter „Laufzeit: Support-Ende“.

### Prüfung, Ausnahmen, geklärt, Benachrichtigung

- Als Befund zählt eine Laufzeit **ohne Support** oder mit einem Ende innerhalb der Warnfrist
  (`SYSTEMS_RUNTIME_WARN_DAYS`, Vorgabe 90 Tage).
- **Ausnahmen** (`SYSTEMS_RUNTIME_EXCLUDE`) nehmen einen Zweig auf allen Servern aus. Die
  Laufzeit bleibt im Inventar und trägt dort den Hinweis „Ausnahme“.
- **„Als geklärt markieren“** an der Laufzeit auf der Seite des Servers, mit freiwilligem Grund:
  gilt je Server und Zweig. Die Markierung merkt sich, ob der Support beim Markieren schon zu
  Ende war. Wer „endet bald“ klärt, wird mit dem tatsächlichen Ende erneut gemeldet; was nach
  dem Ende geklärt wurde, bleibt still, bis jemand „Wieder öffnen“ wählt. Markieren darf die
  Rolle „Benutzer“; beides steht im Änderungsprotokoll.
- **Benachrichtigung** über das [Monitoring](monitoring.md): Die Kennzahl
  `portal_system_finding` trägt die Prüfungen `runtime_ended` und `runtime_ending`, daraus die
  Alarme `LaufzeitOhneSupport` und `LaufzeitSupportEndet` (beide Warnung, je Server). Sie
  laufen über die vorhandenen Abonnements; Ausnahmen und „geklärt“ gelten auch für sie. Welche
  Laufzeit gemeint ist, steht auf der Seite des Servers, zu der der Alarm führt.

## Dienste starten und Server neu starten (seit 3.51.0)

Nur an Windows-Servern. Das Portal ändert sonst nichts an einem Server; diese drei Wege sind die
Ausnahme.

### Dienst von Hand starten

In der Liste „Dienste“ auf der Seite eines Servers hat jeder Dienst, der laut letzter Abfrage
steht und nicht deaktiviert ist, den Knopf **„Starten“**. Oben in der Liste stehen die Dienste,
die die Prüfung „Dienst steht“ meldet (Start „automatisch“, aber gestoppt).

Der Knopf führt auf ein Formular, das wie die Installation in [Software](software.md) nach einem
**Konto mit lokalen Administratorrechten auf dem Server und seinem Passwort** fragt. Das Konto
ist mit dem angemeldeten Benutzer vorbelegt. Das Portal startet den Dienst über WinRM mit diesem
Konto und wartet bis zu 60 Sekunden, bis er läuft. Danach steht er in der Liste als „läuft“; die
nächste Abfrage liest den Zustand ohnehin neu. Scheitert der Start, bleibt das Formular mit dem
Grund stehen (Anmeldung abgelehnt, Zugriff verweigert, Dienst läuft nach 60 Sekunden nicht, Meldung
des Servers).

Stoppen, neu starten und den Starttyp ändern kann das Portal nicht.

### Server neu starten

Oben auf der Seite des Servers steht **„Server neu starten“**. Das Formular fragt nach dem
**Grund** (Pflicht, höchstens 200 Zeichen), dem Konto und dem Passwort. Der Server fährt 60
Sekunden nach der Anforderung herunter und startet neu (`shutdown /r /t 60`, geplant). Wer dort
angemeldet ist, sieht in dieser Zeit den Hinweis von Windows mit dem Grund. Der Grund steht mit
dem Namen des Benutzers auch im Systemprotokoll des Servers (Ereignis 1074).

Das Portal bricht einen angeforderten Neustart nicht ab; innerhalb der 60 Sekunden geht das auf
dem Server mit `shutdown /a`.

### Wer darf

Beide Knöpfe sieht **jeder Benutzer der Anwendung, auch „Nur-Lesen“**. Ob jemand darf,
entscheidet der Server am eingegebenen Konto: Ohne lokale Administratorrechte dort lehnt er ab.
Der zweite Faktor ist damit das Administratorkonto. Die Ausnahme für „Nur-Lesen“ steht im
`AccessGuard` (`web/common.py`, `_CONTROL_POSTS`) und gilt genau für
`POST /systems/systems/<n>/control/service` und `/control/restart`.

Das Passwort nutzt das Portal für den einen Aufruf. Es steht danach weder in der Datenbank noch
im Protokoll noch in einer Fehlermeldung. Erreicht wird der Server wie bei der Inventarisierung:
Port, HTTPS und Verfahren aus Verwaltung → Anbindungen, und nur Adressen in den erlaubten Netzen.

### Automatischer Start je Dienst

Je Dienst eines Servers lässt sich einstellen, dass das Portal ihn selbst wieder startet. Vorgabe
für alle Dienste ist **„keiner“**. Einstellen: Liste „Dienste“, Spalte „Automatischer Start“,
„einstellen“ (Rolle „Benutzer“).

| Feld | Vorgabe | Bereich |
|---|---|---|
| Versuche | keiner | 1 bis 3 |
| Wartezeit zwischen den Versuchen | 5 Minuten | 1 bis 60 Minuten |

- **Konto:** das der Inventarisierung, nicht ein eingegebenes. Deshalb gibt es die Spalte nur an
  Servern, deren Inventarisierung auf **„automatisch“** steht, und nur, wenn die Abfrage durch
  das Portal eingeschaltet ist; nicht bei „extern“ und „keine“. Das Konto braucht zum Starten
  Administratorrechte auf dem Server (wie für den Laufstatus). Ohne sie scheitert jeder Versuch
  mit „Zugriff verweigert“.
- **Auslöser:** jede gespeicherte Abfrage des Servers, die volle wie der kurze Lauf. Steht der
  Dienst dann, beginnt die Folge: Versuch, bis zu 60 Sekunden warten, ob er läuft, sonst die
  Wartezeit und der nächste Versuch. Wie schnell das Portal einen Ausfall bemerkt, hängt also am
  Abstand des kurzen Laufs (Vorgabe 15 Minuten).
- **Alarm:** Solange Versuche offen sind, meldet die Prüfung „Dienst steht“ den Dienst nicht,
  weder in der Liste noch im Monitoring, in der API oder im Reifegrad. Die Seite des Servers
  nennt ihn unter „Automatischer Start läuft noch“. Erst wenn alle Versuche gescheitert sind,
  kommt das Kennzeichen und damit der Alarm.
- **Neue Folge:** Läuft der Dienst wieder, stehen beim nächsten Ausfall wieder alle Versuche
  bereit. Ein Dienst, der immer wieder ausfällt und sich jedes Mal starten lässt, löst deshalb
  keinen Alarm aus; die Versuche stehen im Änderungsprotokoll.
- **Mit Absicht gestoppt:** Auch dann startet das Portal den Dienst wieder. Vor Wartungsarbeiten
  „keiner“ wählen. Deaktivierte Dienste startet das Portal nie.
- Die Wartezeit läuft im Speicher des Portals. Ein Neustart des Portals bricht eine laufende
  Folge ab; die nächste Abfrage setzt sie mit den verbliebenen Versuchen fort.

#### Abhängigkeiten zwischen Diensten (seit 3.62.0 eine eigene Einstellung)

Je Dienst lässt sich pflegen, welche anderen Dienste er braucht, auf demselben oder einem
anderen Server. Das geht für jeden Server mit gemeldeten Diensten, auch Linux und „extern“, und
hängt nicht am automatischen Start. Gepflegt wird an einer Stelle: in der Liste der Dienste auf
der Seite des Servers, Spalte „Abhängigkeiten“, Link „pflegen“ (Rolle „Benutzer“). Vorgabe:
keine. Bis 3.61 stand das Feld im Formular „Automatischer Start“ und galt nur dort; bestehende
Einträge bleiben erhalten.

- **Spalte „Abhängigkeiten“:** zeigt je Dienst, was er braucht (mit Stand, wenn es nicht läuft)
  und von wie vielen Diensten er gebraucht wird.
- **Abhängigkeitsbaum:** Die Seite „Abhängigkeiten“ (Knopf oben in der Anwendung) zeigt alles
  Gepflegte als eingerückten Baum: oben ein Dienst, den kein anderer braucht, darunter, was er
  braucht, über Servergrenzen und mit dem Stand der letzten Abfrage. Der Filter „Server“ zeigt
  die Bäume, in denen der Server vorkommt. Ein Klick auf einen Dienst zeigt ihn allein in beide
  Richtungen: „Braucht“ und „Wird gebraucht von“. Äste lassen sich zuklappen; ab 12 Stufen
  bricht die Darstellung ab und verweist auf den Dienst.
- **SAP-Systeme** (seit 3.69.0, mit eingeschalteter Anwendung SAP): Unter den Bäumen steht je
  HANA-Datenbank, auf welchem Server sie läuft. Grundlage ist der Host aus dem Bericht von
  `hana-abfrage.py`; er gehört zu einem Server, wenn der volle Name gleich ist oder der Kurzname
  nur einmal vorkommt (Groß- und Kleinschreibung zählen nicht). Sonst steht „kein eindeutiger
  Server“. Der Filter „Server“ wirkt auch hier. Wozu: [monitoring.md](monitoring.md),
  „Unterdrückung“.
- **Neustart eines Servers:** Das Formular nennt die Dienste anderer Server, die direkt oder über
  Zwischenschritte von Diensten dieses Servers abhängen. Es ist ein Hinweis; das Portal hält
  den Neustart deshalb nicht auf.
- **Automatischer Start:** Ist er für den Dienst eingestellt, sind die Abhängigkeiten seine
  Voraussetzungen (nächster Abschnitt). Das Formular „Automatischer Start“ zeigt die Liste nur
  an und verweist auf die Pflege. „Keiner“ beim automatischen Start löscht die Abhängigkeiten
  nicht mehr.
- Einen eigenen Alarm lösen Abhängigkeiten nicht aus. Jede Änderung steht im Änderungsprotokoll
  („Abhängigkeiten eines Dienstes ändern“).

#### Voraussetzungen: erst starten, wenn andere Dienste laufen (seit 3.60.0)

Hat ein Dienst mit automatischem Start Abhängigkeiten, müssen sie laufen, bevor das Portal ihn
startet. Die Eingabe im Formular „Abhängigkeiten“:

| Eingabe je Zeile | Bedeutung |
|---|---|
| `Dienstname` | Dienst desselben Servers |
| `Server/Dienstname` | Dienst eines anderen Servers aus dem Portal; `Server\Dienstname` geht auch |

- **Suchfeld:** „Dienst im Inventar suchen und hinzufügen“ schlägt beim Tippen bis zu 20
  gemeldete Dienste vor, die des Servers zuerst. Gesucht wird in Name und Anzeigename des Dienstes
  und im Namen des Servers; `Server/Teil` sucht auf Servern, deren Name so beginnt. Die Auswahl
  kommt als Zeile in die Liste. Ohne JavaScript fehlt das Suchfeld, die Liste lässt sich von Hand
  füllen.
- Der Server muss im Portal stehen (ein Kurzname genügt, wenn er eindeutig ist), der Dienst muss
  von ihm gemeldet sein; Name oder Anzeigename, Groß- und Kleinschreibung zählen nicht.
  Höchstens 10 je Dienst. Die Voraussetzung darf auf einem Linux-Server liegen.
- **Alle oder einer:** Bei mehreren Voraussetzungen müssen alle laufen (Vorgabe) oder es genügt
  eine, etwa bei zwei gleichwertigen Datenbankservern. Das stellt das Formular „Automatischer
  Start“ ein; im Baum stehen immer alle.
- **Nicht abwarten (seit 3.62.0):** Die dritte Wahl im selben Formular. Das Portal startet den
  Dienst dann sofort, auch wenn eine Abhängigkeit nicht läuft; gedacht für Dienste, die ohne sie
  hochkommen. Die Abhängigkeiten bleiben gepflegt und stehen weiter im Baum und im Hinweis beim
  Neustart. Die Warnung `DienstWartetAufVoraussetzung` kommt für diesen Dienst nicht. „Starten“
  von Hand prüft die Abhängigkeiten ohnehin nicht.
- **Warten kostet keinen Versuch.** Solange die Voraussetzungen nicht laufen, startet das Portal
  den Dienst nicht; die Versuche bleiben stehen. Die Seite des Servers zeigt „wartet auf …“.
- **Stand:** der der letzten Abfrage des Servers der Voraussetzung, also bis zu einen kurzen Lauf
  alt (Vorgabe 15 Minuten). Das Portal fragt vor dem Start nicht eigens nach.
- **Reihenfolge:** Hat die Voraussetzung selbst einen automatischen Start, läuft der zuerst;
  sobald sie läuft, kommt der wartende Dienst sofort an die Reihe, auch auf einem anderen
  Server. Ohne eigenen automatischen Start fasst das Portal die Voraussetzung nicht an: Der
  wartende Dienst startet nach der nächsten Abfrage, die sie als laufend meldet.
- **Alarm:** Startet das Portal die Voraussetzung gerade selbst, wartet „Dienst steht“ für beide.
  Sonst hält nichts den Alarm zurück, und nach 5 Minuten kommt zusätzlich die Warnung
  `DienstWartetAufVoraussetzung` mit Dienst, Server und dem, was nicht läuft. Sie kommt auch für
  Dienste mit Start „manuell“, die „Dienst steht“ nicht meldet.
- **Kein Kreis:** Zwei Dienste, die aufeinander warten, lehnt das Formular ab.
- Abhängigkeiten, die in Windows selbst am Dienst eingetragen sind, startet Windows beim Start
  ohnehin mit; das Feld ist für alles gedacht, was Windows nicht kennt, vor allem Dienste auf
  anderen Servern.
- Wird ein Server gelöscht, entfallen seine Dienste als Voraussetzung. Meldet ein Server den
  Dienst nicht mehr, gilt die Voraussetzung als nicht erfüllt („nicht gemeldet“).

**Nicht geprüft:** der Start eines Dienstes und der Neustart gegen einen echten Server über
WinRM. Geprüft sind die Skripte lokal (Windows PowerShell 5.1 und PowerShell 7: laufender Dienst,
unbekannter Dienst, Name mit Anführungszeichen und Platzhaltern) und der Ablauf im Portal mit
einem nachgestellten Server.

## Nutzung in den anderen Anwendungen

Seit 1.31.0, jeweils nur, wenn „Server / Systeme“ läuft und für den Namen eine Meldung vorliegt:

- **Firewall-Management, Server anlegen:** Die Vorschläge für den Namen enthalten die gemeldeten
  Systeme, zu denen es noch keinen Server gibt. „Adresse nachschlagen“ nimmt die Adressen und das
  Netz aus der Meldung; das DNS wird nur ohne Meldung gefragt. Das VLAN steht in keiner Meldung
  und kommt weiter von einem erfassten Server im selben Netz oder von Hand.
- **Firewall-Management, Serveransicht:** Meldet das System andere Adressen als eingetragen,
  steht das dort, getrennt nach „gemeldet, aber nicht eingetragen“ und „eingetragen, aber nicht
  gemeldet“. Geändert wird nichts von selbst, weil Regeln an den Adressen hängen.
- **Zertifikatsinventar:** „Server / System“ schlägt die gemeldeten Systeme mit vor. „Ziel
  eintragen“ in der Überwachung schlägt ihre vollständigen Namen vor.
- **Monitoring, Wartungsfenster (seit 3.66.0):** Wer das Monitoring sieht, findet auf der Seite
  des Servers den Abschnitt „Wartungsfenster“ mit den wiederkehrenden Wartungen und ihren
  nächsten Terminen; bearbeitet werden sie unter Monitoring → Wartung
  ([monitoring.md](monitoring.md#wartungsfenster-seit-3660)). Seit 4.6.0 stehen dort auch die
  Fenster für alle Server und für das Team des Servers, gekennzeichnet mit „alle Server“
  oder „Team X“.
- **Vorschlagsliste „Server / System“:** Sie ist seit 1.34.0 die Liste der Systeme. Ein neuer
  Eintrag legt ein System an, Umbenennen benennt das System um; beides verlangt einen
  vollständigen Namen.

## Kurzer Lauf (seit 3.2.0)

Zwischen zwei vollen Abfragen oder Meldungen liest ein kurzer Lauf nur, was sich schnell ändert
und Alarme auslöst: ausstehender Neustart und letzter Start, Laufwerke, Dienste, geplante
Aufgaben samt Verlauf, unerwartete Neustarts und seit 3.60.0 die Auslastung (siehe unten). Letztes Update, Software, Ordnergrößen,
Zertifikate, IIS und Defender bleiben der vollen Abfrage (Standard alle 24 Stunden).

| Inventarisierung | Wer liest | Takt |
|---|---|---|
| automatisch | das Portal, in Blöcken wie die volle Abfrage (`INVENTORY_PARALLEL`) | `INVENTORY_STATE_MINUTES`, Standard 15; 0 = aus, sonst 5 bis 1440 |
| extern | das Sammelskript mit `-State` (Windows) bzw. `--state` (Linux) | so oft, wie die Aufgabe auf dem Verwaltungsrechner läuft; empfohlen alle 15 Minuten |
| keine | niemand | – |

- Das Portal übernimmt aus einem kurzen Lauf nur die gelesenen Teile. Verlauf, Meldungszähler,
  „letzte Meldung“, Inventarisierung und die Messpunkte der Speicherplatz-Prognose bleiben, wie
  die letzte volle Abfrage sie gesetzt hat. Was nicht lesbar war, bleibt stehen.
- Die Seite des Servers nennt den Zeitpunkt („Zustand … zuletzt gelesen“).
- Ein gescheiterter kurzer Lauf ändert nichts: „Inventarisierung fehlgeschlagen“, Pausieren und
  der Abstand der vollen Abfrage hängen allein an der vollen Abfrage. Der Fehlschlag steht im
  Protokoll und auf der Seite Info unter „Letzte Läufe“.
- Ein kurzer Lauf beginnt erst nach der ersten erfolgreichen vollen Abfrage; pausierte Server
  lässt er aus.
- Windows, Sammelskript: `.\system-abfrage.ps1 -ServerFile .\server.txt -State -PortalUrl … -TokenFile …`
  schreibt die Datensätze nach `zustand\` statt `json\`, lässt die CSV-Tabellen der vollen
  Abfrage stehen und sendet an `POST /api/v1/systems/state`. Eine eigene geplante Aufgabe alle
  15 Minuten neben der täglichen vollen Abfrage.
- Linux, Sammelskript: `linux-abfrage.py … --state` sendet denselben Datensatz an
  `/api/v1/systems/state`. Geplante Aufgaben kennt die Linux-Abfrage nicht.
- Ob ein Server überhaupt erreichbar ist, sagt der kurze Lauf nicht verlässlich; das ist Sache
  des geplanten Heartbeats ([monitoring.md](monitoring.md)).

## Auslastung: CPU und Arbeitsspeicher (seit 3.60.0)

Jede volle Abfrage und jeder kurze Lauf liest die Auslastung mit, unter Windows und Linux.

- **CPU als Mittelwert, nicht als Stichprobe.** Gelesen werden zwei Zähler seit dem Start des
  Servers: die Leerlaufzeit aller Prozessoren und die Zeit dazu. Aus zwei Läufen rechnet das
  Portal die mittlere Auslastung dazwischen (`1 − Leerlauf/Zeit`). Mit dem kurzen Lauf alle 15
  Minuten ist jeder Wert ein Mittel über 15 Minuten; mit `INVENTORY_STATE_MINUTES` = 5 über 5.
  Eine Stichprobe im Augenblick der Abfrage läse vor allem deren eigene Last.
- **Kein Mittelwert** nach dem ersten Lauf, nach einem Neustart des Servers (die Zähler beginnen
  neu) und wenn zwei Läufe mehr als 2 Stunden auseinanderliegen. Ist der kurze Lauf aus
  (`INVENTORY_STATE_MINUTES` = 0), gibt es deshalb keine CPU-Auslastung.
- **Arbeitsspeicher:** der verfügbare Anteil beim letzten Lauf. Unter Linux `MemAvailable`: Der
  Cache zählt als verfügbar. Unter Windows „verfügbar“ wie im Task-Manager.
- **Seite des Servers**, Abschnitt „Gemeldete Daten“, Zeile „Auslastung“: CPU mit der Länge des
  Fensters, Arbeitsspeicher in Prozent und GB, Zeitpunkt, dazu die Schwellen, die für diesen
  Server gelten. Ein Wert über der Warnschwelle ist hervorgehoben.
- **Schwellen je Server** (Rolle mit Schreibrecht): „Schwellen dieses Servers ändern“. Vier
  Prozentwerte, leer = Vorgabe aus Verwaltung → Monitoring; „Auslastung dieses Servers nicht
  überwachen“ schaltet die Alarme für diesen Server ab, die Werte werden weiter gelesen. Die
  Haltezeiten (wie lange ein Wert die Schwelle verletzen muss) gelten für alle Server.
- **Verlauf:** hält Prometheus, nicht die Datenbank des Portals; zu sehen im Dashboard
  „Portal: Server“ in Grafana. Alarme: [monitoring.md](monitoring.md), „Alarme und Schwellen“.
- **Server auf „extern“:** Die Sammelskripte liefern den Teil `load` mit, sobald sie aus diesem
  Stand stammen. Ältere Skripte melden weiter, nur ohne Auslastung.
- **Nicht lesbar:** Fehlen dem Konto unter Windows die Rechte für den Leistungsindikator und für
  WMI, steht „CPU-Auslastung“ unter „nicht lesbar“; der Arbeitsspeicher kommt trotzdem.
- **Nicht gemessen:** die zusätzliche Last des kurzen Laufs bei vielen Servern. Ein Konto ohne Administratorrechte liest die Zähler nur mit der Gruppe
  „Leistungsüberwachungsbenutzer“ (Tabelle „Rechte“ oben).

## Daten senden

Die Skripte liegen im Windows-Paket im Ordner `skripte` (seit 2.16.0; vorher fehlten sie dort),
im Repository unter `deploy/skripte`. Für Linux: „Linux-Server“ oben.

Das Skript [system-abfrage.ps1](../deploy/skripte/system-abfrage.ps1) fragt Windows-Server ab und
sendet das Ergebnis:

```powershell
# Token einmal in eine Datei legen, die nur das ausführende Konto lesen darf.
.\system-abfrage.ps1 -ServerFile .\server.txt -PortalUrl https://portal.firma.example -TokenFile .\token.txt
```

**Vorgesehener Betrieb:** eine geplante Aufgabe auf einem Verwaltungsrechner, unter einem Konto,
das auf allen Servern der Liste Rechte hat (PowerShell-Remoting, in der Regel lokaler
Administrator). Sie fragt täglich alle Server ab und sendet die Ergebnisse. So liegen Serverliste
und Token an genau einer Stelle, und auf den Servern selbst wird nichts installiert.

- `server.txt`: ein Server je Zeile, leere Zeilen und Zeilen mit `#` zählen nicht. `localhost`
  fragt den eigenen Rechner ohne Remoting ab; damit kann das Skript auch auf einem einzelnen
  Server selbst laufen, der per Remoting nicht erreichbar ist.
- Ohne `-PortalUrl` schreibt das Skript nur CSV- und JSON-Dateien.
- Mit `-FolderPath 'C:\Temp', 'D:\Ablage'` misst es die Größe dieser Ordner auf jedem Server
  (seit 2.11.0, siehe „Ordnergrößen“ oben). Ohne die Angabe meldet es keine Ordner, und die
  Seite des Servers zeigt nach der nächsten Meldung keine mehr.
- Das Token legt ein Admin auf der Seite API → Tokens an (seit 4.0.0): Art „nur schreiben“,
  Anwendung Server / Systeme ([api.md](api.md)). Es steht nie im Befehl, nur in der Datei; die
  Datei enthält nur das Token und sollte nur für das Konto der Aufgabe lesbar sein.
- Ergebnis je Lauf im Ausgabeordner: `systeme.csv`, `software.csv`, `fehler.csv` (nicht
  abgefragt) und `sendefehler.csv` (vom Portal nicht angenommen, mit HTTP-Status). Exit 2, wenn
  eine der beiden Fehlerlisten nicht leer ist; das eignet sich als Signal für die Aufgabenplanung.
- Das Skript liest auf den Servern nur und ändert dort nichts.

## Format der Meldung

`POST /api/v1/systems/report`, JSON in UTF-8, höchstens 1 MB:

```json
{
  "name": "web01",
  "fqdn": "web01.firma.example",
  "os": {"family": "windows", "name": "…", "version": "…", "build": "…",
         "last_boot": "2026-11-14T06:00:00Z", "last_update": "2026-11-12",
         "display_version": "24H2", "revision": "32230", "reboot_pending": false},
  "hardware": {"cpu": "…", "cores": "4", "logical": "8", "memory": "17179869184"},
  "load": {"cpu_idle": "943235130208", "cpu_total": "134417016387757918",
           "memory_total": "17179869184", "memory_available": "6442450944"},
  "addresses": [{"ip": "192.0.2.10", "prefix": "24"}],
  "software": [{"name": "…", "version": "…", "publisher": "…", "installed": "2026-10-01",
                "key": "Notepad++", "upgrade_code": ""}],
  "disks": [{"name": "C:", "label": "…", "filesystem": "NTFS", "size": "85899345920", "free": "64424509440"}],
  "folders": [{"path": "C:\\Temp", "exists": true, "size": "1073741824", "files": "1200", "complete": true, "reason": ""}],
  "services": [{"name": "W3SVC", "display_name": "…", "status": "Running", "start_type": "Automatic", "account": "LocalSystem", "path": "…"}],
  "certificates": [{"store": "My", "sha256": "…64 Hex-Zeichen…", "subject": "CN=…", "issuer": "…",
                    "not_before": "2026-01-01T00:00:00Z", "not_after": "2027-01-01T00:00:00Z",
                    "serial": "…", "friendly_name": "", "private_key": true, "dns": ["…"],
                    "thumbprint": "…40 Hex-Zeichen…"}],
  "tasks": [{"path": "\\Firma\\Sicherung", "enabled": true, "state": "Ready",
             "last_run": "2026-11-20T02:00:00Z", "last_result": "0",
             "next_run": "2026-11-21T02:00:00Z", "missed": "0", "account": "S-1-5-18"}],
  "events": [{"time": "2026-11-18T04:12:00Z", "id": "41", "source": "Microsoft-Windows-Kernel-Power"}],
  "iis": [{"site": "Portal", "state": "Started", "protocol": "https",
           "binding": "*:443:portal.firma.example", "host": "portal.firma.example",
           "thumbprint": "…40 Hex-Zeichen…", "store": "MY"}],
  "defender": {"state": "present", "mode": "Normal", "realtime": true,
               "signature_updated": "2026-11-20T04:51:39Z", "source": "cim"},
  "missing": []
}
```

| Feld | Regel |
|---|---|
| `name` | Pflicht: der vollständige Name (FQDN), höchstens 253 Zeichen. Darüber findet das Portal das System, ohne Groß- und Kleinschreibung. Ein Kurzname wird aus `fqdn` oder über das DNS ergänzt, sonst antwortet die API mit 422 (seit 1.33.0; bis 1.32.x 1 bis 100 Zeichen ohne diese Regel) |
| `os.family` | `windows`, `linux` oder `other` |
| `load` (seit 3.60.0) | freiwillig, auch im kurzen Lauf. `cpu_idle` und `cpu_total`: Zähler seit dem Start des Servers (Leerlaufzeit aller Prozessoren und die Zeit dazu) in derselben Einheit, ganze Zahlen; das Portal rechnet aus zwei Meldungen den Mittelwert. `memory_total`, `memory_available` in Byte. Was nicht lesbar ist, bleibt leer |
| `os.last_boot` | Zeitpunkt nach ISO 8601 mit Zeitzone |
| `os.last_update`, `software[].installed` | Datum `JJJJ-MM-TT` oder leer |
| `addresses` | höchstens 64. Das Netz rechnet das Portal aus `ip` und `prefix`; ein mitgesendetes `network` wird nicht übernommen |
| `software` | höchstens 5000 Einträge; Einträge ohne Namen fallen weg, gleiche Paare aus Name und Version zählen einmal |
| `folders` | seit 2.11.0, freiwillig, höchstens 50: `path` (Pflicht), `exists`, `size` in Byte, `files`, `complete` (false = Mindestwert), seit 2.12.0 `reason` (`time` oder `access`). Jede Meldung ersetzt die Ordner des Systems |
| `tasks`, `events`, `iis` | seit 2.15.0, freiwillig. `null` oder fehlend heißt „nicht gelesen“, `[]` heißt „keine“. `tasks` höchstens 1000: `path` (Pflicht), `enabled`, `state` (`Ready`, `Running`, `Disabled`, `Queued`, `Unknown`), `last_run` und `next_run` (ISO 8601, leer = nie), `last_result` (LastTaskResult als Zahl, auch negativ), `missed`, `account`. `events` höchstens 200: `time`, `id`, `source`. `iis` höchstens 500 Bindungen: `site` (Pflicht), `state`, `protocol`, `binding` (`IP:Port:Host`), `host`, `thumbprint` (SHA-1), `store`. Jede Meldung ersetzt diese Teile |
| `defender` | seit 2.15.0, freiwillig: `state` `present` oder `absent` (nicht installiert); bei `present` `mode` (AMRunningMode), `realtime`, `signature_updated`, `source` (`cim` oder `registry`) |
| `certificates[].der` | seit 2.17.0, freiwillig: das Zertifikat selbst als Base64 (DER), nur der öffentliche Teil; muss zu `sha256` passen. Damit lässt es sich auf der Seite des Servers ins Zertifikatsinventar übernehmen |
| `services[].trigger`, `certificates[].thumbprint` | seit 2.15.0, freiwillig: Start über einen Auslöser; SHA-1-Fingerabdruck, über den IIS ein Zertifikat bindet |
| `missing` | was das Skript nicht lesen konnte, z. B. `geplante Aufgaben`, `Systemprotokoll`, `IIS`; höchstens 20 Einträge |
| `patches`, `hotfixes` | seit 3.59.0, freiwillig, für die Patch-Suche. `patches` (höchstens 3000): Bewertung des Clients des Configuration Manager, je Eintrag `article` (Nummer des KB-Artikels), `title`, `status` (`Installed` oder `Missing`; anderes bleibt weg), `scanned` (Zeitpunkt mit Zeitzone), `id`. `hotfixes` (höchstens 2000): Liste von Windows, je Eintrag `id` (z. B. `KB5143580`), `description`, `installed` (JJJJ-MM-TT). `null` oder fehlend heißt „nicht gelesen“ |
| `updates` | seit 3.59.0, freiwillig: bereitgestellte Updates aus dem Client des Configuration Manager, höchstens 500. `null` oder fehlend heißt „nicht gelesen“ (auch: kein Client), `[]` heißt „keines offen“. Je Eintrag `name` (Pflicht), `id`, `article` (Nummer des KB-Artikels), `state` (`EvaluationState`, 0 bis 23), `deadline`, `available`, `restart_deadline` (Zeitpunkte mit Zeitzone), `error` (Fehlercode als Zahl), `percent`, `url` |
| `runtimes` | seit 3.72.0, freiwillig: Laufzeiten, höchstens 500. `null` oder fehlend heißt „nicht gelesen“, `[]` heißt „keine“. Je Eintrag flach und als Text: `product` (`php`, `java`, `dotnet`, `dotnet-framework`; anderes bleibt weg), `version`, `vendor`, `path`, `origin` (`distro`, `repo`, `msi`, `zip`, `os`, `unknown`), `source` (`registry`, `iis-fastcgi`, `fileversion`, `release-file`, `dotnet-folder`, `config`, …), `in_use` (durch Komma getrennt: `iis`, `fpm`, `mod_php`, `service`, `process`), `used_by`. Bei `dotnet-framework` dazu `release` (Zahl aus der Registry). Ohne `version` zählt ein Eintrag nur mit `cycle` (Zweig, z. B. `8.2`): Das sind die Hinweise des Linux-Sammelteils, wodurch ein PHP aus den Paketen genutzt wird |
| `containers` | seit 3.72.0, freiwillig: `docker` und/oder `podman`, wenn vorhanden. Der Inhalt von Containern wird nicht inventarisiert |
| `software[].key`, `software[].upgrade_code` | seit 1.39.0, freiwillig: Name des Uninstall-Schlüssels und bei MSI der UpgradeCode (mit oder ohne Klammern und Bindestriche). Die Anwendung [Software](software.md) ordnet darüber Produkte zu |

Antwort: Nummer des Systems, ob es neu angelegt wurde, Zahl der Änderungen und der Anwendungen.
Eine ungültige Meldung wird mit `422` abgelehnt, `detail` nennt das Feld. `GET /api/v1/systems`
liefert alle Systeme (Token mit Leserecht).

## Einstellungen

Verwaltung → Server / Systeme: Aufbewahrung des Verlaufs, Patch-Stand, Prognose, Prüfungen (seit 2.15.0), Inventarisierung durch das Portal (an/aus,
Zeitplan, Abstand des kurzen Laufs (seit 3.2.0), erlaubte Netze), Ordner für die Ordnergrößen. Konto, Passwort, Verfahren, HTTPS und der
SSH-Schlüssel stehen seit 3.36.0 unter Verwaltung → Anbindungen. Die Kachel steht unter Verwaltung → Anwendungen. Alle Einstellungen des Portals:
[konfiguration.md](konfiguration.md).

## Rollen

Wie in den anderen Anwendungen: Admins sehen alles, andere Benutzer brauchen eine Rolle in der
Anwendung (Verwaltung → Benutzer). Seit 1.41.0 gilt die Rolle auch fürs Schreiben: „Benutzer“
darf umbenennen, die Inventarisierung ändern, Abfragen starten, Namen bereinigen und löschen,
„Nur-Lesen“ nicht (bis 1.40 nur Admins). Seit 3.51.0 stellt „Benutzer“ auch den automatischen
Start eines Dienstes ein und schaltet die Überwachung eines Dienstes oder einer Aufgabe um. „Dienst starten“ und „Server neu starten“ darf dagegen jeder Benutzer
der Anwendung anstoßen, auch „Nur-Lesen“: Beide verlangen ein Konto mit Administratorrechten
auf dem Server. Konto und Passwort der Inventarisierung stehen in der
Verwaltung und bleiben Admins vorbehalten. Jede dieser Aktionen steht mit Namen im
Änderungsprotokoll.

## Änderungsprotokoll

Jede gelungene Aktion steht mit Namen und Ziel im Änderungsprotokoll (Verwaltung →
Änderungsprotokoll): „Server umbenennen“, „Server abfragen“, „Server abfragen (alle)“, „Inventarisierung
ändern“, „Server löschen (Inventar)“ und seit 3.46.0 „Server / Systeme: Sammeländerung“. Seit 3.51.0 dazu „Dienst starten“ (Server, Dienst, eingegebenes Konto), „Server neu starten“ (Server, Konto, Grund), beide auch bei einem Fehlschlag mit dem Grund, „Automatischen Start einstellen“, „Überwachung ändern“ (Server, Dienst oder Aufgabe, an oder aus), seit 3.63.0 „Befund als geklärt markieren“ und „Befund wieder öffnen“ (Server, Neustart oder Aufgabe, Grund; seit 3.72.0 auch „Laufzeit PHP 8.1“) und je Versuch „Dienst automatisch starten“ (Akteur „Automatischer Start“), seit 3.66.0 „Verantwortliche ändern“ (Server, Person, Vertretung, Text). Ein Passwort steht nie darin. Meldungen über die API stehen mit Methode und Pfad darin. Abgewiesene und gescheiterte Anfragen stehen mit
Methode und Pfad darin.

## API

Alle Endpunkte unter `/api/v1/systems` (Server lesen, Meldung, kurzer Lauf, Zustand, Laufwerke
und ihr Verlauf, Ordnergrößen, Prüfaufträge und Heartbeat der Zulieferer) stehen mit Anmeldung,
Tokens und Antworten in [api.md](api.md). Format der Meldung: „Format der Meldung“ oben; ein
kurzer Lauf für einen unbekannten Server antwortet `422`.

## Grenzen

- Für Linux gibt es `deploy/skripte/linux-abfrage.sh`/`.py` und die Abfrage per SSH (seit 2.16.0,
  siehe „Linux-Server“).
- Laufzeiten (seit 3.72.0, „Laufzeiten“ oben; bis dahin nur, soweit sie als Software oder Paket
  auftauchten). **Nicht erfasst:** Laufzeiten in Containern (nur der Hinweis, dass Docker oder
  Podman vorhanden ist), .NET Framework vor 4.5 und 3.5, ASP.NET Core und Windows Desktop als
  eigene Einträge, ein Java, das ein Dienst über einen Starter im eigenen Prozess lädt (die
  Installation wird gefunden, „Nutzung“ bleibt leer), PHP oder Java in einem Ordner, auf den
  nichts verweist. Unter Linux sagt „PHP-FPM“ nur, dass ein Pool eingerichtet ist.
- **Laufzeiten, nicht an echten Installationen geprüft:** der IIS-Teil des Windows-Skripts
  (gebaut nach der Dokumentation von `Microsoft.Web.Administration`; ohne Administratorrechte
  steht er in `missing`), die Versionsangabe eines echten `php-cgi.exe`, die Schlüssel der
  Java-Installer in der Registry, die Schreibweise des Herstellers in der Datei `release` und
  die Ablageorte von Remi. Was davon nicht zutrifft, ergibt einen fehlenden Wert oder
  „unbekannt“, keinen falschen Befund. Geprüft: der Sammelteil unter Windows PowerShell 5.1 an
  einem Rechner ohne Administratorrechte und an Attrappen-Ordnern.
- Das Portal prüft nicht, ob eine Meldung wirklich von dem genannten Server stammt. Wer das
  Token hat, kann für jeden Namen melden.
- Geprüft: Abfrage des eigenen Rechners, Senden an ein lokal gestartetes Portal, Ablehnung mit
  falschem Token (`HTTP 401`) und mit ungültiger Token-Datei.
- **Nicht geprüft:** die Abfrage über das Netz und viele Server gleichzeitig. Was ein Konto ohne
  lokale Administratorrechte liest, ist inzwischen gemessen: siehe „Rechte des Kontos“ oben.
