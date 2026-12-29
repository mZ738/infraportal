# SAP

Anwendung unter `/sap/`: Zustand der HANA-Datenbanken je SAP-System.

**Umfang:** Datenbanken, dazu Zertifikate, Sicherheitsstand und Backup-Größen der HANA, Jobs und
Fehler des ABAP-Systems (mit `schema`), Tagescheck, Messwerte, Grafana-Dashboard „SAP“ und Alarme
mit Bereich „SAP“ in den Benachrichtigungen. Siehe „Bekannte Grenzen“.

## So fließen die Daten

Das Portal erreicht die HANA-Server nicht. Das Skript `hana-abfrage.py` (Ordner `skripte` der
Auslieferung, im Repository `deploy/skripte`) läuft dort, wo die Datenbanken erreichbar sind,
fragt sie ab und meldet an die API des Portals. Es liest nur.

- **Ein SAP-System (SID)** hat in der Regel zwei Datenbanken: die System-DB und den Tenant. Jede
  ist ein Abschnitt in der Konfiguration des Skripts. Mehrere Systeme auf einem Host sind
  mehrere Abschnitte.
- **Das Portal legt System und Datenbank beim ersten Bericht an.** Von Hand pflegt man nur
  Beschreibung, Umgebung und das **Team**.
- **Team**: Ein neues System bekommt es beim ersten Bericht aus den Zuordnungsregeln unter
  Verwaltung → SAP → „Team nach SID“, eine Regel je Zeile („P* = Team A“, „H01 = Finanzen“; `*`
  steht für beliebigen Text, die erste passende gilt). Ein späterer Bericht ändert es nicht. Auf der
  Seite des Systems ist es Pflicht, wenn man die Angaben speichert. Es bestimmt, wer das System
  sieht, wenn Benutzer auf Teams eingeschränkt sind.
- **Jeder Bericht ersetzt den Stand.** Bleiben drei Berichte aus, zeigt die Anwendung den Stand
  als „veraltet“ statt als grün.

## Einrichten

1. **Im Portal** unter Verwaltung → Anwendungen „SAP“ einschalten und den Benutzern zuweisen.
   Das Skript braucht ein API-Token der Art „nur schreiben“ für SAP ([api.md](api.md)).
