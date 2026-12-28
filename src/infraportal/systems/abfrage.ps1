# Abfrage eines Windows-Servers: Betriebssystem, letztes Update, installierte Software, Adressen.
# Läuft auf dem abgefragten Server und ändert nichts. Gibt genau ein Objekt zurück.
#
# Eine Quelle für zwei Wege (seit 1.36.0): Das Portal führt diesen Block über WinRM aus
# (systems/inventory.py), und deploy/skripte/system-abfrage.ps1 trägt ihn wörtlich als $collect.
# Ein Test (tests/systems/test_inventarisierung.py) hält beide gleich.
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
