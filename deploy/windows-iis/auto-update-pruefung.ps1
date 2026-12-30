#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Prüft das automatische Update an einer laufenden Installation, mit der echten Aufgabe als SYSTEM.

.DESCRIPTION
    Nur für die CI (ci.yml, "Windows-Paket & IIS-Test") und Testsysteme: Das Skript installiert
    nachgebaute Pakete mit erfundenen Versionen, darunter eines, dessen Portal nicht startet.
#>
param(
    # Das entpackte, unveränderte Paket.
    [Parameter(Mandatory = $true)] [string] $PackageDirectory,
    [Parameter(Mandatory = $true)] [int] $Port
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$install = Join-Path $env:ProgramFiles "infraportal"
$root = Join-Path $env:ProgramData "infraportal\auto-update"
$packages = Join-Path $root "pakete"
$envPath = Join-Path $env:ProgramData "infraportal\config\portal.env"
$taskName = "infraportal-update"

function Assert([bool] $Condition, [string] $Message) { if (-not $Condition) { throw "Automatisches Update: $Message" } }
function Get-Status { [System.IO.File]::ReadAllText((Join-Path $root "status\status.json")) | ConvertFrom-Json }
function Get-Version { (Get-Content (Join-Path $install "VERSION") -Raw).Trim() }
function Get-Users { @(& (Join-Path $install "python\python.exe") -m infraportal --env-file $envPath list-users) -join "|" }

function Wait-Task {
    $limit = (Get-Date).AddMinutes(12)
    while ((Get-ScheduledTask -TaskName $taskName).State -eq "Running") {
        if ((Get-Date) -gt $limit) { throw "Automatisches Update: Die Aufgabe wird nicht fertig." }
        Start-Sleep -Seconds 1
    }
}

# Die Aufgabe startet auch von selbst alle fünf Minuten. Steht das in der nächsten Minute an,
# erst diesen Lauf abwarten: Sonst installiert er zwischen zwei Schritten der Prüfung.
function Wait-QuietMinute {
    $next = (Get-ScheduledTaskInfo -TaskName $taskName).NextRunTime
    if ($next -and $next -gt (Get-Date) -and $next -lt (Get-Date).AddSeconds(60)) {
        Start-Sleep -Seconds ([math]::Ceiling(($next - (Get-Date)).TotalSeconds) + 5)
    }
    Wait-Task
}

function Invoke-Task {
    Wait-Task
    Start-ScheduledTask -TaskName $taskName
    Start-Sleep -Seconds 2
    Wait-Task
    $status = Get-Status
    Write-Host ($status | ConvertTo-Json -Depth 5 -Compress)
    $status
}

# Laufende Programme des Monitorings, je mit Prozessnummer.
function Get-Programs {
    $found = @{}
    foreach ($name in "prometheus", "alertmanager", "blackbox_exporter") { $found[$name] = @(Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }) -join "," }
    $found
}