2. **In jeder Datenbank** einen Benutzer anlegen, der nur lesen darf. Der Administration Guide
   von SAP nennt für das Lesen der Systemsichten das Systemrecht `CATALOG READ` und `SELECT` auf
   das Schema `_SYS_STATISTICS`. Für die Abfragen auf das ABAP-System (nur mit
   `schema`, siehe unten) braucht der Benutzer des Tenants zusätzlich `SELECT` auf die Tabellen
   `TBTCO`, `SNAP_BEG`, `VBHDR`, `ARFCSSTATE`, `TRFCQOUT` und `EDIDC` im Schema des
   ABAP-Systems, für den Softwarestand außerdem auf `CVERS` ([Softwarestand](#softwarestand)).
   Ob für diese Lesezugriffe die Lizenz reicht, ist mit SAP zu klären.
3. **Auf dem Rechner des Skripts** Python ab 3.9 und einen der beiden Wege zur Datenbank:

   | Weg | Voraussetzung | Anmeldung |
   |---|---|---|
   | `hdbsql` | liegt auf dem HANA-Server und im HANA-Client | Schlüssel im `hdbuserstore` des Kontos, unter dem das Skript läuft; das Skript kennt kein Passwort |
   | `hdbcli` | `pip install hdbcli` (Treiber von SAP unter eigener Lizenz, wird nicht mitgeliefert) | derselbe Schlüssel, oder Benutzer und eine Passwortdatei, die nur das Konto lesen darf |

   Ohne Angabe nimmt das Skript `hdbsql`, wenn es einen Schlüssel und `hdbsql` findet, sonst
   `hdbcli`.
4. **Schlüssel anlegen**, als das Konto des Skripts, je Datenbank einen:

   ```
   hdbuserstore SET PORTAL_H01_SYS hanahost:30013@SYSTEMDB PORTAL_MONITOR
   hdbuserstore SET PORTAL_H01_TEN hanahost:30013@H01 PORTAL_MONITOR
   ```

5. **Konfiguration** `hana-abfrage.ini` neben das Skript legen:

   ```ini
   [portal]
   url = https://portal.firma.example
   token_file = /etc/hana-abfrage/token
   ; ca_file = /etc/hana-abfrage/ca.pem
   ; collector = verwaltung01.firma.example
   ; timeout = 30
   ; hdbsql = /usr/sap/H01/HDB00/exe/hdbsql

   [db:H01-System]
   sid = H01
   kind = system
   key = PORTAL_H01_SYS

   [db:H01-Tenant]
   sid = H01
   kind = tenant
   key = PORTAL_H01_TEN
   ```

   Alle Schalter stehen im Kopf des Skripts. Die Datei mit dem Token und eine Passwortdatei
   darf nur das Konto des Skripts lesen.

   Ein Abschnitt `[db:…]` kennt zwei weitere Schalter:

   ```ini
   [db:H01-Tenant]
   sid = H01
   kind = tenant
   key = PORTAL_H01_TEN
   ; Schema des ABAP-Systems (meist SAPHANADB oder SAP<SID>); ohne schema laufen die
   ; Abfragen auf Jobs, Kurzdumps, Verbuchung, tRFC, qRFC, IDocs und Softwarestand nicht.
   schema = SAPHANADB
   ; Abfragen, die nicht laufen sollen, mit Komma getrennt:
   ; skip = idocs, qrfc
   ```

   Auch ein älteres Skript meldet; dem Portal fehlen dann nur die Prüfungen, deren Abfragen es nicht
   kennt.
6. **Probelauf ohne Portal:** `python3 hana-abfrage.py --dry-run` fragt ab und gibt den Bericht
   aus.
7. **Zeitplan:** alle 5 Minuten, zum Beispiel mit cron:

   ```
   */5 * * * * /usr/bin/python3 /opt/hana-abfrage/hana-abfrage.py >/dev/null
   ```

   Ein anderer Abstand gehört auch in Verwaltung → SAP → „Abstand der Berichte“.

Rückgabewert des Skripts: 0 gemeldet (auch wenn Datenbanken nicht erreichbar waren), 1
Konfiguration fehlerhaft, 2 das Portal hat den Bericht nicht angenommen.

## Ohne Verbindung zum Portal

Erreicht der Rechner mit dem HANA-Client das Portal nicht, schreibt `hana-abfrage.py --output
<Datei>` den Bericht in eine Datei; `[portal]` braucht dann weder `url` noch
`token_file`. Den Bericht übergibt `portal-uebergabe.ps1` als Ausgabe an einen Rechner, der das
Portal erreicht: [uebergabe.md](uebergabe.md).

## Was geprüft wird

| Prüfung | Quelle | Datenbank | Wertung |
|---|---|---|---|
| Verbindung | `SYS.M_DATABASE` | beide | Fehler, wenn die erste Abfrage scheitert; dann laufen die übrigen nicht |
| DB aktiv | `SYS.M_DATABASES` | beide | Fehler, wenn nicht `YES` |
| Dienste | `SYS.M_SERVICES` | beide | Fehler, wenn ein Dienst `NO` meldet; Warnung bei anderen Zuständen |
| Replikation | `SYS.M_SERVICE_REPLICATION` | beide | `ACTIVE` in Ordnung, `ERROR` Fehler, alles andere Warnung; ohne Zeilen „keine eingerichtet“ |
| Blockierte Transaktionen über 60 s | `SYS.M_BLOCKED_TRANSACTIONS` | beide | Fehler ab 1 |
| Tabellensperren über 60 s | `SYS.M_TABLE_LOCKS` | beide | Fehler ab 1 |
| Backups | `SYS.M_BACKUP_CATALOG`, letzter Lauf je Art | beide | `successful` in Ordnung, `running` Warnung, sonst Fehler |
| Alter der Backups | `SYS.M_BACKUP_CATALOG`, letzter erfolgreicher Lauf je Art | beide | Fehler, wenn das Daten-Backup älter als 26 Stunden oder das Log-Backup älter als 60 Minuten ist |
| Lizenz | `SYS.M_LICENSE` | beide | Fehler bei abgelaufen, ungültig oder Lockdown; Warnung 30 Tage vor Ablauf und bei temporärer Lizenz |
| Meldungen | `_SYS_STATISTICS.STATISTICS_ALERTS` | System-DB | Fehler ab Bewertung 4, Warnung ab 2 |
| Prüfer des Statistikdienstes | `_SYS_STATISTICS.STATISTICS_SCHEDULE` | System-DB | Warnung, wenn Prüfer den Zustand `Disabled` tragen |
| Zertifikate der HANA | `SYS.PSE_CERTIFICATES` mit `SYS.CERTIFICATES`, nur `OWN` | beide | Fehler, wenn abgelaufen; Warnung 30 Tage vorher (einstellbar) |
| Sicherheitsstand | `SYS.USERS`, `SYS.M_INIFILE_CONTENTS` (`global_auditing_state`), `SYS.AUDIT_POLICIES`, `SYS.M_PASSWORD_POLICY` | beide | Warnung, wenn der Benutzer `SYSTEM` aktiv ist, das Auditing aus ist oder keine Audit-Policy aktiv ist; die Kennwortrichtlinie steht nur auf der Seite |
| Dauer und Größe der Daten-Backups | `SYS.M_BACKUP_CATALOG` mit `SYS.M_BACKUP_CATALOG_FILES`, 30 Tage | beide | ohne Wertung; Tabelle, Messwerte und Dashboard |
| Data und Log | `SYS.M_DISKS`, `USAGE_TYPE` `DATA` und `LOG` | beide | Warnung, wenn ein Bereich bei gleichem Wachstum in weniger als 30 Tagen voll ist; Fehler unter 7 Tagen, wenn die Prognose sicher ist |
| Abgebrochene Jobs | `TBTCO`, Status `A`, seit gestern | mit `schema` | Warnung ab 1 |
| Kurzdumps heute | `SNAP_BEG` | mit `schema` | Warnung ab der eingestellten Zahl je Mandant (Vorgabe 1) |
| Verbuchung | `VBHDR` | mit `schema` | Warnung, wenn ein Auftrag älter als eine Stunde ist |
| tRFC | `ARFCSSTATE` | mit `schema` | Fehler bei `SYSFAIL`, `ANORETRY`, `VBERROR`; Warnung bei `ARETRY`, `CPICERR`, `RETRY` |
| qRFC | `TRFCQOUT` (ausgehend) | mit `schema` | Fehler bei `SYSFAIL`, `ANORETRY`, `VBERROR`; Warnung bei `STOP`, `CPICERR` |
| IDocs mit Fehler | `EDIDC`, sieben Tage | mit `schema` | Warnung, wenn ein Status aus der Einstellung „IDoc-Status, die als Fehler zählen“ vorkommt |
| Softwarestand | `CVERS` (`COMPONENT`, `RELEASE`, `EXTRELEASE`) | mit `schema` | ohne Wertung, auch wenn die Abfrage scheitert; eigene Seite |

- **Schwellen** für Lizenz, Alter der Backups, Zertifikate, Kurzdumps und die Liste der
  IDoc-Status stehen in Verwaltung → SAP; 0 schaltet eine Prüfung ab. Ohne Log-Backup im
  Katalog wird dessen Alter nicht geprüft.
- **Eine Prüfung nur, wenn die Abfrage lief:** Kennt ein älteres Skript die Abfrage nicht oder fehlt
  `schema`, fehlen diese Zeilen, statt grün oder rot zu stehen.
- **Data und Log**: Das Portal merkt sich je Stunde Größe und Belegung des Dateisystems (60 Tage)
  und rechnet wie bei den Laufwerken der Server eine Gerade über die letzten 30 Tage
  ([systeme.md](systeme.md), „Speicherplatz-Prognose“): mindestens 5 Messungen über 7 Tage, nur bei
  Wachstum, Neubeginn nach einem Sprung über 10 % der Größe, „unsicher“ bei stark streuenden Werten.
  Unsicher gibt es höchstens eine Warnung. Liegen System-DB und Tenant auf demselben Dateisystem,
  melden beide dieselbe Zahl. Die Spalten von `SYS.M_DISKS` stammen aus Beispielen der SAP Community
  und von Herstellern von Überwachung; die Referenzseite von SAP lag dabei nicht vor. Der Benutzer
  braucht dafür nichts weiter als `CATALOG READ`.
- **Mandant:** Jobs, Kurzdumps, Verbuchung, qRFC und IDocs tragen den Mandanten als Spalte
  (Jobs: `AUTHCKMAN`, sonst `MANDT` bzw. `VBMANDT`); die Seite des Systems filtert danach.
  `ARFCSSTATE` (tRFC) hat keinen Mandanten.
- **Was nicht aus der Datenbank kommt:** das Protokoll eines Jobs (liegt im TemSe, nicht in einer
  Tabelle), Name und Text eines Kurzdumps, die Bedeutung von Zustand und Rückgabewert eines
  Verbuchungsauftrags, Sperreinträge (SM12) und das Systemlog (SM21). Die Anwendung zeigt deshalb
  Zahlen und verweist auf die Transaktion.
- **Scheitert eine einzelne Abfrage**, zeigt die Prüfung „Abfrage gescheitert“ mit dem
  Fehlercode der Datenbank als Warnung. Die anderen Abfragen laufen weiter; für Listen (Backups,
  Meldungen, Dienste) bleibt der letzte Stand stehen.
- **Fehlertexte der Datenbank** überträgt das Skript nicht, nur den Fehlercode. Im Text können
  Verbindungsdaten stehen.
- **Tenants ohne Bericht:** Die System-DB nennt alle ihre Datenbanken. Meldet das Skript eine
  davon nicht, steht sie auf der Seite des Systems als Hinweis, ohne Wertung.
- **Zeit der Meldungen:** Sie steht so da, wie die Datenbank sie liefert. Ob das UTC oder die
  Zeit des Servers ist, ist nicht geprüft.

Die Abfragen stehen fest im Skript. Das Portal kann keine eigenen Abfragen an die Datenbanken
schicken.

## Seiten

| Seite | Inhalt |
|---|---|
| Übersicht | eine Zeile je SAP-System: Zustand je Datenbank, Auffälligkeiten, Host, offene Meldungen, letzter Bericht; Suche, Filter „nur auffällige“, CSV |
| System | je Datenbank die Prüfungen, Dienste, Replikation, Backups, Daten-Backups der letzten 30 Tage (Dauer, Größe), Data und Log mit „voll in“, Zertifikate, Kennwortrichtlinie und Meldungen; Abschnitt „ABAP-System“ mit Filter nach Mandant: Jobs heute, Verlauf der Jobs (14 Tage), abgebrochene Jobs (90 Tage), Kurzdumps, Verbuchung, tRFC, qRFC, IDocs; Beschreibung, Umgebung und Team ändern; System entfernen (mit den Dokumenten und Notizen, die darauf verweisen, und danach Aufgaben für die Zuständigen, [aufgaben.md](aufgaben.md#aufgaben-nach-dem-löschen)) |
| Softwarestand | Komponente × System mit Release und Support Package, dazu die Version der HANA; Abweichungen markiert, Filter „Nur Abweichungen“, Auswahl der Systeme, CSV |
| Tagescheck | je System und Tag die schlechteste Stufe des Tages mit den Befunden; 7, 14, 30 oder 90 Tage; CSV |
| Meldungen | offene Meldungen aller System-Datenbanken, Filter nach Bewertung und System |
| Berichte | die letzten Berichte je Zulieferer mit der Zahl nicht erreichbarer Datenbanken und gescheiterter Abfragen |

- Der Host einer Datenbank verlinkt auf den Server in „Server / Systeme“, wenn der Name dort
  eindeutig vorkommt und der Benutzer die Anwendung sieht. Das SAP-System hängt damit von diesem
  Server ab: Server / Systeme → Abhängigkeiten zeigt es, und fällt der Server aus, schweigen die
  Alarme des SAP-Systems ([monitoring.md](monitoring.md), „Unterdrückung“). Die Seite des Servers
  nennt die SAP-Systeme im Reiter „SAP“, wenn der Benutzer diese Anwendung sieht
  ([systeme.md](systeme.md), „Reiter anderer Anwendungen“).
- **Tagescheck:** Nach jedem Bericht merkt sich das Portal je System die schlechteste Stufe des
  Tages (Tag in der Zeitzone des Portals) und die Prüfungen mit Befund; 90 Tage bleiben. Ein Fehler am Morgen bleibt
  stehen, auch wenn der Abend grün ist. „–“ heißt: kein Bericht an dem Tag.
- **Verlauf der Jobs und Tagescheck:** Beide zählen je Tag in der Zeitzone des Portals
  (`DISPLAY_TIMEZONE`): Ein Bericht um 0:30 Uhr dort steht beim neuen Tag. „Kurzdumps heute“ rechnet
  mit dem Tag in UTC.
- „Nur-Lesen“ sieht alles, ändert nichts. Ein entferntes System legt der nächste Bericht neu
  an; soll es wegbleiben, zuerst den Abschnitt aus der Konfiguration des Skripts nehmen.

## Softwarestand

Die Seite vergleicht die Komponenten der ABAP-Systeme (`SAP_BASIS`, `SAP_ABA` …) mit Release und
Support Package, dazu die Version der HANA.

- **Zusätzliches Recht:** Der Leserbenutzer des Tenants braucht `SELECT` auf die Tabelle `CVERS`. Es
  kommt zu den Rechten aus „Einrichten“ hinzu, für `schema = SAPHANADB` und den Benutzer
  `PORTAL_MONITOR`:

  ```sql
  GRANT SELECT ON "SAPHANADB"."CVERS" TO PORTAL_MONITOR;
  ```

- **Skript aktualisieren:** `hana-abfrage.py` auf dem Rechner des Skripts durch die Datei aus dem
  Ordner `skripte` der Auslieferung ersetzen; `hana-abfrage.ini` bleibt, wie sie ist.
  `python3 hana-abfrage.py --dry-run` zeigt danach unter `software` die Komponenten oder den
  Fehlercode. Wer die Abfrage nicht will, trägt `skip = software` ein.
- **Schema:** Das Skript nimmt den Namen aus `schema` im Abschnitt des Tenants und rät ihn nicht.
- **Nicht gelesen:** Fehlt das Recht (SQL-Fehler 258), die Tabelle (259) oder `schema`, oder kennt
  das Skript die Abfrage nicht, nennt die Seite das System unter „Nicht gelesen“ mit Grund und
  nötigem Recht. Alle anderen Abfragen laufen weiter, und die Stufe der Datenbank ändert sich nicht.
  Ein früher gelesener Stand bleibt mit Hinweis stehen.
- **Abweichung:** Verglichen werden die gewählten Systeme, die gelesen wurden. „≠“ steht an jedem
  Stand, der von der Mehrheit abweicht, auch an „fehlt“. Gibt es keine eindeutige Mehrheit (etwa bei
  zwei Systemen), steht es an allen. Release und Support Package zählen zusammen.
- Eine Spalte ist ein SAP-System; hat eines mehrere Tenants, steht der Name der Datenbank dabei.

## API

| Aufruf | Zweck |
|---|---|
| `POST /api/v1/sap/report` | Bericht des Skripts; braucht ein Token mit Schreibrecht |
| `GET /api/v1/sap/databases` | je Datenbank Zustand, Host, Version, offene Meldungen und Auffälligkeiten; braucht ein Token mit Leserecht |

## Messwerte, Dashboard und Alarme

- **Messwerte** unter `/metrics` des Portals, Labels `sid`, `datenbank`, `art` und `sachgebiet`:
  `portal_sap_database_level` (0 in Ordnung, 1 Warnung, 2 Fehler, 3 veraltet),
  `portal_sap_problem` (je Prüfung mit Befund), `portal_sap_database_stale`,
  `portal_sap_report_age_seconds`, `portal_sap_backup_age_seconds{type}`,
  `portal_sap_backup_size_bytes`, `portal_sap_backup_duration_seconds`,
  `portal_sap_blocked_transactions`, `portal_sap_table_locks`, `portal_sap_alerts{rating}`,
  `portal_sap_certificate_expiry_seconds{pse,subject}`, `portal_sap_jobs{mandant,status}`,
  `portal_sap_abap_entries{eintrag,mandant}`, `portal_sap_disk_used_ratio{usage,path}` und
  `portal_sap_disk_forecast_days{usage,path,uncertain}`.
- **Dashboard** „Portal: SAP“ (`portal-sap.json`) ohne das Grafana-Plugin: Stufe je Datenbank,
  Befunde, Backups, Zertifikate, Jobs, Auffälligkeiten je Mandant, Verläufe.
- **Alarme** in der Gruppe `portal-sap`: `SapFehler` (kritisch), `SapWarnung` und
  `SapBerichtBleibtAus`, alle mit Bereich „SAP“. In den Benachrichtigungen ist „SAP“
  abonnierbar, auf einzelne Systeme einschränkbar und nach Team gefiltert.

## Noch nicht gebaut

Fachliche Kennzahlen (FI, HCM), Prüfungen direkt gegen die SAP-Systeme (SM12, SM21, Protokolle
der Jobs).

## Bekannte Grenzen

Die Tests laufen gegen nachgebaute Ausgaben von HANA und ABAP-System. Von Version und
Konfiguration der Datenbank hängen diese Punkte ab und sind nach der Einrichtung zu prüfen:

- **`hdbsql`:** ob der Schalter `-j` gilt und ob `hdbsql` die Abfrage als letztes Argument
  annimmt. Die Ausgabe selbst liest das Skript unabhängig von ihrer Aufmachung.
- **Das SQL des Skripts:** Jede Abfrage verpackt ihre Spalten mit `BINTOHEX(TO_BINARY(…))`.
  Lehnt die Datenbank das ab, scheitern alle Abfragen mit demselben Fehlercode.
- **Spaltennamen** der Sichten `M_SERVICES`, `M_LICENSE` und `M_SERVICE_REPLICATION` und der
  Zustand `Disabled` in `STATISTICS_SCHEDULE`. Ein falscher Name lässt nur diese Abfrage
  scheitern.
- **Rechte:** ob `CATALOG READ` und `SELECT` auf `_SYS_STATISTICS` für alle Abfragen reichen,
  und ob `PSE_CERTIFICATES` ohne `TRUST ADMIN` Zeilen liefert (sonst bleibt die Tabelle der
  Zertifikate leer, ohne Wertung).
- **Softwarestand:** `CVERS` nennt die Komponenten, keine einzelnen SAP-Hinweise und keinen Stand
  des Kernels.
- **Abfragen auf das ABAP-System:** Die Spalten seiner Tabellen sind aus dem Data
  Dictionary belegt; nicht belegt sind das Format von `VBDATE` (angenommen
  `JJJJMMTTHHMMSS`), ob `SNAP_BEG` je Kurzdump über `DATUM`, `UZEIT`, `AHOST`, `UNAME` und `MODNO`
  eindeutig gezählt wird, und die Zeitzone von `CURRENT_DATE` gegenüber dem Tag in UTC, mit dem
  das Portal „heute“ rechnet.

Am schnellsten zeigt das `python3 hana-abfrage.py --dry-run`: Der Bericht nennt je Abfrage die
Zeilen oder den Fehlercode.
