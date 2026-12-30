# Anleitung: Windows Server mit IIS

Schritt für Schritt von einem frischen Windows Server bis zum laufenden Portal, ausschließlich per PowerShell auf dem Server.

Am Ende läuft:

```
Browser ──HTTPS──▶ IIS (Website infraportal) ──▶ Portal 127.0.0.1:8090 (/certmanager/, /firewall/)
```

**Geprüft mit:** Windows Server 2025 Standard Evaluation, Desktop-Variante, Deutsch (Build 26100), Windows PowerShell 5.1. Siehe auch „Bekannte Grenzen“ am Ende.

In den Beispielen steht `apps.example.com` für die Adresse des Portals. Diesen Namen durch den eigenen ersetzen. Er muss im DNS auf den Server zeigen.

## 1. Dateien auf einem Rechner mit Internet holen

Der Server selbst braucht für die Installation kein Internet, wenn die IIS-Erweiterungen (unten) auf einem anderen Rechner geladen werden.

```powershell
$v = (gh release view --repo mZ738/infraportal --json tagName --jq .tagName).TrimStart('v')   # neuestes Release; bestimmte Version: $v = '1.17.0'
New-Item -ItemType Directory -Force windows-iis\packages | Out-Null
Set-Location windows-iis
gh release download "v$v" --repo mZ738/infraportal --pattern "infraportal-windows-x64-*" --dir packages
```

`packages` ist nur der Download-Ordner dieses Befehls, das ZIP selbst enthält keinen Ordner dieses Namens. Ohne GitHub CLI lassen sich ZIP und `.sha256` auch im Browser von der Release-Seite laden. Dann gilt in Schritt 4 der Pfad, in dem das ZIP liegt, statt `.\packages`.

**IIS-Erweiterungen von Microsoft** (nur für einen Server, auf dem URL Rewrite und Application Request Routing noch fehlen, also bei der ersten Installation; ein Update braucht sie nicht): Das Paket enthält die beiden Installationsprogramme nicht. Ein Skript im Paketordner `iis` lädt sie direkt bei Microsoft, prüft SHA-256 (`iis\iis-modules.json`) und Signatur und legt sie daneben. Weicht etwas ab, löscht es die Datei und bricht ab. Es läuft unter Windows PowerShell 5.1, ohne Administratorrechte:

```powershell
Expand-Archive ".\packages\infraportal-windows-x64-$v.zip" -DestinationPath .\paket
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\paket\iis\iis-module-laden.ps1 -OutputDirectory .\iis-module
```

Hinter einem Proxy zusätzlich `-Proxy http://proxy.example.com:8080`, mit Anmeldung am Proxy durch das Windows-Konto `-ProxyUseDefaultCredentials`. Die beiden `.msi` aus `iis-module` kopiert Schritt 4 auf dem Server in den Ordner `iis` des entpackten Pakets. Hat der Server selbst Internet, genügt es, das Skript dort nach dem Entpacken ohne `-OutputDirectory` auszuführen.

Den Ordner `windows-iis` auf den Server kopieren, im Folgenden nach `C:\Install\windows-iis`.

```powershell
Set-Location C:\Install\windows-iis
Get-ChildItem -Recurse -File | Unblock-File      # nur bei aus dem Internet geladenen Dateien
```

Alle weiteren Befehle laufen in einer **PowerShell als Administrator** auf dem Server.

## 2. IIS einrichten

Nichts zu tun, das erledigt `install.ps1` in Schritt 5. Fehlt etwas, installiert es zuerst:

- die Windows-Features `Web-Server`, `Web-Mgmt-Console` und `Web-Scripting-Tools`,
- URL Rewrite und Application Request Routing aus dem Paketordner `iis`, in den die Dateien aus Schritt 1 gehören. Vorher prüft es die Prüfsummen (SHA-256); die Signatur von Microsoft prüft schon das Ladeskript, auf einem Server ohne Internet ließe sie sich nicht immer bestätigen. Fehlen Module und Dateien, bricht es ab, bevor es am Server etwas ändert, und nennt den Befehl zum Laden. Selbst lädt es nichts aus dem Netz.

Die beiden Erweiterungen stehen unter den Lizenzbedingungen von Microsoft, nicht unter der Lizenz des Portals: `iis\LIZENZ.txt`. Wer sie lädt und `install.ps1` ausführt, nimmt sie an.

Die Features dauerten im Test bis zu rund 15 Minuten. Es ist kein Neustart nötig. Wer IIS lieber selbst einrichtet, tut das vor Schritt 5. Der Installer lässt Vorhandenes dann unverändert.

