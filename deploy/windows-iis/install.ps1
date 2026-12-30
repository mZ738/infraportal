#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Installiert oder aktualisiert das Infrastruktur-Portal auf Windows Server hinter IIS.

.DESCRIPTION
    Aus dem entpackten Paket ausführen. Das Skript ist wiederholbar (Update = erneut ausführen):

      1. Programmdateien nach -InstallDirectory kopieren (Python ist enthalten).
      2. Datenordner mit eingeschränkten Rechten anlegen; Konfiguration portal.env nur beim
         ersten Mal aus der Vorlage erzeugen. Eine bestehende Konfiguration bleibt
         unverändert.
      3. Datenbank migrieren und Konfiguration prüfen.
      4. Aufgabe in der Aufgabenplanung registrieren, die das Portal beim Systemstart als
         "LOKALER DIENST" (oder als gMSA, -ServiceAccount) startet, bei Absturz
         neu startet und nur auf 127.0.0.1 lauscht.
      5. Eigene IIS-Website (-HostName) anlegen, die per URL Rewrite + ARR an das Portal
         weiterleitet. Mit Zertifikat leitet Port 80 für diesen Namen auf HTTPS weiter.

    Alle Parameter lassen sich auch in einer Konfigurationsdatei (-ConfigFile, .psd1) ablegen;
    direkt übergebene Parameter haben Vorrang. Vorlage: install.config.example.psd1

    Fehlt IIS, installiert das Skript ihn vorher über Install-WindowsFeature. Fehlen die beiden
    Erweiterungen von Microsoft, URL Rewrite und Application Request Routing (ARR), installiert es
    sie aus dem Paketordner iis (Lizenz: iis\LIZENZ.txt). Das Paket bringt sie nicht mit: Vorher
    iis\iis-module-laden.ps1 auf einem Rechner mit Internet ausführen. Fehlen auch die Dateien,
    bricht das Skript ab, bevor es etwas ändert. Selbst lädt es nichts aus dem Netz.

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -CertificateThumbprint 0123ABCD...

.EXAMPLE
    .\install.ps1 -ConfigFile .\install.config.psd1

.EXAMPLE
    .\install.ps1 -SkipIis    # nur Portal und Aufgabe, IIS manuell konfigurieren

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -DisableLegacyTls    # dazu TLS 1.0/1.1 abschalten

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -DisableSha1CipherSuites    # dazu SHA-1-Suiten abschalten

.EXAMPLE
    .\install.ps1 -HostName test.example.com -AllowHttp    # Test ohne Zertifikat, nur HTTP

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -ServiceAccount 'FIRMA\svc-portal$'   # als gMSA

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -UpdateDirectory '\\server\software\infraportal'   # Pakete von einer Freigabe

.EXAMPLE
    .\install.ps1 -HostName apps.example.com -SkipOcr    # ohne Texterkennung, vorhandene entfernen
