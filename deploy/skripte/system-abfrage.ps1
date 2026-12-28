#Requires -Version 5.1
<#
.SYNOPSIS
    Fragt Windows-Server aus einer Textdatei per PowerShell-Remoting ab: Betriebssystem,
    Patchstand und installierte Anwendungen mit Version.

.DESCRIPTION
    Läuft auf einem Verwaltungsrechner, nicht auf dem Portal-Server. Das Skript verbindet sich
    mit jedem Server aus der Liste (WinRM, Invoke-Command) und liest dort nur:

      - Betriebssystem, Version, Build und letzten Neustart (Win32_OperatingSystem),
      - das Datum des zuletzt installierten Updates (Get-HotFix),
      - die IP-Adressen der aktiven Netzwerkkarten mit Präfixlänge und Netz in CIDR-Schreibweise
        (Win32_NetworkAdapterConfiguration), ohne Link-Local-Adressen,
      - mit -FolderPath die Größe der genannten Ordner (Dateien samt Unterordnern),
      - die installierten Anwendungen aus den Uninstall-Schlüsseln der Registry, 64 und 32 Bit.
        Win32_Product wird bewusst nicht benutzt: Die Klasse erfasst nur Software des Windows
        Installers und ist langsam,
      - seit Portal 2.15.0 die geplanten Aufgaben außerhalb von \Microsoft\, unerwartete
        Neustarts der letzten 7 Tage (Ereignis 41 und 6008), die Bindungen des IIS und den
        Zustand von Defender. Aufgaben, Systemprotokoll und IIS brauchen Administratorrechte;
        ohne sie stehen sie in "missing",
      - seit Portal 3.72.0 die Laufzeiten PHP, Java, .NET und .NET Framework mit Version, Pfad
        und Herkunft: aus Registry, IIS-Konfiguration, der Versionsangabe der Dateien, der Datei
        "release" einer Java-Installation und Ordnernamen. Keine der Laufzeiten wird gestartet.
        Die IIS-Konfiguration und die Pfade laufender Prozesse brauchen Administratorrechte.

    Es ändert auf den Servern nichts. Ergebnis im Ausgabeordner:

      systeme.csv     eine Zeile je Server
      software.csv    eine Zeile je Server und Anwendung
      fehler.csv      Server, die nicht abgefragt werden konnten, mit Grund
      sendefehler.csv nur mit -PortalUrl: Datensätze, die das Portal nicht angenommen hat
      json\<name>.json  je Server ein Datensatz im Format der Anwendung "Server / Systeme"
                      (docs/systeme.md)

    Serverliste: eine Textdatei, ein Server je Zeile. Leere Zeilen und Zeilen, die mit # beginnen,
    zählen nicht. "localhost" oder "." fragt den eigenen Rechner ohne Remoting ab.

    Voraussetzungen: PowerShell-Remoting ist auf den Servern eingeschaltet (auf Windows Server
    Standard), das ausführende Konto ist dort Administrator oder Mitglied der
    Remoteverwaltungsbenutzer, und der Verwaltungsrechner erreicht Port 5985 (mit -UseSsl 5986).
    Ohne -Credential gilt das angemeldete Konto. Ohne WMI-Rechte (kein Administrator) fehlen
    letztes Update und letzter Neustart; das Feld "missing" nennt sie (seit Portal 1.36.0).
    Seit Portal 1.36.0 kann das Portal die Server auch selbst abfragen (docs/systeme.md).

.PARAMETER ServerFile
    Textdatei mit den Servernamen, einer je Zeile.

.PARAMETER OutputDirectory
    Ordner für das Ergebnis. Er wird angelegt; vorhandene Dateien gleichen Namens werden ersetzt.

.PARAMETER Credential
    Anderes Konto für die Verbindung, z. B. (Get-Credential). Das Skript speichert es nicht.

.PARAMETER ThrottleLimit
    Wie viele Server gleichzeitig abgefragt werden; im Heartbeat-Lauf, wie viele Prüfungen
    gleichzeitig hinausgehen.

.PARAMETER Heartbeat
    Heartbeat-Lauf (ab Portal 3.10.0): holt vom Portal die Prüfaufträge der Server mit
    Inventarisierung "extern", prüft von diesem Rechner aus Erreichbarkeit (Port der Abfrage,
    eingetragene Ports, HTTP(S), Ping) und meldet die Ergebnisse. Braucht -PortalUrl und
    -TokenFile, keine Serverliste und kein Konto auf den Servern. Als geplante Aufgabe jede
    Minute einrichten. Ergebnis 0 = gemeldet, 3 = das Portal war nicht erreichbar; dann steht
    der Grund in heartbeat-fehler.txt im Ausgabeordner.

.PARAMETER ChecksFile
    Heartbeat-Lauf ohne Verbindung zum Portal (ab Portal 3.34.0): Datei mit den Prüfaufträgen,
    wie sie portal-uebergabe.ps1 -FetchChecks auf einem Rechner mit Verbindung zum Portal holt
    und -Unpack hier ablegt. Braucht -ResultFile, kein -PortalUrl und kein Token. Ergebnis 0 =
    geprüft und geschrieben, 4 = Auftragsdatei fehlt, ist unlesbar oder älter als
    -ChecksMaxAgeHours.

.PARAMETER ResultFile
    Zu -ChecksFile: Datei für die Ergebnisse im Format von /api/v1/systems/heartbeat. Sie geht
    mit portal-uebergabe.ps1 -Pack -Kind heartbeat an den Rechner, der das Portal erreicht.

.PARAMETER ChecksMaxAgeHours
    Zu -ChecksFile: so alt darf die Auftragsdatei höchstens sein, 1 bis 720, Vorgabe 24. Ist
    sie älter, kommen keine neuen Aufträge mehr an; der Lauf endet dann mit Ergebnis 4, statt
    mit einem alten Stand weiterzuprüfen.

.PARAMETER Collector
    Name dieses Rechners gegenüber dem Portal (Zulieferer). Vorgabe: der eigene FQDN.

.PARAMETER UseSsl
    Verbindung über HTTPS (Port 5986).

.PARAMETER FolderPath
    Ordner, deren Größe auf jedem Server gemessen wird, z. B. C:\Temp (ab Portal 2.11.0).
    Mehrere mit Komma (ein Komma im Ordnernamen geht deshalb nicht). Ohne die Angabe wird
    nichts gemessen. Ein Ordner, den es auf einem
    Server nicht gibt, steht dort als nicht vorhanden.

.PARAMETER FolderSeconds
    Zeit in Sekunden, die alle Ordner eines Servers zusammen haben, 5 bis 600, Vorgabe 20
    (ab Portal 2.12.0). Was bis dahin nicht gezählt ist, fehlt, und die Größe gilt als
    Mindestwert. Gemessen wurden rund 7.000 (erster Lauf) bis 27.000 Dateien je Sekunde.

.PARAMETER PortalUrl
    Adresse des Portals, z. B. https://portal.firma.example. Dann sendet das Skript jeden
    Datensatz an die Anwendung "Systeme" (ab Portal 1.30.0). Braucht -TokenFile.

.PARAMETER TokenFile
    Textdatei mit dem API-Token des Portals, sonst nichts. Das Token steht so nie im Befehl. Die
    Datei sollte nur das ausführende Konto lesen dürfen. Seit Portal 4.0.0 ein eigenes Token je
    Skript (Seite API, Reiter Tokens): Art "nur schreiben", Anwendung "Server / Systeme".

.EXAMPLE
    .\system-abfrage.ps1 -ServerFile .\server.txt

.EXAMPLE
    .\system-abfrage.ps1 -ServerFile .\server.txt -Credential (Get-Credential) -OutputDirectory D:\Abfrage

.EXAMPLE
    .\system-abfrage.ps1 -ServerFile .\server.txt -PortalUrl https://portal.firma.example -TokenFile .\token.txt

.EXAMPLE
    .\system-abfrage.ps1 -ServerFile .\server.txt -FolderPath 'C:\Temp', 'D:\Ablage'
