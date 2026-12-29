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

function Invoke-Task {
    Wait-Task
    Start-ScheduledTask -TaskName $taskName
    Start-Sleep -Seconds 2
    Wait-Task
    $status = Get-Status
    Write-Host ($status | ConvertTo-Json -Depth 5 -Compress)
    $status
}

function New-TestPackage([string] $Version, [switch] $Broken) {
    $copy = Join-Path $env:SystemDrive "aupd\$Version"
    & robocopy.exe $PackageDirectory $copy /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
    Set-Content -Path (Join-Path $copy "VERSION") -Value $Version -Encoding ascii
    # Migration und "check" gehen durch, erst der Dienst startet nicht.
    if ($Broken) { Add-Content -Path (Join-Path $copy "site-packages\infraportal\host.py") -Value "`nraise SystemExit('absichtlich kaputt')" -Encoding ascii }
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

function Set-Plan([string] $Version, [string] $Hash, [bool] $Retry = $false) {
    $plan = @{ format = 1; enabled = $true; due_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); version = $Version; sha256 = $Hash; retry = $Retry }
    [System.IO.File]::WriteAllText((Join-Path $root "plan\plan.json"), ($plan | ConvertTo-Json))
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

# 2. In einem Ordner, in den andere schreiben dürfen, passiert auch zum Termin nichts.
Set-Plan "90.0.1" $good
& icacls.exe $packages /grant "*S-1-5-32-545:(M)" | Out-Null
$status = Invoke-Task
Assert ([bool] $status.directory_problem -and $null -eq $status.package) "unsicherer Ordner nicht erkannt"
Assert ((Get-Version) -eq $before) "aus unsicherem Ordner installiert"
& icacls.exe $packages /remove:g "*S-1-5-32-545" | Out-Null

# 3. Das Update zum Termin, mit den Einstellungen der letzten Installation (-SkipOcr).
$status = Invoke-Task
Assert ($status.last.result -eq "ok" -and $status.last.from -eq $before -and $status.last.to -eq "90.0.1") "Update: $($status.last.message)"
Assert ($status.package.state -eq "aelter") "Paket nach dem Update: $($status.package.state)"
Assert-Running "90.0.1"
Assert (-not (Test-Path (Join-Path $install "texterkennung"))) "Einstellung SkipOcr verloren"

# 4. Das Portal des nächsten Pakets startet nicht: zurück auf den vorigen Stand.
$broken = New-TestPackage "90.0.2" -Broken
Set-Plan "90.0.2" $broken
$status = Invoke-Task
Assert ($status.last.result -eq "zurueckgerollt" -and $status.package.state -eq "fehlgeschlagen") "Zurückspielen: $($status.last.result) $($status.last.message)"
Assert-Running "90.0.1"
$again = Invoke-Task
Assert ($again.last.id -eq $status.last.id) "gescheitertes Paket von selbst noch einmal versucht"

# 5. Die Aufgabe endet mitten im Update, wie bei einem Neustart: Der nächste Lauf räumt auf.
Set-Plan "90.0.2" $broken $true
Start-ScheduledTask -TaskName $taskName
$journal = Join-Path $root "intern\laufend.json"
$limit = (Get-Date).AddMinutes(8)
while (-not ((Test-Path $journal) -and (Get-Content $journal -Raw -ErrorAction SilentlyContinue) -match '"installieren"')) {
    if ((Get-Date) -gt $limit) { throw "Automatisches Update: Der zweite Versuch begann nicht." }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Seconds 5
Stop-ScheduledTask -TaskName $taskName
Remove-Item (Join-Path $root "plan\plan.json")
$status = Invoke-Task
Assert ($status.last.result -eq "zurueckgerollt" -and $status.last.id -ne $again.last.id) "Abbruch: $($status.last.result) $($status.last.message)"
Assert-Running "90.0.1"

Remove-Item (Join-Path $packages "*") -Force
& robocopy.exe (New-Item -ItemType Directory -Path (Join-Path $env:TEMP "leer-aupd") -Force).FullName (Join-Path $env:SystemDrive "aupd") /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
Write-Host "Automatisches Update geprüft: Meldung, unsicherer Ordner, Update, Zurückspielen, Abbruch."
