#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Aktualisiert das Infrastruktur-Portal selbst, sobald ein neues Paket im Paketordner liegt.

.DESCRIPTION
    install.ps1 registriert dieses Skript als Aufgabe "<TaskName>-update", die es alle fünf
    Minuten als SYSTEM startet. Ein Lauf:

      1. sucht im Paketordner das neueste infraportal-windows-x64-<Version>.zip mit .sha256,
      2. prüft Schreibrechte, Version und Prüfsumme und meldet den Stand in status\status.json,
      3. installiert es, wenn der Termin aus plan\plan.json erreicht ist: mit install.ps1 aus dem
         Paket und den Einstellungen der letzten Installation von Hand,
      4. spielt den vorigen Stand zurück, wenn das scheitert.

    Den Termin legt das Portal fest. Woher das Paket kommt, legt nur der Installer fest
    (-UpdateDirectory): Das Portal läuft mit wenig Rechten, dieses Skript mit allen.

    Die Prüfsumme liegt neben dem Paket und erkennt nur beschädigte Dateien. Gegen ein
    untergeschobenes Paket schützen die Rechte: Darf im Paketordner jemand anderes als
    Administratoren (oder die mit -UpdateWriters genannten Konten) schreiben, installiert das
    Skript nichts.
#>
[CmdletBinding()]
param(
    # Ordner auto-update im Datenordner des Portals.
    [Parameter(Mandatory = $true)]
    [string] $Root
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$internDir = Join-Path $Root "intern"
$settingsFile = Join-Path $internDir "install.config.psd1"
$stateFile = Join-Path $internDir "zustand.json"
$journalFile = Join-Path $internDir "laufend.json"
# Liegt hier etwas, ist das Zurückspielen gescheitert: Dann ändert das Skript nichts mehr, bis
# install.ps1 wieder von Hand gelaufen ist (es räumt die Datei weg).
$brokenFile = Join-Path $internDir "gescheitert.json"
$stageDir = Join-Path $internDir "neu"
$previousDir = Join-Path $internDir "vorher"
$statusFile = Join-Path $Root "status\status.json"
$planFile = Join-Path $Root "plan\plan.json"
# So lange nach dem Termin wird noch begonnen; danach plant das Portal neu.
$startWindow = [TimeSpan]::FromHours(2)
# Hängt install.ps1 so lange, wird es beendet und der vorige Stand zurückgespielt.
$installMinutes = 45

# --- Hilfen ----------------------------------------------------------------------------------
function Get-UtcText([datetime] $When = [datetime]::UtcNow) {
    $When.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", [cultureinfo]::InvariantCulture)
}

function Write-Json([string] $Path, $Value) {
    $temporary = "$Path.neu"
    [System.IO.File]::WriteAllText($temporary, (ConvertTo-Json -InputObject $Value -Depth 6), (New-Object System.Text.UTF8Encoding($false)))
    # Das Portal liest die Datei gerade: kurz warten und noch einmal.
    for ($try = 1; ; $try++) {
        try { Move-Item -LiteralPath $temporary -Destination $Path -Force; return }
        catch { if ($try -ge 20) { throw }; Start-Sleep -Milliseconds 250 }
    }
}

function Read-Json([string] $Path, [int] $MaxBytes = 65536) {
    # Der Plan kommt aus einem Ordner, in den das Portal schreibt: Größe begrenzen, nichts glauben.
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    if ((Get-Item -LiteralPath $Path).Length -gt $MaxBytes) { return $null }
    try { return [System.IO.File]::ReadAllText($Path) | ConvertFrom-Json } catch { return $null }
}

function Get-Field($Object, [string] $Name) {
    if ($null -eq $Object -or $null -eq $Object.PSObject.Properties[$Name]) { return $null }
    $Object.PSObject.Properties[$Name].Value
}

function Get-UtcTime($Value) {
    if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
    $parsed = [datetime]::MinValue
    $styles = [System.Globalization.DateTimeStyles]::AdjustToUniversal -bor [System.Globalization.DateTimeStyles]::AssumeUniversal
    if ([datetime]::TryParseExact([string] $Value, "yyyy-MM-dd'T'HH:mm:ss'Z'", [cultureinfo]::InvariantCulture, $styles, [ref] $parsed)) { return $parsed }
    $null
}

function Invoke-Mirror([string] $From, [string] $To, [string[]] $Exclude = @()) {
    $options = @($From, $To, "/MIR", "/XJ", "/R:3", "/W:5", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
    if ($Exclude.Count -gt 0) { $options += @("/XD") + $Exclude }
    $output = & robocopy.exe @options | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ge 8) {
        throw "Kopieren von $From nach $To fehlgeschlagen (robocopy $LASTEXITCODE): $(@($output | Where-Object { $_.Trim() } | Select-Object -Last 2) -join ' ')"
    }
}

# Windows PowerShell 5.1 kommt mit Pfaden über 259 Zeichen nicht zurecht, wie sie Grafana
# mitbringt; robocopy schon: erst mit einem leeren Ordner abgleichen, dann löschen.
function Remove-Tree([string] $Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $empty = Join-Path $internDir "leer"
    New-Item -ItemType Directory -Path $empty -Force | Out-Null
    Invoke-Mirror $empty $Path
    Remove-Item -LiteralPath $Path -Recurse -Force
}

# --- Rechte des Paketordners -----------------------------------------------------------------
# SIDs, die schreiben dürfen: SYSTEM, Administratoren, TrustedInstaller, Domänen- und
# Organisations-Admins, das eingebaute Konto Administrator, dazu -UpdateWriters.
function Test-TrustedSid([string] $Sid, [string[]] $Extra) {
    if ($Sid -in @("S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")) { return $true }
    # Besitzer-Einträge gelten nur für den Besitzer selbst, und der ist schon geprüft.
    if ($Sid -in @("S-1-3-0", "S-1-3-4")) { return $true }
    if ($Sid -match '^S-1-5-21-\d+-\d+-\d+-(500|512|519)$') { return $true }
    $Sid -in $Extra
}

function Get-DisplayName([string] $Sid) {
    try { ([System.Security.Principal.SecurityIdentifier] $Sid).Translate([System.Security.Principal.NTAccount]).Value } catch { $Sid }
}

# Leer, wenn nur vertrauenswürdige Konten den Eintrag ändern dürfen, sonst der Grund.
function Get-AccessProblem([string] $Path, [string[]] $Extra, [switch] $ParentOnly) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { return "$Path ist eine Verknüpfung (Junction oder Symlink)" }
    $acl = Get-Acl -LiteralPath $Path
    # Ohne Zugriffsliste darf jeder alles.
    $descriptor = New-Object System.Security.AccessControl.RawSecurityDescriptor($acl.Sddl)
    if ($null -eq $descriptor.DiscretionaryAcl) { return "$Path hat keine Zugriffsliste, jeder darf dort schreiben" }
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if (-not (Test-TrustedSid $owner $Extra)) { return "Besitzer von $Path ist $(Get-DisplayName $owner)" }
    # Löschen, Rechte ändern, Besitz übernehmen; in übergeordneten Ordnern dazu Unterordner
    # löschen, denn damit ließe sich der ganze Ordner austauschen.
    $mask = 0x00010000 -bor 0x00040000 -bor 0x00080000 -bor 0x40 -bor 0x10000000
    # Im Ordner selbst und an den Dateien auch jedes Schreiben (Daten, Anhängen, Attribute).
    if (-not $ParentOnly) { $mask = $mask -bor 0x2 -bor 0x4 -bor 0x10 -bor 0x100 -bor 0x40000000 }
    foreach ($ace in $descriptor.DiscretionaryAcl) {
        if ($ace -isnot [System.Security.AccessControl.QualifiedAce]) { return "$Path hat einen Eintrag, den das Skript nicht versteht" }
        if ($ace.AceQualifier -ne [System.Security.AccessControl.AceQualifier]::AccessAllowed) { continue }
        # Nur zum Vererben: gilt für diesen Eintrag selbst nicht; geerbtes prüft die Datei selbst.
        if ([int] $ace.AceFlags -band [int] [System.Security.AccessControl.AceFlags]::InheritOnly) { continue }
        if (($ace.AccessMask -band $mask) -eq 0) { continue }
        $sid = $ace.SecurityIdentifier.Value
        if (-not (Test-TrustedSid $sid $Extra)) { return "$(Get-DisplayName $sid) darf $Path ändern" }
    }
    ""
}

