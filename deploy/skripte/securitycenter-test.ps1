#Requires -Version 5.1
<#
.SYNOPSIS
    Prüft die API von Tenable Security Center so, wie die Anwendung "Schwachstellen" des Portals
    sie abfragt, und zeigt, was zurückkommt. Nur lesend.

.DESCRIPTION
    Gedacht für den ersten Versuch, bevor Adresse und Schlüssel im Portal eingetragen werden,
    und zum Eingrenzen, wenn "Verbindung prüfen" im Portal scheitert. Das Skript braucht das
    Portal nicht und läuft auf jedem Rechner, der das Security Center erreicht.

    Es stellt dieselben Anfragen wie das Portal (POST /rest/analysis, Werkzeug "vulndetails",
    Anmeldung mit API-Schlüssel im Kopf x-apikey) und beantwortet die Fragen, die von Version und
    Konfiguration des Security Center abhängen (docs/schwachstellen.md, "Bekannte Grenzen"):

      1. Erreichbarkeit, Zertifikat, Anmeldung; Version und angemeldeter Benutzer mit Rolle
      2. Offene Funde: Gesamtzahl, Dauer einer Seite, gelieferte Felder, Zahl je Schweregrad
      3. Wirkt der Filter nach Schweregrad?
      4. Welche Werte trägt "exploitAvailable"?
      5. Welche Plugin-Familien kommen vor (für die Regelliste "automatisch behoben")?
      6. Behobene Funde: Gesamtzahl, Felder, ob firstSeen und lastSeen gefüllt sind
      7. Hochrechnung: Seiten und Dauer eines vollen Abrufs

    Ausgegeben werden Zahlen, Feldnamen, Namen von Plugin-Familien und die Werte einzelner
    Auswahlfelder. Rechnernamen, Adressen und die Ausgabe der Plugins erscheinen nicht, außer
    mit -ShowSample (ein Fund im Ganzen, zum Ansehen des Formats).

    Die Schlüssel fragt das Skript verdeckt ab, wenn sie nicht übergeben sind. Sie stehen in
    keiner Ausgabe und in keiner Datei. Als Parameter übergebene Schlüssel landen im Verlauf
    der Konsole; die verdeckte Abfrage ist der bessere Weg.

.PARAMETER Url
    Adresse des Security Center, z. B. https://sc.example.org (ohne /rest).

.PARAMETER AccessKey
    Access Key des API-Benutzers. Fehlt er, fragt das Skript verdeckt danach.

.PARAMETER SecretKey
    Secret Key des API-Benutzers. Fehlt er, fragt das Skript verdeckt danach.

.PARAMETER MinSeverity
    Kleinster Schweregrad wie im Portal: low (Vorgabe), medium, high oder critical.

.PARAMETER Rows
    Zeilen der Stichprobe je Abfrage, 1 bis 1000 (Vorgabe 200). Das Portal holt 1000 je Seite.

.PARAMETER SkipCertificateCheck
    Zertifikat des Security Center nicht prüfen. Nur zum Eingrenzen; im Portal entspricht das
    "Zertifikat des Security Center prüfen: nein".

.PARAMETER IncludeWas
    Auch Funde der Web-Anwendungs-Scans (im Portal "Auch Funde der Web-Anwendungs-Scans").

.PARAMETER ShowSample
    Zeigt zusätzlich einen offenen Fund vollständig, die Ausgabe des Plugins auf 400 Zeichen
    gekürzt. Enthält Rechnername und Adresse.

.EXAMPLE
    .\securitycenter-test.ps1 -Url https://sc.example.org

.EXAMPLE
    .\securitycenter-test.ps1 -Url https://sc.example.org -MinSeverity high -Rows 1000
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^https://[^/?#]+/?$')]
    [string] $Url,
    [string] $AccessKey,
    [string] $SecretKey,
    [ValidateSet('low', 'medium', 'high', 'critical')]
    [string] $MinSeverity = 'low',
    [ValidateRange(1, 1000)]
    [int] $Rows = 200,
    [switch] $SkipCertificateCheck,
    [switch] $IncludeWas,
    [switch] $ShowSample
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Read-Hidden([string] $Prompt) {
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
}

if (-not $AccessKey) { $AccessKey = Read-Hidden 'Access Key' }
if (-not $SecretKey) { $SecretKey = Read-Hidden 'Secret Key' }
$AccessKey = $AccessKey.Trim()
$SecretKey = $SecretKey.Trim()
if (-not $AccessKey -or -not $SecretKey) { throw 'Access Key und Secret Key werden gebraucht.' }