function New-TestPackage([string] $Version, [switch] $Broken) {
    $copy = Join-Path $env:SystemDrive "aupd\$Version"
    & robocopy.exe $PackageDirectory $copy /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
    Set-Content -Path (Join-Path $copy "VERSION") -Value $Version -Encoding ascii
    # Migration und "check" gehen durch, erst der Dienst startet nicht.
    if ($Broken) { Add-Content -Path (Join-Path $copy "site-packages\infraportal\host.py") -Value "`nraise SystemExit('absichtlich kaputt')" -Encoding ascii }
    # Dazu ein Alertmanager, der als neu gilt: Er wird ersetzt und mit zurückgespielt.
    if ($Broken) {
        $standFile = Join-Path $copy "monitoring\programme.json"
        $stand = [System.IO.File]::ReadAllText($standFile) | ConvertFrom-Json
        $stand.alertmanager.stand = "anderer-stand"
        [System.IO.File]::WriteAllText($standFile, ($stand | ConvertTo-Json))
    }
    $name = "infraportal-windows-x64-$Version.zip"
    $zip = Join-Path $env:SystemDrive "aupd\$name"
    $code = "import os, sys, zipfile`nbase = sys.argv[1]`nwith zipfile.ZipFile(sys.argv[2], 'w') as z:`n    for folder, _, files in os.walk(base):`n        for file in files:`n            path = os.path.join(folder, file)`n            z.write(path, os.path.relpath(path, base))"
    $script = Join-Path $env:SystemDrive "aupd\packen.py"
    Set-Content -Path $script -Value $code -Encoding ascii
    & (Join-Path $PackageDirectory "python\python.exe") $script "\\?\$copy" $zip
    if ($LASTEXITCODE -ne 0) { throw "Testpaket $Version nicht gepackt" }
    & robocopy.exe (Join-Path $env:SystemDrive "aupd") $packages $name /NFL /NDL /NJH /NJS /NP | Out-Null
    $hash = (Get-FileHash -LiteralPath (Join-Path $packages $name) -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -Path (Join-Path $packages "$name.sha256") -Value "$hash  $name" -Encoding ascii
    Remove-Item $zip
    $hash
}

# Dasselbe wie die Knöpfe in der Verwaltung: "Jetzt aktualisieren", vorher "Erneut versuchen".
function Start-PlannedNow([string] $Hash, [string] $Retry = "") {
    $script = Join-Path $env:SystemDrive "aupd\planen.py"
    $code = @(
        "import pathlib, sys"
        "from infraportal.env import apply_env_file"
        "apply_env_file(pathlib.Path(sys.argv[1]))"
        "from infraportal.autoupdateplan import AutoUpdate"
        "from infraportal.db import Database"
        "from infraportal.runtime_settings import resolve_settings"
        "settings = resolve_settings()[0]"
        "update = AutoUpdate(settings, Database(settings.database_path), None)"
        "if len(sys.argv) > 3: update.retry(sys.argv[2])"
        "print(update.start_now(sys.argv[2]))"
    )
    Set-Content -Path $script -Value $code -Encoding ascii
    $arguments = @($script, $envPath, $Hash) + @($Retry | Where-Object { $_ })
    & (Join-Path $install "python\python.exe") @arguments
    if ($LASTEXITCODE -ne 0) { throw "Automatisches Update: Planen fehlgeschlagen" }
}

function Assert-Running([string] $Version) {
    Assert ((Get-Version) -eq $Version) "installiert ist $(Get-Version), erwartet $Version"
    Assert ((Invoke-WebRequest -Uri "http://127.0.0.1:$Port/healthz" -UseBasicParsing -TimeoutSec 10).StatusCode -eq 200) "das Portal antwortet nicht"
    foreach ($name in "infraportal", "infraportal-prometheus", "infraportal-alertmanager", "infraportal-blackbox") {
        Assert ((Get-ScheduledTask -TaskName $name).State -eq "Running") "Aufgabe $name läuft nicht"
    }
    Assert ((Get-Users) -eq $users) "Benutzer verändert"
    foreach ($left in "laufend.json", "gescheitert.json", "neu", "vorher", "paket.zip") {
        Assert (-not (Test-Path (Join-Path $root "intern\$left"))) "$left liegt noch da"
    }
}

New-Item -ItemType Directory -Path (Join-Path $env:SystemDrive "aupd") -Force | Out-Null
$before = Get-Version
$users = Get-Users
Assert ((Get-ScheduledTask -TaskName $taskName).Principal.UserId -match "SYSTEM|S-1-5-18") "die Aufgabe läuft nicht als SYSTEM"
Assert ([System.IO.File]::ReadAllText($envPath) -match "(?m)^AUTO_UPDATE_DIR=.+auto-update\s*$") "AUTO_UPDATE_DIR fehlt in portal.env"
$status = Invoke-Task
Assert ($null -eq $status.package -and -not $status.directory_problem -and $status.installed -eq $before) "leerer Ordner falsch gemeldet"

# 1. Ein bereites Paket ohne Termin wird nur gemeldet.
$good = New-TestPackage "90.0.1"
$status = Invoke-Task
Assert ($status.package.state -eq "bereit" -and $status.package.sha256 -eq $good) "Paket nicht bereit: $($status.directory_problem) $($status.package.problem)"
Assert ((Get-Version) -eq $before) "ohne Termin installiert"
# Das laufende Portal liest den Stand und plant selbst, mit Vorlauf.
$planFile = Join-Path $root "plan\plan.json"
$plan = $null
for ($i = 0; $i -lt 90; $i++) {
    if (Test-Path $planFile) {
        try { $plan = [System.IO.File]::ReadAllText($planFile) | ConvertFrom-Json } catch { $plan = $null }
        if ($plan -and $plan.sha256 -eq $good) { break }
    }
    Start-Sleep -Seconds 1
}
Assert ($plan -and $plan.sha256 -eq $good -and $plan.version -eq "90.0.1") "das Portal hat das Paket nicht eingeplant"
$due = ([datetimeoffset] $plan.due_at).UtcDateTime
Assert ($due -gt (Get-Date).ToUniversalTime().AddHours(23)) "Termin ohne Vorlauf: $($plan.due_at)"
Invoke-Task | Out-Null
Assert ((Get-Version) -eq $before) "vor dem Termin installiert"

# 2. In einem Ordner, in den andere schreiben dürfen, passiert auch zum Termin nichts.
Wait-QuietMinute
Start-PlannedNow $good
& icacls.exe $packages /grant "*S-1-5-32-545:(M)" | Out-Null
$status = Invoke-Task
Assert ([bool] $status.directory_problem -and $null -eq $status.package) "unsicherer Ordner nicht erkannt"
Assert ((Get-Version) -eq $before) "aus unsicherem Ordner installiert"
& icacls.exe $packages /remove:g "*S-1-5-32-545" | Out-Null

# 3. Das Update zum Termin, mit den Einstellungen der letzten Installation (-SkipOcr). Prometheus,
# Alertmanager und Blackbox Exporter sind in beiden Paketen gleich und laufen durch.
$programs = Get-Programs
foreach ($name in $programs.Keys) { Assert ([bool] $programs[$name]) "$name lief vor dem Update nicht" }
$status = Invoke-Task
if ($null -eq $status.last) {
    # Das Portal hat den Termin wegen des unsicheren Ordners inzwischen zurückgenommen.
    Start-PlannedNow $good
    $status = Invoke-Task
}
Assert ($status.last.result -eq "ok" -and $status.last.from -eq $before -and $status.last.to -eq "90.0.1") "Update: $($status.last.message)"
Assert ($status.package.state -eq "aelter") "Paket nach dem Update: $($status.package.state)"
Assert-Running "90.0.1"
Assert (-not (Test-Path (Join-Path $install "texterkennung"))) "Einstellung SkipOcr verloren"
$now = Get-Programs
foreach ($name in $programs.Keys) { Assert ($now[$name] -eq $programs[$name]) "$name wurde neu gestartet (PID $($programs[$name]) -> $($now[$name]))" }
$silences = @(Invoke-RestMethod -Uri "http://127.0.0.1:9093/api/v2/silences" | ForEach-Object { $_ })
$during = @($silences | Where-Object { $_.comment -eq "Automatisches Update auf 90.0.1" })
$after = @($silences | Where-Object { $_.comment -eq "Automatisches Update auf 90.0.1 beendet" })
Assert ($during.Count -eq 1 -and $during[0].status.state -eq "expired") "Stummschaltung während des Updates fehlt oder läuft noch"
Assert ($after.Count -eq 1 -and $after[0].matchers[0].value -eq "PortalNichtAbfragbar") "Stummschaltung nach dem Update fehlt"

# 4. Das Portal des nächsten Pakets startet nicht: zurück auf den vorigen Stand.
$broken = New-TestPackage "90.0.2" -Broken
Invoke-Task | Out-Null
Start-PlannedNow $broken
$status = Invoke-Task
Assert ($status.last.result -eq "zurueckgerollt" -and $status.package.state -eq "fehlgeschlagen") "Zurückspielen: $($status.last.result) $($status.last.message)"
Assert-Running "90.0.1"
$installedStand = [System.IO.File]::ReadAllText((Join-Path $install "monitoring\programme.json")) | ConvertFrom-Json
Assert ($installedStand.alertmanager.stand -ne "anderer-stand") "programme.json nicht zurückgespielt"
foreach ($name in "prometheus\prometheus.exe", "alertmanager\alertmanager.exe", "starter\python.exe") { Assert (Test-Path (Join-Path $install "monitoring\$name")) "$name fehlt nach dem Zurückspielen" }
$again = Invoke-Task
Assert ($again.last.id -eq $status.last.id) "gescheitertes Paket von selbst noch einmal versucht"

# 5. Die Aufgabe endet mitten im Update, wie bei einem Neustart: Der nächste Lauf räumt auf.
Start-PlannedNow $broken "retry"
Start-ScheduledTask -TaskName $taskName
$journal = Join-Path $root "intern\laufend.json"
$limit = (Get-Date).AddMinutes(8)
while (-not ((Test-Path $journal) -and (Get-Content $journal -Raw -ErrorAction SilentlyContinue) -match '"installieren"')) {
    if ((Get-Date) -gt $limit) { throw "Automatisches Update: Der zweite Versuch begann nicht." }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Seconds 5
Stop-ScheduledTask -TaskName $taskName
$status = Invoke-Task
Assert ($status.last.result -eq "zurueckgerollt" -and $status.last.id -ne $again.last.id) "Abbruch: $($status.last.result) $($status.last.message)"
Assert-Running "90.0.1"
$after = Invoke-Task
Assert ($after.last.id -eq $status.last.id) "derselbe Termin ein zweites Mal ausgeführt"

Remove-Item (Join-Path $packages "*") -Force
& robocopy.exe (New-Item -ItemType Directory -Path (Join-Path $env:TEMP "leer-aupd") -Force).FullName (Join-Path $env:SystemDrive "aupd") /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
Write-Host "Automatisches Update geprüft: Meldung, unsicherer Ordner, Update mit durchlaufendem Monitoring, Zurückspielen, Abbruch."
# robocopy meldet Erfolg mit 1; die CI nähme das für einen Fehler.
$global:LASTEXITCODE = 0