function Get-FolderProblem([string] $Directory, [string[]] $Extra) {
    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) { return "Ordner nicht gefunden oder nicht lesbar: $Directory" }
    try {
        $problem = Get-AccessProblem $Directory $Extra
        if ($problem) { return $problem }
        # Bei einer Freigabe endet der Weg nach oben an ihrer Wurzel (\\Server\Freigabe).
        $parent = [System.IO.Path]::GetDirectoryName($Directory.TrimEnd('\'))
        while ($parent) {
            $problem = Get-AccessProblem $parent $Extra -ParentOnly
            if ($problem) { return $problem }
            $parent = [System.IO.Path]::GetDirectoryName($parent)
        }
    }
    catch { return "Rechte von $Directory nicht lesbar ($($_.Exception.GetType().Name))" }
    ""
}

# --- Paket suchen ----------------------------------------------------------------------------
function Get-InstalledVersion([string] $InstallDirectory) {
    $file = Join-Path $InstallDirectory "VERSION"
    if ((Test-Path -LiteralPath $file) -and (Get-Content -LiteralPath $file -Raw).Trim() -match '^\d+\.\d+\.\d+$') { return $Matches[0] }
    throw "Installierte Version nicht lesbar: $file"
}

function Get-ExpectedHash([string] $Path) {
    if ((Get-Item -LiteralPath $Path).Length -gt 1024) { return "" }
    if ([System.IO.File]::ReadAllText($Path) -match '^\s*([0-9a-fA-F]{64})(\s|$)') { return $Matches[1].ToLowerInvariant() }
    ""
}

function Find-Package([string] $Directory, [string] $Installed, [string[]] $Extra, $State) {
    $found = @(Get-ChildItem -LiteralPath $Directory -File -Filter "infraportal-windows-x64-*.zip" | ForEach-Object {
            if ($_.Name -match '^infraportal-windows-x64-(\d{1,5}\.\d{1,5}\.\d{1,5})\.zip$') { [pscustomobject]@{ Version = [version] $Matches[1]; File = $_ } }
        } | Sort-Object Version -Descending)
    if ($found.Count -eq 0) { return $null }
    $file = $found[0].File
    $package = [ordered]@{ version = $found[0].Version.ToString(); file = $file.Name; sha256 = ""; state = "bereit"; problem = "" }
    if ($found[0].Version -le [version] $Installed) {
        $package.state = "aelter"
        $package.problem = "Nicht neuer als die installierte Version $Installed."
        return $package
    }
    $sumFile = "$($file.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sumFile -PathType Leaf)) {
        $package.state = "unvollstaendig"
        $package.problem = "Die Datei $($file.Name).sha256 fehlt."
        return $package
    }
    foreach ($path in $file.FullName, $sumFile) {
        $problem = Get-AccessProblem $path $Extra
        if ($problem) {
            $package.state = "unvollstaendig"
            $package.problem = "$problem. Die Datei als Administrator neu hineinkopieren, nicht verschieben."
            return $package
        }
    }
    $expected = Get-ExpectedHash $sumFile
    if (-not $expected) {
        $package.state = "pruefsumme"
        $package.problem = "In $($file.Name).sha256 steht keine SHA-256."
        return $package
    }
    # Rechnen nur, wenn sich die Datei geändert hat; der Lauf kommt alle fünf Minuten.
    $mark = "$($file.Name)|$($file.Length)|$($file.LastWriteTimeUtc.Ticks)"
    if ($State.hashMark -ne $mark) {
        try { $State.hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
        catch {
            $package.state = "unvollstaendig"
            $package.problem = "Die Datei ist nicht lesbar; vielleicht wird sie noch kopiert."
            return $package
        }
        $State.hashMark = $mark
    }
    if ($State.hash -ne $expected) {
        $package.state = "pruefsumme"
        $package.problem = "Die Prüfsumme passt nicht; vielleicht wird die Datei noch kopiert."
        return $package
    }
    $package.sha256 = $expected
    if ($expected -in @($State.failed)) {
        $package.state = "fehlgeschlagen"
        $package.problem = "Das Update mit diesem Paket ist schon einmal gescheitert."
    }
    $package
}

function Get-PlanMark($Plan) { "$(Get-Field $Plan 'due_at')|$(Get-Field $Plan 'sha256')" }

# Installiert wird zum Termin des Portals, ein schon gescheitertes Paket nur auf ausdrücklichen
# Wunsch. Jeder Termin gilt einmal, auch wenn das Portal seinen Plan noch nicht nachgeführt hat.
function Test-Due($Plan, $Package, [datetime] $Now, [string] $Handled) {
    if ($null -eq $Plan -or $null -eq $Package) { return $false }
    if ((Get-Field $Plan "enabled") -isnot [bool] -or -not $Plan.enabled) { return $false }
    if (-not $Package.sha256 -or [string](Get-Field $Plan "sha256") -ne $Package.sha256) { return $false }
    if ([string](Get-Field $Plan "version") -ne $Package.version) { return $false }
    $retry = (Get-Field $Plan "retry") -is [bool] -and $Plan.retry
    if ($Package.state -ne "bereit" -and -not ($Package.state -eq "fehlgeschlagen" -and $retry)) { return $false }
    if ((Get-PlanMark $Plan) -eq $Handled) { return $false }
    $due = Get-UtcTime (Get-Field $Plan "due_at")
    if ($null -eq $due) { return $false }
    $Now -ge $due -and $Now -le $due + $startWindow
}

# --- Programme des Monitorings, die durchlaufen ----------------------------------------------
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

# --- Stummschaltung --------------------------------------------------------------------------
# Prometheus läuft während des Updates weiter und meldete nach drei Minuten, dass es das Portal
# nicht erreicht. Der Alertmanager nimmt nur Aufrufe vom Server selbst an. Antwortet er nicht,
# läuft das Update trotzdem.
$alertmanagerUrl = "http://127.0.0.1:9093/api/v2"

function Add-Silence([int] $Minutes, [string] $Comment) {
    $now = [datetime]::UtcNow
    $body = ConvertTo-Json -Depth 4 -InputObject ([ordered]@{
            matchers = @(@{ name = "alertname"; value = "PortalNichtAbfragbar"; isRegex = $false; isEqual = $true })
            startsAt = (Get-UtcText $now); endsAt = (Get-UtcText $now.AddMinutes($Minutes)); createdBy = "System"; comment = $Comment
        })
    try {
        $answer = Invoke-RestMethod -Method Post -Uri "$alertmanagerUrl/silences" -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 10
        [string](Get-Field $answer "silenceID")
    }
    catch {
        Write-Warning "Stummschaltung für die Dauer des Updates nicht angelegt ($($_.Exception.GetType().Name))."
        ""
    }
}

# Nach dem Update noch fünf Minuten: So lange kann Prometheus brauchen, bis es das Portal wieder
# sieht. Eine neue statt der alten, weil ein ausgetauschter Alertmanager die alte nicht mehr kennt.
function Complete-Silence($Journal) {
    $id = [string](Get-Field $Journal "silence")
    if (-not $id) { return }
    if (-not (Add-Silence 5 "Automatisches Update auf $($Journal.to) beendet")) { return }
    try { Invoke-RestMethod -Method Delete -Uri "$alertmanagerUrl/silence/$id" -TimeoutSec 10 | Out-Null }
    catch { return }
}

# --- Anhalten, Sichern, Zurückspielen --------------------------------------------------------
function Get-KeptFolders($Settings, [string[]] $Names) {
    $Names | ForEach-Object { Join-Path $Settings.InstallDirectory "monitoring\$_" }
}

function Get-PortalTasks($Settings) {
    @($Settings.TaskName, "$($Settings.TaskName)-prometheus", "$($Settings.TaskName)-alertmanager", "$($Settings.TaskName)-blackbox", "$($Settings.TaskName)-grafana")
}

# $Kept: Programme, die weiterlaufen. Ohne Angabe endet alles aus dem Programmordner.
function Stop-Portal($Settings, [string[]] $Kept = @()) {
    $keptTasks = @($Kept | ForEach-Object { "$($Settings.TaskName)-$($_ -replace '_exporter$', '')" })
    $keptPrefixes = @()
    if ($Kept.Count -gt 0) { $keptPrefixes = @(Get-KeptFolders $Settings (@($Kept) + "starter") | ForEach-Object { "$_\" }) }
    foreach ($name in Get-PortalTasks $Settings) {
        if ($name -in $keptTasks) { continue }
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $name }
    }
    # Stop-ScheduledTask kehrt zurück, bevor die Prozesse beendet sind.
    $prefix = $Settings.InstallDirectory.TrimEnd('\') + '\'
    for ($waited = 0; ; $waited++) {
        $running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
                $path = $null
                try { $path = $_.Path } catch { $path = $null }
                $path -and $path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) -and
                -not @($keptPrefixes | Where-Object { $path.StartsWith($_, [System.StringComparison]::OrdinalIgnoreCase) })
            })
        if ($running.Count -eq 0) { return }
        if ($waited -eq 15) { $running | Stop-Process -Force -ErrorAction SilentlyContinue }
        if ($waited -ge 30) { throw "In $prefix laufen noch Programme: $(@($running | ForEach-Object { $_.ProcessName }) -join ', ')" }
        Start-Sleep -Seconds 1
    }
}

function Start-Portal($Settings) {
    foreach ($name in Get-PortalTasks $Settings) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($task -and "$($task.State)" -ne "Running") { Start-ScheduledTask -TaskName $name }
        if ($name -eq $Settings.TaskName -and -not (Wait-Portal $Settings)) { throw "Das Portal antwortet nach dem Start nicht." }
    }
}