if ($SkipCertificateCheck) {
    if ($PSVersionTable.PSVersion.Major -lt 6) {
        # Windows PowerShell 5.1 kennt -SkipCertificateCheck nicht; ein Skriptblock als Rückruf
        # scheitert dort außerhalb des eigenen Threads, deshalb eine kleine Klasse.
        if (-not ('PortalScTest.TrustAll' -as [type])) {
            Add-Type -TypeDefinition @'
namespace PortalScTest {
    public static class TrustAll {
        public static bool Accept(object sender,
            System.Security.Cryptography.X509Certificates.X509Certificate certificate,
            System.Security.Cryptography.X509Certificates.X509Chain chain,
            System.Net.Security.SslPolicyErrors errors) { return true; }
    }
}
'@
        }
        [Net.ServicePointManager]::ServerCertificateValidationCallback =
            [Net.Security.RemoteCertificateValidationCallback] [Delegate]::CreateDelegate(
                [Net.Security.RemoteCertificateValidationCallback],
                [PortalScTest.TrustAll].GetMethod('Accept'))
    }
    Write-Warning 'Das Zertifikat des Security Center wird nicht geprüft.'
}

$base = $Url.TrimEnd('/')
$headers = @{
    'x-apikey' = "accesskey=$AccessKey; secretkey=$SecretKey;"
    'Accept'   = 'application/json'
}
$severityIds = @{ low = 1; medium = 2; high = 3; critical = 4 }
$severityNames = @{ '0' = 'Info'; '1' = 'Niedrig'; '2' = 'Mittel'; '3' = 'Hoch'; '4' = 'Kritisch' }
$wanted = (4..$severityIds[$MinSeverity]) -join ','
$problems = New-Object System.Collections.Generic.List[string]

function Invoke-Sc([string] $Method, [string] $Path, $Body) {
    # Liefert @{ Status; Data; Seconds; Error }. Fehlermeldungen der Anfrage erscheinen nicht
    # im Wortlaut: nur Art und Statuscode.
    $arguments = @{
        Uri             = $base + $Path
        Method          = $Method
        Headers         = $headers
        TimeoutSec      = 300
        UseBasicParsing = $true
    }
    if ($null -ne $Body) {
        $arguments.Body = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 8 -Compress))
        $arguments.ContentType = 'application/json'
    }
    if ($SkipCertificateCheck -and $PSVersionTable.PSVersion.Major -ge 6) {
        $arguments.SkipCertificateCheck = $true
    }
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try {
        $response = Invoke-WebRequest @arguments
        $watch.Stop()
        $data = $null
        try { $data = $response.Content | ConvertFrom-Json } catch { $data = $null }
        return @{ Status = [int] $response.StatusCode; Data = $data; Seconds = $watch.Elapsed.TotalSeconds; Error = '' }
    }
    catch {
        $watch.Stop()
        $status = 0
        $inner = $_.Exception
        $response = $null
        if ($inner.PSObject.Properties['Response']) { $response = $inner.Response }
        if ($null -ne $response) {
            try { $status = [int] $response.StatusCode } catch { $status = 0 }
        }
        $kind = $inner.GetType().Name
        if ($inner.InnerException) { $kind = "$kind / $($inner.InnerException.GetType().Name)" }
        return @{ Status = $status; Data = $null; Seconds = $watch.Elapsed.TotalSeconds; Error = $kind }
    }
}

