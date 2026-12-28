<#
.SYNOPSIS
    Durchsucht das Protokoll des Infrastruktur-Portals nach gescheiterten AD-Anmeldungen.

.DESCRIPTION
    Liest portal.log und die rotierten Dateien portal.log.1 bis portal.log.5 und sucht nach
    "AD nicht erreichbar" und nach abgelehnten AD-Anmeldungen. Gezeigt werden die Treffer mit Uhrzeit und eine Zusammenfassung:
    welcher Domänencontroller (Domäne und Port) mit welchem Fehlertyp, welche Adressen der
    DNS-Name lieferte, an welchem Schritt es scheiterte und zu welchen Stunden.

    Ab 1.27.1 nennen die Zeilen auch den Schritt (NetBIOS-Name auflösen, Anmeldung, Konto
    suchen, Zugangsgruppe lesen) und die DNS-Adressen. Ältere Zeilen werden ebenfalls erkannt.
    Das Protokoll enthält keine Passwörter. Das Skript liest nur, es ändert nichts.

.PARAMETER LogFile
    Protokolldatei. Standard: C:\ProgramData\infraportal\logs\portal.log (LOG_FILE in portal.env).

.PARAMETER Days
    Nur die letzten so vielen Tage. Standard: 14.

.PARAMETER Lines
    Höchstens so viele Einzeltreffer zeigen (die neuesten). Standard: 40. 0 = nur Zusammenfassung.

.EXAMPLE
    .\ad-log-pruefen.ps1
.EXAMPLE
    .\ad-log-pruefen.ps1 -Days 2 -Lines 100
#>
[CmdletBinding()]
param(
    [string] $LogFile = (Join-Path $env:ProgramData "infraportal\logs\portal.log"),
    [ValidateRange(1, 3650)] [int] $Days = 14,
    [ValidateRange(0, 100000)] [int] $Lines = 40
)

$ErrorActionPreference = "Stop"

$files = @($LogFile) + (1..5 | ForEach-Object { "$LogFile.$_" }) | Where-Object { Test-Path -LiteralPath $_ }
if (-not $files) {
    Write-Host "Keine Protokolldatei gefunden: $LogFile"
    Write-Host "LOG_FILE in portal.env nennt den Pfad; mit -LogFile angeben."
    exit 1
}

$since = (Get-Date).AddDays(-$Days)
# Zeilenformat: 2026-11-12 08:27:47,607 WARNING infraportal.adauth: <Meldung>
$linePattern = '^(?<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ (?<level>\w+) (?<logger>[\w.]+): (?<message>.*)$'
$interesting = 'nicht erreichbar|AD-Anmeldung: |AD-Anmeldung abgelehnt|Zugangsgruppe .* nicht lesbar'

$hits = New-Object System.Collections.Generic.List[object]
foreach ($file in $files) {
    foreach ($line in [System.IO.File]::ReadLines($file, [System.Text.Encoding]::UTF8)) {
        if ($line -notmatch $interesting) { continue }
        if ($line -notmatch $linePattern) { continue }
        $time = [datetime]::ParseExact($Matches.time, "yyyy-MM-dd HH:mm:ss", [Globalization.CultureInfo]::InvariantCulture)
        if ($time -lt $since) { continue }
        $hits.Add([pscustomobject]@{ Zeit = $time; Meldung = $Matches.message; Datei = Split-Path $file -Leaf })
    }
}
$hits = @($hits | Sort-Object Zeit)

Write-Host ""
Write-Host "Protokoll: $($files -join ', ')"
Write-Host "Zeitraum:  ab $($since.ToString('dd.MM.yyyy HH:mm')) ($Days Tage), $($hits.Count) Treffer"
if ($hits.Count -eq 0) {
    Write-Host "Keine Meldung zu 'AD nicht erreichbar' in diesem Zeitraum."
    exit 0
}

# Anmeldungen, die daran scheiterten (Zeile des Portals je Anmeldeversuch).
$logins = @($hits | Where-Object { $_.Meldung -like "Anmeldung AD: AD nicht erreichbar*" })
Write-Host "Gescheiterte Anmeldungen mit 'AD nicht erreichbar': $($logins.Count)"

