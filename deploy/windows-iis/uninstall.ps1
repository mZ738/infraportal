#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Entfernt das Infrastruktur-Portal (Aufgabe, IIS-Website, Programmdateien). Daten bleiben standardmäßig erhalten.

.DESCRIPTION
    Die serverweiten ARR-Einstellungen werden bewusst nicht zurückgesetzt, da andere Websites
    sie nutzen können. Die mitgelieferte Texterkennung (Ordner texterkennung: Bibliothek
    tesserocr, DLLs, Sprachdaten) liegt im Installationsordner und geht mit ihm. Ein eigenes
    Programm Tesseract bleibt dagegen, auch eines, das die Pakete 3.55.0 bis 3.57.0
    installiert haben: Es wird unter "Programme und Features" entfernt. Mit -RemoveData werden
    zusätzlich Datenbank, Konfiguration und Protokolle gelöscht (nicht umkehrbar).
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = "High")]
param(
    [string] $InstallDirectory = (Join-Path $env:ProgramFiles "infraportal"),
    [string] $DataRoot = (Join-Path $env:ProgramData "infraportal"),
    [string] $SiteDirectory = (Join-Path $env:SystemDrive "inetpub\infraportal"),
    [string] $SiteName = "infraportal",
    [string] $TaskName = "infraportal",
    [switch] $RemoveData
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Seit 3.0.0 auch Prometheus und Alertmanager, seit 3.9.0 der Blackbox Exporter. Grafana (seit
# 3.38.0) fehlte hier bis 3.49.0 und lief nach der Deinstallation weiter.
foreach ($name in "$TaskName-update", $TaskName, "$TaskName-prometheus", "$TaskName-alertmanager", "$TaskName-blackbox", "$TaskName-grafana") {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $name
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Aufgabe $name entfernt"
    }
}

if (Get-Module -ListAvailable -Name WebAdministration) {
    Import-Module WebAdministration
    # Laufart "Unterseite": Anwendungen mit unserem Anwendungspool unter beliebigen Websites.
    foreach ($site in Get-Website) {
        Get-WebApplication -Site $site.name |
            Where-Object { $_.applicationPool -eq $SiteName -and $_.path -ne "/" } |
            ForEach-Object {
                $appName = $_.path.TrimStart("/")
                Remove-WebApplication -Site $site.name -Name $appName
                Write-Host "IIS-Anwendung $($site.name)/$appName entfernt"
            }
    }
    if (Get-Website -Name $SiteName) {
        Remove-Website -Name $SiteName
        Write-Host "IIS-Website $SiteName entfernt"
    }
    # Seit 3.3.0: Website und Firewall-Regel für Prometheus über HTTPS (-PrometheusPort).
    if (Get-Website -Name "$SiteName-prometheus") {
        Remove-Website -Name "$SiteName-prometheus"
        Write-Host "IIS-Website $SiteName-prometheus entfernt"
    }
    Get-NetFirewallRule -DisplayName "$SiteName Prometheus (HTTPS)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    # Seit 3.38.0 dasselbe für Grafana auf eigenem Port (-GrafanaPort <Port>); fehlte hier bis 4.14.0.
    if (Get-Website -Name "$SiteName-grafana") {
        Remove-Website -Name "$SiteName-grafana"
        Write-Host "IIS-Website $SiteName-grafana entfernt"
    }
    Get-NetFirewallRule -DisplayName "$SiteName Grafana (HTTPS)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (Test-Path "IIS:\AppPools\$SiteName") {
        Remove-WebAppPool -Name $SiteName
        Write-Host "Anwendungspool $SiteName entfernt"
    }
}
if (Test-Path $SiteDirectory) { Remove-Item -Path $SiteDirectory -Recurse -Force }
if (Test-Path "$SiteDirectory-prometheus") { Remove-Item -Path "$SiteDirectory-prometheus" -Recurse -Force }
if (Test-Path "$SiteDirectory-grafana") { Remove-Item -Path "$SiteDirectory-grafana" -Recurse -Force }

# Das Skript kann aus dem Installationsordner laufen; daher zuletzt und ohne sich selbst zu sperren.
if (Test-Path $InstallDirectory) {
    # Nur verlassen, wenn die Sitzung darin steht: Sonst bleibt sie, wo sie ist, und ein folgendes
    # .\install.ps1 findet sein Skript.
    $installRoot = [System.IO.Path]::GetFullPath($InstallDirectory).TrimEnd("\")
    $currentPath = (Get-Location).ProviderPath
    if ($currentPath -ieq $installRoot -or $currentPath.StartsWith("$installRoot\", [StringComparison]::OrdinalIgnoreCase)) {
        Set-Location $env:SystemRoot
    }
    # Seit 4.14.1: Erst löschen, wenn kein Programm aus dem Ordner mehr läuft. Stop-ScheduledTask
    # kehrt zurück, bevor die Prozesse beendet sind, und bis 4.14.0 ließ Grafana seine
    # Plugin-Prozesse (gpx_*) liegen: Das Löschen brach dann an einer benutzten Datei ab und ließ
    # einen halben Ordner zurück. Wie in install.ps1: kurz warten, dann beenden, was noch läuft.
    $installPrefix = "$installRoot\"
    $findInstallProcesses = {
        Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $processPath = $null
            try { $processPath = $_.Path } catch { $processPath = $null }
            $_.Id -ne $PID -and $processPath -and $processPath.StartsWith($installPrefix, [System.StringComparison]::OrdinalIgnoreCase)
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
            throw "In $InstallDirectory laufen noch Programme, die sich nicht beenden ließen: $names. Programmdateien und Daten nicht gelöscht. Programme beenden und uninstall.ps1 erneut ausführen."
        }
    }
    Remove-Item -Path $InstallDirectory -Recurse -Force
    Write-Host "Programmdateien entfernt: $InstallDirectory"
}

if ($RemoveData) {
    if ($PSCmdlet.ShouldProcess($DataRoot, "Datenbank, Konfiguration und Protokolle endgültig löschen")) {
        Remove-Item -Path $DataRoot -Recurse -Force
        Write-Host "Daten entfernt: $DataRoot"
    }
}
else {
    Write-Host "Daten bleiben erhalten: $DataRoot"
}