function Wait-Portal($Settings) {
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 1
        try {
            if ((Invoke-WebRequest -Uri "http://127.0.0.1:$($Settings.Port)/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { return $true }
        }
        catch { continue }
    }
    $false
}

function Get-DatabasePath($Settings) {
    $text = [System.IO.File]::ReadAllText((Join-Path $Settings.DataRoot "config\portal.env"))
    if ($text -match '(?m)^\s*DATABASE_PATH\s*=\s*"?([^"\r\n]+?)"?\s*$') { return $Matches[1] }
    Join-Path $Settings.DataRoot "data\portal.sqlite3"
}

# Was ein Update ändert, je mit einem Namen im Sicherungsordner. Die Daten von Prometheus und
# Alertmanager bleiben, wo sie sind; die Datenbank von Grafana passt nach einem Update dessen
# Schema an und gehört deshalb dazu. Was weiterläuft ($Kept), ändert das Update nicht: Es wird
# weder gesichert noch zurückgespielt, auch nicht die Datenbank eines laufenden Grafana.
function Get-Folders($Settings, [string[]] $Kept = @()) {
    $keptFolders = @()
    if ($Kept.Count -gt 0) { $keptFolders = @(Get-KeptFolders $Settings (@($Kept) + "starter")) }
    @(
        @{ Name = "programm"; Path = $Settings.InstallDirectory; Exclude = $keptFolders }
        @{ Name = "website"; Path = $Settings.SiteDirectory; Exclude = @() }
        @{ Name = "website-prometheus"; Path = "$($Settings.SiteDirectory)-prometheus"; Exclude = @() }
        @{ Name = "website-grafana"; Path = "$($Settings.SiteDirectory)-grafana"; Exclude = @() }
        if ("grafana" -notin $Kept) { @{ Name = "grafana"; Path = (Join-Path $Settings.DataRoot "monitoring-daten\grafana"); Exclude = @("log") } }
    )
}

function Get-TaskMark([string] $Xml) {
    # Nur was die Aufgabe tut und unter welchem Konto: Die Beschreibung nennt die Version.
    $document = New-Object System.Xml.XmlDocument
    $document.LoadXml($Xml)
    $document.DocumentElement.GetElementsByTagName("Actions").Item(0).InnerXml + $document.DocumentElement.GetElementsByTagName("Principals").Item(0).InnerXml
}

function Save-Previous($Settings, [string[]] $Kept = @()) {
    Remove-Tree $previousDir
    New-Item -ItemType Directory -Path $previousDir | Out-Null
    foreach ($folder in Get-Folders $Settings $Kept) {
        if (Test-Path -LiteralPath $folder.Path) { Invoke-Mirror $folder.Path (Join-Path $previousDir $folder.Name) $folder.Exclude }
    }
    Copy-Item -LiteralPath (Join-Path $Settings.DataRoot "config\portal.env") -Destination $previousDir
    Copy-Item -LiteralPath $settingsFile -Destination $previousDir
    $database = Get-DatabasePath $Settings
    $target = Join-Path $previousDir "datenbank"
    New-Item -ItemType Directory -Path $target | Out-Null
    # Das Portal steht: Die Datei und ihr Schreibprotokoll gehören zusammen.
    foreach ($suffix in "", "-wal", "-shm") {
        if (Test-Path -LiteralPath "$database$suffix") { Copy-Item -LiteralPath "$database$suffix" -Destination (Join-Path $target "portal.sqlite3$suffix") }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $target "portal.sqlite3"))) { throw "Datenbank nicht gefunden: $database" }
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    foreach ($name in Get-PortalTasks $Settings) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            $task = $scheduler.GetFolder("\").GetTask($name)
            Write-Json (Join-Path $previousDir "aufgabe-$name.json") ([ordered]@{ xml = $task.Xml; sddl = $task.GetSecurityDescriptor(4) })
        }
    }
}

