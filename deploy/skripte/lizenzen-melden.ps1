#Requires -Version 5.1
<#
.SYNOPSIS
    Liest Lizenzzahlen und den Exit-Code eines Laufs aus Protokolldateien und meldet beides an
    das Infrastruktur-Portal (seit Portal 3.42.0).

.DESCRIPTION
    Für Programme, die je Schlüssel (z. B. je Mandant) eine Protokolldatei schreiben, in der die
    Zahl der verfügbaren und der genutzten Lizenzen und der Exit-Code des Laufs stehen.

    Je Schlüssel aus -Keys nimmt das Skript die neueste Datei in -LogPath, die auf -Filter passt,
    höchstens -MaxAgeHours alt ist und deren Name per -KeyPattern diesen Schlüssel ergibt. Daraus
    liest es mit drei regulären Ausdrücken (je eine Gruppe in Klammern) den Exit-Code, die Zahl
    gekauft bzw. verfügbar und die Zahl genutzt. Dann zwei Aufrufe:

      POST /api/v1/licenses/report    je Schlüssel mit Datei: gekauft und genutzt. Eine Zahl,
                                      die nicht gefunden wurde, geht als null (bleibt im Portal).
                                      Ohne Datei wird der Schlüssel nicht gemeldet; die Lizenz
                                      gilt dann im Portal irgendwann als veraltet.
      POST /api/v1/monitoring/checks  je Schlüssel eine gemeldete Prüfung "<CheckPrefix><Schlüssel>":
                                      ok bei Exit-Code 0, sonst critical mit Grund (Exit-Code,
                                      kein Exit-Code im Protokoll, kein aktuelles Protokoll).

    Seit Portal 3.46.0 optional je Lizenz Stammdaten: -Product und -Vendor fest, -Team als
    Team, mit -TenantFromKey der Schlüssel als Mandant (das Portal ordnet ihn der
    Vorschlagsliste „Mandant“ zu), Lizenznummer und Ablauf per -LicenseNumberPattern und
    -EndsOnPattern aus dem Protokoll. Produkt, Hersteller, Lizenznummer und Ablauf setzt jede
    Meldung, Mandant und Team nur, solange sie im Portal leer sind.

    Ergebnis: 0 = gemeldet, 1 = Aufruf oder Eingabe falsch, 2 = das Portal hat eine Meldung nicht
    angenommen, 3 = Portal nicht erreichbar. Fehlermeldungen nennen nie das Token und nie die
    Meldung einer Ausnahme, nur ihren Typ bzw. den HTTP-Status.

.PARAMETER PortalUrl
    Adresse des Portals mit https://, z. B. https://portal.firma.example.

.PARAMETER TokenFile
    Textdatei mit dem API-Token des Portals, sonst nichts. Das Token steht so nie im Befehl.
    Seit Portal 4.0.0 ein eigenes Token je Skript (Seite API, Reiter Tokens): Art "nur schreiben",
    Anwendungen "Lizenzen und Zugänge" und "Monitoring".

.PARAMETER LogPath
    Ordner mit den Protokolldateien (auch eine Freigabe \\server\freigabe\ordner).

.PARAMETER Keys
    Die Schlüssel, die es geben muss, z. B. die Mandanten, als Liste oder mit Komma getrennt.
    Fehlt für einen die Datei, meldet die Prüfung critical.

.PARAMETER Source
    Herkunft der Lizenzen im Portal (frei, z. B. der Name des Programms). Zusammen mit dem
    Schlüssel ist sie die Kennung der Lizenz; nicht nachträglich ändern.

.PARAMETER CodePattern
    Regulärer Ausdruck für den Exit-Code, Gruppe 1 = der Code.

.PARAMETER PurchasedPattern
    Regulärer Ausdruck für die Zahl gekauft bzw. verfügbar, Gruppe 1 = die Zahl.

.PARAMETER UsedPattern
    Regulärer Ausdruck für die Zahl genutzt, Gruppe 1 = die Zahl.

.PARAMETER Product
    Produkt der Lizenzen (seit Portal 3.46.0), z. B. der Name des Programms. Ohne: der Schlüssel
    beim Anlegen, danach im Portal gepflegt.