# Bis 1.27.0 landete eine Ablehnung durch den Domänencontroller (falsches Passwort, gesperrtes
# Konto ...) als "nicht erreichbar: LDAPInvalidCredentialsResult". Seit 1.27.1 ist sie eine
# Ablehnung mit data-Code ("AD-Anmeldung abgelehnt an <domäne>: invalidCredentials, data 52e").
$misread = @($hits | Where-Object { $_.Meldung -match 'nicht erreichbar: LDAPInvalidCredentialsResult' })
if ($misread) {
    Write-Host ""
    Write-Host "Hinweis: $($misread.Count)x 'LDAPInvalidCredentialsResult'. Das ist keine Störung der"
    Write-Host "Verbindung, sondern eine Ablehnung der Anmeldedaten (z. B. falsches Passwort). Bis 1.27.0"
    Write-Host "meldete das Portal sie fälschlich als 'AD nicht erreichbar'; ab 1.27.1 mit Grund (data-Code)."
}

# data-Codes der Ablehnungen (Microsoft, AcceptSecurityContext), ab 1.27.1 im Protokoll.
$codes = @{
    "525" = "Benutzer nicht gefunden"; "52e" = "Passwort falsch"; "530" = "Anmeldung zu dieser Zeit nicht erlaubt"
    "531" = "Anmeldung an diesem Rechner nicht erlaubt"; "532" = "Passwort abgelaufen"; "533" = "Konto deaktiviert"
    "701" = "Konto abgelaufen"; "773" = "Passwort muss geändert werden"; "775" = "Konto gesperrt"
}
$rejected = @($hits | ForEach-Object { if ($_.Meldung -match 'AD-Anmeldung abgelehnt an \S+: (?<why>.*)$') { $Matches.why } })
if ($rejected) {
    Write-Host ""
    Write-Host "--- Abgelehnte Anmeldungen nach Grund (ab 1.27.1)"
    $rejected | Group-Object | Sort-Object Count -Descending | ForEach-Object {
        $meaning = ""
        if ($_.Name -match 'data (?<code>[0-9a-f]+)' -and $codes.ContainsKey($Matches.code)) { $meaning = " = " + $codes[$Matches.code] }
        "{0,5}x  {1}{2}" -f $_.Count, $_.Name, $meaning
    }
}

Write-Host ""
Write-Host "--- Verbindungen nach Domänencontroller und Fehlertyp"
$hits | ForEach-Object {
    if ($_.Meldung -match '^AD (?<target>\S+:\d+) nicht erreichbar: (?<cause>[^(]+?)\s*(\(DNS: (?<dns>[^)]*)\))?$') {
        [pscustomobject]@{ Ziel = $Matches.target; Ursache = $Matches.cause.Trim(); DNS = $Matches.dns }
    }
} | Group-Object Ziel, Ursache | Sort-Object Count -Descending | ForEach-Object {
    "{0,5}x  {1}" -f $_.Count, ($_.Name -replace ', ', '  ->  ')
}

$dns = @($hits | ForEach-Object { if ($_.Meldung -match '\(DNS: (?<dns>[^)]*)\)') { $Matches.dns } } | Sort-Object -Unique)
if ($dns) {
    Write-Host ""
    Write-Host "--- Adressen, die der DNS-Name lieferte (ab 1.27.1)"
    $dns | ForEach-Object { "       $_" }
}

$steps = @($hits | ForEach-Object { if ($_.Meldung -match '^AD-Anmeldung: (?<step>[^:]+):') { $Matches.step } })
if ($steps) {
    Write-Host ""
    Write-Host "--- Schritt, an dem die Anmeldung scheiterte (ab 1.27.1)"
    $steps | Group-Object | Sort-Object Count -Descending | ForEach-Object { "{0,5}x  {1}" -f $_.Count, $_.Name }
}

$groups = @($hits | Where-Object { $_.Meldung -like "Zugangsgruppe *" })
if ($groups) {
    Write-Host ""
    Write-Host "--- Zugangsgruppen, die nicht lesbar waren (ab 1.27.1)"
    $groups | ForEach-Object { ($_.Meldung -split ': ', 2)[0] } | Group-Object | Sort-Object Count -Descending |
        ForEach-Object { "{0,5}x  {1}" -f $_.Count, $_.Name }
}

Write-Host ""
Write-Host "--- Verteilung nach Stunde"
$hits | Group-Object { $_.Zeit.ToString("yyyy-MM-dd HH:00") } | Sort-Object Name | ForEach-Object {
    "{0}  {1,4}  {2}" -f $_.Name, $_.Count, ("#" * [Math]::Min($_.Count, 60))
}

if ($Lines -gt 0) {
    Write-Host ""
    Write-Host "--- Die neuesten $([Math]::Min($Lines, $hits.Count)) Treffer"
    $hits | Select-Object -Last $Lines | ForEach-Object {
        "{0}  {1}" -f $_.Zeit.ToString("dd.MM. HH:mm:ss"), $_.Meldung
    }
}