**Texterkennung** (Text aus Fotos in der Dokumentation): Das Paket bringt im Ordner
`texterkennung` die Bibliothek `tesserocr` mit, darin Tesseract als DLL (kein eigenes Programm)
und die deutschen Sprachdaten `deu.traineddata` aus
[tessdata_best](https://github.com/tesseract-ocr/tessdata_best). `install.ps1` kopiert den
Ordner in den Installationsordner; mehr ist nicht einzurichten. Wer die Texterkennung nicht
will, ruft `install.ps1` mit `-SkipOcr` auf (in der Konfigurationsdatei `SkipOcr = $true`):
Dann wird sie nicht installiert, und eine vorhandene wird samt DLLs und Sprachdaten entfernt.
Der Schalter gehört dann zu jedem Update, sonst installiert es sie wieder. `-SkipTesseract`
ist der alte Name desselben Schalters und wird weiter angenommen. Lizenzen der mitgelieferten
Bibliotheken: im Portal unter „Lizenzen“ und im Ordner
`texterkennung\tesserocr-<Version>.dist-info\licenses`.

Ein eigenes Programm Tesseract braucht es nicht. Fehlt die Bibliothek (`-SkipOcr`), nimmt das Portal ein installiertes Tesseract: unter `Programme\Tesseract-OCR` ohne Einstellung; `install.ps1` rührt es nicht an.

**PowerShell** für die Syntaxprüfung im Editor der Anwendung Git braucht keine Installation: Das Portal nimmt `pwsh`, wenn es im Pfad liegt, sonst das `powershell.exe` von Windows. Es parst die Skripte nur und führt sie nicht aus. Für die Hinweise im selben Editor bringt das Paket das Modul PSScriptAnalyzer im Ordner `powershell-module` mit (Skripte und DLLs von Microsoft, kein eigenes Programm); `install.ps1` kopiert es in den Installationsordner. Es wird nicht systemweit eingerichtet, ein auf dem Server installiertes PSScriptAnalyzer bleibt unberührt.

## 3. Zertifikat bereitstellen

Das Zertifikat muss in *Lokaler Computer → Eigene Zertifikate* liegen. Für einen Test genügt ein selbst signiertes, der Browser warnt dann:

```powershell
$cert = New-SelfSignedCertificate -DnsName apps.example.com -CertStoreLocation Cert:\LocalMachine\My -NotAfter (Get-Date).AddYears(2)
$cert.Thumbprint
```

Bei einem vorhandenen Zertifikat `$cert` stattdessen aus dem Speicher holen, entweder über den Fingerabdruck aus der Liste oder über den Namen:

```powershell
Get-ChildItem Cert:\LocalMachine\My | Select-Object Thumbprint, Subject, NotAfter, HasPrivateKey

$cert = Get-Item Cert:\LocalMachine\My\0123ABCD...       # Fingerabdruck aus der Liste

# oder: gültig, mit privatem Schlüssel, das am längsten laufende für den Namen
$cert = Get-ChildItem Cert:\LocalMachine\My |
    Where-Object { $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) -and $_.DnsNameList.Unicode -contains 'apps.example.com' } |
    Sort-Object NotAfter -Descending | Select-Object -First 1
$cert.Thumbprint
```

`$cert.Thumbprint` darf nicht leer sein, und `HasPrivateKey` muss `True` sein, sonst kann IIS das Zertifikat nicht binden. Bei einem Wildcard-Zertifikat steht in `DnsNameList` der Name `*.example.com`, dann diesen im Filter angeben.

## 4. Paket entpacken und Konfiguration schreiben

Installiert werden immer alle Anwendungen. Ein- und ausgeschaltet werden sie im Portal unter **Verwaltung > Anwendungen**.

```powershell
# Das neueste Paket in .\packages (ZIP selbst geladen: dessen Ordner statt .\packages)
$zip = Get-ChildItem .\packages\infraportal-windows-x64-*.zip | Sort-Object { [version]($_.BaseName -replace '^infraportal-windows-x64-', '') } | Select-Object -Last 1
Expand-Archive $zip.FullName -DestinationPath .\paket -Force
if (Test-Path .\iis-module) { Copy-Item .\iis-module\*.msi .\paket\iis }   # aus Schritt 1, falls geladen
Set-Location .\paket
@"
@{
    HostName              = 'apps.example.com'
    CertificateThumbprint = '$($cert.Thumbprint)'
}
"@ | Set-Content .\install.config.psd1 -Encoding UTF8
```

## 5. Installieren

```powershell
.\install.ps1 -ConfigFile .\install.config.psd1
```

Ohne Konfigurationsdatei geht es auch direkt, in der Sitzung oder über `powershell.exe -File`:

```powershell
.\install.ps1 -HostName apps.example.com -CertificateThumbprint $cert.Thumbprint
```

Das dauerte im Test 17 bis 23 Sekunden. Am Ende steht `Fertig.` mit dem Pfad der Konfiguration.

Ohne `-CertificateThumbprint` bricht der Installer bei einer neuen Website ab. Für einen Test geht es mit `-AllowHttp`: Dann entsteht eine Website nur über HTTP, und der Installer setzt `COOKIE_SECURE=false`; Anmeldung und Sitzung gehen unverschlüsselt. Für den Betrieb ist das nichts. **HTTPS nachrüsten:** denselben Befehl mit `-CertificateThumbprint` erneut ausführen. Der Installer ergänzt die HTTPS-Bindung, leitet Port 80 auf HTTPS weiter und nimmt `COOKIE_SECURE=false` aus `portal.env`. Mit einem anderen Fingerabdruck tauscht derselbe Aufruf das Zertifikat, etwa nach einer Verlängerung.

**Ohne IIS:** `.\install.ps1 -SkipIis` richtet nur Portal und Aufgabe ein; `-HostName` und `-CertificateThumbprint` entfallen. Der Installer prüft und installiert dann keine IIS-Features, legt keine Website an und richtet kein Grafana ein. Website und Reverse Proxy richtet man selbst ein.

**Konto der Aufgaben:** Ohne Angabe laufen Portal, Prometheus, Alertmanager, Blackbox Exporter und Grafana als „LOKALER DIENST“. Dieses Konto teilen sich andere Dienste des Servers, und es meldet sich im Netz anonym an. Wahlweise läuft alles unter einem eigenen gMSA:

```powershell
# Auf einem DC oder mit RSAT, einmalig (die Domäne braucht einen KDS-Stammschlüssel, Add-KdsRootKey):
# gMSA anlegen; dieser Server darf das Kennwort abrufen
New-ADServiceAccount -Name svc-portal -DNSHostName svc-portal.firma.example -PrincipalsAllowedToRetrieveManagedPassword 'PORTALSRV$'
# Auf dem Portal-Server:
.\install.ps1 -ConfigFile .\install.config.psd1 -ServiceAccount 'FIRMA\svc-portal$'
```

- Der Installer gibt dem gMSA die Rechte, die bisher „LOKALER DIENST“ hatte, und nimmt sie diesem weg. Die Aufgaben nutzen `-LogonType Password`; das Kennwort holt die Aufgabenplanung selbst vom DC.
- Mit den RSAT-AD-Werkzeugen prüft er vorher `Test-ADServiceAccount`; ohne sie warnt er, und erst der Start zeigt, ob der Server das Kennwort abrufen darf.
- Ein Update ohne `-ServiceAccount` behält das Konto der bestehenden Aufgabe. Zurück: `-ServiceAccount LocalService`.
- Konten mit Passwort nimmt der Installer nicht an.
- Ob das gMSA das Recht „Anmelden als Batchauftrag“ braucht, ist in Microsofts Antworten widersprüchlich. Startet die Aufgabe nicht (Ereignis 101 in der Aufgabenplanung), das Recht per Gruppenrichtlinie vergeben und „Anmelden als Batchauftrag verweigern“ prüfen.
- Mit einem gMSA kann `BACKUP_DIR` eine Freigabe sein: Das Konto meldet sich im Netz als es selbst an und braucht dort Schreibrechte.

## 6. Ersten Admin anlegen

Der Installer legt keinen Benutzer an. Am Ende nennt er zwei Zeilen:

```
Ersteinrichtung: https://apps.example.com/ öffnen und den ersten Admin anlegen.
Einrichtungscode: xxxx-xxxx-xxxx-xxxx
```

Die Adresse im Browser öffnen, den Code eingeben und Admin-Benutzername und Passwort festlegen (mindestens 15 Zeichen). Danach ist der Code ungültig und die Seite zu. Bis dahin sollte das Portal nur für dich erreichbar sein.

Ist die Ausgabe weg: `& "$env:ProgramFiles\infraportal\python\python.exe" -m infraportal --env-file "$env:ProgramData\infraportal\config\portal.env" setup-code`.

Weitere Benutzer legt ein Admin im Portal unter **Verwaltung** an oder per Befehl:

```powershell
$exe = "$env:ProgramFiles\infraportal\python\python.exe"
$cfg = "$env:ProgramData\infraportal\config\portal.env"

$env:PORTAL_ADMIN_PW = [Net.NetworkCredential]::new('', (Read-Host -AsSecureString 'Passwort')).Password
& $exe -m infraportal --env-file $cfg create-user alice --password-env PORTAL_ADMIN_PW
Remove-Item Env:PORTAL_ADMIN_PW

& $exe -m infraportal --env-file $cfg list-users
```

## 7. Prüfen

Auf dem Server:

```powershell
Get-ScheduledTask infraportal | Select-Object TaskName, State
Get-Website | Select-Object Name, State
(Invoke-WebRequest -UseBasicParsing -TimeoutSec 10 http://127.0.0.1:8090/healthz).StatusCode
```

Erwartet: Aufgabe `Running`, Website `infraportal` `Started`, `200`.

Von einem anderen Rechner, `-k` nur beim selbst signierten Zertifikat:

```powershell
curl.exe -k -s -o NUL -w "%{http_code} %{redirect_url}`n" https://apps.example.com/
```

Erwartet: `303 https://apps.example.com/login`. Danach im Browser anmelden und die Anwendungen über die Leiste oben öffnen. Die Version steht in der Fußzeile. Das Menü **Mehr** rechts in der Leiste führt zu **Vorschlagslisten**, **Verwaltung**, **API** und **Info**; unter Info stehen auch die Release-Notizen. Das eigene Passwort ändert jeder unter **Konto**. Der erste Benutzer ist Admin und verwaltet weitere Benutzer unter **Verwaltung**.

## 8. Tickets und API einrichten (optional)

Ohne diesen Schritt läuft das Portal vollständig, nur ohne Tickets und ohne API. Eingestellt wird alles im Portal unter **Verwaltung**, nicht in `portal.env`. Passwörter und Tokens speichert das Portal verschlüsselt und zeigt sie nie wieder an.

| Wo | Was |
|---|---|
| Verwaltung > Portal > Anbindungen, „Azure DevOps“ | Adresse der Sammlung ohne Projekt, Zugriffstoken mit dem Recht „Arbeitselemente: Lesen und Schreiben“, bei einer internen CA die CA-Datei, Namen der Felder |
| Verwaltung > Zertifikatsinventar, „Tickets für Zertifikate“ | Projekt, Zuweisung, übergeordnetes Ticket |
| Verwaltung > Firewall-Management, „Tickets für Firewall-Regeln“ | ebenso |
| Seite API, Reiter „Tokens“ (nur Admins) | API-Tokens je Client: Name, Art (nur lesen, nur schreiben, beides), Anwendungen, Ablauf; siehe `docs/api.md` |

Ein Token erzeugen:

```powershell
$exe = "$env:ProgramFiles\infraportal\python\python.exe"
$cfg = "$env:ProgramData\infraportal\config\portal.env"
& $exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Danach auf derselben Seite **Verbindung prüfen** klicken: Unter Anbindungen prüft das Adresse und Zugriffstoken, auf der Seite einer Anwendung deren Projekt und, falls eingetragen, das übergeordnete Ticket.

**Tickets für Zertifikate** laufen erst an, wenn sie geprüft sind:

```powershell
& $exe -m infraportal --env-file $cfg certificate-tickets --dry-run    # zeigt, was entstünde
& $exe -m infraportal --env-file $cfg certificate-tickets --validate   # der Server prüft ein Ticket, ohne es zu speichern
& $exe -m infraportal --env-file $cfg certificate-tickets              # legt an
```

Gibt es zu einem Zertifikat schon ein Ticket, vor dem Anlegen die Nummer am Zertifikat eintragen. Der automatische Lauf ist aus; unter Verwaltung > Zertifikatsinventar lässt er sich einschalten.

**Tickets für Firewall-Regeln** entstehen auf der Seite „Regeln bearbeiten“ über den Schalter „Gemeinsames Ticket erstellen“.

**Security Center prüfen, bevor es im Portal eingetragen wird:** `skripte\securitycenter-test.ps1 -Url https://<Security Center>` fragt die Schlüssel verdeckt ab und zeigt, was die API liefert (Beschreibung: `docs/schwachstellen.md`, „Testskript“).

**HANA-Datenbanken melden (Anwendung SAP):** `skripte\hana-abfrage.py` läuft nicht auf dem Server des Portals, sondern dort, wo die Datenbanken erreichbar sind. Einrichtung: `docs/sap.md` im Repository.

**Server abfragen ohne das Portal:** Der Ordner `skripte` enthält `system-abfrage.ps1` für
Windows-Server und `linux-abfrage.py` mit `linux-abfrage.sh` für Debian und die Red-Hat-Familie.
Sie laufen auf einem Verwaltungsrechner und senden an die API (Token: Seite API → Tokens im Portal). Das Konto auf den
Linux-Servern braucht keine besonderen Rechte; Anlegen: Kommentar am Anfang von
`linux-abfrage.py` oder `docs/systeme.md`, „Linux-Server“.

**Grafana** braucht das Plugin [Infinity](https://grafana.com/docs/plugins/yesoreyeram-infinity-datasource/latest/), laut Hersteller ab Grafana 11.6.

1. Datenquelle anlegen: Authentifizierung **Bearer Token**, im Feld **Token** ein API-Token der Art „nur lesen“ (Seite API → Tokens).
2. Unter **Allowed hosts** die Adresse des Portals eintragen, bei Authentifizierung ist das Pflicht.
3. Abfrage vom Typ JSON mit `https://apps.example.com/api/v1/certmanager/certificates?expiring_within_days=45`.

Der Grafana-Server muss das Portal über HTTPS erreichen und dessen Zertifikat vertrauen.

Die Endpunkte zeigt das Portal unter **API**. Felder, Ticket-Vorlagen und Beispiele: `docs/azure-devops.md` im Repository.

## 9. AD-Berechtigungen einrichten (optional)

Die Anwendung legt Aufträge als CSV-Dateien ab; umsetzen muss sie ein eigenes Skript oder eine andere Anwendung. Ohne diesen Schritt ist sie sichtbar, zeigt aber „nicht eingerichtet“. Beschreibung: `docs/ad-berechtigungen.md` im Repository.

**Netz:** Der Server braucht TCP 636 und 3269 zu den Domänencontrollern aller Mandanten und, für eine Ablage auf einer Freigabe, TCP 445 zum Dateiserver. Das Zertifikat der Domänencontroller muss dem Server vertraut sein, sonst die ausstellende CA als PEM-Datei angeben.

Im Portal:

| Wo | Was |
|---|---|
| Verwaltung > Portal > Anbindungen, „AD-Zugang“ | Der vorhandene AD-Benutzer, der das AD liest und auf die Freigabe schreibt, als UPN (`benutzer@firma.example`) oder `DOMÄNE\Benutzer`, mit Passwort. Anmeldeverfahren nur bei Bedarf ändern: Standard Negotiate (Kerberos, sonst NTLM, mit Channel Binding) geht auch in Domänen, die dem Benutzer nur über eine Vertrauensstellung trauen. Bei Bedarf die CA-Datei der Domänencontroller. |
| Verwaltung > AD-Berechtigungen, „Ablage der Aufträge“ | Je eine `.csv`-Datei für Hinzufügen und Entfernen als Vorlage für den Dateinamen. Ein UNC-Pfad wird mit dem AD-Benutzer beschrieben, nicht mit „LOKALER DIENST“. |

AD-Kontonamen je Benutzer setzt man unter Verwaltung → Benutzer oder so:

```powershell
& $exe -m infraportal --env-file $cfg set-ad-account alice amuster
```

Im Portal:

1. **Verwaltung → AD-Berechtigungen** (nur Admins): Mandanten, Applikationen und AD-Gruppen anlegen.
2. Je Mandant **„AD prüfen“** klicken; das testet die LDAPS-Anmeldung.
3. Unter **Verwaltung → Benutzer** je Benutzer den AD-Kontonamen eintragen und die Rolle für die Anwendung setzen. Bestehende Benutzer haben dort zunächst keinen Zugriff.
4. Einen Auftrag mit einem Testbenutzer senden und prüfen, ob die CSV auf der Freigabe ankommt und die umsetzende Anwendung sie verarbeitet.

## Update

Das neue Paket (ZIP und `.sha256`) wie in Schritt 1 holen und auf dem Server in einen Ordner legen, hier `C:\Install`. Dann in einer **PowerShell als Administrator** den Block ausführen. Anzupassen ist nur die erste Zeile, falls die ZIP-Dateien woanders liegen, etwa in `C:\Install\windows-iis\packages`. Der Block wechselt selbst in den Ordner, funktioniert also aus jeder Sitzung heraus. Die Version muss niemand eintragen: Er nimmt das neueste Paket im Ordner, nach Versionsnummer sortiert, und braucht dafür kein Internet.

```powershell
$ordner = 'C:\Install'                               # Ordner mit den ZIP-Dateien
Set-Location $ordner
$zip = Get-ChildItem .\infraportal-windows-x64-*.zip | Sort-Object { [version]($_.BaseName -replace '^infraportal-windows-x64-', '') } | Select-Object -Last 1
if (-not $zip) { throw "Kein Paket in $ordner" }
$v = $zip.BaseName -replace '^infraportal-windows-x64-', ''
"Installiere $v"                                     # bestimmte Version statt der neuesten: $zip = Get-Item .\infraportal-windows-x64-1.17.0.zip
Unblock-File $zip.FullName, "$($zip.FullName).sha256" # nur bei aus dem Internet geladenen Dateien
if ((Get-FileHash $zip.FullName -Algorithm SHA256).Hash.ToLower() -ne (Get-Content "$($zip.FullName).sha256" -Raw).Split(' ')[0].Trim()) { throw "Prüfsumme von $($zip.Name) passt nicht" }
Expand-Archive $zip.FullName -DestinationPath ".\paket-$v" -Force
Set-Location ".\paket-$v"
.\install.ps1 -HostName apps.example.com             # mit Zertifikat zusätzlich: -CertificateThumbprint <Fingerabdruck>
```

Wer in Schritt 4 eine `install.config.psd1` angelegt hat, kopiert sie vor dem letzten Befehl in den neuen Ordner und ruft `.\install.ps1 -ConfigFile .\install.config.psd1` auf.

Was der Installer bei einem Update tut:

- Er stoppt das Portal und sichert **vorher** die Datenbank im Stand der bisherigen Version als `data\backup\portal-vor-update-<Version>-<Zeit>.sqlite3`, bei gesetztem `BACKUP_DIR` dort. Daneben legt er `portal.env` als `config\portal.env.vor-update-<Version>-<Zeit>` ab. Die Zeit im Namen ist bei beiden UTC, wie bei den nächtlichen Backups. Von beiden bleiben die letzten drei, die nächtlichen Backups zählen nicht mit.
- Scheitert die Sicherung, ändert er nichts, startet die bisherige Version wieder und bricht ab. `-SkipBackup` überspringt die Sicherung bewusst.
- Prometheus, Alertmanager, Blackbox Exporter und Grafana hält er nur an, wenn das Paket sie in einer anderen Version enthält; sonst laufen sie weiter. Am Ende steht je Programm eine Zeile dazu.
- Benutzer, Daten, Zertifikatsbindung und Auswahl der Anwendungen bleiben.
- Das Änderungsprotokoll zeigt danach „Backup vor Update“ und „Update 1.16.0 → 1.17.0“ mit dem Benutzer `System`.

**Zurück auf die bisherige Version**, in dieser Reihenfolge:

1. `Stop-ScheduledTask infraportal`.
2. In `C:\ProgramData\infraportal\data` die Dateien `portal.sqlite3-wal` und `portal.sqlite3-shm` löschen und die Sicherung `portal-vor-update-<bisherige Version>-…` (aus `data\backup` bzw. `BACKUP_DIR`) als `portal.sqlite3` dorthin kopieren.
3. Das Paket der bisherigen Version mit denselben Parametern wie beim Update und zusätzlich `-SkipBackup` installieren. Der Installer startet Portal und Monitoring.

Andersherum geht es nicht, wenn das Update das Datenbankschema erhöht hat: Der Installer der älteren Version bricht dann an `infraportal check` ab, und die Programme des Monitorings, die er schon ausgetauscht hat, bleiben gestoppt. Ohne `-SkipBackup` sichert er die eben eingespielte Datenbank unter dem Namen der neueren Version.

## Automatisches Update

`install.ps1` richtet dafür die Aufgabe `infraportal-update` ein. Danach genügt es, ein neues Paket abzulegen:

1. ZIP und `.sha256` aus dem Release wie in Schritt 1 holen und die Prüfsumme dort vergleichen.
2. Beide Dateien **als Administrator** in den Paketordner **kopieren** (nicht verschieben, sonst bringen sie die Rechte ihres alten Ordners mit). Ohne andere Angabe ist das `C:\ProgramData\infraportal\auto-update\pakete`.
3. Innerhalb von fünf Minuten erscheint das Paket im Portal unter **Verwaltung > Allgemein**, Abschnitt „Automatisches Update“, mit dem geplanten Termin. Uhrzeit, Wochentage und Vorlauf stehen dort; Anmeldeseite und Portal kündigen den Termin an.

Die Aufgabe läuft alle fünf Minuten als `SYSTEM`; ein Konto mit Passwort braucht sie nicht. Zum Termin kopiert sie das Paket in einen eigenen Ordner, prüft die Kopie, sichert den laufenden Stand und startet das `install.ps1` des neuen Pakets mit den Einstellungen der letzten Installation von Hand. Unveränderte Programme des Monitorings laufen dabei weiter; der Alarm „Prometheus erreicht das Portal nicht“ ist so lange stummgeschaltet. Das Zertifikat der Website bleibt dabei, auch wenn es im IIS getauscht wurde.

**Scheitert das Update**, spielt sie Programmdateien, Datenbank, `portal.env`, Website und, wenn das Paket ein anderes Grafana enthielt, dessen Daten wieder ein und startet die bisherige Version samt Monitoring neu. Was zwischen dem Start der neuen Version und dem Abbruch gespeichert wurde, ist dann weg. Dasselbe Paket versucht sie nicht noch einmal von selbst, erst nach „Erneut versuchen“ im Portal. Protokolle: `C:\ProgramData\infraportal\auto-update\intern\update-<Version>-<Zeit>.log`. Bricht ein Neustart des Servers das Update ab, spielt der nächste Lauf den vorigen Stand zurück.

**Platz:** Auf dem Laufwerk des Datenordners liegen während des Updates das entpackte Paket und die Sicherung. Reicht der Platz nicht, beginnt das Update nicht, und das Portal läuft weiter.

### Paketordner ändern

```powershell
.\install.ps1 -HostName apps.example.com -UpdateDirectory 'D:\Pakete'
.\install.ps1 -HostName apps.example.com -UpdateDirectory '\\server\software\infraportal' -UpdateWriters 'FIRMA\Portal-Admins'
.\install.ps1 -HostName apps.example.com -SkipAutoUpdate     # abschalten, Aufgabe entfernen
```

Ohne Angabe behält ein weiterer Aufruf den bisherigen Ordner. Im Portal lässt er sich nicht ändern: Das Portal läuft mit wenig Rechten und darf nicht bestimmen, was als `SYSTEM` läuft.

**Wer in den Paketordner schreiben darf, kann auf dem Server alles.** Die `.sha256` liegt neben dem Paket und erkennt nur beschädigte Dateien, kein ausgetauschtes Paket. Die Aufgabe installiert deshalb nur, wenn im Ordner allein SYSTEM, Administratoren, Domänen- und Organisations-Admins und die mit `-UpdateWriters` genannten Konten schreiben dürfen; sonst nennt das Portal den Grund. Das gilt auch für die Ordner darüber, soweit sich damit der Paketordner austauschen ließe.

**Freigabe:** `SYSTEM` meldet sich im Netz als Computerkonto des Servers an (`FIRMA\SERVERNAME$`). Es braucht auf der Freigabe und im Ordner Leserechte, auch für die Berechtigungen der Ordner.

## Betrieb

| Aufgabe | Befehl | Hinweise |
|---|---|---|
| Neustart des Servers | nichts zu tun, die Aufgabe startet beim Systemstart | |
| Update | siehe „Update“ oben: entpacken, `.\install.ps1 -HostName apps.example.com`; sichert Datenbank und `portal.env` selbst | Benutzer, Daten, Zertifikatsbindung und Auswahl der Anwendungen bleiben |
| AD-Anmeldung scheitert teilweise („AD nicht erreichbar“) | `.\ad-log-pruefen.ps1` im entpackten Paket; zeigt Domänencontroller, Fehlertyp, DNS-Adressen und Stunden aus `portal.log` | |
| Backup von Hand | `& $exe -m infraportal --env-file $cfg backup` | Backups regelmäßig mit `BACKUP_DIR`, Standard bei neuen Installationen |
| Backup wiederherstellen | Aufgabe stoppen, in `C:\ProgramData\infraportal\data` die Dateien `portal.sqlite3-wal` und `portal.sqlite3-shm` löschen, Backup aus `data\backup` als `portal.sqlite3` kopieren, Aufgabe starten | Änderungen nach dem Backup sind danach weg |
| Konfiguration geändert | im Portal **Verwaltung > Portal > Allgemein**, Abschnitt „Konfigurationsdatei“: **Konfiguration prüfen**, dann **Neu einlesen**. Adresse, Port, `LOG_FILE`, `LOG_LEVEL`, `FORWARDED_ALLOW_IPS` und `DATABASE_PATH` brauchen weiter `Stop-ScheduledTask infraportal; Start-ScheduledTask infraportal` | Sitzungen bleiben angemeldet |
| Anmeldung mit dem AD-Konto | **Verwaltung > Portal > Anmeldung und Sicherheit**, Abschnitt „Anmeldung mit dem AD-Konto“: Domänen, Zugangsgruppe, einschalten. Braucht den AD-Zugang aus Schritt 9. Danach melden sich Benutzer mit `benutzer@domäne` an; ohne AD nur noch lokale Admins (umstellbar). Siehe `docs/betrieb.md` | |
| HTTPS nachrüsten oder Zertifikat tauschen | `.\install.ps1 -HostName apps.example.com -CertificateThumbprint <Fingerabdruck>` |  |
| Anwendungen ein- und ausschalten, Reihenfolge | im Portal **Verwaltung > Anwendungen** | ausgeschaltet liefert `/certmanager/` `404`, eingeschaltet wieder `303` zur Anmeldung |
| Deinstallieren, Daten behalten | `.\uninstall.ps1 -Confirm:$false` | Konfiguration und Datenbank bleiben unter `C:\ProgramData\infraportal` |
| Alles entfernen | `.\uninstall.ps1 -RemoveData -Confirm:$false` | Aufgabe, Website, Anwendungspool, Programm- und Datenordner sind weg |

- **Zum Backup gehört die Schlüsseldatei** `C:\ProgramData\infraportal\config\portal.key`. Sie ändert sich nur bei `secret-key --rotate`; getrennt von den Backups sichern, nach einem Wechsel erneut. Ohne sie sind die Passwörter und Tokens aus der Verwaltung nach einer Wiederherstellung auf einem anderen Server neu einzugeben (`docs/betrieb.md`, „Backup“).
- Installiert sind immer alle Anwendungen, auch solche, die mit späteren Versionen hinzukommen; sie sind dann eingeschaltet.
- **Direkt aktualisieren lässt sich ab Version 4.14.** Eine ältere Installation zuerst mit dem Paket 5.0.0 aktualisieren, danach mit dem neuen. `install.ps1` prüft das vor jeder Änderung.
- Eine ausgeschaltete Anwendung ist nicht mehr erreichbar und nicht mehr sichtbar. Ihre Daten bleiben in der Datenbank und sind nach dem Einschalten wieder da.

## Mehrere Instanzen auf einem Server

Für einen Test neben der laufenden Installation braucht die zweite Instanz eigene Namen, einen eigenen Port und einen eigenen Hostnamen:

```powershell
.\install.ps1 -HostName test.example.com -Port 8091 -TaskName infraportal-test -SiteName infraportal-test `
    -InstallDirectory 'C:\Program Files\infraportal-test' -DataRoot 'C:\ProgramData\infraportal-test' `
    -SiteDirectory 'C:\inetpub\infraportal-test'
```

`uninstall.ps1` nimmt dieselben fünf Namen entgegen. Die erste Instanz bleibt davon unberührt.

## Stolpersteine

- **Port 80 leitet nur für den konfigurierten Namen auf HTTPS weiter.** Über die IP-Adresse oder einen anderen Namen antwortet weiter die IIS-Standardseite. Wird sie nicht gebraucht: `Stop-Website 'Default Web Site'`.
- **Nur über den konfigurierten Namen erreichbar.** Die Bindung lautet `https/*:443:apps.example.com`. Ein Aufruf über die IP-Adresse scheitert schon beim TLS-Aufbau. Zum Testen vor der DNS-Änderung: `curl.exe -k --resolve apps.example.com:443:<IP> https://apps.example.com/`.
- **TLS 1.0 und 1.1 schaltet das Paket nur auf Wunsch ab.** IIS nimmt an, was Windows erlaubt. `.\install.ps1 -HostName apps.example.com -DisableLegacyTls` (oder `DisableLegacyTls = $true` in der Konfigurationsdatei) schaltet beide Versionen für eingehende Verbindungen ab: `Enabled = 0` unter `SCHANNEL\Protocols\TLS 1.0\Server` und `TLS 1.1\Server`, wie Microsoft es beschreibt (<https://learn.microsoft.com/windows-server/security/tls/tls-registry-settings>). Das gilt für **alle** Dienste des Servers und wirkt nach einem Neustart; vorher prüfen, ob ein anderer Dienst die alten Versionen braucht. Zurück: die beiden Werte `Enabled` löschen und neu starten; `uninstall.ps1` fasst sie nicht an. Verfahren mit SHA-1 unter TLS 1.2 bleiben davon unberührt; dafür gibt es einen eigenen Schalter, siehe den nächsten Punkt.
- **Cipher-Suites mit SHA-1 schaltet das Paket nur auf Wunsch ab.** `.\install.ps1 -HostName apps.example.com -DisableSha1CipherSuites` (oder `DisableSha1CipherSuites = $true` in der Konfigurationsdatei) entfernt alle Suiten, deren Name auf `_SHA` endet, etwa `TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA` und `TLS_RSA_WITH_AES_128_CBC_SHA`, mit `Disable-TlsCipherSuite` aus dem Modul TLS von Windows (ab Windows Server 2016), wie Microsoft es beschreibt (<https://learn.microsoft.com/windows-server/security/tls/manage-tls>). Suiten mit SHA-256 und SHA-384 und die von TLS 1.3 bleiben. Zu beachten:
  - Das gilt für **alle** Dienste des Servers und anders als `-DisableLegacyTls` für **ein- und ausgehende** Verbindungen über Schannel: Die Liste der Suiten trennt nicht nach Server und Client. Vorher prüfen, ob ein Dienst oder eine Gegenstelle eine dieser Suiten braucht.
  - In der Vorgabe von Windows gehören alle Suiten für TLS 1.0 und 1.1 dazu (Spalte „Protocol versions“ der Liste von Microsoft, <https://learn.microsoft.com/windows/win32/secauthn/tls-cipher-suites-in-windows-server-2022>). Auch ohne `-DisableLegacyTls` kommt über diese beiden Versionen danach also keine Verbindung mehr zustande. Das ist aus der Liste abgeleitet, nicht gemessen.
  - Neustart: Microsoft nennt beides, „take effect on the next boot“ (Seite oben) und „No restart is required“ (<https://learn.microsoft.com/powershell/module/tls/enable-tlsciphersuite>). `install.ps1` meldet deshalb „wirksam sicher erst nach einem Neustart“.
  - Legt eine Gruppenrichtlinie die Liste fest (Computerkonfiguration > Administrative Vorlagen > Netzwerk > SSL-Konfigurationseinstellungen > Reihenfolge der SSL-Verschlüsselungssammlungen; Wert `Functions` unter `HKLM\SOFTWARE\Policies\Microsoft\Cryptography\Configuration\SSL\00010002`), gilt nur sie. `install.ps1` ändert dann nichts und nennt die Suiten, die in der Richtlinie zu streichen sind.
  - Bliebe keine Suite für TLS 1.2 übrig, ändert `install.ps1` nichts und warnt. Ein zweiter Lauf ändert nichts mehr.
  - Zurück: `install.ps1` nennt die Suiten, die vorher aktiv waren, und schreibt sie samt den Befehlen für den Rückbau nach `C:\ProgramData\infraportal\logs\tls-cipher-suites-<Zeit in UTC>.txt`. Die Zeilen `Enable-TlsCipherSuite -Name <Suite> -Position <Stelle>` daraus in der Reihenfolge der Datei als Administrator ausführen, dann neu starten. Einen Schalter für den Rückbau gibt es wie bei `-DisableLegacyTls` nicht; `uninstall.ps1` fasst die Liste nicht an.
- **Nur HTTPS.** Die Cookies tragen `Secure`. Ein Test über `http://127.0.0.1:8090` kann sich deshalb im Browser nicht anmelden.

## Bekannte Grenzen

- Die Anbindungen an Azure DevOps, AD und Grafana werden in den Tests gegen nachgebaute Gegenstellen geprüft. Was von Version oder Konfiguration der Gegenstelle abhängt, steht auf der jeweiligen Seite unter [docs/](../../docs/) im Abschnitt „Bekannte Grenzen“.
- `-DisableSha1CipherSuites` ist in den Tests nur mit nachgestellten Cmdlets geprüft. Ob Dienste und Gegenstellen ohne diese Suiten auskommen, hängt vom Server ab: nach dem Neustart prüfen.
- Das Konto der Aufgaben als gMSA (`-ServiceAccount`) setzt eine Domäne voraus; die Tests decken „LOKALER DIENST“ und die Syntax ab.