.PARAMETER Vendor
    Hersteller der Lizenzen (seit Portal 3.46.0).

.PARAMETER Team
    Team der Lizenz (seit Portal 3.46.0; das Portal kann das Wort anders anzeigen, z. B.
    Sachgebiet); gilt nur, solange die Lizenz im Portal keins hat.

.PARAMETER TenantFromKey
    Den Schlüssel als Mandant mitschicken (seit Portal 3.46.0). Das Portal sucht den Eintrag der
    Vorschlagsliste „Mandant“, der ihn als ganzes Wort enthält; ist das nicht eindeutig, bleibt
    der Mandant leer und das Skript nennt den Schlüssel.

.PARAMETER LicenseNumberPattern
    Regulärer Ausdruck für die Lizenznummer, Gruppe 1 = die Nummer (seit Portal 3.46.0).

.PARAMETER EndsOnPattern
    Regulärer Ausdruck für das Ablaufdatum, Gruppe 1 = das Datum (seit Portal 3.46.0). Trifft er
    mehrmals, zählt das früheste Datum.

.PARAMETER EndsOnFormat
    Format des Datums aus -EndsOnPattern (.NET), Vorgabe dd.MM.yyyy.

.PARAMETER KeyPattern
    Regulärer Ausdruck auf den Dateinamen, Gruppe 1 = der Schlüssel. Vorgabe: alles vor
    "-JJJJ-MM-TT " am Anfang des Namens.

.PARAMETER Filter
    Muster der Dateinamen, Vorgabe *.csv.

.PARAMETER MaxAgeHours
    Ältere Dateien zählen nicht, Vorgabe 6.

.PARAMETER CheckPrefix
    Vorsatz der Namen der gemeldeten Prüfungen, Vorgabe "<Source>: ".

.PARAMETER IntervalMinutes
    Erwarteter Abstand bis zur nächsten Meldung (Takt dieses Skripts) für die gemeldeten Prüfungen;
    0 = die Vorgabe des Portals. Bleibt die Meldung das Anderthalbfache davon aus, alarmiert das
    Portal.

.PARAMETER Collector
    Name dieses Rechners in der Meldung, Vorgabe der eigene FQDN.

.PARAMETER DryRun
    Nichts senden; zeigt die beiden Meldungen als JSON.

.EXAMPLE
    .\lizenzen-melden.ps1 -PortalUrl https://portal.firma.example -TokenFile D:\Portal\token.txt `
        -LogPath \\dateiserver\freigabe\protokolle -Keys MandantA, MandantB -Source Beispielprogramm `
        -CodePattern 'exit code (\d+)' -PurchasedPattern 'Licenses total:\s*(\d+)' `
        -UsedPattern 'Licenses in use:\s*(\d+)' -IntervalMinutes 360

