#Requires -Version 5.1
<#
.SYNOPSIS
    Lädt URL Rewrite und Application Request Routing (ARR) für den IIS direkt bei Microsoft.

.DESCRIPTION
    Das Windows-Paket enthält die beiden Installationsprogramme nicht. Gebraucht werden sie nur,
    wenn die Module auf dem Server fehlen, also in der Regel bei der ersten Installation, nicht
    bei einem Update.

    Das Skript läuft auf jedem Windows-Rechner mit Internetzugang, ohne Administratorrechte, und
    braucht aus dem Paket nur diesen Ordner (iis-modules.json neben dem Skript). Es prüft jede
    Datei auf SHA-256 und auf die Signatur von Microsoft. Weicht etwas ab, löscht es die Datei
    und bricht ab. Danach gehören die MSI in den Ordner iis des entpackten Pakets auf dem
    Server; install.ps1 prüft dort noch einmal die Prüfsumme und installiert sie.

    Mit dem Laden und Installieren gelten die Lizenzbedingungen von Microsoft (LIZENZ.txt).

.EXAMPLE
    .\iis-module-laden.ps1

.EXAMPLE
    .\iis-module-laden.ps1 -OutputDirectory D:\Transfer -Proxy http://proxy.example.com:8080

.EXAMPLE
    .\iis-module-laden.ps1 -CheckOnly    # nur die Prüfsummen im Ordner prüfen; lädt und löscht nichts
#>
[CmdletBinding()]
param(
    # Zielordner; ohne Angabe der Ordner des Skripts, im Paket also iis.
    [string] $OutputDirectory = "",
    # Adresse des Proxys. Ohne Angabe gilt die Einstellung von Windows.
    [string] $Proxy = "",
    # Am Proxy (-Proxy) mit dem angemeldeten Windows-Konto anmelden.
    [switch] $ProxyUseDefaultCredentials,
    # Nur die Prüfsummen der vorhandenen Dateien prüfen; so ruft install.ps1 das Skript auf.
    [switch] $CheckOnly,
    # Nur diese Dateien statt aller aus iis-modules.json.
    [string[]] $File = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

if (-not $OutputDirectory) { $OutputDirectory = $PSScriptRoot }
$pinFile = Join-Path $PSScriptRoot "iis-modules.json"
if (-not (Test-Path -LiteralPath $pinFile)) { throw "iis-modules.json fehlt neben dem Skript ($PSScriptRoot)." }
$pin = Get-Content -LiteralPath $pinFile -Raw -Encoding UTF8 | ConvertFrom-Json

# Leer, wenn die Datei in Ordnung ist, sonst der Grund. Einzige Stelle für diese Prüfung.
function Get-FileProblem([string] $Path, $Module) {
    $hash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne $Module.sha256) {
        return "Prüfsumme von $($Module.file) stimmt nicht (erwartet $($Module.sha256), ist $hash)."
    }
    # Auf einem Server ohne Internet kann Windows die Signatur nicht immer bestätigen. Dort genügt
    # die Prüfsumme: Sie legt den Inhalt fest, und die Signatur wurde beim Laden geprüft.
    if ($CheckOnly) { return "" }
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -ne $pin.signer) {
        return "Signatur von $($Module.file) ungültig oder nicht von Microsoft ($($signature.Status))."
    }
    return ""
}

$modules = @($pin.modules | Where-Object { $File.Count -eq 0 -or $File -contains $_.file })
if ($modules.Count -eq 0) { throw "Keine der Dateien steht in iis-modules.json: $($File -join ', ')" }

if (-not $CheckOnly) {
    if (-not (Test-Path -LiteralPath $OutputDirectory)) {
        New-Item -ItemType Directory -Path $OutputDirectory | Out-Null
    }
    # Windows PowerShell 5.1 bietet je nach Windows TLS 1.2 nicht von selbst an.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}

foreach ($module in $modules) {
    $target = Join-Path $OutputDirectory $module.file
    $present = Test-Path -LiteralPath $target
    if ($CheckOnly) {
        if (-not $present) { throw "$($module.file) fehlt in $OutputDirectory." }
        $problem = Get-FileProblem $target $module
        if ($problem) { throw "$problem Bitte die Datei löschen und mit iis-module-laden.ps1 neu laden." }
        Write-Host "$($module.name) $($module.productVersion) geprüft (SHA-256)"
        continue
    }
    if ($present -and -not (Get-FileProblem $target $module)) {
        Write-Host "$($module.name) $($module.productVersion) liegt schon geprüft in $target"
        continue
    }
    $request = @{ Uri = $module.url; OutFile = $target; UseBasicParsing = $true }
    if ($Proxy) {
        $request.Proxy = $Proxy
        if ($ProxyUseDefaultCredentials) { $request.ProxyUseDefaultCredentials = $true }
    }
    $complete = $false
    try {
        Write-Host "Lade $($module.url)"
        Invoke-WebRequest @request
        $problem = Get-FileProblem $target $module
        if ($problem) { throw "$problem Die Datei wurde gelöscht." }
        $complete = $true
    }
    finally {
        # Auch nach einem abgebrochenen Download bleibt keine ungeprüfte Datei liegen.
        if (-not $complete -and (Test-Path -LiteralPath $target)) { Remove-Item -LiteralPath $target -Force }
    }
    Write-Host "$($module.name) $($module.productVersion) geprüft (SHA-256 und Signatur): $target"
}

if (-not $CheckOnly) {
    Write-Host "Fertig. Die Dateien gehören in den Ordner iis des entpackten Pakets auf dem Server; danach install.ps1 ausführen."
    Write-Host "Es gelten die Lizenzbedingungen von Microsoft (LIZENZ.txt)."
}