#>
[CmdletBinding()]
param(
    # Konfigurationsdatei (.psd1) mit beliebigen der folgenden Parameter.
    [string] $ConfigFile = "",
    # Hostname der IIS-Bindung, z. B. apps.example.com.
    [string] $HostName = "",
    # Fingerabdruck eines Zertifikats in LocalMachine\My für die HTTPS-Bindung (empfohlen).
    [string] $CertificateThumbprint = "",
    [string] $InstallDirectory = (Join-Path $env:ProgramFiles "infraportal"),
    [string] $DataRoot = (Join-Path $env:ProgramData "infraportal"),
    [string] $SiteDirectory = (Join-Path $env:SystemDrive "inetpub\infraportal"),
    [string] $SiteName = "infraportal",
    [string] $TaskName = "infraportal",
    # Interner Port des Portals (nur 127.0.0.1).
    [ValidateRange(1024, 65535)]
    [int] $Port = 8090,
    [switch] $SkipIis,
    # Schaltet TLS 1.0 und TLS 1.1 für eingehende Verbindungen ab. Gilt für den
    # ganzen Server, nicht nur für das Portal, und wirkt sicher erst nach einem Neustart.
    [switch] $DisableLegacyTls,
    # Schaltet die Cipher-Suites mit SHA-1 ab, also alle, deren Name auf _SHA
    # endet. Gilt für den ganzen Server und für ein- und ausgehende Verbindungen, nicht nur
    # für das Portal, und wirkt sicher erst nach einem Neustart. Den Stand vorher und die
    # Befehle für den Rückbau schreibt das Skript in den Protokollordner.
    [switch] $DisableSha1CipherSuites,
    # Neue Website ohne Zertifikat, also nur über HTTP (nur mit diesem Schalter). Für einen Test; Anmeldung und Sitzung gehen dann unverschlüsselt.
    [switch] $AllowHttp,
    # Update ohne die Sicherung von Datenbank und portal.env vorher (nicht empfohlen).
    [switch] $SkipBackup,
    # Prometheus über HTTPS, z. B. für Grafana: eigene Website
    # "<SiteName>-prometheus" auf diesem Port mit dem Zertifikat des Portals; durchgelassen
    # werden nur lesende Abfragen. Anmeldung: Benutzer "token", Passwort das Lese-Token.
    # Vorgabe 9443, ohne dass man es angeben muss; 0 = nicht einrichten bzw. entfernen.
    # Geht es nicht (kein HTTPS am Portal, Port belegt), warnt install.ps1 und läuft weiter.
    [ValidateScript({ $_ -eq 0 -or ($_ -ge 1024 -and $_ -le 65535) })]
    [int] $PrometheusPort = 9443,
    # Grafana aus dem Paket, Anmeldung über das Portal. Grafana selbst lauscht auf
    # 127.0.0.1:3000. Ohne Angabe als Unterseite https://<HostName>/grafana/ der
    # Website des Portals: kein weiterer Port, keine Firewall-Regel. Mit einem Port
    # eine eigene Website "<SiteName>-grafana" auf diesem Port, mit Firewall-Regel. 0 = Grafana
    # abschalten (Aufgabe, Website und Regel entfernen). Braucht HTTPS am Portal.
    [ValidateScript({ $_ -eq -1 -or $_ -eq 0 -or ($_ -ge 1024 -and $_ -le 65535) })]
    [int] $GrafanaPort = -1,
    # Konto der Aufgaben: leer = wie bisher, beim ersten Mal "LOKALER DIENST";
    # ein gMSA als 'DOMÄNE\name$'; "LocalService" = zurück auf "LOKALER DIENST". Ein Update ohne
    # Angabe behält das Konto der bestehenden Aufgabe. Nur gMSA, keine Konten mit Passwort.
    [string] $ServiceAccount = "",
    # Texterkennung der Dokumentation: Das Paket bringt im Ordner texterkennung die Bibliothek
    # tesserocr (Tesseract als DLL, kein Programm) und die deutschen Sprachdaten mit; ohne Angabe
    # wird sie installiert. Mit -SkipOcr nicht, und eine vorhandene aus einem früheren Stand wird
    # samt DLLs und Sprachdaten entfernt. Das Portal nimmt dann ein auf dem Server installiertes
    # Programm Tesseract, sonst bleibt die Texterkennung aus.
    # Der frühere Name -SkipTesseract wird weiter angenommen.
    [Alias("SkipTesseract")]
    [switch] $SkipOcr,
    # Automatisches Update: Die Aufgabe "<TaskName>-update" installiert als SYSTEM ein neueres Paket
    # (ZIP und .sha256) aus diesem Ordner, zu dem Termin, den das Portal plant und ankündigt.
    # Ohne Angabe bleibt der bisherige Ordner, beim ersten Mal <DataRoot>\auto-update\pakete.
    # Eine Freigabe (\\Server\Name) liest der Server mit seinem Computerkonto. Schreiben dürfen
    # im Ordner nur Administratoren; sonst installiert die Aufgabe nichts.
    [string] $UpdateDirectory = "",
    # Weitere Konten oder Gruppen, die in den Paketordner schreiben dürfen ('DOMÄNE\Gruppe'). Wer
    # hier steht, kann auf diesem Server Programme als SYSTEM ausführen lassen.
    [string[]] $UpdateWriters = @(),
    # Kein automatisches Update: Aufgabe nicht anlegen, vorhandene entfernen.
    [switch] $SkipAutoUpdate
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# --- Konfigurationsdatei einlesen (direkt übergebene Parameter haben Vorrang) ---------------
$fileSettings = @{}
if ($ConfigFile) {
    $allowed = @($MyInvocation.MyCommand.Parameters.Keys | Where-Object {
        $_ -ne "ConfigFile" -and $_ -notin [System.Management.Automation.PSCmdlet]::CommonParameters
    })
    $fileSettings = Import-PowerShellDataFile -Path $ConfigFile
    foreach ($key in $fileSettings.Keys) {
        # SkipTesseract ist der alte Name von SkipOcr; als Parameter fängt ihn der Alias ab.
        $name = $key
        if ($key -eq "SkipTesseract") { $name = "SkipOcr" }
        if ($name -notin $allowed) { throw "Unbekannte Einstellung '$key' in $ConfigFile" }
        if (-not $PSBoundParameters.ContainsKey($name)) {
            Set-Variable -Name $name -Value $fileSettings[$key]
        }
    }
}

# Automatisches Update: Was hier nicht angegeben ist, gilt wie bei der letzten Installation.
$autoUpdateDir = Join-Path $DataRoot "auto-update"
$autoUpdateSettings = Join-Path $autoUpdateDir "intern\install.config.psd1"
if (Test-Path -LiteralPath $autoUpdateSettings) {
    $savedSettings = Import-PowerShellDataFile -LiteralPath $autoUpdateSettings
    foreach ($name in "UpdateDirectory", "UpdateWriters", "SkipAutoUpdate") {
        if (-not $PSBoundParameters.ContainsKey($name) -and -not $fileSettings.ContainsKey($name) -and $savedSettings.ContainsKey($name)) {
            Set-Variable -Name $name -Value $savedSettings[$name]
        }
    }
}
if (-not $UpdateDirectory) { $UpdateDirectory = Join-Path $autoUpdateDir "pakete" }
$UpdateDirectory = $UpdateDirectory.TrimEnd('\')
if ($UpdateDirectory -notmatch '^([A-Za-z]:\\[^\\/]|\\\\[^\\/?.][^\\/?]*\\[^\\/]+)' -or $UpdateDirectory -match '[\r\n/]|\\\.\.?(\\|$)') {
    throw "-UpdateDirectory braucht einen vollständigen Pfad, etwa D:\Pakete oder \\server\software\infraportal."
}

if (-not $SkipIis -and -not $HostName) {
    throw "Bitte -HostName angeben (oder -SkipIis, wenn IIS manuell eingerichtet wird)."
}

# Ohne Zertifikat entstünde eine Website nur über HTTP; dafür
# braucht es -AllowHttp. Eine bestehende Website bleibt beim Update, wie sie ist.
if (-not $SkipIis -and -not $CertificateThumbprint -and -not $AllowHttp) {
    $siteKnown = $false
    try {
        Import-Module WebAdministration -ErrorAction Stop
        $siteKnown = [bool](Get-Website -Name $SiteName)
    }
    catch {
        # Ohne IIS gibt es noch keine Website.
        $siteKnown = $false
    }
    if (-not $siteKnown) {
        throw "Ohne -CertificateThumbprint entstünde die Website $SiteName nur über HTTP: Anmeldung und Sitzung gingen unverschlüsselt. Für den Betrieb ein Zertifikat angeben, für einen Test ausdrücklich -AllowHttp."
    }
}

$packageRoot = $PSScriptRoot
foreach ($required in "python\python.exe", "site-packages", "powershell-module", "drawio", "monitoring\programme.json", "monitoring\starter\python.exe", "portal.env.example", "web.config.template", "wartung.html", "VERSION") {
    if (-not (Test-Path (Join-Path $packageRoot $required))) {
        throw "Paket unvollständig: $required fehlt. Bitte install.ps1 aus dem entpackten Paket starten."
    }
}
$version = (Get-Content (Join-Path $packageRoot "VERSION") -Raw).Trim()
Write-Host "Infrastruktur-Portal $version wird installiert nach $InstallDirectory"

# Ein Update geht direkt nur ab dieser Version; das Portal prüft es beim Start am Schema noch
# einmal. Hier vor jeder Änderung, damit eine ältere Installation unberührt weiterläuft.
$minimumVersion = [version]"4.14.0"
$installedVersionFile = Join-Path $InstallDirectory "VERSION"
if (Test-Path $installedVersionFile) {
    $installedVersion = (Get-Content $installedVersionFile -Raw).Trim()
    if ($installedVersion -match '^\d+\.\d+\.\d+' -and [version]$Matches[0] -lt $minimumVersion) {
        throw "Installiert ist $installedVersion. Direkt aktualisieren lässt sich ab $minimumVersion. Bitte zuerst das Paket 5.0.0 installieren, danach dieses. Es wurde nichts geändert."
    }
}

# --- 0. IIS mit URL Rewrite und ARR --------------------------------------------------------
# Die im IIS eingetragenen Module. Ohne WebAdministration (IIS fehlt oder die Skriptwerkzeuge
# fehlen) aus der Konfiguration des IIS gelesen; ohne IIS ist die Liste leer.
function Get-IisModuleNames {
    try {
        Import-Module WebAdministration -ErrorAction Stop
        return @(Get-WebGlobalModule -ErrorAction Stop | Select-Object -ExpandProperty Name)
    }
    catch {
        $hostConfig = Join-Path $env:SystemRoot "System32\inetsrv\config\applicationHost.config"
        if (-not (Test-Path -LiteralPath $hostConfig)) { return @() }
        $xml = New-Object System.Xml.XmlDocument
        $xml.Load($hostConfig)
        return @($xml.SelectNodes("/configuration/system.webServer/globalModules/add") | ForEach-Object { $_.GetAttribute("name") })
    }
}

# Vor allem anderen: Lässt sich etwas nicht installieren, bleibt das Portal unberührt.
if (-not $SkipIis) {
    # URL Rewrite und ARR: Sind beide da (Update), wird nichts verlangt. Sonst müssen die MSI im
    # Ordner iis liegen und stimmen, bevor das Skript am Server etwas ändert.
    $iisDir = Join-Path $packageRoot "iis"
    $iisLoader = Join-Path $iisDir "iis-module-laden.ps1"
    $iisPinFile = Join-Path $iisDir "iis-modules.json"
    foreach ($required in $iisLoader, $iisPinFile) {
        if (-not (Test-Path -LiteralPath $required)) { throw "Paket unvollständig: $required fehlt." }
    }
    $iisPin = Get-Content -LiteralPath $iisPinFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $globalModules = @(Get-IisModuleNames)
    $iisToInstall = @($iisPin.modules | Where-Object { $globalModules -notcontains $_.globalModule })
    $missingFiles = @($iisToInstall | Where-Object { -not (Test-Path -LiteralPath (Join-Path $iisDir $_.file)) })
    if ($missingFiles.Count -gt 0) {
        throw @(
            "Auf diesem Server fehlen IIS-Erweiterungen von Microsoft: $(@($iisToInstall | ForEach-Object { $_.name }) -join ', '). Das Paket enthält sie nicht. Es wurde nichts geändert."
            "Laden, auf diesem Server oder (ohne Internet) auf einem anderen Windows-Rechner im entpackten Paket:"
            "    powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$iisLoader`""
            "Auf einem anderen Rechner den Pfad anpassen und danach diese Dateien nach $iisDir kopieren: $(@($missingFiles | ForEach-Object { $_.file }) -join ', ')"
            "Dann install.ps1 erneut ausführen. Lizenz von Microsoft: $(Join-Path $iisDir 'LIZENZ.txt')"
        ) -join [Environment]::NewLine
    }
    if ($iisToInstall.Count -gt 0) {
        # Die Prüfsummen prüft dasselbe Skript, das die Dateien geladen und ihre Signatur geprüft hat.
        & $iisLoader -CheckOnly -File @($iisToInstall | ForEach-Object { $_.file })
    }

    # Get-WindowsFeature fragt die Komponentenverwaltung (TrustedInstaller) und braucht während
    # eines Windows-Updates Minuten, ohne etwas auszugeben. Sind Dienst,
    # Verwaltungskonsole und WebAdministration schon da, ist die Abfrage überflüssig.
    $iisReady = (Get-Service -Name W3SVC -ErrorAction SilentlyContinue) -and
        (Test-Path (Join-Path $env:SystemRoot "System32\inetsrv\InetMgr.exe")) -and
        (Get-Module -ListAvailable -Name WebAdministration)
    if ($iisReady) {
        Write-Host "IIS ist vorhanden (Dienst, Verwaltungskonsole, WebAdministration)."
    }
    elseif (Get-Command Get-WindowsFeature -ErrorAction SilentlyContinue) {
        Write-Host "Prüfe IIS-Features, das kann bei laufenden Windows-Updates einige Minuten dauern ..."
        $iisFeatures = @("Web-Server", "Web-Mgmt-Console", "Web-Scripting-Tools")
        $missingFeatures = @(Get-WindowsFeature -Name $iisFeatures | Where-Object { -not $_.Installed } | ForEach-Object { $_.Name })
        if ($missingFeatures.Count -gt 0) {
            Write-Host "Installiere Windows-Features $($missingFeatures -join ', '), das dauert einige Minuten"
            $featureResult = Install-WindowsFeature -Name $missingFeatures
            if (-not $featureResult.Success) {
                throw "Installation der Windows-Features fehlgeschlagen: $($missingFeatures -join ', ')"
            }
            if ("$($featureResult.RestartNeeded)" -eq "Yes") {
                Write-Warning "Windows verlangt nach den IIS-Features einen Neustart. Falls die Installation unten scheitert: neu starten und install.ps1 erneut ausführen."
            }
        }
    }
    elseif (-not (Get-Service -Name W3SVC -ErrorAction SilentlyContinue)) {
        throw "IIS fehlt. Ohne Server-Manager (z. B. Windows 10/11) IIS per Enable-WindowsOptionalFeature einrichten und erneut ausführen."
    }

    Import-Module WebAdministration
    foreach ($module in $iisToInstall) {
        $msi = Join-Path $iisDir $module.file
        $msiLog = Join-Path $env:TEMP "infraportal-msi-$($module.globalModule).log"
        Write-Host "Installiere $($module.name) $($module.productVersion) von Microsoft (Lizenz: iis\LIZENZ.txt)"
        $msiProcess = Start-Process -FilePath msiexec.exe -ArgumentList "/i `"$msi`" /qn /norestart /l*v `"$msiLog`"" -Wait -PassThru
        if ($msiProcess.ExitCode -eq 3010) {
            Write-Warning "$($module.name): Windows verlangt einen Neustart, IIS arbeitet in der Regel trotzdem."
        }
        elseif ($msiProcess.ExitCode -ne 0) {
            throw "Installation von $($module.name) fehlgeschlagen (msiexec $($msiProcess.ExitCode)). Protokoll: $msiLog"
        }
    }
    $globalModules = @(Get-WebGlobalModule | Select-Object -ExpandProperty Name)
    $missingModules = @()
    if ($globalModules -notcontains "RewriteModule") { $missingModules += "URL Rewrite" }
    if ($globalModules -notcontains "ApplicationRequestRouting") { $missingModules += "Application Request Routing (ARR)" }
    if ($missingModules) {
        throw "Fehlende IIS-Erweiterungen: $($missingModules -join ', '). Bitte installieren und erneut ausführen."
    }
}

# Kontonamen über SIDs auflösen (funktioniert auch auf deutschsprachigem Windows).
function Get-AccountName([string] $Sid) {
    ([System.Security.Principal.SecurityIdentifier] $Sid).Translate([System.Security.Principal.NTAccount]).Value
}
$sidSystem = "S-1-5-18"
$sidAdmins = "S-1-5-32-544"
$sidLocalService = "S-1-5-19"

# Konto der Aufgaben (seit 3.45.0, Code-Prüfung): "LOKALER DIENST" teilen sich andere Dienste des
# Servers und meldet sich im Netz anonym an; ein gMSA ist ein eigenes Konto, dessen Kennwort
# Windows selbst wechselt. Ohne Angabe gilt das Konto der bestehenden Aufgabe.
function Get-AccountSid([string] $Name) {
    try { ([System.Security.Principal.NTAccount] $Name).Translate([System.Security.Principal.SecurityIdentifier]).Value }
    catch { $null }
}
$previousServiceSid = $null
$taskForAccount = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($taskForAccount) { $previousServiceSid = Get-AccountSid $taskForAccount.Principal.UserId }
if (-not $ServiceAccount -and $previousServiceSid -and $previousServiceSid -ne $sidLocalService -and $taskForAccount.Principal.UserId.EndsWith('$')) {
    $ServiceAccount = $taskForAccount.Principal.UserId
    Write-Host "Konto der Aufgaben bleibt: $ServiceAccount"
}
if (-not $ServiceAccount -or $ServiceAccount -eq "LocalService") {
    $serviceSid = $sidLocalService
    $serviceAccount = Get-AccountName $sidLocalService
    $serviceLogonType = "ServiceAccount"
}
else {
    if (-not $ServiceAccount.EndsWith('$')) {
        throw "-ServiceAccount nimmt nur ein gMSA ('DOMÄNE\name`$'), kein Konto mit Passwort."
    }
    $serviceSid = Get-AccountSid $ServiceAccount
    if (-not $serviceSid) { throw "gMSA $ServiceAccount nicht gefunden (Name oder Domäne falsch?)." }
    # Test-ADServiceAccount gibt es nur mit den RSAT-AD-Werkzeugen; ohne sie zeigt erst der Start
    # der Aufgabe, ob dieser Server das Kennwort abrufen darf.
    if (Get-Command Test-ADServiceAccount -ErrorAction SilentlyContinue) {
        $gmsaName = ($ServiceAccount -split '\\', 2)[-1].TrimEnd('$')
        if (-not (Test-ADServiceAccount -Identity $gmsaName)) {
            throw "Dieser Server darf das Kennwort von $ServiceAccount nicht abrufen (PrincipalsAllowedToRetrieveManagedPassword) oder das gMSA ist hier nicht verwendbar."
        }
    }
    else {
        Write-Warning "Test-ADServiceAccount fehlt (RSAT-AD-PowerShell); ob der Server das Kennwort von $ServiceAccount abrufen darf, zeigt erst der Start."
    }
    $serviceAccount = $ServiceAccount
    # "Password" heißt beim gMSA: Die Aufgabenplanung holt das Kennwort selbst vom DC.
    $serviceLogonType = "Password"
}

# Vor jeder Änderung: Ein Tippfehler bricht ab, solange noch nichts geschehen ist.
$updateWriterSids = @(foreach ($writer in $UpdateWriters) {
        if (-not $writer) { continue }
        if ($writer -match '^S-1-[\d-]+$') { $writer; continue }
        $writerSid = Get-AccountSid $writer
        if (-not $writerSid) { throw "-UpdateWriters: $writer nicht gefunden." }
        $writerSid
    })

function Invoke-Icacls([string[]] $Arguments) {
    & icacls.exe @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls fehlgeschlagen: $($Arguments -join ' ')" }
}

# Seit 4.13.0: Das Portal startet die Aufgabe eines ausgefallenen Monitoring-Dienstes selbst neu
# (Wächter, docs/monitoring.md). Die Aufgabenplanung gibt dem Konto einer Aufgabe an ihr nur
# Leserechte ("FR"); zum Starten braucht es Lesen und Ausführen (0x1200A9, in SDDL "FRFX").
# Quelle: [MS-TSCH] SchRpcRegisterTask ("give the principal File Read (FR) access to the task")
# und SchRpcRun ("read or execute access"),
# https://learn.microsoft.com/openspecs/windows_protocols/ms-tsch/849c131a-64e4-46ef-b015-9d4c599c5167
# Add-TaskStartRight ergänzt genau einen Eintrag für das Konto und lässt alles andere stehen;
# hat das Konto das Recht schon, bleibt die Beschreibung, wie sie ist.
function Add-TaskStartRight([string] $Sddl, [string] $Sid) {
    $readAndExecute = 0x1200A9
    $descriptor = New-Object System.Security.AccessControl.RawSecurityDescriptor($Sddl)
    $account = New-Object System.Security.Principal.SecurityIdentifier($Sid)
    $acl = $descriptor.DiscretionaryAcl
    if ($null -eq $acl) { throw "Die Sicherheitsbeschreibung nennt keine Zugriffsliste." }
    foreach ($ace in $acl) {
        if ($ace -is [System.Security.AccessControl.CommonAce] -and
            $ace.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessAllowed -and
            $ace.SecurityIdentifier -eq $account -and
            ($ace.AccessMask -band $readAndExecute) -eq $readAndExecute) {
            return $Sddl
        }
    }
    $entry = New-Object System.Security.AccessControl.CommonAce(
        [System.Security.AccessControl.AceFlags]::None,
        [System.Security.AccessControl.AceQualifier]::AccessAllowed,
        $readAndExecute, $account, $false, $null)
    $acl.InsertAce($acl.Count, $entry)
    $descriptor.GetSddlForm([System.Security.AccessControl.AccessControlSections]::Access)
}

function Grant-TaskStart([string] $Name, [string] $Sid) {
    # Scheitert das, läuft die Installation weiter: Der Wächter meldet dann unter Monitoring >
    # Zustand, dass er die Aufgabe nicht starten darf.
    try {
        $scheduler = New-Object -ComObject Schedule.Service
        $scheduler.Connect()
        $registered = $scheduler.GetFolder("\").GetTask($Name)
        # 4 = DACL_SECURITY_INFORMATION: nur die Zugriffsliste lesen und setzen.
        $current = $registered.GetSecurityDescriptor(4)
        $wanted = Add-TaskStartRight $current $Sid
        if ($wanted -ne $current) { $registered.SetSecurityDescriptor($wanted, 0) }
    }
    catch {
        Write-Warning "Aufgabe ${Name}: Das Konto des Portals darf sie nicht starten ($($_.Exception.Message)). Der Wächter des Monitorings startet sie nach einem Ausfall nicht neu."
    }
}

function Invoke-Portal([string[]] $Arguments) {
    # Das Portal protokolliert nach stderr. Windows PowerShell 5.1 macht daraus in ISE und über
    # Remoting einen NativeCommandError, der mit "Stop" das Update abbricht (1.19.0, Meldung
    # "Schlüsseldatei angelegt"). Maßgeblich ist allein der Exit-Code.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $pythonExe "-m" "infraportal" "--env-file" $envFile @Arguments 2>&1 | ForEach-Object { Write-Host "  $_" }
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previous }
    if ($exitCode -ne 0) { throw "infraportal $($Arguments -join ' ') fehlgeschlagen ($exitCode)." }
}

# Was im Ordner monitoring liegt, steht dort in programme.json: je Programm Version und Kennung
# seines Inhalts, vom Paketbau geschrieben. Fehlt die Datei oder ist sie unlesbar, gilt nichts als
# gleich. Beide Funktionen stehen gleich in install.ps1 und auto-update.ps1.
function Read-ProgramStand([string] $Path) {
    $stand = @{}
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $stand }
    try {
        foreach ($entry in ([System.IO.File]::ReadAllText($Path) | ConvertFrom-Json).PSObject.Properties) {
            $stand[$entry.Name] = @{ version = [string] $entry.Value.version; stand = [string] $entry.Value.stand }
        }
    }
    catch { return @{} }
    $stand
}

# Programme, die ein Update nicht anfasst: gleicher Inhalt und gleicher Starter. Der Starter
# startet alle vier; ist er neu, müssen alle vier einmal enden.
function Get-KeptPrograms([string] $InstalledDirectory, [string] $PackageDirectory) {
    $installed = Read-ProgramStand (Join-Path $InstalledDirectory "programme.json")
    $package = Read-ProgramStand (Join-Path $PackageDirectory "programme.json")
    $files = [ordered]@{
        starter = "python.exe"; prometheus = "prometheus.exe"; alertmanager = "alertmanager.exe"
        blackbox_exporter = "blackbox_exporter.exe"; grafana = "bin\grafana.exe"
    }
    $same = @($files.Keys | Where-Object {
            $installed.ContainsKey($_) -and $package.ContainsKey($_) -and $package[$_].stand -and
            $installed[$_].stand -eq $package[$_].stand -and
            (Test-Path -LiteralPath (Join-Path $InstalledDirectory "$_\$($files[$_])") -PathType Leaf)
        })
    if ($same -contains "starter") { $same | Where-Object { $_ -ne "starter" } }
}

function Write-ProgramStand([string] $Path, $Stand) {
    [System.IO.File]::WriteAllText($Path, (ConvertTo-Json -InputObject $Stand), (New-Object System.Text.UTF8Encoding($false)))
}

# Hält die Aufgabe an und wartet, bis aus dem Ordner ihres Programms nichts mehr läuft.
function Stop-ProgramTask([string] $Name, [string] $Directory) {
    Stop-ScheduledTask -TaskName $Name
    $prefix = $Directory.TrimEnd('\') + '\'
    for ($waited = 0; $waited -lt 25; $waited++) {
        $left = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
                $processPath = $null
                try { $processPath = $_.Path } catch { $processPath = $null }
                $processPath -and $processPath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
            })
        if ($left.Count -eq 0) { return }
        if ($waited -eq 15) { $left | Stop-Process -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
    }
}

# Läuft die Aufgabe, und zwar mit genau diesem Aufruf und unter diesem Konto? Das Konto kommt aus
# dem XML: Dort steht die SID, in den Eigenschaften der Name in der Sprache von Windows.
function Test-TaskCurrent([string] $Name, [string] $Execute, [string] $Arguments, [string] $WorkingDirectory, [string] $Sid) {
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if (-not $task -or "$($task.State)" -ne "Running") { return $false }
    $document = New-Object System.Xml.XmlDocument
    $document.LoadXml((Export-ScheduledTask -TaskName $Name))
    $value = {
        param([string] $Tag)
        $node = $document.GetElementsByTagName($Tag).Item(0)
        if ($node) { $node.InnerText } else { "" }
    }
    $account = & $value "UserId"
    if ($account -notmatch '^S-1-') { $account = Get-AccountSid $account }
    $document.GetElementsByTagName("Exec").Count -eq 1 -and $account -eq $Sid -and
    (& $value "Command") -eq $Execute -and (& $value "Arguments") -eq $Arguments -and (& $value "WorkingDirectory") -eq $WorkingDirectory
}

# --- 1. Laufende Instanz stoppen, Programmdateien kopieren ----------------------------------
$existingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existingTask) {
    Write-Host "Stoppe laufende Instanz ($TaskName)"
    Stop-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 2
}