function Restore-Previous($Settings, [string[]] $Kept = @()) {
    # Hier endet alles, auch was beim Update weiterlief: Aufgaben und grafana.ini gehen mit zurück.
    Stop-Portal $Settings
    foreach ($folder in Get-Folders $Settings $Kept) {
        $source = Join-Path $previousDir $folder.Name
        if (Test-Path -LiteralPath $source) { Invoke-Mirror $source $folder.Path $folder.Exclude }
    }
    Copy-Item -LiteralPath (Join-Path $previousDir "portal.env") -Destination (Join-Path $Settings.DataRoot "config\portal.env") -Force
    Copy-Item -LiteralPath (Join-Path $previousDir "install.config.psd1") -Destination $settingsFile -Force
    $database = Get-DatabasePath $Settings
    foreach ($suffix in "", "-wal", "-shm") {
        if (Test-Path -LiteralPath "$database$suffix") { Remove-Item -LiteralPath "$database$suffix" -Force }
    }
    foreach ($suffix in "", "-wal", "-shm") {
        $source = Join-Path $previousDir "datenbank\portal.sqlite3$suffix"
        if (Test-Path -LiteralPath $source) { Copy-Item -LiteralPath $source -Destination "$database$suffix" }
    }
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    foreach ($name in Get-PortalTasks $Settings) {
        $saved = Read-Json (Join-Path $previousDir "aufgabe-$name.json") 1048576
        $exists = [bool](Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue)
        if ($null -eq $saved) {
            # Gab es vorher nicht: hat erst das neue Paket angelegt.
            if ($exists) { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
            continue
        }
        if ($exists -and (Get-TaskMark $scheduler.GetFolder("\").GetTask($name).Xml) -eq (Get-TaskMark $saved.xml)) { continue }
        Register-ScheduledTask -TaskName $name -Xml $saved.xml -Force | Out-Null
        $scheduler.GetFolder("\").GetTask($name).SetSecurityDescriptor($saved.sddl, 0)
    }
    Start-Portal $Settings
}

function Get-FolderSize([string] $Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    $sum = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $sum) { 0 } else { $sum }
}

# Kopiert das Paket in den eigenen Ordner, prüft die Kopie und entpackt sie. Ab hier zählt nur
# noch die Kopie: Was danach im Paketordner geschieht, ändert nichts mehr.
function Expand-Package($Settings, $Package) {
    Remove-Tree $stageDir
    New-Item -ItemType Directory -Path $stageDir | Out-Null
    $copy = Join-Path $internDir "paket.zip"
    try {
        Copy-Item -LiteralPath (Join-Path $Settings.UpdateDirectory $Package.file) -Destination $copy -Force
        if ((Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Package.sha256) { throw "Die Kopie des Pakets passt nicht zur Prüfsumme." }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [System.IO.Compression.ZipFile]::OpenRead($copy)
        try { $unpacked = ($archive.Entries | Measure-Object -Property Length -Sum).Sum }
        finally { $archive.Dispose() }
        $needed = 2 * $unpacked + 2 * (Get-FolderSize $Settings.InstallDirectory) + 3 * (Get-FolderSize (Split-Path (Get-DatabasePath $Settings))) + 512MB
        $free = (New-Object System.IO.DriveInfo([System.IO.Path]::GetPathRoot($Root))).AvailableFreeSpace
        if ($free -lt $needed) { throw "Zu wenig Platz auf $([System.IO.Path]::GetPathRoot($Root)): frei $([math]::Round($free / 1GB, 1)) GB, gebraucht $([math]::Round($needed / 1GB, 1)) GB." }
        # Mit dem Python des installierten Portals, wegen der langen Pfade (siehe Remove-Tree).
        # zipfile legt nichts außerhalb des Zielordners ab.
        $python = Join-Path $Settings.InstallDirectory "python\python.exe"
        $code = "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(chr(92) * 2 + '?' + chr(92) + sys.argv[2])"
        $ErrorActionPreference = "Continue"
        $output = @(& $python -I -c $code $copy $stageDir 2>&1 | ForEach-Object { "$_" })
        $exitCode = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($exitCode -ne 0) { throw "Entpacken fehlgeschlagen: $($output | Select-Object -Last 1)" }
    }
    finally { if (Test-Path -LiteralPath $copy) { Remove-Item -LiteralPath $copy -Force } }
    $inside = (Get-Content -LiteralPath (Join-Path $stageDir "VERSION") -Raw).Trim()
    if ($inside -ne $Package.version) { throw "Im Paket steht die Version $inside, im Dateinamen $($Package.version)." }
}

function Invoke-Installer([string] $Version) {
    $log = Join-Path $internDir "update-$Version-$([datetime]::UtcNow.ToString('yyyyMMdd-HHmmss')).log"
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$(Join-Path $stageDir 'install.ps1')`" -ConfigFile `"$settingsFile`""
    $process = Start-Process -FilePath $powershell -ArgumentList $arguments -PassThru -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.fehler.log"
    # Ohne diesen Zugriff kennt Windows PowerShell 5.1 den Exit-Code nachher nicht.
    $null = $process.Handle
    if (-not $process.WaitForExit($installMinutes * 60000)) {
        & (Join-Path $env:SystemRoot "System32\taskkill.exe") /PID $process.Id /T /F | Out-Null
        throw "install.ps1 war nach $installMinutes Minuten nicht fertig und wurde beendet. Protokoll: $log"
    }
    $exitCode = $process.ExitCode
    Get-ChildItem -LiteralPath $internDir -Filter "update-*.log" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 20 | Remove-Item -Force
    if ($exitCode -ne 0) { throw "install.ps1 ist gescheitert (Exit-Code $exitCode). Protokoll: $log" }
}

function Clear-Work {
    # Der Vermerk zuerst: Bricht das Aufräumen ab, gilt das Update trotzdem als beendet.
    if (Test-Path -LiteralPath $journalFile) { Remove-Item -LiteralPath $journalFile -Force }
    Remove-Tree $stageDir
    Remove-Tree $previousDir
}

# --- Ablauf ----------------------------------------------------------------------------------
function Read-State {
    $saved = Read-Json $stateFile
    $failed = @(Get-Field $saved "failed" | Where-Object { $_ })
    @{ hashMark = [string](Get-Field $saved "hashMark"); hash = [string](Get-Field $saved "hash"); failed = $failed; handled = [string](Get-Field $saved "handled"); last = (Get-Field $saved "last") }
}

function Save-Status($Settings, $State, $Package, [string] $FolderProblem, $Running) {
    $installed = ""
    try { $installed = Get-InstalledVersion $Settings.InstallDirectory } catch { $installed = "" }
    Write-Json $stateFile ([ordered]@{ hashMark = $State.hashMark; hash = $State.hash; failed = @($State.failed); handled = $State.handled; last = $State.last })
    Write-Json $statusFile ([ordered]@{
            format = 1; checked_at = (Get-UtcText); directory = $Settings.UpdateDirectory; directory_problem = $FolderProblem
            installed = $installed; package = $Package; running = $Running; last = $State.last
        })
}

function Set-Result($State, $Journal, [string] $Result, [string] $Message) {
    $State.last = [ordered]@{
        id = [guid]::NewGuid().ToString(); from = $Journal.from; to = $Journal.to; started_at = $Journal.started_at
        finished_at = (Get-UtcText); result = $Result; message = $Message
    }
    if ($Result -ne "ok") { $State.failed = @(@($Journal.sha256) + @($State.failed) | Select-Object -Unique -First 20) }
}

# Spielt den vorigen Stand zurück; gelingt auch das nicht, bleibt die Sicherung liegen.
function Undo-Update($Settings, $State, $Journal, [string] $Reason) {
    $Journal.phase = "zurueck"
    $Journal.attempts = [int] $Journal.attempts + 1
    Write-Json $journalFile $Journal
    try {
        Restore-Previous $Settings @(Get-Field $Journal "kept" | Where-Object { $_ })
        Clear-Work
        Set-Result $State $Journal "zurueckgerollt" $Reason
    }
    catch {
        $message = "$Reason Zurückspielen gescheitert: $($_.Exception.Message) Sicherung: $previousDir"
        Set-Result $State $Journal "kaputt" $message
        # Beim nächsten Lauf noch einmal, höchstens dreimal; danach muss jemand nachsehen.
        if ($Journal.attempts -ge 3) { Move-Item -LiteralPath $journalFile -Destination $brokenFile -Force }
    }
}

function Invoke-Update($Settings, $State, $Package) {
    $journal = [pscustomobject]@{
        from = (Get-InstalledVersion $Settings.InstallDirectory); to = $Package.version
        sha256 = $Package.sha256; started_at = (Get-UtcText); phase = "vorbereiten"; attempts = 0
        kept = @(); silence = ""
    }
    Save-Status $Settings $State $Package "" ([ordered]@{ version = $Package.version; started_at = $journal.started_at })
    try {
        # Bis hierher läuft das Portal ungestört weiter.
        Expand-Package $Settings $Package
        $kept = @(Get-KeptPrograms (Join-Path $Settings.InstallDirectory "monitoring") (Join-Path $stageDir "monitoring"))
        $journal.kept = $kept
        # Länger als jedes Update; Complete-Silence beendet sie vorher.
        $journal.silence = Add-Silence 90 "Automatisches Update auf $($Package.version)"
        $journal.phase = "sichern"
        Write-Json $journalFile $journal
        Stop-Portal $Settings $kept
        Save-Previous $Settings $kept
    }
    catch {
        $reason = "$($_.Exception.Message)"
        if ($journal.phase -eq "sichern") {
            try { Start-Portal $Settings } catch { $reason += " $($_.Exception.Message)" }
        }
        Complete-Silence $journal
        Clear-Work
        Set-Result $State $journal "nicht_begonnen" $reason
        return
    }
    $journal.phase = "installieren"
    Write-Json $journalFile $journal
    try {
        Invoke-Installer $Package.version
        if ((Get-InstalledVersion $Settings.InstallDirectory) -ne $Package.version) { throw "Nach dem Update ist nicht $($Package.version) installiert." }
        if (-not (Wait-Portal $Settings)) { throw "Das Portal antwortet nach dem Update nicht." }
    }
    catch {
        Undo-Update $Settings $State $journal "$($_.Exception.Message)"
        Complete-Silence $journal
        return
    }
    Complete-Silence $journal
    Clear-Work
    Set-Result $State $journal "ok" ""
}

# Ein Lauf ist mittendrin abgebrochen, etwa durch einen Neustart des Servers.
function Resume-Interrupted($Settings, $State) {
    $journal = Read-Json $journalFile
    if ($null -eq $journal) {
        if (Test-Path -LiteralPath $journalFile) { Remove-Item -LiteralPath $journalFile -Force }
        return
    }
    # Ein install.ps1, das den Abbruch überlebt hat, darf nicht weiterlaufen.
    Get-CimInstance -ClassName Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf((Join-Path $stageDir "install.ps1"), [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { & (Join-Path $env:SystemRoot "System32\taskkill.exe") /PID $_.ProcessId /T /F | Out-Null }
    if ($journal.phase -eq "sichern") {
        Start-Portal $Settings
        Complete-Silence $journal
        Clear-Work
        Set-Result $State $journal "nicht_begonnen" "Der Server oder die Aufgabe wurde während der Sicherung beendet."
        return
    }
    Undo-Update $Settings $State $journal "Der Server oder die Aufgabe wurde während des Updates beendet."
    Complete-Silence $journal
}

function Invoke-Main {
    $settings = Import-PowerShellDataFile -LiteralPath $settingsFile
    $extra = @($settings.UpdateWriters)
    $state = Read-State
    if (Test-Path -LiteralPath $journalFile) {
        Resume-Interrupted $settings $state
    }
    if ((Test-Path -LiteralPath $journalFile) -or (Test-Path -LiteralPath $brokenFile)) {
        Save-Status $settings $state $null "Das letzte Update ist gescheitert, und der vorige Stand ließ sich nicht zurückspielen. Bitte install.ps1 von Hand ausführen." $null
        return
    }
    $installed = Get-InstalledVersion $settings.InstallDirectory
    $package = $null
    $problem = Get-FolderProblem $settings.UpdateDirectory $extra
    if (-not $problem) { $package = Find-Package $settings.UpdateDirectory $installed $extra $state }
    $plan = Read-Json $planFile
    if (Test-Due $plan $package ([datetime]::UtcNow) $state.handled) {
        $state.handled = Get-PlanMark $plan
        Invoke-Update $settings $state $package
        if (Test-Path -LiteralPath $journalFile) {
            # Das Zurückspielen ist gescheitert; der nächste Lauf versucht es noch einmal.
            Save-Status $settings $state $null "" $null
            return
        }
        $package = Find-Package $settings.UpdateDirectory (Get-InstalledVersion $settings.InstallDirectory) $extra $state
    }
    Save-Status $settings $state $package $problem $null
}

Invoke-Main
