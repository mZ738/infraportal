#Requires -Version 5.1
<#
.SYNOPSIS
    Übergibt Meldungen an das Infrastruktur-Portal über die Ausgabe eines Skripts: packen auf dem
    Rechner, der sammelt, entpacken und senden auf dem Rechner, der das Portal erreicht.

.DESCRIPTION
    Für Umgebungen, in denen kein Rechner zugleich die Server und das Portal erreicht (seit
    Portal 3.34.0), z. B. zwei Agenten eines Job-Schedulers: Der erste erreicht Server und
    Datenbanken, der zweite das Portal. Der Scheduler nimmt die Ausgabe des ersten Jobs in eine
    Variable und gibt sie dem zweiten Job mit. Zwischen den Rechnern wandert keine Datei, und
    das API-Token liegt nur auf dem zweiten.

    Vier Aufgaben, genau eine je Aufruf:

      -Pack         JSON-Dateien (eine Datei oder alle *.json eines Ordners) als Zeilen ausgeben
      -Send         Zeilen annehmen, prüfen und die Meldungen an das Portal senden
      -FetchChecks  Prüfaufträge eines Zulieferers vom Portal holen und als Zeilen ausgeben
      -Unpack       Zeilen annehmen, prüfen und die Meldungen als Dateien ablegen

    Die Zeilen (Übergabeformat 1):

      PU1|<Kennung>|<Nr>/<Anzahl>|<Daten>

    Daten: das JSON-Objekt {"kind": …, "created": …, "items": […]}, mit gzip gepackt und in
    Base64 mit dem Alphabet für Adressen (A-Z, a-z, 0-9, "-", "_"), auf Zeilen von -Width
    Zeichen verteilt. Die Zeilen enthalten damit kein "&", kein Anführungszeichen und keinen
    Umlaut. Kennung: die ersten 16 Zeichen des SHA-256 über die Daten. Wer annimmt, überliest
    jede Zeile ohne die Marke (Kopf und Fuß eines Job-Protokolls stören nicht), ordnet nach der
    Nummer und lehnt ab, wenn eine Zeile fehlt, doppelt anders vorkommt oder die Prüfsumme
    nicht stimmt. Die Reihenfolge der Zeilen ist gleichgültig, Leerraum um sie ebenfalls.

    Arten (-Kind) und wohin -Send sie meldet:

      sap-report      Bericht von hana-abfrage.py --output      POST /api/v1/sap/report
      systems-report  Meldungen aus dem Ordner json             POST /api/v1/systems/report
      systems-state   Meldungen aus dem Ordner zustand          POST /api/v1/systems/state
      heartbeat       Ergebnis von system-abfrage.ps1 -Heartbeat -ChecksFile … -ResultFile …
                                                                POST /api/v1/systems/heartbeat
      checks          Prüfaufträge (aus -FetchChecks); werden nicht gesendet, nur entpackt

    Woher -Send und -Unpack den Text nehmen, in dieser Reihenfolge: -Text, -TextPath (Datei),
    -TextEnv (Name einer Umgebungsvariablen), sonst die Standardeingabe.

    Ergebnis: 0 = erledigt, 1 = Aufruf oder Eingabe falsch (auch: Übergabe unvollständig),
    2 = das Portal hat mindestens eine Meldung nicht angenommen, 3 = Portal nicht erreichbar.
    Fehlermeldungen nennen nie das Token und nie die Meldung einer Ausnahme; seit Portal 4.0.0
    hinter dem HTTP-Status die Kennung des Fehlers, z. B. "HTTP 401 (token_expired)".

    Token (-TokenFile, nur -Send und -FetchChecks): seit Portal 4.0.0 ein eigenes Token je Skript
    (Seite API, Reiter Tokens), Art "nur schreiben", Anwendungen "Server / Systeme" und, für
    sap-report, "SAP".

.PARAMETER Path
    Mit -Pack: eine JSON-Datei oder ein Ordner; aus einem Ordner zählen alle *.json.

.PARAMETER Width
    Mit -Pack und -FetchChecks: Zeichen Daten je Zeile, 40 bis 4000, Vorgabe 200. Eine Zeile ist
    um die Marke länger (bis zu 34 Zeichen). 0 schreibt alles in eine einzige Zeile.