# Vor einem Update sichern: Datenbank im Schema der bisherigen Version (das Python des neuen Pakets
# migriert dabei nichts) und portal.env. Scheitert das, läuft die bisherige Version weiter.
$previousVersionFile = Join-Path $InstallDirectory "VERSION"
$existingEnvFile = Join-Path $DataRoot "config\portal.env"
$updateBackup = $null
if ((Test-Path $previousVersionFile) -and (Test-Path $existingEnvFile)) {
    $previousVersion = (Get-Content $previousVersionFile -Raw).Trim()
    if ($SkipBackup) {
        Write-Warning "Update von $previousVersion ohne Sicherung (-SkipBackup)."
    }
    else {
        Write-Host "Sichere Datenbank und portal.env von $previousVersion"
        $packagePython = Join-Path $packageRoot "python\python.exe"
        $ErrorActionPreference = "Continue"
        $backupOutput = & $packagePython "-m" "infraportal" "--env-file" $existingEnvFile "backup" "--before-update" $previousVersion 2>&1 | ForEach-Object { "$_" }
        $backupExit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($backupExit -ne 0) {
            $backupOutput | Select-Object -Last 3 | ForEach-Object { Write-Host "  $_" }
            if ($existingTask) { Start-ScheduledTask -TaskName $TaskName }
            throw "Sicherung vor dem Update fehlgeschlagen ($backupExit). Nichts geändert, $previousVersion läuft weiter. Bewusst ohne Sicherung: -SkipBackup."
        }
        $backupOutput | ForEach-Object { Write-Host "  $_" }
        # Nur die eigene Erfolgszeile: Warnungen auf stderr (2>&1) können auch „geschrieben: “ enthalten.
        $updateBackup = @($backupOutput | Where-Object { $_ -match '^Backup vor dem Update geprüft und geschrieben: ' } | ForEach-Object { ($_ -split 'geschrieben: ', 2)[1] -replace ' \(\d+ Bytes\)$', '' }) | Select-Object -First 1
        # UTC wie im Namen der Datenbanksicherung und der regelmäßigen Backups.
        $stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss")
        $envCopy = "$existingEnvFile.vor-update-$previousVersion-$stamp"
        Copy-Item -Path $existingEnvFile -Destination $envCopy
        Write-Host "  portal.env gesichert: $envCopy"
        # Von den Kopien bleiben wie bei der Datenbank die letzten drei.
        Get-ChildItem -Path (Split-Path $existingEnvFile) -Filter "portal.env.vor-update-*" |
            Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 | Remove-Item -Force
    }
}