function Get-Field($Object, [string] $Name) {
    if ($null -eq $Object) { return $null }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function New-Query([string] $Source, [int] $Start, [int] $End, [string] $Severities) {
    $query = [ordered]@{
        type        = 'vuln'
        tool        = 'vulndetails'
        sourceType  = $Source
        startOffset = $Start
        endOffset   = $End
        filters     = @(@{ filterName = 'severity'; operator = '='; value = $Severities })
    }
    $body = [ordered]@{
        type       = 'vuln'
        sourceType = $Source
        query      = $query
        sortField  = 'severity'
        sortDir    = 'desc'
    }
    if (-not $IncludeWas) { $body.wasVuln = 'excludeWas' }
    return $body
}

function Get-Analysis([string] $Source, [int] $Start, [int] $End, [string] $Severities) {
    $result = Invoke-Sc 'POST' '/rest/analysis' (New-Query $Source $Start $End $Severities)
    $answer = @{ Ok = $false; Total = $null; Rows = @(); Seconds = $result.Seconds; Text = '' }
    if ($result.Status -in 401, 403) {
        $answer.Text = "Anmeldung abgelehnt (HTTP $($result.Status)): Schlüssel oder Rechte des Benutzers prüfen"
        return $answer
    }
    if ($result.Status -ne 200) {
        $answer.Text = "HTTP $($result.Status) $($result.Error)".Trim()
        return $answer
    }
    $code = Get-Field $result.Data 'error_code'
    $response = Get-Field $result.Data 'response'
    if ($null -eq $response) { $answer.Text = 'Antwort hat nicht den erwarteten Aufbau (kein "response")'; return $answer }
    if ($null -ne $code -and "$code" -ne '0') { $answer.Text = "Security Center meldet Fehler $code"; return $answer }
    $rows = Get-Field $response 'results'
    if ($null -eq $rows) { $answer.Text = 'Antwort ohne "results"'; return $answer }
    $answer.Ok = $true
    $answer.Total = Get-Field $response 'totalRecords'
    $answer.Rows = @($rows)
    return $answer
}

function Get-SeverityId($Row) {
    $severity = Get-Field $Row 'severity'
    if ($null -eq $severity) { return '' }
    $id = Get-Field $severity 'id'
    if ($null -ne $id) { return "$id" }
    return "$severity"
}

function Write-Title([string] $Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Write-Line([string] $Name, $Value) { Write-Host ('{0,-34} {1}' -f $Name, $Value) }

Write-Host "Security Center: $base"
Write-Host "Schweregrad ab: $MinSeverity (Filter severity = $wanted), Stichprobe: $Rows Zeilen"

# --- 1. Erreichbarkeit und Anmeldung -------------------------------------------------------
Write-Title '1. Erreichbarkeit und Anmeldung'
$system = Invoke-Sc 'GET' '/rest/system' $null
if ($system.Status -eq 0) {
    Write-Line 'Verbindung' "gescheitert ($($system.Error))"
    Write-Host 'Kein HTTP-Status: Name, Netz, Firewall, Proxy oder das Zertifikat prüfen. Zum Eingrenzen'
    Write-Host 'des Zertifikats einmal mit -SkipCertificateCheck versuchen.'
    exit 2
}
Write-Line 'GET /rest/system' "HTTP $($system.Status)"
$systemResponse = Get-Field $system.Data 'response'
$version = Get-Field $systemResponse 'version'
if ($version) { Write-Line 'Version' $version } else { Write-Line 'Version' 'nicht geliefert' }

$user = Invoke-Sc 'GET' '/rest/currentUser' $null
Write-Line 'GET /rest/currentUser' "HTTP $($user.Status)"
if ($user.Status -eq 200) {
    $userResponse = Get-Field $user.Data 'response'
    $role = Get-Field (Get-Field $userResponse 'role') 'name'
    $group = Get-Field (Get-Field $userResponse 'group') 'name'
    Write-Line 'Benutzer' (Get-Field $userResponse 'username')
    Write-Line 'Rolle' $role
    Write-Line 'Gruppe' $group
}
elseif ($user.Status -in 401, 403) {
    Write-Host 'Anmeldung abgelehnt: Schlüssel prüfen; API-Schlüssel müssen im Security Center' -ForegroundColor Yellow
    Write-Host 'eingeschaltet sein (ab Version 5.13).' -ForegroundColor Yellow
    $problems.Add('Anmeldung abgelehnt')
}

# --- 2. Offene Funde ------------------------------------------------------------------------
Write-Title '2. Offene Funde (sourceType cumulative)'
$open = Get-Analysis 'cumulative' 0 $Rows $wanted
if (-not $open.Ok) {
    Write-Line 'Abfrage' $open.Text
    $problems.Add("Offene Funde: $($open.Text)")
}
else {
    Write-Line 'Gesamtzahl laut Security Center' $open.Total
    Write-Line 'Zeilen in der Stichprobe' $open.Rows.Count
    Write-Line 'Dauer der Anfrage' ('{0:N1} s' -f $open.Seconds)
    if ($open.Rows.Count -gt 0) {
        $first = $open.Rows[0]
        $fields = @($first.PSObject.Properties.Name | Sort-Object)
        Write-Line 'Felder' ($fields.Count)
        Write-Host ('  ' + ($fields -join ', '))
        $expected = 'pluginID', 'pluginName', 'family', 'severity', 'ip', 'dnsName', 'netbiosName',
            'port', 'protocol', 'firstSeen', 'lastSeen', 'cve', 'baseScore', 'cvssV3BaseScore',
            'vprScore', 'exploitAvailable', 'synopsis', 'solution', 'pluginText', 'operatingSystem',
            'repository', 'hostUUID', 'acceptRisk', 'recastRisk'
        $missing = @($expected | Where-Object { $fields -notcontains $_ })
        if ($missing.Count) {
            Write-Host ('  Fehlt gegenüber der Erwartung des Portals: ' + ($missing -join ', ')) -ForegroundColor Yellow
            $problems.Add('Felder fehlen: ' + ($missing -join ', '))
        }
        else { Write-Host '  Alle Felder da, die das Portal liest.' }

        Write-Host ''
        Write-Host 'Zahl je Schweregrad in der Stichprobe (sortiert ab dem höchsten):'
        $open.Rows | Group-Object { Get-SeverityId $_ } | Sort-Object Name -Descending | ForEach-Object {
            $title = if ($severityNames.ContainsKey($_.Name)) { $severityNames[$_.Name] } else { $_.Name }
            Write-Line "  $title (id $($_.Name))" $_.Count
        }
        $below = @($open.Rows | Where-Object { [int] (Get-SeverityId $_) -lt $severityIds[$MinSeverity] })
        if ($below.Count) {
            Write-Host "  $($below.Count) Zeilen liegen unter '$MinSeverity': Der Filter wirkt so nicht; das Portal" -ForegroundColor Yellow
            Write-Host '  filtert zusätzlich selbst, holt dann aber mehr als nötig.' -ForegroundColor Yellow
            $problems.Add('Filter nach Schweregrad wirkt nicht wie erwartet')
        }

        Write-Host ''
        Write-Host 'Werte von "exploitAvailable" (das Portal wertet "Yes", "true" und "1" als Exploit bekannt):'
        $open.Rows | Group-Object { "$(Get-Field $_ 'exploitAvailable')" } | Sort-Object Count -Descending | ForEach-Object {
            Write-Line "  '$($_.Name)'" $_.Count
        }

        Write-Host ''
        Write-Host 'Plugin-Familien in der Stichprobe (für die Regelliste "automatisch behoben", Muster "family:<Name>"):'
        $open.Rows | Group-Object { "$(Get-Field (Get-Field $_ 'family') 'name')" } | Sort-Object Count -Descending |
            Select-Object -First 25 | ForEach-Object { Write-Line "  $($_.Name)" $_.Count }

        $withFirst = @($open.Rows | Where-Object { "$(Get-Field $_ 'firstSeen')" -match '^\d{9,}$' }).Count
        $longest = ($open.Rows | ForEach-Object { "$(Get-Field $_ 'pluginText')".Length } | Measure-Object -Maximum).Maximum
        Write-Host ''
        Write-Line 'firstSeen als Unixzeit' "$withFirst von $($open.Rows.Count)"
        Write-Line 'Längste Ausgabe eines Plugins' "$longest Zeichen (das Portal speichert bis 20000)"
        if ($withFirst -lt $open.Rows.Count) { $problems.Add('firstSeen nicht überall als Unixzeit: Fristen fehlen dort') }

        if ($ShowSample) {
            Write-Host ''
            Write-Host 'Ein Fund im Ganzen (-ShowSample):'
            $copy = $first | Select-Object *
            $text = "$(Get-Field $copy 'pluginText')"
            if ($text.Length -gt 400) { $copy.pluginText = $text.Substring(0, 400) + ' …' }
            $copy | ConvertTo-Json -Depth 5
        }
    }
}

# --- 3. Filter nach Schweregrad -------------------------------------------------------------
# Mit dem niedrigsten gewählten Schweregrad: Die Antwort ist absteigend sortiert, ein
# unwirksamer Filter brächte deshalb zuerst die höheren Stufen und fiele hier auf.
$lowest = "$($severityIds[$MinSeverity])"
Write-Title "3. Filter nach Schweregrad (nur $($severityNames[$lowest]))"
$critical = Get-Analysis 'cumulative' 0 50 $lowest
if (-not $critical.Ok) { Write-Line 'Abfrage' $critical.Text }
else {
    $other = @($critical.Rows | Where-Object { (Get-SeverityId $_) -ne $lowest }).Count
    Write-Line "Gesamtzahl $($severityNames[$lowest])" $critical.Total
    if ($critical.Rows.Count -eq 0) { Write-Line 'Ergebnis' 'keine Funde dieser Stufe, Filter so nicht prüfbar' }
    elseif ($other -eq 0) { Write-Line 'Ergebnis' 'Filter wirkt: nur Zeilen dieser Stufe' }
    else {
        Write-Line 'Ergebnis' "Filter wirkt nicht: $other von $($critical.Rows.Count) Zeilen haben eine andere Stufe"
        $problems.Add("Filter 'severity = $lowest' liefert auch andere Schweregrade")
    }
}

# --- 4. Behobene Funde ----------------------------------------------------------------------
Write-Title '4. Behobene Funde (sourceType patched)'
$fixed = Get-Analysis 'patched' 0 $Rows $wanted
if (-not $fixed.Ok) {
    Write-Line 'Abfrage' $fixed.Text
    $problems.Add("Behobene Funde: $($fixed.Text)")
}
else {
    Write-Line 'Gesamtzahl laut Security Center' $fixed.Total
    Write-Line 'Zeilen in der Stichprobe' $fixed.Rows.Count
    Write-Line 'Dauer der Anfrage' ('{0:N1} s' -f $fixed.Seconds)
    if ($fixed.Rows.Count -gt 0) {
        $fixedFields = @($fixed.Rows[0].PSObject.Properties.Name | Sort-Object)
        if ($open.Ok -and $open.Rows.Count -gt 0) {
            $openFields = @($open.Rows[0].PSObject.Properties.Name)
            $extra = @($fixedFields | Where-Object { $openFields -notcontains $_ })
            $less = @($openFields | Where-Object { $fixedFields -notcontains $_ })
            Write-Line 'Felder nur bei behobenen' $(if ($extra.Count) { $extra -join ', ' } else { 'keine' })
            Write-Line 'Felder nur bei offenen' $(if ($less.Count) { $less -join ', ' } else { 'keine' })
        }
        $withLast = @($fixed.Rows | Where-Object { "$(Get-Field $_ 'lastSeen')" -match '^\d{9,}$' }).Count
        Write-Line 'lastSeen als Unixzeit' "$withLast von $($fixed.Rows.Count) (das Portal nimmt es als 'behoben am')"
        $newest = ($fixed.Rows | ForEach-Object { [long] "0$(Get-Field $_ 'lastSeen')" } | Measure-Object -Maximum).Maximum
        if ($newest -gt 0) {
            $stamp = [DateTimeOffset]::FromUnixTimeSeconds($newest).LocalDateTime
            Write-Line 'Jüngstes lastSeen der Stichprobe' $stamp.ToString('dd.MM.yyyy HH:mm')
        }
        $mitigated = @($fixedFields | Where-Object { $_ -match 'itigat' })
        if ($mitigated.Count) { Write-Line 'Felder mit "mitigat" im Namen' ($mitigated -join ', ') }
    }
}

# --- 5. Hochrechnung ------------------------------------------------------------------------
Write-Title '5. Hochrechnung für einen vollen Abruf (1000 Zeilen je Seite)'
foreach ($part in @(@{ Name = 'offen'; Result = $open }, @{ Name = 'behoben'; Result = $fixed })) {
    $result = $part.Result
    if (-not $result.Ok -or -not ("$($result.Total)" -match '^\d+$')) { continue }
    $total = [long] $result.Total
    $pages = [Math]::Max(1, [Math]::Ceiling($total / 1000))
    $perRow = if ($result.Rows.Count) { $result.Seconds / $result.Rows.Count } else { 0 }
    $seconds = $total * $perRow
    Write-Line "  $($part.Name)" ('{0} Funde, {1} Seiten, grob {2:N0} s' -f $total, $pages, $seconds)
    if ($total -gt 500000) {
        Write-Host '    Mehr als 500000 Zeilen: Das Portal bricht den Abruf ab. Schweregrad anheben.' -ForegroundColor Yellow
        $problems.Add("$($part.Name): mehr als 500000 Zeilen")
    }
}
Write-Host '  Die Dauer ist aus der Stichprobe hochgerechnet; große Seiten sind je Zeile meist schneller.'
Write-Host '  Zeitgrenze im Portal: Verwaltung > Schwachstellen, "Zeitgrenze einer Anfrage" (Vorgabe 120 s je Seite).'

# --- Ergebnis -------------------------------------------------------------------------------
Write-Title 'Ergebnis'
if ($problems.Count -eq 0) {
    Write-Host 'Keine Auffälligkeit. Adresse und Schlüssel können im Portal eingetragen werden.' -ForegroundColor Green
    exit 0
}
Write-Host 'Auffälligkeiten:' -ForegroundColor Yellow
$problems | ForEach-Object { Write-Host "  - $_" -ForegroundColor Yellow }
exit 1