.PARAMETER Remove
    Mit -Pack: die gepackten Dateien danach löschen.

.PARAMETER OutDirectory
    Mit -Unpack: Ordner für die Dateien (wird angelegt). Sie heißen <Art>-<Nr>.json.

.PARAMETER Collector
    Mit -FetchChecks: Name des Rechners, der prüft (der erste Agent), wie ihn dessen
    system-abfrage.ps1 meldet. Vorgabe dort: der eigene FQDN.

.PARAMETER DryRun
    Mit -Send: annehmen und prüfen, aber nichts senden; zeigt, was gemeldet würde.

.EXAMPLE
    # Rechner 1: SAP-Bericht in eine Datei, dann als Zeilen ausgeben
    python hana-abfrage.py --output D:\Abfrage\sap.json
    .\portal-uebergabe.ps1 -Pack -Kind sap-report -Path D:\Abfrage\sap.json

.EXAMPLE
    # Rechner 2: die Zeilen aus einer Umgebungsvariablen annehmen und melden
    .\portal-uebergabe.ps1 -Send -TextEnv PORTAL_UEBERGABE -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt

.EXAMPLE
    # Heartbeat: Rechner 2 holt die Prüfaufträge, Rechner 1 prüft, Rechner 2 meldet
    .\portal-uebergabe.ps1 -FetchChecks -Collector agent1.firma.example -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt
    .\portal-uebergabe.ps1 -Unpack -TextEnv PORTAL_AUFTRAEGE -OutDirectory D:\Abfrage\auftraege
    .\system-abfrage.ps1 -Heartbeat -ChecksFile D:\Abfrage\auftraege\checks-001.json -ResultFile D:\Abfrage\heartbeat.json
    .\portal-uebergabe.ps1 -Pack -Kind heartbeat -Path D:\Abfrage\heartbeat.json
#>
[CmdletBinding()]
param(
    [switch] $Pack,
    [switch] $Send,
    [switch] $FetchChecks,
    [switch] $Unpack,
    [ValidateSet("sap-report", "systems-report", "systems-state", "heartbeat", "checks")]
    [string] $Kind,
    [string] $Path,
    [ValidateRange(0, 4000)]
    [int] $Width = 200,
    [switch] $Remove,
    [string] $Text,
    [string] $TextPath,
    [string] $TextEnv,
    [string] $OutDirectory,
    [string] $PortalUrl,
    [string] $TokenFile,
    [string] $Collector,
    [switch] $DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Marker = "PU1"
$Endpoints = @{
    "sap-report"     = "/api/v1/sap/report"
    "systems-report" = "/api/v1/systems/report"
    "systems-state"  = "/api/v1/systems/state"
    "heartbeat"      = "/api/v1/systems/heartbeat"
}
# Obergrenze der entpackten Daten: schützt vor einer Übergabe, die den Speicher füllt.
$MaxBytes = 64MB

function Stop-Script([int] $Code, [string] $Message) {
    [Console]::Error.WriteLine($Message)
    exit $Code
}

function Get-Sha256Hex([byte[]] $Bytes) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return -join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString("x2") }) }
    finally { $sha.Dispose() }
}

function ConvertTo-TransferLines([string] $TransferKind, [string[]] $Items, [int] $LineWidth) {
    # Die Meldungen bleiben, wie sie in den Dateien stehen: Sie werden als Text in das Objekt
    # gesetzt, nicht über ConvertFrom-Json gelesen (das würde Zahlen und leere Listen ändern).
    $created = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
    $json = '{"kind":"' + $TransferKind + '","created":"' + $created + '","items":[' + ($Items -join ",") + "]}"
    $raw = [Text.Encoding]::UTF8.GetBytes($json)
    $buffer = New-Object IO.MemoryStream
    $gzip = New-Object IO.Compression.GZipStream($buffer, [IO.Compression.CompressionMode]::Compress)
    $gzip.Write($raw, 0, $raw.Length)
    $gzip.Dispose()
    $data = [Convert]::ToBase64String($buffer.ToArray()).TrimEnd("=").Replace("+", "-").Replace("/", "_")
    $id = (Get-Sha256Hex ([Text.Encoding]::ASCII.GetBytes($data))).Substring(0, 16)
    $size = if ($LineWidth -le 0) { [Math]::Max($data.Length, 1) } else { $LineWidth }
    $count = [Math]::Max([int][Math]::Ceiling($data.Length / $size), 1)
    for ($index = 0; $index -lt $count; $index++) {
        $start = $index * $size
        $part = $data.Substring($start, [Math]::Min($size, $data.Length - $start))
        "{0}|{1}|{2}/{3}|{4}" -f $Marker, $id, ($index + 1), $count, $part
    }
}