# Seit 4.13.0: Erst kopieren, wenn kein Programm aus dem Programmordner mehr läuft.
# Stop-ScheduledTask kehrt zurück, bevor die Prozesse beendet sind, und robocopy wartet auf eine
# gesperrte Datei ohne Ausgabe (Vorgabe: eine Million Versuche im Abstand von 30 s). Ein Update
# bleibt sonst hinter „portal.env gesichert“ stehen, solange Plugin-Prozesse von Grafana (gpx_*)
# aus dem Programmordner laufen: Stop-ScheduledTask beendet grafana.exe, dessen Kindprozesse nicht.
# Der Starter mit Job-Objekt (Schritt 4c) beendet sie mit. Dieser Abschnitt wartet auf alles
# andere und räumt weg, was die Version 4.14.0 liegen ließ.
# Prometheus, Alertmanager, Blackbox Exporter und Grafana hält das Update nur an, wenn es ihr
# Programm ersetzt; die übrigen laufen durch.
$monitoringDir = Join-Path $InstallDirectory "monitoring"
$monitoringSource = Join-Path $packageRoot "monitoring"
$programTasks = [ordered]@{
    prometheus = "$TaskName-prometheus"; alertmanager = "$TaskName-alertmanager"
    blackbox_exporter = "$TaskName-blackbox"; grafana = "$TaskName-grafana"
}
$programsBefore = Read-ProgramStand (Join-Path $monitoringDir "programme.json")
$programsAfter = Read-ProgramStand (Join-Path $monitoringSource "programme.json")
$keptPrograms = @(Get-KeptPrograms $monitoringDir $monitoringSource)
$replacedPrograms = @($programTasks.Keys | Where-Object { $_ -notin $keptPrograms })
$stoppedTasks = @()
foreach ($program in $replacedPrograms) {
    if (Get-ScheduledTask -TaskName $programTasks[$program] -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $programTasks[$program]
        $stoppedTasks += $programTasks[$program]
    }
}
# Der Starter gehört zu den laufenden Programmen; ersetzt wird er nur, wenn alle vier stehen.
$keptFolders = @($keptPrograms)
if ($keptPrograms.Count -gt 0) { $keptFolders += "starter" }
$keptPrefixes = @($keptFolders | ForEach-Object { (Join-Path $monitoringDir $_) + '\' })

$installPrefix = $InstallDirectory.TrimEnd('\') + '\'
$findInstallProcesses = {
    Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $processPath = $null
        try { $processPath = $_.Path } catch { $processPath = $null }
        $processPath -and $processPath.StartsWith($installPrefix, [System.StringComparison]::OrdinalIgnoreCase) -and
        -not @($keptPrefixes | Where-Object { $processPath.StartsWith($_, [System.StringComparison]::OrdinalIgnoreCase) })
    }
}
$stillRunning = @(& $findInstallProcesses)
for ($waited = 0; $stillRunning.Count -gt 0 -and $waited -lt 15; $waited++) {
    Start-Sleep -Seconds 1
    $stillRunning = @(& $findInstallProcesses)
}
if ($stillRunning.Count -gt 0) {
    foreach ($process in $stillRunning) {
        Write-Host "Beende $($process.ProcessName) (PID $($process.Id)) aus $InstallDirectory"
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
    for ($waited = 0; $stillRunning.Count -gt 0 -and $waited -lt 10; $waited++) {
        Start-Sleep -Seconds 1
        $stillRunning = @(& $findInstallProcesses)
    }
    if ($stillRunning.Count -gt 0) {
        $names = @($stillRunning | ForEach-Object { "$($_.ProcessName) (PID $($_.Id))" }) -join ", "
        if ($existingTask) { Start-ScheduledTask -TaskName $TaskName }
        foreach ($stoppedTask in $stoppedTasks) { Start-ScheduledTask -TaskName $stoppedTask }
        throw "In $InstallDirectory laufen noch Programme, die sich nicht beenden ließen: $names. Nichts kopiert. Programme beenden und install.ps1 erneut ausführen."
    }
}

Write-Host "Kopiere Programmdateien nach $InstallDirectory"
New-Item -ItemType Directory -Path $InstallDirectory -Force | Out-Null
# Keine vererbten Rechte (z. B. von C:\ bei eigenem -InstallDirectory): der Dienst führt Code
# aus diesem Ordner aus, normale Benutzer dürfen dort nichts anlegen oder ändern.
Invoke-Icacls @($InstallDirectory, "/inheritance:r", "/grant:r", "*${sidSystem}:(OI)(CI)F", "*${sidAdmins}:(OI)(CI)F", "*${serviceSid}:(OI)(CI)RX")
# Bis alles kopiert ist, nennt programme.json nur, was bleibt: Bricht das Kopieren ab, ersetzt der
# nächste Lauf den Rest.
New-Item -ItemType Directory -Path $monitoringDir -Force | Out-Null
$keptStand = @{}
foreach ($folder in $keptFolders) { $keptStand[$folder] = $programsBefore[$folder] }
Write-ProgramStand (Join-Path $monitoringDir "programme.json") $keptStand
$replacedFolders = @(@("starter") + $replacedPrograms | Where-Object { $_ -notin $keptFolders } | ForEach-Object { "monitoring\$_" })
foreach ($folder in @("python", "site-packages", "powershell-module", "drawio") + $replacedFolders) {
    # /R:3 /W:5 seit 4.13.0: höchstens drei Wiederholungen je Datei statt einer Million.
    $copyOutput = & robocopy.exe (Join-Path $packageRoot $folder) (Join-Path $InstallDirectory $folder) /MIR /R:3 /W:5 /NFL /NDL /NJH /NJS /NP | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ge 8) {
        $copyExit = $LASTEXITCODE
        @($copyOutput) | Where-Object { "$_".Trim() } | Select-Object -Last 6 | ForEach-Object { Write-Host "  $_" }
        throw "Kopieren von $folder fehlgeschlagen (robocopy $copyExit). Meist hält ein anderes Programm (Virenscanner, offenes Fenster) eine Datei in $InstallDirectory offen: schließen und install.ps1 erneut ausführen."
    }
}
Copy-Item -Path (Join-Path $monitoringSource "monitoring-bundle.json"), (Join-Path $monitoringSource "programme.json") -Destination $monitoringDir -Force
# Texterkennung der Dokumentation: eigener Ordner neben site-packages mit der Bibliothek
# tesserocr, ihren DLLs und den Sprachdaten. Abgewählt (-SkipOcr) oder nicht im Paket: Ein
# vorhandener Ordner wird ganz entfernt, auch der eines früheren Stands. Außerhalb dieses Ordners
# legt die Texterkennung nichts ab.
$ocrSource = Join-Path $packageRoot "texterkennung"
$ocrTarget = Join-Path $InstallDirectory "texterkennung"
if (-not $SkipOcr -and (Test-Path $ocrSource)) {
    & robocopy.exe $ocrSource $ocrTarget /MIR /R:3 /W:5 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Kopieren von texterkennung fehlgeschlagen (robocopy $LASTEXITCODE)." }
    # Lädt die Bibliothek auf diesem Server? Wenn nicht, läuft das Portal trotzdem.
    $ErrorActionPreference = "Continue"
    $ocrProbe = & (Join-Path $InstallDirectory "python\python.exe") "-c" "import tesserocr; print(tesserocr.__version__)" 2>&1 | ForEach-Object { "$_" }
    $ocrExit = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($ocrExit -eq 0) {
        Write-Host "Texterkennung installiert: tesserocr $(@($ocrProbe) | Select-Object -Last 1) in $ocrTarget"
    }
    else {
        Write-Warning "Die Bibliothek der Texterkennung lädt auf diesem Server nicht ($(@($ocrProbe) | Select-Object -Last 1)). Das Portal läuft; es nimmt ein installiertes Programm Tesseract, sonst bleibt die Texterkennung aus."
    }
}
else {
    if (Test-Path $ocrTarget) {
        Remove-Item -Path $ocrTarget -Recurse -Force
        if (Test-Path $ocrTarget) { throw "Der Ordner $ocrTarget ließ sich nicht entfernen." }
        Write-Host "Texterkennung entfernt (Bibliothek, DLLs, Sprachdaten): $ocrTarget"
    }
    if ($SkipOcr) {
        Write-Host "Texterkennung nicht installiert (-SkipOcr)."
    }
    else {
        Write-Warning "Das Paket enthält keinen Ordner texterkennung: Die Texterkennung wird nicht installiert."
    }
}
foreach ($file in "install.ps1", "uninstall.ps1", "auto-update.ps1", "portal.env.example", "web.config.template", "wartung.html", "install.config.example.psd1", "README.md", "VERSION") {
    Copy-Item -Path (Join-Path $packageRoot $file) -Destination $InstallDirectory -Force
}
$pythonExe = Join-Path $InstallDirectory "python\python.exe"

# --- 2. Datenordner und Rechte --------------------------------------------------------------
$configDir = Join-Path $DataRoot "config"
$dataDir = Join-Path $DataRoot "data"
$logDir = Join-Path $DataRoot "logs"
# Monitoring (seit 3.0.0): Die Konfiguration schreibt das Portal, die Daten schreiben Prometheus
# und Alertmanager; alle drei laufen als LOKALER DIENST.
$monitoringConfigDir = Join-Path $DataRoot "monitoring"
$monitoringDataDir = Join-Path $DataRoot "monitoring-daten"
foreach ($dir in $DataRoot, $configDir, $dataDir, $logDir, $monitoringConfigDir, $monitoringDataDir) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}
# Vererbung von ProgramData kappen (dort dürfen normale Benutzer lesen/anlegen).
Invoke-Icacls @($DataRoot, "/inheritance:r", "/grant:r", "*${sidSystem}:(OI)(CI)F", "*${sidAdmins}:(OI)(CI)F")
# Seit 3.0.1: Prometheus prüft den Pfad seiner Regeldatei und braucht dafür das Auflisten der
# Ordner darüber; ohne dieses Recht endet es als LOKALER DIENST mit "Zugriff verweigert". Nur
# dieser Ordner (keine Vererbung): Die Unterordner behalten ihre eigenen Rechte.
Invoke-Icacls @($DataRoot, "/grant", "*${serviceSid}:(RX)")
Invoke-Icacls @($configDir, "/grant:r", "*${serviceSid}:(OI)(CI)RX")
Invoke-Icacls @($dataDir, "/grant:r", "*${serviceSid}:(OI)(CI)M")
Invoke-Icacls @($logDir, "/grant:r", "*${serviceSid}:(OI)(CI)M")
Invoke-Icacls @($monitoringConfigDir, "/grant:r", "*${serviceSid}:(OI)(CI)M")
Invoke-Icacls @($monitoringDataDir, "/grant:r", "*${serviceSid}:(OI)(CI)M")
# Seit 3.45.0: Beim Wechsel des Kontos verliert das bisherige seine Rechte (sonst behielte etwa
# "LOKALER DIENST" Schreibrechte auf Datenbank und Schlüssel). Die Unterordner erben das.
$staleSids = @($sidLocalService, $previousServiceSid) | Where-Object { $_ -and $_ -ne $serviceSid -and $_ -ne $sidSystem -and $_ -ne $sidAdmins } | Select-Object -Unique
foreach ($staleSid in $staleSids) {
    foreach ($dir in $InstallDirectory, $DataRoot, $configDir, $dataDir, $logDir, $monitoringConfigDir, $monitoringDataDir) {
        Invoke-Icacls @($dir, "/remove:g", "*$staleSid")
    }
}

# Automatisches Update. Das Portal liest status und schreibt plan; in intern (Einstellungen,
# entpacktes Paket, Sicherung) und in den Paketordner kommt es nicht: Von dort führt eine Aufgabe
# als SYSTEM Programme aus. Beide erben nur die Rechte von SYSTEM und Administratoren.
if (-not $SkipAutoUpdate) {
    foreach ($name in "intern", "pakete", "status", "plan") {
        New-Item -ItemType Directory -Path (Join-Path $autoUpdateDir $name) -Force | Out-Null
    }
    Invoke-Icacls @($autoUpdateDir, "/grant:r", "*${serviceSid}:(RX)")
    Invoke-Icacls @((Join-Path $autoUpdateDir "status"), "/grant:r", "*${serviceSid}:(OI)(CI)RX")
    Invoke-Icacls @((Join-Path $autoUpdateDir "plan"), "/grant:r", "*${serviceSid}:(OI)(CI)M")
    foreach ($staleSid in $staleSids) {
        foreach ($dir in $autoUpdateDir, (Join-Path $autoUpdateDir "status"), (Join-Path $autoUpdateDir "plan")) {
            Invoke-Icacls @($dir, "/remove:g", "*$staleSid")
        }
    }
}

if ($CertificateThumbprint -and -not $SkipIis) {
    # Vor jeder Änderung prüfen: Ein Tippfehler darf weder portal.env noch IIS halb umstellen.
    $certPath = "Cert:\LocalMachine\My\$($CertificateThumbprint.Replace(' ', '').ToUpperInvariant())"
    if (-not (Test-Path $certPath)) {
        throw "Zertifikat $CertificateThumbprint nicht in LocalMachine\My gefunden."
    }
}

$envFile = Join-Path $configDir "portal.env"
$createdConfig = $false
if (-not (Test-Path $envFile)) {
    $template = Get-Content (Join-Path $packageRoot "portal.env.example") -Raw -Encoding UTF8
    $content = $template.Replace("__DATA_ROOT__", $DataRoot).Replace("__PORT__", "$Port")
    if (-not $CertificateThumbprint -and -not $SkipIis) {
        $content = $content.Replace("# COOKIE_SECURE=true", "COOKIE_SECURE=false")
    }
    [System.IO.File]::WriteAllText($envFile, $content, (New-Object System.Text.UTF8Encoding($false)))
    $createdConfig = $true
    Write-Host "Konfiguration angelegt: $envFile"
}
else {
    Write-Host "Bestehende Konfiguration bleibt unverändert: $envFile"
    # Kommt HTTPS später dazu (zweiter Lauf mit -CertificateThumbprint), gilt die Ausnahme für
    # reines HTTP nicht mehr: Ohne Secure-Flag gingen Sitzungscookies auch unverschlüsselt raus.
    if ($CertificateThumbprint -and -not $SkipIis) {
        $current = [System.IO.File]::ReadAllText($envFile, (New-Object System.Text.UTF8Encoding($false)))
        if ($current -match '(?m)^\s*COOKIE_SECURE\s*=\s*false\s*$') {
            $current = $current -replace '(?m)^\s*COOKIE_SECURE\s*=\s*false\s*$', '# COOKIE_SECURE=true'
            [System.IO.File]::WriteAllText($envFile, $current, (New-Object System.Text.UTF8Encoding($false)))
            Write-Host "COOKIE_SECURE=false entfernt, die Website bekommt HTTPS."
        }
    }
}

$utf8 = New-Object System.Text.UTF8Encoding($false)
# Schlüsseldatei für die Secrets in der Datenbank. Sie liegt unter config\ und erbt
# dessen Rechte: Administratoren und SYSTEM voll, der Dienst nur lesend.
$current = [System.IO.File]::ReadAllText($envFile, $utf8)
if ($current -notmatch '(?m)^\s*SECRET_KEY_FILE\s*=') {
    $current = $current.TrimEnd() + "`r`n`r`n# Schlüsseldatei für die Secrets in der Datenbank.`r`nSECRET_KEY_FILE=" + (Join-Path $configDir "portal.key") + "`r`n"
    [System.IO.File]::WriteAllText($envFile, $current, $utf8)
}
Invoke-Portal @("secret-key", "--create")

# Lage des Monitoring-Bündels: Fehlt sie, wird sie ergänzt. Schon
# gesetzte Werte bleiben, wie sie sind.
$current = [System.IO.File]::ReadAllText($envFile, $utf8)
$monitoringValues = [ordered]@{
    "MONITORING_CONFIG_DIR"       = $monitoringConfigDir
    "MONITORING_PROMETHEUS_URL"   = "http://127.0.0.1:9090"
    "MONITORING_ALERTMANAGER_URL" = "http://127.0.0.1:9093"
    "MONITORING_SCRAPE_URL"       = "http://127.0.0.1:$Port/api/v1/monitoring/metrics"
    # Seit 3.9.0: Blackbox Exporter für die aktiven Prüfungen der Erreichbarkeit.
    "MONITORING_BLACKBOX_URL"     = "http://127.0.0.1:9115"
}
$missing = @($monitoringValues.Keys | Where-Object { $current -notmatch "(?m)^\s*$_\s*=" })
# Seit 3.38.0: Grafana. Beide Werte setzt der Installer bei jedem Lauf neu: Sie folgen
# -GrafanaPort und -HostName. Ohne HTTPS am Portal bleibt die Adresse für den Browser leer.
# Seit 3.39.0 ohne -GrafanaPort die Unterseite /grafana der Website des Portals.
$grafanaWanted = [bool]($GrafanaPort -ne 0 -and -not $SkipIis -and $HostName -and ($CertificateThumbprint -or (Get-WebBinding -Name $SiteName -Protocol https -ErrorAction SilentlyContinue)))
$grafanaOwnPort = [bool]($grafanaWanted -and $GrafanaPort -gt 0)
$grafanaSubPath = [bool]($grafanaWanted -and -not $grafanaOwnPort)
$grafanaValues = [ordered]@{
    "MONITORING_GRAFANA_URL"        = "http://127.0.0.1:3000"
    "MONITORING_GRAFANA_PUBLIC_URL" = $(if ($grafanaOwnPort) { "https://${HostName}:$GrafanaPort" } elseif ($grafanaSubPath) { "https://$HostName/grafana" } else { "" })
}
# Der Ordner, über den Portal und Update-Aufgabe sich verständigen; leer = kein automatisches Update.
$installerValues = $grafanaValues + [ordered]@{
    "AUTO_UPDATE_DIR" = $(if ($SkipAutoUpdate) { "" } else { $autoUpdateDir })
}
foreach ($key in $installerValues.Keys) {
    $line = "$key=$($installerValues[$key])"
    if ($current -match "(?m)^\s*$key\s*=.*$") {
        $current = [regex]::Replace($current, "(?m)^\s*$key\s*=.*$", $line.Replace('$', '$$'))
    }
    else {
        $current = $current.TrimEnd() + "`r`n$line`r`n"
    }
}
[System.IO.File]::WriteAllText($envFile, $current, $utf8)
if ($missing.Count -gt 0) {
    $block = "`r`n`r`n# Monitoring: Prometheus, Alertmanager und Blackbox Exporter aus dem Paket, nur auf 127.0.0.1."
    foreach ($key in $missing) { $block += "`r`n$key=$($monitoringValues[$key])" }
    $current = $current.TrimEnd() + $block + "`r`n"
    [System.IO.File]::WriteAllText($envFile, $current, $utf8)
    Write-Host "Monitoring in portal.env ergänzt: $($missing -join ', ')"
}

# --- 3. Datenbank migrieren, Konfiguration prüfen --------------------------------------------
# "check" übernimmt bei der Ersteinrichtung die Einstellungen aus portal.env einmalig ins
# Portal (Secrets verschlüsselt). Danach trägt der Installer sie dort aus; die Kopie
# portal.env.vor-update-* behält den alten Stand.
Invoke-Portal @("check")
Invoke-Portal @("portal-env-cleanup", "--file", $envFile)

# --- 4. Aufgabe registrieren und starten -----------------------------------------------------
$action = New-ScheduledTaskAction -Execute $pythonExe -WorkingDirectory $InstallDirectory `
    -Argument "-m infraportal --env-file `"$envFile`" serve --host 127.0.0.1 --port $Port"
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId $serviceAccount -LogonType $serviceLogonType -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Infrastruktur-Portal $version, lauscht auf 127.0.0.1:$Port" -Force | Out-Null
# Seit 3.38.3: Grafana startet erst mit der grafana.ini, die das Portal nach diesem Start schreibt.
$portalStartedAt = Get-Date
Start-ScheduledTask -TaskName $TaskName

$healthUrl = "http://127.0.0.1:$Port/healthz"
$healthy = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 3
        if ($response.StatusCode -eq 200) { $healthy = $true; break }
    }
    catch { }
}
if (-not $healthy) {
    throw "Das Portal antwortet nicht auf $healthUrl. Protokoll prüfen: $logDir\portal.log"
}
Write-Host "Portal läuft auf 127.0.0.1:$Port als $serviceAccount"