.EXAMPLE
    Mit Stammdaten (Portal 3.46.0):
    .\lizenzen-melden.ps1 ... -Product Programm -Vendor 'Beispiel GmbH' -Team Betrieb -TenantFromKey `
        -LicenseNumberPattern 'License number:\s*(\d+)' -EndsOnPattern 'valid until:\s*(\d{2}\.\d{2}\.\d{4})'
#>
[CmdletBinding()]
param(
    [string] $PortalUrl,
    [string] $TokenFile,
    [Parameter(Mandatory = $true)] [string] $LogPath,
    [Parameter(Mandatory = $true)] [string[]] $Keys,
    [Parameter(Mandatory = $true)] [string] $Source,
    [Parameter(Mandatory = $true)] [string] $CodePattern,
    [Parameter(Mandatory = $true)] [string] $PurchasedPattern,
    [Parameter(Mandatory = $true)] [string] $UsedPattern,
    [string] $Product,
    [string] $Vendor,
    [string] $Team,
    [switch] $TenantFromKey,
    [string] $LicenseNumberPattern,
    [string] $EndsOnPattern,
    [string] $EndsOnFormat = "dd.MM.yyyy",
    [string] $KeyPattern = '^(.+?)-\d{4}-\d{2}-\d{2}\s',
    [string] $Filter = "*.csv",
    [ValidateRange(1, 8760)] [int] $MaxAgeHours = 6,
    [string] $CheckPrefix,
    [ValidateRange(0, 525600)] [int] $IntervalMinutes = 0,
    [string] $Collector,
    [switch] $DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

function Exit-WithError([string] $Message, [int] $Code) {
    [Console]::Error.WriteLine($Message)
    exit $Code
}

if (-not $DryRun) {
    if (-not $PortalUrl -or -not $TokenFile) { Exit-WithError "Ohne -DryRun braucht es -PortalUrl und -TokenFile" 1 }
    # Das Token geht in jeder Anfrage mit: nie unverschlüsselt senden, außer an den eigenen Rechner.
    if ($PortalUrl -notmatch "^https://" -and $PortalUrl -notmatch "^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)") {
        Exit-WithError "PortalUrl muss mit https:// beginnen: Das Token geht in jeder Anfrage mit" 1
    }
    if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) { Exit-WithError "Token-Datei nicht gefunden: $TokenFile" 1 }
}
if (-not (Test-Path -LiteralPath $LogPath -PathType Container)) { Exit-WithError "Ordner nicht gefunden: $LogPath" 1 }
# Mit powershell.exe -File kommt "A,B" als ein Text an: auch an Kommas trennen.
$Keys = @($Keys | ForEach-Object { $_ -split "," } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if (-not $Keys.Count) { Exit-WithError "-Keys ist leer" 1 }
if (-not $CheckPrefix) { $CheckPrefix = "${Source}: " }
if (-not $Collector) {
    $Collector = [System.Net.Dns]::GetHostEntry([string]::Empty).HostName.ToLowerInvariant()
}

function Get-Number([string] $Text, [string] $Pattern) {
    $match = [regex]::Match($Text, $Pattern)
    if (-not $match.Success -or $match.Groups.Count -lt 2) { return $null }
    $value = 0
    if ([int]::TryParse($match.Groups[1].Value.Trim(), [ref] $value)) { return $value }
    return $null
}

function Get-Text([string] $Text, [string] $Pattern) {
    if (-not $Pattern) { return $null }
    $match = [regex]::Match($Text, $Pattern)
    if (-not $match.Success -or $match.Groups.Count -lt 2) { return $null }
    $value = $match.Groups[1].Value.Trim()
    if ($value) { return $value }
    return $null
}

# Frühestes Datum aller Treffer als JJJJ-MM-TT, sonst $null.
function Get-EndsOn([string] $Text) {
    if (-not $EndsOnPattern) { return $null }
    $earliest = $null
    foreach ($match in [regex]::Matches($Text, $EndsOnPattern)) {
        if ($match.Groups.Count -lt 2) { continue }
        $day = [datetime]::MinValue
        $ok = [datetime]::TryParseExact($match.Groups[1].Value.Trim(), $EndsOnFormat,
            [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref] $day)
        if ($ok -and ($null -eq $earliest -or $day -lt $earliest)) { $earliest = $day }
    }
    if ($null -eq $earliest) { return $null }
    return $earliest.ToString("yyyy-MM-dd")
}

$cutoff = (Get-Date).AddHours(-$MaxAgeHours)
$files = @(Get-ChildItem -LiteralPath $LogPath -File -Filter $Filter |
    Where-Object { $_.LastWriteTime -ge $cutoff })

$licenses = New-Object System.Collections.Generic.List[object]
$checks = New-Object System.Collections.Generic.List[object]
foreach ($key in $Keys) {
    $newest = $files |
        Where-Object { $_.Name -match $KeyPattern -and $Matches[1] -eq $key } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    $check = [ordered]@{ name = "$CheckPrefix$key"; status = "critical"; message = "" }
    if ($IntervalMinutes -gt 0) { $check.interval_minutes = $IntervalMinutes }
    if (-not $newest) {
        $check.message = "kein aktuelles Protokoll (höchstens $MaxAgeHours Stunden alt)"
        $checks.Add($check)
        continue
    }
    try {
        $text = [System.IO.File]::ReadAllText($newest.FullName)
    } catch {
        $check.message = "Protokoll nicht lesbar ({0})" -f $_.Exception.GetType().Name
        $checks.Add($check)
        continue
    }
    $code = [regex]::Match($text, $CodePattern)
    if (-not $code.Success -or $code.Groups.Count -lt 2) {
        $check.message = "kein Exit-Code im Protokoll"
    } elseif ($code.Groups[1].Value.Trim() -eq "0") {
        $check.status = "ok"
        $check.message = "Exit-Code 0"
    } else {
        $check.message = "Exit-Code {0}" -f $code.Groups[1].Value.Trim()
    }
    $checks.Add($check)
    $entry = [ordered]@{
        key = $key
        name = $key
        purchased = Get-Number $text $PurchasedPattern
        used = Get-Number $text $UsedPattern
    }
    # Seit Portal 3.46.0; ältere Portale lehnen unbekannte Felder nicht ab, sie übergehen sie.
    if ($Product) { $entry.product = $Product }
    if ($Vendor) { $entry.vendor = $Vendor }
    if ($Team) { $entry.team = $Team }
    if ($TenantFromKey) { $entry.tenant = $key }
    $number = Get-Text $text $LicenseNumberPattern
    if ($number) { $entry.license_number = $number }
    $endsOn = Get-EndsOn $text
    if ($endsOn) { $entry.ends_on = $endsOn }
    $licenses.Add($entry)
}

$licenseBody = [ordered]@{ source = $Source; entries = @($licenses.ToArray()) }
$checkBody = [ordered]@{ collector = $Collector; checks = @($checks.ToArray()) }

if ($DryRun) {
    "POST /api/v1/licenses/report"
    if ($licenses.Count) { $licenseBody | ConvertTo-Json -Depth 5 } else { "(keine Lizenz mit Protokoll)" }
    "POST /api/v1/monitoring/checks"
    $checkBody | ConvertTo-Json -Depth 5
    exit 0
}

[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$token = ([System.IO.File]::ReadAllText($TokenFile)).Trim()
if (-not $token -or $token -match "\s") { Exit-WithError "Die Token-Datei darf nur das Token enthalten: $TokenFile" 1 }
$base = $PortalUrl.TrimEnd("/")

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

# Gibt $null zurück oder einen wertfreien Grund: nie die Antwort oder die Meldung der Ausnahme,
# denn das Token steht in der Anfrage.
function Send-Report([string] $Path, $Body) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 5 -Compress))
    try {
        $answer = Invoke-RestMethod -Uri "$base$Path" -Method Post -Body $bytes `
            -ContentType "application/json; charset=utf-8" `
            -Headers @{ Authorization = "Bearer $token" }
        # Seit Portal 3.46.0: Mandanten, die das Portal nicht eindeutig zuordnen konnte.
        if ($answer -and $answer.PSObject.Properties["tenants_unresolved"]) {
            foreach ($key in @($answer.tenants_unresolved)) {
                "Mandant nicht eindeutig in der Vorschlagsliste, bleibt leer: {0}" -f $key
            }
        }
        return $null
    } catch {
        $response = $null
        if ($_.Exception.PSObject.Properties["Response"]) { $response = $_.Exception.Response }
        if ($response -and $response.StatusCode) { return "HTTP {0}{1}" -f [int]$response.StatusCode, (Get-ProblemCode $_) }
        return "nicht erreichbar ({0})" -f $_.Exception.GetType().Name
    }
}

$result = 0
$sends = @()
if ($licenses.Count) { $sends += , @("/api/v1/licenses/report", $licenseBody) }
$sends += , @("/api/v1/monitoring/checks", $checkBody)
foreach ($send in $sends) {
    $reason = Send-Report $send[0] $send[1]
    if ($null -eq $reason) {
        "{0}: gemeldet" -f $send[0]
    } else {
        [Console]::Error.WriteLine(("{0}: {1}" -f $send[0], $reason))
        $code = if ($reason -like "HTTP *") { 2 } else { 3 }
        if ($code -gt $result) { $result = $code }
    }
}
$token = $null
"Schlüssel: {0}, mit Protokoll: {1}, Prüfung nicht ok: {2}" -f $Keys.Count, $licenses.Count, @($checks | Where-Object { $_.status -ne "ok" }).Count
exit $result