function ConvertFrom-TransferText([string] $Source) {
    # Liefert @{ Kind; Created; Items (Text je Meldung) }. Jede Abweichung beendet mit Ergebnis 1.
    $pattern = "(?m)(?:^|[^A-Za-z0-9])" + $Marker + "\|([0-9a-f]{16})\|(\d{1,6})/(\d{1,6})\|([A-Za-z0-9_-]*)"
    $found = [regex]::Matches($Source, $pattern)
    if ($found.Count -eq 0) { Stop-Script 1 "Übergabe: keine Zeile mit der Marke $Marker gefunden" }
    $id = $found[0].Groups[1].Value
    $count = [int]$found[0].Groups[3].Value
    $parts = @{}
    foreach ($match in $found) {
        if ($match.Groups[1].Value -ne $id) { Stop-Script 1 "Übergabe: Zeilen aus zwei verschiedenen Übergaben" }
        if ([int]$match.Groups[3].Value -ne $count) { Stop-Script 1 "Übergabe: Zeilen nennen verschiedene Anzahlen" }
        $number = [int]$match.Groups[2].Value
        if ($number -lt 1 -or $number -gt $count) { Stop-Script 1 "Übergabe: Zeile $number von $count gibt es nicht" }
        $value = $match.Groups[4].Value
        if ($parts.ContainsKey($number) -and $parts[$number] -ne $value) {
            Stop-Script 1 "Übergabe: Zeile $number kommt zweimal mit verschiedenem Inhalt vor"
        }
        $parts[$number] = $value
    }
    $missing = @(1..$count | Where-Object { -not $parts.ContainsKey($_) })
    if ($missing.Count -gt 0) {
        Stop-Script 1 ("Übergabe unvollständig: {0} von {1} Zeilen fehlen (erste: {2})" -f $missing.Count, $count, $missing[0])
    }
    $data = -join (1..$count | ForEach-Object { $parts[$_] })
    if ((Get-Sha256Hex ([Text.Encoding]::ASCII.GetBytes($data))).Substring(0, 16) -ne $id) {
        Stop-Script 1 "Übergabe: Prüfsumme stimmt nicht (Zeile gekürzt oder verändert)"
    }
    $padded = $data.Replace("-", "+").Replace("_", "/")
    $padded += "=" * ((4 - $padded.Length % 4) % 4)
    try {
        $packed = New-Object IO.MemoryStream(, [Convert]::FromBase64String($padded))
        $gzip = New-Object IO.Compression.GZipStream($packed, [IO.Compression.CompressionMode]::Decompress)
        $plain = New-Object IO.MemoryStream
        $chunk = New-Object byte[] 65536
        while (($read = $gzip.Read($chunk, 0, $chunk.Length)) -gt 0) {
            $plain.Write($chunk, 0, $read)
            if ($plain.Length -gt $MaxBytes) { Stop-Script 1 "Übergabe: entpackt größer als $($MaxBytes / 1MB) MiB" }
        }
        $gzip.Dispose()
        $json = [Text.Encoding]::UTF8.GetString($plain.ToArray())
    } catch {
        Stop-Script 1 ("Übergabe: Daten nicht lesbar ({0})" -f $_.Exception.GetType().Name)
    }
    # Der Kopf steht fest (dieses Skript schreibt ihn); die Meldungen werden als Text
    # herausgeschnitten, damit -Send genau das sendet, was gepackt wurde.
    $head = [regex]::Match($json, '^\{"kind":"([a-z-]+)","created":"([0-9TZ:-]+)","items":\[')
    if (-not $head.Success -or -not $json.EndsWith("]}")) { Stop-Script 1 "Übergabe: unbekannter Aufbau" }
    $body = $json.Substring($head.Length, $json.Length - $head.Length - 2)
    $items = New-Object System.Collections.Generic.List[string]
    $depth = 0; $inString = $false; $escaped = $false; $start = 0
    for ($i = 0; $i -lt $body.Length; $i++) {
        $c = $body[$i]
        if ($inString) {
            if ($escaped) { $escaped = $false }
            elseif ($c -eq '\') { $escaped = $true }
            elseif ($c -eq '"') { $inString = $false }
            continue
        }
        if ($c -eq '"') { $inString = $true }
        elseif ($c -eq '{' -or $c -eq '[') { $depth++ }
        elseif ($c -eq '}' -or $c -eq ']') { $depth-- }
        elseif ($c -eq ',' -and $depth -eq 0) {
            $items.Add($body.Substring($start, $i - $start))
            $start = $i + 1
        }
    }
    if ($body.Length -gt $start) { $items.Add($body.Substring($start)) }
    if ($depth -ne 0 -or $inString) { Stop-Script 1 "Übergabe: Meldungen nicht trennbar" }
    return @{ Kind = $head.Groups[1].Value; Created = $head.Groups[2].Value; Items = $items.ToArray() }
}

function Read-TransferText {
    if ($Text) { return $Text }
    if ($TextPath) {
        if (-not (Test-Path -LiteralPath $TextPath -PathType Leaf)) { Stop-Script 1 "Datei nicht gefunden: $TextPath" }
        return [IO.File]::ReadAllText((Resolve-Path -LiteralPath $TextPath).ProviderPath)
    }
    if ($TextEnv) {
        $value = [Environment]::GetEnvironmentVariable($TextEnv)
        if (-not $value) { Stop-Script 1 "Umgebungsvariable $TextEnv ist leer oder fehlt" }
        return $value
    }
    $piped = [Console]::In.ReadToEnd()
    if (-not $piped.Trim()) { Stop-Script 1 "Kein Text: -Text, -TextPath, -TextEnv oder die Standardeingabe" }
    return $piped
}

function Read-Token {
    if (-not $PortalUrl -or -not $TokenFile) { Stop-Script 1 "-PortalUrl und -TokenFile fehlen" }
    # http nur zum eigenen Rechner (Portal auf demselben Server, Tests).
    if ($PortalUrl -notmatch "^https://" -and $PortalUrl -notmatch "^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)") {
        Stop-Script 1 "PortalUrl muss mit https:// beginnen: Das Token geht in jeder Anfrage mit"
    }
    if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) { Stop-Script 1 "Token-Datei nicht gefunden: $TokenFile" }
    $value = (Get-Content -LiteralPath $TokenFile -Raw).Trim()
    if (-not $value -or $value -match "\s") { Stop-Script 1 "Die Token-Datei darf nur das Token enthalten: $TokenFile" }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    return $value
}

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