# --- 4b. Prometheus und Alertmanager (seit 3.0.0) --------------------------------------------
# Wie das Portal als Aufgaben unter dessen Konto (LOKALER DIENST oder gMSA), nur auf 127.0.0.1. Die Konfiguration schreibt
# das Portal beim Start; die Schleife unten wartet darauf. Achtung: RestartCount/RestartInterval
# greifen nur, wenn sich die Aufgabe nicht starten lässt, nicht wenn das Programm danach endet.
# Seit 4.13.0 startet das Portal die Aufgabe eines beendeten Programms selbst neu (Wächter).
$promConfig = Join-Path $monitoringConfigDir "prometheus\prometheus.yml"
# Seit 3.3.0: Anmeldung an Prometheus (Benutzer "portal"). web.yml trägt nur den Hash des
# Passworts; das Passwort erzeugt das Portal (secrets\prometheus-password).
$promWebConfig = Join-Path $monitoringConfigDir "prometheus\web.yml"
$amConfig = Join-Path $monitoringConfigDir "alertmanager\alertmanager.yml"
# Seit 3.9.0: Module des Blackbox Exporters; auch sie schreibt das Portal.
$bbConfig = Join-Path $monitoringConfigDir "blackbox\blackbox.yml"
$monitoringJobs = @(
    @{
        Name        = $programTasks["blackbox_exporter"]
        Program     = "blackbox_exporter"
        Exe         = Join-Path $InstallDirectory "monitoring\blackbox_exporter\blackbox_exporter.exe"
        Arguments   = "--config.file=`"$bbConfig`" --web.listen-address=127.0.0.1:9115"
        Log         = "blackbox"
        Description = "Blackbox Exporter für das Infrastruktur-Portal, 127.0.0.1:9115"
    },
    @{
        Name        = $programTasks["prometheus"]
        Program     = "prometheus"
        Exe         = Join-Path $InstallDirectory "monitoring\prometheus\prometheus.exe"
        Arguments   = "--config.file=`"$promConfig`" --storage.tsdb.path=`"$(Join-Path $monitoringDataDir 'prometheus')`" --storage.tsdb.retention.time=40d --web.enable-lifecycle --web.listen-address=127.0.0.1:9090 --web.config.file=`"$promWebConfig`""
        Log         = "prometheus"
        Description = "Prometheus für das Infrastruktur-Portal, 127.0.0.1:9090"
    },
    @{
        Name        = $programTasks["alertmanager"]
        Program     = "alertmanager"
        Exe         = Join-Path $InstallDirectory "monitoring\alertmanager\alertmanager.exe"
        Arguments   = "--config.file=`"$amConfig`" --storage.path=`"$(Join-Path $monitoringDataDir 'alertmanager')`" --web.listen-address=127.0.0.1:9093 --cluster.listen-address="
        Log         = "alertmanager"
        Description = "Alertmanager für das Infrastruktur-Portal, 127.0.0.1:9093"
    }
)
# web.yml ist seit 3.3.0 neu: Bei einem Update gibt es alertmanager.yml schon, web.yml aber erst,
# wenn das neue Portal einmal abgeglichen hat. Ohne die Datei startet Prometheus nicht.
for ($i = 0; $i -lt 60 -and -not ((Test-Path $amConfig) -and (Test-Path $promWebConfig) -and (Test-Path $bbConfig)); $i++) {
    Start-Sleep -Seconds 1
}
if (-not (Test-Path $promWebConfig)) {
    Write-Warning "Das Portal hat $promWebConfig nicht geschrieben; Prometheus startet erst, wenn die Datei da ist (Monitoring > Zustand > Jetzt abgleichen, dann die Aufgabe $TaskName-prometheus starten)."
}
if (-not (Test-Path $bbConfig)) {
    Write-Warning "Das Portal hat $bbConfig nicht geschrieben; der Blackbox Exporter startet erst, wenn die Datei da ist (Monitoring > Zustand > Jetzt abgleichen, dann die Aufgabe $TaskName-blackbox starten)."
}
# --- 4c. Grafana (seit 3.38.0) ---------------------------------------------------------------
# Programm aus dem Paket (monitoring\grafana), Konfiguration schreibt das Portal (grafana.ini,
# Datenquellen, Dashboards), Daten unter monitoring-daten\grafana. Nur auf 127.0.0.1:3000; von
# außen über die Website "<SiteName>-grafana" (Schritt 5c).
$grafanaHome = Join-Path $InstallDirectory "monitoring\grafana"
$grafanaIni = Join-Path $monitoringConfigDir "grafana\grafana.ini"
$grafanaData = Join-Path $monitoringDataDir "grafana"
$grafanaTask = "$TaskName-grafana"
if ($grafanaWanted -and (Test-Path (Join-Path $grafanaHome "bin\grafana.exe"))) {
    New-Item -ItemType Directory -Path $grafanaData -Force | Out-Null
    # Seit 3.38.3 nicht nur warten, bis die Datei da ist: Bei einem Update liegt die alte schon da,
    # und Grafana las sie, bevor das Portal sie neu schrieb (OAuth blieb so unter Windows aus). Das
    # Portal schreibt nur bei Aenderung; bleibt die Datei gleich, startet Grafana nach 20 s ohnehin.
    for ($i = 0; $i -lt 60 -and -not (Test-Path $grafanaIni); $i++) { Start-Sleep -Seconds 1 }
    for ($i = 0; $i -lt 20 -and (Test-Path $grafanaIni) -and (Get-Item $grafanaIni).LastWriteTime -lt $portalStartedAt; $i++) {
        Start-Sleep -Seconds 1
    }
    if (Test-Path $grafanaIni) {
        $grafanaArgs = @(
            "server",
            "--homepath `"$grafanaHome`"",
            "--config `"$grafanaIni`"",
            "`"cfg:default.paths.data=$grafanaData`"",
            "`"cfg:default.paths.logs=$(Join-Path $grafanaData 'log')`"",
            "`"cfg:default.paths.plugins=$(Join-Path $grafanaData 'plugins')`"",
            "`"cfg:default.paths.provisioning=$(Join-Path $monitoringConfigDir 'grafana\provisioning')`""
        ) -join " "
        $monitoringJobs += @{
            Name        = $grafanaTask
            Program     = "grafana"
            Exe         = Join-Path $grafanaHome "bin\grafana.exe"
            Arguments   = $grafanaArgs
            Description = "Grafana für das Infrastruktur-Portal, 127.0.0.1:3000"
        }
    }
    else {
        Write-Warning "Das Portal hat $grafanaIni nicht geschrieben; Grafana startet nicht (Monitoring > Zustand > Jetzt abgleichen, dann install.ps1 erneut)."
    }
}
elseif (Get-ScheduledTask -TaskName $grafanaTask -ErrorAction SilentlyContinue) {
    Stop-ProgramTask $grafanaTask $grafanaHome
    Unregister-ScheduledTask -TaskName $grafanaTask -Confirm:$false
    Write-Host "Aufgabe $grafanaTask entfernt (Grafana abgeschaltet)."
}
# Seit 3.50.0: Prometheus, Alertmanager und Blackbox Exporter schreiben nur auf die Konsole; als
# Aufgabe ging das verloren (ein gescheiterter Mailversand ließ sich nicht nachlesen). Ein Starter
# (monitoring\starter: runlogged.py mit eigener Kopie des Python, damit ein Update das Python des
# Portals ersetzen kann, während sie laufen) startet sie deshalb und hängt ihre Ausgabe an
# logs\<name>.log an; über 10 MB wandert die Datei beim Start nach <name>.log.1. Der Starter
# nimmt das Programm beim Anhalten der Aufgabe mit (Job-Objekt): Über cmd.exe mit Umleitung lief
# es nach Stop-ScheduledTask weiter.
# Seit 4.14.1 startet auch Grafana über den Starter, aber ohne --log: Es schreibt sein eigenes
# Protokoll (monitoring-daten\grafana\log) und dieselben Zeilen auf die Konsole; eine zweite
# Datei bekäme jede Zeile doppelt. Bis 4.14.0 startete die Aufgabe grafana.exe direkt, und seine
# Plugin-Prozesse (gpx_*, einer je Plugin) überlebten jedes Ende von grafana.exe.
# Im Job-Objekt des Starters enden sie mit grafana.exe und mit der Aufgabe.
# Läuft ein unverändertes Programm schon mit genau dieser Aufgabe, bleibt es unberührt. Sonst wird
# die Aufgabe neu registriert (-Force) und gestartet.
$starterDir = Join-Path $monitoringDir "starter"
$starterExe = Join-Path $starterDir "python.exe"
foreach ($job in $monitoringJobs) {
    # ContainsKey statt $job.Log: Der Eintrag von Grafana hat das Feld nicht, und im strikten
    # Modus brach install.ps1 3.50.0 hier ab ("Die Eigenschaft Log wurde nicht gefunden").
    $jobLogArgument = ""
    if ($job.ContainsKey("Log")) {
        $jobLog = Join-Path $logDir "$($job.Log).log"
        $jobLogArgument = "--log `"$jobLog`" "
    }
    $jobArgument = "`"$(Join-Path $starterDir 'runlogged.py')`" $jobLogArgument-- `"$($job.Exe)`" $($job.Arguments)"
    $jobDirectory = Split-Path $job.Exe
    $jobVersion = $programsAfter[$job.Program].version
    $jobKept = $job.Program -in $keptPrograms
    if ($jobKept -and (Test-TaskCurrent $job.Name $starterExe $jobArgument $jobDirectory $serviceSid)) {
        Write-Host "$($job.Program) ${jobVersion}: unverändert, läuft weiter"
        continue
    }
    if ($jobKept -and (Get-ScheduledTask -TaskName $job.Name -ErrorAction SilentlyContinue)) {
        Stop-ProgramTask $job.Name (Join-Path $monitoringDir $job.Program)
    }
    $jobAction = New-ScheduledTaskAction -Execute $starterExe -Argument $jobArgument -WorkingDirectory $jobDirectory
    Register-ScheduledTask -TaskName $job.Name -Action $jobAction -Trigger $trigger -Principal $principal `
        -Settings $settings -Description $job.Description -Force | Out-Null
    # Seit 4.13.0: Das Konto des Portals darf die Aufgabe starten (Wächter).
    Grant-TaskStart $job.Name $serviceSid
    Start-ScheduledTask -TaskName $job.Name
    $jobBefore = if ($programsBefore.ContainsKey($job.Program)) { $programsBefore[$job.Program].version } else { "" }
    if ($jobBefore -and $jobBefore -ne $jobVersion) { Write-Host "$($job.Program): aktualisiert von $jobBefore auf $jobVersion" }
    else { Write-Host "$($job.Program) ${jobVersion}: gestartet" }
}

# --- 5. IIS ----------------------------------------------------------------------------------
if ($SkipIis) {
    Write-Host "IIS-Konfiguration übersprungen (-SkipIis)."
}
else {
    # IIS, URL Rewrite und ARR sind seit Schritt 0 vorhanden.
    # ARR-Proxy serverweit aktivieren. Achtung: gilt für alle Websites, die ARR nutzen.
    $apphost = "MACHINE/WEBROOT/APPHOST"
    $proxyFilter = "system.webServer/proxy"
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "enabled" -Value $true
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "preserveHostHeader" -Value $true
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "reverseRewriteHostInResponseHeaders" -Value $false
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "xForwardedForHeaderName" -Value "X-Forwarded-For"
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "includePortInXForwardedFor" -Value $false
    # Ohne dies sendet ARR "X-Powered-By: ARR/3.0" mit; der Eintrag in web.config entfernt nur den
    # Kopf von ASP.NET. Gilt wie die übrigen Einstellungen hier serverweit.
    Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "arrResponseHeader" -Value $false
    # IIS darf X-Forwarded-Proto setzen (Regel in web.config): Das Portal erkennt so HTTPS. Eine
    # vom Browser mitgeschickte Angabe wird dabei überschrieben.
    $serverVariables = "system.webServer/rewrite/allowedServerVariables"
    if (-not (Get-WebConfiguration -PSPath $apphost -Filter "$serverVariables/add[@name='HTTP_X_FORWARDED_PROTO']")) {
        Add-WebConfigurationProperty -PSPath $apphost -Filter $serverVariables -Name "." -Value @{ name = "HTTP_X_FORWARDED_PROTO" }
    }
    # ARR bricht sonst nach 30 s ab (große Uploads, CSV-Export). Nur erhöhen, nie senken: die
    # Einstellung gilt serverweit.
    $arrTimeout = [TimeSpan]::FromSeconds(90)
    $currentTimeout = (Get-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "timeout").Value
    if ($currentTimeout -lt $arrTimeout) {
        Set-WebConfigurationProperty -PSPath $apphost -Filter $proxyFilter -Name "timeout" -Value $arrTimeout
    }

    New-Item -ItemType Directory -Path $SiteDirectory -Force | Out-Null
    $webConfig = (Get-Content (Join-Path $packageRoot "web.config.template") -Raw -Encoding UTF8).
        Replace("__PORTAL_PORT__", "$Port")
    # Mit HTTPS-Bindung leitet die Website Port 80 auf HTTPS weiter. Ohne Zertifikat läuft sie nur
    # über HTTP, dann bleibt die Regel weg.
    $siteExists = [bool](Get-Website -Name $SiteName)
    $useHttps = [bool]$CertificateThumbprint -or ($siteExists -and [bool](Get-WebBinding -Name $SiteName -Protocol https))
    $thumb = ""
    if ($CertificateThumbprint) {
        $thumb = $CertificateThumbprint.Replace(" ", "").ToUpperInvariant()
        if (-not (Test-Path "Cert:\LocalMachine\My\$thumb")) {
            throw "Zertifikat $thumb nicht in LocalMachine\My gefunden."
        }
    }
    $redirectRule = ""
    if ($useHttps) {
        $redirectRule = "<rule name=`"infraportal-https-redirect`" stopProcessing=`"true`">" +
            "<match url=`"(.*)`" /><conditions><add input=`"{HTTPS}`" pattern=`"^OFF$`" /></conditions>" +
            "<action type=`"Redirect`" url=`"https://$HostName/{R:1}`" redirectType=`"Permanent`" /></rule>"
    }
    $webConfig = $webConfig.Replace("<!--__HTTPS_REDIRECT__-->", $redirectRule)
    # Seit 3.39.0: Grafana als Unterseite. /grafana/... geht unverändert an Grafana
    # (serve_from_sub_path in grafana.ini), alles andere an das Portal. Das Portal selbst nutzt
    # /grafana nicht (seine Seiten zu Grafana liegen unter /monitoring/grafana).
    $grafanaRuleXml = ""
    $grafanaLocationXml = ""
    if ($grafanaSubPath) {
        $grafanaRuleXml = "<rule name=`"infraportal-grafana`" stopProcessing=`"true`">" +
            "<match url=`"^grafana(/.*)?$`" />" +
            "<conditions><add input=`"{CACHE_URL}`" pattern=`"^(https?)://`" /></conditions>" +
            "<serverVariables><set name=`"HTTP_X_FORWARDED_PROTO`" value=`"{C:1}`" /></serverVariables>" +
            "<action type=`"Rewrite`" url=`"http://127.0.0.1:3000/grafana{R:1}`" /></rule>"
        # Wie bis 3.38 auf der eigenen Website: Grafana nutzt kodierte Zeichen im Pfad. Nur für
        # die Unterseite, das Portal behält die strenge Prüfung.
        $grafanaLocationXml = "<location path=`"grafana`"><system.webServer><security>" +
            "<requestFiltering allowDoubleEscaping=`"true`" /></security></system.webServer></location>"
    }
    $webConfig = $webConfig.Replace("<!--__GRAFANA__-->", $grafanaRuleXml).Replace("<!--__GRAFANA_LOCATION__-->", $grafanaLocationXml)
    [System.IO.File]::WriteAllText((Join-Path $SiteDirectory "web.config"), $webConfig, (New-Object System.Text.UTF8Encoding($false)))
    # Seit 4.6.0: Wartungsseite, die IIS bei HTTP 502 zeigt (das Portal antwortet nicht, etwa
    # waehrend eines Updates). web.config verweist relativ auf sie; eine Website darf keinen
    # absoluten Pfad setzen (allowAbsolutePathsWhenDelegated).
    Copy-Item -Path (Join-Path $packageRoot "wartung.html") -Destination (Join-Path $SiteDirectory "wartung.html") -Force

    $poolPath = "IIS:\AppPools\$SiteName"
    if (-not (Test-Path $poolPath)) { New-WebAppPool -Name $SiteName | Out-Null }
    Set-ItemProperty -Path $poolPath -Name managedRuntimeVersion -Value ""

    if (-not $siteExists) {
        if ($CertificateThumbprint) {
            New-Website -Name $SiteName -PhysicalPath $SiteDirectory -ApplicationPool $SiteName `
                -HostHeader $HostName -Port 443 -Ssl -SslFlags 1 | Out-Null
            (Get-WebBinding -Name $SiteName -Protocol https).AddSslCertificate($thumb, "My")
        }
        else {
            Write-Warning "Keine HTTPS-Bindung: COOKIE_SECURE=false wurde gesetzt. Für den Produktivbetrieb -CertificateThumbprint verwenden."
            New-Website -Name $SiteName -PhysicalPath $SiteDirectory -ApplicationPool $SiteName `
                -HostHeader $HostName -Port 80 | Out-Null
        }
        Write-Host "IIS-Website $SiteName angelegt ($HostName)"
    }
    else {
        Set-ItemProperty -Path "IIS:\Sites\$SiteName" -Name physicalPath -Value $SiteDirectory
        $httpsBinding = Get-WebBinding -Name $SiteName -Protocol https
        if ($CertificateThumbprint -and -not $httpsBinding) {
            # Zweiter Lauf mit Zertifikat: HTTPS ergänzen, die HTTP-Bindung leitet danach weiter.
            New-WebBinding -Name $SiteName -Protocol https -Port 443 -HostHeader $HostName -SslFlags 1
            (Get-WebBinding -Name $SiteName -Protocol https).AddSslCertificate($thumb, "My")
            Write-Host "IIS-Website $SiteName besteht bereits; HTTPS-Bindung mit Zertifikat $thumb ergänzt."
        }
        elseif ($CertificateThumbprint) {
            $current = (Get-Item "IIS:\SslBindings\!443!$HostName" -ErrorAction SilentlyContinue).Thumbprint
            if ($current -ne $thumb) {
                # Zertifikat tauschen, etwa nach einer Verlängerung.
                $httpsBinding.RemoveSslCertificate()
                $httpsBinding.AddSslCertificate($thumb, "My")
                Write-Host "IIS-Website ${SiteName}: Zertifikat der HTTPS-Bindung auf $thumb gewechselt."
            }
            else {
                Write-Host "IIS-Website $SiteName besteht bereits; HTTPS-Bindung nutzt schon $thumb."
            }
        }
        else {
            Write-Host "IIS-Website $SiteName besteht bereits; Bindungen bleiben unverändert."
        }
    }
    if ($useHttps -and -not (Get-WebBinding -Name $SiteName -Protocol http)) {
        # Nur für diesen Namen: Andere Websites auf Port 80 bleiben unberührt. Zwei Websites mit
        # derselben Bindung würden sich gegenseitig am Start hindern.
        $httpBinding = "*:80:$HostName"
        $belegt = Get-Website | Where-Object { $_.name -ne $SiteName -and @($_.bindings.Collection | Where-Object { $_.protocol -eq "http" -and $_.bindingInformation -ieq $httpBinding }).Count -gt 0 }
        if ($belegt) {
            Write-Warning "Port 80 für $HostName gehört bereits der Website $(@($belegt)[0].name); keine Weiterleitung auf HTTPS eingerichtet."
        }
        else {
            New-WebBinding -Name $SiteName -Protocol http -Port 80 -HostHeader $HostName
            Write-Host "Port 80 für $HostName leitet auf HTTPS weiter."
        }
    }
    Start-Website -Name $SiteName -ErrorAction SilentlyContinue

    # --- 5b. Prometheus über HTTPS (seit 3.3.0; seit 3.4.1 Vorgabe, Port 9443) -----------------
    # Eine zweite Website mit derselben Namens- und Zertifikatsbindung wie das Portal, nur auf
    # einem anderen Port. Der private Schlüssel bleibt im Zertifikatsspeicher; Prometheus selbst
    # lauscht weiter nur auf 127.0.0.1 und prüft die Anmeldung. Die Regel lässt nur die lesenden
    # Adressen der Abfrage-API durch: Prometheus kennt keine Lese-Rolle, wer angemeldet ist,
    # dürfte es sonst auch neu laden oder beenden.
    $promSite = "$SiteName-prometheus"
    $promDirectory = "$SiteDirectory-prometheus"
    $promRule = "$SiteName Prometheus (HTTPS)"
    # Seit 3.4.1 scheitert die Installation hieran nie: Was die Einrichtung verhindert, steht als
    # Warnung da, und das Portal selbst ist davon nicht betroffen.
    $promSkip = ""
    if ($PrometheusPort -gt 0) {
        if (-not (Get-WebBinding -Name $SiteName -Protocol https | Select-Object -First 1)) {
            $promSkip = "das Portal hat keine HTTPS-Bindung (-CertificateThumbprint)"
        }
        else {
            $promBusy = Get-Website | Where-Object {
                $_.name -ne $promSite -and @($_.bindings.Collection | Where-Object { $_.bindingInformation -like "*:${PrometheusPort}:*" }).Count -gt 0
            } | Select-Object -First 1
            # PID 4 ist HTTP.sys, also IIS selbst (etwa die eigene Website von einem früheren Lauf).
            $promListener = @(Get-NetTCPConnection -State Listen -LocalPort $PrometheusPort -ErrorAction SilentlyContinue |
                    Where-Object { $_.OwningProcess -ne 4 })
            if ($promBusy) { $promSkip = "Port $PrometheusPort gehört schon der Website $($promBusy.name)" }
            elseif ($promListener.Count -gt 0) { $promSkip = "auf Port $PrometheusPort lauscht schon ein anderes Programm" }
        }
    }
    if ($PrometheusPort -gt 0 -and $promSkip) {
        Write-Warning "Prometheus über HTTPS nicht eingerichtet: $promSkip. Mit -PrometheusPort <Port> einen anderen Port wählen oder mit -PrometheusPort 0 abschalten."
    }
    elseif ($PrometheusPort -gt 0) {
      try {
        if (Get-Website -Name $promSite) { Remove-Website -Name $promSite }
        Get-NetFirewallRule -DisplayName $promRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        $promThumb = (Get-Item "IIS:\SslBindings\!443!$HostName" -ErrorAction Stop).Thumbprint
        New-Item -ItemType Directory -Path $promDirectory -Force | Out-Null
        $promPaths = "query|query_range|query_exemplars|format_query|parse_query|labels|label/[^/]+/values|series|metadata|rules|alerts|targets|status/buildinfo"
        $promWebConfigXml = @"
<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <system.webServer>
    <rewrite>
      <rules>
        <rule name="prometheus-lesen" stopProcessing="true">
          <match url="^api/v1/($promPaths)`$" />
          <action type="Rewrite" url="http://127.0.0.1:9090/{R:0}" />
        </rule>
        <rule name="alles-andere" stopProcessing="true">
          <match url=".*" />
          <action type="CustomResponse" statusCode="404" statusReason="Not Found" statusDescription="Nur lesende Abfragen" />
        </rule>
      </rules>
    </rewrite>
    <httpProtocol>
      <customHeaders>
        <remove name="X-Powered-By" />
      </customHeaders>
    </httpProtocol>
  </system.webServer>
</configuration>
"@
        [System.IO.File]::WriteAllText((Join-Path $promDirectory "web.config"), $promWebConfigXml, (New-Object System.Text.UTF8Encoding($false)))
        New-Website -Name $promSite -PhysicalPath $promDirectory -ApplicationPool $SiteName `
            -HostHeader $HostName -Port $PrometheusPort -Ssl -SslFlags 1 | Out-Null
        (Get-WebBinding -Name $promSite -Protocol https).AddSslCertificate($promThumb, "My")
        Start-Website -Name $promSite -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName $promRule -Direction Inbound -Protocol TCP `
            -LocalPort $PrometheusPort -Action Allow | Out-Null
        Write-Host "Prometheus über HTTPS: https://${HostName}:$PrometheusPort (Benutzer token, Passwort das Lese-Token; nur lesende Abfragen)"
      }
      catch {
        Write-Warning ("Prometheus über HTTPS nicht eingerichtet ({0}). Das Portal ist davon nicht betroffen; install.ps1 später erneut ausführen." -f $_.Exception.GetType().Name)
      }
    }
    else {
        if (Get-Website -Name $promSite) { Remove-Website -Name $promSite }
        Get-NetFirewallRule -DisplayName $promRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        if (Test-Path $promDirectory) { Remove-Item -Path $promDirectory -Recurse -Force }
        Write-Host "Prometheus über HTTPS ist abgeschaltet (-PrometheusPort 0)."
    }
}