#>
[CmdletBinding()]
param(
    # Für die Abfrage nötig; der Heartbeat-Lauf (-Heartbeat) bekommt seine Server vom Portal.
    [string] $ServerFile,
    [string] $OutputDirectory = ".\system-abfrage",
    [pscredential] $Credential,
    [ValidateRange(1, 64)]
    [int] $ThrottleLimit = 16,
    [switch] $UseSsl,
    [string[]] $FolderPath = @(),
    [ValidateRange(5, 600)]
    [int] $FolderSeconds = 20,
    [string] $PortalUrl,
    [string] $TokenFile,
    # Seit 3.2.0: kurzer Lauf, nur Neustart, Laufwerke, Dienste und geplante Aufgaben.
    [switch] $State,
    # Seit 3.10.0: Heartbeat-Lauf, prüft die Erreichbarkeit der Server auf "extern".
    [switch] $Heartbeat,
    # Seit 3.34.0: Heartbeat-Lauf ohne Verbindung zum Portal, Aufträge und Ergebnisse als Datei.
    [string] $ChecksFile,
    [string] $ResultFile,
    [ValidateRange(1, 720)]
    [int] $ChecksMaxAgeHours = 24,
    # Name dieses Rechners gegenüber dem Portal; Vorgabe: der eigene FQDN.
    [string] $Collector
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Seit Portal 4.0.0: die Kennung "code" aus der Fehlerantwort (RFC 9457), z. B. " (token_expired)".
# Nur eine Kennung aus Kleinbuchstaben und _, nie ein anderer Teil der Antwort.
function Get-ProblemCode($ErrorRecord) {
    try {
        $text = [string]$ErrorRecord.ErrorDetails.Message
        if ($text) {
            $code = [string](ConvertFrom-Json -InputObject $text -ErrorAction Stop).code
            if ($code -cmatch '^[a-z][a-z_]{0,39}$') { return " ($code)" }
        }
    } catch { }
    return ""
}

# Läuft auf dem abgefragten Server. Gibt genau ein Objekt zurück und ändert nichts.
$collect = {
    # Was ohne WMI-Rechte nicht lesbar ist, bleibt leer und steht in "missing" (seit 1.36.0):
    # Ein Konto, das nur zu den Remoteverwaltungsbenutzern gehört, darf kein WMI/CIM lesen,
    # wohl aber die Registry und die Netzwerkkarten über .NET.
    $missing = @()
    # Kurzer Lauf (seit 3.2.0): Ist das erste Argument "state", liest der Block nur, was sich
    # schnell ändert und Alarme auslöst: Neustart, Laufwerke, Dienste, geplante Aufgaben und
    # unerwartete Neustarts. Letztes Update, Software, Ordner, Zertifikate, IIS und Defender
    # bleiben aus; das Portal übernimmt aus einem kurzen Lauf nur die gelesenen Teile.
    $stateOnly = ($args.Count -gt 0 -and "$($args[0])" -eq "state")
    # Jede verweigerte CIM-Anfrage wartet mehrere Sekunden: Nach der ersten Absage fragt der
    # Block kein weiteres Mal über CIM/WMI.
    $os = $null
    $cim = $true
    try {
        $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    } catch {
        $os = $null
        $cim = $false
    }
    $current = Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -ErrorAction SilentlyContinue
    if ($os) {
        $osName = [string]$os.Caption
        $osVersion = [string]$os.Version
        $osBuild = [string]$os.BuildNumber
        $lastBoot = $os.LastBootUpTime.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    } else {
        $product = [string]$current.ProductName
        $osName = if ($product -and $product -notlike "Microsoft *") { "Microsoft $product" } else { $product }
        $osBuild = [string]$current.CurrentBuild
        $osVersion = if ($current.PSObject.Properties.Name -contains "CurrentMajorVersionNumber") {
            "{0}.{1}.{2}" -f $current.CurrentMajorVersionNumber, $current.CurrentMinorVersionNumber, $current.CurrentBuild
        } else { [string]$current.CurrentVersion }
        $lastBoot = ""
        $missing += "letzter Neustart"
    }

    # Seit 3.59.0 geht die Liste der installierten Patches mit ("hotfixes"), für die Patch-Suche.
    $lastUpdate = $null
    $hotfixes = $null
    if (-not $stateOnly) { try {
        if (-not $cim) { throw "ohne WMI" }
        $hotfixList = @(Get-HotFix -ErrorAction Stop)
        $lastUpdate = $hotfixList |
            Where-Object { $_.InstalledOn } |
            Sort-Object InstalledOn |
            Select-Object -Last 1 -ExpandProperty InstalledOn
        $hotfixes = @(foreach ($hotfix in $hotfixList) {
            $hotfixDate = ""
            try { if ($hotfix.InstalledOn) { $hotfixDate = ([datetime]$hotfix.InstalledOn).ToString("yyyy-MM-dd") } } catch { $hotfixDate = "" }
            [pscustomobject]@{
                id          = [string]$hotfix.HotFixID
                description = [string]$hotfix.Description
                installed   = $hotfixDate
            }
        })
    } catch {
        $lastUpdate = $null
        $hotfixes = $null
        $missing += "letztes Update"
    } }

    $keys = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    # MSI-Produkte: UpgradeCode je ProductCode (seit 1.39.0). Die Registry speichert beide
    # "gepackt" (Gruppen umgedreht); die Umrechnung ist ihr eigenes Gegenstueck. Lesbar fuer die
    # Gruppe "Benutzer", also auch fuer ein Konto ohne Adminrechte.
    function Convert-PackedGuid([string] $Value) {
        $hex = $Value -replace "[{}-]", ""
        if ($hex -notmatch "^[0-9A-Fa-f]{32}$") { return "" }
        $out = New-Object System.Text.StringBuilder
        foreach ($part in @(@(0, 8), @(8, 4), @(12, 4))) {
            $chunk = $hex.Substring($part[0], $part[1]).ToCharArray()
            [Array]::Reverse($chunk)
            [void]$out.Append((-join $chunk))
        }
        for ($i = 16; $i -lt 32; $i += 2) {
            [void]$out.Append($hex[$i + 1])
            [void]$out.Append($hex[$i])
        }
        return $out.ToString().ToUpperInvariant()
    }
    $upgradeOf = @{}
    $upgradeRoot = "HKLM:\SOFTWARE\Classes\Installer\UpgradeCodes"
    if (-not $stateOnly -and (Test-Path -Path $upgradeRoot)) {
        try {
            foreach ($upgradeKey in (Get-ChildItem -Path $upgradeRoot -ErrorAction Stop)) {
                foreach ($packedProduct in $upgradeKey.GetValueNames()) {
                    if ($packedProduct) { $upgradeOf[$packedProduct.ToUpperInvariant()] = $upgradeKey.PSChildName }
                }
            }
        } catch {
            $missing += "UpgradeCodes"
        }
    }
    $seen = @{}
    if ($stateOnly) { $keys = @() }
    # Seit 3.72.0: wohin Installer etwas gelegt haben, für die Herkunft einer Laufzeit.
    $installDirs = @()
    $software = foreach ($entry in $(if ($keys.Count -gt 0) { Get-ItemProperty -Path $keys -ErrorAction SilentlyContinue })) {
        $names = $entry.PSObject.Properties.Name
        if ($names -contains "InstallLocation" -and "$($entry.InstallLocation)".Trim()) {
            $installDirs += "$($entry.InstallLocation)".Trim().Trim('"').TrimEnd("\")
        }
        if ($names -notcontains "DisplayName" -or -not $entry.DisplayName) { continue }
        if ($names -contains "SystemComponent" -and $entry.SystemComponent -eq 1) { continue }
        if ($names -contains "ParentKeyName" -and $entry.ParentKeyName) { continue }
        $version = if ($names -contains "DisplayVersion") { [string]$entry.DisplayVersion } else { "" }
        $id = "{0}|{1}" -f $entry.DisplayName, $version
        if ($seen.ContainsKey($id)) { continue }
        $seen[$id] = $true
        $installed = ""
        if ($names -contains "InstallDate" -and "$($entry.InstallDate)" -match "^(\d{4})(\d{2})(\d{2})$") {
            $installed = "{0}-{1}-{2}" -f $Matches[1], $Matches[2], $Matches[3]
        }
        $upgradeCode = ""
        $packed = Convert-PackedGuid $entry.PSChildName
        if ($packed -and $upgradeOf.ContainsKey($packed)) { $upgradeCode = Convert-PackedGuid $upgradeOf[$packed] }
        [pscustomobject]@{
            name      = [string]$entry.DisplayName
            version   = $version
            publisher = if ($names -contains "Publisher") { [string]$entry.Publisher } else { "" }
            installed = $installed
            key       = [string]$entry.PSChildName
            upgrade_code = $upgradeCode
        }
    }

    # Adressen mit Präfixlänge. Get-NetIPAddress kennt die Herkunft einer Adresse: Kurzlebige
    # IPv6-Adressen (SuffixOrigin Random, wechseln täglich) und Link-Local bleiben draußen.
    # Ohne WMI-Rechte liefert .NET dieselben Angaben für die aktiven Netzwerkkarten.
    $pairs = @()
    try {
        if (-not $cim) { throw "ohne WMI" }
        $pairs = @(
            Get-NetIPAddress -ErrorAction Stop |
                Where-Object {
                    $_.AddressState -eq "Preferred" -and
                    "$($_.SuffixOrigin)" -ne "Random" -and
                    "$($_.PrefixOrigin)" -ne "WellKnown" -and
                    $_.IPAddress -notlike "fe80:*" -and
                    $_.IPAddress -notlike "169.254.*"
                } |
                Sort-Object AddressFamily, IPAddress |
                ForEach-Object { , @([string]$_.IPAddress, [string]$_.PrefixLength) }
        )
    } catch {
        $pairs = @(
            [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
                Where-Object {
                    $_.OperationalStatus -eq "Up" -and
                    "$($_.NetworkInterfaceType)" -ne "Loopback"
                } |
                ForEach-Object { $_.GetIPProperties().UnicastAddresses } |
                Where-Object {
                    "$($_.DuplicateAddressDetectionState)" -eq "Preferred" -and
                    "$($_.SuffixOrigin)" -ne "Random" -and
                    "$($_.PrefixOrigin)" -ne "WellKnown"
                } |
                Sort-Object { $_.Address.AddressFamily }, { $_.Address.ToString() } |
                ForEach-Object { , @(($_.Address.ToString() -replace "%.*$", ""), [string]$_.PrefixLength) }
        )
    }
    $addresses = foreach ($pair in $pairs) {
        & {
            $ip = $pair[0]
            if ($ip -like "fe80:*" -or $ip -like "169.254.*") { return }
            $subnet = $pair[1]
            $prefix = ""
            if ($subnet -match "^[0-9]+$") {
                $prefix = $subnet
            } elseif ($subnet -match "^[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+$") {
                $bits = ($subnet.Split(".") | ForEach-Object { [Convert]::ToString([int]$_, 2) }) -join ""
                $prefix = [string]($bits.ToCharArray() | Where-Object { $_ -eq "1" }).Count
            }
            # Netz in CIDR-Schreibweise: Adresse mit der Maske aus der Präfixlänge verknüpfen.
            $network = ""
            if ($prefix) {
                $bytes = ([System.Net.IPAddress]::Parse(($ip -replace "%.*$", ""))).GetAddressBytes()
                $remaining = [int]$prefix
                for ($b = 0; $b -lt $bytes.Length; $b++) {
                    $take = [Math]::Max(0, [Math]::Min(8, $remaining))
                    $mask = (0xFF -shl (8 - $take)) -band 0xFF
                    $bytes[$b] = [byte]($bytes[$b] -band $mask)
                    $remaining -= $take
                }
                $network = "{0}/{1}" -f (New-Object System.Net.IPAddress (, $bytes)).ToString(), $prefix
            }
            [pscustomobject]@{ ip = $ip; prefix = $prefix; network = $network }
        }
    }

    # Der Name einer Arbeitsgruppe ist keine Domäne: Dann bleibt der Rechnername allein.
    # Seit Portal 1.33.0 ist der Name eines Systems der FQDN. In einer Domäne sendet das Skript
    # ihn selbst; ohne Domäne ergänzt das Portal den Rechnernamen über seine DNS-Suffixe und
    # lehnt die Meldung ab, wenn das DNS ihn nicht kennt. Ohne WMI-Rechte kommt die Domäne aus .NET.
    $domain = ""
    try {
        if (-not $cim) { throw "ohne WMI" }
        $computer = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        if ($computer.PartOfDomain) { $domain = $computer.Domain }
    } catch {
        $domain = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().DomainName
    }
    # Hardware, Datenträger, Patchstand und Dienste (seit 1.37.0), alles ohne Administratorrechte
    # lesbar bis auf die Kerne (WMI) und den Laufstatus der Dienste (Dienststeuerung).
    $cpuKey = Get-ItemProperty -Path "HKLM:\HARDWARE\DESCRIPTION\System\CentralProcessor\0" -ErrorAction SilentlyContinue
    $cores = ""
    if ($cim) {
        try {
            $cores = [string](Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Measure-Object -Property NumberOfCores -Sum).Sum
        } catch {
            $cores = ""
        }
    }
    $memory = ""
    try {
        Add-Type -AssemblyName Microsoft.VisualBasic
        $memory = [string](New-Object Microsoft.VisualBasic.Devices.ComputerInfo).TotalPhysicalMemory
    } catch {
        $memory = ""
    }
    $disks = foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
        if ("$($drive.DriveType)" -ne "Fixed" -or -not $drive.IsReady) { continue }
        [pscustomobject]@{
            name       = $drive.Name.TrimEnd("\")
            label      = [string]$drive.VolumeLabel
            filesystem = [string]$drive.DriveFormat
            size       = [string]$drive.TotalSize
            free       = [string]$drive.TotalFreeSpace
        }
    }
    # Größe ausgewählter Ordner (seit 2.11.0). Die Pfade kommen als Argumente des Blocks; ohne
    # Argumente wird nichts gemessen. Gezählt werden die Dateien des Ordners und aller
    # Unterordner; Verknüpfungen (Junctions, symbolische Links) folgt die Messung nicht.
    # Seit 2.12.0: Ist das erste Argument eine Zahl, ist es die Zeit in Sekunden für alle Ordner
    # zusammen (sonst 20). Zwei Durchgänge: Im ersten bekommt jeder Ordner seinen Anteil an der
    # Zeit, die noch übrig ist; im zweiten zählen die Ordner weiter, die damit nicht fertig
    # wurden, mit der Zeit, die die anderen nicht gebraucht haben. reason nennt, warum eine
    # Größe nur ein Mindestwert ist: "time" (Zeit abgelaufen) oder "access" (ein Ordner war für
    # das Konto nicht lesbar). Gemessen: rund 7.000 (erster Lauf) bis 27.000 Dateien je Sekunde.
    $folderArguments = @($args | Where-Object { $_ -and "$_" -ne "state" })
    $folderSeconds = 20
    if ($folderArguments.Count -gt 0 -and "$($folderArguments[0])" -match "^[0-9]+$") {
        $folderSeconds = [int]$folderArguments[0]
        $folderArguments = @($folderArguments | Select-Object -Skip 1)
    }
    $folderClock = [System.Diagnostics.Stopwatch]::StartNew()
    $folderReparse = [int][System.IO.FileAttributes]::ReparsePoint
    $folderStates = @(foreach ($folderPath in $folderArguments) {
        $state = [pscustomobject]@{
            path   = [string]$folderPath
            exists = [System.IO.Directory]::Exists([string]$folderPath)
            size   = [long]0
            files  = [long]0
            reason = ""
            stack  = New-Object "System.Collections.Generic.Stack[System.IO.DirectoryInfo]"
        }
        if ($state.exists) { $state.stack.Push((New-Object System.IO.DirectoryInfo $state.path)) }
        $state
    })
    foreach ($folderPass in 1, 2) {
        $folderOpen = @($folderStates | Where-Object { $_.stack.Count -gt 0 })
        $folderIndex = 0
        foreach ($state in $folderOpen) {
            $folderIndex++
            $folderNow = $folderClock.Elapsed.TotalSeconds
            $folderEnd = $folderNow + [Math]::Max(0, $folderSeconds - $folderNow) / ($folderOpen.Count - $folderIndex + 1)
            $size = [long]$state.size
            $files = [long]$state.files
            $stack = $state.stack
            while ($stack.Count -gt 0) {
                if ($folderClock.Elapsed.TotalSeconds -gt $folderEnd) { break }
                $directory = $stack.Pop()
                try {
                    $list = $directory.GetFiles()
                    $files += $list.Length
                    foreach ($file in $list) { $size += $file.Length }
                    foreach ($sub in $directory.GetDirectories()) {
                        if (([int]$sub.Attributes -band $folderReparse) -eq 0) { $stack.Push($sub) }
                    }
                } catch {
                    $state.reason = "access"
                }
            }
            $state.size = $size
            $state.files = $files
        }
    }
    $folders = foreach ($state in $folderStates) {
        # Was noch auf dem Stapel liegt, wurde aus Zeitgründen nicht gezählt.
        $reason = if ($state.stack.Count -gt 0) { "time" } else { $state.reason }
        [pscustomobject]@{
            path     = $state.path
            exists   = [bool]$state.exists
            size     = [string]$state.size
            files    = [string]$state.files
            complete = (-not $reason)
            reason   = $reason
        }
    }
    $rebootPending = (Test-Path -Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired") -or
        (Test-Path -Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending")
    $status = @{}
    try {
        foreach ($svc in (Get-Service -ErrorAction Stop)) { $status[$svc.Name] = [string]$svc.Status }
    } catch {
        $missing += "Dienststatus"
    }
    $services = foreach ($key in (Get-ChildItem -Path "HKLM:\SYSTEM\CurrentControlSet\Services" -ErrorAction SilentlyContinue)) {
        $svc = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
        if (-not $svc) { continue }
        $props = $svc.PSObject.Properties.Name
        # Nur Windows-Dienste (Typ 0x10/0x20), keine Treiber und keine Instanzen je Benutzer.
        if ($props -notcontains "Type" -or ($svc.Type -band 0x30) -eq 0 -or ($svc.Type -band 0x40)) { continue }
        if ($props -notcontains "ImagePath") { continue }
        $display = if ($props -contains "DisplayName" -and "$($svc.DisplayName)" -notlike "@*") { [string]$svc.DisplayName } else { $key.PSChildName }
        $start = switch ([int]$svc.Start) { 2 { "Automatic" } 3 { "Manual" } 4 { "Disabled" } default { "System" } }
        # Seit 2.15.0: Start über einen Auslöser (Unterschlüssel TriggerInfo). Solche Dienste
        # stehen meist, bis der Auslöser kommt; das Portal hebt sie nicht als gestoppt hervor.
        $trigger = $false
        try { $trigger = @($key.GetSubKeyNames()) -contains "TriggerInfo" } catch { $trigger = $false }
        [pscustomobject]@{
            name         = $key.PSChildName
            display_name = $display
            status       = if ($status.ContainsKey($key.PSChildName)) { $status[$key.PSChildName] } else { "" }
            start_type   = $start
            account      = if ($props -contains "ObjectName") { [string]$svc.ObjectName } else { "" }
            path         = [string]$svc.ImagePath
            trigger      = [bool]$trigger
        }
    }

    # Zertifikate im Computer-Speicher (seit 1.38.0), auch ohne Administratorrechte lesbar.
    # SHA-256 über die DER-Bytes, wie das Zertifikatsinventar es führt.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $certificates = foreach ($store in $(if ($stateOnly) { @() } else { "My", "WebHosting" })) {
        foreach ($cert in (Get-ChildItem -Path "Cert:\LocalMachine\$store" -ErrorAction SilentlyContinue)) {
            [pscustomobject]@{
                store         = $store
                sha256        = -join ($sha.ComputeHash($cert.RawData) | ForEach-Object { $_.ToString("X2") })
                subject       = [string]$cert.Subject
                issuer        = [string]$cert.Issuer
                not_before    = $cert.NotBefore.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
                not_after     = $cert.NotAfter.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
                serial        = [string]$cert.SerialNumber
                friendly_name = [string]$cert.FriendlyName
                private_key   = [bool]$cert.HasPrivateKey
                dns           = @($cert.DnsNameList | ForEach-Object { [string]$_.Unicode })
                thumbprint    = [string]$cert.Thumbprint
                # Seit 2.17.0 das Zertifikat selbst (DER, nur der öffentliche Teil; der private
                # Schlüssel bleibt im Speicher), damit es sich ins Inventar übernehmen lässt. Nur
                # mit privatem Schlüssel: Das sind die, die ein Dienst ausliefert.
                der           = if ($cert.HasPrivateKey) { [Convert]::ToBase64String($cert.RawData) } else { "" }
            }
        }
    }

    # Seit 2.15.0: geplante Aufgaben, unerwartete Neustarts, IIS und Defender. Gemessen an
    # Windows Server 2025: Ohne Administratorrechte sind Aufgaben anderer Konten
    # unsichtbar, das Systemprotokoll ist gesperrt, und IIS liefert keine Sites statt eines
    # Fehlers. Solche Teile stehen dann in "missing" statt leer in der Meldung; sonst sähe ein
    # Server ohne Aufgaben oder IIS gesund aus.
    $admin = $false
    try {
        $principal = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
        $admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        $admin = $false
    }
    function ConvertTo-UtcText($Value) {
        if ($null -eq $Value) { return "" }
        $moment = [datetime]$Value
        # Die Aufgabenplanung meldet "nie" als 30.12.1899.
        if ($moment.Year -lt 2000) { return "" }
        return $moment.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    }

    # Geplante Aufgaben ohne den Ordner \Microsoft\ (Aufgaben von Windows), über die
    # Aufgabenplanung selbst (COM), samt verborgener Aufgaben.
    $tasks = $null
    if ($admin) {
        try {
            $scheduler = New-Object -ComObject Schedule.Service
            $scheduler.Connect()
            $taskStates = @{ 0 = "Unknown"; 1 = "Disabled"; 2 = "Queued"; 3 = "Ready"; 4 = "Running" }
            $taskFolders = New-Object System.Collections.Generic.Stack[object]
            $taskFolders.Push($scheduler.GetFolder("\"))
            $tasks = @(while ($taskFolders.Count -gt 0) {
                $taskFolder = $taskFolders.Pop()
                if ($taskFolder.Path -eq "\Microsoft" -or $taskFolder.Path -like "\Microsoft\*") { continue }
                foreach ($sub in $taskFolder.GetFolders(0)) { $taskFolders.Push($sub) }
                foreach ($task in $taskFolder.GetTasks(1)) {
                    $account = ""
                    try { $account = [string]$task.Definition.Principal.UserId } catch { $account = "" }
                    [pscustomobject]@{
                        path        = [string]$task.Path
                        enabled     = [bool]$task.Enabled
                        state       = if ($taskStates.ContainsKey([int]$task.State)) { $taskStates[[int]$task.State] } else { "" }
                        last_run    = ConvertTo-UtcText $task.LastRunTime
                        last_result = [string]$task.LastTaskResult
                        next_run    = ConvertTo-UtcText $task.NextRunTime
                        missed      = [string]$task.NumberOfMissedRuns
                        account     = $account
                    }
                }
            })
        } catch {
            $tasks = $null
            $missing += "geplante Aufgaben"
        }
    } else {
        $missing += "geplante Aufgaben"
    }

    # Verlauf der Aufgaben aus dem Protokoll der Aufgabenplanung (seit 3.1.0): je Aufgabe die
    # letzten 20 Läufe der vergangenen 14 Tage mit Ergebnis. Ereignis 201 = Aktion beendet, 101
    # und 203 = Start gescheitert. Ist das Protokoll aus oder nicht lesbar, fehlt "runs".
    # "runs" ist ein Text "Zeit=Ergebnis;Zeit=Ergebnis", jüngster Lauf zuerst: Verschachtelte
    # Objekte gingen bei der Übertragung von einem entfernten Server verloren.
    if ($null -ne $tasks -and $tasks.Count -gt 0) {
        try {
            $taskLogName = "Microsoft-Windows-TaskScheduler/Operational"
            $taskLog = Get-WinEvent -ListLog $taskLogName -ErrorAction Stop
            if ($taskLog.IsEnabled) {
                $taskRuns = @{}
                foreach ($task in $tasks) {
                    $taskRuns[$task.path.ToLowerInvariant()] = New-Object System.Collections.Generic.List[string]
                }
                $filter = @{ LogName = $taskLogName; Id = 201, 101, 203; StartTime = (Get-Date).AddDays(-14) }
                Get-WinEvent -FilterHashtable $filter -MaxEvents 5000 -ErrorAction SilentlyContinue |
                    ForEach-Object {
                        $runName = ""
                        $runCode = ""
                        foreach ($data in ([xml]$_.ToXml()).Event.EventData.Data) {
                            if ($data.Name -eq "TaskName") { $runName = [string]$data.'#text' }
                            elseif ($data.Name -eq "ResultCode") { $runCode = [string]$data.'#text' }
                        }
                        $runKey = $runName.ToLowerInvariant()
                        if ($runCode -ne "" -and $taskRuns.ContainsKey($runKey) -and $taskRuns[$runKey].Count -lt 20) {
                            $runTime = $_.TimeCreated.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
                            $taskRuns[$runKey].Add($runTime + "=" + $runCode)
                        }
                    }
                foreach ($task in $tasks) {
                    $runs = [string]($taskRuns[$task.path.ToLowerInvariant()].ToArray() -join ";")
                    Add-Member -InputObject $task -NotePropertyName runs -NotePropertyValue $runs
                }
            }
        } catch {
            $taskLog = $null
        }
    }

    # Unerwartete Neustarts der letzten 7 Tage: Kernel-Power 41 und EventLog 6008. Der Test mit
    # einem Eintrag trennt "nicht lesbar" von "kein passendes Ereignis".
    $events = $null
    try {
        $null = Get-WinEvent -LogName System -MaxEvents 1 -ErrorAction Stop
        $filter = @{
            LogName      = "System"
            ProviderName = "Microsoft-Windows-Kernel-Power", "EventLog"
            Id           = 41, 6008
            StartTime    = (Get-Date).AddDays(-7)
        }
        $events = @(
            Get-WinEvent -FilterHashtable $filter -MaxEvents 200 -ErrorAction SilentlyContinue |
                ForEach-Object {
                    [pscustomobject]@{
                        time   = $_.TimeCreated.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
                        id     = [string]$_.Id
                        source = [string]$_.ProviderName
                    }
                }
        )
    } catch {
        $events = $null
        $missing += "Systemprotokoll"
    }

    # IIS: Sites und Bindungen mit dem Fingerabdruck (SHA-1) des gebundenen Zertifikats.
    $iis = $null
    if (-not $stateOnly -and (Test-Path -Path "HKLM:\SYSTEM\CurrentControlSet\Services\W3SVC")) {
        try {
            if (-not $admin) { throw "ohne Administratorrechte" }
            Add-Type -Path (Join-Path $env:windir "System32\inetsrv\Microsoft.Web.Administration.dll")
            $manager = New-Object Microsoft.Web.Administration.ServerManager
            try {
                $iis = @(foreach ($site in $manager.Sites) {
                    $siteState = ""
                    try { $siteState = [string]$site.State } catch { $siteState = "" }
                    foreach ($binding in $site.Bindings) {
                        $hash = ""
                        if ($binding.CertificateHash) {
                            $hash = -join ($binding.CertificateHash | ForEach-Object { $_.ToString("X2") })
                        }
                        [pscustomobject]@{
                            site       = [string]$site.Name
                            state      = $siteState
                            protocol   = [string]$binding.Protocol
                            binding    = [string]$binding.BindingInformation
                            host       = [string]$binding.Host
                            thumbprint = $hash
                            store      = [string]$binding.CertificateStoreName
                        }
                    }
                })
            } finally {
                $manager.Dispose()
            }
        } catch {
            $iis = $null
            $missing += "IIS"
        }
    }

    # Bereitgestellte Updates aus dem Client des Configuration Manager (SCCM), seit 3.59.0: was
    # dem Server zugewiesen ist und noch fehlt, wie im Softwarecenter. Ohne Client fehlt
    # "updates"; mit Client, aber nicht lesbar, steht "SCCM-Updates" in "missing".
    $updates = $null
    if (-not $stateOnly -and (Test-Path -Path "HKLM:\SYSTEM\CurrentControlSet\Services\CcmExec")) {
        try {
            if (-not $cim) { throw "ohne CIM-Rechte" }
            $updates = @(Get-CimInstance -Namespace "root\ccm\ClientSDK" -ClassName CCM_SoftwareUpdate -ErrorAction Stop | ForEach-Object {
                [pscustomobject]@{
                    id               = [string]$_.UpdateID
                    article          = [string]$_.ArticleID
                    name             = [string]$_.Name
                    state            = [string]$_.EvaluationState
                    deadline         = ConvertTo-UtcText $_.Deadline
                    available        = ConvertTo-UtcText $_.StartTime
                    restart_deadline = ConvertTo-UtcText $_.RestartDeadline
                    error            = [string]$_.ErrorCode
                    percent          = [string]$_.PercentComplete
                    url              = [string]$_.URL
                }
            })
        } catch {
            $updates = $null
            $missing += "SCCM-Updates"
        }
    }

    # Bewertung des letzten Scans des Clients (seit 3.59.0), für die Patch-Suche: jedes Update,
    # das der Client für diesen Server bewertet hat, mit "Installed" oder "Missing", auch ohne
    # Bereitstellung. Ohne Client fehlt "patches"; nicht lesbar steht "SCCM-Bewertung" in "missing".
    $patches = $null
    if (-not $stateOnly -and (Test-Path -Path "HKLM:\SYSTEM\CurrentControlSet\Services\CcmExec")) {
        try {
            if (-not $cim) { throw "ohne CIM-Rechte" }
            $patches = @(Get-CimInstance -Namespace "root\ccm\SoftwareUpdates\UpdatesStore" -ClassName CCM_UpdateStatus -ErrorAction Stop | ForEach-Object {
                [pscustomobject]@{
                    id      = [string]$_.UniqueId
                    article = [string]$_.Article
                    title   = [string]$_.Title
                    status  = [string]$_.Status
                    scanned = ConvertTo-UtcText $_.ScanTime
                }
            })
        } catch {
            $patches = $null
            $missing += "SCCM-Bewertung"
        }
    }

    # Defender: über CIM (Get-MpComputerStatus), ohne CIM-Rechte aus der Registry, die auch
    # ein Konto ohne Administratorrechte lesen darf.
    $defender = $null
    if ($stateOnly) {
        $defender = $null
    } elseif (Test-Path -Path "HKLM:\SYSTEM\CurrentControlSet\Services\WinDefend") {
        $mp = $null
        if ($cim) {
            try { $mp = Get-MpComputerStatus -ErrorAction Stop } catch { $mp = $null }
        }
        if ($mp) {
            $defender = [pscustomobject]@{
                state             = "present"
                mode              = [string]$mp.AMRunningMode
                realtime          = [bool]$mp.RealTimeProtectionEnabled
                signature_updated = ConvertTo-UtcText $mp.AntivirusSignatureLastUpdated
                source            = "cim"
            }
        } else {
            try {
                $base = "HKLM:\SOFTWARE\Microsoft\Windows Defender"
                $signatures = Get-ItemProperty -Path "$base\Signature Updates" -ErrorAction Stop
                $signature = ""
                if ($signatures.PSObject.Properties.Name -contains "SignaturesLastUpdated") {
                    $ticks = [BitConverter]::ToInt64([byte[]]$signatures.SignaturesLastUpdated, 0)
                    $signature = ConvertTo-UtcText ([DateTime]::FromFileTimeUtc($ticks))
                }
                $off = $false
                foreach ($path in "$base\Real-Time Protection", "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection") {
                    $values = Get-ItemProperty -Path $path -ErrorAction SilentlyContinue
                    if ($values -and $values.PSObject.Properties.Name -contains "DisableRealtimeMonitoring" -and [int]$values.DisableRealtimeMonitoring -eq 1) {
                        $off = $true
                    }
                }
                $mode = ""
                $root = Get-ItemProperty -Path $base -ErrorAction SilentlyContinue
                if ($root -and $root.PSObject.Properties.Name -contains "PassiveMode" -and [int]$root.PassiveMode -eq 1) {
                    $mode = "Passive Mode"
                }
                $defender = [pscustomobject]@{
                    state             = "present"
                    mode              = $mode
                    realtime          = (-not $off)
                    signature_updated = $signature
                    source            = "registry"
                }
            } catch {
                $defender = $null
                $missing += "Defender"
            }
        }
    } else {
        $defender = [pscustomobject]@{ state = "absent" }
    }

    # Laufzeiten (seit 3.72.0): PHP, Java, .NET und .NET Framework, nur im langen Lauf. Gelesen
    # werden Registry, IIS-Konfiguration, die Versionsangabe der Dateien, die Datei "release"
    # einer Java-Installation und Ordnernamen. Keine der Laufzeiten wird gestartet, auch nicht
    # für ihre Versionsangabe: Ein fremdes Programm auszuführen ist nicht Sache der Abfrage.
    # Ohne Administratorrechte fehlen die IIS-Konfiguration und die Pfade fremder Prozesse
    # (gemessen an Windows 11: Von 108 Prozessen der Sitzung 0 war kein Pfad lesbar);
    # beides steht dann in "missing". Die Objekte bleiben flach und alle Werte Text.
    $runtimes = $null
    if (-not $stateOnly) {
        # Programmdateien, die auf eine Laufzeit zeigen, mit dem, wodurch sie genutzt werden.
        $runtimeFiles = @{}
        function Add-RuntimeFile([string] $File, [string] $Use, [string] $By) {
            $clean = $File.Trim().Trim('"')
            if (-not $clean) { return }
            $leaf = ""
            try {
                $clean = [Environment]::ExpandEnvironmentVariables($clean)
                $leaf = [System.IO.Path]::GetFileName($clean).ToLowerInvariant()
            } catch {
                return
            }
            if (@("php-cgi.exe", "php.exe", "java.exe", "javaw.exe") -notcontains $leaf) { return }
            $id = $clean.ToLowerInvariant()
            if (-not $runtimeFiles.ContainsKey($id)) { $runtimeFiles[$id] = @{ file = $clean; uses = @(); by = @() } }
            $known = $runtimeFiles[$id]
            if ($Use -and $known.uses -notcontains $Use) { $known.uses += $Use }
            if ($By -and $known.by -notcontains $By) { $known.by += $By }
        }
        function Get-RuntimeUse([string[]] $Files) {
            $uses = @()
            $by = @()
            foreach ($file in $Files) {
                $known = $runtimeFiles[$file.ToLowerInvariant()]
                if (-not $known) { continue }
                foreach ($use in $known.uses) { if ($uses -notcontains $use) { $uses += $use } }
                foreach ($name in $known.by) { if ($by -notcontains $name) { $by += $name } }
            }
            [pscustomobject]@{ uses = ($uses -join ","); by = ($by -join ", ") }
        }
        # Liegt der Ordner unter dem Ziel eines Installers, gilt "msi", sonst "zip" (ZIP oder
        # Kopie). Ziele wie C:\ oder C:\Program Files zählen nicht: Sie träfen alles.
        function Get-RuntimeOrigin([string] $Dir) {
            $low = $Dir.TrimEnd("\").ToLowerInvariant() + "\"
            foreach ($root in $installDirs) {
                if ($root.Split("\").Count -ge 3 -and $low.StartsWith($root.ToLowerInvariant() + "\")) { return "msi" }
            }
            "zip"
        }
        function Get-FileVersionText([string] $File) {
            $version = ""
            $company = ""
            try {
                $info = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($File)
                $version = "$($info.ProductVersion)".Trim()
                if ($version -notmatch "^\d+\.\d+") { $version = "$($info.FileVersion)".Trim() }
                if ($version -notmatch "^\d+\.\d+") { $version = "" }
                $company = "$($info.CompanyName)".Trim()
            } catch {
                $version = ""
            }
            [pscustomobject]@{ version = $version; company = $company }
        }

        # IIS: FastCGI-Anwendungen (system.webServer/fastCgi) und je Site die Handler, die auf
        # eine davon zeigen (system.webServer/handlers, scriptProcessor "Pfad|Argumente").
        if (Test-Path -Path "HKLM:\SYSTEM\CurrentControlSet\Services\W3SVC") {
            try {
                if (-not $admin) { throw "ohne Administratorrechte" }
                Add-Type -Path (Join-Path $env:windir "System32\inetsrv\Microsoft.Web.Administration.dll")
                $manager = New-Object Microsoft.Web.Administration.ServerManager
                try {
                    $hostConfig = $manager.GetApplicationHostConfiguration()
                    foreach ($application in $hostConfig.GetSection("system.webServer/fastCgi").GetCollection()) {
                        Add-RuntimeFile ([string]$application["fullPath"]) "iis" ""
                    }
                    foreach ($site in $manager.Sites) {
                        try {
                            $siteConfig = $manager.GetWebConfiguration([string]$site.Name)
                            foreach ($handler in $siteConfig.GetSection("system.webServer/handlers").GetCollection()) {
                                $processor = [string]$handler["scriptProcessor"]
                                if ($processor) { Add-RuntimeFile ($processor.Split("|")[0]) "iis" ([string]$site.Name) }
                            }
                        } catch {
                            # Eine Site mit unlesbarer web.config: Ihre Handler bleiben aus.
                            $processor = ""
                        }
                    }
                } finally {
                    $manager.Dispose()
                }
            } catch {
                $missing += "Laufzeiten: IIS-Konfiguration"
            }
        }
        # Dienste, deren Programm selbst eine Laufzeit ist (ohne abgeschaltete).
        foreach ($svc in @($services)) {
            $image = [string]$svc.path
            $program = ""
            if ($image -match '^\s*"([^"]+)"') { $program = $Matches[1] } elseif ($image -match '^\s*(.+?\.exe)(\s|$)') { $program = $Matches[1] }
            if ($program -and $svc.start_type -ne "Disabled") { Add-RuntimeFile $program "service" ([string]$svc.name) }
        }
        # Laufende Prozesse: Den Pfad eines fremden Prozesses gibt Windows nur Administratoren.
        if ($admin) {
            foreach ($process in @(Get-Process -Name "java", "javaw", "php-cgi", "php" -ErrorAction SilentlyContinue)) {
                $file = ""
                try { $file = [string]$process.Path } catch { $file = "" }
                if ($file) { Add-RuntimeFile $file "process" "" }
            }
        } else {
            $missing += "Laufzeiten: Prozesse"
        }

        # Wo sonst gesucht wird: übliche Ordner, der Suchpfad des Systems, JAVA_HOME, die Ziele
        # der Installer und die Schlüssel, die Java-Installer in der Registry hinterlassen.
        $programDirs = @(@($env:ProgramFiles, ${env:ProgramFiles(x86)}) | Where-Object { $_ })
        $pathDirs = @()
        try {
            $pathDirs = @("$([Environment]::GetEnvironmentVariable('Path', 'Machine'))".Split(";") | ForEach-Object { $_.Trim().Trim('"').TrimEnd("\") } | Where-Object { $_ })
        } catch {
            $pathDirs = @()
        }
        $phpDirs = @()
        $javaDirs = @()
        foreach ($known in $runtimeFiles.Values) {
            $folder = ""
            try { $folder = [System.IO.Path]::GetDirectoryName($known.file) } catch { $folder = "" }
            if (-not $folder) { continue }
            if ($known.file -match "(?i)php[^\\]*\.exe$") { $phpDirs += $folder } else { $javaDirs += (Split-Path -Path $folder -Parent) }
        }
        $phpRoots = @((Join-Path $env:SystemDrive "PHP")) + @($programDirs | ForEach-Object { Join-Path $_ "PHP" })
        foreach ($root in $phpRoots) {
            $phpDirs += $root
            $phpDirs += @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        }
        $phpDirs += $pathDirs
        foreach ($root in $programDirs) {
            foreach ($vendorDir in "Java", "Eclipse Adoptium", "Microsoft", "Zulu", "Amazon Corretto", "OpenJDK", "RedHat") {
                $javaDirs += @(Get-ChildItem -LiteralPath (Join-Path $root $vendorDir) -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
            }
        }
        foreach ($folder in $pathDirs) { if ($folder -match "(?i)\\bin$") { $javaDirs += (Split-Path -Path $folder -Parent) } }
        try { $javaDirs += "$([Environment]::GetEnvironmentVariable('JAVA_HOME', 'Machine'))".Trim().TrimEnd("\") } catch { $javaDirs += "" }
        $javaDirs += $installDirs
        $javaKeys = @(
            "HKLM:\SOFTWARE\JavaSoft\*\*",
            "HKLM:\SOFTWARE\WOW6432Node\JavaSoft\*\*",
            "HKLM:\SOFTWARE\Eclipse Adoptium\*\*\*\MSI",
            "HKLM:\SOFTWARE\Microsoft\JDK\*\*\MSI"
        )
        foreach ($entry in @(Get-ItemProperty -Path $javaKeys -ErrorAction SilentlyContinue)) {
            foreach ($value in "JavaHome", "Path") {
                if ($entry.PSObject.Properties.Name -contains $value -and "$($entry.$value)".Trim()) {
                    $javaHome = "$($entry.$value)".Trim().TrimEnd("\")
                    $javaDirs += $javaHome
                    $installDirs += $javaHome
                }
            }
        }

        $found = New-Object System.Collections.ArrayList
        $done = @{}
        foreach ($folder in $phpDirs) {
            $id = "$folder".TrimEnd("\").ToLowerInvariant()
            if (-not $id -or $done.ContainsKey("php|$id")) { continue }
            $done["php|$id"] = $true
            $files = @("php-cgi.exe", "php.exe" | ForEach-Object { Join-Path $folder $_ } | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
            if ($files.Count -eq 0) { continue }
            $read = Get-FileVersionText $files[0]
            if (-not $read.version) { continue }
            # Thread-Safety steht nicht in der Versionsangabe, nur im Namen der Bibliothek daneben.
            $build = ""
            $libraries = @(Get-ChildItem -LiteralPath $folder -Filter "php*.dll" -ErrorAction SilentlyContinue | ForEach-Object { $_.Name.ToLowerInvariant() })
            if (@($libraries | Where-Object { $_ -match "^php\d+ts\.dll$" }).Count -gt 0) { $build = "TS" } elseif (@($libraries | Where-Object { $_ -match "^php\d+\.dll$" }).Count -gt 0) { $build = "NTS" }
            $use = Get-RuntimeUse $files
            [void]$found.Add([pscustomobject]@{
                product = "php"
                version = $read.version
                release = ""
                vendor  = (@($read.company, $build) | Where-Object { $_ }) -join ", "
                path    = "$folder".TrimEnd("\")
                origin  = Get-RuntimeOrigin $folder
                source  = if ($use.uses -match "iis") { "iis-fastcgi" } else { "fileversion" }
                in_use  = $use.uses
                used_by = $use.by
            })
        }
        foreach ($folder in $javaDirs) {
            $id = "$folder".TrimEnd("\").ToLowerInvariant()
            if (-not $id -or $done.ContainsKey("java|$id")) { continue }
            $done["java|$id"] = $true
            $program = Join-Path $folder "bin\java.exe"
            if (-not (Test-Path -LiteralPath $program -PathType Leaf)) { continue }
            # Die Datei "release" nennt Version und Hersteller; ohne sie die Versionsangabe.
            $release = @{}
            try {
                foreach ($line in [System.IO.File]::ReadAllLines((Join-Path $folder "release"))) {
                    if ($line -match '^\s*([A-Z_]+)\s*=\s*"?([^"]*)"?\s*$') { $release[$Matches[1]] = $Matches[2].Trim() }
                }
            } catch {
                $release = @{}
            }
            $version = if ($release["JAVA_VERSION"]) { $release["JAVA_VERSION"] } else { "$($release['JAVA_RUNTIME_VERSION'])" }
            $vendor = "$($release['IMPLEMENTOR'])"
            $source = "release-file"
            if (-not $version) {
                $read = Get-FileVersionText $program
                $version = $read.version
                if (-not $vendor) { $vendor = $read.company }
                $source = "fileversion"
            }
            if (-not $version) { continue }
            $use = Get-RuntimeUse @($program, (Join-Path $folder "bin\javaw.exe"))
            [void]$found.Add([pscustomobject]@{
                product = "java"
                version = $version
                release = ""
                vendor  = $vendor
                path    = "$folder".TrimEnd("\")
                origin  = Get-RuntimeOrigin $folder
                source  = $source
                in_use  = $use.uses
                used_by = $use.by
            })
        }
        # .NET: je Version ein Ordner; der Name des Ordners ist die Version.
        foreach ($root in $programDirs) {
            $shared = Join-Path $root "dotnet\shared\Microsoft.NETCore.App"
            foreach ($folder in @(Get-ChildItem -LiteralPath $shared -Directory -ErrorAction SilentlyContinue)) {
                if ($folder.Name -notmatch "^\d+\.\d+") { continue }
                [void]$found.Add([pscustomobject]@{
                    product = "dotnet"
                    version = [string]$folder.Name
                    release = ""
                    vendor  = "Microsoft"
                    path    = $shared
                    origin  = "unknown"
                    source  = "dotnet-folder"
                    in_use  = ""
                    used_by = ""
                })
            }
        }
        # .NET Framework ab 4.5: Die Zahl "Release" bestimmt die Version, nicht der Versionstext.
        $ndp = Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full" -ErrorAction SilentlyContinue
        if ($ndp -and $ndp.PSObject.Properties.Name -contains "Release") {
            [void]$found.Add([pscustomobject]@{
                product = "dotnet-framework"
                version = if ($ndp.PSObject.Properties.Name -contains "Version") { [string]$ndp.Version } else { "" }
                release = [string]$ndp.Release
                vendor  = "Microsoft"
                path    = ""
                origin  = "os"
                source  = "registry"
                in_use  = ""
                used_by = ""
            })
        }
        $runtimes = @($found | Select-Object -First 500)
    }

    # Auslastung (seit 3.60.0), auch im kurzen Lauf: Zähler der Leerlaufzeit aller Prozessoren
    # seit dem Start und der Zeitstempel dazu, beide in 100 ns. Das Portal rechnet aus zwei
    # Läufen den Mittelwert dazwischen (1 - Leerlauf/Zeit); eine Stichprobe läse vor allem die
    # Last dieser Abfrage. Erst der Leistungsindikator, sonst dieselben Zahlen über WMI; ist
    # beides nicht lesbar, steht es in "missing".
    $cpuIdle = ""
    $cpuStamp = ""
    try {
        $counter = New-Object System.Diagnostics.PerformanceCounter("Processor", "% Processor Time", "_Total")
        try {
            $sample = $counter.NextSample()
            $cpuIdle = [string]$sample.RawValue
            $cpuStamp = [string]$sample.TimeStamp100nSec
        } finally {
            $counter.Dispose()
        }
    } catch {
        $cpuIdle = ""
    }
    if (-not $cpuIdle -and $cim) {
        try {
            $raw = Get-CimInstance -ClassName Win32_PerfRawData_PerfOS_Processor -Filter "Name='_Total'" -ErrorAction Stop
            $cpuIdle = [string]$raw.PercentProcessorTime
            $cpuStamp = [string]$raw.Timestamp_Sys100NS
        } catch {
            $cpuIdle = ""
        }
    }
    if (-not $cpuIdle) {
        $cpuStamp = ""
        $missing += "CPU-Auslastung"
    }
    $memoryAvailable = ""
    try {
        $memoryAvailable = [string](New-Object Microsoft.VisualBasic.Devices.ComputerInfo).AvailablePhysicalMemory
    } catch {
        $memoryAvailable = ""
    }

    $fqdn = if ($domain) { ("{0}.{1}" -f $env:COMPUTERNAME, $domain).ToLowerInvariant() } else { $env:COMPUTERNAME }
    [pscustomobject]@{
        name     = $fqdn
        fqdn     = $fqdn
        os       = [pscustomobject]@{
            family      = "windows"
            name        = $osName
            version     = $osVersion
            build       = $osBuild
            last_boot   = $lastBoot
            last_update = if ($lastUpdate) { $lastUpdate.ToString("yyyy-MM-dd") } else { "" }
            display_version = if ($current) { [string]$current.DisplayVersion } else { "" }
            revision    = if ($current) { [string]$current.UBR } else { "" }
            reboot_pending = [bool]$rebootPending
        }
        hardware = [pscustomobject]@{
            cpu     = if ($cpuKey) { ([string]$cpuKey.ProcessorNameString).Trim() } else { "" }
            cores   = $cores
            logical = [string][Environment]::ProcessorCount
            memory  = $memory
        }
        load     = [pscustomobject]@{
            cpu_idle         = $cpuIdle
            cpu_total        = $cpuStamp
            memory_total     = $memory
            memory_available = $memoryAvailable
        }
        disks     = @($disks)
        folders   = @($folders)
        services  = @($services | Sort-Object name)
        certificates = @($certificates)
        addresses = @($addresses)
        software  = @($software | Sort-Object name, version)
        tasks     = $tasks
        events    = $events
        iis       = $iis
        updates   = $updates
        patches   = $patches
        hotfixes  = $hotfixes
        defender  = $defender
        runtimes  = $runtimes
        missing   = @($missing)
    }
}

# Der Rechner, der meldet (Zulieferer): in jeder Meldung und im Heartbeat-Lauf (seit 3.10.0).
$senderName = $Collector
if (-not $senderName) {
    try { $senderName = [System.Net.Dns]::GetHostEntry("").HostName } catch { $senderName = $env:COMPUTERNAME }
}
$senderName = $senderName.Trim().ToLowerInvariant()

# --- Heartbeat-Lauf (seit Portal 3.10.0) ------------------------------------------------------
# Holt die Prüfaufträge der Server auf "extern" vom Portal, prüft Erreichbarkeit (Port, HTTP,
# Ping) von diesem Rechner aus und meldet die Ergebnisse. Als geplante Aufgabe jede Minute.
# Ergebnis 0 = gemeldet, 3 = das Portal war nicht erreichbar (Rückfall: Datei
# heartbeat-fehler.txt im Ausgabeordner und ein Eintrag im Anwendungsprotokoll, wenn möglich).
if ($Heartbeat) {
    # Seit 3.34.0: Mit -ChecksFile kommen die Aufträge aus einer Datei und die Ergebnisse gehen
    # in eine Datei; der Rechner braucht dann weder das Portal noch das Token.
    $offline = [bool]$ChecksFile
    if ($offline) {
        if (-not $ResultFile) { throw "-ChecksFile braucht -ResultFile" }
        if ($PortalUrl -or $TokenFile) { throw "-ChecksFile und -PortalUrl schließen sich aus" }
    } else {
        if ($ResultFile) { throw "-ResultFile braucht -ChecksFile" }
        if (-not $PortalUrl -or -not $TokenFile) { throw "-Heartbeat braucht -PortalUrl und -TokenFile (oder -ChecksFile und -ResultFile)" }
        if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) { throw "Token-Datei nicht gefunden: $TokenFile" }
        if ($PortalUrl -notmatch "^https://") { throw "PortalUrl muss mit https:// beginnen: $PortalUrl" }
        $token = (Get-Content -LiteralPath $TokenFile -Raw).Trim()
        if (-not $token -or $token -match "\s") { throw "Die Token-Datei darf nur das Token enthalten: $TokenFile" }
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $base = $PortalUrl.TrimEnd("/")
        $headers = @{ Authorization = "Bearer $token" }
    }

    function Write-HeartbeatFallback([string] $Reason) {
        # Nie die Meldung der Ausnahme: Das Token steht in der Anfrage.
        New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
        $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:sszzz"), $Reason
        Set-Content -LiteralPath (Join-Path $OutputDirectory "heartbeat-fehler.txt") -Value $line -Encoding UTF8
        try {
            & eventcreate.exe /T ERROR /ID 900 /L APPLICATION /SO InfraportalHeartbeat /D "Heartbeat-Lauf: Portal $Reason" 2>$null | Out-Null
        } catch { }
    }

    function Get-FailureText($ErrorRecord) {
        $text = "nicht erreichbar ({0})" -f $ErrorRecord.Exception.GetType().Name
        $response = $null
        if ($ErrorRecord.Exception.PSObject.Properties["Response"]) { $response = $ErrorRecord.Exception.Response }
        if ($response -and $response.StatusCode) { $text = "HTTP {0}{1}" -f [int]$response.StatusCode, (Get-ProblemCode $ErrorRecord) }
        return $text
    }

    if ($offline) {
        if (-not (Test-Path -LiteralPath $ChecksFile -PathType Leaf)) {
            "Auftragsdatei nicht gefunden: $ChecksFile"
            exit 4
        }
        $age = (Get-Date) - (Get-Item -LiteralPath $ChecksFile).LastWriteTime
        if ($age.TotalHours -gt $ChecksMaxAgeHours) {
            "Auftragsdatei ist {0:N0} Stunden alt (erlaubt: {1}): Es kommen keine neuen Aufträge an" -f $age.TotalHours, $ChecksMaxAgeHours
            exit 4
        }
        try {
            $jobs = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $ChecksFile).ProviderPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
            if (-not $jobs.PSObject.Properties["servers"]) { throw "servers fehlt" }
        } catch {
            "Auftragsdatei nicht lesbar: $ChecksFile"
            exit 4
        }
    } else {
        try {
            $jobs = Invoke-RestMethod -Uri ("{0}/api/v1/systems/checks?collector={1}" -f $base, [uri]::EscapeDataString($senderName)) `
                -Headers $headers -TimeoutSec 30
        } catch {
            $reason = "Prüfaufträge: " + (Get-FailureText $_)
            Write-HeartbeatFallback $reason
            "Prüfaufträge nicht geholt: $reason"
            exit 3
        }
    }

    $todo = New-Object System.Collections.Generic.List[object]
    foreach ($entry in @($jobs.servers)) {
        foreach ($job in @($entry.jobs)) {
            $todo.Add([pscustomobject]@{ Server = $entry.server; Job = $job })
        }
    }
    $heartbeatResults = New-Object System.Collections.Generic.List[object]
    # Erwarteter Statuscode? Codes wie "200,401" oder "2xx,301"; leer heißt 2xx (seit Portal 3.64.0).
    function Test-HttpStatus([int] $Status, [string] $Codes) {
        $wanted = @(([string]$Codes).Split(',') | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
        if ($wanted.Count -eq 0) { $wanted = @('2xx') }
        foreach ($code in $wanted) {
            if ($code -match '^[1-5]xx$') { if ([Math]::Floor($Status / 100) -eq [int]$code.Substring(0, 1)) { return $true } }
            elseif ($code -match '^[0-9]{3}$' -and [int]$code -eq $Status) { return $true }
        }
        return $false
    }

    # Zertifikat nicht prüfen (seit Portal 3.64.0). Ein Skriptblock als Rückruf scheitert unter
    # PowerShell 7 (läuft dort auf einem anderen Thread ohne Runspace); ein kleiner C#-Typ
    # funktioniert unter 5.1 und 7. Übersetzt wird nur, wenn eine Prüfung das braucht.
    function Get-TlsSkipCallback {
        if (-not ('PortalTlsSkip' -as [type])) {
            Add-Type -TypeDefinition @'
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class PortalTlsSkip {
    public static bool Accept(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors) { return true; }
    public static RemoteCertificateValidationCallback Callback { get { return Accept; } }
}
'@
        }
        return [PortalTlsSkip]::Callback
    }

    function Add-HeartbeatResult($Item, [bool] $Success, [double] $Seconds) {
        $heartbeatResults.Add([ordered]@{
            server           = $Item.Server
            check            = $Item.Job.check
            probe            = $Item.Job.probe
            success          = $Success
            duration_seconds = [math]::Round($Seconds, 3)
        })
    }

    # Port und Ping in Blöcken von -ThrottleLimit gleichzeitig, je Prüfung höchstens 5 Sekunden.
    $network = @($todo | Where-Object { $_.Job.kind -in "tcp", "icmp" })
    for ($offset = 0; $offset -lt $network.Count; $offset += $ThrottleLimit) {
        $block = @($network | Select-Object -Skip $offset -First $ThrottleLimit)
        $running = New-Object System.Collections.Generic.List[object]
        $watch = [Diagnostics.Stopwatch]::StartNew()
        foreach ($item in $block) {
            $entry = @{ Item = $item; Task = $null; Client = $null; Done = $false; Seconds = 5.0 }
            try {
                if ($item.Job.kind -eq "tcp") {
                    $index = ([string]$item.Job.target).LastIndexOf(":")
                    $targetHost = ([string]$item.Job.target).Substring(0, $index).Trim([char[]]"[]")
                    $targetPort = [int]([string]$item.Job.target).Substring($index + 1)
                    $entry.Client = New-Object System.Net.Sockets.TcpClient
                    $entry.Task = $entry.Client.ConnectAsync($targetHost, $targetPort)
                } else {
                    $entry.Client = New-Object System.Net.NetworkInformation.Ping
                    $entry.Task = $entry.Client.SendPingAsync($item.Job.target, 4000)
                }
            } catch {
                $entry.Done = $true
                $entry.Seconds = $watch.Elapsed.TotalSeconds
            }
            $running.Add($entry)
        }
        while ($watch.Elapsed.TotalSeconds -lt 5 -and @($running | Where-Object { -not $_.Done }).Count -gt 0) {
            foreach ($entry in $running) {
                if (-not $entry.Done -and $entry.Task.IsCompleted) {
                    $entry.Done = $true
                    $entry.Seconds = $watch.Elapsed.TotalSeconds
                }
            }
            Start-Sleep -Milliseconds 20
        }
        foreach ($entry in $running) {
            $ok = $false
            if ($entry.Task -and $entry.Task.Status -eq [Threading.Tasks.TaskStatus]::RanToCompletion) {
                if ($entry.Item.Job.kind -eq "tcp") { $ok = [bool]$entry.Client.Connected }
                else { $ok = $entry.Task.Result.Status -eq [System.Net.NetworkInformation.IPStatus]::Success }
            }
            Add-HeartbeatResult $entry.Item $ok $entry.Seconds
            try { $entry.Client.Dispose() } catch { }
        }
    }

    # HTTP(S) nacheinander, höchstens 10 s: erwarteter Status (Vorgabe 2xx), auf Wunsch ein Text,
    # der vorkommen, und einer, der fehlen muss. Seit Portal 3.64.0 auch ohne Weiterleitung und
    # ohne Prüfung des Zertifikats; ein älteres Portal schickt die Felder nicht, dann gilt das
    # Verhalten von vorher. HttpWebRequest statt Invoke-WebRequest: liefert auch bei 3xx/4xx/5xx
    # Status und Antworttext, unter Windows PowerShell 5.1 wie unter 7.
    foreach ($item in @($todo | Where-Object { $_.Job.kind -eq "http" })) {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $ok = $false
        $response = $null
        try {
            $request = [System.Net.HttpWebRequest]::Create([string]$item.Job.target)
            $request.Method = "GET"
            $request.Timeout = 10000
            $request.ReadWriteTimeout = 10000
            $request.AllowAutoRedirect = ($item.Job.follow_redirects -ne $false)
            $request.MaximumAutomaticRedirections = 5
            if ($item.Job.verify_tls -eq $false) { $request.ServerCertificateValidationCallback = Get-TlsSkipCallback }
            try { $response = $request.GetResponse() }
            catch [System.Net.WebException] {
                $response = $_.Exception.Response
                if ($null -eq $response) { throw }
            }
            $reader = New-Object System.IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
            $buffer = New-Object char[] 1048576
            $read = $reader.ReadBlock($buffer, 0, $buffer.Length)
            $content = [string]::new($buffer, 0, $read)
            $ok = Test-HttpStatus ([int]$response.StatusCode) ([string]$item.Job.status_codes)
            if ($ok -and $item.Job.keyword) { $ok = $content.Contains([string]$item.Job.keyword) }
            if ($ok -and $item.Job.absent) { $ok = -not $content.Contains([string]$item.Job.absent) }
        } catch { $ok = $false }
        finally { if ($response) { $response.Close() } }
        Add-HeartbeatResult $item $ok $watch.Elapsed.TotalSeconds
    }

    # ToArray statt @(...): Windows PowerShell 5.1 scheitert an @() um eine generische Liste
    # ("Die Argumenttypen stimmen nicht überein").
    $payload = [ordered]@{ collector = $senderName; results = $heartbeatResults.ToArray() }
    $body = [Text.Encoding]::UTF8.GetBytes(($payload | ConvertTo-Json -Depth 4 -Compress))
    $failedCount = @($heartbeatResults | Where-Object { -not $_.success }).Count
    "Zulieferer: $senderName"
    "Geprüft: {0}, davon nicht erreichbar: {1}" -f $heartbeatResults.Count, $failedCount
    if ($offline) {
        # Erst vollständig schreiben, dann umbenennen: Wer liest, sieht nie eine halbe Datei.
        $resultDirectory = Split-Path -Parent $ResultFile
        if ($resultDirectory) { New-Item -ItemType Directory -Path $resultDirectory -Force | Out-Null }
        $resultTarget = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ResultFile)
        [IO.File]::WriteAllBytes("$resultTarget.neu", $body)
        Move-Item -LiteralPath "$resultTarget.neu" -Destination $resultTarget -Force
        "Ergebnisse geschrieben: $ResultFile"
        exit 0
    }
    try {
        $answer = Invoke-RestMethod -Uri "$base/api/v1/systems/heartbeat" -Method Post -Body $body `
            -ContentType "application/json; charset=utf-8" -Headers $headers -TimeoutSec 30
    } catch {
        $reason = "Ergebnisse: " + (Get-FailureText $_)
        Write-HeartbeatFallback $reason
        "Ergebnisse nicht gemeldet: $reason"
        exit 3
    } finally {
        $token = $null
        $headers = $null
    }
    $marker = Join-Path $OutputDirectory "heartbeat-fehler.txt"
    if (Test-Path -LiteralPath $marker) { Remove-Item -LiteralPath $marker -Force }
    "Gemeldet: {0}, unbekannte Server: {1}" -f $answer.stored, $answer.unknown
    exit 0
}

if (-not $ServerFile) { throw "-ServerFile fehlt" }
if (-not (Test-Path -LiteralPath $ServerFile -PathType Leaf)) {
    throw "Serverliste nicht gefunden: $ServerFile"
}
if ($PortalUrl -and -not $TokenFile) { throw "-PortalUrl braucht -TokenFile" }
if ($TokenFile -and -not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) {
    throw "Token-Datei nicht gefunden: $TokenFile"
}
$servers = @(
    Get-Content -LiteralPath $ServerFile |
        ForEach-Object { $_.Trim() } |
        Where-Object { $_ -and -not $_.StartsWith("#") } |
        Sort-Object -Unique
)
if ($servers.Count -eq 0) { throw "Die Serverliste enthält keinen Server: $ServerFile" }

# Der kurze Lauf (-State) schreibt in einen eigenen Ordner und lässt die Tabellen der vollen
# Abfrage stehen.
$jsonDirectory = Join-Path $OutputDirectory $(if ($State) { "zustand" } else { "json" })
New-Item -ItemType Directory -Path $jsonDirectory -Force | Out-Null

$results = New-Object System.Collections.Generic.List[object]
$failures = New-Object System.Collections.Generic.List[object]

# Die Ordner gehen als Argumente an den Block (lokal wie über Remoting). Ein Aufruf über
# powershell.exe -File (Aufgabenplanung) übergibt "A,B" als einen Text: deshalb hier am Komma
# trennen. Ein Komma im Ordnernamen geht damit nicht, wie in der Einstellung des Portals.
$folderArguments = @($FolderPath | ForEach-Object { "$_" -split "," } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
# Vorweg die Zeit für alle Ordner zusammen (seit 2.12.0).
if ($folderArguments.Count -gt 0) { $folderArguments = @([string]$FolderSeconds) + $folderArguments }
# Kurzer Lauf: Der Block bekommt nur "state"; Ordner werden dabei nicht gemessen.
if ($State) { $folderArguments = @("state") }
$localNames = @("localhost", ".")
foreach ($server in ($servers | Where-Object { $localNames -contains $_ })) {
    try {
        $results.Add([pscustomobject]@{ Server = $server; Data = (& $collect @folderArguments) })
    } catch {
        $failures.Add([pscustomobject]@{ Server = $server; Grund = $_.Exception.Message })
    }
}

$remote = @($servers | Where-Object { $localNames -notcontains $_ })
if ($remote.Count -gt 0) {
    $arguments = @{
        ComputerName  = $remote
        ScriptBlock   = $collect
        ThrottleLimit = $ThrottleLimit
        ErrorAction   = "SilentlyContinue"
        ErrorVariable = "remoteErrors"
    }
    if ($Credential) { $arguments.Credential = $Credential }
    if ($UseSsl) { $arguments.UseSSL = $true }
    if ($folderArguments.Count -gt 0) { $arguments.ArgumentList = $folderArguments }
    $remoteErrors = @()
    $answers = @(Invoke-Command @arguments)
    foreach ($answer in $answers) {
        $results.Add([pscustomobject]@{ Server = $answer.PSComputerName; Data = $answer })
    }
    $answered = @($answers | ForEach-Object { $_.PSComputerName })
    foreach ($failure in $remoteErrors) {
        $target = if ($failure.TargetObject) { [string]$failure.TargetObject } else { "" }
        $reason = ($failure.Exception.Message -split "`r?`n")[0]
        if ($reason.Length -gt 240) { $reason = $reason.Substring(0, 240) + " ..." }
        $failures.Add([pscustomobject]@{ Server = $target; Grund = $reason })
    }
    foreach ($server in $remote) {
        $known = ($answered -contains $server) -or (@($failures | Where-Object { $_.Server -eq $server }).Count -gt 0)
        if (-not $known) {
            $failures.Add([pscustomobject]@{ Server = $server; Grund = "keine Antwort" })
        }
    }
}

$systemRows = New-Object System.Collections.Generic.List[object]
$softwareRows = New-Object System.Collections.Generic.List[object]
foreach ($result in $results) {
    $data = $result.Data
    $record = [ordered]@{
        collector = $senderName
        name     = $data.name
        fqdn     = $data.fqdn
        os       = [ordered]@{
            family      = $data.os.family
            name        = $data.os.name
            version     = $data.os.version
            build       = $data.os.build
            last_boot   = $data.os.last_boot
            last_update = $data.os.last_update
            display_version = $data.os.display_version
            revision    = $data.os.revision
            reboot_pending = $data.os.reboot_pending
        }
        hardware = [ordered]@{
            cpu = $data.hardware.cpu; cores = $data.hardware.cores
            logical = $data.hardware.logical; memory = $data.hardware.memory
        }
        addresses = @($data.addresses | ForEach-Object { [ordered]@{ ip = $_.ip; prefix = $_.prefix; network = $_.network } })
        software = @($data.software | ForEach-Object {
                [ordered]@{ name = $_.name; version = $_.version; publisher = $_.publisher; installed = $_.installed; key = $_.key; upgrade_code = $_.upgrade_code }
            })
        disks = @($data.disks | ForEach-Object {
                [ordered]@{ name = $_.name; label = $_.label; filesystem = $_.filesystem; size = $_.size; free = $_.free }
            })
        folders = @($data.folders | ForEach-Object {
                [ordered]@{ path = $_.path; exists = [bool]$_.exists; size = $_.size; files = $_.files; complete = [bool]$_.complete; reason = [string]$_.reason }
            })
        services = @($data.services | ForEach-Object {
                [ordered]@{ name = $_.name; display_name = $_.display_name; status = $_.status; start_type = $_.start_type; account = $_.account; path = $_.path; trigger = [bool]$_.trigger }
            })
        certificates = @($data.certificates | ForEach-Object {
                [ordered]@{
                    store = $_.store; sha256 = $_.sha256; subject = $_.subject; issuer = $_.issuer
                    not_before = $_.not_before; not_after = $_.not_after; serial = $_.serial
                    friendly_name = $_.friendly_name; private_key = $_.private_key; dns = @($_.dns)
                    thumbprint = $_.thumbprint; der = $_.der
                }
            })
        # Seit 2.15.0. null heißt "nicht gelesen", [] heißt "keine". Das Komma vor @() hält die
        # Liste zusammen; ohne es machte if aus einer leeren Liste null und aus einer mit einem
        # Eintrag ein Objekt.
        tasks = if ($null -eq $data.tasks) { $null } else { , @($data.tasks | ForEach-Object {
                $taskEntry = [ordered]@{
                    path = $_.path; enabled = [bool]$_.enabled; state = $_.state; last_run = $_.last_run
                    last_result = $_.last_result; next_run = $_.next_run; missed = $_.missed; account = $_.account
                }
                # Seit 3.1.0: Verlauf nur, wenn der Server ihn geliefert hat (Protokoll eingeschaltet).
                if ($_.PSObject.Properties.Name -contains "runs") { $taskEntry["runs"] = [string]$_.runs }
                $taskEntry
            }) }
        events = if ($null -eq $data.events) { $null } else { , @($data.events | ForEach-Object {
                [ordered]@{ time = $_.time; id = $_.id; source = $_.source }
            }) }
        iis = if ($null -eq $data.iis) { $null } else { , @($data.iis | ForEach-Object {
                [ordered]@{
                    site = $_.site; state = $_.state; protocol = $_.protocol; binding = $_.binding
                    host = $_.host; thumbprint = $_.thumbprint; store = $_.store
                }
            }) }
        defender = $data.defender
        # Seit 3.72.0: Laufzeiten (PHP, Java, .NET). null heißt "nicht gelesen", [] heißt "keine".
        runtimes = if ($null -eq $data.runtimes) { $null } else { , @($data.runtimes | ForEach-Object {
                [ordered]@{
                    product = $_.product; version = $_.version; release = $_.release; vendor = $_.vendor
                    path = $_.path; origin = $_.origin; source = $_.source; in_use = $_.in_use; used_by = $_.used_by
                }
            }) }
        missing = @($data.missing)
    }
    $file = Join-Path $jsonDirectory ("{0}.json" -f ($data.name -replace "[^A-Za-z0-9._-]", "_"))
    $record | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $file -Encoding UTF8

    # Werte vorher ausrechnen: Im Argument von .Add() liest Windows PowerShell 5.1 ein Komma
    # (etwa nach -f) als Trennzeichen der Methodenargumente (1.37.0 brach deshalb ab).
    $build = if ($data.os.revision) { "{0}.{1}" -f $data.os.build, $data.os.revision } else { $data.os.build }
    $memoryGb = if ($data.hardware.memory) { [Math]::Round([double]$data.hardware.memory / 1GB, 1) } else { "" }
    $drives = (@($data.disks) | ForEach-Object { "{0} {1:N0}/{2:N0} GB frei" -f $_.name, ([double]$_.free / 1GB), ([double]$_.size / 1GB) }) -join ", "
    $folderText = (@($data.folders) | ForEach-Object {
            $bytes = [double]$_.size
            $amount = if ($bytes -ge 1GB) { "{0:N2} GB" -f ($bytes / 1GB) } else { "{0:N1} MB" -f ($bytes / 1MB) }
            if (-not $_.exists) { "{0} nicht vorhanden" -f $_.path }
            elseif ($_.complete) { "{0} {1}" -f $_.path, $amount }
            elseif ("$($_.reason)" -eq "time") { "{0} mindestens {1} (Zeit abgelaufen)" -f $_.path, $amount }
            else { "{0} mindestens {1} (Teile nicht lesbar)" -f $_.path, $amount }
        }) -join ", "
    $systemRows.Add([pscustomobject]@{
            Server            = $data.name
            FQDN              = $data.fqdn
            Betriebssystem    = $data.os.name
            Adressen          = (@($data.addresses) | ForEach-Object { if ($_.prefix) { "{0}/{1}" -f $_.ip, $_.prefix } else { $_.ip } }) -join ", "
            Netze             = (@($data.addresses) | ForEach-Object { $_.network } | Where-Object { $_ } | Sort-Object -Unique) -join ", "
            Version           = $data.os.version
            Build             = $build
            NeustartAusstehend = $data.os.reboot_pending
            Prozessor         = $data.hardware.cpu
            LogischeCPUs      = $data.hardware.logical
            ArbeitsspeicherGB = $memoryGb
            Laufwerke         = $drives
            Ordner            = $folderText
            Zertifikate       = @($data.certificates).Count
            Fehlt             = @($data.missing) -join ", "
            LetzterNeustart   = $data.os.last_boot
            LetztesUpdate     = $data.os.last_update
            Anwendungen       = @($data.software).Count
        })
    foreach ($item in @($data.software)) {
        $softwareRows.Add([pscustomobject]@{
                Server      = $data.name
                Anwendung   = $item.name
                Version     = $item.version
                Hersteller  = $item.publisher
                Installiert = $item.installed
                Schluessel  = $item.key
                UpgradeCode = $item.upgrade_code
            })
    }
}

$csv = @{ NoTypeInformation = $true; Encoding = "UTF8"; Delimiter = ";" }
if (-not $State) {
    $systemRows | Sort-Object Server | Export-Csv -LiteralPath (Join-Path $OutputDirectory "systeme.csv") @csv
    $softwareRows | Sort-Object Server, Anwendung | Export-Csv -LiteralPath (Join-Path $OutputDirectory "software.csv") @csv
    $failures | Sort-Object Server | Export-Csv -LiteralPath (Join-Path $OutputDirectory "fehler.csv") @csv
}

# Senden an das Portal. Fehler nennen nur den Server und den HTTP-Status, nie die Antwort oder
# die Meldung der Ausnahme: Das Token steht in der Anfrage.
$sent = 0
$sendFailures = New-Object System.Collections.Generic.List[object]
if ($PortalUrl) {
    $token = (Get-Content -LiteralPath $TokenFile -Raw).Trim()
    if (-not $token) { throw "Die Token-Datei ist leer: $TokenFile" }
    if ($token -match "\s") { throw "Die Token-Datei darf nur das Token enthalten: $TokenFile" }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    # Das Token geht in jeder Anfrage mit: nie unverschlüsselt senden.
    if ($PortalUrl -notmatch "^https://") { throw "PortalUrl muss mit https:// beginnen: $PortalUrl" }
    $endpoint = if ($State) { "state" } else { "report" }
    $target = "{0}/api/v1/systems/{1}" -f $PortalUrl.TrimEnd("/"), $endpoint
    foreach ($file in (Get-ChildItem -LiteralPath $jsonDirectory -Filter *.json)) {
        $body = [System.IO.File]::ReadAllBytes($file.FullName)
        try {
            Invoke-RestMethod -Uri $target -Method Post -Body $body `
                -ContentType "application/json; charset=utf-8" `
                -Headers @{ Authorization = "Bearer $token" } | Out-Null
            $sent++
        } catch {
            # Nicht jede Ausnahme trägt eine Antwort (z. B. ein Token mit unzulässigen Zeichen).
            $status = "nicht gesendet ({0})" -f $_.Exception.GetType().Name
            $response = $null
            if ($_.Exception.PSObject.Properties["Response"]) { $response = $_.Exception.Response }
            if ($response -and $response.StatusCode) { $status = "HTTP {0}{1}" -f [int]$response.StatusCode, (Get-ProblemCode $_) }
            $sendFailures.Add([pscustomobject]@{ Server = $file.BaseName; Grund = $status })
        }
    }
    $token = $null
    if (-not $State) {
        $sendFailures | Sort-Object Server | Export-Csv -LiteralPath (Join-Path $OutputDirectory "sendefehler.csv") @csv
    }
}

"Server in der Liste: {0}" -f $servers.Count
"Abgefragt:           {0}" -f $results.Count
"Nicht abgefragt:     {0}" -f $failures.Count
foreach ($failure in $failures) { "  {0}: {1}" -f $failure.Server, $failure.Grund }
if ($PortalUrl) {
    "An das Portal gesendet: {0}" -f $sent
    "Nicht gesendet:         {0}" -f $sendFailures.Count
    foreach ($failure in $sendFailures) { "  {0}: {1}" -f $failure.Server, $failure.Grund }
}
"Ergebnis: {0}" -f (Resolve-Path -LiteralPath $OutputDirectory).Path
if ($failures.Count -gt 0 -or $sendFailures.Count -gt 0) { exit 2 }
exit 0