function Get-FailureText($ErrorRecord) {
    # Nie die Meldung der Ausnahme: Das Token steht in der Anfrage.
    $response = $null
    if ($ErrorRecord.Exception.PSObject.Properties["Response"]) { $response = $ErrorRecord.Exception.Response }
    if ($response -and $response.StatusCode) { return "HTTP {0}{1}" -f [int]$response.StatusCode, (Get-ProblemCode $ErrorRecord) }
    return "nicht erreichbar ({0})" -f $ErrorRecord.Exception.GetType().Name
}

$chosen = @(@($Pack, $Send, $FetchChecks, $Unpack) | Where-Object { $_ })
if ($chosen.Count -ne 1) { Stop-Script 1 "Genau eine Aufgabe angeben: -Pack, -Send, -FetchChecks oder -Unpack" }
if ($Width -ne 0 -and $Width -lt 40) { Stop-Script 1 "-Width: 0 oder 40 bis 4000" }

if ($Pack) {
    if (-not $Kind) { Stop-Script 1 "-Pack braucht -Kind" }
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { Stop-Script 1 "-Path fehlt oder nicht gefunden: $Path" }
    $files = @(
        if (Test-Path -LiteralPath $Path -PathType Container) {
            Get-ChildItem -LiteralPath $Path -Filter "*.json" -File | Sort-Object Name
        } else { Get-Item -LiteralPath $Path }
    )
    if ($files.Count -eq 0) { Stop-Script 1 "Keine *.json in $Path" }
    $items = New-Object System.Collections.Generic.List[string]
    foreach ($file in $files) {
        $content = [IO.File]::ReadAllText($file.FullName, [Text.Encoding]::UTF8).Trim().TrimStart([char]0xFEFF)
        if (-not ($content.StartsWith("{") -and $content.EndsWith("}"))) {
            Stop-Script 1 "Kein JSON-Objekt: $($file.Name)"
        }
        $items.Add($content)
    }
    ConvertTo-TransferLines $Kind $items.ToArray() $Width
    if ($Remove) { $files | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force } }
    exit 0
}