# --- 5c. Grafana auf eigenem Port (seit 3.38.0; seit 3.39.0 nur mit -GrafanaPort <Port>) ------
# Ohne -GrafanaPort ist Grafana seit 3.39.0 eine Unterseite des Portals (Regel in web.config,
# Schritt 5); eine Website von früher entfernt dieser Schritt dann samt Firewall-Regel.
# Mit Port wie Prometheus: zweite Website mit Namen und Zertifikat des Portals, die alles an
# 127.0.0.1:3000 weiterreicht. Grafana Live ist aus (grafana.ini), WebSockets braucht es nicht.
# Scheitert die Einrichtung, warnt install.ps1; das Portal ist nicht betroffen.
if (-not $SkipIis) {
    $grafanaSite = "$SiteName-grafana"
    $grafanaDirectory = "$SiteDirectory-grafana"
    $grafanaRule = "$SiteName Grafana (HTTPS)"
    $grafanaSkip = ""
    # Seit 3.39.1 nur mit eigenem Port: Mit der Unterseite (-GrafanaPort -1) fragte 3.39.0 hier
    # Port -1 ab, Get-NetTCPConnection brach ab und install.ps1 mit ihm.
    if ($grafanaOwnPort) {
        if (-not (Get-WebBinding -Name $SiteName -Protocol https | Select-Object -First 1)) {
            $grafanaSkip = "das Portal hat keine HTTPS-Bindung (-CertificateThumbprint)"
        }
        else {
            $grafanaBusy = Get-Website | Where-Object {
                $_.name -ne $grafanaSite -and @($_.bindings.Collection | Where-Object { $_.bindingInformation -like "*:${GrafanaPort}:*" }).Count -gt 0
            } | Select-Object -First 1
            $grafanaListener = @(Get-NetTCPConnection -State Listen -LocalPort $GrafanaPort -ErrorAction SilentlyContinue |
                    Where-Object { $_.OwningProcess -ne 4 })
            if ($grafanaBusy) { $grafanaSkip = "Port $GrafanaPort gehört schon der Website $($grafanaBusy.name)" }
            elseif ($grafanaListener.Count -gt 0) { $grafanaSkip = "auf Port $GrafanaPort lauscht schon ein anderes Programm" }
        }
    }
    if ($grafanaOwnPort -and $grafanaSkip) {
        Write-Warning "Grafana über HTTPS nicht eingerichtet: $grafanaSkip. Mit -GrafanaPort <Port> einen anderen Port wählen, ohne -GrafanaPort die Unterseite /grafana/ nutzen oder mit -GrafanaPort 0 abschalten."
    }
    elseif ($grafanaOwnPort) {
      try {
        if (Get-Website -Name $grafanaSite) { Remove-Website -Name $grafanaSite }
        Get-NetFirewallRule -DisplayName $grafanaRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        $grafanaThumb = (Get-Item "IIS:\SslBindings\!443!$HostName" -ErrorAction Stop).Thumbprint
        New-Item -ItemType Directory -Path $grafanaDirectory -Force | Out-Null
        $grafanaWebConfigXml = @"
<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <system.webServer>
    <rewrite>
      <rules>
        <rule name="grafana" stopProcessing="true">
          <match url=".*" />
          <action type="Rewrite" url="http://127.0.0.1:3000/{R:0}" />
        </rule>
      </rules>
    </rewrite>
    <security>
      <requestFiltering allowDoubleEscaping="true" />
    </security>
    <httpProtocol>
      <customHeaders>
        <remove name="X-Powered-By" />
      </customHeaders>
    </httpProtocol>
  </system.webServer>
</configuration>
"@
        [System.IO.File]::WriteAllText((Join-Path $grafanaDirectory "web.config"), $grafanaWebConfigXml, (New-Object System.Text.UTF8Encoding($false)))
        New-Website -Name $grafanaSite -PhysicalPath $grafanaDirectory -ApplicationPool $SiteName `
            -HostHeader $HostName -Port $GrafanaPort -Ssl -SslFlags 1 | Out-Null
        (Get-WebBinding -Name $grafanaSite -Protocol https).AddSslCertificate($grafanaThumb, "My")
        Start-Website -Name $grafanaSite -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName $grafanaRule -Direction Inbound -Protocol TCP `
            -LocalPort $GrafanaPort -Action Allow | Out-Null
        Write-Host "Grafana über HTTPS: https://${HostName}:$GrafanaPort (Anmeldung über das Portal; in der App Monitoring der Knopf Grafana)"
      }
      catch {
        Write-Warning ("Grafana über HTTPS nicht eingerichtet ({0}). Das Portal ist davon nicht betroffen; install.ps1 später erneut ausführen." -f $_.Exception.GetType().Name)
      }
    }
    else {
        if (Get-Website -Name $grafanaSite) { Remove-Website -Name $grafanaSite }
        Get-NetFirewallRule -DisplayName $grafanaRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        if (Test-Path $grafanaDirectory) { Remove-Item -Path $grafanaDirectory -Recurse -Force }
        if ($grafanaSubPath) { Write-Host "Grafana: https://$HostName/grafana/ (Anmeldung über das Portal; in der App Monitoring der Knopf Grafana)" }
        elseif ($GrafanaPort -eq 0) { Write-Host "Grafana ist abgeschaltet (-GrafanaPort 0)." }
    }
}

# --- 5d. Grafana mit aktueller Konfiguration (seit 3.38.3) ----------------------------------
# Hat das Portal grafana.ini erst nach dem Start von Grafana geschrieben, liest Grafana sie erst
# beim naechsten Start: dann hier einmal neu starten.
$grafanaProcess = Get-Process -Name grafana -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($grafanaHome, [System.StringComparison]::OrdinalIgnoreCase) } |
    Select-Object -First 1
if ($grafanaProcess -and (Test-Path $grafanaIni) -and (Get-Item $grafanaIni).LastWriteTime -gt $grafanaProcess.StartTime) {
    Stop-ScheduledTask -TaskName $grafanaTask
    Start-Sleep -Seconds 3
    # Seit 4.13.0: Die Plugin-Prozesse von Grafana (gpx_*) überleben das Beenden der Aufgabe und
    # sammelten sich mit jedem Neustart an. Seit 4.14.1 enden sie mit der Aufgabe (Starter mit
    # Job-Objekt); das Beenden hier bleibt als zweite Sicherung.
    Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($grafanaHome, [System.StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $grafanaTask
    Write-Host "Grafana neu gestartet: grafana.ini war neuer als der Start."
}

# --- 6. TLS 1.0 und 1.1 abschalten (nur mit -DisableLegacyTls) -------------------------------
# IIS nimmt an, was Windows (Schannel) erlaubt. Der Wert Enabled=0 unter Protocols\<Version>\Server
# ist der von Microsoft dokumentierte Weg:
# https://learn.microsoft.com/windows-server/security/tls/tls-registry-settings
# Nur die Serverseite: Ausgehende Verbindungen anderer Programme bleiben, wie sie sind.
if ($DisableLegacyTls) {
    $protocols = "HKLM:\SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols"
    $changed = @()
    foreach ($protocol in "TLS 1.0", "TLS 1.1") {
        $key = Join-Path (Join-Path $protocols $protocol) "Server"
        $current = (Get-ItemProperty -Path $key -Name Enabled -ErrorAction SilentlyContinue)
        if ($null -eq $current -or $current.Enabled -ne 0) {
            # Ohne -Force auf einen vorhandenen Schlüssel: Das würde seine übrigen Werte entfernen.
            if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
            New-ItemProperty -Path $key -Name Enabled -Value 0 -PropertyType DWord -Force | Out-Null
            $changed += $protocol
        }
    }
    if ($changed.Count -gt 0) {
        Write-Warning ("{0} für eingehende Verbindungen abgeschaltet (ganzer Server). Wirksam nach einem Neustart des Servers." -f ($changed -join " und "))
    }
    else {
        Write-Host "TLS 1.0 und TLS 1.1 waren für eingehende Verbindungen schon abgeschaltet."
    }
}

# --- 6b. Cipher-Suites mit SHA-1 abschalten (nur mit -DisableSha1CipherSuites, seit 3.72.0) ---
# Gemeint sind die Suiten, deren Name auf _SHA endet (Nachrichtenprüfung mit SHA-1), etwa
# TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA. Der Weg von Microsoft ist Disable-TlsCipherSuite aus dem
# Modul TLS (ab Windows Server 2016):
# https://learn.microsoft.com/windows-server/security/tls/manage-tls
# Anders als Abschnitt 6 gilt das für beide Richtungen: Die Liste der Suiten trennt nicht nach
# Server und Client. Legt eine Gruppenrichtlinie die Liste fest, gilt nur sie; dann ändert das
# Skript nichts.
function Select-Sha1CipherSuiteName {
    # Namen mit SHA-1. In einer Richtlinie darf noch die Kurve folgen (_P256, vor Windows 10).
    param([string[]] $Names)
    return @($Names | Where-Object { $_ -cmatch '_SHA(_P\d+)?$' })
}

function Get-Sha1CipherSuitePlan {
    # Was abgeschaltet würde und was bliebe. Usable: bleibende Suiten für TLS 1.2 (771 = 0x0303)
    # mit Verschlüsselung und Zertifikat, also ohne NULL und PSK.
    param([object[]] $Suites)
    $before = @($Suites | ForEach-Object { [string] $_.Name })
    $disable = @(Select-Sha1CipherSuiteName -Names $before)
    $remaining = @($Suites | Where-Object { [string] $_.Name -notin $disable })
    $usable = @($remaining | Where-Object {
        @($_.Protocols) -contains 771 -and [string] $_.Name -cnotmatch '_(NULL|PSK)_'
    } | ForEach-Object { [string] $_.Name })
    return @{ Before = $before; Disable = $disable; Usable = $usable }
}

if ($DisableSha1CipherSuites) {
    $policyKey = "HKLM:\SOFTWARE\Policies\Microsoft\Cryptography\Configuration\SSL\00010002"
    $policy = Get-ItemProperty -Path $policyKey -Name Functions -ErrorAction SilentlyContinue
    $policyNames = @()
    if ($null -ne $policy) {
        $policyNames = @((@($policy.Functions) -join ",").Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    $tlsCommands = @(Get-Command -Name Get-TlsCipherSuite, Disable-TlsCipherSuite -ErrorAction SilentlyContinue)
    if ($policyNames.Count -gt 0) {
        $policySha1 = @(Select-Sha1CipherSuiteName -Names $policyNames)
        if ($policySha1.Count -gt 0) {
            Write-Warning ("Cipher-Suites mit SHA-1 nicht abgeschaltet: Die Gruppenrichtlinie 'SSL Cipher Suite Order' legt die Liste fest und geht der lokalen Einstellung vor. Dort entfernen: {0}" -f ($policySha1 -join ", "))
        }
        else {
            Write-Host "Cipher-Suites mit SHA-1: Die Gruppenrichtlinie 'SSL Cipher Suite Order' legt die Liste fest und enthält keine. Nichts geändert."
        }
    }
    elseif ($tlsCommands.Count -lt 2) {
        Write-Warning "Cipher-Suites mit SHA-1 nicht abgeschaltet: Get-TlsCipherSuite und Disable-TlsCipherSuite (Modul TLS, ab Windows Server 2016) fehlen."
    }
    else {
        # Get-TlsCipherSuite gibt eine Liste als ein Objekt aus: $_ ist die ganze Liste, erst
        # ihre Ausgabe zerlegt sie. Deshalb überall erst ForEach-Object { $_ }.
        $plan = Get-Sha1CipherSuitePlan -Suites @(Get-TlsCipherSuite | ForEach-Object { $_ })
        if ($plan.Disable.Count -eq 0) {
            Write-Host "Cipher-Suites mit SHA-1 waren schon abgeschaltet."
        }
        elseif ($plan.Usable.Count -eq 0) {
            Write-Warning "Cipher-Suites mit SHA-1 nicht abgeschaltet: Danach bliebe keine Suite für TLS 1.2 übrig. Nichts geändert."
        }
        else {
            # Erst den Stand für den Rückbau festhalten, dann ändern. Enable-TlsCipherSuite setzt
            # eine Suite mit -Position an ihre alte Stelle, wenn man in dieser Reihenfolge vorgeht.
            $record = Join-Path $logDir ("tls-cipher-suites-{0}.txt" -f (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss"))
            $recordLines = @(
                "# install.ps1 -DisableSha1CipherSuites, $((Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss')) UTC"
                "# Cipher-Suites vor der Änderung, in der Reihenfolge von Get-TlsCipherSuite:"
            ) + @($plan.Before | ForEach-Object { "#   $_" }) + @(
                "# Rückbau: diese Befehle in dieser Reihenfolge als Administrator, danach Neustart."
            ) + @($plan.Disable | ForEach-Object { "Enable-TlsCipherSuite -Name $_ -Position $([array]::IndexOf($plan.Before, $_))" })
            $recordWritten = $false
            try {
                Set-Content -Path $record -Value $recordLines -Encoding UTF8
                $recordWritten = $true
            }
            catch {
                Write-Warning ("Cipher-Suites mit SHA-1 nicht abgeschaltet: Der Stand für den Rückbau ließ sich nicht nach {0} schreiben ({1}). Nichts geändert." -f $record, $_.Exception.GetType().Name)
            }
            if ($recordWritten) {
                foreach ($suite in $plan.Disable) {
                    try { Disable-TlsCipherSuite -Name $suite }
                    catch { Write-Warning ("Disable-TlsCipherSuite {0} gescheitert ({1})." -f $suite, $_.Exception.GetType().Name) }
                }
                # Gemeldet wird, was Windows danach nennt, nicht was geplant war.
                $after = @((Get-TlsCipherSuite | ForEach-Object { $_ }) | ForEach-Object { [string] $_.Name })
                $done = @($plan.Disable | Where-Object { $_ -notin $after })
                $left = @($plan.Disable | Where-Object { $_ -in $after })
                if ($done.Count -gt 0) {
                    Write-Warning ("{0} Cipher-Suites mit SHA-1 abgeschaltet: {1}. Das gilt für den ganzen Server, für ein- und ausgehende Verbindungen aller Dienste über Schannel, nicht nur für das Portal. Wirksam sicher erst nach einem Neustart des Servers." -f $done.Count, ($done -join ", "))
                }
                if ($left.Count -gt 0) {
                    Write-Warning ("Weiter aktiv trotz Versuch: {0}" -f ($left -join ", "))
                }
                Write-Host ("  Vorher aktiv ({0}): {1}" -f $plan.Before.Count, ($plan.Before -join ", "))
                Write-Host ("  Jetzt aktiv ({0}): {1}" -f $after.Count, ($after -join ", "))
                Write-Host "  Rückbau: die Befehle aus $record ausführen (Enable-TlsCipherSuite je Suite an ihrer alten Stelle), dann neu starten."
            }
        }
    }
}

# --- 7. Automatisches Update ------------------------------------------------------------------
$updateTask = "$TaskName-update"
if ($SkipAutoUpdate) {
    if (Get-ScheduledTask -TaskName $updateTask -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $updateTask -Confirm:$false
        Write-Host "Aufgabe $updateTask entfernt (kein automatisches Update)."
    }
}
else {
    # Mit diesen Einstellungen ruft die Aufgabe das install.ps1 eines neuen Pakets auf. Nicht
    # dabei: das Zertifikat (die Bindung der Website bleibt, auch nach einem Tausch im IIS), das
    # Konto (gilt aus der bestehenden Aufgabe) und einmalige Schalter für den Server.
    $settingValues = [ordered]@{
        HostName = $HostName; InstallDirectory = $InstallDirectory; DataRoot = $DataRoot; SiteDirectory = $SiteDirectory
        SiteName = $SiteName; TaskName = $TaskName; Port = $Port; SkipIis = [bool] $SkipIis; AllowHttp = [bool] $AllowHttp
        PrometheusPort = $PrometheusPort; GrafanaPort = $GrafanaPort; SkipOcr = [bool] $SkipOcr
        UpdateDirectory = $UpdateDirectory; UpdateWriters = $updateWriterSids; SkipAutoUpdate = $false
    }
    $settingLines = @("# Von install.ps1 geschrieben, für das automatische Update. Änderungen: install.ps1 mit anderen Parametern.", "@{")
    foreach ($key in $settingValues.Keys) {
        $value = $settingValues[$key]
        $text = if ($value -is [bool]) { "`$$value".ToLowerInvariant() }
        elseif ($value -is [int]) { "$value" }
        elseif ($value -is [array]) { "@(" + (@($value | ForEach-Object { "'$_'" }) -join ", ") + ")" }
        else { "'" + ([string] $value).Replace("'", "''") + "'" }
        $settingLines += "    $key = $text"
    }
    [System.IO.File]::WriteAllLines($autoUpdateSettings, [string[]] ($settingLines + "}"), (New-Object System.Text.UTF8Encoding($true)))
    # Eine Installation, die bis hierher kommt, erledigt ein gescheitertes Update.
    $brokenUpdate = Join-Path $autoUpdateDir "intern\gescheitert.json"
    if (Test-Path -LiteralPath $brokenUpdate) { Remove-Item -LiteralPath $brokenUpdate -Force }

    $updateScript = Join-Path $InstallDirectory "auto-update.ps1"
    $updateArgument = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$updateScript`" -Root `"$autoUpdateDir`""
    $registeredUpdate = Get-ScheduledTask -TaskName $updateTask -ErrorAction SilentlyContinue
    # Beim automatischen Update läuft dieses Skript aus der Aufgabe heraus: Stimmt sie schon,
    # bleibt sie unberührt.
    if (-not $registeredUpdate -or @($registeredUpdate.Actions)[0].Arguments -ne $updateArgument) {
        $updateAction = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe") -Argument $updateArgument
        $updateTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
        $updatePrincipal = New-ScheduledTaskPrincipal -UserId $sidSystem -LogonType ServiceAccount -RunLevel Highest
        $updateTaskSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 3) -Priority 5 `
            -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName $updateTask -Action $updateAction -Trigger $updateTrigger -Principal $updatePrincipal `
            -Settings $updateTaskSettings -Description "Automatisches Update des Infrastruktur-Portals aus $UpdateDirectory" -Force | Out-Null
    }
    Write-Host "Automatisches Update: Pakete aus $UpdateDirectory (Aufgabe $updateTask); Termin im Portal unter Verwaltung > Allgemein"
}

Write-Host ""
Write-Host "Fertig. Infrastruktur-Portal $version ist installiert."
Write-Host "Konfiguration: $envFile$(if ($createdConfig) { ' (neu angelegt)' })"
Write-Host "Protokoll:     $logDir\portal.log"
if ($updateBackup) {
    Write-Host "Sicherung vor dem Update: $updateBackup"
    # Seit 3.65.1 diese Reihenfolge: Erst installieren bricht an "check" ab (Schema zu
    # neu), und ausgetauschte Programme des Monitorings bleiben gestoppt.
    Write-Host "  Zurück auf $previousVersion`: Aufgabe stoppen, portal.sqlite3-wal/-shm löschen, die Sicherung als"
    Write-Host "  $dataDir\portal.sqlite3 zurückkopieren, dann das Paket von $previousVersion mit -SkipBackup installieren."
}
# Seit 3.38.4 mit der Seite: Seit 3.19.0 gibt es keine Seite „Portal“ mehr, sondern vier.
Write-Host "Konfiguration geändert: Verwaltung > Portal > Allgemein, Abschnitt Konfigurationsdatei:"
Write-Host "                        Konfiguration prüfen, dann Neu einlesen"
Write-Host "Neustart des Portals:   Stop-ScheduledTask $TaskName; Start-ScheduledTask $TaskName"

# Ersteinrichtung: Den ersten Admin legt man beim ersten Aufruf im Browser an, mit diesem Code.
$ErrorActionPreference = "Continue"
$setupCode = (& $pythonExe "-m" "infraportal" "--env-file" $envFile "setup-code" 2>$null | Out-String).Trim()
$ErrorActionPreference = "Stop"
if ($setupCode) {
    $scheme = if ($CertificateThumbprint) { "https" } else { "http" }
    Write-Host ""
    Write-Host "Ersteinrichtung: $scheme`://$HostName/ öffnen und den ersten Admin anlegen."
    Write-Host "Einrichtungscode: $setupCode"
}