if ($FetchChecks) {
    if (-not $Collector) { Stop-Script 1 "-FetchChecks braucht -Collector (Name des Rechners, der prüft)" }
    $token = Read-Token
    $target = "{0}/api/v1/systems/checks?collector={1}" -f $PortalUrl.TrimEnd("/"), [uri]::EscapeDataString($Collector.Trim().ToLowerInvariant())
    try {
        $answer = Invoke-WebRequest -Uri $target -Headers @{ Authorization = "Bearer $token" } -UseBasicParsing -TimeoutSec 30
    } catch {
        $reason = Get-FailureText $_
        $token = $null
        Stop-Script $(if ($reason -like "HTTP*") { 2 } else { 3 }) "Prüfaufträge nicht geholt: $reason"
    }
    $token = $null
    # Windows PowerShell 5.1 liest eine Antwort ohne Zeichensatz als Latin-1: aus den Bytes lesen.
    $body = [Text.Encoding]::UTF8.GetString($answer.RawContentStream.ToArray()).Trim()
    ConvertTo-TransferLines "checks" @($body) $Width
    exit 0
}

$transfer = ConvertFrom-TransferText (Read-TransferText)

if ($Unpack) {
    if (-not $OutDirectory) { Stop-Script 1 "-Unpack braucht -OutDirectory" }
    New-Item -ItemType Directory -Path $OutDirectory -Force | Out-Null
    $utf8 = New-Object Text.UTF8Encoding($false)
    $number = 0
    foreach ($item in $transfer.Items) {
        $number++
        $name = "{0}-{1:000}.json" -f $transfer.Kind, $number
        $target = Join-Path (Resolve-Path -LiteralPath $OutDirectory).ProviderPath $name
        # Erst vollständig schreiben, dann umbenennen: Wer liest, sieht nie eine halbe Datei.
        [IO.File]::WriteAllText("$target.neu", $item, $utf8)
        Move-Item -LiteralPath "$target.neu" -Destination $target -Force
        $target
    }
    exit 0
}

# -Send
if (-not $Endpoints.ContainsKey($transfer.Kind)) { Stop-Script 1 "Art $($transfer.Kind) wird nicht gesendet (nur entpackt)" }
"Übergabe: {0}, {1} Meldung(en), gepackt {2}" -f $transfer.Kind, $transfer.Items.Count, $transfer.Created
if ($DryRun) {
    "Probelauf: nichts gesendet; Ziel wäre {0}" -f $Endpoints[$transfer.Kind]
    exit 0
}
$token = Read-Token
$target = $PortalUrl.TrimEnd("/") + $Endpoints[$transfer.Kind]
$headers = @{ Authorization = "Bearer $token" }
$refused = 0; $unreachable = 0; $number = 0
try {
    foreach ($item in $transfer.Items) {
        $number++
        try {
            Invoke-WebRequest -Uri $target -Method Post -Body ([Text.Encoding]::UTF8.GetBytes($item)) `
                -ContentType "application/json; charset=utf-8" -Headers $headers -UseBasicParsing -TimeoutSec 60 | Out-Null
        } catch {
            $reason = Get-FailureText $_
            if ($reason -like "HTTP*") { $refused++ } else { $unreachable++ }
            [Console]::Error.WriteLine(("Meldung {0} von {1}: {2}" -f $number, $transfer.Items.Count, $reason))
        }
    }
} finally {
    $token = $null
    $headers = $null
}
"Gesendet: {0}, abgelehnt: {1}, nicht erreichbar: {2}" -f ($transfer.Items.Count - $refused - $unreachable), $refused, $unreachable
if ($unreachable -gt 0) { exit 3 }
if ($refused -gt 0) { exit 2 }
exit 0
